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
  Input,
  InputGroup,
  InputLeftElement,
  Kbd,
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
  Tooltip,
  useColorModeValue,
  useDisclosure,
} from "@chakra-ui/react"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import {
  Link as RouterLink,
  useNavigate,
  useParams,
  useSearch,
} from "@tanstack/react-router"
import type { AxiosError } from "axios"
import { useEffect, useMemo, useRef, useState } from "react"
import { FaPlus } from "react-icons/fa"
import {
  FiBookOpen,
  FiFileText,
  FiFolder,
  FiMonitor,
  FiSearch,
} from "react-icons/fi"
import { MdEdit } from "react-icons/md"
import { SiOverleaf } from "react-icons/si"
import { z } from "zod"

import { ProjectsService } from "../../client"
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
import LoadingSpinner from "../Common/LoadingSpinner"
import NoArtifactFound from "../Common/NoArtifactFound"
import PdfCanvas from "../Common/PdfCanvas"
import NewGoogleSlides from "../Presentations/NewGoogleSlides"
import DocumentEditor from "../Publications/DocumentEditor"
import ImportOverleaf from "../Publications/ImportOverleaf"
import LatexEditor from "../Publications/LatexEditor"
import NewPublication from "../Publications/NewPublication"
import DocumentViewer from "./DocumentViewer"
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
  new_open: z.boolean().optional(),
  compare_open: z.boolean().optional(),
  base_ref: z.string().optional(),
  compare_ref: z.string().optional(),
  compare_view: z.enum(["side-by-side", "latex-diff"]).optional(),
  components_open: z.boolean().optional(),
  // Which file of unknown origin is being resolved, and how
  resolve_path: z.string().optional(),
  resolve_as: z.enum(["figure", "attest", "import"]).optional(),
  // From before the path alone opened the viewer
  view_open: z.boolean().optional(),
})

type DocumentsSearch = z.infer<typeof documentsSearchSchema>

const FILTERS: { label: string; category?: DocCategory; to: string }[] = [
  { label: "All", to: "../documents" },
  { label: "Publications", category: "publication", to: "../publications" },
  { label: "Presentations", category: "presentation", to: "../presentations" },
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
  isActive: boolean
  onOpen: () => void
  onEdit?: () => void
}

function DocCard({ doc, isActive, onOpen, onEdit }: DocCardProps) {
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
  useEffect(() => {
    const el = ref.current
    if (!el || built?.format !== "pdf") return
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
  }, [built?.format])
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
          previewWidth !== undefined && (
            <PdfCanvas
              src={built.src}
              maxPages={1}
              renderWidth={previewWidth}
            />
          )
        ) : built?.format === "image" ? (
          <Box
            as="img"
            src={built.src}
            alt=""
            w="100%"
            h="100%"
            objectFit="cover"
            objectPosition="top"
          />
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
              !getDraftEngine(doc.sourcePath ?? "") && (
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
          {doc.detected && (
            <Badge fontSize="2xs" flexShrink={0}>
              Detected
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
  const routerNavigate = useNavigate()
  const navigate = (change: Partial<DocumentsSearch>, replace = false) =>
    routerNavigate({
      to: ".",
      search: (prev: any) => ({ ...prev, ...change }),
      replace,
    } as any)
  const { userHasWriteAccess } = useProject(accountName, projectName)
  const queryClient = useQueryClient()
  const showToast = useCustomToast()
  // Changes are committed to the default branch, so not offered on another
  const canWrite = userHasWriteAccess && !ref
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
  const searchRef = useRef<HTMLInputElement>(null)
  const shown = docs.filter(
    (d) => (!category || d.category === category) && matchesQuery(d, query),
  )
  useEffect(() => setActive(query ? 0 : -1), [query])
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null
      if (
        e.key !== "/" ||
        target?.closest("input, textarea, [contenteditable=true]") ||
        document.querySelector("[role=dialog]")
      )
        return
      e.preventDefault()
      searchRef.current?.focus()
    }
    document.addEventListener("keydown", onKeyDown)
    return () => document.removeEventListener("keydown", onKeyDown)
  }, [])
  const onSearchKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault()
      const step = e.key === "ArrowDown" ? 1 : -1
      setActive((i) => Math.max(0, Math.min(shown.length - 1, i + step)))
    } else if (e.key === "Enter" && shown[Math.max(active, 0)]) {
      e.preventDefault()
      open(shown[Math.max(active, 0)])
    } else if (e.key === "Escape") {
      setQuery("")
      searchRef.current?.blur()
    }
  }
  const open = (doc: ListedDoc) =>
    navigate({
      path: doc.path,
      editor_open: undefined,
      view: undefined,
      file: undefined,
      diff: undefined,
    })
  const edit = (doc: ListedDoc) =>
    navigate({ path: doc.path, editor_open: true })
  const closeViewer = () =>
    navigate({
      path: undefined,
      view: undefined,
      file: undefined,
      diff: undefined,
      view_open: undefined,
      components_open: undefined,
      resolve_path: undefined,
      resolve_as: undefined,
    })
  const closeEditor = () =>
    navigate({ editor_open: undefined, editor_comments: undefined })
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
  // not be listed yet, and its path is its source.
  const selected = search.path
    ? docs.find((d) => d.path === search.path)
    : undefined
  const editTarget =
    search.editor_open && search.path
      ? getEditTarget(selected ?? { sourcePath: search.path })
      : null
  const filterBg = useColorModeValue("gray.100", "gray.700")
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
              as={RouterLink}
              to={f.to}
              search={(ref ? { ref } : {}) as any}
              variant={f.category === category ? "solid" : "ghost"}
              colorScheme={f.category === category ? "blue" : undefined}
            >
              {f.label}
            </Button>
          ))}
        </ButtonGroup>
        <InputGroup size="sm" maxW="320px" ml="auto">
          <InputLeftElement pointerEvents="none">
            <Icon as={FiSearch} color="gray.400" />
          </InputLeftElement>
          <Input
            ref={searchRef}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={onSearchKeyDown}
            placeholder={`Search ${heading.toLowerCase()}`}
            aria-label={`Search ${heading.toLowerCase()}`}
            borderRadius="md"
            autoComplete="off"
          />
          {!query && (
            <Kbd
              position="absolute"
              right={2}
              top="5px"
              fontSize="2xs"
              zIndex={1}
            >
              /
            </Kbd>
          )}
        </InputGroup>
      </Flex>
      {isPending ? (
        <LoadingSpinner height="300px" />
      ) : documentsQuery.isError && !docs.length ? (
        <NoArtifactFound
          icon={FiFileText}
          title="Documents not loaded"
          hint={String(documentsQuery.error?.message ?? "")}
        />
      ) : shown.length ? (
        <SimpleGrid columns={{ base: 1, sm: 2, lg: 3, xl: 4 }} spacing={4}>
          {shown.map((doc, i) => (
            <DocCard
              key={`${doc.category ?? "document"}:${doc.path}`}
              doc={doc}
              isActive={i === active}
              onOpen={() => open(doc)}
              onEdit={
                canWrite && getEditTarget(doc) ? () => edit(doc) : undefined
              }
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
      {selected && !editTarget && (
        <DocumentViewer
          doc={selected}
          ownerName={accountName}
          projectName={projectName}
          gitRef={ref}
          canWrite={canWrite}
          userHasWriteAccess={userHasWriteAccess}
          onClose={closeViewer}
          onEdit={
            canWrite && getEditTarget(selected)
              ? () => edit(selected)
              : undefined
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
      {userHasWriteAccess && editTarget && editTarget.kind !== "latex" && (
        <DocumentEditor
          engine={getDraftEngine(editTarget.path)!}
          isOpen
          onClose={closeEditor}
          ownerName={accountName}
          projectName={projectName}
          docPath={editTarget.path}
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
