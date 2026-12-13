import {
  Alert,
  AlertDescription,
  AlertIcon,
  AlertTitle,
  Badge,
  Box,
  Button,
  Code,
  Flex,
  Heading,
  Icon,
  IconButton,
  Link,
  Menu,
  MenuButton,
  MenuItem,
  MenuList,
  Modal,
  ModalBody,
  ModalCloseButton,
  ModalContent,
  ModalHeader,
  ModalOverlay,
  Spinner,
  Table,
  TableContainer,
  Tbody,
  Td,
  Text,
  Th,
  Thead,
  Tr,
} from "@chakra-ui/react"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import {
  Link as RouterLink,
  createFileRoute,
  useNavigate,
} from "@tanstack/react-router"
import type { AxiosError } from "axios"
import {
  type ReactNode,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react"
import React from "react"
import { Light as SyntaxHighlighter } from "react-syntax-highlighter"
import yaml from "react-syntax-highlighter/dist/esm/languages/hljs/yaml"
import { atomOneDark } from "react-syntax-highlighter/dist/esm/styles/hljs"
import { z } from "zod"

import { FaExclamationTriangle } from "react-icons/fa"
import { MdEdit } from "react-icons/md"
import {
  MachinesService,
  type PipelineRun,
  ProjectsService,
} from "../../../../../client"
import LoadingSpinner from "../../../../../components/Common/LoadingSpinner"

import Mermaid, {
  MAX_READABLE_STAGES,
} from "../../../../../components/Common/Mermaid"
import Tooltip from "../../../../../components/Common/Tooltip"
import PipelineEditorModal from "../../../../../components/Pipeline/PipelineEditorModal"
import StageEditorModal from "../../../../../components/Pipeline/StageEditorModal"
import useAuth from "../../../../../hooks/useAuth"
import useCustomToast from "../../../../../hooks/useCustomToast"
import useProject, {
  isRunGoing,
  PIPELINE_RUNS_SHOWN,
  useProjectEnvironments,
  useProjectPipelineRuns,
} from "../../../../../hooks/useProject"
import { dataOrNull } from "../../../../../lib/api"
import { handleError } from "../../../../../lib/errors"
import {
  extractEnvRefs,
  extractFilePaths,
  findStageLineRange,
} from "../../../../../lib/pipelineYaml"
import {
  foldGeneratedStages,
  getCalkitStageName,
  getGeneratedStageParent,
} from "../../../../../lib/provenance"
import { formatTimestamp } from "../../../../../lib/strings"

SyntaxHighlighter.registerLanguage("yaml", yaml)

function makeRenderer(
  paths: Set<string>,
  filesTo: string,
  envRefs: Set<string>,
  envNames: Set<string>,
  envTo: string,
  highlightRange: [number, number] | null,
  firstHighlightRef: React.RefObject<HTMLSpanElement>,
  linkTo: (to: string, search: Record<string, string>) => void,
) {
  // A plain anchor that navigates through the router on click.
  //
  // Not a router `<Link>`: a generated pipeline file mentions hundreds of
  // paths and environments, and a Link apiece subscribes each one to router
  // state and builds its location on every render, which is most of what
  // makes this page lag. (It is also what fills the console with "Could not
  // find match for from:" while navigating away.) An anchor costs nothing
  // and still leaves the link right-clickable and openable in a new tab.
  function NavSpan({
    to,
    search,
    label,
  }: {
    to: string
    search: Record<string, string>
    label: string
  }) {
    const query = new URLSearchParams(search).toString()
    return (
      <a
        href={query ? `${to}?${query}` : to}
        style={{ textDecoration: "underline" }}
        onClick={(e) => {
          // Leave the modified clicks to the browser so "open in new tab"
          // keeps working.
          if (e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return
          e.preventDefault()
          linkTo(to, search)
        }}
      >
        {label}
      </a>
    )
  }
  return ({
    rows,
    stylesheet,
    useInlineStyles,
  }: {
    rows: unknown[]
    stylesheet: Record<string, React.CSSProperties>
    useInlineStyles: boolean
  }) => {
    function renderNode(node: unknown, key: string): ReactNode {
      const n = node as {
        type?: string
        value?: string
        tagName?: string
        properties?: { className?: string[]; style?: React.CSSProperties }
        children?: unknown[]
      }

      if (n.type === "text") {
        const val = n.value ?? ""
        if (paths.has(val)) {
          return (
            <NavSpan
              key={key}
              to={filesTo}
              search={{ path: val }}
              label={val}
            />
          )
        }
        // Environment reference, possibly composite ("outer:inner"). Link each
        // segment that names a known environment; leave the rest as plain text.
        if (envRefs.has(val)) {
          const segments = val.split(":")
          return (
            <React.Fragment key={key}>
              {segments.map((seg, i) => (
                <React.Fragment key={`${key}-env-${i}`}>
                  {i > 0 ? ":" : null}
                  {envNames.has(seg) ? (
                    <NavSpan to={envTo} search={{ name: seg }} label={seg} />
                  ) : (
                    seg
                  )}
                </React.Fragment>
              ))}
            </React.Fragment>
          )
        }
        return val
      }

      if (n.type === "element" || n.tagName) {
        const children = n.children?.map((child, i) =>
          renderNode(child, `${key}-${i}`),
        )
        let style: React.CSSProperties = {}
        if (useInlineStyles) {
          for (const cls of n.properties?.className ?? []) {
            if (stylesheet[`.${cls}`])
              style = { ...style, ...stylesheet[`.${cls}`] }
            else if (stylesheet[cls]) style = { ...style, ...stylesheet[cls] }
          }
          if (n.properties?.style) style = { ...style, ...n.properties.style }
        }
        return React.createElement(
          n.tagName ?? "span",
          {
            key,
            className: !useInlineStyles
              ? n.properties?.className?.join(" ")
              : undefined,
            style: useInlineStyles
              ? Object.keys(style).length
                ? style
                : undefined
              : undefined,
          },
          ...(children ?? []),
        )
      }

      return null
    }

    return (
      // As wide as its longest line, so a highlight reaches past the fold
      // when scrolled sideways
      <code style={{ display: "inline-block", minWidth: "100%" }}>
        {rows.map((row, i) => {
          const highlighted =
            highlightRange != null &&
            i >= highlightRange[0] &&
            i < highlightRange[1]
          if (highlighted) {
            return (
              <span
                key={i}
                ref={i === highlightRange[0] ? firstHighlightRef : undefined}
                style={{
                  display: "block",
                  backgroundColor: "rgba(255, 213, 0, 0.16)",
                  boxShadow:
                    i === highlightRange[0]
                      ? "inset 3px 0 0 rgba(255, 213, 0, 0.9)"
                      : undefined,
                }}
              >
                {renderNode(row, `r${i}`)}
              </span>
            )
          }
          return (
            <React.Fragment key={i}>{renderNode(row, `r${i}`)}</React.Fragment>
          )
        })}
      </code>
    )
  }
}

// ---------------------------------------------------------------------------
// Linked YAML block
// ---------------------------------------------------------------------------
// Every line here becomes its own element tree, so a generated pipeline file
// -- thousands of lines for a project with a hundred stages -- mounts tens of
// thousands of nodes at once and makes the whole page lag. Past this many
// lines only a window is rendered, with the rest a click away.
const MAX_YAML_LINES = 1500

function LinkedYaml({
  content,
  filesTo,
  envNames,
  envTo,
  highlightStage,
  isFullShown,
  setIsFullShown,
}: {
  content: string
  filesTo: string
  envNames: Set<string>
  envTo: string
  highlightStage?: string
  isFullShown?: boolean
  setIsFullShown?: (shown: boolean) => void
}) {
  const navigate = useNavigate()
  const linkTo = useCallback(
    (to: string, search: Record<string, string>) =>
      navigate({ to, search: search as never }),
    [navigate],
  )
  const lines = useMemo(() => content.split("\n"), [content])
  // The window to render: the stage being looked at if there is one, so a
  // link to a stage still lands on it, and the head of the file otherwise.
  const [shownContent, windowStart] = useMemo(() => {
    if (isFullShown || lines.length <= MAX_YAML_LINES) {
      return [content, 0]
    }
    const stageRange = highlightStage
      ? findStageLineRange(content, highlightStage)
      : null
    let start = 0
    if (stageRange) {
      start = Math.max(
        0,
        Math.min(
          stageRange[0] - Math.floor(MAX_YAML_LINES / 2),
          lines.length - MAX_YAML_LINES,
        ),
      )
    }
    return [lines.slice(start, start + MAX_YAML_LINES).join("\n"), start]
  }, [content, lines, highlightStage, isFullShown])
  const isWindowed = shownContent !== content
  const paths = useMemo(() => extractFilePaths(shownContent), [shownContent])
  const envRefs = useMemo(() => extractEnvRefs(shownContent), [shownContent])
  const highlightRange = useMemo(
    () =>
      highlightStage ? findStageLineRange(shownContent, highlightStage) : null,
    [shownContent, highlightStage],
  )
  const firstHighlightRef = useRef<HTMLSpanElement>(null)
  const renderer = useMemo(
    () =>
      makeRenderer(
        paths,
        filesTo,
        envRefs,
        envNames,
        envTo,
        highlightRange,
        firstHighlightRef,
        linkTo,
      ),
    [paths, filesTo, envRefs, envNames, envTo, highlightRange, linkTo],
  )

  // Up or down to the stage only: scrolling it into view moved the code
  // sideways too, cutting off the start of every line
  useEffect(() => {
    const line = firstHighlightRef.current
    // The highlighter's own pre is what scrolls
    const box = line?.closest("pre")
    if (!highlightRange || !box || !line) return
    const top =
      line.getBoundingClientRect().top -
      box.getBoundingClientRect().top +
      box.scrollTop
    box.scrollTo({ top: top - box.clientHeight / 2, behavior: "smooth" })
  }, [highlightRange])

  return (
    <>
      {isWindowed ? (
        <Flex align="center" gap={2} mb={1} fontSize="xs" color="ui.dim">
          <Icon as={FaExclamationTriangle} color="orange.400" />
          <Text fontSize="xs">
            Showing lines {windowStart + 1}-{windowStart + MAX_YAML_LINES} of{" "}
            {lines.length}.
          </Text>
          {setIsFullShown ? (
            <Button
              size="xs"
              variant="link"
              onClick={() => setIsFullShown(true)}
            >
              Show the whole file
            </Button>
          ) : null}
        </Flex>
      ) : null}
      <Box height="80vh" overflowY="auto" borderRadius="lg">
        <SyntaxHighlighter
          language="yaml"
          style={atomOneDark}
          renderer={renderer}
          useInlineStyles={true}
          customStyle={{
            borderRadius: "var(--chakra-radii-lg)",
            height: "100%",
            margin: 0,
            fontSize: "13px",
          }}
        >
          {shownContent}
        </SyntaxHighlighter>
      </Box>
    </>
  )
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------
const pipelineSearchSchema = z.object({
  ref: z.string().optional(),
  stage: z.string().optional(),
  stage_editor_open: z.boolean().optional(),
  pipeline_editor_open: z.boolean().optional(),
  // Draw the diagram for a pipeline with too many stages to read. A query
  // param so the choice survives a reload and can be linked to.
  show_diagram: z.boolean().optional(),
  // Render every line of a pipeline file too long to show at once.
  show_full_yaml: z.boolean().optional(),
  // The run whose logs are open
  run_logs: z.string().optional(),
  // How many runs are listed, more than the first page once asked for
  runs_shown: z.number().int().positive().optional(),
})

const RUN_STATUS_COLORS: Record<PipelineRun["status"], string> = {
  queued: "gray",
  running: "blue",
  succeeded: "green",
  failed: "red",
  canceled: "gray",
}

const RUN_LOCATIONS: Record<PipelineRun["location"], string> = {
  "github-actions": "GitHub Actions",
}

/** The pipeline's runs, wherever they ran, and a button to start one. */
function PipelineRunsSection({
  ownerName,
  projectName,
  canStart,
}: {
  ownerName: string
  projectName: string
  canStart: boolean
}) {
  const queryClient = useQueryClient()
  const showToast = useCustomToast()
  const { run_logs: logsRunId, runs_shown: shown = PIPELINE_RUNS_SHOWN } =
    Route.useSearch()
  const navigate = useNavigate({ from: Route.fullPath })
  const { runsRequest } = useProjectPipelineRuns(ownerName, projectName, {
    limit: shown,
  })
  const startMutation = useMutation({
    mutationFn: () =>
      ProjectsService.postProjectPipelineRun({
        owner_name: ownerName,
        project_name: projectName,
        pipelineRunPost: { location: "github-actions" },
      }).then((response) => response.data),
    onSuccess: () => {
      showToast(
        "Started",
        "The pipeline is running on GitHub Actions.",
        "success",
      )
      queryClient.invalidateQueries({
        queryKey: ["projects", ownerName, projectName, "pipeline-runs"],
      })
    },
    onError: (err: AxiosError) => {
      handleError(err, showToast)
    },
  })
  const runs = runsRequest.data?.runs ?? []
  const total = runsRequest.data?.total ?? 0
  // Named only when there's more than one to tell apart
  const manyWorkflows = new Set(runs.map((run) => run.github_workflow)).size > 1
  const going = isRunGoing(runs[0])
  const logsRun = runs.find((run) => run.id === logsRunId)
  return (
    <Box mt={4}>
      <Flex align="center" gap={3} mb={2}>
        <Heading size="md">Runs</Heading>
        {canStart && (
          <Tooltip
            label={runsRequest.data?.cannot_start_reason ?? undefined}
            isDisabled={!runsRequest.data?.cannot_start_reason}
          >
            <Button
              size="sm"
              isLoading={startMutation.isPending}
              isDisabled={!runsRequest.data?.can_start || going}
              onClick={() => startMutation.mutate()}
            >
              Run on GitHub Actions
            </Button>
          </Tooltip>
        )}
        {going && <Spinner size="sm" />}
      </Flex>
      {runsRequest.isPending ? (
        <Spinner size="sm" />
      ) : runsRequest.isError ? (
        <Text fontSize="sm" color="ui.danger">
          Failed to load runs. Try refreshing.
        </Text>
      ) : runs.length === 0 ? (
        <Text fontSize="sm" color="ui.dim">
          {runsRequest.data?.github_workflow
            ? "No runs yet."
            : "Not run on GitHub Actions yet. Starting a run adds a " +
              "workflow that only runs when started."}
        </Text>
      ) : (
        <TableContainer>
          <Table size="sm">
            <Thead>
              <Tr>
                <Th>Status</Th>
                <Th>Location</Th>
                <Th>Started</Th>
                <Th>By</Th>
                <Th>Commit</Th>
                <Th />
              </Tr>
            </Thead>
            <Tbody>
              {runs.map((run) => (
                <Tr key={run.id}>
                  <Td>
                    <Badge colorScheme={RUN_STATUS_COLORS[run.status]}>
                      {run.status}
                    </Badge>
                  </Td>
                  <Td>
                    {RUN_LOCATIONS[run.location]}
                    {manyWorkflows && run.github_workflow && (
                      <Text as="span" color="ui.dim">
                        {" "}
                        ({run.github_workflow})
                      </Text>
                    )}
                  </Td>
                  <Td>{formatTimestamp(run.started ?? run.created)}</Td>
                  <Td>{run.started_by ?? ""}</Td>
                  <Td fontFamily="mono">{run.git_rev?.slice(0, 7) ?? ""}</Td>
                  <Td>
                    <Flex gap={3}>
                      <Button
                        size="xs"
                        variant="link"
                        onClick={() =>
                          navigate({
                            search: (prev) => ({ ...prev, run_logs: run.id }),
                          })
                        }
                      >
                        Logs
                      </Button>
                      {run.url && (
                        <Link isExternal variant="blue" href={run.url}>
                          GitHub
                        </Link>
                      )}
                    </Flex>
                  </Td>
                </Tr>
              ))}
            </Tbody>
          </Table>
        </TableContainer>
      )}
      {total > runs.length && (
        <Button
          size="xs"
          variant="link"
          mt={2}
          onClick={() =>
            navigate({
              search: (prev) => ({
                ...prev,
                runs_shown: shown + PIPELINE_RUNS_SHOWN,
              }),
            })
          }
        >
          Show more
        </Button>
      )}
      {logsRunId && (
        <RunLogsModal
          ownerName={ownerName}
          projectName={projectName}
          runId={logsRunId}
          run={logsRun}
          onClose={() =>
            navigate({ search: (prev) => ({ ...prev, run_logs: undefined }) })
          }
        />
      )}
    </Box>
  )
}

/** A run's logs, in parts, kept current while it runs. */
function RunLogsModal({
  ownerName,
  projectName,
  runId,
  run,
  onClose,
}: {
  ownerName: string
  projectName: string
  runId: string
  run?: PipelineRun
  onClose: () => void
}) {
  const logsQuery = useQuery({
    queryKey: ["projects", ownerName, projectName, "pipeline-run-logs", runId],
    queryFn: () =>
      ProjectsService.getProjectPipelineRunLogs({
        owner_name: ownerName,
        project_name: projectName,
        run_id: runId,
      }).then((response) => response.data),
    refetchInterval: (query) => {
      const parts = query.state.data?.parts
      return !parts?.length || parts.some((part) => isRunGoing(part))
        ? 10_000
        : false
    },
  })
  const detail = (logsQuery.error as AxiosError<{ detail?: string }> | null)
    ?.response?.data?.detail
  return (
    <Modal isOpen onClose={onClose} size="6xl" scrollBehavior="inside">
      <ModalOverlay />
      <ModalContent>
        <ModalHeader>
          {run ? `Run on ${RUN_LOCATIONS[run.location]} ` : "Run "}
          {run && (
            <Badge colorScheme={RUN_STATUS_COLORS[run.status]}>
              {run.status}
            </Badge>
          )}
        </ModalHeader>
        <ModalCloseButton />
        <ModalBody pb={6}>
          {logsQuery.isPending ? (
            <Spinner size="sm" />
          ) : logsQuery.isError ? (
            <Text color="ui.danger">
              {typeof detail === "string" ? detail : "Failed to load logs."}
            </Text>
          ) : !logsQuery.data?.parts?.length ? (
            <Text fontSize="sm" color="ui.dim">
              No logs yet.
            </Text>
          ) : (
            logsQuery.data.parts.map((part) => (
              <Box key={part.name} mb={4}>
                <Flex align="center" gap={2} mb={2}>
                  <Heading size="sm">{part.name}</Heading>
                  <Badge colorScheme={RUN_STATUS_COLORS[part.status]}>
                    {part.status}
                  </Badge>
                  {isRunGoing(part) && <Spinner size="xs" />}
                </Flex>
                <Flex wrap="wrap" gap={1} mb={2}>
                  {part.phases?.map((phase) => (
                    <Badge
                      key={phase.name}
                      variant="outline"
                      colorScheme={RUN_STATUS_COLORS[phase.status]}
                      textTransform="none"
                    >
                      {phase.name}
                    </Badge>
                  ))}
                </Flex>
                {part.log ? (
                  <Box
                    as="pre"
                    fontSize="xs"
                    bg="gray.900"
                    color="gray.100"
                    p={3}
                    borderRadius="md"
                    maxH="60vh"
                    overflow="auto"
                    whiteSpace="pre-wrap"
                    // Opens on the end, which is where a failure is, but
                    // only once, so rereading it doesn't jump
                    ref={(el: HTMLElement | null) => {
                      if (el && !el.dataset.scrolled) {
                        el.scrollTop = el.scrollHeight
                        el.dataset.scrolled = "1"
                      }
                    }}
                  >
                    {part.log_truncated ? "[earlier lines left out]\n" : ""}
                    {part.log}
                  </Box>
                ) : (
                  <Text fontSize="sm" color="ui.dim">
                    The log shows up once this part finishes.
                  </Text>
                )}
              </Box>
            ))
          )}
        </ModalBody>
      </ModalContent>
    </Modal>
  )
}

export const Route = createFileRoute(
  "/_layout/$accountName/$projectName/_layout/pipeline",
)({
  component: ProjectPipeline,
  validateSearch: (search) => pipelineSearchSchema.parse(search),
})

function ProjectPipeline() {
  const { accountName, projectName } = Route.useParams()
  const {
    ref,
    stage,
    stage_editor_open,
    pipeline_editor_open,
    show_diagram,
    show_full_yaml,
  } = Route.useSearch()
  const navigate = useNavigate({ from: Route.fullPath })
  const { userHasWriteAccess } = useProject(accountName, projectName)
  const { user } = useAuth()
  // Where the pipeline is running, or how it last ran, on the user's own
  // machines, from their links' check-ins; the same request as the
  // sidebar's and the Workspaces page's
  const workspacesQuery = useQuery({
    queryKey: ["projects", accountName, projectName, "workspaces"],
    queryFn: () =>
      MachinesService.getProjectWorkspaces({
        owner_name: accountName,
        project_name: projectName,
      }).then((r) => r.data),
    enabled: Boolean(user?.can_link_machines),
    retry: false,
    refetchInterval: 30000,
  })
  const runs = (workspacesQuery.data ?? []).filter(
    (ws) => ws.running || ws.last_run,
  )
  const runningStages = foldGeneratedStages(
    runs.flatMap((ws) => (ws.running ? ws.running_stages ?? [] : [])),
  )
  // Machines this can run on: the user's own checkouts, while online
  const runTargets = (workspacesQuery.data ?? []).filter(
    (ws) =>
      ws.kind === "personal" &&
      ws.machine_online &&
      !ws.running &&
      !ws.in_use_by,
  )
  // Runs wait for a click on the Workspaces page, so a link can't start one
  const runOn = (ws: (typeof runTargets)[number]) =>
    navigate({
      to: "/$accountName/$projectName/workspaces",
      params: { accountName, projectName },
      search: { workspace: `${ws.machine_id}:${ws.path}` },
      state: { confirmRun: stage ?? "*" },
    })
  const pipelineQuery = useQuery({
    queryKey: ["projects", accountName, projectName, "pipeline", ref],
    queryFn: () =>
      ProjectsService.getProjectPipeline({
        owner_name: accountName,
        project_name: projectName,
        ref,
      }).then(dataOrNull),
  })
  const { environmentsRequest } = useProjectEnvironments(
    accountName,
    projectName,
    ref,
  )
  const envNames = useMemo(
    () => new Set(environmentsRequest.data?.map((e) => e.name) ?? []),
    [environmentsRequest.data],
  )
  const [isDiagramExpanded, setIsDiagramExpanded] = useState(false)

  const filesTo = `/${accountName}/${projectName}/files`
  const envTo = `/${accountName}/${projectName}/environments`

  // Which diagram nodes are stages (the rest are files), so only those become
  // clickable. The editor only knows calkit.yaml stages, so use those rather
  // than the compiled DVC names, which also cover stages Calkit generates
  // (LaTeX diffs) and hand-written dvc.yaml ones -- clicking either 404s.
  // Matrix stages are drawn as `name@item`; Mermaid maps those back itself.
  const stageNames = useMemo(
    () => new Set(pipelineQuery.data?.ck_stages ?? []),
    [pipelineQuery.data?.ck_stages],
  )
  // A stage calkit.yaml generates, e.g., `name/pdf`, or a matrix item,
  // `name@item`, is found in calkit.yaml and edited as the one it's from
  const stageBase = stage ? getCalkitStageName(stage) : undefined
  const ckStage =
    stage && !stageNames.has(stage) && stageBase && stageNames.has(stageBase)
      ? stageBase
      : stage
  // Editing writes to calkit.yaml, so it's only offered for projects that
  // define their pipeline there, and never while viewing an older revision.
  const canEditStages =
    userHasWriteAccess && !ref && Boolean(pipelineQuery.data?.calkit_yaml)
  // A project with no pipeline at all is the other case worth editing: there
  // is nothing to disturb, and writing one here is how it gets its first.
  // A pipeline written directly in dvc.yaml is not -- editing calkit.yaml
  // would leave the project with two, and the compiled one would win.
  const hasNoPipeline =
    !pipelineQuery.isPending &&
    !pipelineQuery.data?.calkit_yaml &&
    !pipelineQuery.data?.dvc_yaml
  const canEditPipeline =
    canEditStages || (userHasWriteAccess && !ref && hasNoPipeline)
  // What the editor opens on. A project with no pipeline gets the empty
  // shape rather than a blank pane, so it's clear what is being written.
  const pipelineDoc = String(
    pipelineQuery.data?.calkit_yaml ?? "pipeline:\n  stages: {}\n",
  )
  const openStageEditor = useCallback(
    (stageName: string) =>
      navigate({
        search: (prev) => ({
          ...prev,
          stage: stageName,
          stage_editor_open: true,
        }),
      }),
    [navigate],
  )
  // Clicking a stage only points it out; editing is a step after that. The
  // view stays put, since it's already showing what was clicked.
  const [clickedStage, setClickedStage] = useState<string | null>(null)
  const selectStage = useCallback(
    (stageName: string) => {
      setClickedStage(stageName)
      navigate({ search: (prev) => ({ ...prev, stage: stageName }) })
    },
    [navigate],
  )
  const closeStageEditor = () =>
    navigate({ search: (prev) => ({ ...prev, stage_editor_open: undefined }) })
  const openPipelineEditor = () =>
    navigate({ search: (prev) => ({ ...prev, pipeline_editor_open: true }) })
  const closePipelineEditor = () =>
    navigate({
      search: (prev) => ({ ...prev, pipeline_editor_open: undefined }),
    })
  // What the diagram actually draws. The compiled DVC stages are what the
  // graph is built from, so they're what decides whether it's worth drawing;
  // calkit.yaml stages are a subset for projects that define them there.
  // Those compiling made for another, e.g., to detect its inputs, are drawn
  // as it.
  const stageCount = Object.keys(pipelineQuery.data?.dvc_stages ?? {}).filter(
    (name) => !getGeneratedStageParent(name),
  ).length
  // There is nothing to click when the diagram isn't drawn, so the hint that
  // says to click it goes with it.
  const isDiagramDrawn = stageCount <= MAX_READABLE_STAGES || show_diagram
  const setIsFullYamlShown = useCallback(
    (shown: boolean) =>
      navigate({
        search: (prev) => ({ ...prev, show_full_yaml: shown || undefined }),
      }),
    [navigate],
  )
  const setIsDiagramShown = useCallback(
    (shown: boolean) =>
      navigate({
        search: (prev) => ({ ...prev, show_diagram: shown || undefined }),
      }),
    [navigate],
  )

  return (
    <>
      {pipelineQuery.isPending ? (
        <LoadingSpinner height="100vh" />
      ) : (
        <Flex flexDir={isDiagramExpanded ? "column" : "row"} gap={4}>
          {pipelineQuery.data ? (
            <>
              <Box flex={1} minW={0}>
                {pipelineQuery.data.error ? (
                  // DVC couldn't build the graph, so there's no diagram to
                  // draw. Show why, since it's the user's pipeline to fix.
                  <Alert
                    status="warning"
                    borderRadius="md"
                    alignItems="flex-start"
                  >
                    <AlertIcon />
                    <Box>
                      <AlertTitle>This pipeline isn't valid</AlertTitle>
                      <AlertDescription
                        whiteSpace="pre-wrap"
                        fontSize="sm"
                        display="block"
                      >
                        {pipelineQuery.data.error}
                      </AlertDescription>
                    </Box>
                  </Alert>
                ) : (
                  <>
                    {runTargets.length > 0 && !ref && (
                      <Menu>
                        <MenuButton as={Button} size="xs" mb={2}>
                          {stage ? `Run ${stage} on…` : "Run on…"}
                        </MenuButton>
                        <MenuList>
                          {runTargets.map((ws) => (
                            <MenuItem
                              key={`${ws.machine_id}:${ws.path}`}
                              onClick={() => runOn(ws)}
                            >
                              {ws.machine_name}: {ws.path}
                            </MenuItem>
                          ))}
                        </MenuList>
                      </Menu>
                    )}
                    {runs.length > 0 && (
                      <Flex direction="column" gap={1} mb={2} fontSize="sm">
                        {runs.map((ws) => (
                          <Flex
                            key={`${ws.machine_id}:${ws.path}`}
                            align="center"
                            gap={2}
                            wrap="wrap"
                          >
                            {ws.running ? (
                              <Badge colorScheme="blue">Running</Badge>
                            ) : ws.last_run?.status === "failed" ? (
                              <Badge colorScheme="red">Failed</Badge>
                            ) : (
                              <Badge colorScheme="green">Ran</Badge>
                            )}
                            {foldGeneratedStages(
                              ws.running
                                ? ws.running_stages ?? []
                                : ws.last_run?.failed_stages ?? [],
                            ).map((s) => (
                              <Code key={s} fontSize="xs">
                                {s}
                              </Code>
                            ))}
                            <Text>
                              on{" "}
                              <Link
                                as={RouterLink}
                                to={`/${accountName}/${projectName}/workspaces`}
                              >
                                {ws.machine_name}
                              </Link>
                              {ws.running
                                ? ws.running_since
                                  ? ` since ${new Date(ws.running_since).toLocaleString()}`
                                  : ""
                                : ws.last_run?.ended
                                  ? `, ${new Date(ws.last_run.ended).toLocaleString()}`
                                  : ""}
                            </Text>
                          </Flex>
                        ))}
                      </Flex>
                    )}
                    <Mermaid
                      runningStages={runningStages}
                      isDiagramExpanded={isDiagramExpanded}
                      setIsDiagramExpanded={setIsDiagramExpanded}
                      stageCount={stageCount}
                      isOversizedShown={show_diagram}
                      setIsOversizedShown={setIsDiagramShown}
                      zoomToStage={stage}
                      isZoomSkipped={stage === clickedStage}
                      stageNames={stageNames}
                      onStageClick={selectStage}
                    >
                      {String(pipelineQuery.data.mermaid)}
                    </Mermaid>
                    {isDiagramDrawn && stageNames.size > 0 && (
                      <Text mt={1} fontSize="xs" color="ui.dim">
                        Click a stage to find it in calkit.yaml.
                      </Text>
                    )}
                  </>
                )}
                {!ref && user && (
                  <PipelineRunsSection
                    ownerName={accountName}
                    projectName={projectName}
                    canStart={userHasWriteAccess}
                  />
                )}
              </Box>
              <Box flex={1} minW={0}>
                {pipelineQuery.data.calkit_yaml ? (
                  <>
                    <Flex align="center" my={2}>
                      <Heading size="md">calkit.yaml</Heading>
                      {canEditPipeline && (
                        <IconButton
                          aria-label="Edit pipeline"
                          title="Edit the pipeline"
                          height="25px"
                          width="28px"
                          ml={1.5}
                          icon={<MdEdit />}
                          size="xs"
                          onClick={openPipelineEditor}
                        />
                      )}
                      {ckStage && canEditStages && stageNames.has(ckStage) && (
                        <Button
                          size="xs"
                          ml="auto"
                          leftIcon={<MdEdit />}
                          onClick={() => openStageEditor(ckStage)}
                        >
                          Edit {ckStage}
                        </Button>
                      )}
                    </Flex>
                    <LinkedYaml
                      content={String(pipelineQuery.data.calkit_yaml)}
                      filesTo={filesTo}
                      envNames={envNames}
                      envTo={envTo}
                      highlightStage={ckStage}
                      isFullShown={show_full_yaml}
                      setIsFullShown={setIsFullYamlShown}
                    />
                  </>
                ) : (
                  <>
                    <Heading size="md" my={2}>
                      dvc.yaml
                    </Heading>
                    <LinkedYaml
                      content={String(pipelineQuery.data.dvc_yaml)}
                      filesTo={filesTo}
                      envNames={envNames}
                      envTo={envTo}
                      highlightStage={stage}
                      isFullShown={show_full_yaml}
                      setIsFullShown={setIsFullYamlShown}
                    />
                  </>
                )}
              </Box>
            </>
          ) : (
            <Alert mt={2} status="warning" borderRadius="xl">
              <AlertIcon />
              <Box>
                <Text>
                  A pipeline has not yet been defined for this project. See the{" "}
                  <Link
                    isExternal
                    variant="blue"
                    href="https://docs.calkit.org/pipeline/"
                  >
                    pipeline documentation
                  </Link>
                  .
                </Text>
                {canEditPipeline && (
                  <Button size="sm" mt={3} onClick={openPipelineEditor}>
                    Define a pipeline
                  </Button>
                )}
              </Box>
            </Alert>
          )}
        </Flex>
      )}
      {pipeline_editor_open && canEditPipeline && (
        <PipelineEditorModal
          isOpen={Boolean(pipeline_editor_open)}
          onClose={closePipelineEditor}
          ownerName={accountName}
          projectName={projectName}
          content={pipelineDoc}
        />
      )}
      {stage_editor_open && ckStage && canEditStages && (
        <StageEditorModal
          isOpen={Boolean(stage_editor_open)}
          onClose={closeStageEditor}
          ownerName={accountName}
          projectName={projectName}
          stageName={ckStage}
        />
      )}
    </>
  )
}
