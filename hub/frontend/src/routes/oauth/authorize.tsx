import {
  Alert,
  AlertDescription,
  AlertIcon,
  Box,
  Button,
  Code,
  Container,
  Heading,
  ListItem,
  Spinner,
  Text,
  UnorderedList,
  VStack,
} from "@chakra-ui/react"
import { useMutation } from "@tanstack/react-query"
import { createFileRoute, useNavigate } from "@tanstack/react-router"
import type { AxiosError } from "axios"
import { z } from "zod"

import { McpService } from "../../client"
import useAuth, { isLoggedIn } from "../../hooks/useAuth"
import useCustomToast from "../../hooks/useCustomToast"
import { handleError } from "../../lib/errors"

// What the API's /oauth/authorize passes along once it has checked the
// client and its redirect URI; the API checks them again on approval
const oauthParamsSchema = z.object({
  client_id: z.string().optional(),
  client_name: z.string().optional(),
  redirect_uri: z.string().optional(),
  code_challenge: z.string().optional(),
  code_challenge_method: z.string().optional(),
  state: z.string().optional(),
  scope: z.string().optional(),
  resource: z.string().optional(),
})

export const Route = createFileRoute("/oauth/authorize")({
  component: OAuthAuthorize,
  validateSearch: (search) => oauthParamsSchema.parse(search),
})

function OAuthAuthorize() {
  const params = Route.useSearch()
  const { user, isLoading } = useAuth()
  const navigate = useNavigate()
  const showToast = useCustomToast()
  const clientName = params.client_name || "An app"
  const redirectHost = (() => {
    try {
      return new URL(params.redirect_uri ?? "").host
    } catch {
      return ""
    }
  })()
  const approveMutation = useMutation({
    mutationFn: (approve: boolean) =>
      McpService.postOauthApprove({
        oAuthApproval: {
          client_id: params.client_id!,
          redirect_uri: params.redirect_uri!,
          code_challenge: params.code_challenge!,
          code_challenge_method: params.code_challenge_method ?? "S256",
          state: params.state ?? null,
          scope: params.scope ?? null,
          resource: params.resource ?? null,
          approve,
        },
      }).then((response) => response.data),
    onSuccess: (data) => {
      window.location.href = data.redirect_url
    },
    onError: (err: AxiosError) => {
      handleError(err, showToast)
    },
  })
  const box = (children: React.ReactNode) => (
    <Container
      minH="100vh"
      maxW="sm"
      justifyContent="center"
      centerContent
      py={10}
    >
      <Box w="full" borderWidth="1px" borderRadius="lg" p={6}>
        <VStack spacing={4} align="stretch">
          {children}
        </VStack>
      </Box>
    </Container>
  )
  if (!params.client_id || !params.redirect_uri || !params.code_challenge) {
    return box(
      <>
        <Heading size="md" textAlign="center">
          Invalid authorization link
        </Heading>
        <Alert status="warning" borderRadius="md">
          <AlertIcon />
          <AlertDescription>
            Start connecting from the app that wants to use your Calkit account.
          </AlertDescription>
        </Alert>
      </>,
    )
  }
  if (isLoggedIn() && isLoading) {
    return (
      <Container minH="100vh" maxW="sm" justifyContent="center" centerContent>
        <Spinner size="lg" />
      </Container>
    )
  }
  if (!isLoggedIn() || !user) {
    return box(
      <>
        <Heading size="md" textAlign="center">
          Connect {clientName} to Calkit
        </Heading>
        <Text textAlign="center" color="gray.600">
          Sign in first, then you can approve it.
        </Text>
        <Button
          variant="primary"
          onClick={() => {
            localStorage.setItem(
              "post_login_redirect",
              `${location.pathname}${location.search}`,
            )
            navigate({ to: "/login" })
          }}
        >
          Log in
        </Button>
      </>,
    )
  }
  return box(
    <>
      <Heading size="md" textAlign="center">
        Connect {clientName} to Calkit
      </Heading>
      <Text color="gray.600">
        Signed in as <Code>{user.github_username || user.email}</Code>
      </Text>
      {/* TODO: needs human review */}
      <Text>
        <b>{clientName}</b> wants to use your Calkit account through MCP. It
        will be able to:
      </Text>
      <UnorderedList spacing={1} pl={2}>
        <ListItem>List and read the projects you can access</ListItem>
        <ListItem>Commit files to projects you can write to</ListItem>
        <ListItem>Create projects, including from calkits</ListItem>
      </UnorderedList>
      <Text fontSize="sm" color="gray.600">
        You'll be sent back to <Code>{redirectHost}</Code>. To revoke access,
        sign out of other sessions in your account's settings.
      </Text>
      <Button
        variant="primary"
        isLoading={approveMutation.isPending && approveMutation.variables}
        isDisabled={approveMutation.isPending}
        onClick={() => approveMutation.mutate(true)}
      >
        Approve
      </Button>
      <Button
        variant="ghost"
        isLoading={approveMutation.isPending && !approveMutation.variables}
        isDisabled={approveMutation.isPending}
        onClick={() => approveMutation.mutate(false)}
      >
        Deny
      </Button>
    </>,
  )
}
