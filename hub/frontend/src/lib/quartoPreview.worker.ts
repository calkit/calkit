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
      const path = (dir + decodeURI(src)).replace(/^\.\//, "")
      const ext = path.slice(path.lastIndexOf(".") + 1).toLowerCase()
      const data = readBase64(path)
      if (data === null || !MIME[ext]) return tag
      return `${pre}data:${MIME[ext]};base64,${data}${post}`
    })
}

// A document as Quarto 2 can render it: attributes in its order, which
// Quarto 1 doesn't require, and an embedded notebook output, which it
// can't show, named instead
function prepare(text: string): string {
  return orderAttributes(text).replace(
    /^([ \t]*)\{\{<\s*embed\s+(\S+?)\s*>\}\}[ \t]*$/gm,
    (_, indent, src) => `${indent}*Not in draft: output from ${src}*`,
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
    for (const path of msg.remove ?? []) {
      vfs_remove_file(path)
    }
    for (const [path, content] of Object.entries(msg.files)) {
      if (typeof content === "string") {
        vfs_add_file(
          path,
          /\.(qmd|md|markdown)$/.test(path) ? prepare(content) : content,
        )
      } else {
        vfs_add_binary_file(path, content)
      }
    }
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
