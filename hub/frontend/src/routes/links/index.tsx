/**
 * An access link: goes straight to what it's for, e.g., the document a
 * reviewer was asked to comment on, keeping the link in this browser so it
 * goes with what's asked about the project, and using it first for someone
 * signed in, or else says why it can't be used, e.g., signing in first.
 * Its token is after the "#", so no server logs it.
 */
import { Button, Container, Spinner, Text, VStack } from "@chakra-ui/react"
import { useQuery } from "@tanstack/react-query"
import { createFileRoute, useNavigate } from "@tanstack/react-router"
import type { AxiosError } from "axios"
import { useEffect, useRef, useState } from "react"
import { type AccessLinkCurrent, ProjectsService } from "../../client"
import { getDueDate } from "../../components/Projects/Todos"
import { isLoggedIn } from "../../hooks/useAuth"
import { setGuestEditing, setPostLoginRedirect } from "../../lib/auth"
import { saveAccessLinkToken } from "../../lib/guestAccess"
import { toBrowserPath } from "../../lib/subprojects"

export const Route = createFileRoute("/links/")({
  component: AccessLinkPage,
})

function AccessLinkPage() {
  const token = window.location.hash.slice(1)
  const navigate = useNavigate()
  const ran = useRef(false)
  const [error, setError] = useState<string | null>(null)
  const linkQuery = useQuery({
    queryKey: ["access-links", token],
    queryFn: () =>
      ProjectsService.getCurrentAccessLink({
        "X-Access-Link-Token": token,
      }).then((response) => response.data),
    enabled: Boolean(token),
    retry: false,
  })
  const link = linkQuery.data
  // Straight to it, with nothing to click, when it can be used
  const open = async (current: AccessLinkCurrent) => {
    saveAccessLinkToken(current.owner_name, current.project_name, token)
    if (isLoggedIn()) {
      try {
        await ProjectsService.postCurrentAccessLinkUse({
          "X-Access-Link-Token": token,
        })
      } catch (e) {
        const detail = (e as AxiosError<{ detail?: unknown }>).response?.data
          ?.detail
        setError(typeof detail === "string" ? detail : "Couldn't use link")
        return
      }
    }
    const params = {
      accountName: current.owner_name,
      projectName: current.project_name,
    }
    // An invitation to the project opens it
    const grant = current.part_access?.[0]
    if (current.role || !grant) {
      navigate({ to: "/$accountName/$projectName", params, replace: true })
      return
    }
    // Someone only given part of it needn't install the GitHub App or
    // choose a plan first
    setGuestEditing(
      toBrowserPath(`/${current.owner_name}/${current.project_name}`),
    )
    const path = current.todo_target_path ?? grant.target_path ?? undefined
    const toFile =
      Boolean(path) &&
      (grant.target_kind !== "path" || /\.[\w]+$/.test(path ?? ""))
    // Comments are made in the viewer, and changes in the editor, but for
    // LaTeX, whose editor is for writers
    const toEditor =
      toFile &&
      (grant.action === "suggest" || grant.action === "edit") &&
      !/\.tex$/i.test(path ?? "")
    navigate({
      to: "/$accountName/$projectName/documents",
      params,
      search: {
        path: toFile ? path : undefined,
        editor_open: toEditor || undefined,
        section: current.todo_target_key ?? undefined,
      },
      replace: true,
    })
  }
  // biome-ignore lint/correctness/useExhaustiveDependencies: opens once, when the link loads
  useEffect(() => {
    if (!link || link.problem || link.needs_sign_in || ran.current) return
    ran.current = true
    void open(link)
  }, [link])
  const signIn = () => {
    setPostLoginRedirect(`/links#${token}`)
    navigate({ to: "/login" })
  }
  const what = link
    ? link.role
      ? `${link.created_by ?? "Someone"} invited ${
          link.recipient_name || "you"
        } to collaborate on ${link.project_name}`
      : `${link.created_by ?? "Someone"} asked ${
          link.recipient_name || "you"
        }: ${link.todo_title ?? link.project_name}`
    : null
  const waiting =
    linkQuery.isPending ||
    (link && !link.problem && !link.needs_sign_in && !error)
  return (
    <Container h="100vh" justifyContent="center" centerContent>
      <VStack gap={4} maxW="lg" textAlign="center">
        {!token ? (
          <Text>Link incomplete</Text>
        ) : waiting ? (
          <Spinner size="lg" />
        ) : linkQuery.isError ? (
          <Text>Link not found</Text>
        ) : (
          <>
            {what && <Text fontWeight="bold">{what}</Text>}
            {link?.todo_body && (
              <Text color="ui.dim" whiteSpace="pre-line">
                {link.todo_body}
              </Text>
            )}
            {link?.todo_due && (
              <Text fontSize="sm">
                Due{" "}
                {getDueDate(link.todo_due).toLocaleDateString(undefined, {
                  timeZone: "UTC",
                })}
              </Text>
            )}
            <Text>{error ?? link?.problem}</Text>
            {link?.needs_sign_in && (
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
