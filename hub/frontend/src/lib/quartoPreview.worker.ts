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
import {
  type PreviewRequest,
  type RenderProblem,
  getRenderProblems,
} from "./documentPreview"
import { orderAttributes } from "./quartoComments"
import {
  type Draft,
  dropFrontMatterFiles,
  replaceInDraft,
  shieldBlocks,
  shieldLatex,
  toDraft,
  wrapMathEnvironments,
} from "./quartoDraft"

const MIME: Record<string, string> = {
  png: "image/png",
  jpg: "image/jpeg",
  jpeg: "image/jpeg",
  gif: "image/gif",
  svg: "image/svg+xml",
  webp: "image/webp",
  pdf: "application/pdf",
}

// How many times a lenient render tries again without what it couldn't read
const MAX_ROUNDS = 4

let ready: Promise<void> | null = null
// Each document as it was given to Quarto
const drafts = new Map<string, Draft>()
// Parts of each that Quarto couldn't read, by their text, with why, which
// every render after leaves out, until other files change
const unread = new Map<string, Map<string, string>>()
// Those that only rendered with their raw LaTeX shown as written, which
// every render after does, until other files change
const latexShown = new Set<string>()
// Parts a lenient render left out and still failed, which the next one
// leaves out too, once it fails with them, to carry on from there
const tried = new Map<string, Map<string, string>>()
// Files each one's front matter names that aren't there or can't be read,
// by path, with what Quarto said, which every render after leaves out
const missing = new Map<string, Map<string, string>>()
// Files copied to where Quarto looks for them, by where they are: it joins
// a document's folder onto the path in the project of a bibliography or
// citation style it found
const copies = new Map<string, string>()
// Whether the next render finds again what it can't read, having left
// some out that may be readable with the files that came since
let relearn = false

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
      // From the project's root with a slash first, as Quarto reads it
      const path = getProjectPath(name.startsWith("/") ? "" : dir, name)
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
function fillCells(draft: Draft, dir: string, path: string): Draft {
  const page = readText(path.replace(/\.(qmd|md)$/i, ".html"))
  const cellParts = page?.split(/<div class="cell"[ >]/).slice(1) ?? []
  let nCells = 0
  return replaceInDraft(
    draft,
    /^(`{3,})[ \t]*\{([a-zA-Z]\w*)[^}\n]*\}[^\n]*\n([\s\S]*?)^\1[ \t]*$/gm,
    (cell, _fence, language, body) => {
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
// Quarto 1 doesn't require, LaTeX math environments as display math, its
// code cells' outputs from its last render, and a notebook's output it
// embeds, which it can't read, from the notebook's saved outputs
function prepare(text: string, path: string): Draft {
  const dir = path.includes("/") ? path.slice(0, path.lastIndexOf("/") + 1) : ""
  nUnlabeled = 0
  const draft = toDraft(wrapMathEnvironments(orderAttributes(text)))
  return replaceInDraft(
    fillCells(draft, dir, path),
    /^([ \t]*)\{\{<\s*embed\s+(\S+?)\s*>\}\}[ \t]*$/gm,
    (_, indent, src) =>
      indent + (getEmbedded(dir, src) ?? `*Not in draft: output from ${src}*`),
  )
}

// A path as the files have it, from one in an error
const getFilePath = (path: string) => path.replace(/^\/(?:project\/)?/, "")

// A path in the project, from one a document in a folder names
function getProjectPath(dir: string, name: string): string {
  const parts: string[] = []
  for (const part of `${dir}/${getFilePath(name)}`.split("/")) {
    if (part === "..") parts.pop()
    else if (part && part !== ".") parts.push(part)
  }
  return parts.join("/")
}

// A document rendered, leaving out the parts known to be unreadable, and,
// if lenient, any more that stop it, with where in the sources those are,
// or else where it failed
async function renderDraft(
  path: string,
  lenient: boolean,
): Promise<{ html?: string; error?: string; problems: RenderProblem[] }> {
  // Documents as given to Quarto for this render
  const working = new Map<string, Draft>()
  const problems: RenderProblem[] = []
  const shield = (
    docPath: string,
    pick: Parameters<typeof shieldBlocks>[1],
    getMessage: (text: string, line: number) => string,
  ) => {
    const current = working.get(docPath) ?? drafts.get(docPath)
    if (!current) return []
    const { draft, shielded } = shieldBlocks(current, pick)
    if (!shielded.length) return []
    working.set(docPath, draft)
    vfs_add_file(docPath, draft.text)
    for (const part of shielded) {
      problems.push({
        path: docPath,
        line: part.line,
        column: 1,
        message: `Not in draft: ${getMessage(part.text, part.line)}`,
      })
    }
    return shielded
  }
  // Documents without their parts given, by their text, with why
  const shieldKnown = (parts: Map<string, Map<string, string>>) => {
    for (const [docPath, known] of parts) {
      shield(
        docPath,
        (block) => known.has(block.text),
        (text) => known.get(text) ?? "",
      )
    }
  }
  const getDir = (docPath: string) =>
    docPath.includes("/") ? docPath.slice(0, docPath.lastIndexOf("/")) : ""
  // A document without the files given, by path, that its front matter
  // names, each with why it's left out
  const dropFiles = (docPath: string, files: Map<string, string>) => {
    const current = working.get(docPath) ?? drafts.get(docPath)
    if (!current) return false
    const dir = getDir(docPath)
    const { draft, dropped } = dropFrontMatterFiles(current, (name) =>
      files.has(getProjectPath(dir, name)),
    )
    if (!dropped.length) return false
    working.set(docPath, draft)
    vfs_add_file(docPath, draft.text)
    for (const { line, name } of dropped) {
      const why = files.get(getProjectPath(dir, name))
      const message = `Not in draft: ${name}: ${why}`
      problems.push({ path: docPath, line, column: 1, message })
    }
    return true
  }
  // The documents as this render starts with them: without files known to
  // be missing, raw LaTeX shown as written in those given, and each without
  // its parts known to be unreadable
  const begin = (withLatex: Iterable<string>) => {
    working.clear()
    problems.length = 0
    for (const [docPath, names] of missing) dropFiles(docPath, names)
    for (const docPath of withLatex) {
      const draft = working.get(docPath) ?? drafts.get(docPath)
      if (!draft) continue
      const shown = shieldLatex(draft)
      working.set(docPath, shown)
      vfs_add_file(docPath, shown.text)
    }
    shieldKnown(unread)
  }
  // Whether a bibliography or citation style Quarto says it can't find or
  // read was dealt with: copied to where it looks, or else left out
  const recoverFile = (error: string) => {
    const found =
      /(?:Bibliography|CSL style) file '([^']+)' (not found)/.exec(error) ??
      /Failed to parse (?:bibliography|CSL style) '([^']+)': ([^\n]*)/.exec(
        error,
      )
    if (!found) return false
    const dir = getDir(path)
    const sought = getProjectPath("", found[1])
    // Where it is, if the document's folder was joined onto its path in
    // the project
    const there =
      dir && sought.startsWith(`${dir}/`) ? sought.slice(dir.length + 1) : null
    const text =
      there && found[2] === "not found" && !copies.has(there)
        ? readText(there)
        : null
    if (there && text !== null) {
      copies.set(there, sought)
      vfs_add_file(sought, text)
      return true
    }
    // By where it's sought and, if that's a copy, where it is
    const files = new Map([[sought, found[2]]])
    for (const [real, copy] of copies) {
      if (copy === sought) files.set(real, found[2])
    }
    if (!dropFiles(path, files)) return false
    if (!missing.has(path)) missing.set(path, new Map())
    for (const [file, why] of files) missing.get(path)!.set(file, why)
    return true
  }
  // Rendered, again each time a file it couldn't find is dealt with
  const run = async () => {
    let result = JSON.parse(await render_qmd(path))
    for (let n = 0; !result.success && n < MAX_ROUNDS; n++) {
      if (!recoverFile(String(result.error ?? ""))) break
      result = JSON.parse(await render_qmd(path))
    }
    return result
  }
  // Documents the render touched, to put back as they were
  const touched = new Set<string>()
  try {
    begin(latexShown)
    for (const docPath of working.keys()) touched.add(docPath)
    let result = await run()
    // Raw LaTeX is most of what Quarto 2 can't read, and it says so a few
    // places at a time, so all of it goes first
    const withLatex =
      !result.success && lenient
        ? [...drafts].flatMap(([docPath, draft]) =>
            !latexShown.has(docPath) && shieldLatex(draft).text !== draft.text
              ? [docPath]
              : [],
          )
        : []
    // With what the last try left out, so this one carries on from it
    const carried = !result.success && lenient && tried.size > 0
    if (withLatex.length || carried) {
      begin([...latexShown, ...withLatex])
      shieldKnown(tried)
      result = await run()
    }
    // What's newly left out, kept if leaving it out works, or else for
    // the next try
    const found: [string, string, string][] = []
    for (let round = 0; !result.success && lenient; round++) {
      // Only where it failed, since a warning doesn't stop a render
      const failed = getRenderProblems(
        String(result.error ?? "").replace(ANSI, ""),
      )
        .filter((p) => !p.warning)
        .map((p) => ({ ...p, path: getFilePath(p.path) }))
      let changed = false
      for (const docPath of new Set(failed.map((p) => p.path))) {
        const here = failed.filter((p) => p.path === docPath)
        const getMessage = (first: number, last: number) =>
          here.find((p) => p.line >= first && p.line <= last)?.message
        const current = working.get(docPath) ?? drafts.get(docPath)
        const reasons = new Map<string, string>()
        const shielded = shield(
          docPath,
          (block) => {
            const message = getMessage(block.first, block.last)
            if (message) reasons.set(block.text, message)
            return Boolean(message)
          },
          (text) => reasons.get(text) ?? "",
        )
        for (const part of shielded) {
          found.push([docPath, part.text, reasons.get(part.text) ?? ""])
        }
        changed ||= Boolean(current && shielded.length)
      }
      if (!changed || round === MAX_ROUNDS) break
      result = await run()
    }
    const keep = (parts: Map<string, Map<string, string>>) => {
      for (const [docPath, text, message] of found) {
        if (!parts.has(docPath)) parts.set(docPath, new Map())
        parts.get(docPath)!.set(text, message)
      }
    }
    if (!result.success) {
      keep(tried)
      const error = String(result.error ?? "Render failed").replace(ANSI, "")
      // Where it failed, in the source, not in what Quarto was given
      const failed = getRenderProblems(error).map((p) => {
        const docPath = getFilePath(p.path)
        const draft = working.get(docPath) ?? drafts.get(docPath)
        return { ...p, path: docPath, line: draft?.lines[p.line - 1] ?? p.line }
      })
      return { error, problems: failed }
    }
    for (const docPath of withLatex) latexShown.add(docPath)
    // With what was carried, if this was rendered without it
    if (carried) {
      for (const [docPath, known] of tried) {
        for (const [text, message] of known) {
          found.push([docPath, text, message])
        }
      }
    }
    keep(unread)
    tried.clear()
    return { html: inline(result.html as string, path), problems }
  } finally {
    // As they were, for the next render to start from
    for (const docPath of [...touched, ...working.keys()]) {
      const draft = drafts.get(docPath)
      if (draft) vfs_add_file(docPath, draft.text)
    }
  }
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
    tryEach(msg.remove ?? [], (path) => {
      drafts.delete(path)
      vfs_remove_file(path)
    })
    // Documents last, since one can embed outputs from a notebook
    const isDoc = (path: string) => /\.(qmd|md|markdown)$/.test(path)
    const entries = Object.entries(msg.files)
    tryEach(entries, ([path, content]) => {
      if (isDoc(path)) return
      // One that wasn't there may be now, and with it, e.g., an extension,
      // what couldn't be read may be, which the next render finds out
      relearn ||= unread.size > 0 || latexShown.size > 0
      missing.clear()
      unread.clear()
      latexShown.clear()
      tried.clear()
      if (typeof content === "string") {
        vfs_add_file(path, content)
        const copy = copies.get(path)
        if (copy) vfs_add_file(copy, content)
      } else {
        vfs_add_binary_file(path, content)
      }
    })
    tryEach(entries, ([path, content]) => {
      if (isDoc(path) && typeof content === "string") {
        const draft = prepare(content, path)
        drafts.set(path, draft)
        vfs_add_file(path, draft.text)
      }
    })
    return
  }
  try {
    // Lenient after other files came, to leave out again at once what
    // still can't be read, rather than fail until asked to
    const lenient = Boolean(msg.lenient) || relearn
    relearn = false
    const { html, error, problems } = await renderDraft(msg.path, lenient)
    if (html !== undefined) {
      self.postMessage({ type: "rendered", id: msg.id, html, problems })
    } else {
      self.postMessage({ type: "failed", id: msg.id, error, problems })
    }
  } catch (e) {
    self.postMessage({ type: "failed", id: msg.id, error: String(e) })
  }
}

start().then(
  () => self.postMessage({ type: "ready" }),
  (e) => self.postMessage({ type: "failed", id: -1, error: String(e) }),
)
