// Where CaltechDATA sends the browser back after someone connects their
// account

import { Container, Text } from "@chakra-ui/react"
import { useMutation, useQueryClient } from "@tanstack/react-query"
import { createFileRoute, useNavigate } from "@tanstack/react-router"
import mixpanel from "mixpanel-browser"
import { useEffect, useRef } from "react"
import { z } from "zod"

import type { AxiosError } from "axios"
import { UsersService } from "../../client"
import useCustomToast from "../../hooks/useCustomToast"
import { consumeCaltechDataOAuthState } from "../../lib/caltechdata"
import { handleError } from "../../lib/errors"

// Without a code if the person denied access
const authParamsSchema = z.object({
  code: z.string().optional(),
  state: z.string().optional(),
  error: z.string().optional(),
  error_description: z.string().optional(),
})

export const Route = createFileRoute("/auth/caltechdata")({
  component: CaltechDataAuth,
  validateSearch: (search) => authParamsSchema.parse(search),
})

function CaltechDataAuth() {
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  const showToast = useCustomToast()
  const goToSettings = () =>
    navigate({ to: "/settings", search: { tab: "connected-accounts" } })
  const mutation = useMutation({
    mutationFn: ({
      code,
      redirectUri,
    }: { code: string; redirectUri: string }) =>
      UsersService.postUserCaltechdataAuth({
        appApiRoutesUsersOAuthCodeExchange: {
          code,
          redirect_uri: redirectUri,
        },
      }).then((response) => response.data),
    onSuccess: () => {
      showToast("Success!", "CaltechDATA account connected.", "success")
      queryClient.invalidateQueries({
        queryKey: ["user", "connected-accounts"],
      })
      goToSettings()
    },
    onError: (err: AxiosError) => {
      handleError(err, showToast)
      setTimeout(goToSettings, 2000)
    },
  })
  const { code, state, error, error_description } = Route.useSearch()
  const isMounted = useRef(false)

  // biome-ignore lint/correctness/useExhaustiveDependencies: runs once on arrival from CaltechDATA
  useEffect(() => {
    if (isMounted.current) {
      return
    }
    isMounted.current = true
    if (error || !code) {
      mixpanel.track("Canceled connecting account", {
        provider: "caltechdata",
        error,
      })
      consumeCaltechDataOAuthState()
      showToast(
        "Connection canceled",
        error_description ?? error ?? "No authorization code",
        "error",
      )
      goToSettings()
      return
    }
    // The returned state must match the one this browser stored
    const expected = consumeCaltechDataOAuthState()
    if (expected.state && expected.redirectUri && state === expected.state) {
      mutation.mutate({ code, redirectUri: expected.redirectUri })
    } else {
      showToast(
        "Connection failed",
        "Couldn't verify CaltechDATA request; try again",
        "error",
      )
      goToSettings()
    }
  }, [])

  return (
    <Container
      h="100vh"
      maxW="xs"
      alignItems="stretch"
      justifyContent="center"
      gap={4}
      centerContent
    >
      <Text>{mutation.isPending ? "Connecting CaltechDATA..." : "Done"}</Text>
    </Container>
  )
}
