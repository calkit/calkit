/**
 * Requests for the signed-in user across projects, e.g., a PI's reviews to
 * do, soonest due first, to accept, decline, open, or mark done.
 */
import {
  Badge,
  Box,
  Button,
  ButtonGroup,
  Container,
  Heading,
  Link,
  Skeleton,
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
import { createFileRoute, redirect, useNavigate } from "@tanstack/react-router"
import type { AxiosError } from "axios"
import { type CollabRequestPublic, ProjectsService } from "../../client"
import { isLoggedIn } from "../../hooks/useAuth"
import useCustomToast from "../../hooks/useCustomToast"
import { handleError } from "../../lib/errors"

export const Route = createFileRoute("/_layout/requests")({
  component: Requests,
  beforeLoad: () => {
    if (!isLoggedIn()) throw redirect({ to: "/login" })
  },
})

const ASKS: Record<string, string> = {
  comment: "Comment on",
  suggest: "Suggest changes to",
  edit: "Edit",
}

function Requests() {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const showToast = useCustomToast()
  const requestsQuery = useQuery({
    queryKey: ["user", "collab-requests"],
    queryFn: () =>
      ProjectsService.getUserCollabRequests().then((response) => response.data),
  })
  const statusMutation = useMutation({
    mutationFn: (vars: {
      request: CollabRequestPublic
      status: "accepted" | "declined" | "completed"
    }) =>
      ProjectsService.patchProjectCollabRequest({
        owner_name: vars.request.owner_name,
        project_name: vars.request.project_name,
        request_id: vars.request.id,
        collabRequestPatch: { status: vars.status },
      }).then((response) => response.data),
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: ["user", "collab-requests"] }),
    onError: (e) => handleError(e as AxiosError, showToast),
  })
  // Accepted first, which grants what it asks, e.g., reading the project
  const open = async (r: CollabRequestPublic) => {
    if (r.status === "pending") {
      try {
        await statusMutation.mutateAsync({ request: r, status: "accepted" })
      } catch {
        return
      }
    }
    navigate({
      to: "/$accountName/$projectName/documents",
      params: { accountName: r.owner_name, projectName: r.project_name },
      search: {
        path: r.target_path ?? undefined,
        editor_open: Boolean(r.target_path) || undefined,
        request_id: r.id,
      },
    })
  }
  const requests = requestsQuery.data ?? []
  return (
    <Container maxW="full" py={6}>
      <Heading size="md" mb={1}>
        Requests for you
      </Heading>
      <Text fontSize="sm" color="ui.dim" mb={4}>
        Soonest due first
      </Text>
      {requestsQuery.isPending ? (
        <Skeleton height="120px" />
      ) : requests.length === 0 ? (
        <Text color="ui.dim">Nothing to do</Text>
      ) : (
        <TableContainer>
          <Table size="sm">
            <Thead>
              <Tr>
                <Th>Project</Th>
                <Th>What</Th>
                <Th>From</Th>
                <Th>Due</Th>
                <Th>Status</Th>
                <Th />
              </Tr>
            </Thead>
            <Tbody>
              {requests.map((r) => {
                const overdue = Boolean(r.due && new Date(r.due) < new Date())
                return (
                  <Tr key={r.id}>
                    <Td>
                      <Link
                        onClick={() =>
                          navigate({
                            to: "/$accountName/$projectName",
                            params: {
                              accountName: r.owner_name,
                              projectName: r.project_name,
                            },
                          })
                        }
                      >
                        {r.owner_name}/{r.project_name}
                      </Link>
                    </Td>
                    <Td maxW="360px" isTruncated title={r.message ?? undefined}>
                      {r.title ||
                        `${ASKS[r.action] ?? r.action} ${
                          r.target_path ?? "project"
                        }`}
                    </Td>
                    <Td>{r.created_by}</Td>
                    <Td color={overdue ? "red.500" : undefined}>
                      {r.due ? new Date(r.due).toLocaleDateString() : ""}
                      {overdue ? " (overdue)" : ""}
                    </Td>
                    <Td>
                      <Badge
                        colorScheme={r.status === "accepted" ? "blue" : "gray"}
                      >
                        {r.status === "accepted" ? "In progress" : "Pending"}
                      </Badge>
                    </Td>
                    <Td>
                      <ButtonGroup size="xs" variant="outline">
                        <Button variant="primary" onClick={() => void open(r)}>
                          Open
                        </Button>
                        {r.status === "pending" && (
                          <Button
                            onClick={() =>
                              statusMutation.mutate({
                                request: r,
                                status: "accepted",
                              })
                            }
                          >
                            Accept
                          </Button>
                        )}
                        <Button
                          onClick={() =>
                            statusMutation.mutate({
                              request: r,
                              status: "completed",
                            })
                          }
                        >
                          Done
                        </Button>
                        <Button
                          onClick={() =>
                            statusMutation.mutate({
                              request: r,
                              status: "declined",
                            })
                          }
                        >
                          Decline
                        </Button>
                      </ButtonGroup>
                    </Td>
                  </Tr>
                )
              })}
            </Tbody>
          </Table>
        </TableContainer>
      )}
      <Box h={4} />
    </Container>
  )
}
