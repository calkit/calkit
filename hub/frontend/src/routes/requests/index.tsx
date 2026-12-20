/**
 * A request's link: goes straight to what it asks for, e.g., a document in
 * the editor, accepting it first for someone signed in, or else says why it
 * can't be answered, e.g., signing in first. Its token is after the "#", so
 * no server logs it.
 */
import { Button, Container, Spinner, Text, VStack } from "@chakra-ui/react"
import { useQuery } from "@tanstack/react-query"
import { createFileRoute, useNavigate } from "@tanstack/react-router"
import type { AxiosError } from "axios"
import { useEffect, useRef, useState } from "react"
import { type CollabRequestLink, ProjectsService } from "../../client"
import { isLoggedIn } from "../../hooks/useAuth"
import { setPostLoginRedirect } from "../../lib/auth"

export const Route = createFileRoute("/requests/")({
  component: RequestLink,
})

const ASKS: Record<string, string> = {
  view: "view",
  comment: "comment on",
  suggest: "suggest changes to",
  edit: "edit",
}

// What signing in can fix
const SIGN_IN_PROBLEMS = ["Sign in to answer", "Sign in with GitHub to answer"]

function RequestLink() {
  const token = window.location.hash.slice(1)
  const navigate = useNavigate()
  const ran = useRef(false)
  const [error, setError] = useState<string | null>(null)
  const linkQuery = useQuery({
    queryKey: ["collab-requests", token],
    queryFn: () =>
      ProjectsService.getCollabRequestLink({
        "X-Collab-Request-Token": token,
      }).then((response) => response.data),
    enabled: Boolean(token),
    retry: false,
  })
  const link = linkQuery.data
  // Straight to it, with nothing to click, when it can be answered
  const open = async (request: CollabRequestLink) => {
    if (isLoggedIn()) {
      try {
        await ProjectsService.postCollabRequestAcceptance({
          "X-Collab-Request-Token": token,
        })
      } catch (e) {
        const detail = (e as AxiosError<{ detail?: unknown }>).response?.data
          ?.detail
        setError(
          typeof detail === "string" ? detail : "Couldn't accept request",
        )
        return
      }
    }
    // An invitation to the project opens it
    if (
      request.target_kind === "project" &&
      (request.action === "view" || request.action === "edit")
    ) {
      navigate({
        to: "/$accountName/$projectName",
        params: {
          accountName: request.owner_name,
          projectName: request.project_name,
        },
        replace: true,
      })
      return
    }
    const path = request.target_path ?? undefined
    const toFile =
      Boolean(path) &&
      (request.target_kind !== "path" || /\.[\w]+$/.test(path ?? ""))
    // Comments are made in the viewer, and changes in the editor
    const toEditor =
      toFile && (request.action === "suggest" || request.action === "edit")
    navigate({
      to: "/$accountName/$projectName/documents",
      params: {
        accountName: request.owner_name,
        projectName: request.project_name,
      },
      search: {
        path: toFile ? path : undefined,
        editor_open: toEditor || undefined,
      },
      hash: `request=${token}`,
      replace: true,
    })
  }
  // biome-ignore lint/correctness/useExhaustiveDependencies: opens once, when the request loads
  useEffect(() => {
    if (!link || link.problem || ran.current) return
    ran.current = true
    void open(link)
  }, [link])
  const signIn = () => {
    setPostLoginRedirect(`/requests#${token}`)
    navigate({ to: "/login" })
  }
  const what = link
    ? `${link.created_by ?? "Someone"} asked ${
        link.recipient_name || "you"
      } to ${ASKS[link.action] ?? link.action} ${
        link.target_path ?? link.project_name
      }`
    : null
  return (
    <Container h="100vh" justifyContent="center" centerContent>
      <VStack gap={4} maxW="lg" textAlign="center">
        {!token ? (
          <Text>Link incomplete</Text>
        ) : linkQuery.isPending || (link && !link.problem && !error) ? (
          <Spinner size="lg" />
        ) : linkQuery.isError ? (
          <Text>Request not found</Text>
        ) : (
          <>
            {what && <Text fontWeight="bold">{what}</Text>}
            {link?.message && (
              <Text color="ui.dim" whiteSpace="pre-line">
                {link.message}
              </Text>
            )}
            {link?.due && (
              <Text fontSize="sm">
                Due {new Date(link.due).toLocaleDateString()}
              </Text>
            )}
            <Text>{error ?? link?.problem}</Text>
            {link?.problem && SIGN_IN_PROBLEMS.includes(link.problem) && (
              <Button variant="primary" onClick={signIn}>
                Sign in
              </Button>
            )}
          </>
        )}
      </VStack>
    </Container>
  )
}
