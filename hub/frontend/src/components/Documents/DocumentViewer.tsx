/**
 * A document to read and comment on, in a full-screen modal: what the
 * pipeline last built, or its source drafted in the browser when that's
 * newer or nothing's built, beside its info and comment threads.
 */
import { ExternalLinkIcon } from "@chakra-ui/icons"
import {
  Badge,
  Box,
  Button,
  ButtonGroup,
  Code,
  Flex,
  HStack,
  Heading,
  Icon,
  IconButton,
  Input,
  Link,
  Menu,
  MenuButton,
  MenuGroup,
  MenuItem,
  MenuList,
  Modal,
  ModalBody,
  ModalCloseButton,
  ModalContent,
  ModalHeader,
  ModalOverlay,
  Portal,
  Spinner,
  Stack,
  Text,
  VStack,
  useColorModeValue,
  useDisclosure,
} from "@chakra-ui/react"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import {
  Link as RouterLink,
  useNavigate,
  useSearch,
} from "@tanstack/react-router"
import type { AxiosError } from "axios"
import mixpanel from "mixpanel-browser"
import { Fragment, useEffect, useMemo, useRef, useState } from "react"
import { FaHistory, FaSync } from "react-icons/fa"
import {
  FiChevronDown,
  FiDownload,
  FiExternalLink,
  FiFile,
  FiMaximize,
  FiMinimize,
  FiShare2,
} from "react-icons/fi"
import { MdEdit } from "react-icons/md"
import { SiOverleaf } from "react-icons/si"
import Tooltip from "../Common/Tooltip"

import {
  type CommentHighlight,
  type CommentTodoPost,
  type ProjectComment,
  ProjectsService,
  type PublicationLatexDiff,
} from "../../client"
import useAuth from "../../hooks/useAuth"
import useCustomToast from "../../hooks/useCustomToast"
import type { DocumentEngine } from "../../lib/documentEngine"
import { findSelection } from "../../lib/documentEngine"
import {
  type DocCategory,
  type ListedDoc,
  PRESENTATION_KINDS,
  PUBLICATION_KINDS,
  getBuiltFormat,
  getBuiltOutput,
  getDraftEngine,
  getFormatName,
  getKindName,
  listDocuments,
} from "../../lib/documents"
import { handleError } from "../../lib/errors"
import { getTodoSecretHeaders, saveTodoSecret } from "../../lib/guestAccess"
import { commentDate } from "../../lib/latexComments"
import { classifyPublicationDeps, declaredInputs } from "../../lib/provenance"
import { decodeBase64Utf8, safeHref } from "../../lib/strings"
import { ArtifactCompareModal } from "../Common/ArtifactCompareModal"
import CommentsPanel, {
  type PanelComment,
  projectCommentToPanelComment,
} from "../Common/CommentsPanel"
import HeadingContents from "../Common/HeadingContents"
import InputsRow, { type InputLink } from "../Common/InputsRow"
import NotBuiltAlert from "../Common/NotBuiltAlert"
import type { HtmlSelection } from "../Common/SandboxedHtml"
import FileContent from "../Files/FileContent"
import PresentationView from "../Presentations/PresentationView"
import TodoModal from "../Projects/TodoModal"
import { DocumentView } from "../Publications/DocumentEditor"
import DocxReviews from "../Publications/DocxReviews"
import PdfAnnotator, {
  AddCommentTip,
  type AnnotationHighlight,
  commentToHighlight,
  latexThreadToHighlight,
  latexThreadToPanelComments,
  useLatexComments,
} from "../Publications/PdfAnnotator"
import PublicationComponents from "../Publications/PublicationComponents"
import PublicationView from "../Publications/PublicationView"
import ArtifactReleasesPanel from "../Releases/ArtifactReleasesPanel"
import GoogleDocsButtons from "./GoogleDocsButtons"

// The viewer's state in the URL, so a link opens it as it was
export interface ViewerSearch {
  // Whether the source is drafted rather than the build shown
  view?: "source" | "built"
  // The comment opened on, by its thread's ID
  comment?: string
  // Which document of a folder is open
  file?: string
  // Path of the LaTeX diff shown in place of the publication
  diff?: string
  compare_open?: boolean
  base_ref?: string
  compare_ref?: string
  compare_view?: "side-by-side" | "latex-diff" | "source"
  // Commit of the document's history shown rather than the latest
  at?: string
  // Heading or outline section scrolled to, by its title
  section?: string
}

interface Commit {
  hash: string
  short_hash: string
  summary: string
  author: string
  timestamp: string
}

const getDiffLabel = (diff: PublicationLatexDiff) =>
  diff.to_ref === "HEAD"
    ? `Changes since ${diff.from_ref}`
    : `Changes from ${diff.from_ref} to ${diff.to_ref}`

// The document of a folder that opens first, e.g., its index
export function getFirstFile(files: string[]): string | undefined {
  const top = Math.min(...files.map((f) => f.split("/").length))
  const atTop = files.filter((f) => f.split("/").length === top)
  return (
    atTop.find((f) => /\/(index|readme)\.(md|markdown|qmd)$/i.test(f)) ??
    atTop[0] ??
    files[0]
  )
}

// Comments kept on the hub for an artifact, e.g., a PDF's highlights
function useHubComments(
  ownerName: string,
  projectName: string,
  artifactType: DocCategory,
  path: string,
  gitRef: string | undefined,
  enabled: boolean,
) {
  const queryClient = useQueryClient()
  // Shared with PdfAnnotator, which shows the same comments as highlights
  const queryKey = [
    "projects",
    ownerName,
    projectName,
    "comments",
    artifactType,
    path,
  ]
  const ids = { owner_name: ownerName, project_name: projectName }
  const query = useQuery({
    queryKey,
    queryFn: () =>
      ProjectsService.getProjectComments({
        ...ids,
        artifact_type: artifactType,
        artifact_path: path,
      }).then((response) => response.data),
    enabled,
  })
  const onSuccess = () => queryClient.invalidateQueries({ queryKey })
  const track = (action: string) =>
    mixpanel.track("Commented on document", {
      project: `${ownerName}/${projectName}`,
      doc_path: path,
      action,
      kept_in: "hub",
    })
  const post = useMutation({
    mutationFn: (vars: {
      body: string
      createIssue: boolean
      // The text it's on, e.g., selected in an HTML build
      text?: string
    }) =>
      ProjectsService.postProjectComment({
        ...ids,
        projectCommentPost: {
          artifact_path: path,
          artifact_type: artifactType,
          comment: vars.body,
          create_github_issue: vars.createIssue,
          git_ref: gitRef ?? null,
          highlight: vars.text
            ? { content: { text: vars.text }, position: { kind: "text" } }
            : null,
        },
      }).then((response) => response.data),
    // Settled once the comments are back, so a spinner covers the refetch
    onSuccess: () => {
      track("add")
      return onSuccess()
    },
  })
  const reply = useMutation({
    mutationFn: (vars: { commentId: string; body: string }) =>
      ProjectsService.postProjectCommentReply({
        ...ids,
        comment_id: vars.commentId,
        commentReply: { body: vars.body },
      }).then((response) => response.data),
    onSuccess: () => {
      track("reply")
      return onSuccess()
    },
  })
  const resolve = useMutation({
    mutationFn: (vars: { commentId: string; resolved: boolean }) =>
      ProjectsService.patchProjectComment({
        ...ids,
        comment_id: vars.commentId,
        projectCommentPatch: { resolved: vars.resolved },
      }).then((response) => response.data),
    onSuccess: (_data, vars) => {
      track(vars.resolved ? "resolve" : "reopen")
      return onSuccess()
    },
  })
  return { query, post, reply, resolve }
}

// Access to comment for someone who can't write, e.g., sent a link, whose
// comments go straight into the source if trusted, or else wait on the hub
// for a writer to accept them
export interface CommentRequest {
  // Without signing in, through a link
  allowsAnyone: boolean
  // Through a link of their own, which says who they are
  personal?: boolean
  trusted: boolean
  note?: string | null
  // The to-do they answer, e.g., the ask to review
  parentNumber?: number | null
}

// A comment waiting on a writer, as the viewer shows it
interface PendingComment {
  number: number
  author: string
  text: string
  created: string
  highlight: string | null
  pdf_highlight: { [key: string]: unknown } | null
  thread_id: string | null
}

// Comment threads kept in a source file, each change committed to it after
// reading it fresh, so a comment never replaces what others pushed, or,
// from someone answering a request who can't write, held on the hub until
// a writer accepts it into the source, which writers see and accept or
// reject here
function useSourceComments(
  engine: DocumentEngine | null,
  ownerName: string,
  projectName: string,
  path: string | null,
  docPath: string,
  enabled: boolean,
  request: CommentRequest | null,
  canWrite: boolean,
) {
  const showToast = useCustomToast()
  const queryClient = useQueryClient()
  const { user } = useAuth()
  const [source, setSource] = useState<string | null>(null)
  const [reloadKey, setReloadKey] = useState(0)
  const [readKey, setReadKey] = useState(0)
  // Not signed in, and asked their name, unless the link is their own
  const anonymous =
    !user && Boolean(request?.allowsAnyone) && !request?.personal
  const [authorName, setAuthorName] = useState("")
  const [authorEmail, setAuthorEmail] = useState("")
  const getSecretHeaders = () => getTodoSecretHeaders(ownerName, projectName)
  // As it is on the default branch
  const readSource = async (): Promise<string> => {
    const item = await ProjectsService.getProjectContents({
      owner_name: ownerName,
      project_name: projectName,
      path: path!,
      ttl: 0,
    }).then((response) => response.data)
    if (item.content) return decodeBase64Utf8(item.content)
    // A large file comes as a link rather than inline
    if (item.url) {
      const response = await fetch(String(item.url))
      if (!response.ok) throw new Error(`Couldn't read ${path}`)
      return response.text()
    }
    return ""
  }
  // biome-ignore lint/correctness/useExhaustiveDependencies: reads the file it's opened on
  useEffect(() => {
    setSource(null)
    if (!enabled || !path) return
    let cancelled = false
    readSource().then(
      (text) => !cancelled && setSource(text),
      (e) => handleError(e, showToast),
    )
    return () => {
      cancelled = true
    }
  }, [enabled, ownerName, projectName, path, readKey])
  const threads = useMemo(
    () =>
      source === null || !engine
        ? { comments: [] as PanelComment[] }
        : engine.comments.list(source),
    [engine, source],
  )
  // Those waiting on a writer: all of the document's, for its writers, or
  // else the user's own
  const pendingKey = ["projects", ownerName, projectName, "todos"]
  const pendingQuery = useQuery({
    queryKey: [
      ...pendingKey,
      { kind: "comment", doc_path: docPath, mine: !canWrite },
      Boolean(user),
    ],
    queryFn: () =>
      ProjectsService.getProjectTodos({
        owner_name: ownerName,
        project_name: projectName,
        kind: "comment",
        doc_path: docPath,
        mine: !canWrite,
        // Done ones too, to reopen with their thread
        status: "all",
        ...getSecretHeaders(),
      }).then((response) => response.data),
    enabled: Boolean(request) || canWrite,
  })
  // A thread's to-dos are done once it's resolved, and open again if it's
  // reopened
  const finishTodos = async (threadId: string, resolved: boolean) => {
    const todos = (pendingQuery.data ?? []).filter(
      (t) =>
        t.thread_id === threadId &&
        t.comment_state === "in_source" &&
        (t.status === "open") === resolved,
    )
    if (!todos.length) return
    try {
      await Promise.all(
        todos.map((t) =>
          ProjectsService.patchProjectTodo({
            owner_name: ownerName,
            project_name: projectName,
            number: t.number,
            todoPatch: { status: resolved ? "done" : "open" },
          }),
        ),
      )
    } catch (e) {
      handleError(e as AxiosError, showToast)
    }
    queryClient.invalidateQueries({ queryKey: pendingKey })
    queryClient.invalidateQueries({ queryKey: ["user", "todos"] })
  }
  // Resolved elsewhere, e.g., in an editor, a thread's to-dos are done too
  const caughtUpRef = useRef(new Set<string>())
  // biome-ignore lint/correctness/useExhaustiveDependencies: when the threads or to-dos change
  useEffect(() => {
    if (!canWrite) return
    for (const c of threads.comments) {
      if (c.parentId || !c.resolved || caughtUpRef.current.has(c.id)) continue
      const open = (pendingQuery.data ?? []).some(
        (t) =>
          t.thread_id === c.id &&
          t.comment_state === "in_source" &&
          t.status === "open",
      )
      if (!open) continue
      caughtUpRef.current.add(c.id)
      void finishTodos(c.id, true)
    }
  }, [threads, pendingQuery.data, canWrite])
  const pending: PendingComment[] = (pendingQuery.data ?? [])
    .filter((t) => t.comment_state === "pending")
    .map((t) => ({
      number: t.number,
      author: t.creator,
      text: t.body ?? "",
      created: t.created,
      highlight: t.highlight ?? null,
      pdf_highlight: t.pdf_highlight ?? null,
      thread_id: t.thread_id ?? null,
    }))
  // Made before signing in, theirs once they do, which sends them
  // biome-ignore lint/correctness/useExhaustiveDependencies: claims once signed in
  useEffect(() => {
    if (!user) return
    const headers = getSecretHeaders()
    if (!headers["X-Todo-Secret"]) return
    ProjectsService.postProjectCommentTodosClaim({
      owner_name: ownerName,
      project_name: projectName,
      ...headers,
    }).then(
      () => {
        saveTodoSecret(ownerName, projectName, null)
        queryClient.invalidateQueries({ queryKey: pendingKey })
      },
      () => {},
    )
  }, [user?.id, ownerName, projectName])
  // Without an email, which would be in the project's history for good
  const newEntry = (text: string) => ({
    author: user?.full_name || user?.github_username || "",
    email: null,
    date: commentDate(),
    text,
  })
  const track = (action: string, keptIn: string) =>
    mixpanel.track("Commented on document", {
      project: `${ownerName}/${projectName}`,
      doc_path: docPath,
      action,
      kept_in: keptIn,
    })
  // Straight into the source, if trusted, or else for a writer to accept,
  // throwing, keeping the draft, when it can't be
  const leave = async (
    fields: Omit<CommentTodoPost, "doc_path" | "path" | "text">,
    text: string,
  ) => {
    try {
      const created = await ProjectsService.postProjectCommentTodo({
        owner_name: ownerName,
        project_name: projectName,
        commentTodoPost: {
          doc_path: docPath,
          path: path!,
          text,
          parent_number: request?.parentNumber ?? null,
          author_name: anonymous ? authorName.trim() || null : null,
          author_email: anonymous ? authorEmail.trim() || null : null,
          ...fields,
        },
        ...getSecretHeaders(),
      }).then((response) => response.data)
      if (created.secret) {
        saveTodoSecret(ownerName, projectName, created.secret)
      }
      await queryClient.invalidateQueries({ queryKey: pendingKey })
      queryClient.invalidateQueries({ queryKey: ["user", "todos"] })
      const inSource = created.comment_state === "in_source"
      if (inSource) {
        setReadKey((k) => k + 1)
        setReloadKey((k) => k + 1)
      }
      track("add", inSource ? "source" : "hub")
    } catch (e) {
      handleError(e as AxiosError, showToast)
      throw e
    }
  }
  // Throws, keeping the draft, when it can't be saved
  const commit = async (action: string, change: (text: string) => string) => {
    try {
      const text = await readSource()
      const next = change(text)
      if (next === text) throw new Error("Thread not found in source")
      const file = new File([next], path!.split("/").pop() || path!, {
        type: "text/plain",
      })
      await ProjectsService.putProjectContents({
        owner_name: ownerName,
        project_name: projectName,
        path: path!,
        "content-length": file.size,
        bodyProjectsPutProjectContents: {
          file,
          message: `Comment on ${path}`,
        },
      })
      setSource(next)
      setReloadKey((k) => k + 1)
      track(action, "source")
    } catch (e) {
      showToast(
        "Comment not saved",
        e instanceof Error ? e.message : String(e),
        "error",
      )
      throw e
    }
  }
  const accept = useMutation({
    mutationFn: (numbers: number[]) =>
      ProjectsService.postProjectCommentTodosAcceptance({
        owner_name: ownerName,
        project_name: projectName,
        commentTodoAcceptance: { numbers },
      }).then((response) => response.data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: pendingKey })
      queryClient.invalidateQueries({
        queryKey: ["projects", ownerName, projectName, "latex-comments"],
      })
      queryClient.invalidateQueries({ queryKey: ["user", "todos"] })
      setReadKey((k) => k + 1)
      setReloadKey((k) => k + 1)
    },
    onError: (e) => handleError(e as AxiosError, showToast),
  })
  // Rejected by a writer, or withdrawn by whoever made it, so it's never
  // in the project's history
  const reject = useMutation({
    mutationFn: (number: number) =>
      canWrite
        ? ProjectsService.patchProjectTodo({
            owner_name: ownerName,
            project_name: projectName,
            number,
            todoPatch: { status: "dismissed" },
          })
        : ProjectsService.deleteProjectTodo({
            owner_name: ownerName,
            project_name: projectName,
            number,
            ...getSecretHeaders(),
          }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: pendingKey })
      queryClient.invalidateQueries({ queryKey: ["user", "todos"] })
    },
    onError: (e) => handleError(e as AxiosError, showToast),
  })
  // As cards, a reply under the thread it's on
  const pendingPanel: PanelComment[] = pending.map((c) => ({
    id: `pending:${c.number}`,
    parentId: c.thread_id ?? null,
    authorName: c.author,
    comment: c.text,
    created: c.created,
    resolved: null,
    externalUrl: null,
    hasHighlight: Boolean(c.highlight),
    highlightText: c.highlight ?? null,
    note: "Pending review",
  }))
  // Those the user made while suggesting changes are in their suggestions,
  // not the document, until merged, so they're read from there, and shown
  // as part of them
  const suggestedQuery = useQuery({
    queryKey: [...pendingKey, { kind: "suggestion", doc_path: path }, user?.id],
    queryFn: async () => {
      const todos = await ProjectsService.getProjectTodos({
        owner_name: ownerName,
        project_name: projectName,
        kind: "suggestion",
        doc_path: path!,
        mine: true,
        status: "open",
      }).then((response) => response.data)
      const found: PanelComment[] = []
      for (const todo of todos) {
        const state = await ProjectsService.getProjectSuggestion({
          owner_name: ownerName,
          project_name: projectName,
          number: todo.number,
        }).then((response) => response.data)
        if (!state.exists || !state.head_sha) continue
        const item = await ProjectsService.getProjectContents({
          owner_name: ownerName,
          project_name: projectName,
          path: path!,
          ref: state.head_sha,
        }).then((response) => response.data)
        const tag = (id: string) => `suggestion:${todo.number}:${id}`
        for (const c of engine!.comments.list(
          decodeBase64Utf8(item.content ?? ""),
        ).comments) {
          found.push({
            ...c,
            id: tag(c.id),
            parentId: c.parentId ? tag(c.parentId) : null,
            note: `Pending in suggestion #${todo.number}`,
          })
        }
      }
      return found
    },
    enabled: enabled && Boolean(user) && Boolean(engine) && Boolean(path),
    retry: false,
  })
  // Without those the document has by now, e.g., from one merged
  const inDocument = new Set(threads.comments.map((c) => c.id))
  const suggested = (suggestedQuery.data ?? []).filter(
    (c) => !inDocument.has(c.id.split(":").slice(2).join(":")),
  )
  // Trusted comments go straight in, through the hub, too
  const guest = Boolean(request) && !canWrite
  const isPending = (id: string) => id.startsWith("pending:")
  return {
    comments: [...threads.comments, ...pendingPanel, ...suggested],
    pendingPanel,
    isLoading: enabled && source === null,
    reloadKey,
    reload: () => {
      setReadKey((k) => k + 1)
      setReloadKey((k) => k + 1)
    },
    pending,
    accept,
    reject,
    guest: guest
      ? {
          anonymous,
          trusted: Boolean(request?.trusted),
          authorName,
          setAuthorName,
          authorEmail,
          setAuthorEmail,
        }
      : null,
    // Through the hub, for a writer too, so it's a to-do
    post: async (selected: string, n: number, body: string) => {
      const text = source ?? (await readSource())
      const range = findSelection(text, selected, n)
      if (!range) throw new Error("Selected text not found in source")
      const place = engine!.comments.place(text, range[0], range[1])
      return leave(
        { line: place.line, highlight: place.highlight, occurrence: place.occ },
        body,
      )
    },
    // On no text: in the first paragraph, after any front matter
    postOnDocument: (body: string) => leave({}, body),
    // On text selected in a PDF its source builds, or the whole PDF, which
    // the hub places in the source once accepted
    postOnPdf: (highlight: CommentHighlight | null, body: string) =>
      leave(highlight ? { pdf_highlight: highlight } : {}, body),
    reply: (parentId: string, body: string) => {
      if (isPending(parentId)) {
        showToast("Not yet", "Replies wait till it's accepted", "error")
        return Promise.reject(new Error("Pending"))
      }
      return guest
        ? leave({ thread_id: parentId }, body)
        : commit("reply", (text) =>
            engine!.comments.reply(text, parentId, newEntry(body)),
          )
    },
    resolve: (id: string, resolved: boolean) =>
      isPending(id)
        ? Promise.resolve()
        : commit(resolved ? "resolve" : "reopen", (text) =>
            engine!.comments.resolve(text, id, resolved),
          ).then(() => finishTodos(id, resolved)),
    finishTodos,
  }
}

interface DocInfoProps {
  doc: ListedDoc
  ownerName: string
  projectName: string
  gitRef?: string
  canWrite: boolean
  userHasWriteAccess: boolean
  diffPath?: string
  onSelectDiff: (path: string | undefined) => void
  onLabel?: (category: DocCategory, kind: string) => void
  isLabeling?: boolean
}

// What a document is, what makes it, and what it shows
function DocInfo({
  doc,
  ownerName,
  projectName,
  gitRef,
  canWrite,
  userHasWriteAccess,
  diffPath,
  onSelectDiff,
  onLabel,
  isLabeling,
}: DocInfoProps) {
  const secBgColor = useColorModeValue("ui.secondary", "ui.darkSlate")
  const showToast = useCustomToast()
  const queryClient = useQueryClient()
  const pub = doc.publication
  const pres = doc.presentation
  // What went into a publication: its stage's inputs, sorted against the
  // declared figures
  const withInputs = Boolean(pub && doc.stage)
  const pipelineQuery = useQuery({
    queryKey: ["projects", ownerName, projectName, "pipeline", undefined],
    queryFn: () =>
      ProjectsService.getProjectPipeline({
        owner_name: ownerName,
        project_name: projectName,
      }).then((response) => response.data),
    enabled: withInputs,
    retry: false,
  })
  const figuresQuery = useQuery({
    queryKey: ["projects", ownerName, projectName, "figures"],
    queryFn: () =>
      ProjectsService.getProjectFigures({
        owner_name: ownerName,
        project_name: projectName,
      }).then((response) => response.data),
    enabled: withInputs,
    retry: false,
  })
  const stageQuery = useQuery({
    queryKey: ["projects", ownerName, projectName, "stage", doc.stage],
    queryFn: () =>
      ProjectsService.getProjectPipelineStage({
        owner_name: ownerName,
        project_name: projectName,
        stage_name: doc.stage!,
      }).then((response) => response.data),
    enabled: withInputs,
    retry: false,
  })
  const figureLinks: InputLink[] = []
  const referenceLinks: InputLink[] = []
  if (withInputs) {
    const deps = declaredInputs(
      stageQuery.data?.yaml,
      pipelineQuery.data?.dvc_stages ?? {},
      pipelineQuery.data?.calkit_yaml,
    )
    const inputs = classifyPublicationDeps(deps, figuresQuery.data?.items ?? [])
    for (const { path, figure } of inputs.figures)
      figureLinks.push(
        figure
          ? {
              key: path,
              to: "../figures",
              search: { path },
              label: figure.title || path,
              tooltipPath: figure.title ? path : undefined,
              code: !figure.title,
            }
          : {
              key: path,
              to: "../files",
              search: { path },
              label: path,
              code: true,
            },
      )
    for (const path of inputs.references)
      referenceLinks.push({
        key: path,
        to: "../references",
        search: { path },
        label: path,
        code: true,
      })
  }
  const overleafSync = useMutation({
    mutationFn: () =>
      ProjectsService.postProjectOverleafSync({
        owner_name: ownerName,
        project_name: projectName,
        overleafSyncPost: { path: doc.path },
      }).then((response) => response.data),
    onSuccess: (data) => {
      let message = "Synced with Overleaf."
      if (data.commits_from_overleaf > 0)
        message = `Applied ${data.commits_from_overleaf} changes from Overleaf.`
      if (data.committed_overleaf)
        message += ` Updated Overleaf to rev ${data.overleaf_commit.slice(0, 7)}.`
      if (data.committed_project)
        message += ` Updated project to rev ${data.project_commit.slice(0, 7)}.`
      if (
        !data.commits_from_overleaf &&
        !data.committed_overleaf &&
        !data.committed_project
      )
        message += " No changes made."
      showToast("Success!", message, "success")
      queryClient.invalidateQueries({
        queryKey: ["projects", ownerName, projectName, "publications"],
      })
    },
    onError: (err: AxiosError) => handleError(err, showToast),
  })
  // A Markdown document without a stage, e.g., the README, gets one that
  // exports it to PDF
  const canAddPdf =
    canWrite &&
    !doc.stage &&
    !doc.category &&
    /\.(md|markdown)$/i.test(doc.sourcePath ?? "")
  // Built in a TeX Live environment with pandoc, which the CLI creates or
  // adds pandoc to, rather than with whatever this machine has
  const addPdf = useMutation({
    mutationFn: () =>
      ProjectsService.postProjectDocumentPdfExport({
        owner_name: ownerName,
        project_name: projectName,
        documentPdfExportPost: { path: doc.sourcePath ?? doc.path },
      }),
    onSuccess: () => {
      mixpanel.track("Added PDF export", {
        project: `${ownerName}/${projectName}`,
        doc_path: doc.path,
      })
      showToast("Success!", "PDF export added to pipeline.", "success")
      queryClient.invalidateQueries({
        queryKey: ["projects", ownerName, projectName],
      })
    },
    onError: (err: AxiosError) => handleError(err, showToast),
  })
  const row = (label: string, value: React.ReactNode) => (
    <Text fontSize="sm" mb={1}>
      <Text as="span" fontWeight="semibold">
        {label}:
      </Text>{" "}
      {value}
    </Text>
  )
  return (
    <Box bg={secBgColor} borderRadius="lg" p={3} h="fit-content">
      <Heading size="sm" mb={2}>
        Info
      </Heading>
      {doc.description && (
        <Text fontSize="sm" color="gray.500" mb={2}>
          {doc.description}
        </Text>
      )}
      {row(
        "Path",
        <Link as={RouterLink} to="../files" search={{ path: doc.path } as any}>
          {doc.path}
        </Link>,
      )}
      {doc.sourcePath &&
        doc.sourcePath !== doc.path &&
        row(
          "Source",
          <Link
            as={RouterLink}
            to="../files"
            search={{ path: doc.sourcePath } as any}
          >
            {doc.sourcePath}
          </Link>,
        )}
      {row(
        "Type",
        doc.category ? (
          <Badge>{getKindName(doc)}</Badge>
        ) : canWrite && onLabel && !doc.files ? (
          <Menu>
            <MenuButton
              as={Button}
              size="xs"
              rightIcon={<FiChevronDown />}
              isLoading={isLabeling}
            >
              Label as
            </MenuButton>
            <Portal>
              <MenuList zIndex="popover">
                <MenuGroup title="Publication">
                  {Object.entries(PUBLICATION_KINDS).map(([kind, label]) => (
                    <MenuItem
                      key={kind}
                      onClick={() => onLabel("publication", kind)}
                    >
                      {label}
                    </MenuItem>
                  ))}
                </MenuGroup>
                <MenuGroup title="Presentation">
                  {Object.entries(PRESENTATION_KINDS).map(([kind, label]) => (
                    <MenuItem
                      key={kind}
                      onClick={() => onLabel("presentation", kind)}
                    >
                      {label}
                    </MenuItem>
                  ))}
                </MenuGroup>
              </MenuList>
            </Portal>
          </Menu>
        ) : (
          <Text as="span" color="gray.500">
            {doc.detected ? "Not declared" : "Not set"}
          </Text>
        ),
      )}
      {!doc.files &&
        row(
          "Pipeline stage",
          doc.stage ? (
            <Link
              as={RouterLink}
              to="../pipeline"
              search={{ stage: doc.stage } as any}
            >
              <Code fontSize="xs">{doc.stage}</Code>
            </Link>
          ) : canAddPdf ? (
            <Button
              size="xs"
              isLoading={addPdf.isPending}
              onClick={() => addPdf.mutate()}
            >
              Add PDF export
            </Button>
          ) : (
            <Text as="span" color="red.500">
              Not in pipeline
            </Text>
          ),
        )}
      <InputsRow label="Figures" items={figureLinks} />
      <InputsRow label="References" items={referenceLinks} />
      {(pub?.latex_diffs?.length ?? 0) > 0 && (
        <Box fontSize="sm" mb={1}>
          <Text as="span" fontWeight="semibold">
            Diffs:
          </Text>{" "}
          {pub?.latex_diffs?.map((d, i) => (
            <Fragment key={d.path}>
              {i > 0 && ", "}
              <Link
                fontWeight={d.path === diffPath ? "semibold" : undefined}
                onClick={() =>
                  onSelectDiff(d.path === diffPath ? undefined : d.path)
                }
              >
                {getDiffLabel(d)}
              </Link>
            </Fragment>
          ))}
        </Box>
      )}
      {pub && (
        <PublicationComponents
          ownerName={ownerName}
          projectName={projectName}
          publication={pub}
          gitRef={gitRef}
          userHasWriteAccess={userHasWriteAccess}
        />
      )}
      {pres?.components && pres.components.length > 0 && (
        <Box mt={2}>
          <Text fontSize="sm" fontWeight="semibold">
            Shows:
          </Text>
          {pres.components.map((c, i) => (
            <Text
              key={`${c.kind}-${c.path}-${c.key ?? ""}-${i}`}
              fontSize="sm"
              color="gray.500"
              noOfLines={1}
            >
              <Badge mr={1} fontSize="2xs">
                {c.kind}
              </Badge>
              <Link
                as={RouterLink}
                to="../files"
                search={{ path: c.path } as any}
              >
                {c.path}
              </Link>
              {c.key && (
                <Code ml={1} fontSize="xs">
                  {c.key}
                </Code>
              )}
            </Text>
          ))}
        </Box>
      )}
      {pub?.overleaf?.project_id && (
        <Flex align="center" gap={1} mt={2}>
          <Link
            isExternal
            href={`https://www.overleaf.com/project/${pub.overleaf.project_id}`}
            fontSize="sm"
          >
            <Flex align="center" gap={1}>
              <Icon as={SiOverleaf} color="green.500" />
              <Text>View on Overleaf</Text>
              <Icon as={ExternalLinkIcon} />
            </Flex>
          </Link>
          {userHasWriteAccess && (
            <Button
              size="xs"
              onClick={() => overleafSync.mutate()}
              isLoading={overleafSync.isPending}
              rightIcon={<FaSync />}
              ml={1}
            >
              Sync
            </Button>
          )}
        </Flex>
      )}
      <HStack mt={3} spacing={2} flexWrap="wrap">
        {pres?.edit_url && (
          <Button
            as="a"
            // SWC 1.12 renames target to edit_url if it follows href
            target="_blank"
            href={safeHref(pres.edit_url)}
            rel="noopener noreferrer"
            size="sm"
            leftIcon={<FiExternalLink />}
          >
            Open in Google Slides
          </Button>
        )}
        {doc.built && !doc.built.src.startsWith("data:") && (
          <Button
            as="a"
            href={safeHref(doc.built.src)}
            download
            target="_blank"
            rel="noopener noreferrer"
            size="sm"
            leftIcon={<FiDownload />}
          >
            Download
          </Button>
        )}
      </HStack>
    </Box>
  )
}

interface DocumentViewerProps {
  doc: ListedDoc
  ownerName: string
  projectName: string
  gitRef?: string
  // Write access with the default branch selected, where changes go
  canWrite: boolean
  userHasWriteAccess: boolean
  onClose: () => void
  onEdit?: () => void
  onLabel?: (category: DocCategory, kind: string) => void
  isLabeling?: boolean
  // In the page beside a list rather than over it, which then lists a
  // folder's files itself
  inline?: boolean
  // Where to show the table of contents instead of beside the document,
  // e.g., under the page's list
  contentsContainer?: HTMLElement | null
  // A request someone who can't write is answering, whose comments go in a
  // change set of theirs
  commentRequest?: CommentRequest | null
  // Whether the project is public, for whom it can be shared with
  isPublic?: boolean
}

export default function DocumentViewer({
  doc: latestDoc,
  ownerName,
  projectName,
  gitRef: pageRef,
  canWrite: canWriteLatest,
  userHasWriteAccess,
  onClose,
  onEdit,
  onLabel,
  isLabeling,
  inline = false,
  contentsContainer,
  commentRequest,
  isPublic = false,
}: DocumentViewerProps) {
  const search = useSearch({ strict: false }) as ViewerSearch
  const navigate = useNavigate()
  const setSearch = (change: Partial<ViewerSearch>) =>
    navigate({
      to: ".",
      search: (prev: any) => ({ ...prev, ...change }),
    } as any)
  const { user } = useAuth()
  const track = (event: string, props: Record<string, unknown> = {}) =>
    mixpanel.track(event, {
      project: `${ownerName}/${projectName}`,
      doc_path: latestDoc.path,
      ...props,
    })
  // biome-ignore lint/correctness/useExhaustiveDependencies: once for each document opened
  useEffect(() => {
    track("Opened document", {
      format: getFormatName(latestDoc.sourcePath ?? latestDoc.path),
      category: latestDoc.category ?? null,
      layout: inline ? "list" : "modal",
    })
  }, [latestDoc.path])
  const panelBg = useColorModeValue("white", "gray.800")
  // The document as it was at a commit picked from its history, read-only
  const at = search.at
  const atQuery = useQuery({
    queryKey: [
      "projects",
      ownerName,
      projectName,
      "document-at",
      latestDoc.category,
      latestDoc.path,
      at,
    ],
    enabled: Boolean(at),
    staleTime: Number.POSITIVE_INFINITY,
    queryFn: async () => {
      const opts = { owner_name: ownerName, project_name: projectName, ref: at }
      const category = latestDoc.category
      const [documents, publications, presentations] = await Promise.all([
        category
          ? []
          : ProjectsService.getProjectDocuments(opts).then((r) => r.data),
        category === "publication"
          ? ProjectsService.getProjectPublications(opts).then((r) => r.data)
          : [],
        category === "presentation"
          ? ProjectsService.getProjectPresentations(opts).then((r) => r.data)
          : [],
      ])
      return (
        listDocuments(documents, publications, presentations).find(
          (d) => d.path === latestDoc.path,
        ) ?? null
      )
    },
  })
  const listedDoc = (at && atQuery.data) || latestDoc
  const gitRef = at ?? pageRef
  // A document declared by the file its stage builds, e.g., its PDF, shows
  // that file, which the documents listing doesn't carry
  const builtFileQuery = useQuery({
    queryKey: [
      "projects",
      ownerName,
      projectName,
      "contents",
      listedDoc.path,
      gitRef,
    ],
    enabled: Boolean(
      !listedDoc.built &&
        !listedDoc.category &&
        listedDoc.path !== listedDoc.sourcePath &&
        getBuiltFormat(listedDoc.path),
    ),
    retry: false,
    queryFn: () =>
      ProjectsService.getProjectContents({
        owner_name: ownerName,
        project_name: projectName,
        path: listedDoc.path,
        ref: gitRef,
      }).then((response) => response.data),
  })
  const doc: ListedDoc = builtFileQuery.data
    ? {
        ...listedDoc,
        built: getBuiltOutput({
          path: listedDoc.path,
          url: builtFileQuery.data.url,
          content: builtFileQuery.data.content,
        }),
      }
    : listedDoc
  const canWrite = canWriteLatest && !at
  const shareModal = useDisclosure()
  const [showResolved, setShowResolved] = useState(false)
  const [selection, setSelection] = useState<{
    text: string
    n: number
  } | null>(null)
  const [find, setFind] = useState<{ text: string } | null>(null)
  // Text selected in an HTML build, which a comment starts from
  const [htmlSelection, setHtmlSelection] = useState<HtmlSelection | null>(null)
  const [htmlFind, setHtmlFind] = useState<{ text: string } | null>(null)
  // Bumped to clear the page's selection once it's commented on
  const [deselectKey, setDeselectKey] = useState(0)
  const closeHtmlSelection = () => {
    setHtmlSelection(null)
    setDeselectKey((k) => k + 1)
  }
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const pdfScrollRef = useRef<(h: any) => void>(() => {})
  // Focused on opening, rather than the first button, whose tooltip
  // focus would show
  const modalContentRef = useRef<HTMLElement>(null)
  // What to show: the build when there is one, unless the source is asked
  // for, which is offered when the build is out of date. Drafts read the
  // default branch, so they aren't offered at another ref.
  const files = doc.files ?? []
  const file = files.length
    ? search.file && files.includes(search.file)
      ? search.file
      : getFirstFile(files)
    : undefined
  const sourcePath = file ?? doc.sourcePath
  // Someone who can't write, answering a request, whose comments wait on
  // the hub for a writer to accept
  const commentsPending =
    !canWrite &&
    !at &&
    !pageRef &&
    Boolean(commentRequest) &&
    (Boolean(user) || Boolean(commentRequest?.allowsAnyone))
  // Plain Markdown reads as it does among the files, at any ref; only a
  // MyST stage's source renders with MyST
  const isPlainMarkdown = Boolean(
    sourcePath &&
      /\.(md|markdown)$/i.test(sourcePath) &&
      doc.stageKind !== "myst",
  )
  // Rendered as the editor renders it, though, for someone who can comment,
  // since comments are made on what it renders
  const engine =
    sourcePath && !gitRef && (!isPlainMarkdown || canWrite || commentsPending)
      ? getDraftEngine(sourcePath, doc.stageKind)
      : null
  const diff = doc.publication?.latex_diffs?.find((d) => d.path === search.diff)
  const canToggle = Boolean(doc.built && engine && doc.stale)
  // Someone answering a request to comment on a PDF, whose comments go in
  // its source, comments on the source as rendered here
  const commentsOnSource =
    commentsPending &&
    Boolean(engine) &&
    doc.built?.format === "pdf" &&
    ["latex", "typst"].includes(doc.stageKind ?? "")
  const mode: "built" | "source" | "none" = diff
    ? "built"
    : doc.built && !(canToggle && search.view === "source") && !commentsOnSource
      ? "built"
      : engine
        ? "source"
        : "none"
  const category: DocCategory = doc.category ?? "publication"
  // Commits that changed the build, or the source when there's none
  const historyPath = latestDoc.built
    ? latestDoc.path
    : file ?? latestDoc.sourcePath ?? latestDoc.path
  const historyQuery = useQuery({
    queryKey: ["projects", ownerName, projectName, "file-history", historyPath],
    queryFn: () =>
      ProjectsService.getProjectFileHistory({
        owner_name: ownerName,
        project_name: projectName,
        path: historyPath,
        limit: 50,
      }).then((response) => response.data as unknown as Commit[]),
    staleTime: 5 * 60 * 1000,
  })
  // A document with no build, as its source was at a commit, or plain
  // Markdown
  const atSourceRef = at ?? gitRef
  const [markdownRoot, setMarkdownRoot] = useState<HTMLDivElement | null>(null)
  const atSourceQuery = useQuery({
    queryKey: [
      "projects",
      ownerName,
      projectName,
      "contents",
      sourcePath,
      atSourceRef,
    ],
    enabled: Boolean(
      (at || (isPlainMarkdown && !engine)) && !doc.built && sourcePath,
    ),
    staleTime: atSourceRef ? Number.POSITIVE_INFINITY : 0,
    queryFn: () =>
      ProjectsService.getProjectContents({
        owner_name: ownerName,
        project_name: projectName,
        path: sourcePath!,
        ref: atSourceRef,
      }).then((response) => response.data),
  })
  // A PDF a latex or typst stage builds keeps its comments in its source,
  // whether a paper, slides, or a poster
  // An HTML build's comments go in its source, as from the source view
  const htmlInSource =
    mode === "built" && doc.built?.format === "html" && !!engine && !diff
  const pdfThreadsInSource =
    doc.built?.format === "pdf" &&
    ["latex", "typst"].includes(doc.stageKind ?? "")
  // Answering a request to comment on a PDF whose source can't be rendered
  // here, e.g., LaTeX, on text selected in it, which the hub places
  const pdfPending = commentsPending && pdfThreadsInSource && mode === "built"
  const hub = useHubComments(
    ownerName,
    projectName,
    category,
    doc.path,
    gitRef,
    mode === "built" && Boolean(doc.category),
  )
  const latex = useLatexComments(
    ownerName,
    projectName,
    doc.path,
    gitRef,
    mode === "built" && pdfThreadsInSource,
    doc.category === "presentation" ? "presentation" : "publication",
  )
  const source = useSourceComments(
    engine,
    ownerName,
    projectName,
    sourcePath,
    doc.path,
    mode === "source" || htmlInSource,
    commentsPending ? commentRequest ?? null : null,
    canWrite,
  )
  const postOnPdf = source.postOnPdf
  // Closing the ask they answer, e.g., a review, once they're done
  const queryClient = useQueryClient()
  const showToast = useCustomToast()
  const finish = useMutation({
    mutationFn: () =>
      ProjectsService.postProjectTodoReply({
        owner_name: ownerName,
        project_name: projectName,
        number: commentRequest!.parentNumber!,
        todoReplyPost: { status: "done" },
        ...getTodoSecretHeaders(ownerName, projectName),
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["user", "todos"] })
      queryClient.invalidateQueries({
        queryKey: ["projects", ownerName, projectName, "part-access"],
      })
      showToast("Marked done", "", "success")
    },
    onError: (err: AxiosError) => handleError(err, showToast),
  })
  // Those with a place in the PDF, shown there
  const pendingPdfHighlights: AnnotationHighlight[] = source.pending
    .filter((c) => c.pdf_highlight?.position)
    .map((c) => ({
      id: `pending:${c.number}`,
      dbId: `pending:${c.number}`,
      position: c.pdf_highlight!.position as AnnotationHighlight["position"],
      content: (c.pdf_highlight!.content ??
        {}) as AnnotationHighlight["content"],
      comment: { text: c.text, emoji: "" },
      commentBody: c.text,
      authorName: c.author,
      createdAt: c.created,
      resolved: false,
      externalUrl: null,
    }))
  // Whether comments in its source can be made, if only pending review
  const canSourceComment = canWrite || commentsPending
  // A selection belongs to the page it was made on
  // biome-ignore lint/correctness/useExhaustiveDependencies: clears it when what's shown changes
  useEffect(() => setSelection(null), [sourcePath, mode])
  // Full screen shows only the document: slides a page at a time, other
  // documents scrolling, and Escape leaves it
  const centerRef = useRef<HTMLDivElement>(null)
  const [fullscreen, setFullscreen] = useState(false)
  // The table of contents beside the document, unless the page has a place
  const [contentsBox, setContentsBox] = useState<HTMLDivElement | null>(null)
  const contentsTarget = contentsContainer ?? contentsBox
  useEffect(() => {
    const onChange = () =>
      setFullscreen(document.fullscreenElement === centerRef.current)
    document.addEventListener("fullscreenchange", onChange)
    return () => document.removeEventListener("fullscreenchange", onChange)
  }, [])
  const toggleFullscreen = () => {
    if (document.fullscreenElement) void document.exitFullscreen()
    else void centerRef.current?.requestFullscreen()
  }
  // The comment panel for what's shown
  const hubComments: ProjectComment[] = hub.query.data ?? []
  const keptHere = new Set(hubComments.map((c) => c.id))
  const latexThreads = latex.query.data?.threads ?? []
  const pdfHighlights: AnnotationHighlight[] = [
    ...(pdfThreadsInSource ? latexThreads.map(latexThreadToHighlight) : []),
    ...hubComments.map(commentToHighlight),
    ...pendingPdfHighlights,
  ].filter((h): h is AnnotationHighlight => h !== null)
  const keptHereThreads = pdfThreadsInSource
    ? hubComments.filter((c) => !c.parent_id).length
    : 0
  const canMove = !at && keptHereThreads > 0 && !!latex.query.data?.can_comment
  const builtCanComment =
    !at &&
    (pdfPending ||
      (pdfThreadsInSource ? !!latex.query.data?.can_comment : !!user))
  const selectableBuild =
    doc.built?.format === "pdf" || doc.built?.format === "html"
  const builtPanel = {
    comments: [
      ...(pdfThreadsInSource
        ? latexThreads.flatMap(latexThreadToPanelComments)
        : []),
      ...hubComments.map((c) => ({
        ...projectCommentToPanelComment(c),
        note: pdfThreadsInSource ? "Kept on the hub" : null,
      })),
      ...(pdfThreadsInSource ? source.pendingPanel : []),
    ],
    isLoading: pdfThreadsInSource ? latex.query.isPending : hub.query.isPending,
    // On the document, or on text selected in a PDF or HTML page
    canComment: builtCanComment,
    canReply: builtCanComment,
    canResolve: builtCanComment,
    showCreateIssueCheckbox: !pdfPending,
    defaultCreateIssue: !pdfThreadsInSource,
    emptyText:
      builtCanComment && selectableBuild
        ? "Select text to comment"
        : commentRequest && pdfThreadsInSource
          ? "Commenting needs edit access"
          : "No comments",
    onHighlightClick: (c: PanelComment) => {
      if (doc.built?.format === "html") {
        if (c.highlightText && !c.detached)
          setHtmlFind({ text: c.highlightText })
        return
      }
      const h = pdfHighlights.find((x) => x.dbId === c.id)
      if (h) pdfScrollRef.current(h)
    },
    onPostComment: (body: string, opts: { createIssue: boolean }) =>
      pdfPending
        ? postOnPdf(null, body)
        : pdfThreadsInSource
          ? latex.post.mutateAsync({
              comment: body,
              highlight: null,
              createIssue: opts.createIssue,
            })
          : hub.post.mutateAsync({ body, createIssue: opts.createIssue }),
    postingComment: pdfThreadsInSource
      ? latex.post.isPending
      : hub.post.isPending,
    onPostReply: (parentId: string, body: string) =>
      (pdfPending || parentId.startsWith("pending:")) && !keptHere.has(parentId)
        ? source.reply(parentId, body)
        : pdfThreadsInSource && !keptHere.has(parentId)
          ? latex.reply.mutateAsync({ key: parentId, body })
          : hub.reply.mutateAsync({ commentId: parentId, body }),
    postingReplyForId: latex.reply.isPending
      ? latex.reply.variables?.key ?? null
      : hub.reply.isPending
        ? hub.reply.variables?.commentId ?? null
        : null,
    onResolve: (id: string, resolved: boolean) =>
      (pdfPending || id.startsWith("pending:")) && !keptHere.has(id)
        ? source.resolve(id, resolved)
        : pdfThreadsInSource && !keptHere.has(id)
          ? latex.resolve.mutate(
              { key: id, resolved },
              { onSuccess: () => source.finishTodos(id, resolved) },
            )
          : hub.resolve.mutate({ commentId: id, resolved }),
    resolvingId: latex.resolve.isPending
      ? latex.resolve.variables?.key ?? null
      : hub.resolve.isPending
        ? hub.resolve.variables?.commentId ?? null
        : null,
  }
  // Comments kept on the hub for an HTML build, e.g., made before they went
  // in its source
  const hubHtmlComments = htmlInSource
    ? hubComments.map((c) => ({
        ...projectCommentToPanelComment(c),
        note: "Kept on the hub",
      }))
    : []
  const sourcePanel = {
    comments: [...source.comments, ...hubHtmlComments],
    isLoading: source.isLoading,
    canComment: canSourceComment,
    canReply: canSourceComment,
    canResolve: canSourceComment,
    emptyText: "No comments",
    onHighlightClick: (c: PanelComment) =>
      c.highlightText &&
      !c.detached &&
      (htmlInSource ? setHtmlFind : setFind)({ text: c.highlightText }),
    // On the selected text, if any, else on the document
    onPostComment: async (body: string) => {
      if (selection && !htmlInSource) {
        await source.post(selection.text, selection.n, body)
        setSelection(null)
      } else await source.postOnDocument(body)
    },
    // One in a suggestion of theirs is changed where the suggestion is
    onPostReply: (parentId: string, body: string) => {
      if (parentId.startsWith("suggestion:")) {
        showToast("Not replied", "Reply in editor, in suggestion", "error")
        throw new Error("In suggestion")
      }
      return keptHere.has(parentId)
        ? hub.reply.mutateAsync({ commentId: parentId, body })
        : source.reply(parentId, body)
    },
    onResolve: (id: string, resolved: boolean) => {
      if (id.startsWith("suggestion:")) {
        showToast("Not resolved", "Resolve in editor, in suggestion", "error")
        return
      }
      return keptHere.has(id)
        ? hub.resolve.mutateAsync({ commentId: id, resolved })
        : source.resolve(id, resolved)
    },
  }
  const panel = mode === "source" || htmlInSource ? sourcePanel : builtPanel
  // A comment opened from its to-do is found in the document too, once
  // By its thread's ID, or as issue:number, the one with that GitHub issue
  const focusedIssue = search.comment?.startsWith("issue:")
    ? `/issues/${search.comment.slice(6)}`
    : null
  const focusedComment = search.comment
    ? panel.comments.find((c) =>
        focusedIssue
          ? c.externalUrl?.replace(/\/$/, "").endsWith(focusedIssue)
          : c.id === search.comment,
      )
    : undefined
  const focusedRef = useRef<string | null>(null)
  // biome-ignore lint/correctness/useExhaustiveDependencies: once it's listed
  useEffect(() => {
    if (!focusedComment || focusedRef.current === focusedComment.id) return
    focusedRef.current = focusedComment.id
    if (focusedComment.resolved) setShowResolved(true)
    panel.onHighlightClick?.(focusedComment)
  }, [focusedComment?.id])
  const editAction = onEdit && (
    <Button size="sm" leftIcon={<MdEdit />} onClick={onEdit}>
      Edit
    </Button>
  )
  // What's shown in the middle
  let content: React.ReactNode
  if (at && atQuery.isPending) {
    content = (
      <Flex justify="center" py={8}>
        <Spinner color="ui.main" />
      </Flex>
    )
  } else if (at && !atQuery.data) {
    content = (
      <Text color="gray.500" p={4}>
        {atQuery.isError ? "Couldn't load this version" : "Not in this version"}
      </Text>
    )
  } else if (diff && doc.publication) {
    content = (
      <PublicationView
        publication={{
          ...doc.publication,
          path: diff.path,
          title: getDiffLabel(diff),
          stage: diff.stage,
          url: diff.url,
          content: diff.content,
        }}
        toolbarAction={
          <HStack spacing={2}>
            <Badge>{getDiffLabel(diff)}</Badge>
            <Button
              size="xs"
              variant="ghost"
              onClick={() => setSearch({ diff: undefined })}
            >
              Close diff
            </Button>
          </HStack>
        }
      />
    )
  } else if (mode === "built" && doc.built?.format === "pdf") {
    // Slides go a page at a time, and a poster, one tall page, fits whole
    const isPoster = doc.category === "presentation" && doc.kind === "poster"
    const paged = doc.category === "presentation" && !isPoster
    content = (
      <PdfAnnotator
        contentsContainer={contentsTarget}
        section={search.section}
        onSectionChange={(section) => setSearch({ section })}
        defaultScale={isPoster ? "page-fit" : paged ? undefined : "page-width"}
        key={`${doc.path}@${gitRef ?? ""}`}
        url={doc.built.src}
        ownerName={ownerName}
        projectName={projectName}
        publicationPath={doc.path}
        artifactType={category}
        gitRef={gitRef}
        showResolved={showResolved}
        pagedNav={paged}
        externalScrollRef={pdfScrollRef}
        latex={pdfThreadsInSource}
        extraHighlights={pdfThreadsInSource ? pendingPdfHighlights : undefined}
        onComment={
          pdfPending
            ? (text, highlight) => postOnPdf(highlight, text)
            : undefined
        }
      />
    )
  } else if (mode === "built" && doc.presentation) {
    content = <PresentationView presentation={doc.presentation} />
  } else if (mode === "built" && doc.publication) {
    content = (
      <>
        <PublicationView
          publication={doc.publication}
          contentsContainer={contentsTarget}
          section={search.section}
          onSectionChange={(section) => setSearch({ section })}
          htmlComments={{
            onSelection: builtCanComment ? setHtmlSelection : undefined,
            highlights: panel.comments
              .filter(
                (c) =>
                  !c.parentId && !c.detached && (showResolved || !c.resolved),
              )
              .map((c) => c.highlightText)
              .filter((t): t is string => !!t),
            find: htmlFind,
            deselectKey,
          }}
        />
        {htmlSelection && builtCanComment && (
          <AddCommentTip
            key={htmlSelection.text}
            anchor={htmlSelection.rect}
            hideIssueCheckbox={htmlInSource}
            onConfirm={async (text, createIssue) => {
              if (htmlInSource) {
                await source.post(htmlSelection.text, htmlSelection.n, text)
              } else {
                await hub.post.mutateAsync({
                  body: text,
                  createIssue,
                  text: htmlSelection.text,
                })
              }
              closeHtmlSelection()
            }}
            onCancel={closeHtmlSelection}
          />
        )}
      </>
    )
  } else if (mode === "source" && engine && sourcePath) {
    content = (
      <DocumentView
        contentsContainer={contentsTarget}
        section={search.section}
        onSectionChange={(section) => setSearch({ section })}
        engine={engine}
        ownerName={ownerName}
        projectName={projectName}
        docPath={sourcePath}
        height="100%"
        onSelection={canSourceComment ? setSelection : undefined}
        find={find}
        reloadKey={source.reloadKey}
      />
    )
  } else if ((at || isPlainMarkdown) && !doc.built && sourcePath) {
    content = atSourceQuery.data ? (
      <Box h="100%" overflowY="auto" p={4} ref={setMarkdownRoot}>
        {isPlainMarkdown && (
          <HeadingContents
            root={markdownRoot}
            container={contentsTarget}
            section={search.section}
            onSectionChange={(section) => setSearch({ section })}
          />
        )}
        <FileContent
          item={atSourceQuery.data}
          accountName={ownerName}
          projectName={projectName}
          gitRef={atSourceRef}
        />
      </Box>
    ) : atSourceQuery.isError ? (
      <Text color="gray.500" p={4}>
        Not in this version
      </Text>
    ) : (
      <Flex justify="center" py={8}>
        <Spinner color="ui.main" />
      </Flex>
    )
  } else {
    content = (
      <NotBuiltAlert
        kind={doc.category ?? "document"}
        stage={doc.stage}
        path={doc.path}
        action={editAction}
      />
    )
  }
  const header = (
    <>
      <Text noOfLines={1}>{doc.title}</Text>
      <Badge flexShrink={0}>{getFormatName(doc.sourcePath ?? doc.path)}</Badge>
      {doc.category && (
        <Badge
          flexShrink={0}
          colorScheme={doc.category === "publication" ? "blue" : "purple"}
        >
          {getKindName(doc)}
        </Badge>
      )}
      {doc.stale && (
        <Tooltip label="Built from an older source; run the pipeline to rebuild">
          <Badge colorScheme="orange" flexShrink={0}>
            Out of date
          </Badge>
        </Tooltip>
      )}
      <HStack ml="auto" spacing={2}>
        {canToggle && (
          <ButtonGroup size="sm" isAttached variant="outline">
            <Button
              isActive={mode === "built"}
              onClick={() => {
                track("Switched document view", { view: "built" })
                setSearch({ view: undefined })
              }}
            >
              Built
            </Button>
            {/* "source" in the URL and events, which predate the label */}
            <Tooltip label="Current source, rendered in browser">
              <Button
                isActive={mode === "source"}
                onClick={() => {
                  track("Switched document view", { view: "source" })
                  setSearch({ view: "source" })
                }}
              >
                Draft
              </Button>
            </Tooltip>
          </ButtonGroup>
        )}
        <Tooltip label="History">
          <IconButton
            size="sm"
            variant="ghost"
            aria-label="History"
            icon={<FaHistory />}
            onClick={() => {
              track("Opened document compare")
              setSearch({
                compare_open: true,
                base_ref: historyQuery.data?.find((c) => c.hash === at)
                  ?.short_hash,
              })
            }}
          />
        </Tooltip>
        <Tooltip label="Full screen">
          <IconButton
            size="sm"
            variant="ghost"
            aria-label="Full screen"
            icon={<FiMaximize />}
            onClick={toggleFullscreen}
          />
        </Tooltip>
        {onEdit && (
          <Tooltip label="Edit">
            <IconButton
              size="sm"
              variant="ghost"
              aria-label="Edit"
              icon={<MdEdit />}
              onClick={onEdit}
            />
          </Tooltip>
        )}
        {doc.googleDocUrl && (
          <GoogleDocsButtons
            url={doc.googleDocUrl}
            path={doc.sourcePath ?? doc.path}
            ownerName={ownerName}
            projectName={projectName}
            canSync={canWriteLatest}
            onSynced={source.reload}
          />
        )}
        {canWriteLatest && (
          <Button
            size="sm"
            variant="outline"
            leftIcon={<FiShare2 />}
            onClick={shareModal.onOpen}
          >
            Share
          </Button>
        )}
      </HStack>
    </>
  )
  const body = (
    <>
      <VStack
        display={contentsContainer ? "none" : undefined}
        w={files.length > 0 ? "220px" : undefined}
        flexShrink={0}
        overflowY="auto"
        align="stretch"
        spacing={4}
        maxH={inline ? "calc(100vh - 150px)" : undefined}
      >
        {files.length > 0 && !inline && (
          <Box>
            {files.map((f) => (
              <HStack
                key={f}
                px={1}
                py={0.5}
                spacing={1}
                borderRadius="md"
                cursor="pointer"
                fontWeight={f === file ? "semibold" : "normal"}
                _hover={{ color: "blue.500" }}
                onClick={() => setSearch({ file: f })}
                title={f}
              >
                <Icon as={FiFile} flexShrink={0} />
                <Text fontSize="sm" noOfLines={1}>
                  {f.slice(doc.path.replace(/\/+$/, "").length + 1)}
                </Text>
              </HStack>
            ))}
          </Box>
        )}
        <Box ref={setContentsBox} />
      </VStack>
      <Box
        ref={centerRef}
        flex={1}
        minW={0}
        h={inline ? "calc(100vh - 150px)" : "calc(100vh - 160px)"}
        bg={fullscreen ? panelBg : undefined}
        position="relative"
        borderRadius="lg"
        overflow="hidden"
      >
        {fullscreen && (
          <IconButton
            position="absolute"
            top={2}
            right={2}
            zIndex={2}
            size="sm"
            aria-label="Leave full screen"
            icon={<FiMinimize />}
            onClick={toggleFullscreen}
          />
        )}
        {content}
      </Box>
      <Box
        w="300px"
        flexShrink={0}
        overflowY="auto"
        maxH={inline ? "calc(100vh - 150px)" : undefined}
      >
        <VStack align="stretch" spacing={3}>
          <DocInfo
            doc={doc}
            ownerName={ownerName}
            projectName={projectName}
            gitRef={gitRef}
            canWrite={canWrite}
            userHasWriteAccess={userHasWriteAccess}
            diffPath={search.diff}
            onSelectDiff={(path) => setSearch({ diff: path })}
            onLabel={onLabel}
            isLabeling={isLabeling}
          />
          {doc.category && (
            <Box bg={panelBg} borderRadius="lg" p={3} borderWidth={1}>
              <ArtifactReleasesPanel
                ownerName={ownerName}
                projectName={projectName}
                path={doc.path}
                userHasWriteAccess={userHasWriteAccess}
                kind={doc.category}
              />
            </Box>
          )}
          {canWrite &&
            !doc.files &&
            doc.sourcePath &&
            /\.(tex|qmd)$/.test(doc.sourcePath) && (
              <Box bg={panelBg} borderRadius="lg" p={3} borderWidth={1}>
                <DocxReviews
                  ownerName={ownerName}
                  projectName={projectName}
                  source={doc.sourcePath}
                  userHasWriteAccess={userHasWriteAccess}
                />
              </Box>
            )}
          {mode === "built" && canMove && (
            <Box borderRadius="lg" p={3} borderWidth={1}>
              <Text fontSize="sm" mb={2}>
                {keptHereThreads === 1
                  ? "1 comment kept on hub rather than in source"
                  : `${keptHereThreads} comments kept on hub rather than in source`}
              </Text>
              <Button
                size="sm"
                variant="primary"
                isLoading={latex.move.isPending}
                onClick={() => latex.move.mutate()}
              >
                Move into source
              </Button>
            </Box>
          )}
          {source.guest && (
            <Box
              borderWidth={1}
              borderColor="purple.300"
              borderRadius="md"
              p={2}
              fontSize="xs"
            >
              <Badge colorScheme="purple" mb={1}>
                {source.guest.trusted
                  ? "Your comments go into document"
                  : "Your comments need approval"}
              </Badge>
              {commentRequest?.note && (
                <Text noOfLines={3} title={commentRequest.note}>
                  {commentRequest.note}
                </Text>
              )}
              {!source.guest.trusted && (
                <Text color="ui.dim">
                  {source.pending.length
                    ? `${source.pending.length} sent for owners to accept`
                    : "Only you and owners see them until accepted"}
                </Text>
              )}
              {source.guest.anonymous && !source.pending.length && (
                <HStack mt={1}>
                  <Input
                    size="xs"
                    placeholder="Name (optional)"
                    value={source.guest.authorName}
                    onChange={(e) =>
                      source.guest?.setAuthorName(e.target.value)
                    }
                  />
                  <Input
                    size="xs"
                    type="email"
                    placeholder="Email (optional)"
                    value={source.guest.authorEmail}
                    onChange={(e) =>
                      source.guest?.setAuthorEmail(e.target.value)
                    }
                  />
                </HStack>
              )}
              {commentRequest?.parentNumber && (
                <Button
                  size="xs"
                  w="full"
                  mt={2}
                  variant="primary"
                  isLoading={finish.isPending}
                  isDisabled={finish.isSuccess}
                  onClick={() => finish.mutate()}
                >
                  {finish.isSuccess ? "Done" : "Mark done"}
                </Button>
              )}
            </Box>
          )}
          {canWrite && source.pending.length > 0 && (
            <Box
              borderWidth={1}
              borderColor="purple.300"
              borderRadius="md"
              p={2}
              fontSize="sm"
            >
              <HStack justify="space-between" mb={2}>
                <Badge colorScheme="purple">
                  {source.pending.length} pending review
                </Badge>
                <Button
                  size="xs"
                  variant="primary"
                  isLoading={source.accept.isPending}
                  onClick={() =>
                    source.accept.mutate(source.pending.map((c) => c.number))
                  }
                >
                  Accept all
                </Button>
              </HStack>
              <Stack spacing={2} maxH="240px" overflowY="auto">
                {source.pending.map((c) => (
                  <Box key={c.number} borderTopWidth={1} pt={2}>
                    <Text fontSize="xs" fontWeight="semibold">
                      {c.author}
                    </Text>
                    {c.highlight && (
                      <Text
                        fontSize="xs"
                        color="ui.dim"
                        fontStyle="italic"
                        noOfLines={1}
                      >
                        “{c.highlight}”
                      </Text>
                    )}
                    <Text fontSize="sm" noOfLines={4}>
                      {c.text}
                    </Text>
                    <HStack mt={1} spacing={2}>
                      <Button
                        size="xs"
                        variant="outline"
                        isDisabled={source.accept.isPending}
                        onClick={() => source.accept.mutate([c.number])}
                      >
                        Accept
                      </Button>
                      <Button
                        size="xs"
                        variant="ghost"
                        isLoading={
                          source.reject.isPending &&
                          source.reject.variables === c.number
                        }
                        onClick={() => source.reject.mutate(c.number)}
                      >
                        Reject
                      </Button>
                    </HStack>
                  </Box>
                ))}
              </Stack>
            </Box>
          )}
          {mode === "source" && canSourceComment && (
            <Text fontSize="xs" color="gray.500" noOfLines={2}>
              {selection ? `On “${selection.text}”` : "Select text to comment"}
            </Text>
          )}
          {mode !== "none" && (
            <CommentsPanel
              key={`${mode}:${sourcePath ?? doc.path}`}
              {...panel}
              focusedId={focusedComment?.id ?? search.comment}
              canResolve={panel.canResolve ?? panel.canComment}
              showResolved={showResolved}
              onShowResolvedChange={setShowResolved}
            />
          )}
        </VStack>
      </Box>
    </>
  )
  // Mounted when opened, so each one starts empty
  const share = canWriteLatest && shareModal.isOpen && (
    <TodoModal
      isOpen
      onClose={shareModal.onClose}
      ownerName={ownerName}
      projectName={projectName}
      isPublic={isPublic}
      target={{
        kind: "document",
        path: latestDoc.sourcePath ?? latestDoc.path,
      }}
      defaultGrant="comment"
    />
  )
  const compare = (
    <ArtifactCompareModal
      isOpen={Boolean(search.compare_open)}
      onClose={() =>
        setSearch({
          compare_open: undefined,
          base_ref: undefined,
          compare_ref: undefined,
          compare_view: undefined,
        })
      }
      ownerName={ownerName}
      projectName={projectName}
      // Without a publication's build, its source, as text
      path={doc.publication && doc.built ? doc.path : historyPath}
      kind={doc.publication && doc.built ? "publication" : "file"}
      sourcePath={doc.built ? doc.sourcePath ?? undefined : undefined}
      initialRef={search.base_ref}
      initialRef2={search.compare_ref}
      initialArtifact={doc.publication ?? undefined}
      compareView={search.compare_view}
      onCompareViewChange={(view) => {
        track("Changed document compare view", { view })
        setSearch({ compare_view: view })
      }}
      onRefsChange={(r1, r2) => setSearch({ base_ref: r1, compare_ref: r2 })}
    />
  )
  if (inline)
    return (
      <Flex direction="column" flex={1} minW={0}>
        <Flex align="center" gap={2} mb={3} fontWeight="semibold" fontSize="lg">
          {header}
        </Flex>
        <Flex minH={0} gap={4}>
          {body}
        </Flex>
        {compare}
        {share}
      </Flex>
    )
  return (
    <Modal
      isOpen
      onClose={onClose}
      size="full"
      motionPreset="none"
      initialFocusRef={modalContentRef}
    >
      <ModalOverlay />
      {/* Nearly full, with a little of the page showing around it */}
      <ModalContent
        ref={modalContentRef}
        maxW="calc(100vw - 48px)"
        minH="unset"
        h="calc(100vh - 48px)"
        my="24px"
        borderRadius="lg"
        overflow="hidden"
      >
        <ModalHeader display="flex" alignItems="center" gap={2} pr={14}>
          {header}
        </ModalHeader>
        <ModalCloseButton />
        <ModalBody pb={6} minH={0} display="flex" gap={4}>
          {body}
        </ModalBody>
        {compare}
        {share}
      </ModalContent>
    </Modal>
  )
}
