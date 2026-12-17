/**
 * The hub's document editor for Quarto: a preview by Quarto 2's WebAssembly
 * build, Calkit's extension and where its components came from, which the
 * hub works out, and comment threads as Quarto 2's editorial marks.
 */
import { dump as yamlDump, load as yamlLoad } from "js-yaml"

import { ProjectsService, type Publication } from "../client"
import {
  type ComponentRef,
  type DocumentEngine,
  type SetupChange,
  collectComponents,
  getThreadKeys,
  getValueArgs,
  quoteValueArg,
} from "./documentEngine"
import { DocumentPreview } from "./documentPreview"
import { type FileKinds, ext } from "./latexProject"
import {
  type QmdThread,
  addComment,
  editComment,
  findHighlightable,
  newCommentId,
  parseComments,
} from "./quartoComments"

const QUARTO_KINDS: FileKinds = {
  text: new Set([
    "qmd",
    "md",
    "markdown",
    "yml",
    "yaml",
    "bib",
    "csl",
    "lua",
    "json",
    "csv",
    "tsv",
    "toml",
    "css",
    "scss",
    "js",
    "txt",
    "tex",
    // Read for the outputs a document embeds from them, or from the page
    // one was rendered to
    "ipynb",
    "html",
  ]),
  binary: new Set(["png", "jpg", "jpeg", "gif", "svg", "webp", "pdf"]),
}

/**
 * The Quarto document a publication is rendered from, if it is one: a
 * `quarto` stage's target, relative to its wdir, when that's a `.qmd`.
 */
export function getQuartoSourcePath(publication: Publication): string | null {
  const stage = publication.calkit_stage as
    | { kind?: string; target_path?: string; wdir?: string }
    | null
    | undefined
  if (stage?.kind !== "quarto" || !stage.target_path) return null
  if (ext(stage.target_path) !== "qmd") return null
  const wdir = stage.wdir?.replace(/\/+$/, "")
  return wdir && wdir !== "."
    ? `${wdir}/${stage.target_path}`
    : stage.target_path
}

const getKeys = (threads: QmdThread[]) =>
  getThreadKeys(threads.map((t) => ({ id: t.id, entry: t.entries[0] })))

function changeThread(
  text: string,
  key: string,
  change: (t: QmdThread) => QmdThread,
): string {
  const threads = parseComments(text)
  const thread = threads[getKeys(threads).indexOf(key)]
  if (!thread) throw new Error("Comment not found; it may have changed")
  return editComment(text, thread, change)
}

// Calkit's divs and value shortcodes, outside code blocks
export function findQuartoComponents(text: string): ComponentRef[] {
  const out: ComponentRef[] = []
  let fence: string | null = null
  let offset = 0
  for (const line of text.split("\n")) {
    const f = /^\s*(`{3,}|~{3,})/.exec(line)
    if (f) {
      if (fence === null) fence = f[1]
      else if (line.trim().startsWith(fence)) fence = null
    } else if (fence === null) {
      const div = /^\s*:::+\s*\{([^}]*)\}/.exec(line)
      const cls = div && /(?:^|\s)\.ck(figure|table|include)\b/.exec(div[1])
      if (div && cls) {
        const src = /\bsrc=(?:"([^"]*)"|'([^']*)'|(\S+))/.exec(div[1])
        out.push({
          kind: cls[1] as ComponentRef["kind"],
          path: src ? src[1] ?? src[2] ?? src[3] : "",
          from: offset,
        })
      }
      for (const m of line.matchAll(/\{\{<\s*ckvalue\s+(.*?)\s*>\}\}/g)) {
        out.push({
          kind: "value",
          ...getValueArgs(m[1]),
          from: offset + (m.index ?? 0),
        })
      }
    }
    offset += line.length + 1
  }
  return out
}

// Calkit's filter as front matter lists it, as `FILTER_CONFIG` in
// calkit/quarto.py has it, to run before Quarto numbers figures
const FILTER = { at: "pre-ast", path: "calkit" }

// Whether YAML lists Calkit's filter at its top level
function listsFilter(yaml: string): boolean {
  let doc: unknown
  try {
    doc = yamlLoad(yaml)
  } catch {
    return /^\s*(-\s*)?path:\s*calkit\s*$/m.test(yaml)
  }
  const filters = (doc as { filters?: unknown } | null)?.filters
  return (
    Array.isArray(filters) &&
    filters.some(
      (f) =>
        f === "calkit" ||
        (typeof f === "object" &&
          f &&
          (f as { path?: unknown }).path === "calkit"),
    )
  )
}

// Calkit's filter added to the document's front matter, which its
// includes share, unless it or a Quarto project or metadata file lists it
// already: an item in a block list, or else the whole `filters` entry
// written again
export function getQuartoSetupChange(
  _activePath: string,
  docPath: string,
  texts: Map<string, string>,
): SetupChange | { problem: string } | null {
  for (const [path, other] of texts) {
    if (/(^|\/)(_quarto|_metadata)\.ya?ml$/.test(path) && listsFilter(other)) {
      return null
    }
  }
  const text = texts.get(docPath) ?? ""
  const item = (indent: string) =>
    `${indent}- at: ${FILTER.at}\n${indent}  path: ${FILTER.path}\n`
  const fm = /^---\r?\n([\s\S]*?\n)?---[ \t]*(\r?\n|$)/.exec(text)
  if (!fm) {
    return {
      path: docPath,
      from: 0,
      insert: `---\nfilters:\n${item("  ")}---\n\n`,
    }
  }
  const body = fm[1] ?? ""
  const start = text.indexOf("\n") + 1
  if (listsFilter(body)) return null
  const key = /^filters[ \t]*:([^\n]*)\n/m.exec(body)
  if (!key) {
    return { path: docPath, from: start, insert: `filters:\n${item("  ")}` }
  }
  const from = start + key.index
  const after = from + key[0].length
  const rest = text.slice(after)
  // A block list, or nothing yet, takes the item first
  if (!key[1].trim() || key[1].trim().startsWith("#")) {
    const next = /^([ \t]*)-[ \t]/.exec(rest)
    return { path: docPath, from: after, insert: item(next ? next[1] : "  ") }
  }
  // Anything else, e.g., [a.lua], written again as a block list
  let filters: unknown
  try {
    filters = (yamlLoad(body) as { filters?: unknown }).filters
  } catch {
    return { problem: `${docPath}'s front matter isn't valid YAML` }
  }
  // Through the lines that continue it, e.g., a flow list's
  let to = after
  for (const line of rest.split("\n")) {
    if (!/^[ \t]+\S/.test(line)) break
    to += line.length + 1
  }
  const list = [FILTER, ...(Array.isArray(filters) ? filters : [filters])]
  return { path: docPath, from, to, insert: yamlDump({ filters: list }) }
}

// Whether text opens as much inline markup as it closes, e.g., not
// `is *very`, so marks around it can't split emphasis, quotes, or sub- and
// superscripts
export function isBalanced(text: string): boolean {
  const counts = [
    /\*/g,
    /(?<![\p{L}\p{N}])_|_(?![\p{L}\p{N}])/gu,
    /~/g,
    /\^/g,
    /"/g,
  ].map((re) => (text.replace(/\\./g, "").match(re) ?? []).length)
  return counts.every((n) => n % 2 === 0)
}

// A shortcode argument, quoted if it has to be
const arg = quoteValueArg

export const quartoEngine: DocumentEngine = {
  name: "Quarto",
  credit: {
    label: "Preview by Quarto 2",
    href: "https://github.com/quarto-dev/q2",
  },
  kinds: QUARTO_KINDS,
  editable: new Set([
    "qmd",
    "md",
    "markdown",
    "yml",
    "yaml",
    "bib",
    "csl",
    "css",
    "scss",
  ]),
  isProse: (path) => /\.(qmd|md|markdown)$/.test(path),
  // A document includes the rest, so it's always what's shown
  getPreviewPath: (_activePath, docPath) => docPath,
  createPreview: () =>
    new DocumentPreview(
      () =>
        new Worker(new URL("./quartoPreview.worker.ts", import.meta.url), {
          type: "module",
        }),
    ),
  async loadComponents(ownerName, projectName, docPath, sources, fetched, ref) {
    const body = await ProjectsService.postProjectQuartoComponents({
      owner_name: ownerName,
      project_name: projectName,
      ref,
      quartoComponentsRequest: { path: docPath, sources },
    }).then((response) => response.data)
    return collectComponents(
      ownerName,
      projectName,
      QUARTO_KINDS,
      { ...body, written: body.extension ?? {} },
      fetched,
      ref,
    )
  },
  comments: {
    list(text) {
      const threads = parseComments(text)
      const keys = getKeys(threads)
      const lineStarts = [0]
      for (let i = 0; i < text.length; i++) {
        if (text[i] === "\n") lineStarts.push(i + 1)
      }
      return {
        comments: threads.flatMap((t, k) =>
          t.entries.map((e, i) => ({
            id: i ? `${keys[k]}#${i}` : keys[k],
            parentId: i ? keys[k] : null,
            authorName: e.author,
            comment: e.text,
            created: e.date,
            resolved: t.resolved ? "resolved" : null,
            externalUrl: null,
            hasHighlight: !i,
            highlightText: i ? null : t.highlight,
          })),
        ),
        open: threads.filter((t) => !t.resolved).length,
        positions: new Map(
          threads.map((t, k) => [keys[k], lineStarts[t.line - 1] + t.start]),
        ),
      }
    },
    // On what's selected if it's plain text on one line, else at the end of
    // the paragraph the cursor is in
    add(text, from, to, entry) {
      const lineStart = text.lastIndexOf("\n", from - 1) + 1
      const lineEnd = text.indexOf("\n", from)
      const line = text.slice(0, from).split("\n").length
      const selected = text.slice(from, to).trim()
      const src = text.slice(lineStart, lineEnd === -1 ? undefined : lineEnd)
      const at = from + text.slice(from, to).indexOf(selected) - lineStart
      // Highlighted only where one can go, e.g., not in code or a link's
      // target, or across emphasis, which it would split, counting the
      // times before it that the schema would
      const places =
        selected &&
        !/[\n[\]]/.test(selected) &&
        !selected.endsWith("\\") &&
        isBalanced(selected) &&
        (lineEnd === -1 || to <= lineEnd)
          ? findHighlightable(src, selected)
          : []
      const highlight = places.includes(at) ? selected : null
      const occ = highlight ? places.filter((p) => p < at).length : 0
      return addComment(
        text,
        line,
        {
          entries: [{ ...entry, attrs: [] }],
          highlight,
          resolved: false,
          id: newCommentId(),
          attrs: [],
        },
        occ,
      ).text
    },
    // Quarto's are marks in the text, so one on the whole document goes on
    // its first paragraph, after any front matter
    addToDocument(text, entry) {
      const lines = text.split("\n")
      const end =
        lines[0]?.trimEnd() === "---"
          ? lines.findIndex((l, i) => i > 0 && l.trimEnd() === "---")
          : -1
      return addComment(
        text,
        end + 2,
        {
          entries: [{ ...entry, attrs: [] }],
          highlight: null,
          resolved: false,
          id: newCommentId(),
          attrs: [],
        },
        0,
      ).text
    },
    reply: (text, key, entry) =>
      changeThread(text, key, (t) => ({
        ...t,
        entries: [...t.entries, { ...entry, attrs: [] }],
      })),
    resolve: (text, key, resolved) =>
      changeThread(text, key, (t) => ({ ...t, resolved })),
  },
  syntax: {
    find: findQuartoComponents,
    getSetupChange: getQuartoSetupChange,
    figure: (path, label, caption) =>
      `::: {#${label} .ckfigure src=${JSON.stringify(path)}}\n${caption}\n:::`,
    table: (path, label, caption) =>
      `::: {#${label} .cktable src=${JSON.stringify(path)}}\n${caption}\n:::`,
    value: (path, key, format) =>
      `{{< ckvalue ${[path, key, format].filter(Boolean).map(arg).join(" ")} >}}`,
  },
}
