/**
 * A project's to-dos: requests to collaborators, e.g., for a review,
 * comments to address, suggested changes to review, and anything else to
 * do, as a board or a list, with the forms to make a request or a to-do.
 */
import {
  Box,
  Button,
  ButtonGroup,
  Flex,
  Heading,
  Input,
} from "@chakra-ui/react"
import { keepPreviousData, useQuery } from "@tanstack/react-query"
import { createFileRoute, useNavigate } from "@tanstack/react-router"
import { z } from "zod"

import { ProjectsService } from "../../../../../client"
import TodoModal from "../../../../../components/Projects/TodoModal"
import Todos from "../../../../../components/Projects/Todos"
import useProject from "../../../../../hooks/useProject"

// Whatever else is there is kept, since what's opened over the to-dos,
// e.g., a document's viewer, keeps its own state in the address
const searchSchema = z
  .object({
    // The to-do open, by number, e.g., from a notification
    todo: z.coerce.number().optional(),
    // Only those with this text
    q: z.string().optional(),
    // Which form is open: to request something of someone, or make a to-do
    new: z.enum(["request", "todo"]).optional(),
    // Done, rather than still to do
    done: z.boolean().optional(),
    // As a list, rather than the board
    list: z.boolean().optional(),
  })
  .passthrough()

export const Route = createFileRoute(
  "/_layout/$accountName/$projectName/_layout/todo",
)({
  component: ProjectTodos,
  validateSearch: (search) => searchSchema.parse(search),
})

function ProjectTodos() {
  const { accountName, projectName } = Route.useParams()
  const { todo, done, list, q, new: newKind } = Route.useSearch()
  const board = !list
  const navigate = useNavigate({ from: Route.fullPath })
  const { userHasWriteAccess, projectRequest } = useProject(
    accountName,
    projectName,
  )
  // One opened from a link may be done already
  const status = board || todo ? "all" : done ? "closed" : "open"
  const todosQuery = useQuery({
    queryKey: ["projects", accountName, projectName, "todos", { status }],
    queryFn: () =>
      ProjectsService.getProjectTodos({
        owner_name: accountName,
        project_name: projectName,
        status,
      }).then((response) => response.data),
    // The list stays while one opened from it asks for the done ones too
    placeholderData: todo ? keepPreviousData : undefined,
  })
  const setSearch = (next: {
    todo?: number
    new?: "request" | "todo"
    done?: boolean
    list?: boolean
    q?: string
  }) =>
    navigate({
      replace: "q" in next,
      search: (prev) => {
        const merged = { ...prev, ...next }
        return {
          ...merged,
          done: merged.done || undefined,
          list: merged.list || undefined,
          q: merged.q || undefined,
        }
      },
    })
  const todos = (todosQuery.data ?? []).filter(
    (t) =>
      board ||
      t.number === todo ||
      (done ? t.status !== "open" : t.status === "open"),
  )
  return (
    <Box>
      <Flex align="center" gap={3} mb={4} wrap="wrap">
        <Heading size="md">To-do</Heading>
        {userHasWriteAccess && (
          <>
            <Button
              size="sm"
              variant="primary"
              onClick={() => setSearch({ new: "request" })}
            >
              New request
            </Button>
            <Button size="sm" onClick={() => setSearch({ new: "todo" })}>
              New to-do
            </Button>
          </>
        )}
        <Box flex="1" />
        <Input
          size="sm"
          maxW="260px"
          type="search"
          aria-label="Search to-dos"
          placeholder="Search"
          value={q ?? ""}
          onChange={(e) => setSearch({ q: e.target.value })}
        />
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
          <Button isActive={board} onClick={() => setSearch({ list: false })}>
            Board
          </Button>
          <Button isActive={!board} onClick={() => setSearch({ list: true })}>
            List
          </Button>
        </ButtonGroup>
      </Flex>
      <Todos
        todos={todos}
        isLoading={todosQuery.isPending}
        board={board}
        query={q}
        userHasWriteAccess={userHasWriteAccess}
        emptyText={done ? "Nothing done" : "Nothing to do"}
      />
      {userHasWriteAccess && newKind && (
        <TodoModal
          key={newKind}
          isOpen
          onClose={() => setSearch({ new: undefined })}
          ownerName={accountName}
          projectName={projectName}
          isPublic={Boolean(projectRequest.data?.is_public)}
          request={newKind === "request"}
        />
      )}
    </Box>
  )
}
