/**
 * Renders plain Markdown to HTML off the main thread for the document
 * editor's draft preview, as the hub shows Markdown files elsewhere, with
 * GitHub's extensions and math, and images from the project written in.
 */
import katex from "katex"
import pathB from "path-browserify"
import rehypeRaw from "rehype-raw"
import rehypeStringify from "rehype-stringify"
import remarkGfm from "remark-gfm"
import remarkMath from "remark-math"
import remarkParse from "remark-parse"
import remarkRehype from "remark-rehype"
import { unified } from "unified"

import type { PreviewRequest } from "./documentPreview"

const MIME: Record<string, string> = {
  png: "image/png",
  jpg: "image/jpeg",
  jpeg: "image/jpeg",
  gif: "image/gif",
  svg: "image/svg+xml",
  webp: "image/webp",
}

const CSS = `
body{font:16px/1.6 system-ui,sans-serif;color:#1a1a1a;max-width:46rem;margin:2rem auto;padding:0 1.5rem}
h1,h2,h3,h4{line-height:1.25}
img{max-width:100%}
table{border-collapse:collapse;margin:.5rem 0;font-size:.9rem}
th,td{border:1px solid #ddd;padding:.25rem .6rem}
pre{background:#f6f8fa;padding:.75rem;overflow:auto}
code{font-size:.9em}
blockquote{border-left:3px solid #ddd;margin-left:0;padding-left:1rem;color:#444}
a{color:#0b61a4}
`

const files = new Map<string, string | Uint8Array>()
const decoder = new TextDecoder()

const pipeline = unified()
  .use(remarkParse)
  .use(remarkGfm)
  .use(remarkMath)
  // Math as KaTeX renders it, since rehype-katex parses its HTML with
  // DOMParser, which workers don't have
  .use(remarkRehype, {
    allowDangerousHtml: true,
    handlers: {
      math: (_state, node) => ({
        type: "raw",
        value: katex.renderToString(node.value ?? "", {
          displayMode: true,
          output: "mathml",
          throwOnError: false,
        }),
      }),
      inlineMath: (_state, node) => ({
        type: "raw",
        value: katex.renderToString(node.value ?? "", {
          output: "mathml",
          throwOnError: false,
        }),
      }),
    },
  })
  .use(rehypeRaw)
  .use(rehypeStringify)

// The page with its images, relative to the document, written into it
function inlineImages(html: string, docPath: string): string {
  const dir = pathB.dirname(docPath)
  return html.replace(
    /(<img\b[^>]*\bsrc=")([^"]+)(")/g,
    (tag, pre, src, post) => {
      if (/^(?:[a-z]+:|\/\/|#)/i.test(src)) return tag
      let name = src
      try {
        name = decodeURI(src)
      } catch {}
      const path = pathB.normalize(pathB.join(dir, name))
      const type = MIME[path.slice(path.lastIndexOf(".") + 1).toLowerCase()]
      const content = files.get(path)
      if (!type || content === undefined) return tag
      const bytes =
        typeof content === "string"
          ? new TextEncoder().encode(content)
          : content
      let binary = ""
      for (let i = 0; i < bytes.length; i += 0x8000) {
        binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000))
      }
      return `${pre}data:${type};base64,${btoa(binary)}${post}`
    },
  )
}

function render(docPath: string): string {
  const content = files.get(docPath)
  if (content === undefined) throw new Error(`${docPath} isn't loaded`)
  const text = typeof content === "string" ? content : decoder.decode(content)
  // Front matter isn't shown
  const body = text.replace(/^---\r?\n[\s\S]*?\r?\n---\r?\n/, "")
  const html = inlineImages(String(pipeline.processSync(body)), docPath)
  return `<!DOCTYPE html><html><head><meta charset="utf-8"><style>${CSS}</style></head><body>${html}</body></html>`
}

self.onmessage = (event: MessageEvent<PreviewRequest>) => {
  const msg = event.data
  if (msg.type === "files") {
    for (const path of msg.remove ?? []) files.delete(path)
    for (const [path, content] of Object.entries(msg.files)) {
      files.set(path, content)
    }
    return
  }
  try {
    self.postMessage({ type: "rendered", id: msg.id, html: render(msg.path) })
  } catch (e) {
    self.postMessage({
      type: "failed",
      id: msg.id,
      error: e instanceof Error ? e.message : String(e),
    })
  }
}

self.postMessage({ type: "ready" })
