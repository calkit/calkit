/** The admin page's list of what the hub's worker is running and ran. */
import {
  Badge,
  Box,
  Button,
  Flex,
  Heading,
  Link,
  SkeletonText,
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
import { Link as RouterLink } from "@tanstack/react-router"

import { MiscService } from "../../client"
import useCustomToast from "../../hooks/useCustomToast"
import { handleError } from "../../lib/errors"

const KIND_LABELS = {
  warm: "Refresh project",
  "storage-transfer": "Transfer storage",
  other: "Other",
}

const STATUS_SCHEMES = {
  running: "blue",
  queued: "gray",
  failed: "red",
  finished: "green",
}

// Grafana is served next to the API, e.g., at grafana.calkit.io
const LOGS_URL = `${String(import.meta.env.VITE_API_URL).replace(
  "//api.",
  "//grafana.",
)}/d/warm-queue`

const formatDuration = (started: string, ended?: string | null) => {
  const seconds = Math.max(
    0,
    Math.round(
      ((ended ? Date.parse(ended) : Date.now()) - Date.parse(started)) / 1000,
    ),
  )
  return seconds < 60
    ? `${seconds} s`
    : `${Math.floor(seconds / 60)} min ${seconds % 60} s`
}

const BackgroundJobsTable = () => {
  const queryClient = useQueryClient()
  const showToast = useCustomToast()
  const jobsQuery = useQuery({
    queryKey: ["background-jobs"],
    queryFn: () =>
      MiscService.getBackgroundJobs().then((response) => response.data),
    refetchInterval: 10_000,
  })
  const runMutation = useMutation({
    mutationFn: (project: string) =>
      MiscService.postBackgroundJob({ backgroundJobPost: { project } }),
    onError: (err: any) => handleError(err, showToast),
    onSettled: () =>
      queryClient.invalidateQueries({ queryKey: ["background-jobs"] }),
  })
  const data = jobsQuery.data
  return (
    <Box mt={12}>
      <Flex align="center" gap={3} mb={2} minH="40px">
        <Heading size="lg" lineHeight="1">
          Background jobs
        </Heading>
        {data?.n_workers === 0 ? (
          <Badge colorScheme="red">No worker running</Badge>
        ) : null}
        <Link href={LOGS_URL} isExternal fontSize="sm">
          Logs
        </Link>
      </Flex>
      {data ? (
        <Text fontSize="sm" color="ui.dim" mb={4}>
          Last push from GitHub:{" "}
          {data.last_github_push
            ? new Date(data.last_github_push).toLocaleString()
            : "none in 30 days"}
        </Text>
      ) : null}
      {jobsQuery.isPending ? (
        <SkeletonText noOfLines={3} />
      ) : jobsQuery.isError ? (
        <Text color="ui.dim">Failed to load jobs</Text>
      ) : !data?.jobs.length ? (
        <Text color="ui.dim">No jobs</Text>
      ) : (
        <TableContainer maxH="480px" overflowY="auto">
          <Table size="sm">
            <Thead>
              <Tr>
                <Th>Job</Th>
                <Th>Project</Th>
                <Th>Status</Th>
                <Th>Queued</Th>
                <Th>Took</Th>
                <Th>Actions</Th>
              </Tr>
            </Thead>
            <Tbody>
              {data.jobs.map((job) => {
                const project = job.project
                const [accountName, projectName] = project?.split("/") ?? []
                return (
                  <Tr key={job.id}>
                    <Td>{KIND_LABELS[job.kind]}</Td>
                    <Td>
                      {project ? (
                        <Link
                          as={RouterLink}
                          to="/$accountName/$projectName"
                          params={{ accountName, projectName } as any}
                        >
                          {project}
                        </Link>
                      ) : (
                        "—"
                      )}
                    </Td>
                    <Td whiteSpace="normal" maxW="360px">
                      <Badge colorScheme={STATUS_SCHEMES[job.status]}>
                        {job.status}
                      </Badge>
                      {job.error ? (
                        <Text fontSize="xs" color="ui.dim">
                          {job.error}
                        </Text>
                      ) : null}
                    </Td>
                    <Td fontSize="xs" color="ui.dim">
                      {job.queued ? new Date(job.queued).toLocaleString() : "—"}
                    </Td>
                    <Td fontSize="xs" color="ui.dim">
                      {job.started
                        ? formatDuration(job.started, job.ended)
                        : "—"}
                    </Td>
                    <Td>
                      {project &&
                      (job.status === "failed" || job.status === "finished") ? (
                        <Button
                          size="xs"
                          isLoading={
                            runMutation.isPending &&
                            runMutation.variables === project
                          }
                          onClick={() => runMutation.mutate(project)}
                        >
                          Run again
                        </Button>
                      ) : null}
                    </Td>
                  </Tr>
                )
              })}
            </Tbody>
          </Table>
        </TableContainer>
      )}
    </Box>
  )
}

export default BackgroundJobsTable
