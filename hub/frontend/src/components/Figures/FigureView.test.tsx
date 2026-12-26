import { ChakraProvider } from "@chakra-ui/react"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it } from "vitest"

import type { Figure } from "../../client"
import { HtmlFigure } from "./FigureView"

const figure = {
  path: "figures/explorer.html",
  title: "Explorer",
  content: btoa("<p>Explorer</p>"),
} as Figure

const render = (props: { fillHeight?: boolean }) =>
  renderToStaticMarkup(
    <ChakraProvider>
      <QueryClientProvider client={new QueryClient()}>
        <HtmlFigure figure={figure} {...props} />
      </QueryClientProvider>
    </ChakraProvider>,
  )

describe("HtmlFigure", () => {
  it("is a fixed 400px tall on a page that doesn't bound it", () => {
    const html = render({})
    expect(html).toContain("height:400px")
    expect(html).toContain('sandbox="allow-scripts allow-popups"')
  })

  it("fills a container that bounds its height, e.g., a modal", () => {
    const html = render({ fillHeight: true })
    expect(html).not.toContain("height:400px")
    expect(html).toContain("height:100%")
  })
})
