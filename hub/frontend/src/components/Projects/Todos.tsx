/**
 * Todos as the Collaboration pages list them: rows or a board in lanes,
 * each opening where it's done, with its conversation, reminders, and
 * closing it.
 */
import {
  Badge,
  Box,
  Button,
  Flex,
  HStack,
  Heading,
  Link,
  Modal,
  ModalBody,
  ModalCloseButton,
  ModalContent,
  ModalFooter,
  ModalHeader,
  ModalOverlay,
  SimpleGrid,
  Skeleton,
  Stack,
  Text,
  Textarea,
  useColorModeValue,
} from "@chakra-ui/react"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useNavigate } from "@tanstack/react-router"
import type { AxiosError } from "axios"
import { useState } from "react"
import { ProjectsService, type TodoPublic } from "../../client"
import useCustomToast from "../../hooks/useCustomToast"
import { handleError } from "../../lib/errors"
import { timeAgo } from "./RecentChanges"

const DAY_MS = 24 * 60 * 60 * 1000

// Times from the API are UTC, which some leave unmarked
const getTimeAgo = (time: string) =>
  timeAgo(/[zZ]|[+-]\d\d:?\d\d$/.test(time) ? time : `${time}Z`)

// Days from today to a date, by calendar day, e.g., 0 for later today
function getDaysUntil(date: Date): number {
  const startOfDay = (d: Date) =>
    new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime()
  return Math.round((startOfDay(date) - startOfDay(new Date())) / DAY_MS)
}

// When it's due, e.g., "Due tomorrow" or "Overdue by 2 days"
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

// What it says, if it has no title, e.g., a comment's text
function getTodoTitle(todo: TodoPublic): string {
  if (todo.title) return todo.title
  if (todo.kind === "comment") {
    return `Comment on ${todo.doc_path ?? todo.path ?? "document"}`
  }
  if (todo.kind === "suggestion") {
    return `Suggestion for ${todo.doc_path ?? "project"}`
  }
  return todo.body?.split("\n")[0] || `Todo #${todo.number}`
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

// Which lane of the board it's in
function getLane(todo: TodoPublic): "ready" | "waiting" | "done" {
  if (todo.status !== "open") return "done"
  return todo.waiting_on === "assignee" ? "ready" : "waiting"
}

const LANES = [
  { key: "ready", label: "Ready" },
  { key: "waiting", label: "Waiting" },
  { key: "done", label: "Done" },
] as const

interface TodosProps {
  todos: TodoPublic[]
  isLoading: boolean
  // Across projects, so each says which
  showProject?: boolean
  board?: boolean
  emptyText: string
}

const Todos = ({
  todos,
  isLoading,
  showProject = false,
  board = false,
  emptyText,
}: TodosProps) => {
  const [opened, setOpened] = useState<TodoPublic | null>(null)
  const laneBg = useColorModeValue("gray.50", "whiteAlpha.50")
  if (isLoading) {
    return (
      <Stack>
        {[0, 1, 2].map((i) => (
          <Skeleton key={i} height="56px" />
        ))}
      </Stack>
    )
  }
  const renderRow = (todo: TodoPublic) => (
    <TodoRow
      key={todo.id}
      todo={todo}
      showProject={showProject}
      onOpen={() => setOpened(todo)}
    />
  )
  return (
    <>
      {board ? (
        <SimpleGrid columns={{ base: 1, md: 3 }} spacing={4}>
          {LANES.map((lane) => {
            const inLane = todos.filter((t) => getLane(t) === lane.key)
            return (
              <Box key={lane.key} bg={laneBg} borderRadius="md" p={2}>
                <Heading size="xs" mb={2} px={1}>
                  {lane.label} ({inLane.length})
                </Heading>
                <Stack spacing={2}>{inLane.map(renderRow)}</Stack>
              </Box>
            )
          })}
        </SimpleGrid>
      ) : todos.length ? (
        <Stack spacing={2}>{todos.map(renderRow)}</Stack>
      ) : (
        <Text color="ui.dim">{emptyText}</Text>
      )}
      {opened && (
        <TodoDetail
          todo={todos.find((t) => t.id === opened.id) ?? opened}
          onClose={() => setOpened(null)}
        />
      )}
    </>
  )
}

interface TodoRowProps {
  todo: TodoPublic
  showProject: boolean
  onOpen: () => void
}

// One todo: what, where, who, and when, with what it needs from the user
function TodoRow({ todo, showProject, onOpen }: TodoRowProps) {
  const borderColor = useColorModeValue("gray.200", "gray.600")
  const state = getStateText(todo)
  const who = todo.mine
    ? `To ${todo.assignee ?? todo.assignee_email ?? "writers"}`
    : `From ${todo.creator}`
  return (
    <Box
      borderWidth={1}
      borderColor={todo.needs_user ? "blue.300" : borderColor}
      borderRadius="md"
      p={3}
      cursor="pointer"
      onClick={onOpen}
    >
      <Flex justify="space-between" gap={2} wrap="wrap">
        <Box minW={0}>
          <Text fontWeight="semibold" noOfLines={1}>
            {getTodoTitle(todo)}
          </Text>
          <Text fontSize="sm" color="ui.dim" noOfLines={1}>
            {showProject && `${todo.owner_name}/${todo.project_name} · `}#
            {todo.number}
            {todo.target_path && ` · ${todo.target_path}`} · {who} ·{" "}
            {getTimeAgo(todo.updated)}
          </Text>
        </Box>
        <HStack spacing={1} flexShrink={0}>
          {todo.due && todo.status === "open" && (
            <Badge
              colorScheme={
                getDaysUntil(new Date(todo.due)) < 0 ? "red" : "yellow"
              }
            >
              {getDueText(todo.due)}
            </Badge>
          )}
          {state && <Badge colorScheme="purple">{state}</Badge>}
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

interface TodoDetailProps {
  todo: TodoPublic
  onClose: () => void
}

// A todo opened: what it asks, its conversation, and what can be done
function TodoDetail({ todo, onClose }: TodoDetailProps) {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const showToast = useCustomToast()
  const [reply, setReply] = useState("")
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
  })
  const refresh = () => {
    queryClient.invalidateQueries({ queryKey: ["user", "todos"] })
    queryClient.invalidateQueries({
      queryKey: ["projects", todo.owner_name, todo.project_name, "todos"],
    })
  }
  const replyMutation = useMutation({
    mutationFn: (status: "done" | "dismissed" | null) =>
      ProjectsService.postProjectTodoReply({
        ...params,
        todoReplyPost: { body: reply.trim() || "Done", status },
      }),
    onSuccess: () => {
      setReply("")
      refresh()
    },
    onError: (err: AxiosError) => handleError(err, showToast),
  })
  const statusMutation = useMutation({
    mutationFn: (status: "open" | "done" | "dismissed") =>
      ProjectsService.patchProjectTodo({ ...params, todoPatch: { status } }),
    onSuccess: refresh,
    onError: (err: AxiosError) => handleError(err, showToast),
  })
  const remindMutation = useMutation({
    mutationFn: () => ProjectsService.postProjectTodoReminder(params),
    onSuccess: () => {
      showToast(
        "Reminded",
        todo.assignee ?? todo.assignee_email ?? "",
        "success",
      )
      refresh()
    },
    onError: (err: AxiosError) => handleError(err, showToast),
  })
  // Where it's done, e.g., a comment's document
  const open = () => {
    const projectParams = {
      accountName: todo.owner_name,
      projectName: todo.project_name,
    }
    const path =
      todo.doc_path ??
      (todo.target_kind === "document" || todo.target_kind === "path"
        ? todo.target_path
        : null)
    if (!path) {
      navigate({ to: "/$accountName/$projectName", params: projectParams })
      return
    }
    navigate({
      to: "/$accountName/$projectName/documents",
      params: projectParams,
      search:
        todo.kind === "suggestion" && todo.suggestion_state === "draft"
          ? { path, editor_open: true, suggestion: String(todo.number) }
          : { path },
    })
  }
  const copyLink = async () => {
    if (!todo.link_url) return
    await navigator.clipboard.writeText(todo.link_url)
    showToast("Copied", "Link copied", "success")
  }
  const isOpen = todo.status === "open"
  const canRemind =
    todo.mine &&
    isOpen &&
    todo.waiting_on === "assignee" &&
    Boolean(todo.assignee || todo.assignee_email)
  const replies = repliesQuery.data ?? []
  return (
    <Modal isOpen onClose={onClose} size="xl">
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
            {todo.owner_name}/{todo.project_name} · From {todo.creator} · To{" "}
            {todo.assignee ?? todo.assignee_email ?? "writers"}
            {todo.due && ` · ${getDueText(todo.due)}`}
            {todo.reminded && ` · Reminded ${getTimeAgo(todo.reminded)}`}
          </Text>
          {todo.body && (
            <Text whiteSpace="pre-wrap" mb={3}>
              {todo.highlight && (
                <Text as="span" display="block" color="ui.dim" mb={1}>
                  “{todo.highlight}”
                </Text>
              )}
              {todo.body}
            </Text>
          )}
          {todo.pr_url && (
            <Link href={todo.pr_url} isExternal fontSize="sm">
              PR #{todo.pr_number}
            </Link>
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
          {isOpen && (
            <Textarea
              mt={4}
              autoComplete="off"
              value={reply}
              onChange={(e) => setReply(e.target.value)}
              placeholder={
                todo.waiting_on === "creator" && todo.mine
                  ? "Answer"
                  : "Question or answer"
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
          {!isOpen && (
            <Button
              size="sm"
              onClick={() => statusMutation.mutate("open")}
              isLoading={statusMutation.isPending}
            >
              Reopen
            </Button>
          )}
          <Box flex="1" />
          {isOpen && (
            <>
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
              {!todo.kind && (
                <Button
                  size="sm"
                  onClick={() => replyMutation.mutate("done")}
                  isLoading={
                    replyMutation.isPending &&
                    replyMutation.variables === "done"
                  }
                >
                  Done
                </Button>
              )}
            </>
          )}
          <Button size="sm" variant="primary" onClick={open}>
            Open
          </Button>
        </ModalFooter>
      </ModalContent>
    </Modal>
  )
}

export default Todos
