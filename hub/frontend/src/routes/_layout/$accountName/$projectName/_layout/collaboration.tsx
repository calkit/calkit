/**
 * A project's collaboration page: its todos, e.g., reviews asked for and
 * comments to address, who's in it, with invitations, the links and access
 * to parts of it given out, and whether the public can comment or suggest
 * changes.
 */
import {
  Badge,
  Box,
  Button,
  ButtonGroup,
  Flex,
  HStack,
  Heading,
  IconButton,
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
import { FiCopy, FiTrash } from "react-icons/fi"
import { z } from "zod"

import { type PartAccessPublic, ProjectsService } from "../../../../../client"
import Delete from "../../../../../components/Common/DeleteAlert"
import AddCollaborator from "../../../../../components/Projects/AddCollaborator"
import TodoModal from "../../../../../components/Projects/TodoModal"
import Todos from "../../../../../components/Projects/Todos"
import useAuth from "../../../../../hooks/useAuth"
import useCustomToast from "../../../../../hooks/useCustomToast"
import useProject from "../../../../../hooks/useProject"
import { handleError } from "../../../../../lib/errors"

export const collaborationSearchSchema = z.object({
  add_collaborator: z.boolean().optional(),
  // Opens the invitation form
  create_invite: z.boolean().optional(),
  // Opens the form to send a todo
  new_todo: z.boolean().optional(),
  // Todos done, rather than still to do
  done: z.boolean().optional(),
  board: z.boolean().optional(),
})

export const Route = createFileRoute(
  "/_layout/$accountName/$projectName/_layout/collaboration",
)({
  component: Collaboration,
  validateSearch: (search) => collaborationSearchSchema.parse(search),
})

const ACTIONS: Record<NonNullable<PartAccessPublic["action"]>, string> = {
  view: "View",
  comment: "Comment",
  suggest: "Suggest",
  edit: "Edit",
}

// What part of the project access is to, e.g., a document
const getPartText = (part: PartAccessPublic) =>
  part.target_kind === "project" || !part.target_path
    ? "Whole project"
    : part.target_path

// Whether anyone who can read the project and signs in with GitHub may
// comment or suggest changes without being asked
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
  const mutation = useMutation({
    mutationFn: (publicCollab: "off" | "comment" | "suggest") =>
      ProjectsService.patchProject({
        owner_name: accountName,
        project_name: projectName,
        projectPatch: { public_collab: publicCollab },
      }),
    onSettled: () =>
      queryClient.invalidateQueries({
        queryKey: ["projects", accountName, projectName],
        exact: true,
      }),
    onError: (err: AxiosError) => handleError(err, showToast),
  })
  if (!canChange) return null
  const value =
    mutation.isPending && mutation.variables
      ? mutation.variables
      : projectRequest.data?.public_collab ?? "off"
  return (
    <Box mt={8}>
      <Heading size="md" mb={2}>
        {isPublic ? "Open to public" : "Open to readers"}
      </Heading>
      <Select
        size="sm"
        maxW="200px"
        value={value}
        isDisabled={mutation.isPending}
        onChange={(e) =>
          mutation.mutate(e.target.value as "off" | "comment" | "suggest")
        }
      >
        <option value="off">Off</option>
        <option value="comment">Comments</option>
        <option value="suggest">Suggestions</option>
      </Select>
      <Text color="ui.dim" fontSize="sm" mt={1}>
        {value === "off"
          ? "Only people sent todos or links can comment or suggest"
          : value === "comment"
            ? "GitHub sign-in needed; writers accept comments"
            : "GitHub sign-in needed; changes go in their forks, as pull requests"}
      </Text>
    </Box>
  )
}

// The project's todos, open or done, with the form to send one
function ProjectTodos() {
  const { accountName, projectName } = Route.useParams()
  const { done, board, new_todo } = Route.useSearch()
  const navigate = useNavigate({ from: Route.fullPath })
  const { userHasWriteAccess, projectRequest } = useProject(
    accountName,
    projectName,
  )
  const status = board ? "all" : done ? "closed" : "open"
  const todosQuery = useQuery({
    queryKey: ["projects", accountName, projectName, "todos", { status }],
    queryFn: () =>
      ProjectsService.getProjectTodos({
        owner_name: accountName,
        project_name: projectName,
        status,
      }).then((response) => response.data),
  })
  const setSearch = (next: {
    done?: boolean
    board?: boolean
    new_todo?: boolean
  }) =>
    navigate({
      search: (prev) => {
        const merged = { ...prev, ...next }
        return {
          ...merged,
          done: merged.done || undefined,
          board: merged.board || undefined,
          new_todo: merged.new_todo || undefined,
        }
      },
    })
  return (
    <Box mb={8}>
      <Flex align="center" gap={3} mb={3} wrap="wrap">
        <Heading size="md">Todos</Heading>
        {userHasWriteAccess && (
          <Button
            size="sm"
            variant="primary"
            onClick={() => setSearch({ new_todo: true })}
          >
            New todo
          </Button>
        )}
        <Box flex="1" />
        {!board && (
          <ButtonGroup size="sm" isAttached variant="outline">
            <Button isActive={!done} onClick={() => setSearch({ done: false })}>
              Open
            </Button>
            <Button
              isActive={Boolean(done)}
              onClick={() => setSearch({ done: true })}
            >
              Done
            </Button>
          </ButtonGroup>
        )}
        <ButtonGroup size="sm" isAttached variant="outline">
          <Button isActive={!board} onClick={() => setSearch({ board: false })}>
            List
          </Button>
          <Button
            isActive={Boolean(board)}
            onClick={() => setSearch({ board: true })}
          >
            Board
          </Button>
        </ButtonGroup>
      </Flex>
      <Todos
        todos={todosQuery.data ?? []}
        isLoading={todosQuery.isPending}
        board={Boolean(board)}
        emptyText={done ? "Nothing done" : "Nothing to do"}
      />
      {userHasWriteAccess && (
        <TodoModal
          isOpen={Boolean(new_todo)}
          onClose={() => setSearch({ new_todo: false })}
          ownerName={accountName}
          projectName={projectName}
          isPublic={Boolean(projectRequest.data?.is_public)}
        />
      )}
    </Box>
  )
}

// Links given out and access to parts of the project, for writers to copy
// or take back
function Links() {
  const { accountName, projectName } = Route.useParams()
  const queryClient = useQueryClient()
  const showToast = useCustomToast()
  const { userHasWriteAccess } = useProject(accountName, projectName)
  const linksKey = ["projects", accountName, projectName, "access-links"]
  const partsKey = ["projects", accountName, projectName, "part-access"]
  const linksQuery = useQuery({
    queryKey: linksKey,
    queryFn: () =>
      ProjectsService.getProjectAccessLinks({
        owner_name: accountName,
        project_name: projectName,
      }).then((response) => response.data),
    enabled: userHasWriteAccess,
  })
  const partsQuery = useQuery({
    queryKey: partsKey,
    queryFn: () =>
      ProjectsService.getProjectPartAccess({
        owner_name: accountName,
        project_name: projectName,
      }).then((response) => response.data),
    enabled: userHasWriteAccess,
  })
  const revokeMutation = useMutation({
    mutationFn: (linkId: string) =>
      ProjectsService.patchProjectAccessLink({
        owner_name: accountName,
        project_name: projectName,
        link_id: linkId,
        accessLinkPatch: { revoked: true },
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: linksKey })
      queryClient.invalidateQueries({ queryKey: partsKey })
    },
    onError: (err: AxiosError) => handleError(err, showToast),
  })
  const removeMutation = useMutation({
    mutationFn: (partAccessId: string) =>
      ProjectsService.deleteProjectPartAccess({
        owner_name: accountName,
        project_name: projectName,
        part_access_id: partAccessId,
      }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: partsKey }),
    onError: (err: AxiosError) => handleError(err, showToast),
  })
  if (!userHasWriteAccess) return null
  const links = (linksQuery.data ?? []).filter((l) => !l.revoked)
  // Granted to people, since a link's are listed with it
  const parts = (partsQuery.data ?? []).filter((p) => p.account_name)
  const copy = async (url: string) => {
    await navigator.clipboard.writeText(url)
    showToast("Copied", "Link copied", "success")
  }
  return (
    <Box mb={8}>
      <Heading size="md" mb={3}>
        Links and access
      </Heading>
      {!links.length && !parts.length ? (
        <Text color="ui.dim">No links or access given out</Text>
      ) : (
        <TableContainer>
          <Table size="sm">
            <Thead>
              <Tr>
                <Th>For</Th>
                <Th>Access</Th>
                <Th>Todo</Th>
                <Th>Uses</Th>
                <Th>Expires</Th>
                <Th />
              </Tr>
            </Thead>
            <Tbody>
              {links.map((link) => (
                <Tr key={link.id}>
                  <Td>
                    {link.recipient_name ??
                      link.recipient_email ??
                      (link.identity === "anyone"
                        ? "Anyone with link"
                        : "Any Calkit account")}
                  </Td>
                  <Td>
                    {link.role ? (
                      <Badge>{link.role}</Badge>
                    ) : (
                      (link.part_access ?? []).map((part) => (
                        <Text key={part.id} fontSize="sm">
                          {ACTIONS[part.action ?? "view"]} {getPartText(part)}
                          {part.trusted ? " (trusted)" : ""}
                        </Text>
                      ))
                    )}
                  </Td>
                  <Td>{link.todo_number ? `#${link.todo_number}` : ""}</Td>
                  <Td>
                    {link.use_count ?? 0}
                    {link.max_uses ? `/${link.max_uses}` : ""}
                  </Td>
                  <Td>
                    {link.expires
                      ? new Date(link.expires).toLocaleDateString()
                      : "Never"}
                  </Td>
                  <Td>
                    <HStack spacing={1} justify="flex-end">
                      {link.url && (
                        <IconButton
                          size="xs"
                          aria-label="Copy link"
                          title="Copy link"
                          icon={<FiCopy />}
                          onClick={() => copy(link.url!)}
                        />
                      )}
                      <Button
                        size="xs"
                        isLoading={
                          revokeMutation.isPending &&
                          revokeMutation.variables === link.id
                        }
                        onClick={() => revokeMutation.mutate(link.id)}
                      >
                        Revoke
                      </Button>
                    </HStack>
                  </Td>
                </Tr>
              ))}
              {parts.map((part) => (
                <Tr key={part.id}>
                  <Td>{part.account_name}</Td>
                  <Td>
                    <Text fontSize="sm">
                      {ACTIONS[part.action ?? "view"]} {getPartText(part)}
                      {part.trusted ? " (trusted)" : ""}
                    </Text>
                  </Td>
                  <Td>{part.todo_number ? `#${part.todo_number}` : ""}</Td>
                  <Td />
                  <Td>
                    {part.expires
                      ? new Date(part.expires).toLocaleDateString()
                      : "Never"}
                  </Td>
                  <Td>
                    <HStack justify="flex-end">
                      <Button
                        size="xs"
                        isLoading={
                          removeMutation.isPending &&
                          removeMutation.variables === part.id
                        }
                        onClick={() => removeMutation.mutate(part.id)}
                      >
                        Remove
                      </Button>
                    </HStack>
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
          <TodoModal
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
      <ProjectTodos />
      <Links />
      <OpenToPublic />
    </Box>
  )
}
