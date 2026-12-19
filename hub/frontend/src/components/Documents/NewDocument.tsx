/**
 * The modal for starting a document in any format Calkit drafts, optionally
 * as a publication or presentation, from one of the format's templates.
 */
import {
  Button,
  FormControl,
  FormHelperText,
  FormLabel,
  Input,
  Modal,
  ModalBody,
  ModalCloseButton,
  ModalContent,
  ModalFooter,
  ModalHeader,
  ModalOverlay,
  Select,
} from "@chakra-ui/react"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import type { AxiosError } from "axios"
import mixpanel from "mixpanel-browser"
import { useState } from "react"

import type {
  DocumentPost,
  Document as ProjectDocument,
  TemplatePublic,
} from "../../client"
import { MiscService, ProjectsService } from "../../client"
import useCustomToast from "../../hooks/useCustomToast"
import { noAutofill } from "../../lib/autofill"
import {
  type DocCategory,
  PRESENTATION_KINDS,
  PUBLICATION_KINDS,
} from "../../lib/documents"
import { handleError } from "../../lib/errors"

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

// Where a new document goes, in a folder named for its title, as its
// tool names a main file: main.tex as on Overleaf, main.typ as in Typst's
// app, and index for MyST, Quarto, and Markdown, which build to index.html
function getDefaultPath(title: string, format: Format): string {
  const slug = title
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
  if (!slug) return ""
  const name = format === "latex" || format === "typst" ? "main" : "index"
  return `${slug}/${name}.${FORMAT_EXTENSIONS[format]}`
}

interface NewDocumentProps {
  isOpen: boolean
  onClose: () => void
  onCreated: (doc: ProjectDocument) => void
  accountName: string
  projectName: string
  // What it's started as, e.g., from the Presentations view
  defaultCategory?: DocCategory
}

// Whether a template suits a type of document, e.g., Beamer for slides. A
// plain document takes any publication's, and a template not saying is for
// publications.
function suitsKind(template: TemplatePublic, kind: string) {
  const isPresentation = (k: string) => k in PRESENTATION_KINDS
  if (!template.document_kinds) return !isPresentation(kind)
  if (!kind) return template.document_kinds.some((k) => !isPresentation(k))
  return template.document_kinds.includes(kind)
}

export default function NewDocument({
  isOpen,
  onClose,
  onCreated,
  accountName,
  projectName,
  defaultCategory,
}: NewDocumentProps) {
  const defaultKind = defaultCategory === "presentation" ? "slides" : ""
  const queryClient = useQueryClient()
  const showToast = useCustomToast()
  const [title, setTitle] = useState("")
  const [format, setFormat] = useState<Format>("latex")
  const [path, setPath] = useState("")
  const [pathEdited, setPathEdited] = useState(false)
  const [description, setDescription] = useState("")
  // Empty for none, which leaves it a plain document
  const [kind, setKind] = useState(defaultKind)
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
  // Only those for the type selected, e.g., Beamer for slides
  const templates = (
    format === "latex" || format === "typst" ? templatesQuery.data ?? [] : []
  ).filter((t) => suitsKind(t, kind))
  const selectedTemplate = templates.find((t) => t.name === template)
  const reset = () => {
    setTitle("")
    setFormat("latex")
    setPath("")
    setPathEdited(false)
    setDescription("")
    setKind(defaultKind)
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
      mixpanel.track("Created document", {
        project: `${accountName}/${projectName}`,
        format,
        kind: kind || null,
        template: template || null,
      })
      // A type set declares it a publication or presentation
      for (const key of ["documents", "publications", "presentations"])
        queryClient.invalidateQueries({
          queryKey: ["projects", accountName, projectName, key],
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
            <Select
              value={kind}
              onChange={(e) => {
                setKind(e.target.value)
                setTemplate("")
              }}
            >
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
