import {
  Badge,
  Box,
  Button,
  Collapse,
  Flex,
  FormLabel,
  HStack,
  IconButton,
  Input,
  Kbd,
  Link,
  Modal,
  ModalBody,
  ModalCloseButton,
  ModalContent,
  ModalFooter,
  ModalHeader,
  ModalOverlay,
  Spinner,
  Switch,
  Text,
  VStack,
  useDisclosure,
} from "@chakra-ui/react"
import { RangeSetBuilder } from "@codemirror/state"
import {
  Decoration,
  type DecorationSet,
  ViewPlugin,
  type ViewUpdate,
} from "@codemirror/view"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useBlocker } from "@tanstack/react-router"
import { EditorView } from "codemirror"
import mixpanel from "mixpanel-browser"
import { merge as diff3Merge } from "node-diff3"
import { useEffect, useMemo, useRef, useState } from "react"
import { FaPlus, FaTimes } from "react-icons/fa"

import type { AxiosError } from "axios"
import { ProjectsService } from "../../client"
import useAuth from "../../hooks/useAuth"
import useCustomToast from "../../hooks/useCustomToast"
import { refreshProjectContents } from "../../lib/api"
import { handleError } from "../../lib/errors"
import {
  type TexThread,
  addComment,
  commentDate,
  editComment,
  newCommentId,
  paragraphStart,
  parseComments,
} from "../../lib/latexComments"
import {
  LatexCompiler,
  type LatexFile,
  findMissingPackages,
} from "../../lib/latexCompiler"
import {
  type MappedPath,
  type ProjectFile,
  TEXT_EXT,
  ext,
  loadCalkitComponents,
  loadLatexProject,
  loadsCalkit,
  mappedPaths,
} from "../../lib/latexProject"
import { fetchTree, newBudget } from "../../lib/projectFiles"
import { trimForSave } from "../../lib/strings"
import { ArtifactCompareModal } from "../Common/ArtifactCompareModal"
import CodeEditorPane from "../Common/CodeEditorPane"
import CommentsPanel, { type PanelComment } from "../Common/CommentsPanel"
import DiscardChangesDialog from "../Common/DiscardChangesDialog"
import PdfDocumentViewer from "../Common/PdfDocumentViewer"
import PathPicker from "../Releases/PathPicker"
import ComponentModal, { type ComponentTarget } from "./ComponentModal"

interface LatexEditorProps {
  isOpen: boolean
  onClose: () => void
  ownerName: string
  projectName: string
  texPath: string
  // The publication's pipeline-stage deps, if any — used to load figures and
  // other inputs that live outside the .tex's own directory.
  deps?: string[] | null
  // The publication's build stage, which a mapped path is wired into.
  stage?: string | null
  // Whether the comment threads in the source are showing, kept in the URL
  // by the caller
  commentsOpen?: boolean
  onCommentsOpenChange?: (open: boolean) => void
}

// Tints comment blocks in the editor, so they read apart from the text
const commentHighlighter = ViewPlugin.fromClass(
  class {
    decorations: DecorationSet
    constructor(view: EditorView) {
      this.decorations = this.build(view)
    }
    update(u: ViewUpdate) {
      if (u.docChanged) this.decorations = this.build(u.view)
    }
    build(view: EditorView): DecorationSet {
      const doc = view.state.doc
      const builder = new RangeSetBuilder<Decoration>()
      const lines = doc.toString().split("\n")
      for (const t of parseComments(lines)) {
        for (let n = t.lineno; n < t.lineno + t.nlines; n++) {
          const from = doc.line(n).from
          builder.add(
            from,
            from,
            Decoration.line({
              class: t.resolved ? "cm-texComment cm-resolved" : "cm-texComment",
            }),
          )
        }
      }
      return builder.finish()
    }
  },
  { decorations: (v) => v.decorations },
)

// How comment blocks look in the source
const commentTheme = EditorView.theme({
  ".cm-texComment": { backgroundColor: "rgba(232, 163, 23, 0.10)" },
  ".cm-texComment.cm-resolved": { opacity: 0.6 },
})

// A thread's key in the panel: its ID, or for one without, its line
const threadKey = (t: TexThread) => t.id ?? `line:${t.lineno}`
const texExtensions = [commentHighlighter, commentTheme]

// Display a repo path relative to the main file's directory, surfacing `../`
// for files that live above the paper directory.
function relativeTo(fromDir: string, to: string): string {
  const fromParts = fromDir ? fromDir.split("/") : []
  const toParts = to.split("/")
  let i = 0
  while (
    i < fromParts.length &&
    i < toParts.length - 1 &&
    fromParts[i] === toParts[i]
  ) {
    i++
  }
  return "../".repeat(fromParts.length - i) + toParts.slice(i).join("/")
}

const LatexEditor = ({
  isOpen,
  onClose,
  ownerName,
  projectName,
  texPath,
  deps,
  stage,
  commentsOpen = false,
  onCommentsOpenChange,
}: LatexEditorProps) => {
  const { user } = useAuth()
  // Files are keyed by their full repo path so relative refs (e.g.
  // \includegraphics{../figures/x.png}) resolve against the real layout.
  const viewRef = useRef<EditorView | null>(null)
  const contentRef = useRef<HTMLElement | null>(null)
  // Set when closing on purpose, so leaving isn't asked about again
  const leavingRef = useRef(false)
  const paperDir = texPath.includes("/")
    ? texPath.slice(0, texPath.lastIndexOf("/"))
    : ""
  const compilerRef = useRef<LatexCompiler | null>(null)
  const buffersRef = useRef<Map<string, string>>(new Map())
  // Base (last-reconciled) content per text file — the common ancestor for
  // 3-way merging in others' concurrent changes without losing local edits.
  const baseBuffersRef = useRef<Map<string, string>>(new Map())
  const baseShaRef = useRef<string | null>(null)
  const binariesRef = useRef<Map<string, Uint8Array>>(new Map())
  // Text files the pipeline produces: compiled with, but never edited or saved.
  const generatedRef = useRef<Set<string>>(new Set())
  // What calkit.sty's commands include, fetched once, by project path
  const calkitCopiesRef = useRef<Map<string, ProjectFile | null>>(new Map())
  const initializedRef = useRef(false)
  const compilingRef = useRef(false)
  const pendingCompileRef = useRef(false)
  const compileTimerRef = useRef<number | null>(null)
  // Mirror of the latest pdfUrl so the unmount cleanup can revoke the current
  // object URL (an effect with an empty dep array would capture the initial
  // null and leak the blob).
  const pdfUrlRef = useRef<string | null>(null)
  const commitInputRef = useRef<HTMLInputElement>(null)
  const showToast = useCustomToast()
  const queryClient = useQueryClient()
  const logPanel = useDisclosure()
  const commitModal = useDisclosure()
  const discardDialog = useDisclosure()
  // A project figure, table, or result the preview links to, opened over
  // the editor rather than in a new tab, as the viewer does
  const [figurePath, setFigurePath] = useState<string | null>(null)
  const [component, setComponent] = useState<ComponentTarget | null>(null)
  const openProjectLink = (href: string) => {
    let url: URL
    try {
      url = new URL(href, window.location.href)
    } catch {
      return false
    }
    const [, owner, project, page] = url.pathname.split("/")
    const path = url.searchParams.get("path")
    if (
      !path ||
      owner?.toLowerCase() !== ownerName.toLowerCase() ||
      project?.toLowerCase() !== projectName.toLowerCase() ||
      !["figures", "tables", "results"].includes(page)
    )
      return false
    mixpanel.track("Opened component from PDF", {
      project: `${ownerName}/${projectName}`,
      doc_path: texPath,
      kind: page,
    })
    if (page === "figures") setFigurePath(path)
    else setComponent({ path })
    return true
  }
  const [textPaths, setTextPaths] = useState<string[]>([])
  const [activePath, setActivePath] = useState<string>(texPath)
  const [mainPath, setMainPath] = useState<string>(texPath)
  const [ready, setReady] = useState(false)
  const [dirty, setDirty] = useState<Set<string>>(new Set())
  const dirtyRef = useRef(dirty)
  dirtyRef.current = dirty
  const [log, setLog] = useState("")
  const [status, setStatus] = useState("")
  const [pdfUrl, setPdfUrl] = useState<string | null>(null)
  const [compiling, setCompiling] = useState(false)
  const [autoCompile, setAutoCompile] = useState(true)
  // Pre-filled so saving is one keystroke away and the history stays
  // readable for anyone who doesn't stop to write one.
  const defaultMessage = `Update ${texPath}`
  const [commitMessage, setCommitMessage] = useState(defaultMessage)
  // Concurrent-editing: origin advanced past what we loaded, and files that
  // came back with conflict markers from the last pull. mergeNonce forces the
  // CodeMirror pane to remount with merged content.
  const [updatesAvailable, setUpdatesAvailable] = useState(false)
  const [pulling, setPulling] = useState(false)
  const [conflicts, setConflicts] = useState<Set<string>>(new Set())
  const [mergeNonce, setMergeNonce] = useState(0)
  // Bumped on every edit, so the comment threads are read again from the
  // source
  const [docVersion, setDocVersion] = useState(0)
  const [showResolvedComments, setShowResolvedComments] = useState(false)

  // What map-paths stages copy into the paper's directory, so a mapping
  // can be undone from here as well as made.
  const pipelineQuery = useQuery({
    queryKey: ["projects", ownerName, projectName, "pipeline", undefined],
    queryFn: () =>
      ProjectsService.getProjectPipeline({
        owner_name: ownerName,
        project_name: projectName,
      }).then((response) => response.data),
    enabled: isOpen,
  })
  const mapped = useMemo(
    () => mappedPaths(pipelineQuery.data?.calkit_yaml, paperDir),
    [pipelineQuery.data?.calkit_yaml, paperDir],
  )
  const { data: projectFiles } = useQuery({
    queryKey: ["projects", ownerName, projectName, "latex-project", texPath],
    queryFn: () => loadLatexProject(ownerName, projectName, texPath, deps),
    enabled: isOpen,
    staleTime: 0,
  })

  useEffect(() => {
    if (!projectFiles || initializedRef.current) {
      return
    }
    initializedRef.current = true
    const texts: string[] = []
    for (const f of projectFiles) {
      if (f.kind === "text") {
        buffersRef.current.set(f.path, f.text ?? "")
        baseBuffersRef.current.set(f.path, f.text ?? "")
        // A file the pipeline writes (e.g. copied in by a map-paths stage) is
        // needed to compile but isn't editable: committing to its path would
        // put content where the next pipeline run overwrites it.
        if (f.generated) {
          generatedRef.current.add(f.path)
        } else {
          texts.push(f.path)
        }
      } else if (f.bytes) {
        binariesRef.current.set(f.path, f.bytes)
      }
    }
    texts.sort()
    // Resolve the main file robustly: prefer the publication's path if it is a
    // real root document (has both \documentclass and \begin{document}, so a
    // short stub/wrapper isn't picked), else the first such .tex.
    const looksMain = (p: string) => {
      const c = buffersRef.current.get(p) ?? ""
      return c.includes("\\documentclass") && c.includes("\\begin{document}")
    }
    let main = texPath
    if (!texts.includes(main) || !looksMain(main)) {
      main = texts.find(looksMain) ?? texts[0] ?? texPath
    }
    setTextPaths(texts)
    setMainPath(main)
    setActivePath(main)
    setReady(true)
  }, [projectFiles, texPath])

  useEffect(() => {
    pdfUrlRef.current = pdfUrl
  }, [pdfUrl])

  // Usage analytics: one event per time the editor is opened.
  useEffect(() => {
    if (isOpen) {
      mixpanel.track("Opened LaTeX editor", {
        project: `${ownerName}/${projectName}`,
        tex_path: texPath,
      })
    }
  }, [isOpen, ownerName, projectName, texPath])

  useEffect(() => {
    return () => {
      if (compileTimerRef.current) {
        window.clearTimeout(compileTimerRef.current)
      }
      compilerRef.current?.terminate()
      compilerRef.current = null
      if (pdfUrlRef.current) {
        URL.revokeObjectURL(pdfUrlRef.current)
      }
    }
  }, [])

  // Mapping a path: copies land under the paper's directory at the source's name,
  // which is where \\includegraphics{figures/x.png} expects them. The bytes
  // go straight into the editor so the preview has them now; the stage
  // makes the same copies on the next pipeline run.
  const [mapping, setMapping] = useState(false)
  const mapPath = async (src: string) => {
    const name = src.split("/").pop() ?? src
    const dest = paperDir ? `${paperDir}/${name}` : name
    if (src === dest || src.startsWith(`${paperDir}/`)) {
      showToast(
        "Already in the paper's directory",
        `${src} can be referenced as is.`,
        "success",
      )
      return
    }
    setMapping(true)
    mixpanel.track("Mapped path into LaTeX editor", {
      isDir: !ext(src),
    })
    try {
      const problems: string[] = []
      const files = await fetchTree(
        ownerName,
        projectName,
        src,
        newBudget(),
        setStatus,
        problems,
      )
      const added: string[] = []
      for (const file of files) {
        const target = dest + file.path.slice(src.length)
        if (TEXT_EXT.has(ext(target))) {
          const text = new TextDecoder().decode(file.data)
          buffersRef.current.set(target, text)
          baseBuffersRef.current.set(target, text)
          generatedRef.current.add(target)
          added.push(target)
        } else {
          binariesRef.current.set(target, file.data)
        }
      }
      if (added.length) {
        setTextPaths((current) => [...current, ...added].sort())
      }
      setStatus("")
      const stageResp = await ProjectsService.postProjectMapPaths({
        owner_name: ownerName,
        project_name: projectName,
        mapPathsPost: {
          paths: [{ src, dest }],
          target_stage: stage ?? null,
        },
      }).then((response) => response.data)
      queryClient.invalidateQueries({
        queryKey: ["projects", ownerName, projectName, "pipeline"],
      })
      showToast(
        `Mapped ${src}`,
        `It's at ${dest} here and copied there by stage ${stageResp.name} ` +
          "on each pipeline run." +
          (problems.length ? ` Not loaded: ${problems.join("; ")}` : ""),
        problems.length ? "error" : "success",
      )
      if (autoCompile) scheduleCompile()
    } catch (e) {
      handleError(e as AxiosError, showToast)
    } finally {
      setMapping(false)
    }
  }
  const removeMappedPath = async (entry: MappedPath) => {
    mixpanel.track("Removed mapped path from LaTeX editor")
    try {
      await ProjectsService.deleteProjectMapPaths({
        owner_name: ownerName,
        project_name: projectName,
        stage_name: entry.stage,
        src: entry.src,
        dest: entry.dest,
        target_stage: stage ?? null,
      })
      const under = (p: string) =>
        p === entry.dest || p.startsWith(`${entry.dest}/`)
      for (const p of [...buffersRef.current.keys()].filter(under)) {
        buffersRef.current.delete(p)
        baseBuffersRef.current.delete(p)
        generatedRef.current.delete(p)
      }
      for (const p of [...binariesRef.current.keys()].filter(under)) {
        binariesRef.current.delete(p)
      }
      setTextPaths((current) => current.filter((p) => !under(p)))
      queryClient.invalidateQueries({
        queryKey: ["projects", ownerName, projectName, "pipeline"],
      })
      showToast(
        `Removed ${entry.src}`,
        `Stage ${entry.stage} no longer copies it.`,
        "success",
      )
      if (autoCompile) scheduleCompile()
    } catch (e) {
      handleError(e as AxiosError, showToast)
    }
  }
  const compile = async (trigger: "manual" | "auto" = "manual") => {
    // Serialize compiles; if one is requested while another runs, recompile
    // once it finishes (so the preview reflects the latest edits).
    if (compilingRef.current) {
      pendingCompileRef.current = true
      return
    }
    compilingRef.current = true
    setCompiling(true)
    setLog("")
    setStatus("Compiling…")
    const startedAt = performance.now()
    let succeeded = false
    try {
      if (!compilerRef.current) {
        compilerRef.current = new LatexCompiler({
          onLog: (line) => setLog((l) => `${l}${line}\n`),
        })
      }
      const contents = new Map<string, string | Uint8Array>()
      for (const [path, text] of buffersRef.current) {
        contents.set(path, text)
      }
      for (const [path, bytes] of binariesRef.current) {
        contents.set(path, bytes)
      }
      // What calkit.sty's commands include, which isn't committed, read
      // from the editor's text so a new command works before it's saved.
      // Calkit's calkit.sty replaces any committed copy.
      if (loadsCalkit(buffersRef.current.values())) {
        try {
          const { files: components, problems } = await loadCalkitComponents(
            ownerName,
            projectName,
            mainPath,
            Object.fromEntries(buffersRef.current),
            calkitCopiesRef.current,
          )
          for (const f of components) {
            contents.set(
              f.path,
              f.kind === "text" ? f.text ?? "" : f.bytes ?? new Uint8Array(),
            )
          }
          for (const problem of problems) {
            setLog((l) => `${l}Calkit: ${problem}; it will print as ??\n`)
          }
        } catch (e) {
          setLog(
            (l) =>
              `${l}Calkit: couldn't bring in what calkit.sty includes: ${e}\n`,
          )
        }
      }
      const files: LatexFile[] = [...contents].map(([path, c]) => ({
        path,
        contents: c,
      }))
      const result = await compilerRef.current.compile(files, mainPath)
      // exit_code can be 0 with an empty PDF (busytex returns an empty array
      // when no PDF was written) — treat that as a failure, not a blank preview.
      // A PDF with errors behind it still shows, the way Overleaf does;
      // the status and log say what went wrong.
      if (result.pdf && result.pdf.byteLength > 0) {
        const pdfBytes = new Uint8Array(result.pdf)
        const blob = new Blob([pdfBytes], { type: "application/pdf" })
        setPdfUrl((prev) => {
          if (prev) {
            URL.revokeObjectURL(prev)
          }
          return URL.createObjectURL(blob)
        })
        setStatus(
          result.exitCode === 0
            ? "Compiled ✓"
            : "Compiled with errors (see log)",
        )
        setLog(result.log)
        // Counted as a success for tracking only when TeX was happy too
        succeeded = result.exitCode === 0
      } else {
        const missing = findMissingPackages(result.log)
        setStatus(
          missing.length > 0
            ? `Missing from the in-browser TeX bundle: ${missing.join(", ")}`
            : result.exitCode === 0
              ? "Compiled, but no PDF was produced — see log"
              : `Compile failed (exit ${result.exitCode})`,
        )
        setLog(result.log)
        logPanel.onOpen()
      }
    } catch (e) {
      setStatus("Engine error")
      setLog(String(e))
      logPanel.onOpen()
    } finally {
      compilingRef.current = false
      setCompiling(false)
      mixpanel.track("Compiled LaTeX preview", {
        project: `${ownerName}/${projectName}`,
        trigger,
        succeeded,
        seconds: Math.round((performance.now() - startedAt) / 1000),
      })
      if (pendingCompileRef.current) {
        pendingCompileRef.current = false
        compile(trigger)
      }
    }
  }

  const scheduleCompile = () => {
    if (!autoCompile) {
      return
    }
    if (compileTimerRef.current) {
      window.clearTimeout(compileTimerRef.current)
    }
    compileTimerRef.current = window.setTimeout(() => compile("auto"), 1500)
  }

  const markDirty = (path: string, text: string) => {
    buffersRef.current.set(path, text)
    setDocVersion((v) => v + 1)
    setDirty((d) => (d.has(path) ? d : new Set(d).add(path)))
    // Clear the conflict flag once the user has removed the markers.
    setConflicts((c) => {
      if (!c.has(path) || text.includes("<<<<<<<")) {
        return c
      }
      const next = new Set(c)
      next.delete(path)
      return next
    })
    scheduleCompile()
  }

  // The comment threads in the file being edited, read from it again on
  // every edit
  // biome-ignore lint/correctness/useExhaustiveDependencies: ready, docVersion, and mergeNonce say the buffer was loaded or changed
  const threads = useMemo(
    () =>
      activePath.endsWith(".tex")
        ? parseComments(
            (buffersRef.current.get(activePath) ?? "").split("\n"),
            activePath,
          )
        : [],
    [activePath, ready, docVersion, mergeNonce],
  )
  const panelComments: PanelComment[] = threads.flatMap((t) =>
    t.entries.map((e, i) => ({
      id: i ? `${threadKey(t)}#${i}` : threadKey(t),
      parentId: i ? threadKey(t) : null,
      authorName: e.author,
      comment: e.text,
      created: e.date,
      resolved: t.resolved ? "resolved" : null,
      externalUrl: i ? null : t.issue,
      hasHighlight: !i && !t.detached,
      highlightText: i ? null : t.highlight,
      detached: t.detached,
    })),
  )
  // A comment is an edit to the source like any other: it can be undone,
  // and it's committed when the source is saved. Only what changed is
  // replaced, so the undo history stays tidy.
  const applyLines = (next: string[]) => {
    const view = viewRef.current
    if (!view) return
    const a = view.state.doc.toString()
    const b = next.join("\n")
    let start = 0
    while (start < a.length && start < b.length && a[start] === b[start]) {
      start++
    }
    let end = 0
    while (
      end < a.length - start &&
      end < b.length - start &&
      a[a.length - 1 - end] === b[b.length - 1 - end]
    ) {
      end++
    }
    view.dispatch({
      changes: {
        from: start,
        to: a.length - end,
        insert: b.slice(start, b.length - end),
      },
    })
  }
  const newEntry = (text: string) => ({
    author: user?.full_name || user?.github_username || user?.email || "",
    email: user?.email ?? null,
    date: commentDate(),
    text,
  })
  // A thread above the paragraph the cursor is in, on what's selected
  const postComment = (body: string) => {
    const view = viewRef.current
    if (!view) return
    const doc = view.state.doc
    const lines = doc.toString().split("\n")
    const sel = view.state.selection.main
    const line = doc.lineAt(sel.from).number
    const selected = view.state
      .sliceDoc(sel.from, sel.to)
      .replace(/\s+/g, " ")
      .trim()
    // It's the highlight when it reads the same in the PDF, i.e., has no
    // LaTeX in it
    const highlight = selected && !/[\\{}$%~]/.test(selected) ? selected : null
    const start = paragraphStart(lines, line)
    if (start === null) {
      showToast(
        "Nowhere to comment",
        "Put the cursor in a paragraph to comment on it.",
        "error",
      )
      return
    }
    // Which time the highlight appears in its paragraph
    const before = view.state
      .sliceDoc(doc.line(start).from, sel.from)
      .replace(/\s+/g, " ")
    const occ = highlight ? before.split(highlight).length - 1 : 0
    applyLines(
      addComment(lines, line, {
        entries: [newEntry(body)],
        highlight,
        occ,
        resolved: false,
        id: newCommentId(),
        issue: null,
        attrs: [],
      }),
    )
  }
  const changeThread = (key: string, change: (t: TexThread) => TexThread) => {
    const view = viewRef.current
    if (!view) return
    const lines = view.state.doc.toString().split("\n")
    const thread = parseComments(lines, activePath).find(
      (t) => threadKey(t) === key,
    )
    if (thread) applyLines(editComment(lines, thread, change))
  }
  // Show the paragraph a thread is about
  const goToThread = (key: string) => {
    const view = viewRef.current
    const thread = threads.find((t) => threadKey(t) === key)
    if (!view || !thread) return
    const n = Math.min(thread.lineno + thread.nlines, view.state.doc.lines)
    view.dispatch({
      selection: { anchor: view.state.doc.line(n).from },
      scrollIntoView: true,
    })
    view.focus()
  }
  const openComments = threads.filter((t) => !t.resolved).length

  const saveMutation = useMutation({
    mutationFn: async (message: string) => {
      // Whether trimming rewrote anything, so the panes are only remounted
      // (losing the caret and scroll position) when there is actually
      // something different to show.
      let trimmed = false
      for (const repoPath of dirtyRef.current) {
        // Tidied the way the repo's hooks would, so a save doesn't land a
        // diff that gets rewritten later. The buffer is updated to match, so
        // what's on screen is what was committed.
        const typed = buffersRef.current.get(repoPath) ?? ""
        const text = trimForSave(typed, baseBuffersRef.current.get(repoPath))
        if (text !== typed) {
          trimmed = true
        }
        buffersRef.current.set(repoPath, text)
        // Skip files already identical to origin (nothing to commit), so one
        // unchanged file doesn't fail the whole save with a "not different"
        // error from the backend.
        if (text === baseBuffersRef.current.get(repoPath)) {
          continue
        }
        const file = new File([text], repoPath.split("/").pop() || repoPath, {
          type: "text/plain",
        })
        await ProjectsService.putProjectContents({
          owner_name: ownerName,
          project_name: projectName,
          path: repoPath,
          "content-length": file.size,
          bodyProjectsPutProjectContents: { file, message: message || null },
        }).then((response) => response.data)
      }
      return trimmed
    },
    onSuccess: async (trimmed) => {
      // Our just-saved content is now the committed baseline. Advance the base
      // buffers and the remote-head marker to it so the poll doesn't flag our
      // own push as an update to pull. Do this before clearing dirty so we
      // still know which files we saved.
      for (const repoPath of dirtyRef.current) {
        baseBuffersRef.current.set(
          repoPath,
          buffersRef.current.get(repoPath) ?? "",
        )
      }
      const sha = await fetchRemoteHead()
      if (sha) {
        baseShaRef.current = sha
      }
      setUpdatesAvailable(false)
      setDirty(new Set())
      setCommitMessage(defaultMessage)
      commitModal.onClose()
      // Show the trimmed text if trimming changed anything, so the pane
      // isn't left displaying whitespace that wasn't committed. Remounting
      // resets the caret and scroll position, so don't do it otherwise.
      if (trimmed) {
        setMergeNonce((n) => n + 1)
      }
      showToast("Saved", "Your changes were committed.", "success")
      mixpanel.track("Saved LaTeX changes", {
        project: `${ownerName}/${projectName}`,
        file_count: dirtyRef.current.size,
      })
      // Fire-and-forget: the save already succeeded, and this never rejects.
      void refreshProjectContents(ownerName, projectName, queryClient)
    },
    onError: (err: AxiosError) => {
      handleError(err, showToast)
    },
  })

  // Concurrent editing: detect others' pushes and 3-way merge them in.
  const fetchRemoteHead = async (): Promise<string | null> => {
    try {
      const head = await ProjectsService.getProjectGitRemoteHead({
        owner_name: ownerName,
        project_name: projectName,
      }).then((response) => response.data)
      return head.sha ?? null
    } catch {
      return null
    }
  }

  // Record the loaded commit, then poll origin for others' pushes.
  useEffect(() => {
    if (!ready || !isOpen) {
      return
    }
    let cancelled = false
    fetchRemoteHead().then((sha) => {
      if (!cancelled && sha) {
        baseShaRef.current = sha
      }
    })
    const timer = window.setInterval(async () => {
      const sha = await fetchRemoteHead()
      if (
        !cancelled &&
        sha &&
        baseShaRef.current &&
        sha !== baseShaRef.current
      ) {
        setUpdatesAvailable(true)
      }
    }, 20000)
    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ready, isOpen])

  // Pull others' changes and 3-way merge them into the buffers, preserving
  // local edits. Clean merges apply silently; overlaps get conflict markers.
  const pullUpdates = async () => {
    if (pulling) {
      return
    }
    setPulling(true)
    setStatus("Pulling latest changes…")
    calkitCopiesRef.current.clear()
    try {
      const files = await loadLatexProject(
        ownerName,
        projectName,
        texPath,
        deps,
        { fresh: true },
      )
      const nextConflicts = new Set<string>()
      const newTexts: string[] = []
      let merged = 0
      for (const f of files) {
        if (f.kind !== "text") {
          if (f.bytes) {
            binariesRef.current.set(f.path, f.bytes)
          }
          continue
        }
        const remote = f.text ?? ""
        if (f.generated && !dirtyRef.current.has(f.path)) {
          // Not editable, so there's nothing to merge — just take the latest.
          // A file that loaded as editable can come back generated (its own
          // read failed and we fell back to the map-paths source), so one
          // with unsaved edits goes through the merge below instead of having
          // them silently replaced.
          buffersRef.current.set(f.path, remote)
          baseBuffersRef.current.set(f.path, remote)
          generatedRef.current.add(f.path)
          continue
        }
        const base = baseBuffersRef.current.get(f.path)
        const local = buffersRef.current.get(f.path)
        if (base === undefined || local === undefined) {
          buffersRef.current.set(f.path, remote)
          baseBuffersRef.current.set(f.path, remote)
          newTexts.push(f.path)
        } else if (local === base) {
          buffersRef.current.set(f.path, remote)
          baseBuffersRef.current.set(f.path, remote)
        } else if (remote !== base) {
          const r = diff3Merge(
            local.split("\n"),
            base.split("\n"),
            remote.split("\n"),
            {
              excludeFalseConflicts: true,
              label: { a: "You (unsaved)", b: "Latest from others" },
            },
          )
          const mergedText = r.result.join("\n")
          buffersRef.current.set(f.path, mergedText)
          baseBuffersRef.current.set(f.path, remote)
          if (r.conflict) {
            nextConflicts.add(f.path)
            setDirty((d) => new Set(d).add(f.path))
          } else if (mergedText === remote) {
            // The merge resolved to exactly origin's content, so there's
            // nothing left to save. Drop any stale dirty flag, otherwise Save
            // would try to commit an unchanged file and the backend rejects it.
            setDirty((d) => {
              if (!d.has(f.path)) {
                return d
              }
              const next = new Set(d)
              next.delete(f.path)
              return next
            })
            merged++
          } else {
            // Local edits survived on top of others' changes: still unsaved.
            setDirty((d) => new Set(d).add(f.path))
            merged++
          }
        }
        // else: only local changed (remote unchanged) — keep local edits.
      }
      if (newTexts.length > 0) {
        setTextPaths((prev) => [...new Set([...prev, ...newTexts])].sort())
      }
      const sha = await fetchRemoteHead()
      if (sha) {
        baseShaRef.current = sha
      }
      setConflicts(nextConflicts)
      setUpdatesAvailable(false)
      setMergeNonce((n) => n + 1)
      setStatus("")
      if (nextConflicts.size > 0) {
        showToast(
          "Pulled with conflicts",
          `${nextConflicts.size} file(s) need conflict resolution (see <<<<<<< markers).`,
          "error",
        )
      } else {
        showToast(
          "Up to date",
          merged > 0
            ? `Merged others' changes into ${merged} file(s).`
            : "Loaded the latest changes.",
          "success",
        )
        if (autoCompile) {
          compile("auto")
        }
      }
    } catch (e) {
      showToast("Pull failed", String(e), "error")
      setStatus("")
    } finally {
      setPulling(false)
    }
  }

  // Ctrl/Cmd+S, Cmd+Enter in the editor, and the Save button all ask for a
  // commit message before saving.
  const requestSave = () => {
    if (saveMutation.isPending) {
      return
    }
    // Block saving while unresolved conflict markers remain in any buffer.
    const unresolved = [...dirtyRef.current].filter((p) =>
      (buffersRef.current.get(p) ?? "").includes("<<<<<<<"),
    )
    if (unresolved.length > 0) {
      showToast(
        "Resolve conflicts first",
        `Remove the conflict markers (<<<<<<<) in: ${unresolved.join(", ")}`,
        "error",
      )
      return
    }
    if (dirtyRef.current.size > 0) {
      commitModal.onOpen()
    }
  }

  useEffect(() => {
    if (ready && autoCompile) {
      compile("auto")
    }
    // Compile once on launch when auto-compile is on.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ready])

  // Cmd/Ctrl+S here, not in an editor opened over this one, which saves
  // its own file
  useEffect(() => {
    if (!isOpen) {
      return
    }
    leavingRef.current = false
    const handler = (e: KeyboardEvent) => {
      if (!((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "s")) return
      const target = e.target as Node | null
      if (target !== document.body && !contentRef.current?.contains(target)) {
        return
      }
      e.preventDefault()
      requestSave()
    }
    document.addEventListener("keydown", handler, true)
    return () => document.removeEventListener("keydown", handler, true)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isOpen])

  // Leaving by the browser's back button, or reloading the page, asks
  // first too, unless the editor stays open, e.g., comments toggled
  const blocker = useBlocker({
    shouldBlockFn: ({ current, next }) =>
      !leavingRef.current &&
      dirtyRef.current.size > 0 &&
      (next.pathname !== current.pathname ||
        !(next.search as { editor_open?: boolean }).editor_open),
    enableBeforeUnload: () => !leavingRef.current && dirtyRef.current.size > 0,
    disabled: !isOpen,
    withResolver: true,
  })

  const close = () => {
    leavingRef.current = true
    onClose()
  }

  const handleClose = () => {
    if (dirty.size > 0) {
      discardDialog.onOpen()
      return
    }
    close()
  }

  const mainDir = mainPath.includes("/")
    ? mainPath.slice(0, mainPath.lastIndexOf("/"))
    : ""
  const displayPath = (p: string) => relativeTo(mainDir, p)

  return (
    <>
      <Modal
        isOpen={isOpen}
        onClose={handleClose}
        size="full"
        motionPreset="none"
        // Esc closes it only when the source didn't use it, e.g., to close
        // its search
        closeOnEsc={false}
      >
        <ModalOverlay />
        <ModalContent
          ref={contentRef}
          onKeyDown={(e) => {
            if (e.key === "Escape" && !e.nativeEvent.defaultPrevented) {
              handleClose()
            }
          }}
        >
          <Flex align="center" gap={3} px={4} py={2} borderBottomWidth="1px">
            <Text fontWeight="bold">{displayPath(activePath || mainPath)}</Text>
            {dirty.size > 0 && (
              <Badge colorScheme="orange" variant="subtle">
                {dirty.size} unsaved
              </Badge>
            )}
            {conflicts.size > 0 && (
              <Badge colorScheme="red" variant="solid">
                {conflicts.size} conflict{conflicts.size > 1 ? "s" : ""}
              </Badge>
            )}
            {updatesAvailable && (
              <Button
                size="sm"
                colorScheme="blue"
                variant="solid"
                onClick={pullUpdates}
                isLoading={pulling}
                title="Someone else pushed changes. Pull and merge them in."
              >
                ↻ Pull updates
              </Button>
            )}
            <Button
              size="sm"
              variant="primary"
              onClick={() => compile("manual")}
              isLoading={compiling}
              isDisabled={!ready}
            >
              Compile preview
            </Button>
            <HStack spacing={1}>
              <Switch
                id="auto-compile"
                size="sm"
                isChecked={autoCompile}
                onChange={(e) => setAutoCompile(e.target.checked)}
              />
              <FormLabel htmlFor="auto-compile" m={0} fontSize="sm">
                Auto
              </FormLabel>
            </HStack>
            <Button
              size="sm"
              onClick={requestSave}
              isLoading={saveMutation.isPending}
              isDisabled={dirty.size === 0}
            >
              Save
            </Button>
            <Text fontSize="xs" color="ui.dim" whiteSpace="nowrap">
              <Kbd>⌘</Kbd>+<Kbd>Enter</Kbd> to save
            </Text>
            <Button size="sm" variant="ghost" onClick={logPanel.onToggle}>
              {logPanel.isOpen ? "Hide log" : "Show log"}
            </Button>
            <Button
              size="sm"
              variant={commentsOpen ? "solid" : "ghost"}
              onClick={() => onCommentsOpenChange?.(!commentsOpen)}
              isDisabled={!activePath.endsWith(".tex")}
            >
              Comments{openComments ? ` (${openComments})` : ""}
            </Button>
            <Text fontSize="sm" color="ui.dim">
              {status}
            </Text>
            <Box flex="1" />
            <Text fontSize="xs" color="ui.dim">
              Draft preview (run pipeline to generate official PDF)
            </Text>
            {/* Courtesy credit + source pointer for the in-browser engine.
                busytex (MIT) + TeX Live; see public/tex/LICENSE-busytex. */}
            <Link
              href="https://github.com/busytex/busytex"
              isExternal
              fontSize="xs"
              color="ui.dim"
              mx={3}
            >
              LaTeX by busytex + TeX Live
            </Link>
            <ModalCloseButton position="static" />
          </Flex>
          <ModalBody p={0} overflow="hidden">
            {!ready ? (
              <Flex height="calc(100vh - 49px)" align="center" justify="center">
                <Spinner />
              </Flex>
            ) : (
              <Flex height="calc(100vh - 49px)">
                <Box
                  width="220px"
                  borderRightWidth="1px"
                  overflowY="auto"
                  p={2}
                  flexShrink={0}
                >
                  <Flex align="center" mb={1} px={1}>
                    <Text fontSize="xs" color="ui.dim">
                      Files
                    </Text>
                    {/* Bring a file or folder from elsewhere in the project
                        into the paper's directory: here, for the preview,
                        and as a map-paths stage, for the pipeline. */}
                    <PathPicker
                      ownerName={ownerName}
                      projectName={projectName}
                      value=""
                      allowFolders
                      onChange={(path) => {
                        if (path) mapPath(path)
                      }}
                      trigger={
                        <IconButton
                          aria-label="Map a file or folder from the project into the paper"
                          icon={<FaPlus fontSize="9px" />}
                          size="xs"
                          variant="primary"
                          height="16px"
                          minW="16px"
                          ml={1.5}
                          isLoading={mapping}
                        />
                      }
                    />
                  </Flex>
                  <VStack align="stretch" spacing={0}>
                    {textPaths.map((p) => (
                      <Button
                        key={p}
                        size="xs"
                        variant={p === activePath ? "solid" : "ghost"}
                        justifyContent="flex-start"
                        fontWeight={p === mainPath ? "bold" : "normal"}
                        color={conflicts.has(p) ? "red.500" : undefined}
                        onClick={() => setActivePath(p)}
                        title={
                          conflicts.has(p)
                            ? "Has merge conflicts to resolve"
                            : undefined
                        }
                      >
                        {conflicts.has(p) ? "⚠ " : dirty.has(p) ? "• " : ""}
                        {displayPath(p)}
                      </Button>
                    ))}
                    {/* Read-only inputs: binaries (figures) and anything the
                        pipeline generates, which is compiled with but not
                        editable here. */}
                    {[...binariesRef.current.keys(), ...generatedRef.current]
                      .sort()
                      .map((p) => (
                        <Text
                          key={p}
                          fontSize="xs"
                          color="ui.dim"
                          px={3}
                          py={1}
                          isTruncated
                          title={
                            generatedRef.current.has(p)
                              ? "Generated by the pipeline — not editable here"
                              : undefined
                          }
                        >
                          {displayPath(p)}
                        </Text>
                      ))}
                  </VStack>
                  {mapped.length ? (
                    <>
                      <Text fontSize="xs" color="ui.dim" mt={3} mb={1} px={1}>
                        Mapped paths
                      </Text>
                      <VStack align="stretch" spacing={0}>
                        {mapped.map((entry) => (
                          <Flex
                            key={`${entry.stage}:${entry.src}:${entry.dest}`}
                            align="center"
                            px={1}
                            py={0.5}
                          >
                            <Text
                              fontSize="xs"
                              isTruncated
                              flex={1}
                              title={`${entry.src} → ${entry.dest} (stage ${entry.stage})`}
                            >
                              {/* map-paths notation, from the paper's
                                  directory: ../figures->figures */}
                              {relativeTo(paperDir, entry.src)}
                              {"->"}
                              {relativeTo(paperDir, entry.dest)}
                            </Text>
                            <IconButton
                              aria-label={`Stop mapping ${entry.src}`}
                              icon={<FaTimes fontSize="9px" />}
                              size="xs"
                              variant="ghost"
                              height="16px"
                              minW="16px"
                              onClick={() => removeMappedPath(entry)}
                            />
                          </Flex>
                        ))}
                      </VStack>
                    </>
                  ) : null}
                </Box>
                <Box flex="1" borderRightWidth="1px" minW={0}>
                  <CodeEditorPane
                    key={`${activePath}:${mergeNonce}`}
                    initialDoc={buffersRef.current.get(activePath) ?? ""}
                    path={activePath}
                    viewRef={viewRef}
                    onChange={(text) => markDirty(activePath, text)}
                    onModEnter={requestSave}
                    extensions={
                      activePath.endsWith(".tex") ? texExtensions : undefined
                    }
                  />
                </Box>
                <Box flex="1" minW={0} position="relative" bg="blackAlpha.50">
                  {pdfUrl ? (
                    <PdfDocumentViewer
                      url={pdfUrl}
                      source="latex-editor-preview"
                      onLinkClick={openProjectLink}
                      allowDownload={false}
                      downloadDisabledHint="This is a live preview and its figures may be stale. Run the pipeline to generate the official PDF with all figures up to date."
                    />
                  ) : (
                    <Flex
                      height="100%"
                      align="center"
                      justify="center"
                      direction="column"
                      gap={2}
                      color="ui.dim"
                    >
                      <Text>No preview yet.</Text>
                      <Text fontSize="sm">
                        Click "Compile preview" to render the PDF.
                      </Text>
                    </Flex>
                  )}
                  {/* Overlay rather than replacing the preview, so the last
                      rendered PDF stays visible (and keeps its scroll
                      position) while a recompile is in flight. */}
                  {compiling && (
                    <Flex
                      position="absolute"
                      inset={0}
                      zIndex={10}
                      align="center"
                      justify="center"
                      direction="column"
                      gap={3}
                      bg="blackAlpha.300"
                      backdropFilter="blur(1px)"
                    >
                      <Spinner size="xl" thickness="3px" color="ui.main" />
                      <Text fontSize="sm" fontWeight="medium">
                        Compiling…
                      </Text>
                    </Flex>
                  )}
                  <Collapse
                    in={logPanel.isOpen}
                    style={{
                      position: "absolute",
                      bottom: 0,
                      left: 0,
                      right: 0,
                      zIndex: 20,
                    }}
                  >
                    <Box
                      maxH="40vh"
                      overflowY="auto"
                      bg="gray.900"
                      color="gray.100"
                      fontFamily="mono"
                      fontSize="xs"
                      whiteSpace="pre-wrap"
                      boxShadow="dark-lg"
                      p={2}
                    >
                      <Button
                        size="xs"
                        position="sticky"
                        top={0}
                        float="right"
                        ml={2}
                        onClick={() => {
                          navigator.clipboard
                            .writeText(log)
                            .then(() =>
                              showToast(
                                "Copied",
                                "Compile log copied to clipboard.",
                                "success",
                              ),
                            )
                            .catch(() =>
                              showToast(
                                "Copy failed",
                                "Could not access the clipboard.",
                                "error",
                              ),
                            )
                        }}
                        isDisabled={!log}
                      >
                        Copy log
                      </Button>
                      {log || "(no output)"}
                    </Box>
                  </Collapse>
                </Box>
                {commentsOpen && activePath.endsWith(".tex") && (
                  <Box
                    w="280px"
                    flexShrink={0}
                    borderLeftWidth="1px"
                    overflowY="auto"
                    p={2}
                  >
                    <CommentsPanel
                      comments={panelComments}
                      canComment
                      canResolve
                      showResolved={showResolvedComments}
                      onShowResolvedChange={setShowResolvedComments}
                      emptyText="Select text in the source, then add a comment on it."
                      onHighlightClick={(c) => goToThread(c.id)}
                      onPostComment={(body) => postComment(body)}
                      onPostReply={(parentId, body) =>
                        changeThread(parentId, (t) => ({
                          ...t,
                          entries: [...t.entries, newEntry(body)],
                        }))
                      }
                      onResolve={(id, resolved) =>
                        changeThread(id, (t) => ({ ...t, resolved }))
                      }
                    />
                  </Box>
                )}
              </Flex>
            )}
          </ModalBody>
        </ModalContent>
      </Modal>
      <Modal
        isOpen={commitModal.isOpen}
        onClose={commitModal.onClose}
        size={{ base: "sm", md: "md" }}
        isCentered
        initialFocusRef={commitInputRef}
        motionPreset="none"
      >
        <ModalOverlay />
        <ModalContent
          as="form"
          onSubmit={(e) => {
            e.preventDefault()
            saveMutation.mutate(commitMessage)
          }}
        >
          <ModalHeader>Describe your change</ModalHeader>
          <ModalCloseButton />
          <ModalBody>
            <Input
              autoComplete="off"
              ref={commitInputRef}
              value={commitMessage}
              onChange={(e) => setCommitMessage(e.target.value)}
              placeholder={defaultMessage}
            />
          </ModalBody>
          <ModalFooter gap={3}>
            <Button onClick={commitModal.onClose}>Cancel</Button>
            <Button
              variant="primary"
              type="submit"
              isLoading={saveMutation.isPending}
            >
              Save
            </Button>
          </ModalFooter>
        </ModalContent>
      </Modal>
      {figurePath && (
        <ArtifactCompareModal
          isOpen
          onClose={() => setFigurePath(null)}
          ownerName={ownerName}
          projectName={projectName}
          path={figurePath}
          kind="figure"
        />
      )}
      {component && (
        <ComponentModal
          isOpen
          onClose={() => setComponent(null)}
          ownerName={ownerName}
          projectName={projectName}
          target={component}
          onChanged={() => {}}
        />
      )}
      <DiscardChangesDialog
        isOpen={discardDialog.isOpen || blocker.status === "blocked"}
        onKeepEditing={() => {
          discardDialog.onClose()
          blocker.reset?.()
        }}
        onDiscard={() => {
          discardDialog.onClose()
          leavingRef.current = true
          if (blocker.status === "blocked") blocker.proceed()
          else close()
        }}
      />
    </>
  )
}

export default LatexEditor
