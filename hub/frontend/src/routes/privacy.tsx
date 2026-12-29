/** The hub's privacy policy, open to anyone, signed in or not. */
import { Container } from "@chakra-ui/react"
import { createFileRoute } from "@tanstack/react-router"

import Markdown from "../components/Common/Markdown"
import privacy from "../content/privacy.md?raw"

export const Route = createFileRoute("/privacy")({
  component: Privacy,
})

function Privacy() {
  return (
    <Container maxW="3xl" py={8}>
      <Markdown headingIds>{privacy}</Markdown>
    </Container>
  )
}
