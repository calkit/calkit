/**
 * Where a document's component, or a file or stage it names, came from,
 * opened over the editor: the stage that makes it and its state, with ways
 * into its code to change it, so the writer can go back to the text after.
 */
import { ExternalLinkIcon } from "@chakra-ui/icons"
import {
  Badge,
  Box,
  Button,
  Code,
  HStack,
  Image,
  Link,
  Modal,
  ModalBody,
  ModalCloseButton,
  ModalContent,
  ModalHeader,
  ModalOverlay,
  Spinner,
  Text,
  useDisclosure,
} from "@chakra-ui/react"
import { useQuery } from "@tanstack/react-query"
import { load as yamlLoad } from "js-yaml"
import { useMemo } from "react"

import { type Figure, ProjectsService } from "../../client"
import useProject from "../../hooks/useProject"
import FigureEditLauncher from "../Figures/FigureEditLauncher"
import FileEditorModal, { isEditableText } from "../Files/FileEditorModal"
import NotebookRunLauncher from "../Notebooks/NotebookRunLauncher"
import StageEditorModal from "../Pipeline/StageEditorModal"

// What a click or hover in the editor named
export interface ComponentTarget {
  path?: string
  stage?: string
}

interface ComponentModalProps {
  isOpen: boolean
  onClose: () => void
  ownerName: string
  projectName: string
  target: ComponentTarget
  // The file as the editor has it, to show an image without fetching it
  bytes?: Uint8Array
  // What the document's provenance says about it, e.g., out of date
  summary?: string
  // After its code or stage was saved, which can change what it shows
  onChanged: () => void
  // Files open in the editor this is over, which are changed there rather
  // than committed separately, and how to show one there
  editorPaths?: string[]
  onOpenInEditor?: (path: string) => void
}

const IMAGE_TYPES: Record<string, string> = {
  png: "image/png",
  jpg: "image/jpeg",
  jpeg: "image/jpeg",
  gif: "image/gif",
  svg: "image/svg+xml",
  webp: "image/webp",
}

type DvcStage = {
  wdir?: string
  deps?: string[] | null
  outs?: (string | Record<string, unknown>)[] | null
}

const ComponentModal = ({
  isOpen,
  onClose,
  ownerName,
  projectName,
  target,
  bytes,
  summary,
  onChanged,
  editorPaths = [],
  onOpenInEditor,
}: ComponentModalProps) => {
  const codeEditor = useDisclosure()
  const stageEditor = useDisclosure()
  // Only writers change the code or stage behind it from here
  const { userHasWriteAccess } = useProject(ownerName, projectName)
  const path = target.path
  const pipelineQuery = useQuery({
    queryKey: ["projects", ownerName, projectName, "pipeline", undefined],
    queryFn: () =>
      ProjectsService.getProjectPipeline({
        owner_name: ownerName,
        project_name: projectName,
      }).then((response) => response.data),
    enabled: isOpen,
    retry: false,
  })
  // The stage named, or the one whose outputs hold the file, and the
  // stages that read it, e.g., the one that runs a script
  const { stageName, usedBy } = useMemo(() => {
    const found = { stageName: target.stage ?? null, usedBy: [] as string[] }
    if (target.stage || !path) return found
    const under = (p: string, folder: string) =>
      p === folder || p.startsWith(`${folder}/`)
    for (const [name, stage] of Object.entries(
      pipelineQuery.data?.dvc_stages ?? {},
    )) {
      const { wdir, deps, outs } = stage as DvcStage
      const prefix = wdir && wdir !== "." ? `${wdir.replace(/\/+$/, "")}/` : ""
      for (const out of outs ?? []) {
        const outPath =
          prefix + (typeof out === "string" ? out : Object.keys(out)[0])
        if (under(path, outPath)) found.stageName = name
      }
      if ((deps ?? []).some((dep) => under(path, prefix + dep))) {
        found.usedBy.push(name)
      }
    }
    return found
  }, [target.stage, path, pipelineQuery.data])
  const stageQuery = useQuery({
    queryKey: ["projects", ownerName, projectName, "stage", stageName],
    queryFn: () =>
      ProjectsService.getProjectPipelineStage({
        owner_name: ownerName,
        project_name: projectName,
        stage_name: stageName!,
      }).then((response) => response.data),
    enabled: isOpen && Boolean(stageName),
    retry: false,
  })
  const stage = useMemo(() => {
    try {
      return (yamlLoad(stageQuery.data?.yaml ?? "") ?? {}) as {
        kind?: string
        wdir?: string
        script_path?: string
        notebook_path?: string
        target_path?: string
      }
    } catch {
      return {}
    }
  }, [stageQuery.data])
  // The code the stage runs, as a project path
  const stageCode =
    stage.script_path ?? stage.notebook_path ?? stage.target_path
  const wdir = stage.wdir && stage.wdir !== "." ? `${stage.wdir}/` : ""
  const codePath = stageCode
    ? wdir + stageCode
    : path && !stageName && isEditableText(path)
      ? path
      : null
  const inEditor =
    !!codePath && !!onOpenInEditor && editorPaths.includes(codePath)
  const status = stageName
    ? pipelineQuery.data?.stage_statuses?.[stageName]?.status
    : undefined
  const imageType = path
    ? IMAGE_TYPES[path.slice(path.lastIndexOf(".") + 1).toLowerCase()]
    : undefined
  // A data URL, not a blob one, which would share the hub's origin, so an
  // SVG's script runs as the hub if the image is opened in a tab
  const imageUrl = useMemo(() => {
    if (!bytes || !imageType) return null
    let bin = ""
    for (let i = 0; i < bytes.length; i += 0x8000) {
      bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000))
    }
    return `data:${imageType};base64,${btoa(bin)}`
  }, [bytes, imageType])
  const base = `/${ownerName}/${projectName}`
  const pageLink = imageType
    ? `${base}/figures?path=${encodeURIComponent(path!)}`
    : path
      ? `${base}/files?path=${encodeURIComponent(path)}`
      : `${base}/pipeline`
  const figure = { path: path ?? "", stage: stageName } as Figure
  return (
    <Modal
      isOpen={isOpen}
      onClose={onClose}
      size="2xl"
      scrollBehavior="inside"
      isCentered
      // Chakra's scroll lock, only on the first modal, cancels wheel events
      // outside it, so editors opened over it couldn't scroll
      blockScrollOnMount={!codeEditor.isOpen && !stageEditor.isOpen}
    >
      <ModalOverlay />
      <ModalContent>
        <ModalHeader fontSize="md">
          <Code fontSize="md">{path ?? stageName}</Code>
        </ModalHeader>
        <ModalCloseButton />
        <ModalBody pb={4}>
          {imageUrl && (
            <Image
              src={imageUrl}
              alt={path}
              maxH="40vh"
              mx="auto"
              mb={3}
              bg="white"
            />
          )}
          {summary && (
            <Text fontSize="sm" mb={2}>
              {summary}
            </Text>
          )}
          {pipelineQuery.isPending || (stageName && stageQuery.isPending) ? (
            <Spinner size="sm" />
          ) : stageName ? (
            <Text fontSize="sm" mb={2}>
              Made by stage <Code>{stageName}</Code>
              {stage.kind ? ` (${stage.kind})` : ""}
              {status && (
                <Badge
                  ml={2}
                  colorScheme={status === "up-to-date" ? "green" : "orange"}
                >
                  {status}
                </Badge>
              )}
              {stageCode && (
                <>
                  , running <Code>{wdir + stageCode}</Code>
                </>
              )}
            </Text>
          ) : usedBy.length ? (
            <Text fontSize="sm" mb={2}>
              Used by stage{usedBy.length > 1 ? "s" : ""}{" "}
              {usedBy.map((name, i) => (
                <span key={name}>
                  {i > 0 && ", "}
                  <Code>{name}</Code>
                </span>
              ))}
            </Text>
          ) : (
            path && (
              <Text fontSize="sm" mb={2} color="gray.500">
                Not made by a stage
              </Text>
            )
          )}
          <HStack spacing={2} mt={3} flexWrap="wrap">
            {inEditor ? (
              <Button
                size="sm"
                variant="primary"
                onClick={() => onOpenInEditor?.(codePath)}
              >
                Show in editor
              </Button>
            ) : (
              userHasWriteAccess &&
              codePath &&
              isEditableText(codePath) && (
                <Button size="sm" variant="primary" onClick={codeEditor.onOpen}>
                  Edit code
                </Button>
              )
            )}
            {codePath?.endsWith(".ipynb") && (
              <Link
                href={`${base}/notebooks?path=${encodeURIComponent(codePath)}`}
                isExternal
                fontSize="sm"
              >
                Notebook <ExternalLinkIcon mx="2px" />
              </Link>
            )}
            {userHasWriteAccess && stageName && (
              <Button size="sm" onClick={stageEditor.onOpen}>
                Edit stage
              </Button>
            )}
            <Link href={pageLink} isExternal fontSize="sm">
              {imageType ? "Figures page" : path ? "Files page" : "Pipeline"}{" "}
              <ExternalLinkIcon mx="2px" />
            </Link>
          </HStack>
          {userHasWriteAccess && codePath?.endsWith(".ipynb") && (
            <Box mt={2}>
              <NotebookRunLauncher
                ownerName={ownerName}
                projectName={projectName}
                path={codePath}
                stage={stageName}
                source="document-editor"
              />
            </Box>
          )}
          {imageType && stageName && (
            <Box mt={2}>
              <FigureEditLauncher
                ownerName={ownerName}
                projectName={projectName}
                figure={figure}
              />
            </Box>
          )}
        </ModalBody>
      </ModalContent>
      {codeEditor.isOpen && codePath && !inEditor && (
        <FileEditorModal
          isOpen={codeEditor.isOpen}
          onClose={() => {
            codeEditor.onClose()
            onChanged()
          }}
          ownerName={ownerName}
          projectName={projectName}
          path={codePath}
        />
      )}
      {stageEditor.isOpen && stageName && (
        <StageEditorModal
          isOpen={stageEditor.isOpen}
          onClose={() => {
            stageEditor.onClose()
            onChanged()
          }}
          ownerName={ownerName}
          projectName={projectName}
          stageName={stageName}
        />
      )}
    </Modal>
  )
}

export default ComponentModal
