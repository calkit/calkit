/**
 * The hub's Quarto editor, for coauthors who work on the writing: the
 * document's source beside a draft preview rendered in the browser, which
 * runs no code, with figures, tables, and values from the pipeline flagged
 * when they're out of date. Saving commits to the project.
 */
import {
  Badge,
  Box,
  Button,
  ButtonGroup,
  Flex,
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
  Text,
  Tooltip,
  VStack,
  useDisclosure,
} from "@chakra-ui/react"
import { useQuery } from "@tanstack/react-query"
import type { AxiosError } from "axios"
import type { EditorView } from "codemirror"
import mixpanel from "mixpanel-browser"
import { useEffect, useMemo, useRef, useState } from "react"

import type { Publication } from "../../client"
import useAuth from "../../hooks/useAuth"
import useCustomToast from "../../hooks/useCustomToast"
import useGitBuffers from "../../hooks/useGitBuffers"
import { handleError } from "../../lib/errors"
import type { ProjectFile } from "../../lib/latexProject"
import { ext } from "../../lib/latexProject"
import {
  type QmdThread,
  addComment,
  commentDate,
  editComment,
  newCommentId,
  parseComments,
} from "../../lib/quartoComments"
import { QuartoPreview } from "../../lib/quartoPreview"
import {
  EDITABLE_EXT,
  type FlaggedComponent,
  loadQuartoComponents,
  loadQuartoProject,
} from "../../lib/quartoProject"
import CodeEditorPane from "../Common/CodeEditorPane"
import CommentsPanel, { type PanelComment } from "../Common/CommentsPanel"
import DiscardChangesDialog from "../Common/DiscardChangesDialog"
import PublicationView from "./PublicationView"

interface QuartoEditorProps {
  isOpen: boolean
  onClose: () => void
  ownerName: string
  projectName: string
  docPath: string
  // The document's stage's deps, which can be outside its folder
  deps?: string[] | null
  commentsOpen?: boolean
  onCommentsOpenChange?: (open: boolean) => void
  // What the pipeline last built from the document, if it's a publication
  publication?: Publication
}

const RENDER_DELAY_MS = 800

const threadKey = (t: QmdThread) => t.id ?? `line:${t.line}:${t.start}`

const isProse = (path: string) => /\.(qmd|md|markdown)$/.test(path)

// Comments go in the panel rather than the text, and suggested changes look
// like tracked changes
const MARKS_CSS =
  ".quarto-edit-comment{display:none}" +
  ".quarto-highlight{background:#fff3a3}" +
  ".quarto-insert{color:#1a7f37;text-decoration:underline}" +
  ".quarto-delete{color:#cf222e;text-decoration:line-through}"

// The page as the preview shows it: marks styled, and its scroll position
// kept across renders, which replace the whole page, by reporting it to the
// editor and starting from the last one
function decoratePreview(html: string, y: number): string {
  const extra = `<style>${MARKS_CSS}</style><script>addEventListener('load',()=>scrollTo(0,${Math.round(y)}));addEventListener('scroll',()=>parent.postMessage({ckPreviewScroll:scrollY},'*'),{passive:true})</script>`
  return html.includes("</body>")
    ? html.replace("</body>", `${extra}</body>`)
    : html + extra
}

const QuartoEditor = ({
  isOpen,
  onClose,
  ownerName,
  projectName,
  docPath,
  deps,
  commentsOpen = false,
  onCommentsOpenChange,
  publication,
}: QuartoEditorProps) => {
  const showToast = useCustomToast()
  const { user } = useAuth()
  const viewRef = useRef<EditorView | null>(null)
  const frameRef = useRef<HTMLIFrameElement | null>(null)
  const previewRef = useRef<QuartoPreview | null>(null)
  const componentsRef = useRef<ProjectFile[]>([])
  const fetchedRef = useRef<Map<string, ProjectFile | null>>(new Map())
  const scrollRef = useRef(0)
  const renderTimerRef = useRef<number | null>(null)
  const renderingRef = useRef(false)
  const pendingRenderRef = useRef(false)
  const initializedRef = useRef(false)
  const commitInputRef = useRef<HTMLInputElement>(null)
  const commitModal = useDisclosure()
  const discardDialog = useDisclosure()
  const [ready, setReady] = useState(false)
  const [activePath, setActivePath] = useState(docPath)
  const [html, setHtml] = useState<string | null>(null)
  const [renderError, setRenderError] = useState<string | null>(null)
  const [rendering, setRendering] = useState(false)
  const [loadingEngine, setLoadingEngine] = useState(true)
  const [problems, setProblems] = useState<string[]>([])
  const [flagged, setFlagged] = useState<FlaggedComponent[]>([])
  const [docVersion, setDocVersion] = useState(0)
  const [showResolvedComments, setShowResolvedComments] = useState(false)
  const [view, setView] = useState<"draft" | "pipeline">("draft")
  // Saved here, so the pipeline's output is behind until it runs again
  const [savedHere, setSavedHere] = useState(false)
  const defaultMessage = `Update ${docPath}`
  const [commitMessage, setCommitMessage] = useState(defaultMessage)
  const git = useGitBuffers({
    ownerName,
    projectName,
    enabled: ready && isOpen,
    isEditable: (path) => EDITABLE_EXT.has(ext(path)),
    editorName: "Quarto",
  })
  const { data: projectFiles } = useQuery({
    queryKey: ["projects", ownerName, projectName, "quarto-project", docPath],
    queryFn: () => loadQuartoProject(ownerName, projectName, docPath, deps),
    enabled: isOpen,
    staleTime: 0,
  })
  // Files and the preview's engine, once
  // biome-ignore lint/correctness/useExhaustiveDependencies: runs once, when the files arrive
  useEffect(() => {
    if (!projectFiles || initializedRef.current) return
    initializedRef.current = true
    git.addFiles(projectFiles)
    setActivePath(docPath)
    setReady(true)
  }, [projectFiles, docPath])
  useEffect(() => {
    if (!isOpen) return
    mixpanel.track("Opened Quarto editor", {
      project: `${ownerName}/${projectName}`,
      doc_path: docPath,
    })
    const preview = new QuartoPreview()
    previewRef.current = preview
    preview.ready.then(
      () => setLoadingEngine(false),
      (e) => {
        setLoadingEngine(false)
        setRenderError(`Couldn't load Quarto: ${e}`)
      },
    )
    const onMessage = (event: MessageEvent) => {
      if (
        event.source === frameRef.current?.contentWindow &&
        typeof event.data?.ckPreviewScroll === "number"
      ) {
        scrollRef.current = event.data.ckPreviewScroll
      }
    }
    window.addEventListener("message", onMessage)
    return () => {
      window.removeEventListener("message", onMessage)
      if (renderTimerRef.current) window.clearTimeout(renderTimerRef.current)
      preview.terminate()
      previewRef.current = null
    }
  }, [isOpen, ownerName, projectName, docPath])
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
      const sources: Record<string, string> = {}
      for (const path of git.dirtyRef.current) {
        sources[path] = git.buffersRef.current.get(path) ?? ""
      }
      try {
        const found = await loadQuartoComponents(
          ownerName,
          projectName,
          docPath,
          sources,
          fetchedRef.current,
        )
        componentsRef.current = found.files
        setProblems(found.problems)
        setFlagged(found.flagged)
      } catch (e) {
        handleError(e as AxiosError, showToast)
      }
      const files = new Map<string, string | Uint8Array>()
      for (const f of componentsRef.current) {
        files.set(f.path, f.kind === "text" ? f.text ?? "" : f.bytes!)
      }
      for (const [path, bytes] of git.binariesRef.current) {
        files.set(path, bytes)
      }
      for (const [path, text] of git.buffersRef.current) {
        files.set(path, text)
      }
      preview.setFiles(files)
      const page = await preview.render(docPath)
      setHtml(decoratePreview(page, scrollRef.current))
      setRenderError(null)
    } catch (e) {
      setRenderError(e instanceof Error ? e.message : String(e))
    } finally {
      renderingRef.current = false
      setRendering(false)
      if (pendingRenderRef.current) {
        pendingRenderRef.current = false
        void render()
      }
    }
  }
  const scheduleRender = () => {
    if (renderTimerRef.current) window.clearTimeout(renderTimerRef.current)
    renderTimerRef.current = window.setTimeout(() => {
      renderTimerRef.current = null
      void render()
    }, RENDER_DELAY_MS)
  }
  // biome-ignore lint/correctness/useExhaustiveDependencies: renders once, when ready
  useEffect(() => {
    if (ready) void render()
  }, [ready])
  // The comment threads in the file being edited, read from it again on
  // every edit
  // biome-ignore lint/correctness/useExhaustiveDependencies: ready, docVersion, and mergeNonce say the buffer was loaded or changed
  const threads = useMemo(
    () =>
      isProse(activePath)
        ? parseComments(git.buffersRef.current.get(activePath) ?? "")
        : [],
    [activePath, ready, docVersion, git.mergeNonce],
  )
  const panelComments: PanelComment[] = threads.flatMap((t) =>
    t.entries.map((e, i) => ({
      id: i ? `${threadKey(t)}#${i}` : threadKey(t),
      parentId: i ? threadKey(t) : null,
      authorName: e.author,
      comment: e.text,
      created: e.date,
      resolved: t.resolved ? "resolved" : null,
      externalUrl: null,
      hasHighlight: !i,
      highlightText: i ? null : t.highlight,
    })),
  )
  const openComments = threads.filter((t) => !t.resolved).length
  // A comment is an edit to the source like any other: it can be undone,
  // and it's committed when the source is saved. Only what changed is
  // replaced, so the undo history stays tidy.
  const applyText = (b: string) => {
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
    })
  }
  const newEntry = (text: string) => ({
    author: user?.full_name || user?.github_username || user?.email || "",
    email: user?.email ?? null,
    date: commentDate(),
    text,
    attrs: [] as [string, string][],
  })
  // A thread in the paragraph the cursor is in, on what's selected if it's
  // plain text on one line
  const postComment = (body: string) => {
    const view = viewRef.current
    if (!view) return
    const doc = view.state.doc
    const sel = view.state.selection.main
    const line = doc.lineAt(sel.from)
    const selected = view.state.sliceDoc(sel.from, sel.to).trim()
    const highlight =
      selected && !/[\n[\]]/.test(selected) && sel.to <= line.to
        ? selected
        : null
    // Which time the highlight appears on its line before the selection
    const occ = highlight
      ? view.state.sliceDoc(line.from, sel.from).split(highlight).length - 1
      : 0
    try {
      const { text } = addComment(
        doc.toString(),
        line.number,
        {
          entries: [newEntry(body)],
          highlight,
          resolved: false,
          id: newCommentId(),
          attrs: [],
        },
        occ,
      )
      applyText(text)
    } catch {
      showToast(
        "Nowhere to comment",
        "Put the cursor in a paragraph to comment on it.",
        "error",
      )
    }
  }
  const changeThread = (
    key: string,
    change: ((t: QmdThread) => QmdThread) | null,
  ) => {
    const view = viewRef.current
    if (!view) return
    const text = view.state.doc.toString()
    const thread = parseComments(text).find((t) => threadKey(t) === key)
    if (thread) applyText(editComment(text, thread, change))
  }
  // Show where a thread is in the source
  const goToThread = (key: string) => {
    const view = viewRef.current
    const thread = threads.find((t) => threadKey(t) === key)
    if (!view || !thread) return
    const from = view.state.doc.line(thread.line).from + thread.start
    view.dispatch({ selection: { anchor: from }, scrollIntoView: true })
    view.focus()
  }
  const outputStale =
    publication?.stage_status?.status === "stale" ||
    savedHere ||
    git.dirty.size > 0
  const requestSave = () => {
    if (git.saving) return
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
  const save = async () => {
    try {
      await git.save(commitMessage)
      setSavedHere(true)
      setCommitMessage(defaultMessage)
      commitModal.onClose()
      showToast("Saved", "Your changes were committed.", "success")
    } catch (e) {
      handleError(e as AxiosError, showToast)
    }
  }
  const pull = async () => {
    fetchedRef.current.clear()
    const clean = await git.pullUpdates(() =>
      loadQuartoProject(ownerName, projectName, docPath, deps, {
        fresh: true,
      }),
    )
    if (clean) scheduleRender()
  }
  // biome-ignore lint/correctness/useExhaustiveDependencies: requestSave reads refs
  useEffect(() => {
    if (!isOpen) return
    const handler = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "s") {
        e.preventDefault()
        requestSave()
      }
    }
    document.addEventListener("keydown", handler, true)
    return () => document.removeEventListener("keydown", handler, true)
  }, [isOpen])
  const handleClose = () => {
    if (git.dirty.size > 0) {
      discardDialog.onOpen()
      return
    }
    onClose()
  }
  const readOnly = [
    ...git.readOnlyRef.current,
    ...git.binariesRef.current.keys(),
  ]
    .filter((p) => !git.textPaths.includes(p))
    .sort()
  return (
    <>
      <Modal
        isOpen={isOpen}
        onClose={handleClose}
        size="full"
        motionPreset="none"
      >
        <ModalOverlay />
        <ModalContent>
          <Flex align="center" gap={3} px={4} py={2} borderBottomWidth="1px">
            <Text fontWeight="bold">{activePath}</Text>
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
                title="Someone else pushed changes. Pull and merge them in."
              >
                ↻ Pull updates
              </Button>
            )}
            <Button
              size="sm"
              onClick={requestSave}
              isLoading={git.saving}
              isDisabled={git.dirty.size === 0}
            >
              Save
            </Button>
            <Text fontSize="xs" color="ui.dim" whiteSpace="nowrap">
              <Kbd>⌘</Kbd>+<Kbd>S</Kbd> to save
            </Text>
            <Button
              size="sm"
              variant={commentsOpen ? "solid" : "ghost"}
              onClick={() => onCommentsOpenChange?.(!commentsOpen)}
              isDisabled={!isProse(activePath)}
            >
              Comments{openComments ? ` (${openComments})` : ""}
            </Button>
            <Box flex="1" />
            <Text fontSize="xs" color="ui.dim">
              Draft preview; code doesn't run (run pipeline for official output)
            </Text>
            <Link
              href="https://github.com/quarto-dev/q2"
              isExternal
              fontSize="xs"
              color="ui.dim"
              mx={3}
            >
              Preview by Quarto 2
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
                      <Text
                        key={p}
                        fontSize="xs"
                        color="ui.dim"
                        px={3}
                        py={1}
                        isTruncated
                        title="Read only here"
                      >
                        {p}
                      </Text>
                    ))}
                  </VStack>
                </Box>
                <Box flex="1" borderRightWidth="1px" minW={0}>
                  <CodeEditorPane
                    key={`${activePath}:${git.mergeNonce}`}
                    initialDoc={git.buffersRef.current.get(activePath) ?? ""}
                    path={activePath}
                    viewRef={viewRef}
                    onChange={(text) => {
                      git.edit(activePath, text)
                      setDocVersion((v) => v + 1)
                      scheduleRender()
                    }}
                    onModEnter={requestSave}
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
                    ) : (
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
                          {loadingEngine ? "Loading Quarto" : "Rendering"}
                        </Text>
                      </Flex>
                    )}
                    {renderError && (
                      <Box
                        position="absolute"
                        left={0}
                        right={0}
                        bottom={0}
                        maxH="40vh"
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
                {commentsOpen && isProse(activePath) && (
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
          </ModalBody>
          <ModalFooter gap={3}>
            <Button variant="primary" type="submit" isLoading={git.saving}>
              Save
            </Button>
            <Button onClick={commitModal.onClose}>Cancel</Button>
          </ModalFooter>
        </ModalContent>
      </Modal>
      <DiscardChangesDialog
        isOpen={discardDialog.isOpen}
        onKeepEditing={discardDialog.onClose}
        onDiscard={() => {
          discardDialog.onClose()
          onClose()
        }}
      />
    </>
  )
}

export default QuartoEditor
