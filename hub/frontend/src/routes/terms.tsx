/** The hub's terms of service, open to anyone, signed in or not. */
import { Container } from "@chakra-ui/react"
import { createFileRoute } from "@tanstack/react-router"

import Markdown from "../components/Common/Markdown"
import terms from "../content/terms.md?raw"

export const Route = createFileRoute("/terms")({
  component: Terms,
})

function Terms() {
  return (
    <Container maxW="3xl" py={8}>
      <Markdown>{terms}</Markdown>
    </Container>
  )
}
