import { ExternalLinkIcon } from "@chakra-ui/icons"
import { Button, HStack, Link, useDisclosure } from "@chakra-ui/react"
import { useQuery } from "@tanstack/react-query"
import { Link as RouterLink } from "@tanstack/react-router"
import mixpanel from "mixpanel-browser"
import { useEffect } from "react"

import { ProjectsService } from "../../client"
import useOnboardingFlags from "../../hooks/useOnboarding"
import useProject, { useProjectQuestions } from "../../hooks/useProject"
import { DISMISSED, buildProjectSteps } from "../../lib/onboarding"
import NewDataset from "../Datasets/NewDataset"
import FigureEditor from "../Figures/FigureEditor"
import { getCloneCommands } from "../Projects/CloneProject"
import CreateQuestion from "../Projects/CreateQuestion"
import ImportOverleaf from "../Publications/ImportOverleaf"
import NewPublication from "../Publications/NewPublication"
import ImportFromZoteroModal from "../References/ImportFromZoteroModal"
import NewReferencesCollection from "../References/NewReferencesCollection"
import ChecklistCard from "./ChecklistCard"
import CommandBlock from "./CommandBlock"

const PIPELINE_DOCS_URL = "https://docs.calkit.org/pipeline/"

interface ProjectChecklistProps {
  accountName: string
  projectName: string
  projectId: string
  /** Told once the card knows what it will show, including nothing. */
  onSettledChange?: (settled: boolean) => void
}

/**
 * "What's left to do here", on the project home page.
 *
 * Shown only to people who can act on it. Every item is checked against the
 * project itself, so a project that was set up entirely from the CLI opens
 * with the list already done.
 */
const ProjectChecklist = ({
  accountName,
  projectName,
  projectId,
  onSettledChange,
}: ProjectChecklistProps) => {
  const { projectFlags, setFlag, flagsLoading } = useOnboardingFlags(projectId)
  const { questionsRequest } = useProjectQuestions(accountName, projectName)
  const { projectRequest } = useProject(accountName, projectName)
  const [cloneCommand, cdCommand] = projectRequest.data
    ? getCloneCommands(projectRequest.data)
    : [`calkit clone ${accountName}/${projectName}`, `cd ${projectName}`]
  const isDismissed = projectFlags.includes(DISMISSED)
  // A dismissed checklist renders nothing at all, and until the flags land
  // we don't know which it is. Both queries below read the whole repo --
  // checking a project's reproducibility and working out its pipeline are
  // seconds of work on a large one -- so they wait until we know they'll be
  // looked at. Without this the project page pays for them on every visit
  // to build a card that is then thrown away.
  const isNeeded = !flagsLoading && !isDismissed
  const reproCheckQuery = useQuery({
    enabled: isNeeded,
    queryKey: ["projects", accountName, projectName, "repro-check"],
    queryFn: () =>
      ProjectsService.getProjectReproCheck({
        owner_name: accountName,
        project_name: projectName,
      }).then((response) => response.data),
    retry: false,
    refetchOnWindowFocus: false,
  })
  const referencesQuery = useQuery({
    enabled: isNeeded,
    queryKey: ["projects", accountName, projectName, "references", undefined],
    queryFn: () =>
      ProjectsService.getProjectReferences({
        owner_name: accountName,
        project_name: projectName,
      }).then((response) => response.data),
    retry: false,
    refetchOnWindowFocus: false,
  })
  const pipelineQuery = useQuery({
    enabled: isNeeded,
    queryKey: ["projects", accountName, projectName, "pipeline", undefined],
    queryFn: () =>
      ProjectsService.getProjectPipeline({
        owner_name: accountName,
        project_name: projectName,
      }).then((response) => response.data),
    retry: false,
    refetchOnWindowFocus: false,
  })
  const newQuestionModal = useDisclosure()
  const newDatasetModal = useDisclosure()
  const enterDataModal = useDisclosure()
  const editorModal = useDisclosure()
  const newRefsModal = useDisclosure()
  const zoteroImportModal = useDisclosure()
  const newPubTemplateModal = useDisclosure()
  const overleafImportModal = useDisclosure()
  const steps = buildProjectSteps({
    questionCount: questionsRequest.data?.length ?? 0,
    // Entries, not collections: a collection someone made and never filled
    // hasn't added a reference to anything.
    referenceCount: (referencesQuery.data ?? []).reduce(
      (total, collection) => total + (collection.entries?.length ?? 0),
      0,
    ),
    reproCheck: reproCheckQuery.data,
    stageStatuses: pipelineQuery.data?.stage_statuses as Record<
      string,
      { status?: string | null }
    >,
    flags: projectFlags,
  })
  const signalsPending =
    reproCheckQuery.isPending ||
    questionsRequest.isPending ||
    pipelineQuery.isPending ||
    referencesQuery.isPending
  const settled =
    !flagsLoading && (isDismissed || reproCheckQuery.isError || !signalsPending)
  useEffect(() => {
    onSettledChange?.(settled)
  }, [settled, onSettledChange])
  // Waiting on the repo read would flash a list of unchecked boxes at
  // someone whose project is already in good shape, which is the worst
  // first impression this card can make. A read that failed outright says
  // nothing about the project either, so that's no reason to show one.
  // The flags say whether this list was dismissed, so they have to land
  // before anything renders for the same reason.
  if (flagsLoading || isDismissed) {
    return null
  }
  if (reproCheckQuery.isError) {
    return null
  }
  // Every signal, not just the repo read: these three land at different
  // times, and each one arriving ticks off its own step under the reader,
  // collapsing a row and swapping its mark as it goes. Rendering once they
  // have all settled shows the list in the state it is actually in.
  if (signalsPending) {
    return null
  }
  const actions: Record<string, React.ReactNode> = {
    question: (
      <>
        <Button size="xs" variant="primary" onClick={newQuestionModal.onOpen}>
          Add a question
        </Button>
        <CreateQuestion
          isOpen={newQuestionModal.isOpen}
          onClose={newQuestionModal.onClose}
        />
      </>
    ),
    dataset: (
      <>
        <HStack spacing={3}>
          <Button size="xs" variant="primary" onClick={enterDataModal.onOpen}>
            Type it in
          </Button>
          <Button size="xs" onClick={newDatasetModal.onOpen}>
            Upload or import
          </Button>
        </HStack>
        {/* Two instances rather than one with a changing default, so each
            opens on the source its button named. */}
        <NewDataset
          isOpen={enterDataModal.isOpen}
          onClose={enterDataModal.onClose}
          defaultSource="enter"
        />
        <NewDataset
          isOpen={newDatasetModal.isOpen}
          onClose={newDatasetModal.onClose}
        />
      </>
    ),
    figure: (
      <>
        <HStack spacing={3}>
          <Button
            size="xs"
            variant="primary"
            onClick={() => {
              mixpanel.track("Opened figure editor", { source: "checklist" })
              editorModal.onOpen()
            }}
          >
            New figure from data
          </Button>
          <Button
            size="xs"
            as={RouterLink}
            to={`/${accountName}/${projectName}/pipeline`}
          >
            Open the pipeline
          </Button>
          <Link
            fontSize="xs"
            variant="blue"
            href={PIPELINE_DOCS_URL}
            isExternal
          >
            Writing a stage <ExternalLinkIcon mb={0.5} />
          </Link>
        </HStack>
        {editorModal.isOpen ? (
          <FigureEditor
            isOpen={editorModal.isOpen}
            onClose={editorModal.onClose}
            ownerName={accountName}
            projectName={projectName}
          />
        ) : null}
      </>
    ),
    run: (
      <>
        <CommandBlock
          label="Install the CLI (macOS, Linux, or Git Bash)"
          command="curl -LsSf install.calkit.org | sh"
        />
        <CommandBlock label="Clone the project" command={cloneCommand} />
        <CommandBlock
          label="Run it and push the results"
          command={`${cdCommand} && calkit run -m "Run pipeline"`}
        />
      </>
    ),
    references: (
      <>
        <HStack spacing={3}>
          <Button size="xs" variant="primary" onClick={newRefsModal.onOpen}>
            Add a new reference collection
          </Button>
          <Button size="xs" onClick={zoteroImportModal.onOpen}>
            Import from Zotero
          </Button>
        </HStack>
        <NewReferencesCollection
          isOpen={newRefsModal.isOpen}
          onClose={newRefsModal.onClose}
          ownerName={accountName}
          projectName={projectName}
        />
        <ImportFromZoteroModal
          isOpen={zoteroImportModal.isOpen}
          onClose={zoteroImportModal.onClose}
          ownerName={accountName}
          projectName={projectName}
        />
      </>
    ),
    publication: (
      <>
        <HStack spacing={3}>
          <Button
            size="xs"
            variant="primary"
            onClick={overleafImportModal.onOpen}
          >
            Link an Overleaf paper
          </Button>
          <Button size="xs" onClick={newPubTemplateModal.onOpen}>
            Start from a template
          </Button>
        </HStack>
        <NewPublication
          isOpen={newPubTemplateModal.isOpen}
          onClose={newPubTemplateModal.onClose}
          variant="template"
        />
        <ImportOverleaf
          isOpen={overleafImportModal.isOpen}
          onClose={overleafImportModal.onClose}
        />
      </>
    ),
  }
  return (
    <ChecklistCard
      title="Project setup"
      steps={steps}
      actions={actions}
      onMarkDone={setFlag}
      dismissed={projectFlags.includes(DISMISSED)}
      onDismissedChange={(dismissed) => setFlag(DISMISSED, dismissed)}
    />
  )
}

export default ProjectChecklist
