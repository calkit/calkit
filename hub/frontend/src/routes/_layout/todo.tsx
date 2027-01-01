/**
 * To-dos across projects for the signed-in user: those waiting on them,
 * e.g., a review to do or comments to address, and those they sent others,
 * to follow up on, as a list or a board.
 */
import {
  Button,
  ButtonGroup,
  Container,
  Flex,
  Heading,
  Icon,
  Input,
} from "@chakra-ui/react"
import { keepPreviousData, useQuery } from "@tanstack/react-query"
import { createFileRoute, redirect, useNavigate } from "@tanstack/react-router"
import { FiInbox, FiSend } from "react-icons/fi"
import { z } from "zod"
import { ProjectsService } from "../../client"
import Todos from "../../components/Projects/Todos"
import { isLoggedIn } from "../../hooks/useAuth"
import { setPostLoginRedirect } from "../../lib/auth"
import { pageWidthNoSidebar } from "../../lib/layout"

// Whatever else is there is kept, since what's opened over the to-dos,
// e.g., a document's viewer, keeps its own state in the address
const searchSchema = z
  .object({
    // Only what they sent, rather than what's waiting on them
    sent: z.boolean().optional(),
    // Done, rather than still to do
    done: z.boolean().optional(),
    // As a list, rather than the board
    list: z.boolean().optional(),
    // Only those with this text
    q: z.string().optional(),
    // The to-do open, as owner/project/number
    todo: z.string().optional(),
  })
  .passthrough()

export const Route = createFileRoute("/_layout/todo")({
  component: UserTodos,
  validateSearch: (search) => searchSchema.parse(search),
  beforeLoad: ({ location }) => {
    if (!isLoggedIn()) {
      setPostLoginRedirect(location.href)
      throw redirect({ to: "/login" })
    }
  },
})

function UserTodos() {
  const { sent, done, list, q, todo } = Route.useSearch()
  const board = !list
  const navigate = useNavigate({ from: Route.fullPath })
  const view = sent ? "sent" : "for-you"
  // A board shows every lane, done included
  // As is one that's open, whatever it's since become
  const status = board || todo ? "all" : done ? "closed" : "open"
  const todosQuery = useQuery({
    queryKey: ["user", "todos", { view, status }],
    queryFn: () =>
      ProjectsService.getUserTodos({ view, status }).then(
        (response) => response.data,
      ),
    // The list stays while one opened from it asks for the done ones too
    placeholderData: todo ? keepPreviousData : undefined,
  })
  // A list keeps to what's open or done, with the one opened from it
  const todos = (todosQuery.data ?? []).filter(
    (t) =>
      board ||
      `${t.owner_name}/${t.project_name}/${t.number}` === todo ||
      (done ? t.status !== "open" : t.status === "open"),
  )
  const setSearch = (next: {
    sent?: boolean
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
          sent: merged.sent || undefined,
          done: merged.done || undefined,
          list: merged.list || undefined,
          q: merged.q || undefined,
        }
      },
    })
  return (
    <Container maxW={pageWidthNoSidebar} py={6}>
      <Heading size="md" mb={4}>
        To-do
      </Heading>
      <Flex gap={3} mb={4} wrap="wrap">
        <ButtonGroup size="sm" isAttached variant="outline">
          <Button
            leftIcon={<Icon as={FiInbox} />}
            isActive={!sent}
            onClick={() => setSearch({ sent: false })}
          >
            For you
          </Button>
          <Button
            leftIcon={<Icon as={FiSend} />}
            isActive={Boolean(sent)}
            onClick={() => setSearch({ sent: true })}
          >
            Sent
          </Button>
        </ButtonGroup>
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
        <Input
          size="sm"
          maxW="260px"
          type="search"
          aria-label="Search to-dos"
          placeholder="Search"
          value={q ?? ""}
          onChange={(e) => setSearch({ q: e.target.value })}
        />
      </Flex>
      <Todos
        todos={todos}
        isLoading={todosQuery.isPending}
        showProject
        board={board}
        query={q}
        emptyText={
          sent
            ? done
              ? "Nothing sent is done"
              : "Nothing sent is open"
            : done
              ? "Nothing done"
              : "Nothing waiting on you"
        }
      />
    </Container>
  )
}
