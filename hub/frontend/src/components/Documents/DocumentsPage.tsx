/**
 * The project's documents as a gallery to search and open, which the
 * Publications and Presentations pages show filtered to their type, with
 * the viewer, the editors, and the ways to start one.
 */
import {
  Badge,
  Box,
  Button,
  ButtonGroup,
  Flex,
  Heading,
  Icon,
  IconButton,
  LinkBox,
  LinkOverlay,
  Menu,
  MenuButton,
  MenuDivider,
  MenuItem,
  MenuList,
  Portal,
  SimpleGrid,
  Text,
  useColorModeValue,
  useDisclosure,
} from "@chakra-ui/react"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useNavigate, useParams, useSearch } from "@tanstack/react-router"
import type { AxiosError } from "axios"
import mixpanel from "mixpanel-browser"
import { useEffect, useMemo, useRef, useState } from "react"
import { FaPlus } from "react-icons/fa"
import {
  FiBookOpen,
  FiFile,
  FiFileText,
  FiFolder,
  FiGrid,
  FiList,
  FiMonitor,
} from "react-icons/fi"
import { MdEdit } from "react-icons/md"
import { SiOverleaf } from "react-icons/si"
import { z } from "zod"
import ClearableInput from "../Common/ClearableInput"
import Tooltip from "../Common/Tooltip"

import { type CollabRequestPublic, ProjectsService } from "../../client"
import useAuth, { isLoggedIn } from "../../hooks/useAuth"
import useCustomToast from "../../hooks/useCustomToast"
import useProject, {
  useProjectPresentations,
  useProjectPublications,
} from "../../hooks/useProject"
import {
  type DocCategory,
  type EditorKind,
  type ListedDoc,
  getDraftEngine,
  getEditorKind,
  getFormatName,
  getKindName,
  listDocuments,
  matchesQuery,
} from "../../lib/documents"
import { handleError } from "../../lib/errors"
import { hasRelativeAssets, inlineRelativeAssets } from "../../lib/htmlAssets"
import { decodeBase64Utf8 } from "../../lib/strings"
import LoadingSpinner from "../Common/LoadingSpinner"
import Markdown from "../Common/Markdown"
import NoArtifactFound from "../Common/NoArtifactFound"
import PageMenu from "../Common/PageMenu"
import PdfCanvas from "../Common/PdfCanvas"
import { readProjectFile } from "../Common/SandboxedHtml"
import NewGoogleSlides from "../Presentations/NewGoogleSlides"
import DocumentEditor from "../Publications/DocumentEditor"
import ImportOverleaf from "../Publications/ImportOverleaf"
import LatexEditor from "../Publications/LatexEditor"
import NewPublication from "../Publications/NewPublication"
import DocumentViewer, {
  type CommentRequest,
  getFirstFile,
} from "./DocumentViewer"
import NewDocument from "./NewDocument"

// The page's state in the URL, shared by its three routes, so links into
// any of them keep working, e.g., a notification's /publications?path=...
export const documentsSearchSchema = z.object({
  // The document open in the viewer, or the editor
  path: z.string().optional(),
  view: z.enum(["source", "built"]).optional(),
  file: z.string().optional(),
  diff: z.string().optional(),
  editor_open: z.boolean().optional(),
  // Whether the editor is showing the comment threads in the source
  editor_comments: z.boolean().optional(),
  // The change set the editor saves suggested changes to, "new" for one
  // started on the first save
  change_set: z.string().optional(),
  // The request a new change set answers: its link's token, or, for one
  // sent to the user, its ID
  request: z.string().optional(),
  request_id: z.string().optional(),
  new_open: z.boolean().optional(),
  compare_open: z.boolean().optional(),
  base_ref: z.string().optional(),
  compare_ref: z.string().optional(),
  compare_view: z.enum(["side-by-side", "latex-diff", "source"]).optional(),
  // Commit of the open document's history shown
  at: z.string().optional(),
  components_open: z.boolean().optional(),
  // Which file of unknown origin is being resolved, and how
  resolve_path: z.string().optional(),
  resolve_as: z.enum(["figure", "attest", "import"]).optional(),
  // From before the path alone opened the viewer
  view_open: z.boolean().optional(),
  // Cards, or a list beside the selected document
  layout: z.enum(["gallery", "list"]).optional(),
  // Heading or outline section of the open document scrolled to
  section: z.string().optional(),
})

type DocumentsSearch = z.infer<typeof documentsSearchSchema>

type Layout = "gallery" | "list"

// Where the layout last chosen is kept, for when the URL doesn't say
const LAYOUT_STORAGE_KEY = "calkit.documents.layout"

const GROUPS: { label: string; category: DocCategory | null }[] = [
  { label: "Publications", category: "publication" },
  { label: "Presentations", category: "presentation" },
  { label: "Other", category: null },
]

const FILTERS: { label: string; category?: DocCategory; to: string }[] = [
  { label: "All", to: "documents" },
  { label: "Publications", category: "publication", to: "publications" },
  { label: "Presentations", category: "presentation", to: "presentations" },
]

// What edits a document, and the file it opens on
function getEditTarget(
  doc: Pick<ListedDoc, "sourcePath">,
): { kind: EditorKind; path: string } | null {
  if (!doc.sourcePath) return null
  const kind = getEditorKind(doc.sourcePath)
  return kind ? { kind, path: doc.sourcePath } : null
}

interface DocCardProps {
  doc: ListedDoc
  ownerName: string
  projectName: string
  gitRef?: string
  isActive: boolean
  onOpen: () => void
  onEdit?: () => void
}

// A page shown at a quarter of its size, inert
function ScaledPage({ children }: { children: React.ReactNode }) {
  return (
    <Box
      position="absolute"
      top={0}
      left={0}
      w="400%"
      h="400%"
      transform="scale(0.25)"
      transformOrigin="top left"
      pointerEvents="none"
    >
      {children}
    </Box>
  )
}

function DocCard({
  doc,
  ownerName,
  projectName,
  gitRef,
  isActive,
  onOpen,
  onEdit,
}: DocCardProps) {
  const borderColor = useColorModeValue("gray.200", "gray.600")
  const bg = useColorModeValue("white", "gray.800")
  const hoverBg = useColorModeValue("gray.50", "gray.700")
  const thumbBg = useColorModeValue("gray.50", "blackAlpha.300")
  const ref = useRef<HTMLDivElement>(null)
  const kindName = getKindName(doc)
  const built = doc.built
  // Previews are rendered at their own size once scrolled near, since a
  // poster rendered in full takes a lot of memory
  const [previewWidth, setPreviewWidth] = useState<number>()
  const [imageLoaded, setImageLoaded] = useState(false)
  // A built page's text, or with nothing built, the source's
  const sourceThumb =
    !built &&
    !doc.files &&
    doc.sourcePath &&
    /\.(md|qmd|typ)$/i.test(doc.sourcePath)
      ? doc.sourcePath
      : null
  const textQuery = useQuery({
    queryKey: [
      "projects",
      ownerName,
      projectName,
      "doc-thumb",
      built?.src ?? sourceThumb,
      gitRef,
    ],
    enabled:
      previewWidth !== undefined &&
      (built?.format === "html" || Boolean(sourceThumb)),
    staleTime: 5 * 60 * 1000,
    queryFn: async () => {
      if (built?.format === "html") {
        const html = built.src.startsWith("data:")
          ? decodeBase64Utf8(built.src.slice(built.src.indexOf(",") + 1))
          : await (await fetch(built.src, { credentials: "omit" })).text()
        // The frame can't load the page's own files, e.g., its CSS
        if (!hasRelativeAssets(html, doc.path)) return html
        return inlineRelativeAssets(html, doc.path, (path) =>
          readProjectFile(ownerName, projectName, path, gitRef),
        ).catch(() => html)
      }
      const item = await ProjectsService.getProjectContents({
        owner_name: ownerName,
        project_name: projectName,
        path: sourceThumb!,
        ref: gitRef,
      }).then((response) => response.data)
      const text = item.content ? decodeBase64Utf8(item.content) : ""
      // Without front matter, which isn't shown
      return text.replace(/^---\n[\s\S]*?\n---\n/, "")
    },
  })
  useEffect(() => {
    const el = ref.current
    if (!el || !(built || sourceThumb)) return
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          setPreviewWidth(el.clientWidth)
          observer.disconnect()
        }
      },
      { rootMargin: "200px" },
    )
    observer.observe(el)
    return () => observer.disconnect()
  }, [built, sourceThumb])
  useEffect(() => {
    if (isActive) ref.current?.scrollIntoView({ block: "nearest" })
  }, [isActive])
  const icon = doc.files
    ? FiFolder
    : doc.category === "presentation"
      ? FiMonitor
      : doc.category === "publication"
        ? FiBookOpen
        : FiFileText
  return (
    <LinkBox
      borderWidth={isActive ? 2 : 1}
      borderColor={isActive ? "blue.400" : borderColor}
      borderRadius="lg"
      overflow="hidden"
      bg={bg}
      _hover={{ bg: hoverBg, shadow: "md" }}
      sx={{
        "&:has(.chakra-linkbox__overlay:focus-visible)": {
          boxShadow: "outline",
        },
      }}
      transition="all 0.15s"
    >
      <Box
        ref={ref}
        h="160px"
        overflow="hidden"
        bg={thumbBg}
        position="relative"
      >
        {built?.format === "pdf" ? (
          previewWidth === undefined ? (
            <LoadingSpinner size="md" />
          ) : (
            <PdfCanvas
              src={built.src}
              maxPages={1}
              renderWidth={previewWidth}
            />
          )
        ) : built?.format === "image" ? (
          <>
            {!imageLoaded && <LoadingSpinner size="md" />}
            <Box
              as="img"
              src={built.src}
              alt=""
              w="100%"
              h="100%"
              objectFit="cover"
              objectPosition="top"
              display={imageLoaded ? undefined : "none"}
              onLoad={() => setImageLoaded(true)}
            />
          </>
        ) : (built?.format === "html" || sourceThumb) && !textQuery.isError ? (
          textQuery.data === undefined ? (
            <LoadingSpinner size="md" />
          ) : built?.format === "html" ? (
            <ScaledPage>
              <Box
                as="iframe"
                title=""
                sandbox=""
                srcDoc={textQuery.data}
                w="100%"
                h="100%"
                border={0}
                bg="white"
                tabIndex={-1}
              />
            </ScaledPage>
          ) : (
            <ScaledPage>
              {/* Clear of the badges over the thumbnail's top */}
              <Box
                px={10}
                pt="140px"
                fontSize="2xl"
                bg={bg}
                h="100%"
                overflow="hidden"
              >
                {/\.typ$/i.test(sourceThumb ?? "") ? (
                  <Text whiteSpace="pre-wrap" fontFamily="mono">
                    {textQuery.data.slice(0, 3000)}
                  </Text>
                ) : (
                  <Markdown>{textQuery.data.slice(0, 3000)}</Markdown>
                )}
              </Box>
            </ScaledPage>
          )
        ) : (
          <Flex
            h="100%"
            direction="column"
            align="center"
            justify="center"
            color="gray.400"
            gap={2}
          >
            <Icon as={icon} fontSize="3xl" />
            {doc.category &&
              !built &&
              !getDraftEngine(doc.sourcePath ?? "", doc.stageKind) && (
                <Text fontSize="xs" textAlign="center" px={3}>
                  Not built yet
                </Text>
              )}
            {doc.files && (
              <Text fontSize="xs">
                {doc.files.length === 1
                  ? "1 document"
                  : `${doc.files.length} documents`}
              </Text>
            )}
          </Flex>
        )}
        <Badge
          position="absolute"
          top={2}
          left={2}
          fontSize="2xs"
          variant="solid"
          colorScheme="gray"
        >
          {getFormatName(doc.sourcePath ?? doc.path)}
        </Badge>
        {doc.publication?.overleaf?.project_id && (
          <Tooltip label="Linked to Overleaf">
            <Flex
              position="absolute"
              bottom={2}
              left={2}
              bg="white"
              borderRadius="full"
              p={1}
              shadow="sm"
              aria-label="Linked to Overleaf"
            >
              <Icon as={SiOverleaf} color="green.500" boxSize={3.5} />
            </Flex>
          </Tooltip>
        )}
        {doc.stale && (
          <Badge
            position="absolute"
            top={2}
            right={2}
            fontSize="2xs"
            colorScheme="orange"
          >
            Out of date
          </Badge>
        )}
      </Box>
      <Box p={3}>
        <Flex align="center" gap={2}>
          <LinkOverlay
            as="button"
            type="button"
            onClick={onOpen}
            textAlign="left"
            flex={1}
            minW={0}
            _focusVisible={{ outline: "none" }}
          >
            <Text fontWeight="semibold" fontSize="sm" noOfLines={1}>
              {doc.title}
            </Text>
          </LinkOverlay>
          {kindName && (
            <Badge
              fontSize="2xs"
              flexShrink={0}
              colorScheme={doc.category === "publication" ? "blue" : "purple"}
            >
              {kindName}
            </Badge>
          )}
          {onEdit && (
            <Tooltip label="Edit">
              <IconButton
                aria-label="Edit"
                icon={<MdEdit />}
                size="xs"
                variant="ghost"
                position="relative"
                zIndex={1}
                onClick={onEdit}
              />
            </Tooltip>
          )}
        </Flex>
        <Text
          fontSize="xs"
          color="gray.500"
          noOfLines={1}
          title={doc.sourcePath ?? doc.path}
        >
          {doc.sourcePath ?? doc.path}
        </Text>
      </Box>
    </LinkBox>
  )
}

interface DocumentsPageProps {
  // Shown alone, e.g., on the Publications page
  category?: DocCategory
}

export default function DocumentsPage({ category }: DocumentsPageProps) {
  const { accountName, projectName } = useParams({ strict: false }) as {
    accountName: string
    projectName: string
  }
  const search = useSearch({ strict: false }) as DocumentsSearch & {
    ref?: string
  }
  const ref = search.ref
  // A request link's token, kept out of addresses servers see: from the
  // fragment it arrives in, then this tab's storage, so it outlasts
  // navigating, or, from older links, the query
  const [requestToken] = useState<string | undefined>(() => {
    const fromHash =
      new URLSearchParams(window.location.hash.slice(1)).get("request") ??
      undefined
    const key = `calkit:request-token:${accountName}/${projectName}`
    try {
      if (fromHash) sessionStorage.setItem(key, fromHash)
      return (
        search.request ?? fromHash ?? sessionStorage.getItem(key) ?? undefined
      )
    } catch {
      return search.request ?? fromHash
    }
  })
  const routerNavigate = useNavigate()
  const navigate = (change: Partial<DocumentsSearch>, replace = false) =>
    routerNavigate({
      to: ".",
      search: (prev: any) => ({ ...prev, ...change }),
      replace,
    } as any)
  const { userHasWriteAccess, projectRequest } = useProject(
    accountName,
    projectName,
  )
  const queryClient = useQueryClient()
  const showToast = useCustomToast()
  // Changes are committed to the default branch, so not offered on another
  const canWrite = userHasWriteAccess && !ref
  // Others can edit a public project's drafts in a change set of their own,
  // as can readers of a private one, e.g., answering a request
  const isGuest =
    !userHasWriteAccess &&
    !ref &&
    (Boolean(projectRequest.data?.is_public) ||
      projectRequest.data?.current_user_access === "read")
  // The request answered, by its link, which may let anyone answer it
  const requestLinkQuery = useQuery({
    queryKey: ["collab-requests", requestToken],
    queryFn: () =>
      ProjectsService.getCollabRequestLink({
        "X-Collab-Request-Token": requestToken!,
      }).then((response) => response.data),
    enabled: Boolean(requestToken),
  })
  const requestLink = requestLinkQuery.data
  // Or one for the user, from their list, shared with the header's count
  const userRequestsQuery = useQuery({
    queryKey: ["user", "collab-requests", { sent: false, done: false }],
    queryFn: () =>
      ProjectsService.getUserCollabRequests({
        sent: false,
        status: "active",
      }).then((response) => response.data),
    enabled: Boolean(search.request_id) && isLoggedIn(),
  })
  const userRequest = (userRequestsQuery.data ?? []).find(
    (r) => r.id === search.request_id,
  )
  // One to edit, whose saves go straight to the default branch
  const requestToEdit = requestToken
    ? requestLink?.action === "edit" && !requestLink.problem
    : userRequest?.action === "edit"
  const getRequestNote = (
    r: Pick<CollabRequestPublic, "message" | "title" | "created_by">,
  ) =>
    r.message || r.title
      ? `${r.created_by ?? "Owner"}: ${r.message || r.title}`
      : null
  // Requests open to anyone who can read, e.g., letting the public comment,
  // used when no other's given
  const openRequestsQuery = useQuery({
    queryKey: [
      "projects",
      accountName,
      projectName,
      "collab-requests",
      { done: false },
    ],
    queryFn: () =>
      ProjectsService.getProjectCollabRequests({
        owner_name: accountName,
        project_name: projectName,
        status: "active",
      }).then((response) => response.data),
    enabled:
      !userHasWriteAccess &&
      !ref &&
      !requestToken &&
      !search.request_id &&
      projectRequest.isSuccess,
  })
  // Whether an open request covers a path, as the hub checks: a document's
  // covers its folder, and a folder's, what's in it
  const getOpenRequest = (
    action: "comment" | "suggest",
    path: string | undefined,
  ) =>
    (openRequestsQuery.data ?? []).find((r) => {
      if (!r.is_open || r.action !== action) return false
      if (r.target_kind === "project" || !path)
        return r.target_kind === "project"
      const target = r.target_path ?? ""
      const root =
        r.target_kind === "path"
          ? target
          : target.split("/").slice(0, -1).join("/")
      return !root || path === target || path.startsWith(`${root}/`)
    })
  const openSuggest = getOpenRequest("suggest", search.path)
  const requestNote = requestLink
    ? getRequestNote(requestLink)
    : openSuggest && !search.request_id
      ? getRequestNote(openSuggest)
      : null
  // A request the viewer's comments answer, pending review, for someone who
  // can't write: its link, its ID, or one open to comment or suggest
  const getCommentRequest = (path: string): CommentRequest | null => {
    // Its link, for someone who can write, in case they started answering
    // before signing in
    if (ref || (userHasWriteAccess && !requestToken)) return null
    if (requestToken) {
      if (!requestLink || requestLink.problem || requestLink.action === "view")
        return null
      return {
        token: requestToken,
        allowsAnyone:
          requestLink.identity === "anyone" ||
          Boolean(requestLink.sign_in_at_submit),
        signInToSubmit: Boolean(requestLink.sign_in_at_submit),
        note: getRequestNote(requestLink),
      }
    }
    if (search.request_id) {
      return { id: search.request_id, allowsAnyone: false }
    }
    const open =
      getOpenRequest("comment", path) ?? getOpenRequest("suggest", path)
    return open
      ? {
          id: open.id,
          allowsAnyone: open.identity === "anyone",
          note: getRequestNote(open),
        }
      : null
  }
  const getEditableTarget = (doc: Parameters<typeof getEditTarget>[0]) => {
    const target = getEditTarget(doc)
    if (canWrite || (isGuest && target && target.kind !== "latex")) {
      return target
    }
    return null
  }
  const documentsQuery = useQuery({
    queryKey: ["projects", accountName, projectName, "documents", ref],
    queryFn: () =>
      ProjectsService.getProjectDocuments({
        owner_name: accountName,
        project_name: projectName,
        ref,
      }).then((response) => response.data),
  })
  const { publicationsRequest } = useProjectPublications(
    accountName,
    projectName,
    ref,
  )
  const { presentationsRequest } = useProjectPresentations(
    accountName,
    projectName,
    ref,
  )
  const docs = useMemo(
    () =>
      listDocuments(
        documentsQuery.data ?? [],
        publicationsRequest.data ?? [],
        presentationsRequest.data ?? [],
      ),
    [documentsQuery.data, publicationsRequest.data, presentationsRequest.data],
  )
  const isPending =
    documentsQuery.isPending ||
    publicationsRequest.isPending ||
    presentationsRequest.isPending
  // Searching, with arrow keys to move through what's shown and Enter to
  // open it
  const [query, setQuery] = useState("")
  const [active, setActive] = useState(-1)
  const layout: Layout =
    search.layout ??
    (localStorage.getItem(LAYOUT_STORAGE_KEY) === "list" ? "list" : "gallery")
  const setLayout = (value: Layout) => {
    mixpanel.track("Switched documents layout", {
      project: `${accountName}/${projectName}`,
      layout: value,
    })
    localStorage.setItem(LAYOUT_STORAGE_KEY, value)
    if (value === "gallery" && search.path) {
      // The gallery opens a selection over the page, so the list's becomes
      // the highlighted card instead, which Enter opens
      setActive(filtered.findIndex((d) => d.path === search.path))
      ;(document.activeElement as HTMLElement | null)?.blur()
      navigate({
        layout: value,
        path: undefined,
        view: undefined,
        file: undefined,
        diff: undefined,
        at: undefined,
        section: undefined,
      })
    } else {
      navigate({ layout: value })
    }
  }
  const filtered = docs.filter(
    (d) => (!category || d.category === category) && matchesQuery(d, query),
  )
  // The list groups by type, so arrow keys move in that order
  const shown =
    layout === "list"
      ? GROUPS.flatMap((g) =>
          filtered.filter((d) => (d.category ?? null) === g.category),
        )
      : filtered
  useEffect(() => setActive(query ? 0 : -1), [query])
  const onSearchKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault()
      const step = e.key === "ArrowDown" ? 1 : -1
      setActive((i) => Math.max(0, Math.min(shown.length - 1, i + step)))
    } else if (e.key === "Enter" && shown[Math.max(active, 0)]) {
      e.preventDefault()
      open(shown[Math.max(active, 0)])
    }
  }
  const open = (doc: ListedDoc) =>
    navigate({
      path: doc.path,
      editor_open: undefined,
      view: undefined,
      file: undefined,
      diff: undefined,
      at: undefined,
      section: undefined,
    })
  // Enter opens the highlighted card when nothing has focus
  useEffect(() => {
    const doc = shown[active]
    if (layout !== "gallery" || search.path || !doc) return
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== "Enter" || e.target !== document.body) return
      e.preventDefault()
      open(doc)
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  })
  // Not in a change set left open from before
  const edit = (doc: ListedDoc) =>
    navigate({ path: doc.path, editor_open: true, change_set: undefined })
  const closeViewer = () =>
    navigate({
      path: undefined,
      view: undefined,
      file: undefined,
      diff: undefined,
      at: undefined,
      section: undefined,
      view_open: undefined,
      components_open: undefined,
      resolve_path: undefined,
      resolve_as: undefined,
    })
  const closeEditor = () =>
    navigate({
      editor_open: undefined,
      editor_comments: undefined,
      change_set: undefined,
    })
  // The user's change sets still going, to resume
  const { user } = useAuth()
  const changeSetsQuery = useQuery({
    queryKey: ["projects", accountName, projectName, "change-sets"],
    queryFn: () =>
      ProjectsService.getProjectChangeSets({
        owner_name: accountName,
        project_name: projectName,
      }).then((response) => response.data),
    enabled: Boolean(user) && !ref,
  })
  // Those still going on a document, which resuming opens
  const changeSets = (changeSetsQuery.data ?? []).filter(
    (s) => (s.status === "open" || s.status === "submitted") && s.doc_path,
  )
  const labelMutation = useMutation({
    mutationFn: (vars: { path: string; category: DocCategory; kind: string }) =>
      ProjectsService.postProjectDocumentLabel({
        owner_name: accountName,
        project_name: projectName,
        documentLabelPost: vars,
      }).then((response) => response.data),
    onSuccess: () => {
      for (const key of ["documents", "publications", "presentations"])
        queryClient.invalidateQueries({
          queryKey: ["projects", accountName, projectName, key],
        })
    },
    onError: (err: AxiosError) => handleError(err, showToast),
  })
  // The ways to start one
  const newPubTemplate = useDisclosure()
  const overleafImport = useDisclosure()
  const uploadPub = useDisclosure()
  const labelPub = useDisclosure()
  const newGoogleSlides = useDisclosure()
  // What's open: the editor, else the viewer. A document just created may
  // not be listed yet, and its path is its source, as a link to one may be
  // when it's declared by what its stage builds, e.g., once labeled.
  // The list always shows one, the first by default
  const selected = search.path
    ? docs.find((d) => d.path === search.path) ??
      docs.find((d) => d.sourcePath === search.path)
    : layout === "list"
      ? shown[0]
      : undefined
  const editTarget =
    search.editor_open && search.path
      ? getEditTarget(selected ?? { sourcePath: search.path })
      : null
  // The list view shows the selected document's contents under the list,
  // leaving the document the width
  const [contentsBox, setContentsBox] = useState<HTMLDivElement | null>(null)
  const filterBg = useColorModeValue("gray.100", "gray.700")
  const activeBg = useColorModeValue("blackAlpha.100", "whiteAlpha.200")
  const heading =
    FILTERS.find((f) => f.category === category)?.label ?? "Documents"
  return (
    <Box>
      <Flex align="center" mb={3} gap={2} wrap="wrap">
        <Heading size="md">Documents</Heading>
        {canWrite && (
          <Menu>
            <MenuButton
              as={Button}
              variant="primary"
              height="25px"
              width="9px"
              px={1}
              aria-label="New document"
            >
              <Icon as={FaPlus} fontSize="xs" />
            </MenuButton>
            <Portal>
              <MenuList zIndex="popover">
                <MenuItem onClick={() => navigate({ new_open: true })}>
                  New document
                </MenuItem>
                <MenuItem onClick={newPubTemplate.onOpen}>
                  New publication from template
                </MenuItem>
                <MenuItem onClick={newGoogleSlides.onOpen}>
                  New Google Slides presentation
                </MenuItem>
                <MenuDivider />
                <MenuItem onClick={overleafImport.onOpen}>
                  Import from Overleaf
                </MenuItem>
                <MenuItem onClick={uploadPub.onOpen}>Upload</MenuItem>
                <MenuItem onClick={labelPub.onOpen}>
                  Label existing file
                </MenuItem>
              </MenuList>
            </Portal>
          </Menu>
        )}
        {changeSets.length > 0 && (
          <Menu>
            <MenuButton as={Button} size="xs" variant="outline">
              Suggestions ({changeSets.length})
            </MenuButton>
            <Portal>
              <MenuList zIndex="popover">
                {changeSets.map((s) => (
                  <MenuItem
                    key={s.id}
                    onClick={() =>
                      navigate({
                        path: s.doc_path ?? undefined,
                        editor_open: true,
                        change_set: s.id,
                      })
                    }
                  >
                    #{s.number} {s.title || s.doc_path || "Untitled"}
                    {s.pr_number ? ` · PR #${s.pr_number}` : ""}
                  </MenuItem>
                ))}
                <MenuItem
                  color="ui.dim"
                  onClick={() =>
                    routerNavigate({
                      to: "/$accountName/$projectName/collaboration",
                      params: { accountName, projectName },
                    })
                  }
                >
                  All suggestions
                </MenuItem>
              </MenuList>
            </Portal>
          </Menu>
        )}
        <ClearableInput
          placeholder={`Search ${heading.toLowerCase()}…`}
          aria-label={`Search ${heading.toLowerCase()}`}
          size="sm"
          maxW="220px"
          value={query}
          onValueChange={setQuery}
          onKeyDown={onSearchKeyDown}
        />
        <ButtonGroup
          size="sm"
          isAttached
          ml={4}
          bg={filterBg}
          borderRadius="md"
        >
          {FILTERS.map((f) => (
            <Button
              key={f.label}
              onClick={() =>
                routerNavigate({
                  to: `/${accountName}/${projectName}/${f.to}`,
                  search: ref ? { ref } : {},
                } as any)
              }
              variant={f.category === category ? "solid" : "ghost"}
              colorScheme={f.category === category ? "blue" : undefined}
            >
              {f.label}
            </Button>
          ))}
        </ButtonGroup>
        <ButtonGroup size="sm" isAttached variant="outline" ml="auto">
          <Tooltip label="Gallery">
            <IconButton
              aria-label="Gallery"
              icon={<FiGrid />}
              isActive={layout === "gallery"}
              onClick={() => setLayout("gallery")}
            />
          </Tooltip>
          <Tooltip label="List">
            <IconButton
              aria-label="List"
              icon={<FiList />}
              isActive={layout === "list"}
              onClick={() => setLayout("list")}
            />
          </Tooltip>
        </ButtonGroup>
      </Flex>
      {isPending ? (
        <LoadingSpinner height="300px" />
      ) : documentsQuery.isError && !docs.length ? (
        <NoArtifactFound
          icon={FiFileText}
          title="Documents not loaded"
          hint={String(documentsQuery.error?.message ?? "")}
        />
      ) : shown.length && layout === "list" ? (
        <Flex align="flex-start">
          <PageMenu>
            {GROUPS.map((group) => {
              const items = shown.filter(
                (d) => (d.category ?? null) === group.category,
              )
              if (!items.length) return null
              return (
                <Box key={group.label} mb={3}>
                  {!category && (
                    <Text
                      fontSize="xs"
                      fontWeight="semibold"
                      color="gray.500"
                      textTransform="uppercase"
                      mb={1}
                    >
                      {group.label}
                    </Text>
                  )}
                  {items.map((doc) => {
                    const i = shown.indexOf(doc)
                    const isSelected = doc === selected
                    const icon = doc.files
                      ? FiFolder
                      : doc.category === "presentation"
                        ? FiMonitor
                        : doc.category === "publication"
                          ? FiBookOpen
                          : FiFileText
                    return (
                      <Box key={`${doc.category ?? "document"}:${doc.path}`}>
                        <Flex
                          align="center"
                          gap={1}
                          px={1}
                          py={0.5}
                          borderRadius="md"
                          cursor="pointer"
                          fontWeight={isSelected ? "semibold" : "normal"}
                          bg={i === active ? activeBg : undefined}
                          _hover={{ color: "blue.500" }}
                          onClick={() => open(doc)}
                          title={doc.sourcePath ?? doc.path}
                        >
                          <Icon as={icon} flexShrink={0} />
                          <Text fontSize="sm" noOfLines={1} flex={1}>
                            {doc.title}
                          </Text>
                          {doc.stale && (
                            <Tooltip label="Out of date">
                              <Box
                                w={2}
                                h={2}
                                borderRadius="full"
                                bg="orange.400"
                                flexShrink={0}
                              />
                            </Tooltip>
                          )}
                          {doc.publication?.overleaf?.project_id && (
                            <Icon
                              as={SiOverleaf}
                              color="green.500"
                              boxSize={3}
                              flexShrink={0}
                              aria-label="Linked to Overleaf"
                            />
                          )}
                        </Flex>
                        {/* A folder's documents, as a branch under it */}
                        {doc.files && isSelected && (
                          <Box
                            ml={2}
                            pl={2}
                            borderLeftWidth="1px"
                            borderColor="gray.400"
                          >
                            {doc.files.map((f) => (
                              <Flex
                                key={f}
                                align="center"
                                gap={1}
                                px={1}
                                py={0.5}
                                borderRadius="md"
                                cursor="pointer"
                                fontWeight={
                                  f ===
                                  (search.file ?? getFirstFile(doc.files!))
                                    ? "semibold"
                                    : "normal"
                                }
                                _hover={{ color: "blue.500" }}
                                onClick={() =>
                                  navigate({ path: doc.path, file: f })
                                }
                                title={f}
                              >
                                <Icon as={FiFile} flexShrink={0} />
                                <Text fontSize="sm" noOfLines={1}>
                                  {f.slice(
                                    doc.path.replace(/\/+$/, "").length + 1,
                                  )}
                                </Text>
                              </Flex>
                            ))}
                          </Box>
                        )}
                      </Box>
                    )
                  })}
                </Box>
              )
            })}
            <Box ref={setContentsBox} mt={2} />
          </PageMenu>
          {selected && !editTarget && (
            <DocumentViewer
              key={selected.path}
              inline
              contentsContainer={contentsBox}
              doc={selected}
              ownerName={accountName}
              projectName={projectName}
              gitRef={ref}
              canWrite={canWrite}
              userHasWriteAccess={userHasWriteAccess}
              isPublic={Boolean(projectRequest.data?.is_public)}
              commentRequest={getCommentRequest(
                selected.sourcePath ?? selected.path,
              )}
              onClose={closeViewer}
              onEdit={
                getEditableTarget(selected) ? () => edit(selected) : undefined
              }
              onLabel={(labelCategory, kind) =>
                labelMutation.mutate({
                  path: selected.path,
                  category: labelCategory,
                  kind,
                })
              }
              isLabeling={labelMutation.isPending}
            />
          )}
        </Flex>
      ) : shown.length ? (
        <SimpleGrid columns={{ base: 1, sm: 2, lg: 3, xl: 4 }} spacing={4}>
          {shown.map((doc, i) => (
            <DocCard
              key={`${doc.category ?? "document"}:${doc.path}`}
              doc={doc}
              ownerName={accountName}
              projectName={projectName}
              gitRef={ref}
              isActive={i === active}
              onOpen={() => open(doc)}
              onEdit={getEditableTarget(doc) ? () => edit(doc) : undefined}
            />
          ))}
        </SimpleGrid>
      ) : query ? (
        <Text color="gray.500" mt={6}>
          Nothing matches “{query}”
        </Text>
      ) : (
        <NoArtifactFound
          icon={
            category === "presentation"
              ? FiMonitor
              : category === "publication"
                ? FiBookOpen
                : FiFileText
          }
          title={`No ${heading.toLowerCase()} yet`}
          hint="Start one in LaTeX, MyST, Quarto, Typst, or Markdown."
        >
          {canWrite && (
            <Button
              mt={3}
              size="sm"
              variant="primary"
              onClick={() => navigate({ new_open: true })}
            >
              New document
            </Button>
          )}
        </NoArtifactFound>
      )}
      {canWrite && (
        <>
          <NewDocument
            isOpen={Boolean(search.new_open)}
            onClose={() => navigate({ new_open: undefined })}
            onCreated={(doc) =>
              navigate({
                new_open: undefined,
                path: doc.path,
                editor_open: getEditorKind(doc.path) ? true : undefined,
              })
            }
            accountName={accountName}
            projectName={projectName}
            defaultCategory={category}
          />
          <NewPublication
            isOpen={newPubTemplate.isOpen}
            onClose={newPubTemplate.onClose}
            variant="template"
          />
          <ImportOverleaf
            isOpen={overleafImport.isOpen}
            onClose={overleafImport.onClose}
          />
          <NewPublication
            isOpen={uploadPub.isOpen}
            onClose={uploadPub.onClose}
            variant="upload"
          />
          <NewPublication
            isOpen={labelPub.isOpen}
            onClose={labelPub.onClose}
            variant="label"
          />
          <NewGoogleSlides
            isOpen={newGoogleSlides.isOpen}
            onClose={newGoogleSlides.onClose}
            accountName={accountName}
            projectName={projectName}
          />
        </>
      )}
      {selected && !editTarget && layout === "gallery" && (
        <DocumentViewer
          doc={selected}
          isPublic={Boolean(projectRequest.data?.is_public)}
          ownerName={accountName}
          projectName={projectName}
          gitRef={ref}
          canWrite={canWrite}
          userHasWriteAccess={userHasWriteAccess}
          commentRequest={getCommentRequest(
            selected.sourcePath ?? selected.path,
          )}
          onClose={closeViewer}
          onEdit={
            getEditableTarget(selected) ? () => edit(selected) : undefined
          }
          onLabel={(labelCategory, kind) =>
            labelMutation.mutate({
              path: selected.path,
              category: labelCategory,
              kind,
            })
          }
          isLabeling={labelMutation.isPending}
        />
      )}
      {userHasWriteAccess && editTarget?.kind === "latex" && (
        <LatexEditor
          isOpen
          onClose={closeEditor}
          ownerName={accountName}
          projectName={projectName}
          texPath={editTarget.path}
          deps={selected?.publication?.stage_info?.deps ?? undefined}
          stage={selected?.stage}
          commentsOpen={Boolean(search.editor_comments)}
          onCommentsOpenChange={(open) =>
            navigate({ editor_comments: open || undefined })
          }
        />
      )}
      {(userHasWriteAccess || isGuest || Boolean(requestLink)) &&
        editTarget &&
        editTarget.kind !== "latex" && (
          <DocumentEditor
            // Remade when the documents arrive and name its engine, e.g.,
            // MyST for Markdown a MyST stage builds
            key={`${search.change_set || !userHasWriteAccess ? "suggest" : "edit"}:${
              getDraftEngine(editTarget.path, selected?.stageKind)?.name
            }`}
            canWrite={userHasWriteAccess}
            changeSet={search.change_set}
            onChangeSetChange={(changeSet) =>
              navigate({ change_set: changeSet }, true)
            }
            requestToken={requestToken}
            requestId={
              requestToken
                ? undefined
                : search.request_id ?? (canWrite ? undefined : openSuggest?.id)
            }
            requestAllowsAnyone={
              requestToken
                ? (requestLink?.identity === "anyone" ||
                    Boolean(requestLink?.sign_in_at_submit)) &&
                  !requestLink?.problem
                : !search.request_id && openSuggest?.identity === "anyone"
            }
            requestSignInToSubmit={Boolean(
              requestToken && requestLink?.sign_in_at_submit,
            )}
            requestToEdit={Boolean(requestToEdit)}
            requestNote={requestNote}
            isPublic={Boolean(projectRequest.data?.is_public)}
            engine={getDraftEngine(editTarget.path, selected?.stageKind)!}
            isOpen
            onClose={closeEditor}
            ownerName={accountName}
            projectName={projectName}
            docPath={editTarget.path}
            stage={selected?.stage}
            stageKind={selected?.stageKind}
            deps={
              (selected?.publication ?? selected?.presentation)?.stage_info
                ?.deps ?? undefined
            }
            publication={selected?.publication}
            commentsOpen={Boolean(search.editor_comments)}
            onCommentsOpenChange={(open) =>
              navigate({ editor_comments: open || undefined })
            }
          />
        )}
    </Box>
  )
}
