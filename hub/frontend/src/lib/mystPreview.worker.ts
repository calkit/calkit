/**
 * Renders MyST documents to HTML off the main thread with MyST's own parser
 * and transforms, which run no code, for the document editor's draft
 * preview. Calkit's plugin runs as `calkit myst build` writes it, reading
 * the editor's files through the few Node modules it uses, so the page shows
 * the same values and where they came from. Mermaid diagrams are left for
 * the page's host to draw.
 */
import { sha1 } from "js-sha1"
import katex from "katex"
import { mystParse } from "myst-parser"
import { mystToHast } from "myst-to-html"
import {
  ReferenceState,
  basicTransformationsPlugin,
  enumerateTargetsPlugin,
  footnotesPlugin,
  getFrontmatter,
  htmlPlugin,
  joinGatesPlugin,
  keysPlugin,
  mathPlugin,
  reconstructHtmlPlugin,
  resolveReferencesPlugin,
} from "myst-transforms"
import pathB from "path-browserify"
import rehypeStringify from "rehype-stringify"
import { unified } from "unified"
import { VFile } from "vfile"

import type { PreviewRequest } from "./documentPreview"

// Where project files are, as the plugin sees them
const ROOT = "/project"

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
.ck-authors{color:#555;margin-top:-.5rem}
.ck-abstract{border-left:3px solid #ddd;padding-left:1rem;color:#333}
.ck-messages{background:#fff4e5;border:1px solid #f0c48a;padding:.5rem 1rem;font-size:.85rem}
img{max-width:100%}
figure{margin:1.5rem 0}
figcaption{font-size:.9rem;color:#444}
.caption-number{font-weight:600;margin-right:.4rem}
table{border-collapse:collapse;margin:.5rem 0;font-size:.9rem}
th,td{border:1px solid #ddd;padding:.25rem .6rem}
pre{background:#f6f8fa;padding:.75rem;overflow:auto}
code{font-size:.9em}
abbr{text-decoration:none}
a{color:#0b61a4}
.admonition{border-left:4px solid #4a90d9;background:#f4f8fd;padding:.25rem 1rem;margin:1rem 0}
.admonition.warning{border-color:#e08e0b;background:#fff8ec}
.admonition-title{font-weight:600}
`

const decoder = new TextDecoder()
const files = new Map<string, string | Uint8Array>()
let loaded: { text: string; plugin: CalkitPlugin } | null = null
// Where the plugin was found, beside its CSS
let pluginDir: string | null = null

interface CalkitPlugin {
  directives: unknown[]
  roles: unknown[]
  transforms: { plugin: () => (tree: unknown, vfile: VFile) => void }[]
}

function getBytes(absPath: string): Uint8Array | null {
  const content = files.get(absPath.slice(ROOT.length + 1))
  if (content === undefined) return null
  return typeof content === "string"
    ? new TextEncoder().encode(content)
    : content
}

function getText(path: string): string | null {
  const content = files.get(path)
  if (content === undefined) return null
  return typeof content === "string" ? content : decoder.decode(content)
}

// The Node modules the plugin imports, over the editor's files
const node = {
  fs: {
    existsSync: (p: string) => getBytes(p) !== null,
    readFileSync(p: string, encoding?: string) {
      const bytes = getBytes(p)
      if (bytes === null) throw new Error(`ENOENT: ${p}`)
      return encoding ? decoder.decode(bytes) : bytes
    },
  },
  path: {
    ...pathB,
    resolve: (...parts: string[]) => pathB.resolve("/", ...parts),
  },
  crypto: {
    createHash() {
      const hash = sha1.create()
      const out = {
        update(data: string | Uint8Array) {
          hash.update(data)
          return out
        },
        digest: () => hash.hex(),
      }
      return out
    },
  },
}
;(globalThis as Record<string, unknown>).__ckNode = node

// Calkit's plugin beside the nearest myst.yml at or above the document
async function loadPlugin(docPath: string): Promise<CalkitPlugin | null> {
  let dir = pathB.dirname(docPath)
  let text: string | null = null
  for (;;) {
    text = getText(pathB.join(dir, "_plugins/calkit.mjs").replace(/^\.\//, ""))
    if (text !== null || dir === "." || dir === "/" || !dir) break
    dir = pathB.dirname(dir)
  }
  pluginDir = text === null ? null : dir
  if (text === null) return null
  if (loaded?.text === text) return loaded.plugin
  const shimmed = text
    .replace(
      'import crypto from "node:crypto";',
      "const crypto = globalThis.__ckNode.crypto;",
    )
    .replace('import fs from "node:fs";', "const fs = globalThis.__ckNode.fs;")
    .replace(
      'import path from "node:path";',
      "const path = globalThis.__ckNode.path;",
    )
  const source = `const process = { env: {}, cwd: () => ${JSON.stringify(ROOT)} };\n${shimmed}`
  const url = URL.createObjectURL(
    new Blob([source], { type: "text/javascript" }),
  )
  try {
    const plugin = (await import(/* @vite-ignore */ url))
      .default as CalkitPlugin
    loaded = { text, plugin }
    return plugin
  } finally {
    URL.revokeObjectURL(url)
  }
}

function escapeHtml(text: string): string {
  return text.replace(
    /[&<>"]/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]!,
  )
}

// MyST's nodes as HTML, for a tree MyST's transforms have already numbered
// and titled
type State = {
  all: (node: unknown) => unknown[]
  patch: (from: unknown, to: unknown) => void
}
type Node = Record<string, unknown> & { class?: string; value?: string }
const element = (tagName: string) => (state: State, node: Node) => {
  const out = {
    type: "element",
    tagName,
    properties: { className: node.class ? node.class.split(" ") : undefined },
    children: state.all(node),
  }
  state.patch(node, out)
  return out
}
const math = (displayMode: boolean) => (_state: State, node: Node) => ({
  type: "raw",
  value: katex.renderToString(node.value ?? "", {
    displayMode,
    output: "mathml",
    throwOnError: false,
  }),
})
const HANDLERS = {
  details: element("details"),
  summary: element("summary"),
  captionNumber: (_state: State, node: Node) => {
    const kind = String(node.kind ?? "")
    return {
      type: "element",
      tagName: "span",
      properties: { className: ["caption-number"] },
      children: [
        {
          type: "text",
          value: `${kind.charAt(0).toUpperCase()}${kind.slice(1)} ${node.enumerator ?? ""}`,
        },
      ],
    }
  },
  math: math(true),
  inlineMath: math(false),
  mermaid: (_state: State, node: Node) => ({
    type: "element",
    tagName: "pre",
    properties: { className: ["mermaid"] },
    children: [{ type: "text", value: node.value ?? "" }],
  }),
  // Comment threads, among others, which the editor shows beside it
  comment: () => undefined,
}

function toHtml(tree: unknown): string {
  const pipe = unified()
    .use(mystToHast, { handlers: HANDLERS, allowDangerousHtml: true } as any)
    .use(rehypeStringify, { allowDangerousHtml: true })
  return String(pipe.stringify(pipe.runSync(tree as any) as any))
}

// The page with its images, relative to the document, written into it
function inlineImages(html: string, docPath: string): string {
  const dir = pathB.dirname(docPath)
  return html.replace(
    /(<img\b[^>]*\bsrc=")([^"]+)(")/g,
    (tag, pre, src, post) => {
      if (/^(?:[a-z]+:|\/\/|#)/i.test(src)) return tag
      const path = pathB.normalize(pathB.join(dir, decodeURI(src)))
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

async function render(docPath: string): Promise<string> {
  const text = getText(docPath)
  if (text === null) throw new Error(`${docPath} isn't loaded`)
  const plugin = await loadPlugin(docPath)
  const vfile = new VFile({ path: `${ROOT}/${docPath}` })
  const parse = (content: string) =>
    mystParse(content, {
      directives: (plugin?.directives ?? []) as any,
      roles: (plugin?.roles ?? []) as any,
      vfile,
    })
  const tree = parse(text)
  const { frontmatter } = getFrontmatter(vfile, tree) as {
    frontmatter: Record<string, unknown>
  }
  const state = new ReferenceState(docPath, { frontmatter, vfile })
  const pipe = unified()
    .use(reconstructHtmlPlugin)
    .use(htmlPlugin)
    .use(basicTransformationsPlugin, { parser: parse })
    .use(mathPlugin, { macros: {} })
  for (const transform of plugin?.transforms ?? []) {
    pipe.use(transform.plugin)
  }
  pipe
    .use(enumerateTargetsPlugin, { state })
    .use(footnotesPlugin)
    .use(joinGatesPlugin)
    .use(resolveReferencesPlugin, { state })
    .use(keysPlugin)
    .runSync(tree as any, vfile)
  // The title, authors, and abstract MyST's themes show above the text
  const listed = frontmatter.authors ?? frontmatter.author ?? []
  const authors = (Array.isArray(listed) ? listed : [listed])
    .map((a) => (typeof a === "string" ? a : (a as { name?: unknown })?.name))
    .filter((name): name is string => typeof name === "string" && !!name)
  const abstract =
    typeof frontmatter.abstract === "string"
      ? toHtml(parse(frontmatter.abstract))
      : ""
  const head = [
    // A title taken from a heading the text still shows isn't repeated
    frontmatter.title && !frontmatter.content_includes_title
      ? `<h1>${escapeHtml(String(frontmatter.title))}</h1>`
      : "",
    authors.length
      ? `<p class="ck-authors">${escapeHtml(authors.join(", "))}</p>`
      : "",
    abstract ? `<div class="ck-abstract">${abstract}</div>` : "",
  ].join("")
  const messages = vfile.messages.length
    ? `<div class="ck-messages">${vfile.messages
        .map((m) => `<div>${escapeHtml(m.message)}</div>`)
        .join("")}</div>`
    : ""
  const pluginCss =
    pluginDir === null
      ? ""
      : getText(
          pathB.join(pluginDir, "_plugins/calkit.css").replace(/^\.\//, ""),
        ) ?? ""
  const body = inlineImages(toHtml(tree), docPath)
  return `<!DOCTYPE html><html><head><meta charset="utf-8"><style>${CSS}${pluginCss}</style></head><body>${messages}${head}${body}</body></html>`
}

self.onmessage = async (event: MessageEvent<PreviewRequest>) => {
  const msg = event.data
  if (msg.type === "files") {
    for (const path of msg.remove ?? []) files.delete(path)
    for (const [path, content] of Object.entries(msg.files)) {
      files.set(path, content)
    }
    return
  }
  try {
    const html = await render(msg.path)
    self.postMessage({ type: "rendered", id: msg.id, html })
  } catch (e) {
    self.postMessage({
      type: "failed",
      id: msg.id,
      error: e instanceof Error ? e.message : String(e),
    })
  }
}

self.postMessage({ type: "ready" })
