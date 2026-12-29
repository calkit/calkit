import { Button, Container, Text } from "@chakra-ui/react"
import { Link, useCanGoBack, useRouter } from "@tanstack/react-router"
import mixpanel from "mixpanel-browser"

const NotFound = () => {
  mixpanel.track("404 (front end)")
  const router = useRouter()
  // Arrived at from another page here, e.g., by a dead link in one
  const canGoBack = useCanGoBack()
  return (
    <>
      <Container
        h="100vh"
        alignItems="stretch"
        justifyContent="center"
        textAlign="center"
        maxW="sm"
        centerContent
      >
        <Text
          fontSize="8xl"
          color="ui.main"
          fontWeight="bold"
          lineHeight="1"
          mb={4}
        >
          404
        </Text>
        <Text fontSize="md">Oops!</Text>
        <Text fontSize="md">Page not found.</Text>
        <Button
          {...(canGoBack
            ? { onClick: () => router.history.back() }
            : { as: Link, to: "/" })}
          color="ui.main"
          borderColor="ui.main"
          variant="outline"
          mt={4}
        >
          {canGoBack ? "Go back" : "Go home"}
        </Button>
      </Container>
    </>
  )
}

export default NotFound
