/**
 * Collaboration across projects for the signed-in user: requests for them,
 * e.g., a PI's reviews to do, grouped by when they're due, to accept,
 * decline, open, or mark done, and requests they sent, by where they stand.
 */
import {
  Badge,
  Box,
  Button,
  ButtonGroup,
  Container,
  Flex,
  Heading,
  Icon,
  Link,
  Menu,
  MenuButton,
  MenuItem,
  MenuList,
  Skeleton,
  Stack,
  Text,
  useColorModeValue,
  useDisclosure,
} from "@chakra-ui/react"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { createFileRoute, redirect, useNavigate } from "@tanstack/react-router"
import type { AxiosError } from "axios"
import { useState } from "react"
import { FiInbox, FiSend } from "react-icons/fi"
import { z } from "zod"
import {
  type CollabRequestPublic,
  type ProjectPublic,
  ProjectsService,
} from "../../client"
import CollabRequestModal from "../../components/Projects/CollabRequestModal"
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

const DAY_MS = 24 * 60 * 60 * 1000

// Days from today to a date, by calendar day, e.g., 0 for later today
function getDaysUntil(date: Date): number {
  const startOfDay = (d: Date) =>
    new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime()
  return Math.round((startOfDay(date) - startOfDay(new Date())) / DAY_MS)
}

// When a request is due, e.g., "Due tomorrow" or "Overdue by 2 days"
function getDueText(due: string): string {
  const date = new Date(due)
  const days = getDaysUntil(date)
  if (days < -1) return `Overdue by ${-days} days`
  if (days === -1) return "Due yesterday"
  if (days === 0) return "Due today"
  if (days === 1) return "Due tomorrow"
  if (days < 14) return `Due in ${days} days`
  return `Due ${date.toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
  })}`
}

// Requests to do by when they're due, and those sent by where they stand,
// leaving out empty groups
function groupRequests(
  requests: CollabRequestPublic[],
  sent: boolean,
  done: boolean,
): { label: string | null; requests: CollabRequestPublic[] }[] {
  if (done) return [{ label: null, requests }]
  const getDays = (r: CollabRequestPublic) =>
    r.due ? getDaysUntil(new Date(r.due)) : null
  const groups: [string, (r: CollabRequestPublic) => boolean][] = sent
    ? [
        ["Waiting", (r) => r.status === "pending"],
        ["In progress", (r) => r.status === "accepted"],
      ]
    : [
        ["Overdue", (r) => (getDays(r) ?? 0) < 0],
        [
          "This week",
          (r) =>
            getDays(r) !== null &&
            (getDays(r) ?? 0) >= 0 &&
            (getDays(r) ?? 0) < 7,
        ],
        ["Later", (r) => (getDays(r) ?? 0) >= 7],
        ["No due date", (r) => getDays(r) === null],
      ]
  return groups
    .map(([label, test]) => ({ label, requests: requests.filter(test) }))
    .filter((g) => g.requests.length > 0)
}

function Collaboration() {
  const { sent, done } = Route.useSearch()
  const navigate = useNavigate({ from: Route.fullPath })
  const queryClient = useQueryClient()
  const showToast = useCustomToast()
  const cardBg = useColorModeValue("white", "gray.800")
  const cardBorder = useColorModeValue("gray.200", "gray.700")
  const requestModal = useDisclosure()
  const [askProject, setAskProject] = useState<ProjectPublic | null>(null)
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
  // Others' suggestions waiting on the user's review, e.g., comments
  // answering their request, which are pull requests
  const reviewsQuery = useQuery({
    queryKey: ["user", "change-sets", "to-review"],
    queryFn: () =>
      ProjectsService.getUserChangeSetsToReview().then(
        (response) => response.data,
      ),
    enabled: !sent && !done,
  })
  const reviews = !sent && !done ? reviewsQuery.data ?? [] : []
  // The user's projects, to ask for feedback on
  const projectsQuery = useQuery({
    queryKey: ["projects", "askable"],
    queryFn: () =>
      ProjectsService.getOwnedProjects({ limit: 100 }).then(
        (response) => response.data,
      ),
  })
  const askableProjects = projectsQuery.data?.data ?? []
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
  const askFor = (project: ProjectPublic) => {
    setAskProject(project)
    requestModal.onOpen()
  }
  const setSearch = (next: { sent?: true; done?: true }) =>
    navigate({ search: (prev) => ({ ...prev, ...next }) })
  const requests = requestsQuery.data ?? []
  const getRecipient = (r: CollabRequestPublic) =>
    r.is_open
      ? "public"
      : r.recipient_name ||
        r.recipient_account_name ||
        r.recipient_email ||
        "anyone with link"
  const askButton = (
    <Menu>
      <MenuButton
        as={Button}
        size="sm"
        variant="primary"
        isDisabled={askableProjects.length === 0}
      >
        Ask for feedback
      </MenuButton>
      <MenuList maxH="320px" overflowY="auto">
        {askableProjects.map((p) => (
          <MenuItem key={p.id} onClick={() => askFor(p)}>
            {p.owner_account_name}/{p.name}
          </MenuItem>
        ))}
      </MenuList>
    </Menu>
  )
  return (
    <Container maxW={pageWidthNoSidebar} pb={12}>
      <Flex
        pt={12}
        mb={4}
        align="center"
        justify="space-between"
        gap={3}
        wrap="wrap"
      >
        <Heading size="lg">Collaboration</Heading>
        {askButton}
      </Flex>
      <Flex gap={3} mb={6} wrap="wrap">
        <ButtonGroup size="sm" isAttached variant="outline">
          <Button
            isActive={!sent}
            onClick={() => setSearch({ sent: undefined })}
          >
            For you
          </Button>
          <Button
            isActive={Boolean(sent)}
            onClick={() => setSearch({ sent: true })}
          >
            Sent
          </Button>
        </ButtonGroup>
        <ButtonGroup size="sm" isAttached variant="outline">
          <Button
            isActive={!done}
            onClick={() => setSearch({ done: undefined })}
          >
            Active
          </Button>
          <Button
            isActive={Boolean(done)}
            onClick={() => setSearch({ done: true })}
          >
            Done
          </Button>
        </ButtonGroup>
      </Flex>
      {requestsQuery.isPending ? (
        <Stack spacing={3}>
          <Skeleton height="72px" borderRadius="lg" />
          <Skeleton height="72px" borderRadius="lg" />
        </Stack>
      ) : requests.length === 0 && reviews.length === 0 ? (
        <Flex
          direction="column"
          align="center"
          textAlign="center"
          gap={3}
          py={16}
          px={6}
          borderWidth="1px"
          borderStyle="dashed"
          borderColor={cardBorder}
          borderRadius="lg"
        >
          <Icon as={sent ? FiSend : FiInbox} boxSize={8} color="ui.dim" />
          <Heading size="sm">
            {done
              ? "Nothing done yet"
              : sent
                ? "No requests sent"
                : "Nothing waiting on you"}
          </Heading>
          <Text color="ui.dim" maxW="480px">
            {sent
              ? "Ask collaborators to view, comment on, suggest changes to, or edit your work."
              : "Requests to view, comment on, suggest changes to, or edit work land here, soonest due first."}
          </Text>
          {!done && askButton}
        </Flex>
      ) : (
        <Stack spacing={8}>
          {reviews.length > 0 && (
            <Box>
              <Flex align="center" gap={2} mb={3}>
                <Heading
                  size="xs"
                  textTransform="uppercase"
                  letterSpacing="wide"
                  color="ui.dim"
                >
                  To review
                </Heading>
                <Badge borderRadius="full">{reviews.length}</Badge>
              </Flex>
              <Stack spacing={3}>
                {reviews.map((c) => (
                  <Box
                    key={c.id}
                    p={4}
                    bg={cardBg}
                    borderWidth="1px"
                    borderColor={cardBorder}
                    borderRadius="lg"
                  >
                    <Flex
                      gap={4}
                      align={{ base: "stretch", md: "flex-start" }}
                      justify="space-between"
                      direction={{ base: "column", md: "row" }}
                    >
                      <Box minW={0} flex="1">
                        <Text fontWeight="semibold" noOfLines={1}>
                          {c.title || `Suggestion #${c.number}`}
                        </Text>
                        <Flex
                          gap={2}
                          mt={1}
                          fontSize="sm"
                          color="ui.dim"
                          align="center"
                          wrap="wrap"
                        >
                          <Link
                            onClick={() =>
                              navigate({
                                to: "/$accountName/$projectName",
                                params: {
                                  accountName: c.owner_name,
                                  projectName: c.project_name,
                                },
                              })
                            }
                          >
                            {c.owner_name}/{c.project_name}
                          </Link>
                          <Text>·</Text>
                          <Text>From {c.author}</Text>
                          {c.doc_path && (
                            <>
                              <Text>·</Text>
                              <Text>{c.doc_path}</Text>
                            </>
                          )}
                        </Flex>
                      </Box>
                      {c.pr_url && (
                        <Button
                          as={Link}
                          href={c.pr_url}
                          isExternal
                          size="sm"
                          variant="primary"
                          flexShrink={0}
                          _hover={{ textDecoration: "none" }}
                        >
                          Review PR #{c.pr_number}
                        </Button>
                      )}
                    </Flex>
                  </Box>
                ))}
              </Stack>
            </Box>
          )}
          {groupRequests(requests, Boolean(sent), Boolean(done)).map(
            (group) => (
              <Box key={group.label ?? "all"}>
                {group.label && (
                  <Flex align="center" gap={2} mb={3}>
                    <Heading
                      size="xs"
                      textTransform="uppercase"
                      letterSpacing="wide"
                      color={group.label === "Overdue" ? "red.400" : "ui.dim"}
                    >
                      {group.label}
                    </Heading>
                    <Badge borderRadius="full">{group.requests.length}</Badge>
                  </Flex>
                )}
                <Stack spacing={3}>
                  {group.requests.map((r) => {
                    const active =
                      r.status === "pending" || r.status === "accepted"
                    const overdue = Boolean(
                      active && r.due && getDaysUntil(new Date(r.due)) < 0,
                    )
                    return (
                      <Box
                        key={r.id}
                        p={4}
                        bg={cardBg}
                        borderWidth="1px"
                        borderColor={overdue ? "red.400" : cardBorder}
                        borderRadius="lg"
                      >
                        <Flex
                          gap={4}
                          align={{ base: "stretch", md: "flex-start" }}
                          justify="space-between"
                          direction={{ base: "column", md: "row" }}
                        >
                          <Box minW={0} flex="1">
                            <Text fontWeight="semibold" noOfLines={1}>
                              {r.title ||
                                `${ASKS[r.action] ?? r.action} ${
                                  r.target_path ?? "project"
                                }`}
                            </Text>
                            <Flex
                              gap={2}
                              mt={1}
                              fontSize="sm"
                              color="ui.dim"
                              align="center"
                              wrap="wrap"
                            >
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
                              <Text>·</Text>
                              <Text>
                                {sent
                                  ? `To ${getRecipient(r)}`
                                  : `From ${r.created_by ?? "unknown"}`}
                              </Text>
                              {r.due && active && (
                                <>
                                  <Text>·</Text>
                                  <Text
                                    color={overdue ? "red.400" : undefined}
                                    fontWeight={
                                      overdue ? "semibold" : undefined
                                    }
                                  >
                                    {getDueText(r.due)}
                                  </Text>
                                </>
                              )}
                              {sent && (r.n_change_sets ?? 0) > 0 && (
                                <Text>
                                  · {r.n_change_sets} suggestion
                                  {r.n_change_sets === 1 ? "" : "s"}
                                </Text>
                              )}
                              {(sent || done) && (
                                <Badge colorScheme={STATUS_COLORS[r.status]}>
                                  {r.status === "accepted"
                                    ? "in progress"
                                    : r.status}
                                </Badge>
                              )}
                            </Flex>
                            {r.message && (
                              <Text
                                mt={2}
                                fontSize="sm"
                                noOfLines={2}
                                whiteSpace="pre-line"
                              >
                                {r.message}
                              </Text>
                            )}
                          </Box>
                          {active && (
                            <ButtonGroup
                              size="sm"
                              variant="outline"
                              flexShrink={0}
                            >
                              {sent ? (
                                <Button
                                  onClick={() => setStatus(r, "cancelled")}
                                >
                                  Cancel
                                </Button>
                              ) : (
                                <>
                                  <Button
                                    variant="primary"
                                    onClick={() => void open(r)}
                                  >
                                    {r.status === "pending"
                                      ? "Accept and open"
                                      : "Open"}
                                  </Button>
                                  <Button
                                    onClick={() => setStatus(r, "completed")}
                                  >
                                    Done
                                  </Button>
                                  <Button
                                    onClick={() => setStatus(r, "declined")}
                                  >
                                    Decline
                                  </Button>
                                </>
                              )}
                            </ButtonGroup>
                          )}
                        </Flex>
                      </Box>
                    )
                  })}
                </Stack>
              </Box>
            ),
          )}
        </Stack>
      )}
      {askProject && (
        <CollabRequestModal
          isOpen={requestModal.isOpen}
          onClose={() => {
            requestModal.onClose()
            queryClient.invalidateQueries({
              queryKey: ["user", "collab-requests"],
            })
          }}
          ownerName={askProject.owner_account_name}
          projectName={askProject.name}
          isPublic={Boolean(askProject.is_public)}
        />
      )}
    </Container>
  )
}
