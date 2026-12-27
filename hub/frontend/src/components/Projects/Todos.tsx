/**
 * To-dos as pages list them: rows or a board in lanes to drag them
 * between, each opening where it's dealt with: a comment's in its document's
 * viewer, and the rest in a modal with what it asks, its conversation, and
 * what can be done about it, e.g., a suggestion's changes to review and
 * merge.
 */
import {
  Badge,
  Box,
  Button,
  Checkbox,
  Flex,
  HStack,
  Heading,
  Input,
  Link,
  Modal,
  ModalBody,
  ModalCloseButton,
  ModalContent,
  ModalFooter,
  ModalHeader,
  ModalOverlay,
  Select,
  SimpleGrid,
  Skeleton,
  Stack,
  Text,
  Textarea,
  useColorModeValue,
} from "@chakra-ui/react"
import {
  type QueryClient,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query"
import { useNavigate, useSearch } from "@tanstack/react-router"
import type { AxiosError } from "axios"
import { useEffect, useMemo, useState } from "react"
import { FaGithub } from "react-icons/fa"
import {
  ProjectsService,
  type SuggestionChange,
  type TodoPublic,
} from "../../client"
import { isLoggedIn } from "../../hooks/useAuth"
import useCustomToast from "../../hooks/useCustomToast"
import useProject, {
  useProjectPresentations,
  useProjectPublications,
} from "../../hooks/useProject"
import { getEditorKind, listDocuments } from "../../lib/documents"
import { handleError } from "../../lib/errors"
import { getAccessLinkToken } from "../../lib/guestAccess"
import {
  ArtifactCompareModal,
  type ArtifactKind,
} from "../Common/ArtifactCompareModal"
import Markdown from "../Common/Markdown"
import DocumentViewer from "../Documents/DocumentViewer"
import { timeAgo } from "./RecentChanges"
import SuggestionReview, { getChangesKey } from "./SuggestionReview"
import { CollaboratorOptions } from "./TodoModal"

const DAY_MS = 24 * 60 * 60 * 1000

// Times from the API are UTC, which some leave unmarked
const getTimeAgo = (time: string) =>
  timeAgo(/[zZ]|[+-]\d\d:?\d\d$/.test(time) ? time : `${time}Z`)

// Days from today, where the user is, to the day a to-do is due, e.g., 0
// for later today
function getDaysUntil(date: Date): number {
  const now = new Date()
  const today = Date.UTC(now.getFullYear(), now.getMonth(), now.getDate())
  const day = Date.UTC(
    date.getUTCFullYear(),
    date.getUTCMonth(),
    date.getUTCDate(),
  )
  return Math.round((day - today) / DAY_MS)
}

// The day a to-do is due, kept as that day's end in UTC, which the hub
// gives without saying so; a calendar day, so read by its UTC parts, as
// emails give it
export function getDueDate(due: string): Date {
  return new Date(/(Z|[+-]\d\d:?\d\d)$/i.test(due) ? due : `${due}Z`)
}

// When it's due, e.g., "Due tomorrow" or "Overdue by 2 days"
function getDueText(due: string): string {
  const date = getDueDate(due)
  const days = getDaysUntil(date)
  if (days < -1) return `Overdue by ${-days} days`
  if (days === -1) return "Due yesterday"
  if (days === 0) return "Due today"
  if (days === 1) return "Due tomorrow"
  if (days < 14) return `Due in ${days} days`
  return `Due ${date.toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
    timeZone: "UTC",
  })}`
}

// What it says, if it has no title, e.g., a comment's text
function getTodoTitle(todo: TodoPublic): string {
  if (todo.title) return todo.title
  if (todo.kind === "comment") {
    return `Comment on ${todo.doc_path ?? todo.path ?? "document"}`
  }
  if (todo.kind === "suggestion") {
    return `Suggestion for ${todo.doc_path ?? "project"}`
  }
  return todo.body?.split("\n")[0] || `To-do #${todo.number}`
}

// Its state, beyond open or closed, e.g., a comment pending review
function getStateText(todo: TodoPublic): string | null {
  if (todo.kind === "comment") {
    return {
      pending: "Pending review",
      in_source: "In document",
      rejected: "Rejected",
    }[todo.comment_state ?? "pending"]
  }
  if (todo.kind === "suggestion") {
    return {
      draft: "Draft",
      submitted: "Submitted",
      merged: "Merged",
      closed: "Closed",
    }[todo.suggestion_state ?? "draft"]
  }
  return null
}

type Lane = NonNullable<TodoPublic["lane"]>

const LANES: { key: Lane; label: string }[] = [
  { key: "backlog", label: "Backlog" },
  { key: "ready", label: "Ready" },
  { key: "in_progress", label: "In progress" },
  { key: "awaiting", label: "Awaiting input" },
  { key: "done", label: "Done" },
]

// How far back the Done lane goes, in days, kept in the browser
const DONE_DAYS_KEY = "calkit:todos:done-days"
const DONE_DAYS = [
  { days: 7, label: "Past week" },
  { days: 14, label: "Past 2 weeks" },
  { days: 30, label: "Past month" },
  { days: 0, label: "All" },
]

// Whether someone may move it between lanes; a comment or suggestion is
// closed where it's dealt with, e.g., by merging, so it stays in or out of
// Done
function canMoveTo(todo: TodoPublic, lane: Lane): boolean {
  if (todo.lane === lane) return false
  return !todo.kind || (lane === "done") === (todo.lane === "done")
}

// Whether someone can open its project, and so do anything with it; one
// assigned to them stays listed after they lose access
function hasAccess(todo: TodoPublic): boolean {
  return (
    todo.has_access !== false ||
    Boolean(getAccessLinkToken(todo.owner_name, todo.project_name))
  )
}

// Whether someone may close or move it, as the API allows: a writer,
// whoever made it, whoever's turn it is, or whoever has the link it was sent
// through
function canChange(todo: TodoPublic, userHasWriteAccess: boolean): boolean {
  if (!hasAccess(todo)) return false
  return (
    userHasWriteAccess ||
    Boolean(todo.mine || todo.needs_user) ||
    Boolean(
      todo.has_link && getAccessLinkToken(todo.owner_name, todo.project_name),
    )
  )
}

// Reads a project's to-dos again, with the comment threads closing one
// resolves, done once they're current
function invalidateTodos(
  queryClient: QueryClient,
  ownerName: string,
  projectName: string,
) {
  const projectKey = ["projects", ownerName, projectName]
  return Promise.all([
    queryClient.invalidateQueries({ queryKey: ["user", "todos"] }),
    queryClient.invalidateQueries({ queryKey: [...projectKey, "todos"] }),
    queryClient.invalidateQueries({ queryKey: [...projectKey, "comments"] }),
  ])
}

// Pages for what a comment made into a GitHub issue was on, by its kind
const ARTIFACT_ROUTES: Record<string, string> = {
  figure: "figures",
  publication: "publications",
  notebook: "notebooks",
  file: "files",
}

// What's open, kept in the address, so it's there after a reload, with the
// page behind left as it was
interface OpenSearch {
  // The to-do, by number, or across projects, as owner/project/number
  todo?: number | string
  // What's shown over the to-dos, e.g., a figure or document, by path
  show?: string
  show_as?: string
  // The comment it opens on, by its thread's ID, or issue:number for the
  // one with that issue
  comment?: string
  // Whether the to-do itself is shown, rather than what it's about
  details?: boolean
}

const CLOSED: OpenSearch = {
  todo: undefined,
  details: undefined,
  show: undefined,
  show_as: undefined,
  comment: undefined,
}

// With what a document's viewer keeps there too
const SHOWN_CLOSED = {
  show: undefined,
  show_as: undefined,
  comment: undefined,
  view: undefined,
  file: undefined,
  diff: undefined,
  at: undefined,
  section: undefined,
}

// What a link to something of a project is to, e.g., to a figure's page
function getLinkedArtifact(
  href: string,
  todo: TodoPublic,
): { path: string; kind: string } | null {
  let url: URL
  try {
    url = new URL(href, window.location.href)
  } catch {
    return null
  }
  const [, ownerName, projectName, page] = url.pathname.split("/")
  const path = url.searchParams.get("path")
  const kind =
    page === "documents"
      ? "document"
      : Object.keys(ARTIFACT_ROUTES).find((k) => ARTIFACT_ROUTES[k] === page)
  if (
    ownerName !== todo.owner_name ||
    projectName !== todo.project_name ||
    !path ||
    !kind
  ) {
    return null
  }
  return { path, kind }
}

// Where a to-do about a document's comment is dealt with, rather than in a
// modal of its own: its document's viewer, on the comment
function getTodoDocument(todo: TodoPublic): OpenSearch | null {
  if (todo.kind !== "comment" || todo.comment_state === "rejected") return null
  const path = todo.doc_path ?? todo.path
  if (!path) return null
  return {
    show: path,
    show_as: "document",
    comment:
      todo.comment_state === "pending"
        ? `pending:${todo.number}`
        : todo.thread_id ?? undefined,
  }
}

// What a to-do is about, if something of its project with a viewer, e.g.,
// a figure commented on, which its card opens on the comment. A suggestion
// is reviewed as its to-do, and one about the project is only that.
function getTodoTarget(todo: TodoPublic): OpenSearch | null {
  if (todo.kind === "comment") return getTodoDocument(todo)
  if (todo.kind) return null
  // Its thread there is the one with its issue
  const comment = todo.issue_number ? `issue:${todo.issue_number}` : undefined
  if (
    todo.target_path &&
    todo.target_kind &&
    !["project", "path"].includes(todo.target_kind)
  ) {
    return { show: todo.target_path, show_as: todo.target_kind, comment }
  }
  // One from an issue made by a comment says what on where it starts
  const link = todo.body?.match(
    /^Comment (?:from .+? )?on \[[^\]]*\]\(([^)\s]+)\)/,
  )
  const linked = link ? getLinkedArtifact(link[1], todo) : null
  return linked ? { show: linked.path, show_as: linked.kind, comment } : null
}

interface TodosProps {
  todos: TodoPublic[]
  isLoading: boolean
  // Across projects, so each says which
  showProject?: boolean
  board?: boolean
  // As a checklist, e.g., on a project's home page, rather than cards
  checklist?: boolean
  emptyText: string
  // Text to show only those matching, e.g., in a title or who it's from
  query?: string
  // On their one project, for moving its cards; across projects, every
  // to-do listed is the user's to move
  userHasWriteAccess?: boolean
}

const Todos = ({
  todos: allTodos,
  isLoading,
  showProject = false,
  board = false,
  checklist = false,
  emptyText,
  query = "",
  userHasWriteAccess = false,
}: TodosProps) => {
  const search = useSearch({ strict: false }) as OpenSearch
  const navigate = useNavigate()
  const setOpen = (change: OpenSearch, replace = false) =>
    navigate({
      to: ".",
      replace,
      search: (prev: any) => ({ ...prev, ...change }),
    } as any)
  const getKey = (todo: TodoPublic) =>
    showProject
      ? `${todo.owner_name}/${todo.project_name}/${todo.number}`
      : String(todo.number)
  const opened =
    search.todo == null
      ? null
      : allTodos.find((t) => getKey(t) === String(search.todo)) ?? null
  const words = query.toLowerCase().split(/\s+/).filter(Boolean)
  const todos = words.length
    ? allTodos.filter((t) => {
        const text = [
          getTodoTitle(t),
          t.body,
          t.creator,
          t.assignee,
          t.assignee_email,
          t.path,
          t.doc_path,
          t.target_path,
          `${t.owner_name}/${t.project_name}`,
          `#${t.number}`,
        ]
          .join("\n")
          .toLowerCase()
        return words.every((word) => text.includes(word))
      })
    : allTodos
  // A card opens what its to-do is about, if that has a viewer, and its
  // number the to-do itself
  const open = (todo: TodoPublic, details = false) => {
    const target = details || !hasAccess(todo) ? null : getTodoTarget(todo)
    setOpen({
      ...CLOSED,
      todo: showProject ? getKey(todo) : todo.number,
      ...(target ?? { details: true }),
    })
  }
  // A comment's to-do opened by its number alone, e.g., from a
  // notification, shows its document too
  const direct =
    opened && !search.details && hasAccess(opened)
      ? getTodoDocument(opened)
      : null
  const directPath = search.show ? null : direct?.show
  // biome-ignore lint/correctness/useExhaustiveDependencies: only when what's opened changes
  useEffect(() => {
    if (direct && directPath) setOpen(direct, true)
  }, [directPath])
  // A document is shown in its viewer, which has its comments
  const showsDocument =
    search.show_as === "document" || search.show_as === "publication"
  // Back to the to-do it was opened from, or else the to-dos
  const closeShown = () =>
    setOpen(search.details ? SHOWN_CLOSED : { ...CLOSED, ...SHOWN_CLOSED })
  const laneBg = useColorModeValue("gray.50", "whiteAlpha.50")
  const overBg = useColorModeValue("blue.50", "whiteAlpha.200")
  const queryClient = useQueryClient()
  const showToast = useCustomToast()
  const [dragged, setDragged] = useState<TodoPublic | null>(null)
  const [overLane, setOverLane] = useState<Lane | null>(null)
  const [doneDays, setDoneDays] = useState(() => {
    try {
      const kept = localStorage.getItem(DONE_DAYS_KEY)
      return kept === null ? 14 : Number(kept) || 0
    } catch {
      return 14
    }
  })
  const moveMutation = useMutation({
    mutationFn: ({ todo, lane }: { todo: TodoPublic; lane: Lane }) =>
      ProjectsService.patchProjectTodo({
        owner_name: todo.owner_name,
        project_name: todo.project_name,
        number: todo.number,
        todoPatch: { lane },
      }),
    // Still moving until the list is read again, unless it failed
    onSettled: (_data, error, { todo }) => {
      const refreshed = invalidateTodos(
        queryClient,
        todo.owner_name,
        todo.project_name,
      )
      return error ? undefined : refreshed
    },
    onError: (err: AxiosError) => handleError(err, showToast),
  })
  if (isLoading) {
    return (
      <Stack>
        {[0, 1, 2].map((i) => (
          <Skeleton key={i} height="56px" />
        ))}
      </Stack>
    )
  }
  const renderRow = (todo: TodoPublic) =>
    checklist ? (
      <TodoCheckRow key={todo.id} todo={todo} onOpen={() => open(todo, true)} />
    ) : (
      <TodoRow
        key={todo.id}
        todo={todo}
        showProject={showProject}
        compact={board}
        onOpen={() => open(todo)}
        onOpenDetails={() => open(todo, true)}
        onDragChange={
          board &&
          (showProject ? hasAccess(todo) : canChange(todo, userHasWriteAccess))
            ? setDragged
            : undefined
        }
      />
    )
  // Shown where it was dropped until the list comes back
  const moving = moveMutation.isPending ? moveMutation.variables : null
  const getShownLane = (todo: TodoPublic): Lane =>
    moving?.todo.id === todo.id ? moving.lane : todo.lane ?? "ready"
  const doneSince = doneDays ? Date.now() - doneDays * 86_400_000 : 0
  const isShown = (todo: TodoPublic) =>
    getShownLane(todo) !== "done" ||
    !doneSince ||
    new Date(`${todo.closed ?? todo.updated}Z`).getTime() >= doneSince
  return (
    <>
      {board ? (
        <SimpleGrid
          columns={{ base: 1, md: LANES.length }}
          spacing={3}
          alignItems="start"
        >
          {LANES.map((lane) => {
            // Soonest due first, then latest updated
            const inLane = todos
              .filter((t) => getShownLane(t) === lane.key && isShown(t))
              .sort(
                (a, b) =>
                  (a.due ?? "9").localeCompare(b.due ?? "9") ||
                  b.updated.localeCompare(a.updated),
              )
            const droppable = Boolean(dragged && canMoveTo(dragged, lane.key))
            return (
              <Box
                key={lane.key}
                bg={droppable && overLane === lane.key ? overBg : laneBg}
                borderRadius="md"
                p={2}
                minH="120px"
                minW={0}
                onDragOver={(e) => {
                  if (!droppable) return
                  e.preventDefault()
                  setOverLane(lane.key)
                }}
                onDragLeave={() =>
                  setOverLane((over) => (over === lane.key ? null : over))
                }
                onDrop={(e) => {
                  e.preventDefault()
                  setOverLane(null)
                  if (dragged && droppable) {
                    moveMutation.mutate({ todo: dragged, lane: lane.key })
                  }
                  setDragged(null)
                }}
              >
                <Flex align="center" mb={2} px={1} gap={2}>
                  <Heading size="xs" flex="1">
                    {lane.label} ({inLane.length})
                  </Heading>
                  {lane.key === "done" && (
                    <Select
                      size="xs"
                      variant="unstyled"
                      width="auto"
                      aria-label="Done lane goes back"
                      value={doneDays}
                      onChange={(e) => {
                        const days = Number(e.target.value)
                        setDoneDays(days)
                        try {
                          localStorage.setItem(DONE_DAYS_KEY, String(days))
                        } catch {
                          // Not allowed, so it's only for now
                        }
                      }}
                    >
                      {DONE_DAYS.map((option) => (
                        <option key={option.days} value={option.days}>
                          {option.label}
                        </option>
                      ))}
                    </Select>
                  )}
                </Flex>
                <Stack spacing={2}>{inLane.map(renderRow)}</Stack>
              </Box>
            )
          })}
        </SimpleGrid>
      ) : todos.length ? (
        <Stack spacing={checklist ? 1 : 2}>{todos.map(renderRow)}</Stack>
      ) : (
        <Text color="ui.dim">{emptyText}</Text>
      )}
      {opened && !direct && !search.show && (
        <TodoDetail
          todo={opened}
          isOwn={showProject}
          onClose={() => setOpen(CLOSED)}
          onShow={(path, kind) =>
            setOpen({
              details: true,
              show: path,
              show_as: kind,
              comment: getTodoTarget(opened)?.comment,
            })
          }
        />
      )}
      {opened && search.show && showsDocument && (
        <TodoDocument
          key={search.show}
          todo={opened}
          path={search.show}
          onClose={closeShown}
        />
      )}
      {opened && search.show && !showsDocument && (
        <ArtifactCompareModal
          isOpen
          onClose={closeShown}
          ownerName={opened.owner_name}
          projectName={opened.project_name}
          path={search.show}
          kind={
            (search.show_as && search.show_as in ARTIFACT_ROUTES
              ? search.show_as
              : "file") as ArtifactKind
          }
          focusedIssue={
            search.comment?.startsWith("issue:")
              ? Number(search.comment.slice(6))
              : undefined
          }
        />
      )}
    </>
  )
}

interface TodoRowProps {
  todo: TodoPublic
  showProject: boolean
  // In a board's lane, which is narrow
  compact?: boolean
  onOpen: () => void
  // Opens the to-do itself, when the card opens what it's about
  onOpenDetails: () => void
  // Says when it's picked up to drag to another lane, and let go
  onDragChange?: (todo: TodoPublic | null) => void
}

// One to-do: what, where, who, and when, with what it needs from the user
function TodoRow({
  todo,
  showProject,
  compact = false,
  onOpen,
  onOpenDetails,
  onDragChange,
}: TodoRowProps) {
  const githubUrl = todo.issue_url ?? todo.pr_url
  const borderColor = useColorModeValue("gray.200", "gray.600")
  const state = getStateText(todo)
  const assignee = todo.assignee ?? todo.assignee_email
  const who = todo.mine
    ? assignee
      ? `To ${assignee}`
      : "Unassigned"
    : `From ${todo.creator}`
  return (
    <Box
      borderWidth={1}
      borderColor={todo.needs_user ? "blue.300" : borderColor}
      borderRadius="md"
      p={compact ? 2 : 3}
      cursor="pointer"
      onClick={onOpen}
      draggable={Boolean(onDragChange)}
      onDragStart={(e) => {
        e.dataTransfer.setData("text/plain", String(todo.number))
        e.dataTransfer.effectAllowed = "move"
        onDragChange?.(todo)
      }}
      onDragEnd={() => onDragChange?.(null)}
    >
      <Flex justify="space-between" gap={2} wrap="wrap">
        <Box minW={0}>
          <Text
            fontWeight="semibold"
            fontSize={compact ? "sm" : undefined}
            noOfLines={compact ? 3 : 1}
          >
            {getTodoTitle(todo)}
          </Text>
          <Text
            fontSize={compact ? "xs" : "sm"}
            color="ui.dim"
            noOfLines={compact ? 2 : 1}
          >
            {showProject && `${todo.owner_name}/${todo.project_name} · `}
            <Link
              title="Open to-do"
              onClick={(e) => {
                e.stopPropagation()
                onOpenDetails()
              }}
            >
              #{todo.number}
            </Link>
            {todo.target_path && ` · ${todo.target_path}`} · {who} ·{" "}
            {getTimeAgo(todo.updated)}
          </Text>
        </Box>
        <HStack spacing={1} flexShrink={0} flexWrap="wrap">
          {githubUrl && (
            <Link
              href={githubUrl}
              isExternal
              aria-label={todo.issue_url ? "Issue on GitHub" : "PR on GitHub"}
              title={
                todo.issue_url
                  ? `Issue #${todo.issue_number} on GitHub`
                  : `PR #${todo.pr_number} on GitHub`
              }
              color="ui.dim"
              display="flex"
              onClick={(e) => e.stopPropagation()}
            >
              <FaGithub />
            </Link>
          )}
          {todo.due && todo.status === "open" && (
            <Badge
              colorScheme={
                getDaysUntil(getDueDate(todo.due)) < 0 ? "red" : "yellow"
              }
            >
              {getDueText(todo.due)}
            </Badge>
          )}
          {!hasAccess(todo) && <Badge>No access</Badge>}
          {state && <Badge colorScheme="purple">{state}</Badge>}
          {todo.pr_conflicts && <Badge colorScheme="red">Conflicts</Badge>}
          {(todo.n_children ?? 0) > 0 && (
            <Badge>
              {todo.n_children} back
              {todo.n_children_open ? `, ${todo.n_children_open} open` : ""}
            </Badge>
          )}
          {todo.status !== "open" && (
            <Badge colorScheme={todo.status === "done" ? "green" : "gray"}>
              {todo.status === "done" ? "Done" : "Dismissed"}
            </Badge>
          )}
        </HStack>
      </Flex>
    </Box>
  )
}

// One to-do as a line to check off, opening it for the rest
function TodoCheckRow({
  todo,
  onOpen,
}: { todo: TodoPublic; onOpen: () => void }) {
  const queryClient = useQueryClient()
  const showToast = useCustomToast()
  const { userHasWriteAccess } = useProject(todo.owner_name, todo.project_name)
  const mutation = useMutation({
    mutationFn: (status: "open" | "done") =>
      ProjectsService.patchProjectTodo({
        owner_name: todo.owner_name,
        project_name: todo.project_name,
        number: todo.number,
        todoPatch: { status },
      }),
    onSuccess: () =>
      invalidateTodos(queryClient, todo.owner_name, todo.project_name),
    onError: (err: AxiosError) => handleError(err, showToast),
  })
  const state = getStateText(todo)
  return (
    <Flex alignItems="flex-start">
      {/* A comment or suggestion is closed where it's dealt with, e.g.,
          by merging it, not checked off */}
      <Checkbox
        aria-label={`Mark #${todo.number} done`}
        isChecked={
          mutation.isPending
            ? mutation.variables === "done"
            : todo.status !== "open"
        }
        isDisabled={
          Boolean(todo.kind) ||
          !canChange(todo, userHasWriteAccess) ||
          mutation.isPending
        }
        onChange={(e) => mutation.mutate(e.target.checked ? "done" : "open")}
        mt={1}
      />
      <Text ml={2}>
        <Link onClick={onOpen}>{getTodoTitle(todo)}</Link>{" "}
        <Text as="span" color="ui.dim" fontSize="sm">
          #{todo.number}
          {state ? ` · ${state}` : ""}
          {todo.due && todo.status === "open"
            ? ` · ${getDueText(todo.due)}`
            : ""}
        </Text>
      </Text>
    </Flex>
  )
}

interface TodoDetailProps {
  todo: TodoPublic
  // Listed as the user's across projects, so theirs to change, e.g., to
  // reopen once done, when it's no longer their turn
  isOwn?: boolean
  onClose: () => void
  // Show something of its project over the to-dos, e.g., a figure
  onShow: (path: string, kind: string) => void
}

/**
 * A to-do's document in its viewer, with its comments, over the to-dos, where
 * someone who can't write does what they were asked to there, e.g., comment.
 */
function TodoDocument({
  todo,
  path,
  onClose,
}: { todo: TodoPublic; path: string; onClose: () => void }) {
  const ownerName = todo.owner_name
  const projectName = todo.project_name
  const navigate = useNavigate()
  const { userHasWriteAccess, projectRequest } = useProject(
    ownerName,
    projectName,
  )
  const documentsQuery = useQuery({
    queryKey: ["projects", ownerName, projectName, "documents", undefined],
    queryFn: () =>
      ProjectsService.getProjectDocuments({
        owner_name: ownerName,
        project_name: projectName,
      }).then((response) => response.data),
  })
  const { publicationsRequest } = useProjectPublications(ownerName, projectName)
  const { presentationsRequest } = useProjectPresentations(
    ownerName,
    projectName,
  )
  const docs = useMemo(
    () =>
      listDocuments(
        documentsQuery.data ?? [],
        publicationsRequest.data ?? [],
        presentationsRequest.data ?? [],
      ),
    [documentsQuery.data, publicationsRequest.data, presentationsRequest.data],
  )
  const isLoading =
    projectRequest.isPending ||
    documentsQuery.isPending ||
    publicationsRequest.isPending ||
    presentationsRequest.isPending
  const doc =
    docs.find((d) => d.path === path) ?? docs.find((d) => d.sourcePath === path)
  // What someone who can't write may do there, shared with the document's
  // page, which asks the same
  const asksAccess = !isLoading && !userHasWriteAccess && Boolean(doc)
  const accessQuery = useQuery({
    queryKey: [
      "projects",
      ownerName,
      projectName,
      "part-access",
      "current",
      path,
      isLoggedIn(),
    ],
    queryFn: () =>
      ProjectsService.getProjectCurrentPartAccess({
        owner_name: ownerName,
        project_name: projectName,
        path,
      }).then((response) => response.data),
    enabled: asksAccess,
  })
  if (isLoading || (asksAccess && accessQuery.isPending)) return null
  const access = userHasWriteAccess ? null : accessQuery.data ?? null
  const action = access?.action ?? ""
  // LaTeX's editor is for writers
  const editorKind = doc?.sourcePath ? getEditorKind(doc.sourcePath) : null
  const canEdit =
    userHasWriteAccess ||
    (["suggest", "edit"].includes(action) &&
      editorKind !== null &&
      editorKind !== "latex")
  // Not one of the project's documents, so shown as any file is
  if (!doc) {
    return (
      <ArtifactCompareModal
        isOpen
        onClose={onClose}
        ownerName={ownerName}
        projectName={projectName}
        path={path}
        kind="file"
      />
    )
  }
  return (
    <DocumentViewer
      doc={doc}
      ownerName={ownerName}
      projectName={projectName}
      canWrite={userHasWriteAccess}
      userHasWriteAccess={userHasWriteAccess}
      isPublic={Boolean(projectRequest.data?.is_public)}
      commentRequest={
        access && ["comment", "suggest", "edit"].includes(action)
          ? {
              allowsAnyone: access.via === "link",
              personal: access.personal ?? false,
              trusted: access.trusted ?? false,
              note: null,
              parentNumber: access.todo_number ?? null,
            }
          : null
      }
      onClose={onClose}
      onEdit={
        canEdit && doc.sourcePath
          ? () =>
              navigate({
                to: "/$accountName/$projectName/documents",
                params: { accountName: ownerName, projectName },
                search: { path: doc.path, editor_open: true },
              })
          : undefined
      }
    />
  )
}

// A to-do opened: what it asks, its conversation, and what can be done
function TodoDetail({ todo, isOwn, onClose, onShow }: TodoDetailProps) {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const showToast = useCustomToast()
  const [reply, setReply] = useState("")
  // A suggestion's changes not yet accepted or dismissed in its review
  const [nUnreviewed, setNUnreviewed] = useState(0)
  const canOpen = hasAccess(todo)
  const { userHasWriteAccess } = useProject(todo.owner_name, todo.project_name)
  const params = {
    owner_name: todo.owner_name,
    project_name: todo.project_name,
    number: todo.number,
  }
  const repliesKey = [
    "projects",
    todo.owner_name,
    todo.project_name,
    "todos",
    todo.number,
    "replies",
  ]
  const repliesQuery = useQuery({
    queryKey: repliesKey,
    queryFn: () =>
      ProjectsService.getProjectTodoReplies(params).then(
        (response) => response.data,
      ),
    enabled: canOpen,
  })
  // Returned from a mutation's callback, it's pending until they're current
  const refresh = () =>
    invalidateTodos(queryClient, todo.owner_name, todo.project_name)
  const replyMutation = useMutation({
    mutationFn: (status: "done" | "dismissed" | null) =>
      ProjectsService.postProjectTodoReply({
        ...params,
        todoReplyPost: { body: reply.trim() || null, status },
      }),
    onSuccess: () => {
      setReply("")
      return refresh()
    },
    onError: (err: AxiosError) => handleError(err, showToast),
  })
  const statusMutation = useMutation({
    mutationFn: (status: "open" | "done" | "dismissed") =>
      ProjectsService.patchProjectTodo({ ...params, todoPatch: { status } }),
    onSuccess: refresh,
    onError: (err: AxiosError) => handleError(err, showToast),
  })
  const mergeMutation = useMutation({
    mutationFn: () => {
      // What was reviewed, so a commit made since isn't merged unseen
      const changes = queryClient.getQueryData<SuggestionChange[]>(
        getChangesKey(todo),
      )
      return ProjectsService.postProjectSuggestionMerge({
        ...params,
        body: changes
          ? {
              reviewed: Object.fromEntries(
                changes.map((c) => [c.path, c.sha ?? null]),
              ),
            }
          : undefined,
      })
    },
    onSuccess: () => {
      showToast("Merged", `#${todo.number} merged`, "success")
      return refresh()
    },
    onError: (err: AxiosError) => handleError(err, showToast),
  })
  // A guest's comment waits on the hub until a writer puts it in the source
  const acceptMutation = useMutation({
    mutationFn: () =>
      ProjectsService.postProjectCommentTodosAcceptance({
        owner_name: todo.owner_name,
        project_name: todo.project_name,
        commentTodoAcceptance: { numbers: [todo.number] },
      }),
    onSuccess: () => {
      showToast("Accepted", "Comment added to document", "success")
      return refresh()
    },
    onError: (err: AxiosError) => handleError(err, showToast),
  })
  const moveMutation = useMutation({
    mutationFn: (lane: Lane) =>
      ProjectsService.patchProjectTodo({ ...params, todoPatch: { lane } }),
    onSuccess: refresh,
    onError: (err: AxiosError) => handleError(err, showToast),
  })
  // To someone else, by username, or no one
  const assignMutation = useMutation({
    mutationFn: (accountName: string) =>
      ProjectsService.patchProjectTodo({
        ...params,
        todoPatch: accountName
          ? { assignee_account_name: accountName }
          : { unassign: true },
      }),
    onSuccess: refresh,
    onError: (err: AxiosError) => handleError(err, showToast),
  })
  const assign = (value: string) => {
    const accountName = value.replace(/^@/, "")
    if (accountName !== (todo.assignee_account_name ?? "")) {
      assignMutation.mutate(accountName)
    }
  }
  const remindMutation = useMutation({
    mutationFn: () => ProjectsService.postProjectTodoReminder(params),
    onSuccess: () => {
      showToast(
        "Reminded",
        todo.assignee ?? todo.assignee_email ?? "",
        "success",
      )
      return refresh()
    },
    onError: (err: AxiosError) => handleError(err, showToast),
  })
  // Where it's done, e.g., a comment's document
  const path =
    todo.doc_path ??
    (todo.target_kind === "document" || todo.target_kind === "path"
      ? todo.target_path
      : null)
  const isDraft =
    todo.kind === "suggestion" && todo.suggestion_state === "draft"
  // A draft of theirs goes on in the editor, which is a page
  const open = () =>
    isDraft && todo.mine
      ? navigate({
          to: "/$accountName/$projectName/documents",
          params: {
            accountName: todo.owner_name,
            projectName: todo.project_name,
          },
          search: {
            path: path!,
            editor_open: true,
            suggestion: String(todo.number),
          },
        })
      : onShow(path!, "document")
  const copyLink = async () => {
    if (!todo.link_url) return
    await navigator.clipboard.writeText(todo.link_url)
    showToast("Copied", "Link copied", "success")
  }
  // What it links to in its project, e.g., a figure, opens over it, so
  // closing it leaves the to-dos as they were
  const openArtifact = (href: string) => {
    const linked = getLinkedArtifact(href, todo)
    if (linked) onShow(linked.path, linked.kind)
    return Boolean(linked)
  }
  const targetKind =
    !todo.kind && todo.target_kind && todo.target_kind in ARTIFACT_ROUTES
      ? (todo.target_kind as ArtifactKind)
      : null
  const isOpen = todo.status === "open"
  const isSubmitted =
    todo.kind === "suggestion" && todo.suggestion_state === "submitted"
  const isPending =
    isOpen && todo.kind === "comment" && todo.comment_state === "pending"
  const canRemind =
    canOpen &&
    todo.mine &&
    isOpen &&
    todo.waiting_on === "assignee" &&
    Boolean(todo.assignee || todo.assignee_email)
  // Shown only to whom the API lets: anyone signed in replies
  const canClose = canOpen && (isOwn || canChange(todo, userHasWriteAccess))
  const canReply = canOpen && (isLoggedIn() || canClose)
  const replies = repliesQuery.data ?? []
  return (
    <>
      <Modal
        isOpen
        onClose={onClose}
        size={todo.kind === "suggestion" ? "6xl" : "xl"}
        scrollBehavior="inside"
      >
        <ModalOverlay />
        <ModalContent>
          <ModalHeader pr={10}>
            {getTodoTitle(todo)}{" "}
            <Text as="span" color="ui.dim" fontWeight="normal">
              #{todo.number}
            </Text>
          </ModalHeader>
          <ModalCloseButton />
          <ModalBody>
            <Text fontSize="sm" color="ui.dim" mb={3}>
              {todo.owner_name}/{todo.project_name} · From {todo.creator} ·{" "}
              {todo.assignee ?? todo.assignee_email
                ? `To ${todo.assignee ?? todo.assignee_email}`
                : "Unassigned"}
              {path && ` · ${path}`}
              {todo.due && ` · ${getDueText(todo.due)}`}
              {todo.reminded && ` · Reminded ${getTimeAgo(todo.reminded)}`}
            </Text>
            {!canOpen && (
              <Text fontSize="sm" mb={3}>
                You don't have access to this project. Ask its owner for access
                to work on this to-do.
              </Text>
            )}
            {todo.highlight && (
              <Text
                color="ui.dim"
                borderLeftWidth={2}
                pl={3}
                mb={2}
                noOfLines={4}
              >
                {todo.highlight}
              </Text>
            )}
            {todo.body ? (
              <Box mb={3}>
                <Markdown onLinkClick={openArtifact} untrusted>
                  {todo.body}
                </Markdown>
              </Box>
            ) : (
              !todo.kind && (
                <Text color="ui.dim" fontSize="sm" mb={3}>
                  No description
                </Text>
              )
            )}
            <HStack spacing={3} fontSize="sm">
              {canClose && (
                <Select
                  size="xs"
                  width="auto"
                  aria-label="Lane"
                  value={
                    moveMutation.isPending
                      ? moveMutation.variables
                      : todo.lane ?? "ready"
                  }
                  isDisabled={moveMutation.isPending}
                  onChange={(e) => moveMutation.mutate(e.target.value as Lane)}
                >
                  {LANES.filter(
                    (lane) =>
                      lane.key === todo.lane || canMoveTo(todo, lane.key),
                  ).map((lane) => (
                    <option key={lane.key} value={lane.key}>
                      {lane.label}
                    </option>
                  ))}
                </Select>
              )}
              {userHasWriteAccess && (
                <>
                  <Input
                    // Shown again when someone else is assigned
                    key={todo.assignee_account_name ?? ""}
                    size="xs"
                    width="170px"
                    aria-label="Assignee"
                    placeholder="Assignee"
                    autoComplete="off"
                    list={`todo-assignees-${todo.id}`}
                    defaultValue={todo.assignee_account_name ?? ""}
                    isDisabled={assignMutation.isPending}
                    onBlur={(e) => assign(e.target.value.trim())}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") e.currentTarget.blur()
                    }}
                  />
                  <CollaboratorOptions
                    id={`todo-assignees-${todo.id}`}
                    ownerName={todo.owner_name}
                    projectName={todo.project_name}
                  />
                </>
              )}
              {todo.pr_url && (
                <Link href={todo.pr_url} isExternal>
                  PR #{todo.pr_number} on GitHub
                </Link>
              )}
              {todo.pr_conflicts && todo.pr_url && (
                <Text color="red.400">
                  Conflicts with default branch:{" "}
                  <Link href={`${todo.pr_url}/conflicts`} isExternal>
                    resolve on GitHub
                  </Link>
                </Text>
              )}
              {todo.issue_url && (
                <Link href={todo.issue_url} isExternal>
                  Issue #{todo.issue_number} on GitHub
                </Link>
              )}
            </HStack>
            {canOpen && todo.kind === "suggestion" && !todo.direct && (
              <Box mt={3}>
                <Heading size="xs" mb={2}>
                  Changes
                </Heading>
                <SuggestionReview
                  todo={todo}
                  canReview={isSubmitted && userHasWriteAccess}
                  onUnreviewedChange={setNUnreviewed}
                />
              </Box>
            )}
            <Stack spacing={3} mt={4}>
              {replies.map((r) => (
                <Box key={r.id} borderLeftWidth={2} pl={3}>
                  <Text fontSize="sm" color="ui.dim">
                    {r.author} · {getTimeAgo(r.created)}
                  </Text>
                  <Text whiteSpace="pre-wrap">{r.body}</Text>
                </Box>
              ))}
            </Stack>
            {isOpen && canReply && (
              <Textarea
                mt={4}
                autoComplete="off"
                value={reply}
                onChange={(e) => setReply(e.target.value)}
                placeholder={
                  todo.issue_url && userHasWriteAccess
                    ? "Reply (also posted to GitHub issue)"
                    : "Reply"
                }
                rows={3}
              />
            )}
          </ModalBody>
          <ModalFooter gap={2} flexWrap="wrap">
            {todo.link_url && (
              <Button size="sm" onClick={copyLink}>
                Copy link
              </Button>
            )}
            {canRemind && (
              <Button
                size="sm"
                onClick={() => remindMutation.mutate()}
                isLoading={remindMutation.isPending}
              >
                Remind
              </Button>
            )}
            {!isOpen && !todo.kind && canClose && (
              <Button
                size="sm"
                onClick={() => statusMutation.mutate("open")}
                isLoading={statusMutation.isPending}
              >
                Reopen
              </Button>
            )}
            {canOpen && path && (
              <Button size="sm" onClick={open}>
                {isDraft && todo.mine ? "Open in editor" : "Open document"}
              </Button>
            )}
            {canOpen && targetKind && todo.target_path && (
              <Button
                size="sm"
                onClick={() => onShow(todo.target_path ?? "", targetKind)}
              >
                Open {targetKind}
              </Button>
            )}
            <Box flex="1" />
            {isOpen && canReply && (
              <Button
                size="sm"
                onClick={() => replyMutation.mutate(null)}
                isDisabled={!reply.trim()}
                isLoading={
                  replyMutation.isPending && replyMutation.variables === null
                }
              >
                Reply
              </Button>
            )}
            {isPending && userHasWriteAccess && (
              <>
                <Button
                  size="sm"
                  onClick={() => statusMutation.mutate("dismissed")}
                  isLoading={statusMutation.isPending}
                  isDisabled={acceptMutation.isPending}
                >
                  Dismiss
                </Button>
                <Button
                  size="sm"
                  variant="primary"
                  onClick={() => acceptMutation.mutate()}
                  isLoading={acceptMutation.isPending}
                  isDisabled={statusMutation.isPending}
                >
                  Accept
                </Button>
              </>
            )}
            {canOpen && isSubmitted && (userHasWriteAccess || todo.mine) && (
              <Button
                size="sm"
                onClick={() => statusMutation.mutate("dismissed")}
                isLoading={statusMutation.isPending}
                isDisabled={mergeMutation.isPending}
              >
                Close
              </Button>
            )}
            {isSubmitted && userHasWriteAccess && (
              <Button
                size="sm"
                variant="primary"
                onClick={() => mergeMutation.mutate()}
                isLoading={mergeMutation.isPending}
                isDisabled={statusMutation.isPending || todo.pr_conflicts}
                title={
                  todo.pr_conflicts
                    ? "Resolve conflicts first"
                    : `Merges PR #${todo.pr_number}`
                }
              >
                {nUnreviewed > 0 ? "Accept rest and mark done" : "Mark done"}
              </Button>
            )}
            {isOpen && !todo.kind && canClose && (
              <Button
                size="sm"
                variant="primary"
                onClick={() => replyMutation.mutate("done")}
                isLoading={
                  replyMutation.isPending && replyMutation.variables === "done"
                }
              >
                {reply.trim() ? "Reply and mark done" : "Mark done"}
              </Button>
            )}
          </ModalFooter>
        </ModalContent>
      </Modal>
    </>
  )
}

export default Todos
