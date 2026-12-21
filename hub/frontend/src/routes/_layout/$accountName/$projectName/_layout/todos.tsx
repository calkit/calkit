/**
 * A project's to-dos: reviews requested, comments to address, suggested
 * changes to review, and anything else to do, as a list or a board, with
 * the forms to request a review or make a to-do.
 */
import { Box, Button, ButtonGroup, Flex, Heading } from "@chakra-ui/react"
import { useQuery } from "@tanstack/react-query"
import { createFileRoute, useNavigate } from "@tanstack/react-router"
import { z } from "zod"

import { ProjectsService } from "../../../../../client"
import TodoModal from "../../../../../components/Projects/TodoModal"
import Todos from "../../../../../components/Projects/Todos"
import useProject from "../../../../../hooks/useProject"

const searchSchema = z.object({
  // The to-do open, by number, e.g., from a notification
  todo: z.coerce.number().optional(),
  // Which form is open: to request a review, or make a to-do
  new: z.enum(["review", "todo"]).optional(),
  // Done, rather than still to do
  done: z.boolean().optional(),
  board: z.boolean().optional(),
})

export const Route = createFileRoute(
  "/_layout/$accountName/$projectName/_layout/todos",
)({
  component: ProjectTodos,
  validateSearch: (search) => searchSchema.parse(search),
})

function ProjectTodos() {
  const { accountName, projectName } = Route.useParams()
  const { todo, done, board, new: newKind } = Route.useSearch()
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
  })
  const setSearch = (next: {
    todo?: number
    new?: "review" | "todo"
    done?: boolean
    board?: boolean
  }) =>
    navigate({
      search: (prev) => {
        const merged = { ...prev, ...next }
        return {
          todo: merged.todo,
          new: merged.new,
          done: merged.done || undefined,
          board: merged.board || undefined,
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
        <Heading size="md">To-dos</Heading>
        {userHasWriteAccess && (
          <>
            <Button
              size="sm"
              variant="primary"
              onClick={() => setSearch({ new: "review" })}
            >
              Request review
            </Button>
            <Button size="sm" onClick={() => setSearch({ new: "todo" })}>
              New to-do
            </Button>
          </>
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
        todos={todos}
        isLoading={todosQuery.isPending}
        board={Boolean(board)}
        emptyText={done ? "Nothing done" : "Nothing to do"}
        openNumber={todo}
        onOpenChange={(number) => setSearch({ todo: number })}
      />
      {userHasWriteAccess && newKind && (
        <TodoModal
          key={newKind}
          isOpen
          onClose={() => setSearch({ new: undefined })}
          ownerName={accountName}
          projectName={projectName}
          isPublic={Boolean(projectRequest.data?.is_public)}
          review={newKind === "review"}
        />
      )}
    </Box>
  )
}
