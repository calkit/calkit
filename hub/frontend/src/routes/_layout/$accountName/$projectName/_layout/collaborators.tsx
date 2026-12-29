/**
 * A project's collaborators: who's in it, the invite links sent, access
 * given to parts of it, e.g., by a request, and whether the public
 * can comment or suggest changes.
 */
import {
  Badge,
  Box,
  Button,
  Flex,
  FormControl,
  FormLabel,
  HStack,
  Heading,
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
  ModalFooter,
  ModalHeader,
  ModalOverlay,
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
import { useState } from "react"
import { BsThreeDotsVertical } from "react-icons/bs"
import { FiCopy, FiEdit, FiTrash } from "react-icons/fi"
import { z } from "zod"

import {
  type AccessLinkPublic,
  type Collaborator,
  type CollaboratorPatch,
  type PartAccessPublic,
  ProjectsService,
} from "../../../../../client"
import Delete from "../../../../../components/Common/DeleteAlert"
import AddCollaborator from "../../../../../components/Projects/AddCollaborator"
import TodoModal from "../../../../../components/Projects/TodoModal"
import useAuth from "../../../../../hooks/useAuth"
import useCustomToast from "../../../../../hooks/useCustomToast"
import useProject from "../../../../../hooks/useProject"
import { httpStatus } from "../../../../../lib/api"
import { appName } from "../../../../../lib/core"
import { handleError } from "../../../../../lib/errors"

const searchSchema = z.object({
  add_collaborator: z.boolean().optional(),
  // Opens the invitation form
  create_invite: z.boolean().optional(),
  // Whose access is being edited, by user ID, or username if they've none
  edit_access: z.string().optional(),
})

export const Route = createFileRoute(
  "/_layout/$accountName/$projectName/_layout/collaborators",
)({
  component: Collaborators,
  validateSearch: (search) => searchSchema.parse(search),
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
      : projectRequest.data?.public_collab ?? "suggest"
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
          ? "Only people sent a request or link can comment or suggest"
          : value === "comment"
            ? "GitHub sign-in needed; writers accept comments"
            : "GitHub sign-in needed; changes go in their forks, as pull requests"}
      </Text>
    </Box>
  )
}

// Invite links, and access given to parts of the project, e.g., through a
// review request's link, for writers to copy or take back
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
  const invites = links.filter((l) => l.role)
  const partLinks = links.filter((l) => !l.role)
  // Granted to people, since a link's are listed with it
  const parts = (partsQuery.data ?? []).filter((p) => p.account_name)
  const copy = async (url: string) => {
    await navigator.clipboard.writeText(url)
    showToast("Copied", "Link copied", "success")
  }
  const getLinkFor = (link: AccessLinkPublic) =>
    link.recipient_name ??
    link.recipient_email ??
    (link.identity === "anyone" ? "Anyone with link" : "Anyone signed in")
  const renderLinkActions = (link: AccessLinkPublic) => (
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
          revokeMutation.isPending && revokeMutation.variables === link.id
        }
        onClick={() => revokeMutation.mutate(link.id)}
      >
        Revoke
      </Button>
    </HStack>
  )
  const getExpiry = (expires?: string | null) =>
    expires ? new Date(expires).toLocaleDateString() : "Never"
  return (
    <>
      <Box mt={8}>
        <Heading size="md" mb={3}>
          Invite links
        </Heading>
        {invites.length ? (
          <TableContainer>
            <Table size="sm">
              <Thead>
                <Tr>
                  <Th>For</Th>
                  <Th>Role</Th>
                  <Th>Uses</Th>
                  <Th>Expires</Th>
                  <Th />
                </Tr>
              </Thead>
              <Tbody>
                {invites.map((link) => (
                  <Tr key={link.id}>
                    <Td>{getLinkFor(link)}</Td>
                    <Td>
                      <Badge>{link.role}</Badge>
                    </Td>
                    <Td>
                      {link.use_count ?? 0}
                      {link.max_uses ? `/${link.max_uses}` : ""}
                    </Td>
                    <Td>{getExpiry(link.expires)}</Td>
                    <Td>{renderLinkActions(link)}</Td>
                  </Tr>
                ))}
              </Tbody>
            </Table>
          </TableContainer>
        ) : (
          <Text color="ui.dim">No invite links</Text>
        )}
      </Box>
      <Box mt={8}>
        <Heading size="md" mb={3}>
          Access to parts
        </Heading>
        {partLinks.length || parts.length ? (
          <TableContainer>
            <Table size="sm">
              <Thead>
                <Tr>
                  <Th>For</Th>
                  <Th>Access</Th>
                  <Th>To-do</Th>
                  <Th>Expires</Th>
                  <Th />
                </Tr>
              </Thead>
              <Tbody>
                {partLinks.map((link) => (
                  <Tr key={link.id}>
                    <Td>{getLinkFor(link)}</Td>
                    <Td>
                      {(link.part_access ?? []).map((part) => (
                        <Text key={part.id} fontSize="sm">
                          {ACTIONS[part.action ?? "view"]} {getPartText(part)}
                          {part.trusted ? " (trusted)" : ""}
                        </Text>
                      ))}
                    </Td>
                    <Td>{link.todo_number ? `#${link.todo_number}` : ""}</Td>
                    <Td>{getExpiry(link.expires)}</Td>
                    <Td>{renderLinkActions(link)}</Td>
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
                    <Td>{getExpiry(part.expires)}</Td>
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
        ) : (
          <Text color="ui.dim">
            None given; a request gives access to what it's about
          </Text>
        )}
      </Box>
    </>
  )
}

const getUsername = (collaborator: Collaborator) =>
  collaborator.github_username || collaborator.account_name || ""

const getKey = (collaborator: Collaborator) =>
  collaborator.user_id ?? collaborator.github_username ?? ""

// Who's on GitHub is edited and removed there, by their username there, and
// the rest, including everyone if GitHub is unavailable, by their Calkit
// user ID
const getGithubUsername = (collaborator: Collaborator) =>
  !collaborator.github_listed || collaborator.github_access === "none"
    ? null
    : collaborator.github_username

interface EditAccessProps {
  collaborator: Collaborator
  onClose: () => void
}

function EditAccess({ collaborator, onClose }: EditAccessProps) {
  const { accountName, projectName } = Route.useParams()
  const queryClient = useQueryClient()
  const showToast = useCustomToast()
  const githubUsername = getGithubUsername(collaborator)
  // What GitHub gives, for those it's also changed for, so saving as is
  // changes nothing there
  const current = githubUsername
    ? collaborator.github_access
    : collaborator.calkit_access
  const [access, setAccess] = useState<CollaboratorPatch["access"]>(
    current === "admin"
      ? "admin"
      : current === "write" || current === "maintain"
        ? "write"
        : "read",
  )
  const mutation = useMutation({
    mutationFn: async () => {
      const project = { owner_name: accountName, project_name: projectName }
      if (githubUsername) {
        await ProjectsService.patchProjectCollaborator({
          ...project,
          github_username: githubUsername,
          collaboratorPatch: { access },
        })
      } else if (collaborator.user_id) {
        await ProjectsService.patchProjectNativeCollaborator({
          ...project,
          user_id: collaborator.user_id,
          collaboratorPatch: { access },
        })
      }
    },
    onSuccess: () => {
      showToast("Success", "Access changed", "success")
      onClose()
    },
    onError: (err: AxiosError) => handleError(err, showToast),
    onSettled: () =>
      queryClient.invalidateQueries({
        queryKey: ["projects", accountName, projectName, "collaborators"],
      }),
  })
  return (
    <Modal
      isOpen
      onClose={onClose}
      size={{ base: "sm", md: "md" }}
      isCentered
      motionPreset="none"
    >
      <ModalOverlay />
      <ModalContent>
        <ModalHeader>Edit access for {getUsername(collaborator)}</ModalHeader>
        <ModalCloseButton />
        <ModalBody>
          <FormControl>
            <FormLabel htmlFor="access">Access</FormLabel>
            <Select
              id="access"
              value={access}
              onChange={(e) =>
                setAccess(e.target.value as CollaboratorPatch["access"])
              }
            >
              <option value="read">Read</option>
              <option value="write">Write</option>
              <option value="admin">Admin</option>
            </Select>
          </FormControl>
          <Text color="ui.dim" fontSize="sm" mt={2}>
            {githubUsername
              ? `Also changes access on GitHub, now ${collaborator.github_access}`
              : collaborator.github_listed
                ? "Not a collaborator on GitHub"
                : "GitHub unavailable, so only changes access on Calkit"}
          </Text>
        </ModalBody>
        <ModalFooter gap={3}>
          <Button onClick={onClose}>Cancel</Button>
          <Button
            variant="primary"
            isLoading={mutation.isPending}
            onClick={() => mutation.mutate()}
          >
            Save
          </Button>
        </ModalFooter>
      </ModalContent>
    </Modal>
  )
}

interface ActionsMenuProps {
  collaborator: Collaborator
  onEditAccess: () => void
  disabled?: boolean
}

const ActionsMenu = ({
  collaborator,
  onEditAccess,
  disabled,
}: ActionsMenuProps) => {
  const { accountName, projectName } = Route.useParams()
  const deleteModal = useDisclosure()
  return (
    <>
      <Menu>
        <MenuButton
          isDisabled={disabled}
          as={Button}
          aria-label="Actions"
          rightIcon={<BsThreeDotsVertical />}
          variant="unstyled"
        />
        <MenuList>
          <MenuItem
            onClick={onEditAccess}
            icon={<FiEdit fontSize="16px" />}
            isDisabled={collaborator.calkit_access === "owner"}
          >
            Edit access
          </MenuItem>
          <MenuItem
            onClick={deleteModal.onOpen}
            icon={<FiTrash fontSize="16px" />}
            color="ui.danger"
            // They'd still have it as the owner or an org admin
            isDisabled={
              collaborator.calkit_access === "owner" &&
              !getGithubUsername(collaborator)
            }
          >
            Remove collaborator
          </MenuItem>
        </MenuList>
        <Delete
          type={"Collaborator"}
          id={getGithubUsername(collaborator) ?? ""}
          name={getUsername(collaborator)}
          userId={collaborator.user_id}
          projectOwner={accountName}
          projectName={projectName}
          isOpen={deleteModal.isOpen}
          onClose={deleteModal.onClose}
        />
      </Menu>
    </>
  )
}

function Collaborators() {
  const { accountName, projectName } = Route.useParams()
  const { add_collaborator, create_invite, edit_access } = Route.useSearch()
  const navigate = useNavigate({ from: Route.fullPath })
  const { user: currentUser } = useAuth()
  // Managing collaborators/invites is admin-only (the API enforces this too).
  const { userHasAdminAccess, projectRequest } = useProject(
    accountName,
    projectName,
  )
  const {
    isPending,
    error,
    data: collaborators,
  } = useQuery({
    queryKey: ["projects", accountName, projectName, "collaborators"],
    queryFn: () =>
      ProjectsService.getProjectCollaborators({
        owner_name: accountName,
        project_name: projectName,
      }).then((response) => response.data),
    retry: (failureCount, err) => httpStatus(err) !== 403 && failureCount < 3,
  })
  const setSearch = (key: "add_collaborator" | "create_invite", on: boolean) =>
    navigate({ search: (prev) => ({ ...prev, [key]: on || undefined }) })
  const setEditAccess = (username?: string) =>
    navigate({ search: (prev) => ({ ...prev, edit_access: username }) })
  const edited = collaborators?.find(
    (c) =>
      edit_access &&
      getKey(c) === edit_access &&
      c.calkit_access !== "owner" &&
      c.user_id !== currentUser?.id,
  )
  const githubUnavailable = collaborators?.some((c) => !c.github_listed)
  if (error) {
    return (
      <Box>
        <Heading size={"md"}>Collaborators</Heading>
        <Text color="ui.dim" mt={4}>
          {httpStatus(error) === 403
            ? "Only members can see collaborators"
            : "Collaborators unavailable"}
        </Text>
      </Box>
    )
  }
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
          {/* Mounted when opened, so each invitation starts empty */}
          {create_invite && (
            <TodoModal
              isOpen
              onClose={() => setSearch("create_invite", false)}
              ownerName={accountName}
              projectName={projectName}
              isPublic={Boolean(projectRequest.data?.is_public)}
              invite
            />
          )}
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
              <Th width="40%">Email</Th>
              <Th width="10%">Access</Th>
              <Th width="10%">GitHub access</Th>
              <Th width="10%">Actions</Th>
            </Tr>
          </Thead>
          {isPending ? (
            <Tbody>
              <Tr>
                {new Array(6).fill(null).map((_, index) => (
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
                    {getUsername(collaborator)}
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
                  <Td color={collaborator.calkit_access ? "inherit" : "ui.dim"}>
                    {collaborator.calkit_access ??
                      (collaborator.user_id ? "Unknown" : "No account")}
                  </Td>
                  <Td color={collaborator.github_access ? "inherit" : "ui.dim"}>
                    {collaborator.github_access ?? "Unknown"}
                  </Td>
                  <Td>
                    {userHasAdminAccess && (
                      <ActionsMenu
                        collaborator={collaborator}
                        onEditAccess={() => setEditAccess(getKey(collaborator))}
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
      {githubUnavailable && (
        <Text color="ui.dim" fontSize="sm" mt={2}>
          GitHub access unavailable, so some collaborators may be missing
          {userHasAdminAccess && (
            <>
              ; check{" "}
              <Link
                href={`https://github.com/apps/${appName}/installations/new`}
                isExternal
                variant="blue"
              >
                GitHub app
              </Link>{" "}
              is installed on repo
            </>
          )}
        </Text>
      )}
      {userHasAdminAccess && edited && (
        <EditAccess
          key={edit_access}
          collaborator={edited}
          onClose={() => setEditAccess(undefined)}
        />
      )}
      <Links />
      <OpenToPublic />
    </Box>
  )
}
