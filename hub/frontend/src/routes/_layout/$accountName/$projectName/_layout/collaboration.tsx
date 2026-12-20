/**
 * A project's collaboration page: who's in it, with invitations, requests
 * to work on parts of it, whether the public can comment or suggest
 * changes, and change sets people have made, kept as history.
 */
import {
  Badge,
  Box,
  Button,
  ButtonGroup,
  Checkbox,
  Flex,
  HStack,
  Heading,
  Link,
  Menu,
  MenuButton,
  MenuItem,
  MenuList,
  Select,
  SkeletonText,
  Table,
  TableContainer,
  Tbody,
  Td,
  Text,
  Th,
  Thead,
  Tr,
  useDisclosure,
} from "@chakra-ui/react"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { createFileRoute, useNavigate } from "@tanstack/react-router"
import type { AxiosError } from "axios"
import { BsThreeDotsVertical } from "react-icons/bs"
import { FiTrash } from "react-icons/fi"
import { z } from "zod"

import {
  type ChangeSetPublic,
  type CollabRequestPublic,
  ProjectsService,
} from "../../../../../client"
import Delete from "../../../../../components/Common/DeleteAlert"
import AddCollaborator from "../../../../../components/Projects/AddCollaborator"
import CollabRequestModal from "../../../../../components/Projects/CollabRequestModal"
import { timeAgo } from "../../../../../components/Projects/RecentChanges"
import useAuth from "../../../../../hooks/useAuth"
import useCustomToast from "../../../../../hooks/useCustomToast"
import useProject from "../../../../../hooks/useProject"
import { handleError } from "../../../../../lib/errors"

export const collaborationSearchSchema = z.object({
  add_collaborator: z.boolean().optional(),
  // Opens the invitation form
  create_invite: z.boolean().optional(),
  archived: z.boolean().optional(),
  everyone: z.boolean().optional(),
  // Requests done, rather than still to do
  requests_done: z.boolean().optional(),
})

export const Route = createFileRoute(
  "/_layout/$accountName/$projectName/_layout/collaboration",
)({
  component: Collaboration,
  validateSearch: (search) => collaborationSearchSchema.parse(search),
})

const STATUS_COLORS: Record<ChangeSetPublic["status"], string> = {
  open: "blue",
  submitted: "purple",
  merged: "green",
  closed: "gray",
}

const REQUEST_STATUS_COLORS: Record<CollabRequestPublic["status"], string> = {
  pending: "yellow",
  accepted: "blue",
  completed: "green",
  cancelled: "gray",
  declined: "gray",
}

const ASKS: Record<CollabRequestPublic["action"], string> = {
  view: "View",
  comment: "Comment",
  suggest: "Suggest",
  edit: "Edit",
}

// Times from the API are UTC, which some leave unmarked
const getTimeAgo = (time: string) =>
  timeAgo(/[zZ]|[+-]\d\d:?\d\d$/.test(time) ? time : `${time}Z`)

// Whether anyone who can read the project may comment or suggest changes
// without being asked, by an open request, off without one
function OpenToPublic() {
  const { accountName, projectName } = Route.useParams()
  const queryClient = useQueryClient()
  const showToast = useCustomToast()
  const { userHasWriteAccess, userHasAdminAccess, projectRequest } = useProject(
    accountName,
    projectName,
  )
  const isPublic = Boolean(projectRequest.data?.is_public)
  const canChange = userHasAdminAccess || (userHasWriteAccess && isPublic)
  const requestsQuery = useQuery({
    queryKey: [
      "projects",
      accountName,
      projectName,
      "collab-requests",
      { done: false },
    ],
    queryFn: () =>
      ProjectsService.getProjectCollabRequests({
        owner_name: accountName,
        project_name: projectName,
        status: "active",
      }).then((response) => response.data),
    enabled: canChange,
  })
  const current = (requestsQuery.data ?? []).find(
    (r) =>
      r.is_open &&
      r.target_kind === "project" &&
      (r.action === "comment" || r.action === "suggest"),
  )
  const mutation = useMutation({
    mutationFn: async (next: {
      action: "off" | "comment" | "suggest"
      identity: CollabRequestPublic["identity"]
    }) => {
      if (current) {
        await ProjectsService.patchProjectCollabRequest({
          owner_name: accountName,
          project_name: projectName,
          request_id: current.id,
          collabRequestPatch: { status: "cancelled" },
        })
      }
      if (next.action === "off") return
      await ProjectsService.postProjectCollabRequest({
        owner_name: accountName,
        project_name: projectName,
        collabRequestPost: {
          action: next.action,
          target_kind: "project",
          identity: next.identity,
          link: false,
        },
      })
    },
    onSettled: () =>
      queryClient.invalidateQueries({
        queryKey: ["projects", accountName, projectName, "collab-requests"],
      }),
    onError: (err: AxiosError) => handleError(err, showToast),
  })
  if (!canChange) return null
  const action = current?.action ?? "off"
  const identity = current?.identity ?? (isPublic ? "anyone" : "account")
  return (
    <Box mt={8}>
      <Heading size="md" mb={2}>
        {isPublic ? "Open to public" : "Open to readers"}
      </Heading>
      <HStack spacing={3}>
        <Select
          size="sm"
          maxW="200px"
          value={action}
          isDisabled={requestsQuery.isPending || mutation.isPending}
          onChange={(e) =>
            mutation.mutate({
              action: e.target.value as "off" | "comment" | "suggest",
              identity,
            })
          }
        >
          <option value="off">Off</option>
          <option value="comment">Comments</option>
          <option value="suggest">Suggestions</option>
        </Select>
        {action !== "off" && (
          <Select
            size="sm"
            maxW="200px"
            value={identity}
            isDisabled={mutation.isPending}
            onChange={(e) =>
              mutation.mutate({
                action: action as "comment" | "suggest",
                identity: e.target.value as CollabRequestPublic["identity"],
              })
            }
          >
            <option value="anyone" disabled={!isPublic}>
              Anyone
            </option>
            <option value="account">Signed in</option>
            <option value="github">GitHub account</option>
          </Select>
        )}
      </HStack>
      <Text color="ui.dim" fontSize="sm" mt={1}>
        {action === "off"
          ? "Only people asked can comment or suggest"
          : identity === "github"
            ? "Changes go in their forks, as pull requests"
            : "Changes go on branches in this repo, where CI runs them with its secrets"}
      </Text>
    </Box>
  )
}

function Requests() {
  const { accountName, projectName } = Route.useParams()
  const { requests_done } = Route.useSearch()
  const navigate = useNavigate({ from: Route.fullPath })
  const queryClient = useQueryClient()
  const showToast = useCustomToast()
  const newModal = useDisclosure()
  const { userHasWriteAccess, projectRequest } = useProject(
    accountName,
    projectName,
  )
  const requestsQuery = useQuery({
    queryKey: [
      "projects",
      accountName,
      projectName,
      "collab-requests",
      { done: Boolean(requests_done) },
    ],
    queryFn: () =>
      ProjectsService.getProjectCollabRequests({
        owner_name: accountName,
        project_name: projectName,
        status: requests_done ? "done" : "active",
      }).then((response) => response.data),
  })
  const statusMutation = useMutation({
    mutationFn: (vars: {
      id: string
      status: CollabRequestPublic["status"]
    }) =>
      ProjectsService.patchProjectCollabRequest({
        owner_name: accountName,
        project_name: projectName,
        request_id: vars.id,
        collabRequestPatch: { status: vars.status },
      }).then((response) => response.data),
    onSuccess: () =>
      queryClient.invalidateQueries({
        queryKey: ["projects", accountName, projectName, "collab-requests"],
      }),
    onError: (err: AxiosError) => handleError(err, showToast),
  })
  const requests = requestsQuery.data ?? []
  const getRecipient = (r: CollabRequestPublic) =>
    r.direction === "inbound"
      ? `Inbound from ${r.created_by ?? "someone"}`
      : r.is_open
        ? projectRequest.data?.is_public
          ? "Public"
          : "Readers"
        : r.recipient_name ||
          r.recipient_account_name ||
          r.recipient_email ||
          "Anyone with link"
  return (
    <Box mt={8}>
      <Flex align="center" gap={3} mb={2} wrap="wrap">
        <Heading size="md">Requests</Heading>
        <ButtonGroup size="xs" isAttached variant="outline">
          <Button
            isActive={!requests_done}
            onClick={() =>
              navigate({
                search: (prev) => ({ ...prev, requests_done: undefined }),
              })
            }
          >
            Active
          </Button>
          <Button
            isActive={Boolean(requests_done)}
            onClick={() =>
              navigate({ search: (prev) => ({ ...prev, requests_done: true }) })
            }
          >
            Done
          </Button>
        </ButtonGroup>
        <Box flex="1" />
        {userHasWriteAccess && (
          <Button size="sm" variant="primary" onClick={newModal.onOpen}>
            New request
          </Button>
        )}
      </Flex>
      {userHasWriteAccess && (
        <CollabRequestModal
          isOpen={newModal.isOpen}
          onClose={newModal.onClose}
          ownerName={accountName}
          projectName={projectName}
          isPublic={Boolean(projectRequest.data?.is_public)}
        />
      )}
      {requestsQuery.isPending ? (
        <SkeletonText noOfLines={2} />
      ) : !requests.length ? (
        <Text color="ui.dim" fontSize="sm">
          {requests_done ? "No requests done" : "No active requests"}
        </Text>
      ) : (
        <TableContainer>
          <Table size="sm">
            <Thead>
              <Tr>
                <Th>What</Th>
                <Th>To</Th>
                <Th>Ask</Th>
                <Th>Status</Th>
                <Th>Due</Th>
                <Th isNumeric>Change sets</Th>
                <Th />
              </Tr>
            </Thead>
            <Tbody>
              {requests.map((r) => (
                <Tr key={r.id}>
                  <Td maxW="280px" isTruncated title={r.message ?? undefined}>
                    {r.title || r.target_path || "Whole project"}
                  </Td>
                  <Td maxW="220px" isTruncated>
                    {getRecipient(r)}
                  </Td>
                  <Td>{ASKS[r.action]}</Td>
                  <Td>
                    <Badge colorScheme={REQUEST_STATUS_COLORS[r.status]}>
                      {r.status === "accepted" ? "in progress" : r.status}
                    </Badge>
                  </Td>
                  <Td
                    color={
                      r.due && new Date(r.due) < new Date() && !requests_done
                        ? "red.500"
                        : undefined
                    }
                  >
                    {r.due ? new Date(r.due).toLocaleDateString() : ""}
                  </Td>
                  <Td isNumeric>{r.n_change_sets}</Td>
                  <Td>
                    {userHasWriteAccess && (
                      <ButtonGroup size="xs" variant="outline">
                        {r.direction === "outbound" &&
                          (r.status === "pending" ||
                            r.status === "accepted") && (
                            <>
                              <Button
                                onClick={() =>
                                  statusMutation.mutate({
                                    id: r.id,
                                    status: "completed",
                                  })
                                }
                              >
                                Mark completed
                              </Button>
                              <Button
                                onClick={() =>
                                  statusMutation.mutate({
                                    id: r.id,
                                    status: "cancelled",
                                  })
                                }
                              >
                                Cancel
                              </Button>
                            </>
                          )}
                        {r.direction === "inbound" &&
                          r.status === "pending" && (
                            <Button
                              onClick={() =>
                                statusMutation.mutate({
                                  id: r.id,
                                  status: "declined",
                                })
                              }
                            >
                              Decline
                            </Button>
                          )}
                        {r.direction === "outbound" &&
                          r.status !== "pending" &&
                          r.status !== "accepted" && (
                            <Button
                              onClick={() =>
                                statusMutation.mutate({
                                  id: r.id,
                                  status: "pending",
                                })
                              }
                            >
                              Reopen
                            </Button>
                          )}
                      </ButtonGroup>
                    )}
                  </Td>
                </Tr>
              ))}
            </Tbody>
          </Table>
        </TableContainer>
      )}
    </Box>
  )
}

interface ActionsMenuProps {
  ownerName: string
  projectName: string
  githubUsername?: string | null
  userId?: string | null
  disabled?: boolean
}

const ActionsMenu = ({
  ownerName,
  projectName,
  githubUsername,
  userId,
  disabled,
}: ActionsMenuProps) => {
  const deleteModal = useDisclosure()
  return (
    <>
      <Menu>
        <MenuButton
          isDisabled={disabled}
          as={Button}
          rightIcon={<BsThreeDotsVertical />}
          variant="unstyled"
        />
        <MenuList>
          <MenuItem
            onClick={deleteModal.onOpen}
            icon={<FiTrash fontSize="16px" />}
            color="ui.danger"
          >
            Remove collaborator
          </MenuItem>
        </MenuList>
        <Delete
          type={"Collaborator"}
          id={githubUsername ?? ""}
          userId={userId}
          projectOwner={ownerName}
          projectName={projectName}
          isOpen={deleteModal.isOpen}
          onClose={deleteModal.onClose}
        />
      </Menu>
    </>
  )
}

function ChangeSets() {
  const { accountName, projectName } = Route.useParams()
  const { archived, everyone } = Route.useSearch()
  const navigate = useNavigate({ from: Route.fullPath })
  const queryClient = useQueryClient()
  const showToast = useCustomToast()
  const { userHasWriteAccess } = useProject(accountName, projectName)
  // Only writers see everyone's, which isn't known till the project loads
  const showEveryone = Boolean(everyone && userHasWriteAccess)
  const changeSetsQuery = useQuery({
    queryKey: [
      "projects",
      accountName,
      projectName,
      "change-sets",
      { archived: Boolean(archived), everyone: showEveryone },
    ],
    queryFn: () =>
      ProjectsService.getProjectChangeSets({
        owner_name: accountName,
        project_name: projectName,
        archived: Boolean(archived),
        everyone: showEveryone,
      }).then((response) => response.data),
  })
  const archiveMutation = useMutation({
    mutationFn: (vars: { id: string; archived: boolean }) =>
      ProjectsService.patchProjectChangeSet({
        owner_name: accountName,
        project_name: projectName,
        change_set_id: vars.id,
        changeSetPatch: { archived: vars.archived },
      }).then((response) => response.data),
    onSuccess: () =>
      queryClient.invalidateQueries({
        queryKey: ["projects", accountName, projectName, "change-sets"],
      }),
    onError: (err: AxiosError) => handleError(err, showToast),
  })
  const { user } = useAuth()
  const changeSets = changeSetsQuery.data ?? []
  return (
    <Box mt={8}>
      <Flex align="center" gap={3} mb={2} wrap="wrap">
        <Heading size="md">Change sets</Heading>
        <ButtonGroup size="xs" isAttached variant="outline">
          <Button
            isActive={!archived}
            onClick={() =>
              navigate({ search: (prev) => ({ ...prev, archived: undefined }) })
            }
          >
            Open
          </Button>
          <Button
            isActive={Boolean(archived)}
            onClick={() =>
              navigate({ search: (prev) => ({ ...prev, archived: true }) })
            }
          >
            Archived
          </Button>
        </ButtonGroup>
        {userHasWriteAccess && (
          <Checkbox
            size="sm"
            isChecked={Boolean(everyone)}
            onChange={(e) =>
              navigate({
                search: (prev) => ({
                  ...prev,
                  everyone: e.target.checked || undefined,
                }),
              })
            }
          >
            Everyone's
          </Checkbox>
        )}
      </Flex>
      {changeSetsQuery.isPending ? (
        <SkeletonText noOfLines={2} />
      ) : !changeSets.length ? (
        <Text color="ui.dim" fontSize="sm">
          {archived ? "No archived change sets" : "No open change sets"}
        </Text>
      ) : (
        <TableContainer>
          <Table size="sm">
            <Thead>
              <Tr>
                <Th>#</Th>
                <Th>Title</Th>
                {showEveryone && <Th>By</Th>}
                <Th>Saves to</Th>
                <Th>Status</Th>
                <Th isNumeric>Commits</Th>
                <Th>Updated</Th>
                <Th />
              </Tr>
            </Thead>
            <Tbody>
              {changeSets.map((s) => {
                const mine = s.user_id === user?.id
                const resumable =
                  mine &&
                  !s.archived &&
                  Boolean(s.doc_path) &&
                  (s.status === "open" || s.status === "submitted")
                return (
                  <Tr key={s.id}>
                    <Td>{s.number}</Td>
                    <Td maxW="320px" isTruncated>
                      {s.title || s.doc_path || "Untitled"}
                      {s.request_id && (
                        <Badge ml={2} variant="outline" title="Answers request">
                          Request
                        </Badge>
                      )}
                    </Td>
                    {showEveryone && <Td>{s.author}</Td>}
                    <Td>
                      <Text as="span" color="ui.dim">
                        {s.direct
                          ? "default branch"
                          : s.fork
                            ? `${s.fork} fork`
                            : "branch"}
                      </Text>
                    </Td>
                    <Td>
                      <Badge colorScheme={STATUS_COLORS[s.status]}>
                        {s.status}
                      </Badge>
                      {s.pr_url && (
                        <Link href={s.pr_url} isExternal ml={2} fontSize="sm">
                          PR #{s.pr_number}
                        </Link>
                      )}
                    </Td>
                    <Td isNumeric>{s.n_commits}</Td>
                    <Td color="ui.dim">{getTimeAgo(s.updated)}</Td>
                    <Td>
                      <Flex gap={2} justify="flex-end">
                        {resumable && (
                          <Button
                            size="xs"
                            variant="primary"
                            onClick={() =>
                              navigate({
                                to: "/$accountName/$projectName/documents",
                                params: { accountName, projectName },
                                search: {
                                  path: s.doc_path ?? undefined,
                                  editor_open: Boolean(s.doc_path) || undefined,
                                  change_set: s.id,
                                },
                              })
                            }
                          >
                            Resume
                          </Button>
                        )}
                        {mine && (
                          <Button
                            size="xs"
                            variant="outline"
                            isLoading={
                              archiveMutation.isPending &&
                              archiveMutation.variables?.id === s.id
                            }
                            onClick={() =>
                              archiveMutation.mutate({
                                id: s.id,
                                archived: !s.archived,
                              })
                            }
                          >
                            {s.archived ? "Unarchive" : "Archive"}
                          </Button>
                        )}
                      </Flex>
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

function Collaboration() {
  const { accountName, projectName } = Route.useParams()
  const { add_collaborator, create_invite } = Route.useSearch()
  const navigate = useNavigate({ from: Route.fullPath })
  const { user: currentUser } = useAuth()
  // Managing collaborators/invites is admin-only (the API enforces this too).
  const { userHasAdminAccess, projectRequest } = useProject(
    accountName,
    projectName,
  )
  const { isPending, data: collaborators } = useQuery({
    queryKey: ["projects", accountName, projectName, "collaborators"],
    queryFn: () =>
      ProjectsService.getProjectCollaborators({
        owner_name: accountName,
        project_name: projectName,
      }).then((response) => response.data),
  })
  const setSearch = (key: "add_collaborator" | "create_invite", on: boolean) =>
    navigate({ search: (prev) => ({ ...prev, [key]: on || undefined }) })
  return (
    <Box>
      <Heading size={"md"}>Collaborators</Heading>
      {userHasAdminAccess && (
        <Flex py={4} gap={3} wrap="wrap">
          <Button
            variant="primary"
            size={{ base: "sm", md: "md" }}
            onClick={() => setSearch("create_invite", true)}
          >
            Invite
          </Button>
          <Button
            size={{ base: "sm", md: "md" }}
            onClick={() => setSearch("add_collaborator", true)}
          >
            Add GitHub collaborator
          </Button>
          <CollabRequestModal
            isOpen={!!create_invite}
            onClose={() => setSearch("create_invite", false)}
            ownerName={accountName}
            projectName={projectName}
            isPublic={Boolean(projectRequest.data?.is_public)}
            invite
          />
          <AddCollaborator
            isOpen={!!add_collaborator}
            onClose={() => setSearch("add_collaborator", false)}
          />
        </Flex>
      )}
      <TableContainer>
        <Table size={{ base: "sm", md: "md" }}>
          <Thead>
            <Tr>
              <Th width="20%">Username</Th>
              <Th width="20%">Full name</Th>
              <Th width="50%">Email</Th>
              <Th width="10%">Access</Th>
              <Th width="10%">Actions</Th>
            </Tr>
          </Thead>
          {isPending ? (
            <Tbody>
              <Tr>
                {new Array(4).fill(null).map((_, index) => (
                  <Td key={index}>
                    <SkeletonText noOfLines={1} paddingBlock="16px" />
                  </Td>
                ))}
              </Tr>
            </Tbody>
          ) : (
            <Tbody>
              {collaborators?.map((collaborator) => (
                <Tr key={collaborator.user_id ?? collaborator.github_username}>
                  <Td isTruncated maxWidth="150px">
                    {collaborator.github_username || collaborator.account_name}
                  </Td>
                  <Td
                    color={!collaborator.full_name ? "ui.dim" : "inherit"}
                    isTruncated
                    maxWidth="150px"
                  >
                    {collaborator.full_name || "N/A"}
                    {currentUser?.id === collaborator.user_id && (
                      <Badge ml="1" colorScheme="teal">
                        You
                      </Badge>
                    )}
                  </Td>
                  <Td isTruncated maxWidth="150px">
                    {collaborator.email}
                  </Td>
                  <Td>{collaborator.access_level}</Td>
                  <Td>
                    {userHasAdminAccess && (
                      <ActionsMenu
                        ownerName={accountName}
                        projectName={projectName}
                        githubUsername={collaborator.github_username}
                        userId={collaborator.user_id}
                        disabled={currentUser?.id === collaborator.user_id}
                      />
                    )}
                  </Td>
                </Tr>
              ))}
            </Tbody>
          )}
        </Table>
      </TableContainer>
      <OpenToPublic />
      <Requests />
      <ChangeSets />
    </Box>
  )
}
