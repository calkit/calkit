/**
 * Todos across projects for the signed-in user: those waiting on them,
 * e.g., a PI's review to do or comments to address, and those they sent
 * others, to follow up on, as a list or a board.
 */
import {
  Button,
  ButtonGroup,
  Container,
  Flex,
  Heading,
  Icon,
} from "@chakra-ui/react"
import { useQuery } from "@tanstack/react-query"
import { createFileRoute, redirect, useNavigate } from "@tanstack/react-router"
import { FiInbox, FiSend } from "react-icons/fi"
import { z } from "zod"
import { ProjectsService } from "../../client"
import Todos from "../../components/Projects/Todos"
import { isLoggedIn } from "../../hooks/useAuth"
import { pageWidthNoSidebar } from "../../lib/layout"

const searchSchema = z.object({
  // Only what they sent, rather than what's waiting on them
  sent: z.boolean().optional(),
  // Done, rather than still to do
  done: z.boolean().optional(),
  board: z.boolean().optional(),
})

export const Route = createFileRoute("/_layout/collaboration")({
  component: Collaboration,
  validateSearch: (search) => searchSchema.parse(search),
  beforeLoad: () => {
    if (!isLoggedIn()) throw redirect({ to: "/login" })
  },
})

function Collaboration() {
  const { sent, done, board } = Route.useSearch()
  const navigate = useNavigate({ from: Route.fullPath })
  const view = sent ? "sent" : "for-you"
  // A board shows every lane, done included
  const status = board ? "all" : done ? "closed" : "open"
  const todosQuery = useQuery({
    queryKey: ["user", "todos", { view, status }],
    queryFn: () =>
      ProjectsService.getUserTodos({ view, status }).then(
        (response) => response.data,
      ),
  })
  const setSearch = (next: {
    sent?: boolean
    done?: boolean
    board?: boolean
  }) =>
    navigate({
      search: (prev) => {
        const merged = { ...prev, ...next }
        return {
          sent: merged.sent || undefined,
          done: merged.done || undefined,
          board: merged.board || undefined,
        }
      },
    })
  return (
    <Container maxW={pageWidthNoSidebar} py={6}>
      <Heading size="md" mb={4}>
        Collaboration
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
        showProject
        board={Boolean(board)}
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
