/**
 * The project's documents not yet labeled publications or presentations,
 * where new ones are started, edited, and labeled.
 */
import {
  Box,
  Button,
  Code,
  Flex,
  FormControl,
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
  Text,
  VStack,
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
  Document as ProjectDocument,
  Presentation,
  Publication,
} from "../../../../../client"
import { ProjectsService } from "../../../../../client"
import LoadingSpinner from "../../../../../components/Common/LoadingSpinner"
import NoArtifactFound from "../../../../../components/Common/NoArtifactFound"
import DocumentEditor from "../../../../../components/Publications/DocumentEditor"
import LatexEditor from "../../../../../components/Publications/LatexEditor"
import useProject from "../../../../../hooks/useProject"
import useCustomToast from "../../../../../hooks/useCustomToast"
import { noAutofill } from "../../../../../lib/autofill"
import { handleError } from "../../../../../lib/errors"
import { mystEngine } from "../../../../../lib/mystProject"
import { quartoEngine } from "../../../../../lib/quartoProject"

const docSearchSchema = z.object({
  path: z.string().optional(),
  editor_open: z.boolean().optional(),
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

type Format = "latex" | "myst" | "quarto" | "markdown"

const FORMAT_LABELS: Record<Format, string> = {
  latex: "LaTeX",
  myst: "MyST",
  quarto: "Quarto",
  markdown: "Markdown",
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
function getEditorKind(path: string): "latex" | "quarto" | "myst" | null {
  if (/\.tex$/i.test(path)) return "latex"
  if (/\.qmd$/i.test(path)) return "quarto"
  if (/\.(md|markdown)$/i.test(path)) return "myst"
  return null
}

// Where a new document goes, from its title, e.g., my-paper/main.tex
function getDefaultPath(title: string, format: Format): string {
  const slug = title
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
  if (!slug) return ""
  if (format === "latex") return `${slug}/main.tex`
  return `${slug}/${slug}.${format === "quarto" ? "qmd" : "md"}`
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
  const reset = () => {
    setTitle("")
    setFormat("latex")
    setPath("")
    setPathEdited(false)
    setDescription("")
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
    if (!pathEdited) {
      setPath(getDefaultPath(title, next))
      return
    }
    // Keep an edited path, with the new format's extension
    const ext = next === "latex" ? "tex" : next === "quarto" ? "qmd" : "md"
    setPath((prev) => `${prev.replace(/\.[^/.]*$/, "")}.${ext}`)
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

interface DocRowProps {
  doc: ProjectDocument
  canWrite: boolean
  isLabeling: boolean
  onEdit: () => void
  onLabel: (category: "publication" | "presentation", kind: string) => void
}

function DocRow({ doc, canWrite, isLabeling, onEdit, onLabel }: DocRowProps) {
  const bg = useColorModeValue("ui.secondary", "ui.darkSlate")
  const editorKind = getEditorKind(doc.path)
  return (
    <Flex bg={bg} borderRadius="lg" p={3} align="center" gap={3}>
      <Icon as={FiFileText} flexShrink={0} />
      <Box flex={1} minW={0}>
        <Text fontWeight="semibold" fontSize="sm" noOfLines={1}>
          {doc.title}
        </Text>
        <Code fontSize="xs">{doc.path}</Code>
        {doc.description && (
          <Text fontSize="sm" color="gray.500" noOfLines={2} mt={1}>
            {doc.description}
          </Text>
        )}
      </Box>
      {canWrite && (
        <HStack spacing={2} flexShrink={0}>
          {editorKind && (
            <Button size="sm" leftIcon={<MdEdit />} onClick={onEdit}>
              Edit
            </Button>
          )}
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
        </HStack>
      )}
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
    navigate({ search: (prev) => ({ ...prev, path, editor_open: true }) })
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
  const docs = documentsQuery.data ?? []
  const editingDoc = editorOpen
    ? docs.find((d) => d.path === selectedPath)
    : undefined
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
        <VStack align="stretch" spacing={2}>
          {docs.map((doc) => (
            <DocRow
              key={doc.path}
              doc={doc}
              canWrite={canWrite}
              isLabeling={
                labelMutation.isPending &&
                labelMutation.variables?.path === doc.path
              }
              onEdit={() => openEditor(doc.path)}
              onLabel={(category, kind) =>
                labelMutation.mutate({ path: doc.path, category, kind })
              }
            />
          ))}
        </VStack>
      ) : (
        <NoArtifactFound
          icon={FiFileText}
          title="No documents yet"
          hint="Start one in LaTeX, MyST, Quarto, or Markdown."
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
        (editorKind === "quarto" || editorKind === "myst") && (
          <DocumentEditor
            engine={editorKind === "quarto" ? quartoEngine : mystEngine}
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
