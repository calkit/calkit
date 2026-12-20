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
  type ChangeSetComment,
  type CommentHighlight,
  type ProjectComment,
  ProjectsService,
  type PublicationLatexDiff,
} from "../../client"
import useAuth from "../../hooks/useAuth"
import useCustomToast from "../../hooks/useCustomToast"
import { setGuestEditing, setPostLoginRedirect } from "../../lib/auth"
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
import CollabRequestModal from "../Projects/CollabRequestModal"
import { DocumentView } from "../Publications/DocumentEditor"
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

// The viewer's state in the URL, so a link opens it as it was
export interface ViewerSearch {
  // Whether the source is drafted rather than the build shown
  view?: "source" | "built"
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

// A request to comment, answered by someone who can't write, whose comments
// go in a change set of theirs, pending review, rather than the default
// branch: by its link's token, its ID, or open to anyone who can read
export interface CommentRequest {
  token?: string
  id?: string
  // Answerable without signing in
  allowsAnyone: boolean
  // But only submitted signed in
  signInToSubmit?: boolean
  note?: string | null
}

// Where the secret making a change set someone's is kept, for someone not
// signed in, as in the editor
const getSecretKey = (changeSetId: string) =>
  `calkit:change-set-secret:${changeSetId}`

// Comment threads kept in a source file, each change committed to it after
// reading it fresh, so a comment never replaces what others pushed, or,
// answering a request, to a change set
function useSourceComments(
  engine: DocumentEngine | null,
  ownerName: string,
  projectName: string,
  path: string | null,
  enabled: boolean,
  request: CommentRequest | null,
) {
  const showToast = useCustomToast()
  const { user } = useAuth()
  const [source, setSource] = useState<string | null>(null)
  const [reloadKey, setReloadKey] = useState(0)
  // The change set comments go in, kept for the document and request, so
  // a revisit adds to it
  const changeSetKey = request
    ? `calkit:comment-change-set:${ownerName}/${projectName}/${path}:${
        request.token ?? request.id
      }`
    : null
  const [changeSetId, setChangeSetId] = useState<string | null>(() => {
    try {
      return changeSetKey ? localStorage.getItem(changeSetKey) : null
    } catch {
      return null
    }
  })
  // Found again when the request arrives after opening, e.g., one open to
  // anyone, which loads with the project's requests
  useEffect(() => {
    try {
      setChangeSetId(changeSetKey ? localStorage.getItem(changeSetKey) : null)
    } catch {
      setChangeSetId(null)
    }
  }, [changeSetKey])
  const changeSetIdRef = useRef(changeSetId)
  changeSetIdRef.current = changeSetId
  const [prNumber, setPrNumber] = useState<number | null>(null)
  const [branch, setBranch] = useState<string | null>(null)
  const anonymous = !user && Boolean(request?.allowsAnyone)
  const [authorName, setAuthorName] = useState("")
  const [authorEmail, setAuthorEmail] = useState("")
  const getSecretHeaders = () => {
    let secret: string | null = null
    try {
      secret = changeSetIdRef.current
        ? localStorage.getItem(getSecretKey(changeSetIdRef.current))
        : null
    } catch {
      // Not allowed, so none kept
    }
    return secret ? { "X-Change-Set-Secret": secret } : {}
  }
  // What comments build on: the change set's head, or, before its first
  // save, the default branch's, and whether it's the change set's
  const getHead = async (): Promise<{ sha: string | null; own: boolean }> => {
    if (changeSetIdRef.current) {
      const state = await ProjectsService.getProjectChangeSet({
        owner_name: ownerName,
        project_name: projectName,
        change_set_id: changeSetIdRef.current,
        ...getSecretHeaders(),
      }).then((response) => response.data)
      if (state.pr_number) setPrNumber(state.pr_number)
      if (state.exists) setBranch(state.branch)
      if (state.exists) return { sha: state.head_sha ?? null, own: true }
    }
    const head = await ProjectsService.getProjectGitRemoteHead({
      owner_name: ownerName,
      project_name: projectName,
    }).then((response) => response.data)
    return { sha: head.sha ?? null, own: false }
  }
  // At a ref, the default branch for null, or else what comments build on
  const readSource = async (at?: string | null): Promise<string> => {
    let ref = at ?? undefined
    if (request && at === undefined) {
      const head = await getHead()
      if (head.own && head.sha) ref = head.sha
    }
    const item = await ProjectsService.getProjectContents({
      owner_name: ownerName,
      project_name: projectName,
      path: path!,
      ttl: 0,
      ref,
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
  }, [enabled, ownerName, projectName, path, changeSetId])
  const threads = useMemo(
    () =>
      source === null || !engine
        ? { comments: [] as PanelComment[] }
        : engine.comments.list(source),
    [engine, source],
  )
  // Without an email, which would be in the project's history for good
  const newEntry = (text: string) => ({
    author: user?.full_name || user?.github_username || "",
    email: null,
    date: commentDate(),
    text,
  })
  // To a change set of theirs, made on the first comment, which the hub
  // writes, so a guest's can't change anything else
  const commitToChangeSet = async (comment: ChangeSetComment) => {
    const head = await getHead()
    if (!changeSetIdRef.current) {
      const created = await ProjectsService.postProjectChangeSet({
        owner_name: ownerName,
        project_name: projectName,
        changeSetPost: {
          doc_path: path,
          title: `Comments on ${path}`,
          request_token: request?.token || null,
          request_id: request?.token ? null : request?.id || null,
          author_name: anonymous ? authorName.trim() || null : null,
          author_email: anonymous ? authorEmail.trim() || null : null,
        },
      }).then((response) => response.data)
      try {
        if (created.secret) {
          localStorage.setItem(getSecretKey(created.id), created.secret)
        }
        if (changeSetKey) localStorage.setItem(changeSetKey, created.id)
      } catch {
        // Not allowed, so it's only theirs till they leave
      }
      changeSetIdRef.current = created.id
      setChangeSetId(created.id)
    }
    await ProjectsService.postProjectChangeSetFile({
      owner_name: ownerName,
      project_name: projectName,
      change_set_id: changeSetIdRef.current!,
      changeSetFile: {
        path: path!,
        comment,
        message: `Comment on ${path}`,
        base: head.sha ?? "",
      },
      ...getSecretHeaders(),
    })
    return readSource()
  }
  // Throws, keeping the draft, when it can't be saved
  const commit = async (
    action: string,
    change: (text: string) => string,
    comment: ChangeSetComment,
  ) => {
    try {
      let next: string
      if (request) {
        next = await commitToChangeSet(comment)
      } else {
        const text = await readSource()
        next = change(text)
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
      }
      setSource(next)
      setReloadKey((k) => k + 1)
      mixpanel.track("Commented on document", {
        project: `${ownerName}/${projectName}`,
        doc_path: path,
        action,
        kept_in: "source",
      })
    } catch (e) {
      showToast(
        "Comment not saved",
        e instanceof Error ? e.message : String(e),
        "error",
      )
      throw e
    }
  }
  // Opens a pull request of them for review, or updates it
  const [submitting, setSubmitting] = useState(false)
  const submit = async () => {
    if (!changeSetIdRef.current) return
    setSubmitting(true)
    try {
      const state = await ProjectsService.postProjectChangeSetSubmission({
        owner_name: ownerName,
        project_name: projectName,
        change_set_id: changeSetIdRef.current,
        ...getSecretHeaders(),
        changeSetSubmission: { title: `Comments on ${path}` },
      }).then((response) => response.data)
      setPrNumber(state.pr_number ?? null)
      showToast("Submitted", `PR #${state.pr_number} opened`, "success")
    } catch (e) {
      handleError(e as AxiosError, showToast)
    } finally {
      setSubmitting(false)
    }
  }
  return {
    comments: threads.comments,
    isLoading: enabled && source === null,
    reloadKey,
    changeSet: request
      ? {
          id: changeSetId,
          prNumber,
          branch,
          anonymous,
          signInToSubmit: !user && Boolean(request?.signInToSubmit),
          authorName,
          setAuthorName,
          authorEmail,
          setAuthorEmail,
          submit,
          submitting,
        }
      : null,
    post: async (selected: string, n: number, body: string) => {
      const text = await readSource()
      const range = findSelection(text, selected, n)
      if (!range) throw new Error("Selected text not found in source")
      const place = engine!.comments.place(text, range[0], range[1])
      return commit(
        "add",
        (text) => {
          const range = findSelection(text, selected, n)
          if (!range) throw new Error("Selected text not found in source")
          return engine!.comments.add(text, range[0], range[1], newEntry(body))
        },
        {
          text: body,
          line: place.line,
          highlight: place.highlight,
          occurrence: place.occ,
        },
      )
    },
    // On no text: in the first paragraph, after any front matter
    postOnDocument: (body: string) =>
      commit(
        "add",
        (text) => {
          const fm = /^---\r?\n[\s\S]*?\n(?:---|\.\.\.)[ \t]*(?:\r?\n|$)/.exec(
            text,
          )
          const at = fm ? fm[0].length : 0
          return engine!.comments.add(text, at, at, newEntry(body))
        },
        { text: body },
      ),
    // On text selected in a PDF its source builds, or the whole PDF, which
    // the hub places in the source
    postOnPdf: (
      pdfPath: string,
      highlight: CommentHighlight | null,
      body: string,
    ) =>
      commit(
        "add",
        () => {
          throw new Error("Commenting needs edit access")
        },
        highlight
          ? { text: body, pdf_path: pdfPath, pdf_highlight: highlight }
          : { text: body },
      ),
    reply: (parentId: string, body: string) =>
      commit(
        "reply",
        (text) => engine!.comments.reply(text, parentId, newEntry(body)),
        { thread_id: parentId, text: body },
      ),
    resolve: (id: string, resolved: boolean) =>
      commit(
        resolved ? "resolve" : "reopen",
        (text) => engine!.comments.resolve(text, id, resolved),
        { thread_id: id, resolved },
      ),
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
  // Someone who can't write, answering a request, comments pending review,
  // as do comments they started before signing in as someone who can
  const startedPending = (() => {
    try {
      return Boolean(
        commentRequest &&
          localStorage.getItem(
            `calkit:comment-change-set:${ownerName}/${projectName}/${sourcePath}:${
              commentRequest.token ?? commentRequest.id
            }`,
          ),
      )
    } catch {
      return false
    }
  })()
  const commentsPending =
    (!canWrite || startedPending) &&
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
  const [pendingRef, setPendingRef] = useState<string | null>(null)
  const latex = useLatexComments(
    ownerName,
    projectName,
    doc.path,
    pdfPending ? pendingRef ?? gitRef : gitRef,
    mode === "built" && pdfThreadsInSource,
    doc.category === "presentation" ? "presentation" : "publication",
  )
  const source = useSourceComments(
    engine,
    ownerName,
    projectName,
    sourcePath,
    mode === "source" || htmlInSource,
    commentsPending ? commentRequest ?? null : null,
  )
  // Its threads as they are with what's pending, once something is
  const pendingBranch = source.changeSet?.branch ?? null
  useEffect(() => setPendingRef(pendingBranch), [pendingBranch])
  const queryClient = useQueryClient()
  const postOnPdf = async (
    highlight: CommentHighlight | null,
    body: string,
  ) => {
    await source.postOnPdf(doc.path, highlight, body)
    await queryClient.invalidateQueries({
      queryKey: ["projects", ownerName, projectName, "latex-comments"],
    })
  }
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
        if (c.highlightText) setHtmlFind({ text: c.highlightText })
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
      pdfPending && !keptHere.has(parentId)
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
      pdfPending && !keptHere.has(id)
        ? source.resolve(id, resolved)
        : pdfThreadsInSource && !keptHere.has(id)
          ? latex.resolve.mutate({ key: id, resolved })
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
      (htmlInSource ? setHtmlFind : setFind)({ text: c.highlightText }),
    // On the selected text, if any, else on the document
    onPostComment: async (body: string) => {
      if (selection && !htmlInSource) {
        await source.post(selection.text, selection.n, body)
        setSelection(null)
      } else await source.postOnDocument(body)
    },
    onPostReply: (parentId: string, body: string) =>
      keptHere.has(parentId)
        ? hub.reply.mutateAsync({ commentId: parentId, body })
        : source.reply(parentId, body),
    onResolve: (id: string, resolved: boolean) =>
      keptHere.has(id)
        ? hub.resolve.mutateAsync({ commentId: id, resolved })
        : source.resolve(id, resolved),
  }
  const panel = mode === "source" || htmlInSource ? sourcePanel : builtPanel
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
        threadsRef={pdfPending ? pendingRef : undefined}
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
              .filter((c) => !c.parentId && (showResolved || !c.resolved))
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
          {source.changeSet && (
            <Box
              borderWidth={1}
              borderColor="purple.300"
              borderRadius="md"
              p={2}
              fontSize="xs"
            >
              <HStack justify="space-between" mb={1}>
                <Badge colorScheme="purple">Comments pending review</Badge>
                {source.changeSet.id && (
                  <Button
                    size="xs"
                    variant="primary"
                    isLoading={source.changeSet.submitting}
                    onClick={
                      source.changeSet.signInToSubmit
                        ? () => {
                            setGuestEditing(`/${ownerName}/${projectName}`)
                            setPostLoginRedirect(
                              `${window.location.pathname}${window.location.search}`,
                            )
                            navigate({ to: "/login" })
                          }
                        : source.changeSet.submit
                    }
                  >
                    {source.changeSet.signInToSubmit
                      ? "Sign in to submit"
                      : source.changeSet.prNumber
                        ? "Update"
                        : "Submit"}
                  </Button>
                )}
              </HStack>
              {commentRequest?.note && (
                <Text noOfLines={3} title={commentRequest.note}>
                  {commentRequest.note}
                </Text>
              )}
              {source.changeSet.prNumber && (
                <Text color="ui.dim">PR #{source.changeSet.prNumber}</Text>
              )}
              {source.changeSet.anonymous && !source.changeSet.id && (
                <HStack mt={1}>
                  <Input
                    size="xs"
                    placeholder="Name (optional)"
                    value={source.changeSet.authorName}
                    onChange={(e) =>
                      source.changeSet?.setAuthorName(e.target.value)
                    }
                  />
                  <Input
                    size="xs"
                    type="email"
                    placeholder="Email (optional)"
                    value={source.changeSet.authorEmail}
                    onChange={(e) =>
                      source.changeSet?.setAuthorEmail(e.target.value)
                    }
                  />
                </HStack>
              )}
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
              canResolve={panel.canResolve ?? panel.canComment}
              showResolved={showResolved}
              onShowResolvedChange={setShowResolved}
            />
          )}
        </VStack>
      </Box>
    </>
  )
  const share = canWriteLatest && (
    <CollabRequestModal
      isOpen={shareModal.isOpen}
      onClose={shareModal.onClose}
      ownerName={ownerName}
      projectName={projectName}
      isPublic={isPublic}
      target={{
        kind: "document",
        path: latestDoc.sourcePath ?? latestDoc.path,
      }}
      defaultAction="comment"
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
