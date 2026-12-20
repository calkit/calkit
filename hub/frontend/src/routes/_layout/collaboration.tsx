/**
 * Collaboration across projects for the signed-in user: requests for them,
 * e.g., a PI's reviews to do, soonest due first, to accept, decline, open,
 * or mark done, and requests they sent.
 */
import {
  Badge,
  Box,
  Button,
  ButtonGroup,
  Container,
  Flex,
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
import { z } from "zod"
import { type CollabRequestPublic, ProjectsService } from "../../client"
import { isLoggedIn } from "../../hooks/useAuth"
import useCustomToast from "../../hooks/useCustomToast"
import { handleError } from "../../lib/errors"
import { pageWidthNoSidebar } from "../../lib/layout"

const searchSchema = z.object({
  // Requests the user sent, rather than those for them
  sent: z.boolean().optional(),
  // Done, rather than still to do
  done: z.boolean().optional(),
})

export const Route = createFileRoute("/_layout/collaboration")({
  component: Collaboration,
  validateSearch: (search) => searchSchema.parse(search),
  beforeLoad: () => {
    if (!isLoggedIn()) throw redirect({ to: "/login" })
  },
})

const ASKS: Record<string, string> = {
  view: "View",
  comment: "Comment on",
  suggest: "Suggest changes to",
  edit: "Edit",
}

const STATUS_COLORS: Record<CollabRequestPublic["status"], string> = {
  pending: "yellow",
  accepted: "blue",
  completed: "green",
  cancelled: "gray",
  declined: "gray",
}

function Collaboration() {
  const { sent, done } = Route.useSearch()
  const navigate = useNavigate({ from: Route.fullPath })
  const queryClient = useQueryClient()
  const showToast = useCustomToast()
  const requestsQuery = useQuery({
    // Shared with the header's count of pending ones
    queryKey: [
      "user",
      "collab-requests",
      { sent: Boolean(sent), done: Boolean(done) },
    ],
    queryFn: () =>
      ProjectsService.getUserCollabRequests({
        sent: Boolean(sent),
        status: done ? "done" : "active",
      }).then((response) => response.data),
  })
  const statusMutation = useMutation({
    mutationFn: (vars: {
      request: CollabRequestPublic
      status: CollabRequestPublic["status"]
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
  // Accepted first, which grants what it asks, e.g., reading the project;
  // comments are made in the viewer, changes in the editor, and an
  // invitation opens the project
  const open = async (r: CollabRequestPublic) => {
    if (r.status === "pending") {
      try {
        await statusMutation.mutateAsync({ request: r, status: "accepted" })
      } catch {
        return
      }
    }
    const params = { accountName: r.owner_name, projectName: r.project_name }
    if (r.target_kind === "project" && !r.target_path) {
      if (r.action === "view" || r.action === "edit") {
        navigate({ to: "/$accountName/$projectName", params })
        return
      }
    }
    navigate({
      to: "/$accountName/$projectName/documents",
      params,
      search: {
        path: r.target_path ?? undefined,
        editor_open:
          (Boolean(r.target_path) &&
            (r.action === "suggest" || r.action === "edit")) ||
          undefined,
        request_id: r.id,
      },
    })
  }
  const setStatus = (
    request: CollabRequestPublic,
    status: CollabRequestPublic["status"],
  ) => statusMutation.mutate({ request, status })
  const requests = requestsQuery.data ?? []
  const getRecipient = (r: CollabRequestPublic) =>
    r.is_open
      ? "Open"
      : r.recipient_name ||
        r.recipient_account_name ||
        r.recipient_email ||
        "Anyone with link"
  return (
    <Container maxW={pageWidthNoSidebar} pb={12}>
      <Heading
        size="lg"
        textAlign={{ base: "center", md: "left" }}
        pt={12}
        mb={4}
      >
        Collaboration
      </Heading>
      <Flex gap={3} mb={4} wrap="wrap">
        <ButtonGroup size="sm" isAttached variant="outline">
          <Button
            isActive={!sent}
            onClick={() =>
              navigate({ search: (prev) => ({ ...prev, sent: undefined }) })
            }
          >
            For you
          </Button>
          <Button
            isActive={Boolean(sent)}
            onClick={() =>
              navigate({ search: (prev) => ({ ...prev, sent: true }) })
            }
          >
            Sent
          </Button>
        </ButtonGroup>
        <ButtonGroup size="sm" isAttached variant="outline">
          <Button
            isActive={!done}
            onClick={() =>
              navigate({ search: (prev) => ({ ...prev, done: undefined }) })
            }
          >
            Active
          </Button>
          <Button
            isActive={Boolean(done)}
            onClick={() =>
              navigate({ search: (prev) => ({ ...prev, done: true }) })
            }
          >
            Done
          </Button>
        </ButtonGroup>
      </Flex>
      {requestsQuery.isPending ? (
        <Skeleton height="120px" />
      ) : requests.length === 0 ? (
        <Text color="ui.dim">
          {done
            ? "No requests done"
            : sent
              ? "No requests sent"
              : "Nothing to do"}
        </Text>
      ) : (
        <TableContainer>
          <Table size="sm">
            <Thead>
              <Tr>
                <Th>Project</Th>
                <Th>What</Th>
                <Th>{sent ? "To" : "From"}</Th>
                <Th>Due</Th>
                <Th>Status</Th>
                {sent && <Th isNumeric>Change sets</Th>}
                <Th />
              </Tr>
            </Thead>
            <Tbody>
              {requests.map((r) => {
                const active = r.status === "pending" || r.status === "accepted"
                const overdue = Boolean(
                  active && r.due && new Date(r.due) < new Date(),
                )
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
                    <Td>{sent ? getRecipient(r) : r.created_by}</Td>
                    <Td color={overdue ? "red.500" : undefined}>
                      {r.due ? new Date(r.due).toLocaleDateString() : ""}
                      {overdue ? " (overdue)" : ""}
                    </Td>
                    <Td>
                      <Badge colorScheme={STATUS_COLORS[r.status]}>
                        {r.status === "accepted" ? "in progress" : r.status}
                      </Badge>
                    </Td>
                    {sent && <Td isNumeric>{r.n_change_sets}</Td>}
                    <Td>
                      {active && (
                        <ButtonGroup size="xs" variant="outline">
                          {sent ? (
                            <Button onClick={() => setStatus(r, "cancelled")}>
                              Cancel
                            </Button>
                          ) : (
                            <>
                              <Button
                                variant="primary"
                                onClick={() => void open(r)}
                              >
                                Open
                              </Button>
                              {r.status === "pending" && (
                                <Button
                                  onClick={() => setStatus(r, "accepted")}
                                >
                                  Accept
                                </Button>
                              )}
                              <Button onClick={() => setStatus(r, "completed")}>
                                Done
                              </Button>
                              <Button onClick={() => setStatus(r, "declined")}>
                                Decline
                              </Button>
                            </>
                          )}
                        </ButtonGroup>
                      )}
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
