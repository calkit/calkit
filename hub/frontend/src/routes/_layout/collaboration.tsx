/**
 * Collaboration across projects for the signed-in user, as one list, what
 * needs them first: requests for them, e.g., a PI's reviews to do, others'
 * suggestions and comments waiting on their review, and requests they sent,
 * each opening where it's acted on.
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
  type ChangeSetToReview,
  type CollabRequestPublic,
  type PendingCommentsToReview,
  type ProjectPublic,
  ProjectsService,
} from "../../client"
import CollabRequestModal from "../../components/Projects/CollabRequestModal"
import { isLoggedIn } from "../../hooks/useAuth"
import useCustomToast from "../../hooks/useCustomToast"
import { handleError } from "../../lib/errors"
import { pageWidthNoSidebar } from "../../lib/layout"

const searchSchema = z.object({
  // Only what's for the user, or only what they sent
  show: z.enum(["inbound", "outbound"]).optional(),
  // From older links, for only what they sent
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

// One thing on the list: a request, for the user or sent by them, others'
// submitted suggestions on a project, or comments on a document, waiting on
// the user's review
type Item =
  | { kind: "request"; r: CollabRequestPublic; outbound: boolean }
  | { kind: "suggestion"; c: ChangeSetToReview }
  | { kind: "comments"; g: PendingCommentsToReview }

function getItemKey(item: Item): string {
  if (item.kind === "request") return `r:${item.r.id}`
  if (item.kind === "suggestion") return `s:${item.c.id}`
  return `c:${item.g.owner_name}/${item.g.project_name}/${item.g.doc_path}`
}

// Whether it waits on the user
function needsUser(item: Item): boolean {
  if (item.kind !== "request") return true
  const { r, outbound } = item
  if (r.status !== "pending" && r.status !== "accepted") return false
  return outbound
    ? (r.n_pending_comments ?? 0) + (r.n_to_review ?? 0) > 0
    : true
}

// What it's waiting on someone for, soonest first
function getSortTime(item: Item): number {
  if (item.kind === "request" && item.r.due && !item.outbound) {
    return new Date(item.r.due).getTime()
  }
  const when =
    item.kind === "request"
      ? item.r.created
      : item.kind === "suggestion"
        ? item.c.updated
        : item.g.latest
  // Latest first after anything due
  return Number.MAX_SAFE_INTEGER / 2 - new Date(when).getTime()
}

function Collaboration() {
  const search = Route.useSearch()
  const show = search.show ?? (search.sent ? "outbound" : undefined)
  const done = search.done
  const navigate = useNavigate({ from: Route.fullPath })
  const queryClient = useQueryClient()
  const showToast = useCustomToast()
  const cardBg = useColorModeValue("white", "gray.800")
  const cardBorder = useColorModeValue("gray.200", "gray.700")
  const requestModal = useDisclosure()
  const [askProject, setAskProject] = useState<ProjectPublic | null>(null)
  const status = done ? "done" : "active"
  // Shared with the header's count of what needs the user
  const forUserQuery = useQuery({
    queryKey: ["user", "collab-requests", { sent: false, done: Boolean(done) }],
    queryFn: () =>
      ProjectsService.getUserCollabRequests({ sent: false, status }).then(
        (response) => response.data,
      ),
  })
  const sentQuery = useQuery({
    queryKey: ["user", "collab-requests", { sent: true, done: Boolean(done) }],
    queryFn: () =>
      ProjectsService.getUserCollabRequests({ sent: true, status }).then(
        (response) => response.data,
      ),
  })
  const reviewsQuery = useQuery({
    queryKey: ["user", "change-sets", "to-review"],
    queryFn: () =>
      ProjectsService.getUserChangeSetsToReview().then(
        (response) => response.data,
      ),
    enabled: !done,
  })
  const commentsQuery = useQuery({
    queryKey: ["user", "pending-comments", "to-review"],
    queryFn: () =>
      ProjectsService.getUserPendingCommentsToReview().then(
        (response) => response.data,
      ),
    enabled: !done,
  })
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
  const getProjectParams = (ownerName: string, projectName: string) => ({
    accountName: ownerName,
    projectName,
  })
  // Accepted first, which grants what it asks, e.g., reading the project;
  // comments are made in the viewer, changes in the editor, and an
  // invitation opens the project
  const openForUser = async (r: CollabRequestPublic) => {
    if (r.status === "pending") {
      try {
        await statusMutation.mutateAsync({ request: r, status: "accepted" })
      } catch {
        return
      }
    }
    const params = getProjectParams(r.owner_name, r.project_name)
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
  // Where what answers it is reviewed: the document, whose comments are
  // accepted there, or the project's suggestions
  const openSent = (r: CollabRequestPublic) => {
    const params = getProjectParams(r.owner_name, r.project_name)
    if (r.target_path && (r.n_to_review ?? 0) === 0) {
      navigate({
        to: "/$accountName/$projectName/documents",
        params,
        search: { path: r.target_path },
      })
      return
    }
    navigate({ to: "/$accountName/$projectName/collaboration", params })
  }
  const openItem = (item: Item) => {
    if (item.kind === "request") {
      if (item.outbound) openSent(item.r)
      else void openForUser(item.r)
    } else if (item.kind === "suggestion") {
      if (item.c.pr_url) window.open(item.c.pr_url, "_blank", "noopener")
    } else {
      navigate({
        to: "/$accountName/$projectName/documents",
        params: getProjectParams(item.g.owner_name, item.g.project_name),
        search: { path: item.g.doc_path },
      })
    }
  }
  const setStatus = (
    request: CollabRequestPublic,
    status: CollabRequestPublic["status"],
  ) => statusMutation.mutate({ request, status })
  const copyLink = async (url: string) => {
    try {
      await navigator.clipboard.writeText(url)
      showToast("Link copied", "", "success")
    } catch {
      showToast("Couldn't copy link", url, "error")
    }
  }
  const askFor = (project: ProjectPublic) => {
    setAskProject(project)
    requestModal.onOpen()
  }
  const setShow = (next: "inbound" | "outbound" | undefined) =>
    navigate({
      search: (prev) => ({ ...prev, show: next, sent: undefined }),
    })
  const setDone = (next: true | undefined) =>
    navigate({ search: (prev) => ({ ...prev, done: next }) })
  // What needs the user first, then by when it's due or how recent
  const items: Item[] = [
    ...(show !== "outbound"
      ? [
          ...(reviewsQuery.data ?? []).map(
            (c): Item => ({ kind: "suggestion", c }),
          ),
          ...(commentsQuery.data ?? []).map(
            (g): Item => ({ kind: "comments", g }),
          ),
          ...(forUserQuery.data ?? []).map(
            (r): Item => ({ kind: "request", r, outbound: false }),
          ),
        ]
      : []),
    ...(show !== "inbound"
      ? (sentQuery.data ?? []).map(
          (r): Item => ({ kind: "request", r, outbound: true }),
        )
      : []),
  ]
    .filter((item) => !done || item.kind === "request")
    .sort(
      (a, b) =>
        Number(needsUser(b)) - Number(needsUser(a)) ||
        getSortTime(a) - getSortTime(b),
    )
  const isLoading =
    forUserQuery.isPending ||
    sentQuery.isPending ||
    (!done && (reviewsQuery.isPending || commentsQuery.isPending))
  const nNeedsUser = items.filter(needsUser).length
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
  const projectLink = (ownerName: string, projectName: string) => (
    <Link
      onClick={(e) => {
        e.stopPropagation()
        navigate({
          to: "/$accountName/$projectName",
          params: getProjectParams(ownerName, projectName),
        })
      }}
    >
      {ownerName}/{projectName}
    </Link>
  )
  const renderItem = (item: Item) => {
    const attention = needsUser(item)
    let title: string
    const details: React.ReactNode[] = []
    let message: string | null = null
    let actions: React.ReactNode = null
    let overdue = false
    if (item.kind === "suggestion") {
      const { c } = item
      title = c.title || `Suggestion #${c.number}`
      details.push(projectLink(c.owner_name, c.project_name))
      details.push(<Text>From {c.author}</Text>)
      if (c.doc_path) details.push(<Text>{c.doc_path}</Text>)
      details.push(<Badge colorScheme="purple">suggestion</Badge>)
      actions = c.pr_url && (
        <Button size="sm" variant="primary">
          Review PR #{c.pr_number}
        </Button>
      )
    } else if (item.kind === "comments") {
      const { g } = item
      title = `${g.n_comments} comment${g.n_comments === 1 ? "" : "s"} on ${
        g.doc_path
      }`
      details.push(projectLink(g.owner_name, g.project_name))
      details.push(<Badge colorScheme="purple">pending review</Badge>)
      actions = (
        <Button size="sm" variant="primary">
          Review
        </Button>
      )
    } else {
      const { r, outbound } = item
      const active = r.status === "pending" || r.status === "accepted"
      overdue = Boolean(
        !outbound && active && r.due && getDaysUntil(new Date(r.due)) < 0,
      )
      title =
        r.title || `${ASKS[r.action] ?? r.action} ${r.target_path ?? "project"}`
      message = r.message ?? null
      details.push(projectLink(r.owner_name, r.project_name))
      details.push(
        <Text>
          {outbound
            ? `To ${getRecipient(r)}`
            : `From ${r.created_by ?? "unknown"}`}
        </Text>,
      )
      if (r.due && active) {
        details.push(
          <Text
            color={overdue ? "red.400" : undefined}
            fontWeight={overdue ? "semibold" : undefined}
          >
            {getDueText(r.due)}
          </Text>,
        )
      }
      if (outbound && (r.n_pending_comments ?? 0) > 0) {
        details.push(
          <Text color="purple.400" fontWeight="semibold">
            {r.n_pending_comments} comment
            {r.n_pending_comments === 1 ? "" : "s"} to review
          </Text>,
        )
      }
      if (outbound && (r.n_to_review ?? 0) > 0) {
        details.push(
          <Text color="purple.400" fontWeight="semibold">
            {r.n_to_review} suggestion{r.n_to_review === 1 ? "" : "s"} to review
          </Text>,
        )
      }
      if (outbound || done) {
        details.push(
          <Badge colorScheme={STATUS_COLORS[r.status]}>
            {r.status === "accepted" ? "in progress" : r.status}
          </Badge>,
        )
      }
      if (active) {
        actions = outbound ? (
          <>
            {r.url && (
              <Button onClick={() => void copyLink(r.url!)}>Copy link</Button>
            )}
            <Button onClick={() => setStatus(r, "cancelled")}>Cancel</Button>
          </>
        ) : (
          <>
            <Button variant="primary" onClick={() => void openForUser(r)}>
              {r.status === "pending" ? "Accept and open" : "Open"}
            </Button>
            <Button onClick={() => setStatus(r, "completed")}>Done</Button>
            <Button onClick={() => setStatus(r, "declined")}>Decline</Button>
          </>
        )
      }
    }
    return (
      <Box
        key={getItemKey(item)}
        p={4}
        bg={cardBg}
        borderWidth="1px"
        borderColor={overdue ? "red.400" : cardBorder}
        borderLeftWidth={attention ? "4px" : "1px"}
        borderLeftColor={
          overdue ? "red.400" : attention ? "ui.main" : cardBorder
        }
        borderRadius="lg"
        cursor="pointer"
        _hover={{ borderColor: "ui.main" }}
        onClick={() => openItem(item)}
      >
        <Flex
          gap={4}
          align={{ base: "stretch", md: "flex-start" }}
          justify="space-between"
          direction={{ base: "column", md: "row" }}
        >
          <Box minW={0} flex="1">
            <Text fontWeight="semibold" noOfLines={1}>
              {title}
            </Text>
            <Flex
              gap={2}
              mt={1}
              fontSize="sm"
              color="ui.dim"
              align="center"
              wrap="wrap"
            >
              {details.map((d, k) => (
                <Flex key={k} gap={2} align="center">
                  {k > 0 && <Text>·</Text>}
                  {d}
                </Flex>
              ))}
            </Flex>
            {message && (
              <Text mt={2} fontSize="sm" noOfLines={2} whiteSpace="pre-line">
                {message}
              </Text>
            )}
          </Box>
          {actions && (
            <ButtonGroup
              size="sm"
              variant="outline"
              flexShrink={0}
              onClick={(e) => e.stopPropagation()}
            >
              {actions}
            </ButtonGroup>
          )}
        </Flex>
      </Box>
    )
  }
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
      <Flex gap={3} mb={6} wrap="wrap" align="center">
        <ButtonGroup size="sm" isAttached variant="outline">
          <Button isActive={!show} onClick={() => setShow(undefined)}>
            All
          </Button>
          <Button
            isActive={show === "inbound"}
            onClick={() => setShow("inbound")}
          >
            For you
          </Button>
          <Button
            isActive={show === "outbound"}
            onClick={() => setShow("outbound")}
          >
            Sent
          </Button>
        </ButtonGroup>
        <ButtonGroup size="sm" isAttached variant="outline">
          <Button isActive={!done} onClick={() => setDone(undefined)}>
            Active
          </Button>
          <Button isActive={Boolean(done)} onClick={() => setDone(true)}>
            Done
          </Button>
        </ButtonGroup>
        {!done && nNeedsUser > 0 && (
          <Badge colorScheme="teal" borderRadius="full" px={2}>
            {nNeedsUser} need{nNeedsUser === 1 ? "s" : ""} you
          </Badge>
        )}
      </Flex>
      {isLoading ? (
        <Stack spacing={3}>
          <Skeleton height="72px" borderRadius="lg" />
          <Skeleton height="72px" borderRadius="lg" />
        </Stack>
      ) : items.length === 0 ? (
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
          <Icon
            as={show === "outbound" ? FiSend : FiInbox}
            boxSize={8}
            color="ui.dim"
          />
          <Heading size="sm">
            {done
              ? "Nothing done yet"
              : show === "outbound"
                ? "No requests sent"
                : "Nothing waiting on you"}
          </Heading>
          <Text color="ui.dim" maxW="480px">
            Ask collaborators to view, comment on, suggest changes to, or edit
            your work; what comes back lands here.
          </Text>
          {!done && askButton}
        </Flex>
      ) : (
        <Stack spacing={3}>{items.map(renderItem)}</Stack>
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
