/**
 * The hub's editor for documents like Quarto and MyST, for coauthors who
 * work on the writing: the source beside a draft preview rendered in the
 * browser, which runs no code, with figures, tables, and values from the
 * pipeline flagged when they're out of date, and comment threads kept in
 * the source. Saving commits to the project. The draft is also shown on
 * its own, without the editor, e.g., on the files page, and in a viewer for
 * reading and commenting.
 */
import {
  Badge,
  Box,
  Button,
  ButtonGroup,
  Flex,
  FormControl,
  FormLabel,
  Input,
  Kbd,
  LightMode,
  Link,
  Menu,
  MenuButton,
  MenuItem,
  MenuList,
  Modal,
  ModalBody,
  ModalCloseButton,
  ModalContent,
  ModalFooter,
  ModalHeader,
  ModalOverlay,
  Spinner,
  Text,
  Textarea,
  VStack,
  useColorModeValue,
  useDisclosure,
} from "@chakra-ui/react"
import { StateEffect, StateField, Transaction } from "@codemirror/state"
import { Decoration, hoverTooltip, keymap } from "@codemirror/view"
import { useQuery, useQueryClient } from "@tanstack/react-query"
import { useBlocker, useNavigate } from "@tanstack/react-router"
import type { AxiosError } from "axios"
import { EditorView } from "codemirror"
import { load as yamlLoad } from "js-yaml"
import mixpanel from "mixpanel-browser"
import { type ReactNode, useEffect, useMemo, useRef, useState } from "react"
import { FiFile, FiGrid, FiHash, FiImage, FiShare2 } from "react-icons/fi"
import { drawDiagrams } from "../../lib/diagrams"
import HeadingContents, {
  HEADINGS_SCRIPT,
  type SectionProps,
} from "../Common/HeadingContents"
import Tooltip from "../Common/Tooltip"

import {
  type AccessCurrent,
  ProjectsService,
  type Publication,
} from "../../client"
import useAuth from "../../hooks/useAuth"
import useCustomToast from "../../hooks/useCustomToast"
import useGitBuffers from "../../hooks/useGitBuffers"
import { setGuestEditing, setPostLoginRedirect } from "../../lib/auth"
import { appName } from "../../lib/core"
import {
  type ComponentRef,
  type DocumentEngine,
  type FlaggedComponent,
  findSelection,
  flattenValues,
  getLabel,
} from "../../lib/documentEngine"
import {
  type DocumentPreview,
  RenderFailure,
  type RenderProblem,
  getRenderProblems,
} from "../../lib/documentPreview"
import { handleError } from "../../lib/errors"
import { setGitHubReturnTo } from "../../lib/github"
import { getTodoSecretHeaders, saveTodoSecret } from "../../lib/guestAccess"
import { commentDate } from "../../lib/latexComments"
import { type ProjectFile, ext, loadLatexProject } from "../../lib/latexProject"
import { decodeBase64Utf8 } from "../../lib/strings"
import CodeEditorPane from "../Common/CodeEditorPane"
import CommentsPanel from "../Common/CommentsPanel"
import DiscardChangesDialog from "../Common/DiscardChangesDialog"
import TodoModal from "../Projects/TodoModal"
import ComponentModal, { type ComponentTarget } from "./ComponentModal"
import PublicationView from "./PublicationView"

interface DocumentEditorProps {
  // The kind of document, e.g., Quarto
  engine: DocumentEngine
  isOpen: boolean
  onClose: () => void
  ownerName: string
  projectName: string
  docPath: string
  // The stage that builds the document, and its kind, if any
  stage?: string | null
  stageKind?: string | null
  // The document's stage's deps, which can be outside its folder
  deps?: string[] | null
  commentsOpen?: boolean
  onCommentsOpenChange?: (open: boolean) => void
  // What the pipeline last built from the document, if it's a publication
  publication?: Publication
  // Whether saving can commit to the default branch, rather than only
  // suggest changes
  canWrite?: boolean
  // The suggestion changes are saved to, by number, "new" for one started
  // on the first save, or none to edit directly, if allowed
  suggestion?: string
  onSuggestionChange?: (suggestion: string | undefined) => void
  // What someone who can't write can do here, e.g., granted by a to-do, or
  // through a link, and the to-do a new suggestion answers
  access?: AccessCurrent | null
  // What they were asked, e.g., the todo's message, shown while working
  accessNote?: string | null
  // Whether the project is public, for whom a to-do can be for
  isPublic?: boolean
}

// How long typing pauses before the draft renders, unless the engine says,
// and before asking the hub again what it reads, which takes longer
const RENDER_DELAY_MS = 400
const COMPONENTS_DELAY_MS = 1500
// How long the draft has failed to render before the source says where,
// and before the preview says so, since most failures are of something
// half typed, e.g., an inline code's first backtick
const PROBLEM_MARK_DELAY_MS = 1500
const PROBLEM_SHOW_DELAY_MS = 6000

// Where the draft couldn't be rendered, underlined in the source, saying
// why when pointed at
interface ProblemMark {
  from: number
  to: number
  message: string
}
const setProblemMarks = StateEffect.define<ProblemMark[]>()
const problemMarks = StateField.define<ProblemMark[]>({
  create: () => [],
  update: (marks, tr) => {
    for (const effect of tr.effects) {
      if (effect.is(setProblemMarks)) return effect.value
    }
    // Kept on what they mark while it's edited, until the next render
    return tr.docChanged
      ? marks
          .map((m) => ({
            ...m,
            from: tr.changes.mapPos(m.from, 1),
            to: tr.changes.mapPos(m.to, 1),
          }))
          .filter((m) => m.to > m.from)
      : marks
  },
  provide: (field) =>
    EditorView.decorations.from(field, (marks) =>
      Decoration.set(
        marks.map((m) =>
          Decoration.mark({ class: "ck-render-problem" }).range(m.from, m.to),
        ),
        true,
      ),
    ),
})
const PROBLEM_MARKS = [
  problemMarks,
  EditorView.baseTheme({
    ".ck-render-problem": {
      textDecoration: "underline wavy #fc8181",
      textUnderlineOffset: "3px",
    },
  }),
  hoverTooltip(
    (view, pos) => {
      const mark = view.state
        .field(problemMarks)
        .find((m) => pos >= m.from && pos <= m.to)
      if (!mark) return null
      return {
        pos: mark.from,
        end: mark.to,
        above: true,
        create: () => {
          const dom = document.createElement("div")
          dom.textContent = mark.message
          dom.style.cssText = "padding:2px 8px;font-size:12px;max-width:420px"
          return { dom }
        },
      }
    },
    // Gone once what it's about is edited or rendered again
    {
      hideOnChange: true,
      hideOn: (tr) => tr.effects.some((e) => e.is(setProblemMarks)),
    },
  ),
]

// Comments go in the panel rather than the text, and suggested changes look
// like tracked changes
const MARKS_CSS =
  "[data-ck-path]:is(a,code,img),code[data-ck-stage]{cursor:pointer}" +
  ".quarto-edit-comment{display:none}" +
  ".quarto-highlight{background:#fff3a3}" +
  ".quarto-insert{color:#1a7f37;text-decoration:underline}" +
  ".quarto-delete{color:#cf222e;text-decoration:line-through}"

// The page as the preview shows it: marks styled, and its scroll position
// kept across renders, which replace the whole page, by reporting it to the
// editor and starting from the last one
// The page's own links: what Calkit named as a project file or stage, or a
// link to a file in the project, is sent up to open where it came from,
// since there's nothing at its address to load, and one within the page
// scrolls there, since in a srcdoc frame it would load the hub's page
const PREVIEW_LINKS =
  "addEventListener('click',e=>{const n=e.target.closest&&e.target.closest('a[data-ck-path],code[data-ck-path],code[data-ck-stage],img[data-ck-path]');if(n){e.preventDefault();parent.postMessage({ckPreviewOpen:{path:n.dataset.ckPath,stage:n.dataset.ckStage}},'*');return}const a=e.target.closest&&e.target.closest('a[href]');if(!a)return;const h=a.getAttribute('href');if(/^(https?:|mailto:)/i.test(h)){a.target='_blank';return}e.preventDefault();if(h[0]==='#'){const t=document.getElementById(decodeURIComponent(h.slice(1)));if(t)t.scrollIntoView({behavior:'smooth'})}else parent.postMessage({ckPreviewLink:h},'*')})"

// What's selected in the page, and which occurrence of that text it is, so
// a comment can go on it in the source, and the page finds text it's asked
// to, e.g., a comment's highlight. Cmd/Ctrl+S in the page saves, since the
// frame keeps its key events.
const PREVIEW_SELECTION =
  "document.addEventListener('selectionchange',()=>{const s=getSelection();const t=String(s).trim();if(!t||!s.rangeCount)return;const r=document.createRange();r.setStart(document.body,0);r.setEnd(s.getRangeAt(0).startContainer,s.getRangeAt(0).startOffset);const before=r.toString();let n=0,i=-1;while((i=before.indexOf(t,i+1))>=0)n++;parent.postMessage({ckPreviewSelection:{text:t,n}},'*')});addEventListener('message',e=>{if(typeof e.data?.ckPreviewFind==='string'){getSelection().removeAllRanges();window.find(e.data.ckPreviewFind)}});addEventListener('keydown',e=>{if((e.metaKey||e.ctrlKey)&&e.key.toLowerCase()==='s'){e.preventDefault();parent.postMessage({ckPreviewSave:true},'*')}})"

function decoratePreview(html: string, y: number): string {
  // The style in the head, which a page updating in place keeps, e.g.,
  // Typst's, and the script at the end of the body
  const style = `<style>${MARKS_CSS}</style>`
  const head = /<head\b[^>]*>/i.exec(html)
  const styled = head
    ? html.slice(0, head.index + head[0].length) +
      style +
      html.slice(head.index + head[0].length)
    : style + html
  const extra = `<script>addEventListener('load',()=>scrollTo(0,${Math.round(y)}));addEventListener('scroll',()=>parent.postMessage({ckPreviewScroll:scrollY},'*'),{passive:true});${PREVIEW_LINKS};${PREVIEW_SELECTION};${HEADINGS_SCRIPT}</script>`
  // The last one, since an inlined script can hold the text too
  const end = styled.lastIndexOf("</body>")
  return end < 0
    ? styled + extra
    : styled.slice(0, end) + extra + styled.slice(end)
}

// A path in the project, from one relative to the document's folder, or to
// the project with a slash first
function resolvePath(dir: string, href: string): string {
  const parts: string[] = []
  const joined = href.startsWith("/") ? href.slice(1) : dir + href
  // A % that isn't an escape, e.g., in a file's name, is itself
  let decoded = joined
  try {
    decoded = decodeURI(joined)
  } catch {}
  for (const part of decoded.split("/")) {
    if (part === "..") parts.pop()
    else if (part && part !== ".") parts.push(part)
  }
  return parts.join("/")
}

type InsertKind = "figure" | "table" | "value"

const IS_MAC =
  typeof navigator !== "undefined" &&
  /Mac|iPhone|iPad|iPod/.test(navigator.platform)

// What a project declares or Calkit finds, to insert into a document
interface ProjectObjects {
  figures: { path: string; title: string; description?: string | null }[]
  tables: { path: string; title: string; description?: string | null }[]
  results: {
    path: string
    title: string
    key?: string | null
    name?: string | null
  }[]
}

const KIND_ICONS = {
  figure: FiImage,
  table: FiGrid,
  value: FiHash,
  include: FiFile,
}

const INSERT_KEYS: Record<InsertKind, string> = {
  figure: "F",
  table: "T",
  value: "V",
}

// A figure, table, or value picked from the project, written into the
// document as Calkit's component, so it stays tied to where it came from
function InsertComponentModal({
  kind,
  engine,
  objects,
  ownerName,
  projectName,
  onInsert,
  onClose,
}: {
  kind: InsertKind
  engine: DocumentEngine
  objects: ProjectObjects | undefined
  ownerName: string
  projectName: string
  onInsert: (text: string, block: boolean) => void
  onClose: () => void
}) {
  const selectedBg = useColorModeValue("gray.100", "whiteAlpha.200")
  // An input with what it's for above it, since its placeholder goes once
  // it's filled in
  const renderField = (label: string, input: ReactNode) => (
    <FormControl>
      <FormLabel fontSize="xs" color="ui.dim" mb={0.5}>
        {label}
      </FormLabel>
      {input}
    </FormControl>
  )
  const [query, setQuery] = useState("")
  const [path, setPath] = useState("")
  const [caption, setCaption] = useState("")
  const [label, setLabel] = useState("")
  const [key, setKey] = useState("")
  const [format, setFormat] = useState("")
  // A declared value's name, which the document refers to it by
  const [name, setName] = useState<string | null>(null)
  const options =
    kind === "figure"
      ? objects?.figures ?? []
      : kind === "table"
        ? objects?.tables ?? []
        : objects?.results ?? []
  const q = query.toLowerCase()
  const shown = options.filter(
    (o) =>
      !q ||
      o.title.toLowerCase().includes(q) ||
      o.path.toLowerCase().includes(q),
  )
  // A results file's values, to select a key from
  const valuesQuery = useQuery({
    queryKey: ["projects", ownerName, projectName, "values", path],
    queryFn: async () => {
      const item = await ProjectsService.getProjectContents({
        owner_name: ownerName,
        project_name: projectName,
        path,
      }).then((response) => response.data)
      const text = item.content
        ? decodeBase64Utf8(item.content)
        : item.url
          ? await fetch(item.url).then((r) => r.text())
          : ""
      return flattenValues(
        /\.json$/i.test(path) ? JSON.parse(text) : yamlLoad(text),
      )
    },
    enabled: kind === "value" && /\.(json|ya?ml)$/i.test(path),
    retry: false,
  })
  const select = (o: (typeof options)[number]) => {
    setPath(o.path)
    if (kind === "value") {
      const r = o as ProjectObjects["results"][number]
      setKey(r.key ?? "")
      setName(r.name ?? null)
    } else {
      setCaption(
        (o as ProjectObjects["figures"][number]).description || o.title,
      )
      setLabel(getLabel(kind === "figure" ? "fig" : "tbl", o.path))
    }
  }
  const ready = !!path && (kind !== "value" || !!key)
  const insert = () => {
    if (kind === "value") {
      // A name stands for its file, so the key still says which value
      onInsert(engine.syntax.value(name ?? path, key, format), false)
    } else {
      const write =
        kind === "figure" ? engine.syntax.figure : engine.syntax.table
      onInsert(
        write(
          path,
          label || getLabel(kind === "figure" ? "fig" : "tbl", path),
          caption,
        ),
        true,
      )
    }
  }
  return (
    <Modal isOpen onClose={onClose} size="xl" isCentered>
      <ModalOverlay />
      <ModalContent>
        <ModalHeader fontSize="md">Insert {kind}</ModalHeader>
        <ModalCloseButton />
        <ModalBody>
          <Input
            size="sm"
            placeholder={`Search ${kind === "value" ? "results" : `${kind}s`}`}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            autoFocus
            mb={2}
          />
          <Box
            maxH="200px"
            overflowY="auto"
            borderWidth="1px"
            borderRadius="md"
            mb={3}
          >
            {!objects ? (
              <Flex justify="center" p={3}>
                <Spinner size="sm" />
              </Flex>
            ) : shown.length === 0 ? (
              <Text fontSize="sm" color="ui.dim" p={2}>
                None found; enter a path below
              </Text>
            ) : (
              shown.map((o) => (
                <Box
                  key={`${o.path}:${(o as { key?: string | null }).key ?? ""}`}
                  px={2}
                  py={1}
                  cursor="pointer"
                  bg={o.path === path ? selectedBg : undefined}
                  _hover={{ bg: selectedBg }}
                  onClick={() => select(o)}
                >
                  <Text fontSize="sm" noOfLines={1}>
                    {o.title}
                  </Text>
                  <Text fontSize="xs" color="ui.dim" noOfLines={1}>
                    {o.path}
                    {(o as { key?: string | null }).key
                      ? ` · ${(o as { key?: string | null }).key}`
                      : ""}
                  </Text>
                </Box>
              ))
            )}
          </Box>
          <VStack align="stretch" spacing={2}>
            {renderField(
              "Path",
              <Input
                size="sm"
                placeholder={`e.g., ${
                  kind === "value"
                    ? "results/fit.json"
                    : kind === "table"
                      ? "results/fits.csv"
                      : "figures/fit.png"
                }`}
                value={path}
                onChange={(e) => {
                  setPath(e.target.value)
                  setName(null)
                }}
              />,
            )}
            {kind === "value" ? (
              <>
                {valuesQuery.data && valuesQuery.data.length > 0 && (
                  <Box
                    maxH="140px"
                    overflowY="auto"
                    borderWidth="1px"
                    borderRadius="md"
                  >
                    {valuesQuery.data.map(([k, v]) => (
                      <Flex
                        key={k}
                        px={2}
                        py={0.5}
                        fontSize="sm"
                        cursor="pointer"
                        bg={k === key ? selectedBg : undefined}
                        _hover={{ bg: selectedBg }}
                        onClick={() => setKey(k)}
                      >
                        <Text flex="1" fontFamily="mono" noOfLines={1}>
                          {k}
                        </Text>
                        <Text color="ui.dim" noOfLines={1}>
                          {String(v)}
                        </Text>
                      </Flex>
                    ))}
                  </Box>
                )}
                <Flex gap={2}>
                  {renderField(
                    "Key",
                    <Input
                      size="sm"
                      placeholder="e.g., fit.slope"
                      value={key}
                      onChange={(e) => setKey(e.target.value)}
                    />,
                  )}
                  <Box width="140px" flexShrink={0}>
                    {renderField(
                      "Format",
                      <Input
                        size="sm"
                        placeholder="e.g., .3f"
                        value={format}
                        onChange={(e) => setFormat(e.target.value)}
                      />,
                    )}
                  </Box>
                </Flex>
              </>
            ) : (
              <>
                {renderField(
                  "Caption",
                  <Input
                    size="sm"
                    value={caption}
                    onChange={(e) => setCaption(e.target.value)}
                  />,
                )}
                {engine.syntax.labeled !== false &&
                  renderField(
                    "Label, for cross-references",
                    <Input
                      size="sm"
                      placeholder={`e.g., ${kind === "figure" ? "fig" : "tbl"}-fit`}
                      value={label}
                      onChange={(e) => setLabel(e.target.value)}
                    />,
                  )}
              </>
            )}
          </VStack>
        </ModalBody>
        <ModalFooter gap={3}>
          <Button size="sm" onClick={onClose}>
            Cancel
          </Button>
          <Button
            size="sm"
            variant="primary"
            isDisabled={!ready}
            onClick={insert}
          >
            Insert
          </Button>
        </ModalFooter>
      </ModalContent>
    </Modal>
  )
}

const DocumentEditor = ({
  engine,
  isOpen,
  onClose,
  ownerName,
  projectName,
  docPath,
  stage,
  stageKind,
  deps,
  commentsOpen: commentsOpenProp,
  onCommentsOpenChange: onCommentsOpenChangeProp,
  publication,
  canWrite = true,
  suggestion,
  onSuggestionChange,
  access,
  accessNote,
  isPublic = false,
}: DocumentEditorProps) => {
  const showToast = useCustomToast()
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  // Kept here when the page doesn't keep it, e.g., in its address
  const [ownCommentsOpen, setOwnCommentsOpen] = useState(false)
  const commentsOpen = onCommentsOpenChangeProp
    ? Boolean(commentsOpenProp)
    : ownCommentsOpen
  const onCommentsOpenChange = onCommentsOpenChangeProp ?? setOwnCommentsOpen
  const { user } = useAuth()
  const viewRef = useRef<EditorView | null>(null)
  const contentRef = useRef<HTMLElement | null>(null)
  const frameRef = useRef<HTMLIFrameElement | null>(null)
  const previewRef = useRef<DocumentPreview | null>(null)
  const componentsRef = useRef<{
    files: ProjectFile[]
    written: ProjectFile[]
  }>({ files: [], written: [] })
  const fetchedRef = useRef<Map<string, ProjectFile | null>>(new Map())
  const scrollRef = useRef(0)
  const renderTimerRef = useRef<number | null>(null)
  const componentsTimerRef = useRef<number | null>(null)
  // What the hub last said the draft reads, as a key to tell a change by,
  // or null before it's said
  const componentsKeyRef = useRef<string | null>(null)
  // The latest request for what the draft reads, so an older answer arriving
  // later doesn't replace a newer one
  const componentsSeqRef = useRef(0)
  // Set when closing on purpose, so leaving isn't asked about again
  const leavingRef = useRef(false)
  // Where this editor has kept unsaved edits in the browser, or found
  // some, which only it lets go of, not one open elsewhere with none
  const unsavedKeysRef = useRef(new Set<string>())
  // Kept edits that couldn't be put back, e.g., to a file that didn't
  // load, which stay kept
  const unrestoredRef = useRef<Record<string, { base: string; text: string }>>(
    {},
  )
  const renderingRef = useRef(false)
  const pendingRenderRef = useRef(false)
  const initializedRef = useRef(false)
  const commitInputRef = useRef<HTMLInputElement>(null)
  const commitModal = useDisclosure()
  const discardDialog = useDisclosure()
  const [ready, setReady] = useState(false)
  const [activePath, setActivePath] = useState(docPath)
  const activePathRef = useRef(activePath)
  activePathRef.current = activePath
  const [html, setHtml] = useState<string | null>(null)
  // The page the frame has, which an engine updating in place sends the
  // next one to
  const htmlRef = useRef(html)
  htmlRef.current = html
  const [renderError, setRenderError] = useState<string | null>(null)
  // How far along a failure to render is in being told: not yet, where
  // in the source, then in the preview too
  const [problemStage, setProblemStage] = useState<
    "hidden" | "marked" | "shown"
  >("hidden")
  // Where in the source the last render failed, or what it left out
  const [located, setLocated] = useState<RenderProblem[]>([])
  const failing = renderError !== null
  const renderProblems = useMemo(
    () => (failing ? located : []),
    [failing, located],
  )
  const unreadParts = useMemo(
    () => (failing ? [] : located),
    [failing, located],
  )
  const problemStageRef = useRef(problemStage)
  problemStageRef.current = problemStage
  // From when it first fails, not each time it fails again while typing
  useEffect(() => {
    setProblemStage("hidden")
    if (!failing) return
    const timers = [
      window.setTimeout(() => setProblemStage("marked"), PROBLEM_MARK_DELAY_MS),
      window.setTimeout(() => setProblemStage("shown"), PROBLEM_SHOW_DELAY_MS),
    ]
    return () => timers.forEach(window.clearTimeout)
  }, [failing])
  const [rendering, setRendering] = useState(false)
  const [loadingEngine, setLoadingEngine] = useState(true)
  const [problems, setProblems] = useState<string[]>([])
  const [flagged, setFlagged] = useState<FlaggedComponent[]>([])
  // The file each component is, by how the document names it, e.g., a
  // figure by the name calkit.yaml gives it
  const [componentPaths, setComponentPaths] = useState<Record<string, string>>(
    {},
  )
  const getComponentPath = (source: string) => componentPaths[source] ?? source
  const [docVersion, setDocVersion] = useState(0)
  const [showResolvedComments, setShowResolvedComments] = useState(false)
  const [view, setView] = useState<"draft" | "pipeline">("draft")
  // What's open over the editor to see where it came from
  const [target, setTarget] = useState<ComponentTarget | null>(null)
  // What's being picked to insert at the cursor
  const [inserting, setInserting] = useState<InsertKind | null>(null)
  const docDir = docPath.includes("/")
    ? docPath.slice(0, docPath.lastIndexOf("/") + 1)
    : ""
  // Saved here, so the pipeline's output is behind until it runs again
  const [savedHere, setSavedHere] = useState(false)
  const previewPath = engine.getPreviewPath(activePath, docPath)
  const defaultMessage = `Update ${docPath}`
  const [commitMessage, setCommitMessage] = useState(defaultMessage)
  // Suggesting saves to a suggestion of the user's: a branch, submitted as
  // a pull request. Its files load at its head, since a branch just pushed
  // may not be in the hub's clone yet.
  const suggesting = !canWrite || suggestion !== undefined
  // Someone granted edits saves through a suggestion too, but one going
  // straight to the default branch
  const editingByRequest = !canWrite && access?.action === "edit"
  const initialSuggestion =
    suggestion && suggestion !== "new" ? Number(suggestion) : null
  const [suggestionNumber, setSuggestionNumber] = useState<number | null>(
    initialSuggestion,
  )
  const suggestionNumberRef = useRef(suggestionNumber)
  suggestionNumberRef.current = suggestionNumber
  const suggestionHeadRef = useRef<string | null>(null)
  const suggestionKey = [
    "projects",
    ownerName,
    projectName,
    "suggestions",
    suggestionNumber,
  ]
  // Someone not signed in, with a link, whose suggestion is theirs by a
  // secret kept in the browser, unless the link is their own, which says
  // who they are
  const anonymous = !user && access?.via === "link"
  const askName = anonymous && !access?.personal
  const [authorName, setAuthorName] = useState("")
  // As last given, for a save that starts before the next render
  const authorNameRef = useRef(authorName)
  authorNameRef.current = authorName
  const [authorEmail, setAuthorEmail] = useState("")
  const getSecretHeaders = () => getTodoSecretHeaders(ownerName, projectName)
  const fetchSuggestion = async () => {
    const state = await ProjectsService.getProjectSuggestion({
      owner_name: ownerName,
      project_name: projectName,
      number: suggestionNumberRef.current!,
      ...getSecretHeaders(),
    }).then((response) => response.data)
    suggestionHeadRef.current = state.exists ? state.head_sha ?? null : null
    queryClient.setQueryData(
      ["projects", ownerName, projectName, "suggestions", state.number],
      state,
    )
    return state
  }
  const suggestionQuery = useQuery({
    queryKey: suggestionKey,
    queryFn: fetchSuggestion,
    enabled: suggesting && isOpen && Boolean(suggestionNumber),
    staleTime: 0,
  })
  const contribution =
    suggesting && suggestionNumber ? suggestionQuery.data : undefined
  const saveToSuggestion = async (
    files: { path: string; text: string }[],
    message: string,
    savedOn: string | null,
  ) => {
    let base = savedOn
    if (!suggestionNumberRef.current) {
      const created = await ProjectsService.postProjectSuggestion({
        owner_name: ownerName,
        project_name: projectName,
        suggestionPost: {
          doc_path: docPath,
          parent_number: access?.todo_number ?? null,
          direct: editingByRequest,
          author_name: askName ? authorNameRef.current.trim() || null : null,
          author_email: askName ? authorEmail.trim() || null : null,
        },
        ...getSecretHeaders(),
      }).then((response) => response.data)
      if (created.secret) {
        saveTodoSecret(ownerName, projectName, created.secret)
      }
      // Unsaved edits are kept under the suggestion from here on
      writeUnsaved(created.number)
      try {
        if (unsavedKeysRef.current.delete(getUnsavedKey("new"))) {
          localStorage.removeItem(getUnsavedKey("new"))
        }
      } catch {
        // Not allowed, so nothing was kept
      }
      queryClient.invalidateQueries({
        queryKey: ["projects", ownerName, projectName, "todos"],
      })
      suggestionNumberRef.current = created.number
      setSuggestionNumber(created.number)
      onSuggestionChange?.(String(created.number))
    }
    for (const { path, text } of files) {
      const state = await ProjectsService.postProjectSuggestionFile({
        owner_name: ownerName,
        project_name: projectName,
        number: suggestionNumberRef.current!,
        suggestionFile: { path, text, message, base: base ?? "" },
        ...getSecretHeaders(),
      }).then((response) => response.data)
      suggestionHeadRef.current = state.head_sha ?? null
      queryClient.setQueryData(
        ["projects", ownerName, projectName, "suggestions", state.number],
        state,
      )
      base = state.head_sha ?? null
    }
  }
  const git = useGitBuffers({
    ownerName,
    projectName,
    enabled: ready && isOpen,
    isEditable: (path) => engine.editable.has(ext(path)),
    editorName: engine.name,
    ...(suggesting && {
      saveFiles: saveToSuggestion,
      // Before the first save, it builds on the default branch
      fetchHead: async () => {
        if (suggestionNumberRef.current) {
          const state = await fetchSuggestion()
          if (state.exists) return state.head_sha ?? null
        }
        const head = await ProjectsService.getProjectGitRemoteHead({
          owner_name: ownerName,
          project_name: projectName,
        }).then((response) => response.data)
        return head.sha ?? null
      },
    }),
  })
  const loadFiles = (fresh?: boolean) =>
    loadLatexProject(ownerName, projectName, docPath, deps, {
      fresh,
      kinds: engine.kinds,
      ref: suggesting ? suggestionHeadRef.current ?? undefined : undefined,
    })
  // Unsaved edits, kept in the browser between visits, e.g., while signing
  // in to save, with what they were edited on to merge them with what's
  // there by the next
  const getUnsavedKey = (id: number | string | null) =>
    `calkit:unsaved:${ownerName}/${projectName}/${docPath}:${
      id ?? (suggesting ? "new" : "edit")
    }`
  const writeUnsaved = (
    id: number | string | null = suggestionNumberRef.current,
  ) => {
    const key = getUnsavedKey(id)
    const edits = { ...unrestoredRef.current }
    for (const path of git.dirtyRef.current) {
      const base = git.baseBuffersRef.current.get(path) ?? ""
      const text = git.buffersRef.current.get(path) ?? ""
      // Not one just saved, which is still listed until the next render
      if (base !== text) edits[path] = { base, text }
    }
    try {
      if (Object.keys(edits).length) {
        localStorage.setItem(key, JSON.stringify(edits))
        unsavedKeysRef.current.add(key)
      } else if (unsavedKeysRef.current.delete(key)) {
        // Saved or undone here; another editor's, e.g., in another tab,
        // stay kept
        localStorage.removeItem(key)
      }
    } catch {
      // Full, or not allowed; they're still in the editor
    }
  }
  // To the other way of saving, with what's unsaved kept for the editor
  // that's made again for it
  const switchMode = (to: "new" | undefined) => {
    // Only where the editor is made again for it, and not to the way it's in
    if (!onSuggestionChange || (to === "new") === suggesting) return
    if (git.dirtyRef.current.size) {
      const key = getUnsavedKey(suggestionNumberRef.current)
      writeUnsaved(to ?? "edit")
      leavingRef.current = true
      try {
        if (unsavedKeysRef.current.delete(key)) localStorage.removeItem(key)
      } catch {
        // Not allowed, so nothing was kept
      }
    }
    onSuggestionChange(to)
  }
  // What a save said of Calkit's GitHub App not reaching their fork
  const [appNeeded, setAppNeeded] = useState<string | null>(null)
  // To GitHub to add it, and back to their edits, kept in the browser
  const addApp = () => {
    writeUnsaved()
    setGitHubReturnTo(`${window.location.pathname}${window.location.search}`)
    leavingRef.current = true
    window.location.href = `https://github.com/apps/${appName}/installations/new`
  }
  const signIn = () => {
    writeUnsaved()
    setGuestEditing(`/${ownerName}/${projectName}`)
    setPostLoginRedirect(`${window.location.pathname}${window.location.search}`)
    leavingRef.current = true
    navigate({ to: "/login" })
  }
  const pullMain = async () => {
    try {
      await ProjectsService.postProjectSuggestionPull({
        owner_name: ownerName,
        project_name: projectName,
        number: suggestionNumberRef.current!,
        ...getSecretHeaders(),
      })
      await pull()
    } catch (e) {
      handleError(e as AxiosError, showToast)
    }
  }
  // Kept as they're made, and once they're saved, let go
  // biome-ignore lint/correctness/useExhaustiveDependencies: keeps whatever's unsaved while open
  useEffect(() => {
    if (!ready || !isOpen) return
    const timer = window.setInterval(() => {
      if (!leavingRef.current) writeUnsaved()
    }, 2000)
    return () => window.clearInterval(timer)
  }, [ready, isOpen])
  const submitModal = useDisclosure()
  const shareModal = useDisclosure()
  const [submitTitle, setSubmitTitle] = useState("")
  const [submitNote, setSubmitNote] = useState("")
  const [submitting, setSubmitting] = useState(false)
  // Kept while signing in, to pick submitting up again after
  const submitAfterSignInKey = `calkit:submit:${ownerName}/${projectName}/${docPath}`
  const requestSubmit = () => {
    if (git.saving || !ready) return
    if (!user && !anonymous) {
      try {
        sessionStorage.setItem(submitAfterSignInKey, "1")
      } catch {
        // Not allowed, so they select it again once back
      }
      signIn()
      return
    }
    const unresolved = git.unresolved()
    if (unresolved.length > 0) {
      showToast(
        "Resolve conflicts first",
        `Remove the conflict markers (<<<<<<<) in: ${unresolved.join(", ")}`,
        "error",
      )
      return
    }
    setSubmitTitle(contribution?.title ?? "")
    submitModal.onOpen()
  }
  // biome-ignore lint/correctness/useExhaustiveDependencies: once, when back from signing in
  useEffect(() => {
    if (!ready || !user || !suggesting) return
    try {
      if (!sessionStorage.getItem(submitAfterSignInKey)) return
      sessionStorage.removeItem(submitAfterSignInKey)
    } catch {
      return
    }
    if (git.dirtyRef.current.size > 0) requestSubmit()
  }, [ready, user])
  const submit = async () => {
    setSubmitting(true)
    try {
      // Unsaved edits are saved first, described by its title
      if (git.dirtyRef.current.size > 0) {
        const message = submitTitle.trim() || `Suggestions for ${docPath}`
        if (!(await save(message, true))) return
      }
      const state = await ProjectsService.postProjectSuggestionSubmission({
        owner_name: ownerName,
        project_name: projectName,
        number: suggestionNumberRef.current!,
        ...getSecretHeaders(),
        suggestionSubmission: {
          title: submitTitle || `Suggestions for ${docPath}`,
          body: submitNote || null,
        },
      }).then((response) => response.data)
      queryClient.setQueryData(
        ["projects", ownerName, projectName, "suggestions", state.number],
        state,
      )
      queryClient.invalidateQueries({
        queryKey: ["projects", ownerName, projectName, "todos"],
      })
      queryClient.invalidateQueries({ queryKey: ["user", "todos"] })
      submitModal.onClose()
      showToast(
        "Submitted",
        anonymous
          ? "Project's owners will review"
          : `PR #${state.pr_number} opened`,
        "success",
      )
    } catch (e) {
      handleError(e as AxiosError, showToast)
    } finally {
      setSubmitting(false)
    }
  }
  const {
    data: projectFiles,
    error: loadError,
    refetch: retryLoad,
    isFetching: loadingFiles,
  } = useQuery({
    queryKey: [
      "projects",
      ownerName,
      projectName,
      "document-project",
      engine.name,
      docPath,
      // A suggestion's files are at its own head
      initialSuggestion ?? (suggesting ? "new" : "edit"),
    ],
    // Fresh, at least as new as the commit read first, which is what saving
    // checks against. Without the document itself, nothing opens to edit,
    // since saving would replace it with what's shown.
    queryFn: async () => {
      const commitSha = await git.fetchRemoteHead()
      const files = await loadFiles(true)
      if (!files.some((f) => f.path === docPath && f.kind === "text")) {
        throw new Error(`${docPath} not loaded`)
      }
      return { commitSha, files }
    },
    enabled: isOpen,
    staleTime: 0,
    retry: 1,
  })
  // Files and the preview's engine, once
  // biome-ignore lint/correctness/useExhaustiveDependencies: runs once, when the files arrive
  useEffect(() => {
    if (!projectFiles || initializedRef.current) return
    initializedRef.current = true
    git.addFiles(projectFiles.files, projectFiles.commitSha)
    try {
      // Or those made signed out by someone who turned out to be a writer
      const fromNew = !suggesting && !localStorage.getItem(getUnsavedKey(null))
      const key = getUnsavedKey(fromNew ? "new" : suggestionNumberRef.current)
      const stored = localStorage.getItem(key)
      // This editor's to keep up from here on
      if (stored !== null && !fromNew) unsavedKeysRef.current.add(key)
      const kept = JSON.parse(stored ?? "{}") as Record<
        string,
        { base: string; text: string }
      >
      if (fromNew) localStorage.removeItem(key)
      for (const [path, edit] of Object.entries(kept)) {
        if (!git.restore(path, edit.base, edit.text)) {
          unrestoredRef.current[path] = edit
        }
      }
    } catch {
      // Unreadable, so there's nothing to restore
    }
    setActivePath(docPath)
    setReady(true)
  }, [projectFiles, docPath])
  useEffect(() => {
    if (!isOpen) return
    leavingRef.current = false
    mixpanel.track(`Opened ${engine.name} editor`, {
      project: `${ownerName}/${projectName}`,
      doc_path: docPath,
    })
    const preview = engine.createPreview()
    previewRef.current = preview
    preview.ready.then(
      () => setLoadingEngine(false),
      (e) => {
        setLoadingEngine(false)
        setRenderError(`Couldn't load ${engine.name}: ${e}`)
      },
    )
    const onMessage = (event: MessageEvent) => {
      if (event.source !== frameRef.current?.contentWindow) return
      if (typeof event.data?.ckPreviewScroll === "number") {
        scrollRef.current = event.data.ckPreviewScroll
        return
      }
      // Only what the reader does in the page, not what its own script
      // does, e.g., a project's, which could move the editor's selection
      // while someone types
      if (document.activeElement !== frameRef.current) return
      if (event.data?.ckPreviewOpen) {
        const { path, stage } = event.data.ckPreviewOpen
        openTargetRef.current({
          path: typeof path === "string" ? path : undefined,
          stage: typeof stage === "string" ? stage : undefined,
        })
      } else if (typeof event.data?.ckPreviewLink === "string") {
        // Relative to the document, without its fragment or query
        const href = event.data.ckPreviewLink.split(/[?#]/)[0]
        const dir = docPath.slice(0, docPath.lastIndexOf("/") + 1)
        if (href) openTargetRef.current({ path: resolvePath(dir, href) })
      } else if (event.data?.ckPreviewSave) {
        requestSaveRef.current()
      } else if (event.data?.ckPreviewSelection) {
        // Selected in the page: selected in the source too, so a comment
        // goes on it
        const { text, n } = event.data.ckPreviewSelection
        const view = viewRef.current
        if (!view || typeof text !== "string" || typeof n !== "number") return
        const range = findSelection(view.state.doc.toString(), text, n)
        if (range) {
          view.dispatch({
            selection: { anchor: range[0], head: range[1] },
            scrollIntoView: true,
          })
        }
      }
    }
    window.addEventListener("message", onMessage)
    return () => {
      window.removeEventListener("message", onMessage)
      if (renderTimerRef.current) window.clearTimeout(renderTimerRef.current)
      if (componentsTimerRef.current) {
        window.clearTimeout(componentsTimerRef.current)
      }
      componentsKeyRef.current = null
      preview.terminate()
      previewRef.current = null
    }
  }, [engine, isOpen, ownerName, projectName, docPath])
  // Renders what's in the editor, one at a time, with one more queued if
  // edits arrive meanwhile
  const render = async () => {
    const preview = previewRef.current
    if (!preview) return
    if (renderingRef.current) {
      pendingRenderRef.current = true
      return
    }
    renderingRef.current = true
    setRendering(true)
    try {
      // Asked for first only, then again in the background as the text
      // changes, so a draft doesn't wait on the hub
      if (componentsKeyRef.current === null) await loadComponents()
      // What Calkit writes goes last, so a copy committed to the project
      // doesn't replace it
      const files = new Map<string, string | Uint8Array>()
      const add = (f: ProjectFile) =>
        files.set(f.path, f.kind === "text" ? f.text ?? "" : f.bytes!)
      componentsRef.current.files.forEach(add)
      for (const [path, bytes] of git.binariesRef.current) {
        files.set(path, bytes)
      }
      for (const [path, text] of git.buffersRef.current) {
        files.set(path, text)
      }
      componentsRef.current.written.forEach(add)
      preview.setFiles(files)
      // Without what can't be read, rather than nothing, when there's no
      // page yet or it's failed a while; else the last page stays while
      // what's being typed is, for a moment, not readable
      const rendered = await preview.render(
        previewPath,
        !htmlRef.current || problemStageRef.current === "shown",
      )
      const page = await drawDiagrams(rendered.html)
      const frame = frameRef.current?.contentWindow
      if (engine.updatesInPlace && frame && htmlRef.current) {
        frame.postMessage({ ckPreviewUpdate: page }, "*")
      } else {
        setHtml(decoratePreview(page, scrollRef.current))
      }
      setRenderError(null)
      setLocated(rendered.problems)
    } catch (e) {
      const error = e instanceof Error ? e.message : String(e)
      setRenderError(error)
      setLocated(
        (e instanceof RenderFailure && e.problems) || getRenderProblems(error),
      )
    } finally {
      renderingRef.current = false
      setRendering(false)
      if (pendingRenderRef.current) {
        pendingRenderRef.current = false
        void renderRef.current()
      }
    }
  }
  // The latest render, which a queued one calls, so it previews the file
  // open now
  const renderRef = useRef(render)
  renderRef.current = render
  // Once it's failed a while, again without what can't be read
  useEffect(() => {
    if (problemStage === "shown") void renderRef.current()
  }, [problemStage])
  // What the draft reads, from the hub, saying whether that changed
  const loadComponents = async (): Promise<boolean> => {
    const seq = ++componentsSeqRef.current
    const sources: Record<string, string> = {}
    for (const path of git.dirtyRef.current) {
      sources[path] = git.buffersRef.current.get(path) ?? ""
    }
    try {
      const found = await engine.loadComponents(
        ownerName,
        projectName,
        previewPath,
        sources,
        fetchedRef.current,
      )
      if (seq !== componentsSeqRef.current) return false
      componentsRef.current = found
      setProblems(found.problems)
      setFlagged(found.flagged)
      const dir = previewPath.slice(0, previewPath.lastIndexOf("/") + 1)
      setComponentPaths(
        Object.fromEntries(
          Object.entries(found.urls).map(([source, url]) => [
            source,
            resolvePath(dir, url),
          ]),
        ),
      )
    } catch (e) {
      if (seq !== componentsSeqRef.current) return false
      componentsRef.current = { files: [], written: [] }
      setComponentPaths({})
      setFlagged([])
      setProblems([`Components not loaded: ${String(e)}`])
    }
    const key = JSON.stringify(
      [...componentsRef.current.files, ...componentsRef.current.written].map(
        (f) => [f.path, f.kind === "text" ? f.text : f.bytes?.length],
      ),
    )
    const changed = key !== componentsKeyRef.current
    componentsKeyRef.current = key
    return changed
  }
  const loadComponentsRef = useRef(loadComponents)
  loadComponentsRef.current = loadComponents
  // A file the project has that the source names, e.g., a component's
  // src, opens where it came from, by hovering or Cmd/Ctrl-clicking it
  const getNamedPath = (text: string): string | null => {
    const known = (p: string) =>
      componentsRef.current.files.some((f) => f.path === p) ||
      git.buffersRef.current.has(p) ||
      git.binariesRef.current.has(p) ||
      fetchedRef.current.get(p) != null
    for (const p of [resolvePath(docDir, text), resolvePath("", text)]) {
      if (known(p)) return p
    }
    return null
  }
  const getNamedPathRef = useRef(getNamedPath)
  getNamedPathRef.current = getNamedPath
  // What a click names: a file open here is shown in the editor, since one
  // edited elsewhere would be saved separately, and anything else opens
  // where it came from
  const openTarget = (t: ComponentTarget) => {
    if (t.path && !t.stage && git.textPaths.includes(t.path)) {
      setTarget(null)
      setActivePath(t.path)
    } else {
      setTarget(t)
    }
  }
  const openTargetRef = useRef(openTarget)
  openTargetRef.current = openTarget
  const sourceLinks = useMemo(() => {
    const find = (view: EditorView, pos: number) => {
      const line = view.state.doc.lineAt(pos)
      for (const m of line.text.matchAll(/[\w./-]+\.\w+/g)) {
        const from = line.from + m.index
        const to = from + m[0].length
        if (pos < from || pos > to) continue
        const path = getNamedPathRef.current(m[0])
        return path ? { from, to, path } : null
      }
      return null
    }
    return [
      hoverTooltip((view, pos) => {
        const found = find(view, pos)
        if (!found) return null
        return {
          pos: found.from,
          end: found.to,
          above: true,
          create: () => {
            const dom = document.createElement("button")
            dom.textContent = "Where it came from"
            dom.style.cssText = "padding:2px 8px;font-size:12px;cursor:pointer"
            dom.onclick = () => openTargetRef.current({ path: found.path })
            return { dom }
          },
        }
      }),
      EditorView.domEventHandlers({
        click: (event, view) => {
          if (!(event.metaKey || event.ctrlKey)) return false
          const pos = view.posAtCoords({ x: event.clientX, y: event.clientY })
          const found = pos === null ? null : find(view, pos)
          if (!found) return false
          openTargetRef.current({ path: found.path })
          return true
        },
      }),
      // Inserting Calkit's components, without knowing their syntax, into
      // prose, as the menu does
      keymap.of(
        (Object.keys(INSERT_KEYS) as InsertKind[]).map((kind) => ({
          key: `Mod-Alt-${INSERT_KEYS[kind].toLowerCase()}`,
          run: () => {
            if (!engine.isProse(activePathRef.current)) return false
            setInserting(kind)
            return true
          },
        })),
      ),
      PROBLEM_MARKS,
    ]
  }, [engine])
  // Where the draft's render fails in the file that's open, from there to
  // its line's end, once it's failed for a moment
  // biome-ignore lint/correctness/useExhaustiveDependencies: the view is made again for each file
  useEffect(() => {
    const view = viewRef.current
    if (!view) return
    const marks: ProblemMark[] = []
    for (const p of [
      ...(problemStage === "hidden" ? [] : renderProblems),
      ...unreadParts,
    ]) {
      if (p.path !== activePath) continue
      // Not one reported outside the file, which has no line to mark
      if (p.line < 1 || p.line > view.state.doc.lines) continue
      const line = view.state.doc.line(p.line)
      const from = Math.min(line.from + Math.max(p.column - 1, 0), line.to)
      // An empty one can't be marked, so its whole line is, if it has any
      const start = from < line.to ? from : line.from
      if (start < line.to) {
        marks.push({ from: start, to: line.to, message: p.message })
      }
    }
    view.dispatch({ effects: setProblemMarks.of(marks) })
  }, [renderProblems, unreadParts, problemStage, activePath, ready])
  // To where a render failed, in whichever file that is
  const jumpRef = useRef<RenderProblem | null>(null)
  const jump = () => {
    const view = viewRef.current
    const to = jumpRef.current
    if (!view || !to || to.path !== activePathRef.current) return
    jumpRef.current = null
    if (to.line < 1 || to.line > view.state.doc.lines) return
    const line = view.state.doc.line(to.line)
    view.dispatch({
      selection: {
        anchor: Math.min(line.from + Math.max(to.column - 1, 0), line.to),
      },
      scrollIntoView: true,
    })
    view.focus()
  }
  const goToProblem = (problem: RenderProblem) => {
    jumpRef.current = problem
    if (problem.path === activePath) jump()
    else if (git.textPaths.includes(problem.path)) setActivePath(problem.path)
  }
  // biome-ignore lint/correctness/useExhaustiveDependencies: once its file is the one open
  useEffect(jump, [activePath])
  // The project's figures, tables, and results, by title, to insert and
  // to name what the document shows
  const { data: objects } = useQuery({
    queryKey: ["projects", ownerName, projectName, "document-objects"],
    queryFn: async (): Promise<ProjectObjects> => {
      const ids = { owner_name: ownerName, project_name: projectName }
      const [figures, tables, results] = await Promise.all([
        ProjectsService.getProjectFigures({ ...ids, limit: 100 }).then(
          (r) => r.data.items,
          () => [],
        ),
        ProjectsService.getProjectTables(ids).then(
          (r) => r.data,
          () => [],
        ),
        ProjectsService.getProjectResults(ids).then(
          (r) => r.data,
          () => [],
        ),
      ])
      return { figures, tables, results }
    },
    enabled: isOpen,
  })
  // What the document's files show, once each
  // biome-ignore lint/correctness/useExhaustiveDependencies: docVersion says the buffers changed
  const referenced = useMemo(() => {
    const seen = new Set<string>()
    const out: ComponentRef[] = []
    for (const p of git.textPaths) {
      if (!engine.isProse(p)) continue
      for (const c of engine.syntax.find(git.buffersRef.current.get(p) ?? "")) {
        const id = `${c.kind}:${c.path}:${c.key ?? ""}`
        if (seen.has(id)) continue
        seen.add(id)
        out.push(c)
      }
    }
    return out
  }, [engine, git.textPaths, docVersion, ready])
  // A value can name its results file
  const getResultsPath = (source: string) =>
    objects?.results.find((r) => r.name === source)?.path ?? source
  const getTitle = (c: ComponentRef): string => {
    if (c.kind === "value") {
      const path = getResultsPath(c.path)
      return (
        objects?.results.find((r) => r.path === path && r.key === c.key)
          ?.title ??
        c.key ??
        c.path
      )
    }
    const list = c.kind === "table" ? objects?.tables : objects?.figures
    return (
      list?.find((o) => o.path === getComponentPath(c.path))?.title ??
      c.path.split("/").pop() ??
      c.path
    )
  }
  // A component written at the cursor: a block on lines of its own, after
  // the paragraph the cursor's in, and a value right where it is
  const insert = (text: string, block: boolean) => {
    const view = viewRef.current
    setInserting(null)
    if (!view) return
    const { from, to } = view.state.selection.main
    if (!block) {
      view.dispatch({
        changes: { from, to, insert: text },
        selection: { anchor: from + text.length },
      })
      view.focus()
      return
    }
    const doc = view.state.doc
    let line = doc.lineAt(to)
    while (line.text.trim() && line.number < doc.lines) {
      const next = doc.line(line.number + 1)
      if (!next.text.trim()) break
      line = next
    }
    // Lines of its own, apart from what's around it
    const prevLine = line.number > 1 ? doc.line(line.number - 1) : null
    const before = line.text.trim() ? "\n\n" : prevLine?.text.trim() ? "\n" : ""
    const nextLine = line.number < doc.lines ? doc.line(line.number + 1) : null
    const after = !nextLine ? "\n" : nextLine.text.trim() ? "\n\n" : ""
    // What the project needs for it first, e.g., Quarto's filter in the
    // document's front matter, which may be another file
    const texts = new Map(
      git.textPaths.map((p) => [p, git.buffersRef.current.get(p) ?? ""]),
    )
    texts.set(activePath, doc.toString())
    const found = engine.syntax.getSetupChange?.(activePath, previewPath, texts)
    if (found && "problem" in found) {
      showToast("Setup needed", found.problem, "error")
    }
    const setup = found && !("problem" in found) ? found : null
    if (setup && setup.path !== activePath) {
      const other = texts.get(setup.path) ?? ""
      git.edit(
        setup.path,
        other.slice(0, setup.from) +
          setup.insert +
          other.slice(setup.to ?? setup.from),
      )
      setDocVersion((v) => v + 1)
    }
    const here = setup?.path === activePath ? setup : null
    const changes: { from: number; to?: number; insert: string }[] = [
      { from: line.to, insert: `${before}${text}${after}` },
    ]
    if (here) {
      changes.unshift({
        from: here.from,
        to: here.to ?? here.from,
        insert: here.insert,
      })
    }
    const shift =
      here && here.from <= line.to
        ? here.insert.length - ((here.to ?? here.from) - here.from)
        : 0
    view.dispatch({
      changes,
      selection: { anchor: line.to + shift + before.length + text.length },
      scrollIntoView: true,
    })
    view.focus()
  }
  const scheduleRender = () => {
    if (renderTimerRef.current) window.clearTimeout(renderTimerRef.current)
    renderTimerRef.current = window.setTimeout(() => {
      renderTimerRef.current = null
      void render()
    }, engine.renderDelayMs ?? RENDER_DELAY_MS)
    if (componentsTimerRef.current) {
      window.clearTimeout(componentsTimerRef.current)
    }
    componentsTimerRef.current = window.setTimeout(async () => {
      componentsTimerRef.current = null
      if (await loadComponentsRef.current()) void renderRef.current()
    }, COMPONENTS_DELAY_MS)
  }
  // biome-ignore lint/correctness/useExhaustiveDependencies: renders once, when ready
  useEffect(() => {
    scrollRef.current = 0
    componentsKeyRef.current = null
    if (ready) void render()
  }, [ready, previewPath])
  // The comment threads in the file being edited, read from it again on
  // every edit
  // biome-ignore lint/correctness/useExhaustiveDependencies: ready, docVersion, and mergeNonce say the buffer was loaded or changed
  const threads = useMemo(
    () =>
      engine.isProse(activePath)
        ? engine.comments.list(git.buffersRef.current.get(activePath) ?? "")
        : { comments: [], open: 0, positions: new Map<string, number>() },
    [engine, activePath, ready, docVersion, git.mergeNonce],
  )
  // A comment is an edit to the source like any other: it can be undone,
  // and it's committed when the source is saved. Only what changed is
  // replaced, so the undo history stays tidy.
  const applyText = (b: string, external = false) => {
    const view = viewRef.current
    if (!view) return
    const a = view.state.doc.toString()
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
      // Others' changes, or tidying, aren't for undoing here
      annotations: external ? Transaction.addToHistory.of(false) : undefined,
    })
  }
  // Text changed under the editor, e.g., merged from others, shown in
  // place, keeping the cursor, scroll, and undo history
  // biome-ignore lint/correctness/useExhaustiveDependencies: mergeNonce says the buffers changed
  useEffect(() => {
    const view = viewRef.current
    const text = git.buffersRef.current.get(activePathRef.current)
    if (view && text !== undefined && view.state.doc.toString() !== text) {
      applyText(text, true)
    }
  }, [git.mergeNonce])
  // By whoever's signed in, or else whom a link names or who they say
  // they are
  const newEntry = (text: string) => ({
    author:
      user?.full_name ||
      user?.github_username ||
      user?.email ||
      (anonymous && (access?.recipient_name || authorNameRef.current.trim())) ||
      "",
    email: user?.email ?? null,
    date: commentDate(),
    text,
  })
  // A name given with a comment, which their suggestion is made under too,
  // since a comment can be what starts it
  const takeAuthorName = (name: string | null) => {
    if (!askName || !name) return
    authorNameRef.current = name
    setAuthorName(name)
  }
  // Applies a change to the text being edited, saying why one can't be
  // made, e.g., the thread it's on is gone
  const editText = (change: (text: string) => string) => {
    const view = viewRef.current
    if (!view) return
    try {
      applyText(change(view.state.doc.toString()))
    } catch (e) {
      showToast(
        "Comment not changed",
        e instanceof Error ? e.message : String(e),
        "error",
      )
      throw e
    }
  }
  // On what's selected, or without a selection, on the paragraph the
  // cursor is in, or for Quarto, whose comments can be on nothing, at the
  // document's top, being about all of it.
  // Throws, keeping the draft, when it can't go there.
  const postComment = (body: string, name: string | null) => {
    const view = viewRef.current
    if (!view) return
    takeAuthorName(name)
    const sel = view.state.selection.main
    const text = view.state.doc.toString()
    let next: string
    try {
      if (sel.empty && engine.name === "Quarto") {
        try {
          next = engine.comments.add(text, 0, 0, newEntry(body))
        } catch {
          // Not at the top, e.g., in front matter, so where the cursor is
          next = engine.comments.add(text, sel.from, sel.to, newEntry(body))
        }
      } else {
        next = engine.comments.add(text, sel.from, sel.to, newEntry(body))
      }
      mixpanel.track("Commented on document", {
        project: `${ownerName}/${projectName}`,
        doc_path: docPath,
        action: "add",
        kept_in: "source",
        in_editor: true,
      })
    } catch (e) {
      showToast(
        "Comment not added",
        e instanceof Error ? e.message : String(e),
        "error",
      )
      throw e
    }
    const wasDirty = git.dirtyRef.current.size > 0
    applyText(next)
    saveComment(wasDirty)
  }
  // Show where a thread is in the source
  const goToThread = (id: string) => {
    const view = viewRef.current
    const from = threads.positions.get(id)
    if (!view || from === undefined) return
    view.dispatch({
      selection: { anchor: Math.min(from, view.state.doc.length) },
      scrollIntoView: true,
    })
    view.focus()
  }
  const outputStale =
    publication?.stage_status?.status === "stale" ||
    savedHere ||
    git.dirty.size > 0
  const requestSaveRef = useRef(() => {})
  const requestSave = () => {
    if (git.saving || !ready) return
    if (suggesting && !user && !anonymous) {
      if (git.dirtyRef.current.size > 0) signIn()
      return
    }
    const unresolved = git.unresolved()
    if (unresolved.length > 0) {
      showToast(
        "Resolve conflicts first",
        `Remove the conflict markers (<<<<<<<) in: ${unresolved.join(", ")}`,
        "error",
      )
      return
    }
    if (git.dirtyRef.current.size > 0) commitModal.onOpen()
  }
  const pull = async () => {
    fetchedRef.current.clear()
    const clean = await git.pullUpdates(() => loadFiles(true))
    if (clean) scheduleRender()
    return clean
  }
  // Others' pushes are merged in first, so saving never replaces them, and
  // again if more land while saving
  // Set at once, since checking for others' pushes comes before the commit
  const [committing, setCommitting] = useState(false)
  // Whether it saved, without saying so when quiet, e.g., on the way to
  // submitting
  const save = async (message = commitMessage, quiet = false) => {
    if (committing) return false
    if (git.pulling) {
      showToast("Not saved yet", "Pulling updates; save after", "error")
      return false
    }
    setCommitting(true)
    try {
      for (let attempt = 0; attempt < 3; attempt++) {
        if ((await git.behind()) && !(await pull())) {
          commitModal.onClose()
          return false
        }
        const result = await git.save(message)
        if (result === "busy") return false
        if (result === "saved") {
          writeUnsaved()
          mixpanel.track(`Saved ${engine.name} changes`, {
            project: `${ownerName}/${projectName}`,
            doc_path: docPath,
          })
          setSavedHere(true)
          setCommitMessage(defaultMessage)
          commitModal.onClose()
          if (!quiet) {
            showToast(
              "Saved",
              suggesting && !editingByRequest
                ? "Saved to suggestion"
                : "Changes committed",
              "success",
            )
          }
          return true
        }
      }
      showToast("Not saved", "Others keep pushing; save again", "error")
    } catch (e) {
      const detail = (e as AxiosError<{ detail?: unknown }>).response?.data
        ?.detail
      // Their fork is out of reach of Calkit's GitHub App, as the hub
      // says it in `APP_NEEDED`, which adding it there fixes
      if (
        typeof detail === "string" &&
        detail.startsWith("Calkit app needed")
      ) {
        commitModal.onClose()
        setAppNeeded(detail)
      } else if ((e as AxiosError).isAxiosError)
        handleError(e as AxiosError, showToast)
      else showToast("Not saved", String((e as Error).message ?? e), "error")
    } finally {
      setCommitting(false)
    }
    return false
  }
  requestSaveRef.current = requestSave
  // A comment made while suggesting goes in the suggestion at once, with
  // whatever else was unsaved, rather than waiting to be saved, if they
  // can save, i.e., are signed in or named by a link
  const saveComment = (wasDirty: boolean) => {
    if (!suggesting || (!user && !anonymous)) return
    // With conflicts to resolve, it waits to be saved with them
    if (git.unresolved().length > 0) return
    const message = wasDirty
      ? `Edit and comment on ${docPath}`
      : `Comment on ${docPath}`
    window.setTimeout(() => void save(message, true), 0)
  }
  // Cmd/Ctrl+S anywhere here, e.g., in the comments, not in an editor
  // opened over this one, which saves its own file; through the ref, since
  // this is set up before the files load
  useEffect(() => {
    if (!isOpen) return
    const handler = (e: KeyboardEvent) => {
      if (!((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "s")) return
      const target = e.target as Node | null
      if (target !== document.body && !contentRef.current?.contains(target)) {
        return
      }
      e.preventDefault()
      requestSaveRef.current()
    }
    document.addEventListener("keydown", handler, true)
    return () => document.removeEventListener("keydown", handler, true)
  }, [isOpen])
  // Leaving by the browser's back button, or reloading the page, asks
  // first too, unless the editor stays open, e.g., comments toggled
  const blocker = useBlocker({
    shouldBlockFn: ({ current, next }) =>
      !leavingRef.current &&
      git.dirtyRef.current.size > 0 &&
      (next.pathname !== current.pathname ||
        !(next.search as { editor_open?: boolean }).editor_open),
    enableBeforeUnload: () =>
      !leavingRef.current && git.dirtyRef.current.size > 0,
    disabled: !isOpen,
    withResolver: true,
  })
  const close = () => {
    leavingRef.current = true
    onClose()
  }
  const handleClose = () => {
    // What's being committed can't be stopped
    if (git.saving) {
      showToast("Saving", "Close after it's saved", "error")
      return
    }
    if (git.dirty.size > 0) {
      discardDialog.onOpen()
      return
    }
    close()
  }
  const readOnly = [
    ...git.readOnlyRef.current,
    ...git.binariesRef.current.keys(),
  ]
    .filter(
      (p) =>
        !git.textPaths.includes(p) &&
        !referenced.some((c) => c.kind !== "value" && c.path === p),
    )
    .sort()
  return (
    <>
      <Modal
        isOpen={isOpen}
        onClose={handleClose}
        size="full"
        motionPreset="none"
        // Chakra's lock lets only this modal's content scroll, which
        // freezes modals opened over it; covering the page, it needs none
        blockScrollOnMount={false}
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
            <Text fontWeight="bold">{activePath}</Text>
            {/* Those who can't edit only suggest, which they should know */}
            {!canWrite && !editingByRequest && (
              <Tooltip label="Saves go in suggestion for owners to review">
                <Badge colorScheme="purple" variant="subtle">
                  Suggesting
                </Badge>
              </Tooltip>
            )}
            {accessNote && (
              <Tooltip label={accessNote} whiteSpace="pre-line">
                <Text
                  fontSize="sm"
                  color="ui.dim"
                  maxW="320px"
                  isTruncated
                  tabIndex={0}
                >
                  {accessNote}
                </Text>
              </Tooltip>
            )}
            {git.dirty.size > 0 && (
              <Badge colorScheme="orange" variant="subtle">
                {git.dirty.size} unsaved
              </Badge>
            )}
            {git.conflicts.size > 0 && (
              <Badge colorScheme="red" variant="solid">
                {git.conflicts.size} conflict
                {git.conflicts.size > 1 ? "s" : ""}
              </Badge>
            )}
            {flagged.length > 0 && (
              <Tooltip
                label={flagged.map((f) => `${f.key}: ${f.summary}`).join("\n")}
                whiteSpace="pre-line"
              >
                <Badge colorScheme="orange" variant="solid">
                  {flagged.length} out of date
                </Badge>
              </Tooltip>
            )}
            {git.updatesAvailable && (
              <Button
                size="sm"
                colorScheme="blue"
                onClick={pull}
                isLoading={git.pulling}
                title="Newer commits pushed. Pull to merge."
              >
                ↻ Pull updates
              </Button>
            )}
            {/* Only where the page can open the editor the other way */}
            {canWrite && onSuggestionChange && (
              <Menu>
                <MenuButton as={Button} size="sm" variant="ghost">
                  {suggesting && !editingByRequest ? "Suggesting" : "Editing"} ▾
                </MenuButton>
                <MenuList zIndex="popover">
                  <MenuItem
                    onClick={() => switchMode(undefined)}
                    isDisabled={!suggesting}
                  >
                    Editing: save to{" "}
                    {contribution?.default_branch ?? "default branch"}
                  </MenuItem>
                  <MenuItem
                    onClick={() => switchMode("new")}
                    isDisabled={suggesting}
                  >
                    Suggesting: save to suggestion for review
                  </MenuItem>
                </MenuList>
              </Menu>
            )}
            {/* Where it stands, for someone who doesn't read pull requests */}
            {contribution?.suggestion_state &&
              contribution.suggestion_state !== "draft" && (
                <Badge
                  colorScheme={
                    { submitted: "blue", merged: "green", closed: "gray" }[
                      contribution.suggestion_state
                    ]
                  }
                >
                  {
                    {
                      submitted: "Submitted",
                      merged: "Accepted",
                      closed: "Closed",
                    }[contribution.suggestion_state]
                  }
                </Badge>
              )}
            {contribution?.pr_url && (
              <Link
                href={contribution.pr_url}
                isExternal
                fontSize="sm"
                whiteSpace="nowrap"
              >
                PR #{contribution.pr_number}
              </Link>
            )}
            {(contribution?.behind ?? 0) > 0 && (
              <Button
                size="sm"
                onClick={pullMain}
                isLoading={git.pulling}
                isDisabled={Boolean(contribution?.problem)}
                title={`${contribution?.behind} new commit(s) on ${contribution?.default_branch}`}
              >
                Pull {contribution?.default_branch}
              </Button>
            )}
            {/* Signed out, there's nowhere to save a draft, only to submit,
                which asks them to sign in */}
            {(!suggesting || user || anonymous) && (
              <Button
                size="sm"
                onClick={requestSave}
                isLoading={git.saving && !submitting}
                isDisabled={
                  git.dirty.size === 0 ||
                  git.pulling ||
                  Boolean(contribution?.problem)
                }
                title={contribution?.problem || undefined}
              >
                {!suggesting || editingByRequest
                  ? "Save"
                  : contribution?.suggestion_state === "submitted"
                    ? "Update suggestion"
                    : "Save draft"}
              </Button>
            )}
            {suggesting &&
              !editingByRequest &&
              (!contribution?.exists ||
                contribution.suggestion_state === "draft") && (
                <Button
                  size="sm"
                  variant="primary"
                  onClick={requestSubmit}
                  isDisabled={
                    (git.dirty.size === 0 && !contribution?.exists) ||
                    git.pulling ||
                    git.saving ||
                    Boolean(contribution?.problem)
                  }
                  title={
                    contribution?.problem ||
                    (!user && !anonymous
                      ? "Sign in, then open PR for project's owners to review"
                      : anonymous
                        ? "Send changes to project's owners to review"
                        : "Open PR for project's owners to review")
                  }
                >
                  Submit suggestion
                </Button>
              )}
            {(!suggesting || user || anonymous) && (
              <Text fontSize="xs" color="ui.dim" whiteSpace="nowrap">
                <Kbd>{IS_MAC ? "⌘" : "Ctrl"}</Kbd>+<Kbd>S</Kbd> to save
              </Text>
            )}
            <Button
              size="sm"
              variant={commentsOpen ? "solid" : "ghost"}
              onClick={() => onCommentsOpenChange?.(!commentsOpen)}
              isDisabled={!engine.isProse(activePath)}
            >
              Comments{threads.open ? ` (${threads.open})` : ""}
            </Button>
            <Box flex="1" />
            <Tooltip
              label={
                stage
                  ? `Code doesn't run here; ${stageKind ?? ""} stage ${stage} builds official output`
                  : "Code doesn't run here"
              }
            >
              <Text fontSize="xs" color="ui.dim" tabIndex={0}>
                {/* Most Markdown, e.g., a README, needs no stage */}
                {stage
                  ? `Draft preview; stage ${stage} builds official output`
                  : "Draft preview"}
              </Text>
            </Tooltip>
            <Link
              href={engine.credit.href}
              isExternal
              fontSize="xs"
              color="ui.dim"
              mx={3}
            >
              {engine.credit.label}
            </Link>
            {canWrite && (
              <Button
                size="sm"
                variant="outline"
                leftIcon={<FiShare2 />}
                onClick={shareModal.onOpen}
              >
                Share
              </Button>
            )}
            <ModalCloseButton position="static" />
          </Flex>
          <ModalBody p={0} overflow="hidden">
            {!ready ? (
              <Flex
                height="calc(100vh - 49px)"
                align="center"
                justify="center"
                direction="column"
                gap={3}
              >
                {loadError && !loadingFiles ? (
                  <>
                    <Text color="red.500" fontSize="sm">
                      {loadError instanceof Error
                        ? loadError.message
                        : String(loadError)}
                    </Text>
                    <Button size="sm" onClick={() => void retryLoad()}>
                      Retry
                    </Button>
                  </>
                ) : (
                  <Spinner />
                )}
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
                  <Text fontSize="xs" color="ui.dim" mb={1} px={1}>
                    Files
                  </Text>
                  <VStack align="stretch" spacing={0}>
                    {git.textPaths.map((p) => (
                      <Button
                        key={p}
                        size="xs"
                        variant={p === activePath ? "solid" : "ghost"}
                        justifyContent="flex-start"
                        fontWeight={p === docPath ? "bold" : "normal"}
                        color={git.conflicts.has(p) ? "red.500" : undefined}
                        onClick={() => setActivePath(p)}
                      >
                        {git.conflicts.has(p)
                          ? "⚠ "
                          : git.dirty.has(p)
                            ? "• "
                            : ""}
                        {p}
                      </Button>
                    ))}
                    {readOnly.map((p) => (
                      <Button
                        key={p}
                        size="xs"
                        variant="ghost"
                        justifyContent="flex-start"
                        fontWeight="normal"
                        color="ui.dim"
                        title="Read only here; select to see where it came from"
                        onClick={() => openTarget({ path: p })}
                      >
                        <Text isTruncated>{p}</Text>
                      </Button>
                    ))}
                  </VStack>
                  <Flex align="center" mt={4} mb={1} px={1}>
                    <Text fontSize="xs" color="ui.dim" flex="1">
                      Components
                    </Text>
                    <Menu placement="bottom-end" isLazy>
                      <MenuButton
                        as={Button}
                        size="xs"
                        variant="ghost"
                        isDisabled={!engine.isProse(activePath)}
                        title="Insert figure, table, or value"
                      >
                        + Insert
                      </MenuButton>
                      <MenuList fontSize="sm" zIndex="popover">
                        {(Object.keys(INSERT_KEYS) as InsertKind[]).map(
                          (kind) => (
                            <MenuItem
                              key={kind}
                              icon={<Box as={KIND_ICONS[kind]} />}
                              command={
                                IS_MAC
                                  ? `⌘⌥${INSERT_KEYS[kind]}`
                                  : `Ctrl+Alt+${INSERT_KEYS[kind]}`
                              }
                              onClick={() => setInserting(kind)}
                            >
                              {kind[0].toUpperCase() + kind.slice(1)}
                            </MenuItem>
                          ),
                        )}
                      </MenuList>
                    </Menu>
                  </Flex>
                  {referenced.length === 0 ? (
                    <Text fontSize="xs" color="ui.dim" px={1}>
                      None yet
                    </Text>
                  ) : (
                    <VStack align="stretch" spacing={0}>
                      {referenced.map((c) => {
                        const path =
                          c.kind === "value"
                            ? getResultsPath(c.path)
                            : getComponentPath(c.path)
                        const issue = flagged.find(
                          (f) =>
                            f.key ===
                            (c.kind === "value" ? `${path}:${c.key}` : c.path),
                        )
                        return (
                          <Tooltip
                            key={`${c.kind}:${c.path}:${c.key ?? ""}`}
                            label={
                              (c.kind === "value"
                                ? `${path} · ${c.key ?? ""}`
                                : path) + (issue ? `\n${issue.summary}` : "")
                            }
                            placement="right"
                            whiteSpace="pre-line"
                            openDelay={400}
                          >
                            <Button
                              size="xs"
                              variant="ghost"
                              justifyContent="flex-start"
                              fontWeight="normal"
                              leftIcon={<Box as={KIND_ICONS[c.kind]} />}
                              onClick={() => openTarget({ path })}
                            >
                              <Text isTruncated flex="1" textAlign="left">
                                {getTitle(c)}
                              </Text>
                              {issue && (
                                <Box
                                  w="6px"
                                  h="6px"
                                  borderRadius="full"
                                  bg="orange.400"
                                  ml={1}
                                  flexShrink={0}
                                />
                              )}
                            </Button>
                          </Tooltip>
                        )
                      })}
                    </VStack>
                  )}
                </Box>
                <Box flex="1" borderRightWidth="1px" minW={0}>
                  <CodeEditorPane
                    key={activePath}
                    initialDoc={git.buffersRef.current.get(activePath) ?? ""}
                    path={activePath}
                    viewRef={viewRef}
                    onChange={(text) => {
                      git.edit(activePath, text)
                      setDocVersion((v) => v + 1)
                      scheduleRender()
                    }}
                    onModEnter={requestSave}
                    extensions={sourceLinks}
                  />
                </Box>
                <Flex flex="1" minW={0} direction="column" bg="white">
                  {publication && (
                    <Flex
                      align="center"
                      gap={2}
                      px={2}
                      py={1}
                      borderBottomWidth="1px"
                      bg="gray.50"
                    >
                      {/* On the page's white, whatever the app's colors */}
                      <LightMode>
                        <ButtonGroup size="xs" isAttached variant="outline">
                          <Button
                            isActive={view === "draft"}
                            onClick={() => setView("draft")}
                          >
                            Draft
                          </Button>
                          <Button
                            isActive={view === "pipeline"}
                            onClick={() => setView("pipeline")}
                          >
                            Pipeline output
                          </Button>
                        </ButtonGroup>
                      </LightMode>
                      {view === "pipeline" && outputStale && (
                        <Tooltip label="Run pipeline to update">
                          <Badge colorScheme="orange">Out of date</Badge>
                        </Tooltip>
                      )}
                    </Flex>
                  )}
                  {problems.length > 0 && view === "draft" && (
                    <Box
                      px={3}
                      py={1}
                      fontSize="xs"
                      bg="orange.50"
                      color="orange.800"
                      borderBottomWidth="1px"
                    >
                      {problems.join("; ")}
                    </Box>
                  )}
                  {/* Kept mounted while hidden, so the draft keeps its
                      scroll position */}
                  <Box
                    flex="1"
                    minH={0}
                    position="relative"
                    display={view === "draft" ? "block" : "none"}
                  >
                    {html ? (
                      <iframe
                        ref={frameRef}
                        title="Preview"
                        srcDoc={html}
                        sandbox="allow-scripts allow-popups"
                        style={{ width: "100%", height: "100%", border: 0 }}
                      />
                    ) : renderError && !rendering ? null : (
                      <Flex
                        height="100%"
                        align="center"
                        justify="center"
                        direction="column"
                        gap={2}
                        color="gray.500"
                      >
                        <Spinner />
                        <Text fontSize="sm">
                          {loadingEngine
                            ? `Loading ${engine.name}`
                            : "Rendering"}
                        </Text>
                      </Flex>
                    )}
                    {/* Over a page that's rendered, only once it's
                        failed a while, as what its source marks, or the
                        error itself if it names no place */}
                    {renderError &&
                      html &&
                      problemStage === "shown" &&
                      renderProblems.length > 0 && (
                        <Box
                          position="absolute"
                          left={0}
                          right={0}
                          bottom={0}
                          maxH="40vh"
                          overflowY="auto"
                          bg="red.50"
                          color="red.800"
                          borderTopWidth="1px"
                          borderColor="red.200"
                          fontSize="xs"
                          px={3}
                          py={1}
                        >
                          {renderProblems.map((p) => (
                            <Text
                              key={`${p.path}:${p.line}:${p.column}`}
                              cursor="pointer"
                              _hover={{ textDecoration: "underline" }}
                              onClick={() => goToProblem(p)}
                            >
                              {p.path === activePath ? "Line" : `${p.path}:`}{" "}
                              {p.line}: {p.message}
                            </Text>
                          ))}
                        </Box>
                      )}
                    {renderError &&
                      (!html ||
                        (problemStage === "shown" &&
                          renderProblems.length === 0)) && (
                        <Box
                          position="absolute"
                          left={0}
                          right={0}
                          bottom={0}
                          // With nothing rendered yet, the error is the pane
                          top={html ? undefined : 0}
                          maxH={html ? "40vh" : undefined}
                          overflowY="auto"
                          bg="gray.900"
                          color="gray.100"
                          fontFamily="mono"
                          fontSize="xs"
                          whiteSpace="pre-wrap"
                          p={2}
                        >
                          {renderError}
                        </Box>
                      )}
                    {rendering && html && (
                      <Spinner
                        size="sm"
                        position="absolute"
                        top={2}
                        right={4}
                        color="ui.main"
                      />
                    )}
                  </Box>
                  {publication && view === "pipeline" && (
                    <Box flex="1" minH={0} overflow="hidden">
                      <PublicationView publication={publication} />
                    </Box>
                  )}
                </Flex>
                {commentsOpen && engine.isProse(activePath) && (
                  <Box
                    w="280px"
                    flexShrink={0}
                    borderLeftWidth="1px"
                    overflowY="auto"
                    p={2}
                  >
                    <CommentsPanel
                      comments={threads.comments}
                      canComment
                      canResolve
                      showResolved={showResolvedComments}
                      onShowResolvedChange={setShowResolvedComments}
                      emptyText="Select text in source to comment on it"
                      askAuthorName={askName}
                      onHighlightClick={(c) => goToThread(c.id)}
                      onPostComment={(body, { authorName: name }) =>
                        postComment(body, name)
                      }
                      onPostReply={(parentId, body, { authorName: name }) => {
                        takeAuthorName(name)
                        const wasDirty = git.dirtyRef.current.size > 0
                        editText((text) =>
                          engine.comments.reply(text, parentId, newEntry(body)),
                        )
                        saveComment(wasDirty)
                      }}
                      onResolve={(id, resolved) => {
                        try {
                          editText((text) =>
                            engine.comments.resolve(text, id, resolved),
                          )
                        } catch {}
                      }}
                    />
                  </Box>
                )}
              </Flex>
            )}
          </ModalBody>
        </ModalContent>
      </Modal>
      {canWrite && (
        <TodoModal
          isOpen={shareModal.isOpen}
          onClose={shareModal.onClose}
          ownerName={ownerName}
          projectName={projectName}
          isPublic={isPublic}
          target={{ kind: "document", path: docPath }}
          defaultGrant="suggest"
        />
      )}
      <Modal
        isOpen={appNeeded !== null}
        onClose={() => setAppNeeded(null)}
        size="md"
        isCentered
      >
        <ModalOverlay />
        <ModalContent>
          <ModalHeader>Add Calkit to GitHub</ModalHeader>
          <ModalCloseButton />
          <ModalBody>
            <Text mb={2}>{appNeeded}.</Text>
            <Text fontSize="sm" color="ui.dim">
              Suggestions are saved in your fork, which Calkit's GitHub app
              needs access to. Unsaved changes are kept; submit again after.
            </Text>
          </ModalBody>
          <ModalFooter gap={3}>
            <Button onClick={() => setAppNeeded(null)}>Cancel</Button>
            <Button variant="primary" onClick={addApp}>
              Add to GitHub
            </Button>
          </ModalFooter>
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
            void save()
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
            {/* Named in its commits, if they like, before it's made */}
            {askName && !suggestionNumber && (
              <VStack align="stretch" spacing={3} mt={4}>
                <FormControl>
                  <FormLabel fontSize="sm">Your name</FormLabel>
                  <Input
                    autoComplete="name"
                    value={authorName}
                    onChange={(e) => setAuthorName(e.target.value)}
                    placeholder="Optional"
                  />
                </FormControl>
                <FormControl>
                  <FormLabel fontSize="sm">Your email</FormLabel>
                  <Input
                    type="email"
                    autoComplete="email"
                    value={authorEmail}
                    onChange={(e) => setAuthorEmail(e.target.value)}
                    placeholder="Optional"
                  />
                </FormControl>
              </VStack>
            )}
          </ModalBody>
          <ModalFooter gap={3}>
            <Button
              onClick={commitModal.onClose}
              isDisabled={committing || git.saving}
            >
              Cancel
            </Button>
            <Button
              variant="primary"
              type="submit"
              isLoading={committing || git.saving}
              isDisabled={git.pulling}
            >
              Save
            </Button>
          </ModalFooter>
        </ModalContent>
      </Modal>
      <Modal
        isOpen={submitModal.isOpen}
        onClose={submitModal.onClose}
        size={{ base: "sm", md: "md" }}
        isCentered
        motionPreset="none"
      >
        <ModalOverlay />
        <ModalContent
          as="form"
          onSubmit={(e) => {
            e.preventDefault()
            void submit()
          }}
        >
          <ModalHeader>Submit suggestion</ModalHeader>
          <ModalCloseButton />
          <ModalBody>
            <VStack align="stretch" spacing={3}>
              <FormControl>
                <FormLabel fontSize="sm">Title</FormLabel>
                <Input
                  autoComplete="off"
                  value={submitTitle}
                  onChange={(e) => setSubmitTitle(e.target.value)}
                  placeholder={`Suggestions for ${docPath}`}
                />
              </FormControl>
              <FormControl>
                <FormLabel fontSize="sm">Note to project owners</FormLabel>
                <Textarea
                  value={submitNote}
                  onChange={(e) => setSubmitNote(e.target.value)}
                  placeholder="Optional"
                  rows={4}
                />
              </FormControl>
              {/* Named in its commits, if they like, before it's made */}
              {askName && !suggestionNumber && (
                <>
                  <FormControl>
                    <FormLabel fontSize="sm">Your name</FormLabel>
                    <Input
                      autoComplete="name"
                      value={authorName}
                      onChange={(e) => setAuthorName(e.target.value)}
                      placeholder="Optional"
                    />
                  </FormControl>
                  <FormControl>
                    <FormLabel fontSize="sm">Your email</FormLabel>
                    <Input
                      type="email"
                      autoComplete="email"
                      value={authorEmail}
                      onChange={(e) => setAuthorEmail(e.target.value)}
                      placeholder="Optional"
                    />
                  </FormControl>
                </>
              )}
              <Text fontSize="sm" color="ui.dim">
                {/* Someone sent a link may not know what a pull request is */}
                {anonymous
                  ? "Sends changes to project's owners to review"
                  : "Opens pull request for project's owners to review"}
              </Text>
            </VStack>
          </ModalBody>
          <ModalFooter gap={3}>
            <Button onClick={submitModal.onClose} isDisabled={submitting}>
              Cancel
            </Button>
            <Button variant="primary" type="submit" isLoading={submitting}>
              Submit
            </Button>
          </ModalFooter>
        </ModalContent>
      </Modal>
      <DiscardChangesDialog
        isOpen={discardDialog.isOpen || blocker.status === "blocked"}
        onKeepEditing={() => {
          discardDialog.onClose()
          blocker.reset?.()
        }}
        onDiscard={() => {
          discardDialog.onClose()
          if (git.saving) {
            showToast("Saving", "Close after it's saved", "error")
            blocker.reset?.()
            return
          }
          leavingRef.current = true
          unrestoredRef.current = {}
          unsavedKeysRef.current.delete(
            getUnsavedKey(suggestionNumberRef.current),
          )
          localStorage.removeItem(getUnsavedKey(suggestionNumberRef.current))
          if (blocker.status === "blocked") blocker.proceed()
          else close()
        }}
      />
      {inserting && (
        <InsertComponentModal
          kind={inserting}
          engine={engine}
          objects={objects}
          ownerName={ownerName}
          projectName={projectName}
          onInsert={insert}
          onClose={() => setInserting(null)}
        />
      )}
      {target && (
        <ComponentModal
          isOpen
          onClose={() => setTarget(null)}
          ownerName={ownerName}
          projectName={projectName}
          target={target}
          editorPaths={git.textPaths}
          onOpenInEditor={(path) => {
            setTarget(null)
            setActivePath(path)
          }}
          bytes={(() => {
            const file = target.path
              ? componentsRef.current.files.find((f) => f.path === target.path)
              : undefined
            return (
              file?.bytes ??
              (target.path
                ? git.binariesRef.current.get(target.path)
                : undefined)
            )
          })()}
          summary={
            flagged.find(
              (f) =>
                f.key === target.path ||
                getComponentPath(f.key) === target.path,
            )?.summary ?? undefined
          }
          onChanged={() => {
            // What it shows may have been made again
            if (target.path) fetchedRef.current.delete(target.path)
            scheduleRender()
          }}
        />
      )}
    </>
  )
}

export default DocumentEditor

interface DocumentViewProps {
  engine: DocumentEngine
  ownerName: string
  projectName: string
  docPath: string
  height?: string
  // Text selected in the page, and which occurrence of it that is
  onSelection?: (selection: { text: string; n: number }) => void
  // Text for the page to find and select
  find?: { text: string } | null
  // Changed to render it again, e.g., after its source changed
  reloadKey?: number
  // A branch, tag, or commit to show it at, rather than the project's head
  gitRef?: string
  // Text to render in place of a file's own, by path, e.g., the document
  // as someone suggests it be. Rendered again when it's another object.
  texts?: Record<string, string> | null
  // Where to show its headings as a table of contents
  contentsContainer?: HTMLElement | null
  section?: SectionProps["section"]
  onSectionChange?: SectionProps["onSectionChange"]
  // Told once it's rendered, or couldn't be, e.g., by a thumbnail that
  // shows its own spinner until then
  onRender?: (ok: boolean) => void
}

// A document as the editor's draft shows it, without the editor, e.g., on
// the files page, with its components opening where they came from
export const DocumentView = ({
  engine,
  ownerName,
  projectName,
  docPath,
  height = "calc(100vh - 200px)",
  onSelection,
  find,
  reloadKey = 0,
  gitRef,
  texts,
  contentsContainer,
  section,
  onSectionChange,
  onRender,
}: DocumentViewProps) => {
  const onSelectionRef = useRef(onSelection)
  onSelectionRef.current = onSelection
  const onRenderRef = useRef(onRender)
  onRenderRef.current = onRender
  const scrollRef = useRef(0)
  const shownPathRef = useRef<string | null>(null)
  const frameRef = useRef<HTMLIFrameElement | null>(null)
  const filesRef = useRef<ProjectFile[]>([])
  const [html, setHtml] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [target, setTarget] = useState<ComponentTarget | null>(null)
  const [version, setVersion] = useState(0)
  // biome-ignore lint/correctness/useExhaustiveDependencies: version renders it again after a component it shows changed
  useEffect(() => {
    let cancelled = false
    const preview = engine.createPreview()
    const previewPath = engine.getPreviewPath(docPath, docPath)
    // Another document starts from the top, while the same one rendered
    // again stays where it was, showing the last page until the next
    if (shownPathRef.current !== docPath) {
      shownPathRef.current = docPath
      scrollRef.current = 0
      setHtml(null)
    }
    setError(null)
    // The document's files, then what the hub says it reads, which goes
    // last so a committed copy doesn't replace it
    Promise.all([
      loadLatexProject(ownerName, projectName, docPath, null, {
        kinds: engine.kinds,
        ref: gitRef,
      }),
      engine
        .loadComponents(
          ownerName,
          projectName,
          previewPath,
          {},
          new Map(),
          gitRef,
        )
        .catch(() => ({ files: [], written: [] })),
      preview.ready,
    ])
      .then(async ([projectFiles, found]) => {
        const files = new Map<string, string | Uint8Array>()
        const add = (f: ProjectFile) =>
          files.set(f.path, f.kind === "text" ? f.text ?? "" : f.bytes!)
        found.files.forEach(add)
        projectFiles.forEach(add)
        found.written.forEach(add)
        for (const [path, text] of Object.entries(texts ?? {})) {
          files.set(path, text)
        }
        filesRef.current = [...found.files, ...projectFiles]
        preview.setFiles(files)
        // Nobody's typing, so without what can't be read
        const rendered = await preview.render(previewPath, true)
        const page = await drawDiagrams(rendered.html)
        if (cancelled) return
        setHtml(decoratePreview(page, scrollRef.current))
        onRenderRef.current?.(true)
      })
      .catch((e) => {
        if (cancelled) return
        setError(e instanceof Error ? e.message : String(e))
        onRenderRef.current?.(false)
      })
    const onMessage = (event: MessageEvent) => {
      if (event.source !== frameRef.current?.contentWindow) return
      if (typeof event.data?.ckPreviewScroll === "number") {
        scrollRef.current = event.data.ckPreviewScroll
        return
      }
      // Only what the reader does in the page, not what its own script
      // does, e.g., a project's, which could move the editor's selection
      // while someone types
      if (document.activeElement !== frameRef.current) return
      if (event.data?.ckPreviewOpen) {
        const { path, stage } = event.data.ckPreviewOpen
        setTarget({
          path: typeof path === "string" ? path : undefined,
          stage: typeof stage === "string" ? stage : undefined,
        })
      } else if (typeof event.data?.ckPreviewLink === "string") {
        const href = event.data.ckPreviewLink.split(/[?#]/)[0]
        const dir = docPath.slice(0, docPath.lastIndexOf("/") + 1)
        if (href) setTarget({ path: resolvePath(dir, href) })
      } else if (event.data?.ckPreviewSelection) {
        const { text, n } = event.data.ckPreviewSelection
        if (typeof text === "string" && typeof n === "number") {
          onSelectionRef.current?.({ text, n })
        }
      }
    }
    window.addEventListener("message", onMessage)
    return () => {
      cancelled = true
      window.removeEventListener("message", onMessage)
      preview.terminate()
    }
  }, [
    engine,
    ownerName,
    projectName,
    docPath,
    version,
    reloadKey,
    gitRef,
    texts,
  ])
  useEffect(() => {
    if (find) {
      frameRef.current?.contentWindow?.postMessage(
        { ckPreviewFind: find.text },
        "*",
      )
    }
  }, [find])
  return (
    <Box height={height} borderRadius="lg" overflow="hidden">
      {html ? (
        <iframe
          ref={frameRef}
          title="Rendered"
          srcDoc={html}
          sandbox="allow-scripts allow-popups"
          style={{
            width: "100%",
            height: "100%",
            border: 0,
            background: "white",
          }}
        />
      ) : error ? (
        <Text color="red.400" fontSize="sm" whiteSpace="pre-wrap">
          {error}
        </Text>
      ) : (
        <Flex height="100%" align="center" justify="center" gap={2}>
          <Spinner size="sm" />
          <Text fontSize="sm">Rendering</Text>
        </Flex>
      )}
      <HeadingContents
        frameRef={frameRef}
        container={contentsContainer}
        section={section}
        onSectionChange={onSectionChange}
      />
      {target && (
        <ComponentModal
          isOpen
          onClose={() => setTarget(null)}
          ownerName={ownerName}
          projectName={projectName}
          target={target}
          bytes={
            target.path
              ? filesRef.current.find((f) => f.path === target.path)?.bytes
              : undefined
          }
          onChanged={() => setVersion((v) => v + 1)}
        />
      )}
    </Box>
  )
}

interface DocumentViewerProps {
  engine: DocumentEngine
  isOpen: boolean
  onClose: () => void
  ownerName: string
  projectName: string
  docPath: string
  title: string
  // Whether comments can be added, which commits them to the project
  canComment: boolean
  onEdit?: () => void
}

// A document to read and comment on, not edit, in a modal: comments go on
// text selected in the page, and each is committed to the source as it's
// posted
export const DocumentViewer = ({
  engine,
  isOpen,
  onClose,
  ownerName,
  projectName,
  docPath,
  title,
  canComment,
  onEdit,
}: DocumentViewerProps) => {
  const showToast = useCustomToast()
  const { user } = useAuth()
  const [source, setSource] = useState<string | null>(null)
  const [selection, setSelection] = useState<{
    text: string
    n: number
  } | null>(null)
  const [find, setFind] = useState<{ text: string } | null>(null)
  const [reloadKey, setReloadKey] = useState(0)
  const [showResolved, setShowResolved] = useState(false)
  // The source as the project has it now, so a comment never replaces what
  // others pushed
  const readSource = async (): Promise<string> => {
    const item = await ProjectsService.getProjectContents({
      owner_name: ownerName,
      project_name: projectName,
      path: docPath,
      ttl: 0,
    }).then((response) => response.data)
    return decodeBase64Utf8(item.content ?? "")
  }
  // biome-ignore lint/correctness/useExhaustiveDependencies: reads the document it's opened on
  useEffect(() => {
    if (!isOpen) return
    setSource(null)
    setSelection(null)
    readSource().then(setSource, (e) => handleError(e, showToast))
  }, [isOpen, ownerName, projectName, docPath])
  const threads = useMemo(
    () =>
      source === null
        ? { comments: [], open: 0, positions: new Map<string, number>() }
        : engine.comments.list(source),
    [engine, source],
  )
  const newEntry = (text: string) => ({
    author: user?.full_name || user?.github_username || user?.email || "",
    email: user?.email ?? null,
    date: commentDate(),
    text,
  })
  // Throws, keeping the draft, when it can't be saved
  const commit = async (change: (text: string) => string) => {
    try {
      const text = await readSource()
      const next = change(text)
      if (next === text) return
      const file = new File([next], docPath.split("/").pop() || docPath, {
        type: "text/plain",
      })
      await ProjectsService.putProjectContents({
        owner_name: ownerName,
        project_name: projectName,
        path: docPath,
        "content-length": file.size,
        bodyProjectsPutProjectContents: {
          file,
          message: `Comment on ${docPath}`,
        },
      })
      setSource(next)
      setReloadKey((k) => k + 1)
    } catch (e) {
      showToast(
        "Comment not saved",
        e instanceof Error ? e.message : String(e),
        "error",
      )
      throw e
    }
  }
  const postComment = (body: string) => {
    if (!selection) {
      showToast("Comment not saved", "Select text to comment on", "error")
      throw new Error("Nothing selected")
    }
    const { text: selected, n } = selection
    return commit((text) => {
      const range = findSelection(text, selected, n)
      if (!range) throw new Error("Selected text not found in source")
      return engine.comments.add(text, range[0], range[1], newEntry(body))
    }).then(() => setSelection(null))
  }
  return (
    <Modal
      isOpen={isOpen}
      onClose={onClose}
      size="6xl"
      isCentered
      motionPreset="none"
    >
      <ModalOverlay />
      <ModalContent h="85vh">
        <ModalHeader display="flex" alignItems="center" gap={3} pr={14}>
          <Text noOfLines={1}>{title}</Text>
          <Badge flexShrink={0}>{engine.name}</Badge>
          {onEdit && (
            <Button size="sm" ml="auto" onClick={onEdit}>
              Edit
            </Button>
          )}
        </ModalHeader>
        <ModalCloseButton />
        <ModalBody display="flex" gap={3} pb={4} minH={0}>
          <Box flex={1} minW={0}>
            <DocumentView
              engine={engine}
              ownerName={ownerName}
              projectName={projectName}
              docPath={docPath}
              height="100%"
              onSelection={canComment ? setSelection : undefined}
              find={find}
              reloadKey={reloadKey}
            />
          </Box>
          <Box w="300px" flexShrink={0} overflowY="auto">
            {canComment && selection && (
              <Text fontSize="xs" color="gray.500" mb={2} noOfLines={2}>
                On “{selection.text}”
              </Text>
            )}
            <CommentsPanel
              comments={threads.comments}
              isLoading={source === null}
              canComment={canComment}
              canResolve={canComment}
              showResolved={showResolved}
              onShowResolvedChange={setShowResolved}
              emptyText={
                canComment
                  ? "Select text in document to comment"
                  : "No comments"
              }
              onHighlightClick={(c) =>
                c.highlightText &&
                !c.detached &&
                setFind({ text: c.highlightText })
              }
              onPostComment={(body) => postComment(body)}
              onPostReply={(parentId, body) =>
                commit((text) =>
                  engine.comments.reply(text, parentId, newEntry(body)),
                )
              }
              onResolve={(id, resolved) => {
                void commit((text) =>
                  engine.comments.resolve(text, id, resolved),
                ).catch(() => {})
              }}
            />
          </Box>
        </ModalBody>
      </ModalContent>
    </Modal>
  )
}
