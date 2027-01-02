import { ChakraProvider } from "@chakra-ui/react"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { renderToStaticMarkup } from "react-dom/server"
import { describe, expect, it, vi } from "vitest"

// FileContent pulls the PDF viewer in with it, which drags in a
// react-pdf-highlighter bundle vitest can't resolve, so stub it out.
vi.mock("../Common/PdfDocumentViewer", () => ({ default: () => null }))

import type { ContentsItem } from "../../client"
import { encodeBase64Utf8 } from "../../lib/strings"

import FileContent, { isBinary, listZipEntries } from "./FileContent"

const readme: ContentsItem = {
  name: "README.md",
  path: "README.md",
  type: "file",
  size: 120,
  in_repo: true,
  storage: "git",
  content: encodeBase64Utf8(
    '<p align="center">\n<img src="docs/img/logo.png" alt="Logo">\n</p>',
  ),
}

const numbersJson: ContentsItem = {
  name: "numbers.json",
  path: "pubs/applied-ocean-research-model/numbers.json",
  type: "file",
  size: 20,
  in_repo: true,
  storage: "git",
  content: encodeBase64Utf8('{\n  "answer": 42\n}'),
}

/** A ZIP archive of files stored as they are, which is all listing reads. */
function makeZip(files: Record<string, string>): Uint8Array {
  const encoder = new TextEncoder()
  const parts: number[] = []
  const directory: number[] = []
  const u16 = (n: number) => [n & 0xff, n >> 8]
  const u32 = (n: number) => [...u16(n & 0xffff), ...u16(n >>> 16)]
  for (const [path, text] of Object.entries(files)) {
    const name = [...encoder.encode(path)]
    const data = [...encoder.encode(text)]
    const sizes = [...u32(0), ...u32(data.length), ...u32(data.length)]
    const offset = parts.length
    parts.push(...u32(0x04034b50), ...u16(20), ...u16(0), ...u16(0))
    parts.push(...u32(0), ...sizes, ...u16(name.length), ...u16(0))
    parts.push(...name, ...data)
    directory.push(...u32(0x02014b50), ...u16(20), ...u16(20), ...u16(0))
    directory.push(...u16(0), ...u32(0), ...sizes, ...u16(name.length))
    directory.push(...u16(0), ...u16(0), ...u16(0), ...u16(0), ...u32(0))
    directory.push(...u32(offset), ...name)
  }
  const n = Object.keys(files).length
  return Uint8Array.from([
    ...parts,
    ...directory,
    ...u32(0x06054b50),
    ...u16(0),
    ...u16(0),
    ...u16(n),
    ...u16(n),
    ...u32(directory.length),
    ...u32(parts.length),
    ...u16(0),
  ])
}

describe("FileContent", () => {
  it("lists what's in a ZIP archive, and shows no bytes as text", () => {
    const zip = makeZip({
      "starter/": "",
      "starter/data/run é.csv": "t,a\n0,1\n",
      "starter/fit.py": "print(1)\n",
    })
    expect(listZipEntries(zip)).toEqual([
      { path: "starter/data/run é.csv", size: 8 },
      { path: "starter/fit.py", size: 9 },
    ])
    // Cut short, it has no directory to read
    expect(listZipEntries(zip.subarray(0, zip.length - 30))).toBeNull()
    expect(listZipEntries(new Uint8Array(4))).toBeNull()
    const content = btoa(String.fromCharCode(...zip))
    const render = (item: ContentsItem) =>
      renderToStaticMarkup(
        <QueryClientProvider client={new QueryClient()}>
          <ChakraProvider>
            <FileContent item={item} />
          </ChakraProvider>
        </QueryClientProvider>,
      )
    const archive = { ...numbersJson, name: "starter.zip", content }
    const html = render(archive)
    expect(html).toContain("2 files")
    expect(html).toContain("starter/fit.py")
    expect(html).not.toContain("PK")
    // Any other binary file has no preview, while text is still shown
    expect(isBinary(content)).toBe(true)
    expect(isBinary(String(numbersJson.content))).toBe(false)
    expect(render({ ...archive, name: "model.bin" })).toContain("No preview")
    expect(render(numbersJson)).not.toContain("No preview")
  })

  it("loads README images declared by a repo path from the project", () => {
    const client = new QueryClient()
    client.setQueryData(
      ["projects", "me", "proj", "contents", "docs/img/logo.png", undefined],
      { content: "AAAA" },
    )
    const html = renderToStaticMarkup(
      <QueryClientProvider client={client}>
        <ChakraProvider>
          <FileContent item={readme} accountName="me" projectName="proj" />
        </ChakraProvider>
      </QueryClientProvider>,
    )
    // Without the project's repo, the relative src would resolve against the
    // files page URL and 404
    expect(html).toContain('src="data:image/png;base64,AAAA"')
  })

  // Regression test for #1823: the git ref must be passed via a non-reserved
  // prop. When it was named `ref`, React treated the ref string as a string
  // ref on the function component and threw "Element ref was specified as a
  // string ... but no owner was set", breaking every file view at a ref.
  it("renders a file at a git ref without treating the ref as a React ref", () => {
    const client = new QueryClient()
    const html = renderToStaticMarkup(
      <QueryClientProvider client={client}>
        <ChakraProvider>
          <FileContent
            item={numbersJson}
            accountName="me"
            projectName="proj"
            gitRef="1a1c5de"
          />
        </ChakraProvider>
      </QueryClientProvider>,
    )
    expect(html).toContain("answer")
  })

  it("marks the lines a citation names, in Markdown's source too", () => {
    const client = new QueryClient()
    const log: ContentsItem = {
      ...numbersJson,
      name: "run.log",
      path: "logs/run.log",
      content: encodeBase64Utf8("one\ntwo\nthree\nfour\n"),
    }
    const render = (item: ContentsItem, lines?: [number, number]) =>
      renderToStaticMarkup(
        <QueryClientProvider client={client}>
          <ChakraProvider>
            <FileContent item={item} highlightLines={lines} />
          </ChakraProvider>
        </QueryClientProvider>,
      )
    expect(render(log).match(/cited-line/g)).toBeNull()
    expect(render(log, [2, 3]).match(/cited-line/g)).toHaveLength(2)
    // Rendered Markdown has no lines to mark, so its source is shown
    const notes = { ...readme, content: encodeBase64Utf8("# Notes\n\nText") }
    expect(render(notes)).toContain("chakra-heading")
    const cited = render(notes, [1, 1])
    expect(cited).not.toContain("chakra-heading")
    expect(cited.match(/cited-line/g)).toHaveLength(1)
  })
})
