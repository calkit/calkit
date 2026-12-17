/**
 * The project's documents not yet labeled publications or presentations,
 * where new ones are started, edited, and labeled.
 */
import {
  Badge,
  Box,
  Button,
  Flex,
  FormControl,
  FormHelperText,
  FormLabel,
  HStack,
  Heading,
  Icon,
  Input,
  Menu,
  MenuButton,
  MenuGroup,
  MenuItem,
  MenuList,
  Modal,
  ModalBody,
  ModalCloseButton,
  ModalContent,
  ModalFooter,
  ModalHeader,
  ModalOverlay,
  Portal,
  Select,
  SimpleGrid,
  Text,
  useColorModeValue,
} from "@chakra-ui/react"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { createFileRoute, useNavigate, useSearch } from "@tanstack/react-router"
import type { AxiosError } from "axios"
import { useState } from "react"
import { FaPlus } from "react-icons/fa"
import { FiChevronDown, FiFileText } from "react-icons/fi"
import { MdEdit } from "react-icons/md"
import { z } from "zod"

import type {
  DocumentPost,
  Presentation,
  Document as ProjectDocument,
  Publication,
} from "../../../../../client"
import { MiscService, ProjectsService } from "../../../../../client"
import LoadingSpinner from "../../../../../components/Common/LoadingSpinner"
import NoArtifactFound from "../../../../../components/Common/NoArtifactFound"
import DocumentEditor, {
  DocumentViewer,
} from "../../../../../components/Publications/DocumentEditor"
import LatexEditor from "../../../../../components/Publications/LatexEditor"
import PdfAnnotator from "../../../../../components/Publications/PdfAnnotator"
import useCustomToast from "../../../../../hooks/useCustomToast"
import useProject, {
  useProjectPresentations,
  useProjectPublications,
} from "../../../../../hooks/useProject"
import { noAutofill } from "../../../../../lib/autofill"
import { handleError } from "../../../../../lib/errors"
import { getLatexSourcePath } from "../../../../../lib/latexProject"
import { getMystSourcePath, mystEngine } from "../../../../../lib/mystProject"
import {
  getQuartoSourcePath,
  quartoEngine,
} from "../../../../../lib/quartoProject"
import {
  getTypstSourcePath,
  typstEngine,
} from "../../../../../lib/typstProject"

const docSearchSchema = z.object({
  path: z.string().optional(),
  editor_open: z.boolean().optional(),
  // Whether the document at path is open to read and comment on
  view_open: z.boolean().optional(),
  // Whether the editor is showing the comment threads in the source
  editor_comments: z.boolean().optional(),
  new_open: z.boolean().optional(),
})

export const Route = createFileRoute(
  "/_layout/$accountName/$projectName/_layout/documents",
)({
  component: Documents,
  validateSearch: (search) => docSearchSchema.parse(search),
})

type Format = "latex" | "myst" | "quarto" | "typst" | "markdown"

const FORMAT_LABELS: Record<Format, string> = {
  latex: "LaTeX",
  myst: "MyST",
  quarto: "Quarto",
  typst: "Typst",
  markdown: "Markdown",
}

const FORMAT_EXTENSIONS: Record<Format, string> = {
  latex: "tex",
  myst: "md",
  quarto: "qmd",
  typst: "typ",
  markdown: "md",
}

// Typed against the client, so a kind added on the backend fails to compile
// until it has a label here
const PUBLICATION_KINDS: Record<NonNullable<Publication["kind"]>, string> = {
  "journal-article": "Journal article",
  "conference-paper": "Conference paper",
  proposal: "Proposal",
  report: "Report",
  blog: "Blog",
  book: "Book",
  thesis: "Thesis",
  "phd-thesis": "PhD thesis",
}

const PRESENTATION_KINDS: Record<NonNullable<Presentation["kind"]>, string> = {
  slides: "Slides",
  poster: "Poster",
}

// The editor a document opens in, from its extension. Markdown previews
// with MyST, which renders plain Markdown too.
function getEditorKind(
  path: string,
): "latex" | "quarto" | "typst" | "myst" | null {
  if (/\.tex$/i.test(path)) return "latex"
  if (/\.qmd$/i.test(path)) return "quarto"
  if (/\.typ$/i.test(path)) return "typst"
  if (/\.(md|markdown)$/i.test(path)) return "myst"
  return null
}

// What renders a document to read, from its extension, if anything can
function getViewEngine(path: string) {
  const kind = getEditorKind(path)
  if (kind === "quarto") return quartoEngine
  if (kind === "typst") return typstEngine
  if (kind === "myst") return mystEngine
  return null
}

// What a document is written in, from its extension
function getFormatName(path: string): string {
  const ext = path.split(".").pop()?.toLowerCase() ?? ""
  const names: Record<string, string> = {
    tex: "LaTeX",
    qmd: "Quarto",
    typ: "Typst",
    md: "Markdown",
    markdown: "Markdown",
    pdf: "PDF",
    docx: "Word",
    pptx: "PowerPoint",
    html: "HTML",
  }
  return names[ext] ?? ext.toUpperCase()
}

// Where a new document goes, from its title, e.g., my-paper/main.tex
function getDefaultPath(title: string, format: Format): string {
  const slug = title
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
  if (!slug) return ""
  if (format === "latex") return `${slug}/main.tex`
  return `${slug}/${slug}.${FORMAT_EXTENSIONS[format]}`
}

interface NewDocumentProps {
  isOpen: boolean
  onClose: () => void
  onCreated: (doc: ProjectDocument) => void
  accountName: string
  projectName: string
}

function NewDocument({
  isOpen,
  onClose,
  onCreated,
  accountName,
  projectName,
}: NewDocumentProps) {
  const queryClient = useQueryClient()
  const showToast = useCustomToast()
  const [title, setTitle] = useState("")
  const [format, setFormat] = useState<Format>("latex")
  const [path, setPath] = useState("")
  const [pathEdited, setPathEdited] = useState(false)
  const [description, setDescription] = useState("")
  // Empty for none, which leaves it a plain document
  const [kind, setKind] = useState("")
  const [template, setTemplate] = useState("")
  // The registry is in the calkit package, so the list comes from the hub
  const templatesQuery = useQuery({
    queryKey: ["templates", format],
    queryFn: () =>
      MiscService.getTemplates({ kind: format }).then(
        (response) => response.data,
      ),
    enabled: isOpen && (format === "latex" || format === "typst"),
    staleTime: Number.POSITIVE_INFINITY,
  })
  const templates =
    format === "latex" || format === "typst" ? templatesQuery.data ?? [] : []
  const selectedTemplate = templates.find((t) => t.name === template)
  const reset = () => {
    setTitle("")
    setFormat("latex")
    setPath("")
    setPathEdited(false)
    setDescription("")
    setKind("")
    setTemplate("")
  }
  const close = () => {
    reset()
    onClose()
  }
  const mutation = useMutation({
    mutationFn: () =>
      ProjectsService.postProjectDocument({
        owner_name: accountName,
        project_name: projectName,
        documentPost: {
          path,
          title,
          description: description || null,
          myst: format === "myst",
          kind: (kind || null) as DocumentPost["kind"],
          template: template || null,
        },
      }).then((response) => response.data),
    onSuccess: (doc) => {
      queryClient.invalidateQueries({
        queryKey: ["projects", accountName, projectName, "documents"],
      })
      reset()
      onCreated(doc)
    },
    onError: (err: AxiosError) => handleError(err, showToast),
  })
  const changeFormat = (next: Format) => {
    setFormat(next)
    setTemplate("")
    if (!pathEdited) {
      setPath(getDefaultPath(title, next))
      return
    }
    // Keep an edited path, with the new format's extension
    setPath(
      (prev) => `${prev.replace(/\.[^/.]*$/, "")}.${FORMAT_EXTENSIONS[next]}`,
    )
  }
  return (
    <Modal
      isOpen={isOpen}
      onClose={close}
      size="md"
      isCentered
      motionPreset="none"
    >
      <ModalOverlay />
      <ModalContent
        as="form"
        onSubmit={(e) => {
          e.preventDefault()
          mutation.mutate()
        }}
      >
        <ModalHeader>New document</ModalHeader>
        <ModalCloseButton />
        <ModalBody>
          <FormControl isRequired>
            <FormLabel>Title</FormLabel>
            <Input
              {...noAutofill}
              value={title}
              placeholder="My paper"
              onChange={(e) => {
                setTitle(e.target.value)
                if (!pathEdited) setPath(getDefaultPath(e.target.value, format))
              }}
            />
          </FormControl>
          <FormControl mt={4}>
            <FormLabel>Type</FormLabel>
            <Select value={kind} onChange={(e) => setKind(e.target.value)}>
              <option value="">Not set</option>
              <optgroup label="Publication">
                {Object.entries(PUBLICATION_KINDS).map(([value, label]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ))}
              </optgroup>
              <optgroup label="Presentation">
                {Object.entries(PRESENTATION_KINDS).map(([value, label]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ))}
              </optgroup>
            </Select>
          </FormControl>
          <FormControl mt={4}>
            <FormLabel>Format</FormLabel>
            <Select
              value={format}
              onChange={(e) => changeFormat(e.target.value as Format)}
            >
              {Object.entries(FORMAT_LABELS).map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </Select>
          </FormControl>
          {templates.length > 0 && (
            <FormControl mt={4}>
              <FormLabel>Template</FormLabel>
              <Select
                value={template}
                onChange={(e) => setTemplate(e.target.value)}
              >
                <option value="">None</option>
                {templates.map((t) => (
                  <option key={t.name} value={t.name}>
                    {t.title}
                  </option>
                ))}
              </Select>
              {selectedTemplate?.description && (
                <FormHelperText>{selectedTemplate.description}</FormHelperText>
              )}
            </FormControl>
          )}
          <FormControl mt={4} isRequired>
            <FormLabel>Path</FormLabel>
            <Input
              {...noAutofill}
              value={path}
              placeholder={getDefaultPath("my paper", format)}
              onChange={(e) => {
                setPath(e.target.value)
                setPathEdited(true)
              }}
            />
          </FormControl>
          <FormControl mt={4}>
            <FormLabel>Description</FormLabel>
            <Input
              {...noAutofill}
              value={description}
              onChange={(e) => setDescription(e.target.value)}
            />
          </FormControl>
        </ModalBody>
        <ModalFooter gap={3}>
          <Button
            variant="primary"
            type="submit"
            isLoading={mutation.isPending}
            isDisabled={!title.trim() || !path.trim()}
          >
            Create
          </Button>
          <Button onClick={close}>Cancel</Button>
        </ModalFooter>
      </ModalContent>
    </Modal>
  )
}

// A document as listed, with its label if it has one
interface ListedDoc {
  path: string
  // The file written, when the path is what it builds to, e.g., a PDF
  sourcePath?: string
  title: string
  description?: string | null
  label?: { category: "publication" | "presentation"; kind?: string | null }
  // The PDF it's built to, to read when nothing renders its source here
  pdfUrl?: string
  // The kind of stage that builds it, e.g., latex
  stageKind?: string
}

// The PDF an artifact is built to, if it's built and stored
function getPdfUrl(artifact: Publication | Presentation): string | undefined {
  if (!artifact.path.toLowerCase().endsWith(".pdf")) return undefined
  if (artifact.url) return String(artifact.url)
  if (artifact.content) return `data:application/pdf;base64,${artifact.content}`
  return undefined
}

interface PdfViewerProps {
  doc: ListedDoc & { pdfUrl: string }
  onClose: () => void
  ownerName: string
  projectName: string
  gitRef?: string
  onEdit?: () => void
}

// A built PDF to read and comment on, in a modal
function PdfViewer({
  doc,
  onClose,
  ownerName,
  projectName,
  gitRef,
  onEdit,
}: PdfViewerProps) {
  const isPresentation = doc.label?.category === "presentation"
  return (
    <Modal isOpen onClose={onClose} size="6xl" isCentered motionPreset="none">
      <ModalOverlay />
      <ModalContent h="85vh">
        <ModalHeader display="flex" alignItems="center" gap={3} pr={14}>
          <Text noOfLines={1}>{doc.title}</Text>
          <Badge flexShrink={0}>
            {getFormatName(doc.sourcePath ?? doc.path)}
          </Badge>
          {onEdit && (
            <Button size="sm" ml="auto" onClick={onEdit}>
              Edit
            </Button>
          )}
        </ModalHeader>
        <ModalCloseButton />
        <ModalBody pb={4} minH={0}>
          <Box h="100%">
            <PdfAnnotator
              url={doc.pdfUrl}
              ownerName={ownerName}
              projectName={projectName}
              publicationPath={doc.path}
              artifactType={isPresentation ? "presentation" : "publication"}
              gitRef={gitRef}
              pagedNav={isPresentation}
              latex={
                !isPresentation &&
                ["latex", "typst"].includes(doc.stageKind ?? "")
              }
            />
          </Box>
        </ModalBody>
      </ModalContent>
    </Modal>
  )
}

interface DocRowProps {
  doc: ListedDoc
  canWrite: boolean
  isLabeling: boolean
  onView?: () => void
  onEdit: () => void
  onOpen: () => void
  onLabel: (category: "publication" | "presentation", kind: string) => void
}

function DocRow({
  doc,
  canWrite,
  isLabeling,
  onView,
  onEdit,
  onOpen,
  onLabel,
}: DocRowProps) {
  const bg = useColorModeValue("ui.secondary", "ui.darkSlate")
  const thumbBg = useColorModeValue("gray.100", "blackAlpha.300")
  const sourcePath = doc.sourcePath ?? doc.path
  const editorKind = getEditorKind(sourcePath)
  const { label } = doc
  const kindNames: Record<string, string> =
    label?.category === "presentation" ? PRESENTATION_KINDS : PUBLICATION_KINDS
  const labelText = label
    ? (label.kind && kindNames[label.kind]) ||
      (label.category === "publication" ? "Publication" : "Presentation")
    : null
  const canEdit =
    canWrite &&
    Boolean(editorKind) &&
    (!label || label.category === "publication")
  const open = onView ?? (canEdit ? onEdit : label ? onOpen : undefined)
  return (
    <Flex bg={bg} borderRadius="lg" direction="column" overflow="hidden">
      <Flex
        h="96px"
        align="center"
        justify="center"
        position="relative"
        bg={thumbBg}
        cursor={open ? "pointer" : undefined}
        onClick={open}
      >
        <Icon as={FiFileText} boxSize={8} color="gray.500" />
        <Badge position="absolute" top={2} left={2} fontSize="2xs">
          {getFormatName(sourcePath)}
        </Badge>
        {labelText && (
          <Badge
            position="absolute"
            top={2}
            right={2}
            fontSize="2xs"
            colorScheme={label?.category === "publication" ? "blue" : "purple"}
          >
            {labelText}
          </Badge>
        )}
      </Flex>
      <Box p={3} flex={1}>
        <Text fontWeight="semibold" fontSize="sm" noOfLines={2}>
          {doc.title}
        </Text>
        <Text fontSize="xs" color="gray.500" noOfLines={1} title={sourcePath}>
          {sourcePath}
        </Text>
        {doc.description && (
          <Text fontSize="sm" color="gray.500" noOfLines={2} mt={1}>
            {doc.description}
          </Text>
        )}
      </Box>
      <HStack spacing={2} px={3} pb={3}>
        {onView && (
          <Button size="sm" onClick={onView}>
            View
          </Button>
        )}
        {canEdit && (
          <Button size="sm" leftIcon={<MdEdit />} onClick={onEdit}>
            Edit
          </Button>
        )}
        {label ? (
          <Button size="sm" variant="ghost" onClick={onOpen}>
            {label.category === "publication"
              ? "Publications"
              : "Presentations"}
          </Button>
        ) : (
          canWrite && (
            <Menu>
              <MenuButton
                as={Button}
                size="sm"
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
          )
        )}
      </HStack>
    </Flex>
  )
}

function Documents() {
  const { accountName, projectName } = Route.useParams()
  const layoutSearch = useSearch({
    from: "/_layout/$accountName/$projectName/_layout" as any,
    strict: false,
  }) as any
  const ref: string | undefined = layoutSearch?.ref
  const { userHasWriteAccess } = useProject(accountName, projectName)
  const queryClient = useQueryClient()
  const showToast = useCustomToast()
  const {
    path: selectedPath,
    editor_open: editorOpen,
    editor_comments: editorComments,
    view_open: viewOpen,
    new_open: newOpen,
  } = Route.useSearch()
  const navigate = useNavigate({ from: Route.fullPath })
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
  const labelMutation = useMutation({
    mutationFn: (vars: {
      path: string
      category: "publication" | "presentation"
      kind: string
    }) =>
      ProjectsService.postProjectDocumentLabel({
        owner_name: accountName,
        project_name: projectName,
        documentLabelPost: vars,
      }).then((response) => response.data),
    onSuccess: (_, vars) => {
      const section = `${vars.category}s`
      for (const key of ["documents", section])
        queryClient.invalidateQueries({
          queryKey: ["projects", accountName, projectName, key],
        })
      navigate({
        to: `../${section}`,
        search: { path: vars.path } as any,
      } as any)
    },
    onError: (err: AxiosError) => handleError(err, showToast),
  })
  const openEditor = (path: string) =>
    navigate({
      search: (prev) => ({
        ...prev,
        path,
        editor_open: true,
        view_open: undefined,
      }),
    })
  const openViewer = (path: string) =>
    navigate({ search: (prev) => ({ ...prev, path, view_open: true }) })
  const closeViewer = () =>
    navigate({ search: (prev) => ({ ...prev, view_open: undefined }) })
  const closeEditor = () =>
    navigate({
      search: (prev) => ({
        ...prev,
        editor_open: undefined,
        editor_comments: undefined,
      }),
    })
  const setCommentsOpen = (open: boolean) =>
    navigate({
      search: (prev) => ({ ...prev, editor_comments: open || undefined }),
    })
  const setNewOpen = (open: boolean) =>
    navigate({ search: (prev) => ({ ...prev, new_open: open || undefined }) })
  // Publications and presentations are documents with a label, listed too
  // so the page shows everything the project writes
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
  const unlabeled: ListedDoc[] = documentsQuery.data ?? []
  const docs: ListedDoc[] = [
    ...unlabeled,
    ...(publicationsRequest.data ?? []).map((p: Publication) => ({
      path: p.path,
      sourcePath:
        getQuartoSourcePath(p) ??
        getTypstSourcePath(p) ??
        getMystSourcePath(p) ??
        getLatexSourcePath(p) ??
        undefined,
      title: p.title,
      description: p.description,
      label: { category: "publication" as const, kind: p.kind },
      pdfUrl: getPdfUrl(p),
      stageKind: (p.calkit_stage as { kind?: string } | null | undefined)?.kind,
    })),
    ...(presentationsRequest.data ?? []).map((p: Presentation) => ({
      path: p.path,
      title: p.title,
      description: p.description,
      label: { category: "presentation" as const, kind: p.kind },
      pdfUrl: getPdfUrl(p),
    })),
  ]
  const openLabeled = (doc: ListedDoc, edit: boolean) =>
    navigate({
      to: `../${doc.label?.category}s`,
      search: { path: doc.path, editor_open: edit || undefined } as any,
    } as any)
  const editingDoc = editorOpen
    ? unlabeled.find((d) => d.path === selectedPath)
    : undefined
  const viewingDoc = viewOpen
    ? docs.find((d) => d.path === selectedPath)
    : undefined
  const viewingPath = viewingDoc
    ? viewingDoc.sourcePath ?? viewingDoc.path
    : null
  const viewEngine = viewingPath ? getViewEngine(viewingPath) : null
  const editorKind = editingDoc ? getEditorKind(editingDoc.path) : null
  return (
    <Box>
      <Flex align="center" mb={4} gap={2}>
        <Heading size="md">Documents</Heading>
        {canWrite && (
          <Button
            variant="primary"
            height="25px"
            width="9px"
            px={1}
            aria-label="New document"
            onClick={() => setNewOpen(true)}
          >
            <Icon as={FaPlus} fontSize="xs" />
          </Button>
        )}
      </Flex>
      {canWrite && (
        <NewDocument
          isOpen={Boolean(newOpen)}
          onClose={() => setNewOpen(false)}
          onCreated={(doc) =>
            navigate({
              search: (prev) => ({
                ...prev,
                new_open: undefined,
                path: doc.path,
                editor_open: getEditorKind(doc.path) ? true : undefined,
              }),
            })
          }
          accountName={accountName}
          projectName={projectName}
        />
      )}
      {documentsQuery.isPending ? (
        <LoadingSpinner height="300px" />
      ) : docs.length ? (
        <SimpleGrid columns={{ base: 1, sm: 2, lg: 3, xl: 4 }} spacing={4}>
          {docs.map((doc) => (
            <DocRow
              key={doc.path}
              doc={doc}
              canWrite={canWrite}
              isLabeling={
                labelMutation.isPending &&
                labelMutation.variables?.path === doc.path
              }
              onView={
                getViewEngine(doc.sourcePath ?? doc.path) || doc.pdfUrl
                  ? () => openViewer(doc.path)
                  : undefined
              }
              onEdit={() =>
                doc.label ? openLabeled(doc, true) : openEditor(doc.path)
              }
              onOpen={() => openLabeled(doc, false)}
              onLabel={(category, kind) =>
                labelMutation.mutate({ path: doc.path, category, kind })
              }
            />
          ))}
        </SimpleGrid>
      ) : (
        <NoArtifactFound
          icon={FiFileText}
          title="No documents yet"
          hint="Start one in LaTeX, MyST, Quarto, Typst, or Markdown."
        >
          {canWrite && (
            <Button
              mt={3}
              size="sm"
              variant="primary"
              onClick={() => setNewOpen(true)}
            >
              New document
            </Button>
          )}
        </NoArtifactFound>
      )}
      {viewingDoc && viewingPath && viewEngine && (
        <DocumentViewer
          engine={viewEngine}
          isOpen
          onClose={closeViewer}
          ownerName={accountName}
          projectName={projectName}
          docPath={viewingPath}
          title={viewingDoc.title}
          canComment={canWrite}
          onEdit={
            canWrite &&
            (!viewingDoc.label || viewingDoc.label.category === "publication")
              ? () =>
                  viewingDoc.label
                    ? openLabeled(viewingDoc, true)
                    : openEditor(viewingDoc.path)
              : undefined
          }
        />
      )}
      {viewingDoc?.pdfUrl && !viewEngine && (
        <PdfViewer
          doc={{ ...viewingDoc, pdfUrl: viewingDoc.pdfUrl }}
          onClose={closeViewer}
          ownerName={accountName}
          projectName={projectName}
          gitRef={ref}
          onEdit={
            canWrite &&
            viewingDoc.label?.category === "publication" &&
            getEditorKind(viewingDoc.sourcePath ?? viewingDoc.path)
              ? () => openLabeled(viewingDoc, true)
              : undefined
          }
        />
      )}
      {userHasWriteAccess && editingDoc && editorKind === "latex" && (
        <LatexEditor
          isOpen
          onClose={closeEditor}
          ownerName={accountName}
          projectName={projectName}
          texPath={editingDoc.path}
          commentsOpen={Boolean(editorComments)}
          onCommentsOpenChange={setCommentsOpen}
        />
      )}
      {userHasWriteAccess &&
        editingDoc &&
        (editorKind === "quarto" ||
          editorKind === "typst" ||
          editorKind === "myst") && (
          <DocumentEditor
            engine={
              editorKind === "quarto"
                ? quartoEngine
                : editorKind === "typst"
                  ? typstEngine
                  : mystEngine
            }
            isOpen
            onClose={closeEditor}
            ownerName={accountName}
            projectName={projectName}
            docPath={editingDoc.path}
            commentsOpen={Boolean(editorComments)}
            onCommentsOpenChange={setCommentsOpen}
          />
        )}
    </Box>
  )
}
