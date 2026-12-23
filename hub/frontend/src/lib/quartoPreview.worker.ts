/**
 * Renders Quarto documents to HTML off the main thread with Quarto 2's
 * WebAssembly build, which runs no code, for the Quarto editor's draft
 * preview. The page comes back self-contained, with the theme, scripts, and
 * project images inlined, so it can be shown in a sandboxed frame.
 */
import init, {
  init as initRuntime,
  render_qmd,
  vfs_add_binary_file,
  vfs_add_file,
  vfs_list_files,
  vfs_read_binary_file,
  vfs_read_file,
  vfs_remove_file,
} from "../vendor/quarto/wasm_quarto_hub_client.js"
import { setVfsCallbacks } from "../wasm-js-bridge/sass.js"
import type { PreviewRequest } from "./documentPreview"
import { orderAttributes } from "./quartoComments"

const MIME: Record<string, string> = {
  png: "image/png",
  jpg: "image/jpeg",
  jpeg: "image/jpeg",
  gif: "image/gif",
  svg: "image/svg+xml",
  webp: "image/webp",
  pdf: "application/pdf",
}

let ready: Promise<void> | null = null

function start(): Promise<void> {
  ready ??= init().then(() => {
    initRuntime()
    const read = (path: string): string | null => {
      try {
        const result = JSON.parse(vfs_read_file(path))
        return result.success && result.content !== undefined
          ? result.content
          : null
      } catch {
        return null
      }
    }
    setVfsCallbacks(
      read,
      (path) => read(path) !== null,
      () => {
        try {
          return JSON.parse(vfs_list_files()).files ?? []
        } catch {
          return []
        }
      },
    )
  })
  return ready
}

function readText(path: string): string | null {
  try {
    const result = JSON.parse(vfs_read_file(path))
    return result.success ? result.content : null
  } catch {
    return null
  }
}

function readBase64(path: string): string | null {
  try {
    const result = JSON.parse(vfs_read_binary_file(path))
    return result.success ? result.content : null
  } catch {
    return null
  }
}

// Quarto's errors are colored for a terminal
const ANSI = new RegExp(`${String.fromCharCode(27)}\\[[0-9;]*m`, "g")

function escapeScript(text: string): string {
  return text.replace(/<\/script/gi, "<\\/script")
}

// The page with what it links to in Quarto's virtual files, e.g., its
// theme, and the project's images, written into it
function inline(html: string, docPath: string): string {
  const dir = docPath.includes("/")
    ? docPath.slice(0, docPath.lastIndexOf("/") + 1)
    : ""
  return html
    .replace(
      /<link rel="stylesheet" href="(\/\.quarto\/[^"]+)"[^>]*>/g,
      (tag, href) => {
        const css = readText(href)
        // A byte order mark in a style element is read as part of its first
        // selector, which drops Bootstrap's :root variables
        return css === null
          ? tag
          : `<style>${css.replace(/^\uFEFF/, "")}</style>`
      },
    )
    .replace(
      /<script src="(\/\.quarto\/[^"]+)"[^>]*><\/script>/g,
      (tag, src) => {
        const js = readText(src)
        return js === null ? tag : `<script>${escapeScript(js)}</script>`
      },
    )
    .replace(/(<img\b[^>]*\bsrc=")([^"]+)(")/g, (tag, pre, src, post) => {
      if (/^(?:[a-z]+:|\/\/|#)/i.test(src)) return tag
      // A % that isn't an escape, e.g., in a file's name, is itself
      let name = src
      try {
        name = decodeURI(src)
      } catch {}
      const path = (dir + name).replace(/^\.\//, "")
      const ext = path.slice(path.lastIndexOf(".") + 1).toLowerCase()
      const data = readBase64(path)
      if (data === null || !MIME[ext]) return tag
      return `${pre}data:${MIME[ext]};base64,${data}${post}`
    })
}

type NotebookCell = {
  source?: string | string[]
  outputs?: { data?: Record<string, string | string[]> }[]
}

const joinText = (v: string | string[] | undefined) =>
  Array.isArray(v) ? v.join("") : v ?? ""

// A cell's saved output from a notebook in the files, as Markdown that shows
// it, written where the document can read it, or null if there's none
function getEmbedded(dir: string, src: string): string | null {
  const [file, label] = src.replace(/^["']|["']$/g, "").split("#")
  const nbPath = file.startsWith("/") ? file.slice(1) : dir + file
  const text = readText(nbPath)
  if (!label || text === null) return null
  let cells: NotebookCell[]
  try {
    cells = JSON.parse(text).cells ?? []
  } catch {
    return null
  }
  const option = (source: string, name: string) =>
    new RegExp(`^#\\|\\s*${name}:\\s*(.*?)\\s*$`, "m").exec(source)?.[1]
  const cell = cells.find((c) => option(joinText(c.source), "label") === label)
  if (!cell) return null
  const caption = option(joinText(cell.source), "fig-cap") ?? ""
  for (const { data } of cell.outputs ?? []) {
    if (!data) continue
    for (const [mime, extension] of [
      ["image/png", "png"],
      ["image/jpeg", "jpg"],
      ["image/svg+xml", "svg"],
    ]) {
      if (!data[mime]) continue
      const name = `.ck-embed/${label}.${extension}`
      if (extension === "svg") {
        vfs_add_file(dir + name, joinText(data[mime]))
      } else {
        const b64 = joinText(data[mime]).replace(/\s/g, "")
        vfs_add_binary_file(
          dir + name,
          Uint8Array.from(atob(b64), (c) => c.charCodeAt(0)),
        )
      }
      return `![${caption}](${name}){#${label}}`
    }
    if (data["text/html"]) {
      return `\`\`\`{=html}\n${joinText(data["text/html"])}\n\`\`\``
    }
  }
  // Committed without outputs, it's shown as it was rendered, with its
  // images in the page
  const page = readText(nbPath.replace(/\.ipynb$/, ".html"))
  const at = page?.indexOf(`id="${label}"`) ?? -1
  if (!page || at < 0) return null
  const next = page.indexOf(' id="fig-', at + 1)
  return getPageOutput(dir, page.slice(at, next < 0 ? undefined : next), {
    label,
    caption,
  })
}

// The output in part of a rendered page, as Markdown that shows it: an image
// written where the document can read it, or printed text
function getPageOutput(
  dir: string,
  part: string,
  { label, caption = "" }: { label?: string; caption?: string },
): string | null {
  const image = /<img[^>]*\ssrc="data:(image\/[\w+]+);base64,([^"]+)"/.exec(
    part,
  )
  if (image) {
    const shown =
      /<figcaption[^>]*>([\s\S]*?)<\/figcaption>/
        .exec(part)?.[1]
        .replace(/<[^>]+>/g, "")
        .replace(/^\s*Figure[\s\u00a0]*\d+:\s*/, "")
        .trim() ?? caption
    const extension = image[1].split("/")[1].replace("svg+xml", "svg")
    const name = `.ck-embed/${label ?? `cell-${++nUnlabeled}`}.${extension}`
    vfs_add_binary_file(
      dir + name,
      Uint8Array.from(atob(image[2]), (c) => c.charCodeAt(0)),
    )
    return `![${shown}](${name})${label ? `{#${label}}` : ""}`
  }
  const printed =
    /<div class="cell-output cell-output-stdout">\s*<pre[^>]*><code>([\s\S]*?)<\/code><\/pre>/.exec(
      part,
    )
  if (!printed) return null
  const text = printed[1]
    .replace(/<[^>]+>/g, "")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&amp;/g, "&")
  return `\`\`\`\n${text.replace(/\n$/, "")}\n\`\`\``
}

let nUnlabeled = 0

// A document's code cells with the outputs from its last render, since the
// draft runs no code: the cell's code as text, then what it made, found by
// label, or else by position, in the page it was rendered to
function fillCells(text: string, dir: string, path: string): string {
  const page = readText(path.replace(/\.(qmd|md)$/i, ".html"))
  const cellParts = page?.split(/<div class="cell"[ >]/).slice(1) ?? []
  let nCells = 0
  return text.replace(
    /^(`{3,})[ \t]*\{([a-zA-Z]\w*)[^}\n]*\}[^\n]*\n([\s\S]*?)^\1[ \t]*$/gm,
    (cell, _fence, language, body: string) => {
      if (["mermaid", "dot", "ojs"].includes(language)) return cell
      const index = nCells++
      const option = (name: string) =>
        new RegExp(`^#\\|\\s*${name}:\\s*(.*?)\\s*$`, "m").exec(body)?.[1]
      const label = option("label")
      const code = body.replace(/^#\|.*\n?/gm, "").replace(/\n$/, "")
      let output: string | null = null
      if (page && label) {
        const at = page.indexOf(`id="${label}"`)
        if (at >= 0) {
          const next = page.indexOf(' id="fig-', at + 1)
          output = getPageOutput(
            dir,
            page.slice(at, next < 0 ? undefined : next),
            { label, caption: option("fig-cap") },
          )
        }
      } else if (cellParts[index]) {
        output = getPageOutput(dir, cellParts[index], {})
      }
      const shown =
        option("echo") === "false"
          ? ""
          : `\`\`\`${language}\n${code}\n\`\`\`\n\n`
      return (
        shown +
        (output ?? `*Not in draft: output from ${label ?? `${language} cell`}*`)
      )
    },
  )
}

// A document as Quarto 2 can render it: attributes in its order, which
// Quarto 1 doesn't require, its code cells' outputs from its last render,
// and a notebook's output it embeds, which it can't read, from the
// notebook's saved outputs
function prepare(text: string, path: string): string {
  const dir = path.includes("/") ? path.slice(0, path.lastIndexOf("/") + 1) : ""
  nUnlabeled = 0
  return fillCells(orderAttributes(text), dir, path).replace(
    /^([ \t]*)\{\{<\s*embed\s+(\S+?)\s*>\}\}[ \t]*$/gm,
    (_, indent, src) =>
      indent + (getEmbedded(dir, src) ?? `*Not in draft: output from ${src}*`),
  )
}

self.onmessage = async (event: MessageEvent<PreviewRequest>) => {
  const msg = event.data
  try {
    await start()
  } catch (e) {
    if (msg.type === "render") {
      self.postMessage({ type: "failed", id: msg.id, error: String(e) })
    }
    return
  }
  if (msg.type === "files") {
    // One file that can't be added, e.g., one Quarto can't read, doesn't
    // stop the rest
    const tryEach = <T>(items: T[], add: (item: T) => void) => {
      for (const item of items) {
        try {
          add(item)
        } catch (e) {
          console.warn("Preview file not added", e)
        }
      }
    }
    tryEach(msg.remove ?? [], (path) => vfs_remove_file(path))
    // Documents last, since one can embed outputs from a notebook
    const isDoc = (path: string) => /\.(qmd|md|markdown)$/.test(path)
    const entries = Object.entries(msg.files)
    tryEach(entries, ([path, content]) => {
      if (isDoc(path)) return
      if (typeof content === "string") {
        vfs_add_file(path, content)
      } else {
        vfs_add_binary_file(path, content)
      }
    })
    tryEach(entries, ([path, content]) => {
      if (isDoc(path) && typeof content === "string") {
        vfs_add_file(path, prepare(content, path))
      }
    })
    return
  }
  try {
    const result = JSON.parse(await render_qmd(msg.path))
    if (result.success) {
      const html = inline(result.html as string, msg.path)
      self.postMessage({ type: "rendered", id: msg.id, html })
    } else {
      self.postMessage({
        type: "failed",
        id: msg.id,
        error: String(result.error ?? "Render failed").replace(ANSI, ""),
      })
    }
  } catch (e) {
    self.postMessage({ type: "failed", id: msg.id, error: String(e) })
  }
}

start().then(
  () => self.postMessage({ type: "ready" }),
  (e) => self.postMessage({ type: "failed", id: -1, error: String(e) }),
)
