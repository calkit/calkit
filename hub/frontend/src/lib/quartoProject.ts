/**
 * The hub's document editor for Quarto: a preview by Quarto 2's WebAssembly
 * build, Calkit's extension and where its components came from, which the
 * hub works out, and comment threads as Quarto 2's editorial marks.
 */
import { ProjectsService, type Publication } from "../client"
import {
  type ComponentRef,
  type DocumentEngine,
  collectComponents,
  getValueArgs,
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

const threadKey = (t: QmdThread) => t.id ?? `line:${t.line}:${t.start}`

function changeThread(
  text: string,
  key: string,
  change: (t: QmdThread) => QmdThread,
): string {
  const thread = parseComments(text).find((t) => threadKey(t) === key)
  return thread ? editComment(text, thread, change) : text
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
const FILTER_ITEM = "  - at: pre-ast\n    path: calkit\n"

// Adding Calkit's filter to the front matter, unless it or a Quarto
// project or metadata file lists it already
export function getQuartoSetupChange(
  text: string,
  others: Map<string, string>,
): { from: number; insert: string } | null {
  const lists = (yaml: string) => /^\s*(-\s*)?path:\s*calkit\s*$/m.test(yaml)
  for (const [path, other] of others) {
    if (/(^|\/)(_quarto|_metadata)\.ya?ml$/.test(path) && lists(other)) {
      return null
    }
  }
  const fm = /^---\n([\s\S]*?\n)?---\s*(\n|$)/.exec(text)
  if (!fm) return { from: 0, insert: `---\nfilters:\n${FILTER_ITEM}---\n\n` }
  const body = fm[1] ?? ""
  if (lists(body)) return null
  const filters = /^filters:[ \t]*\n/m.exec(body)
  return filters
    ? { from: 4 + filters.index + filters[0].length, insert: FILTER_ITEM }
    : { from: 4, insert: `filters:\n${FILTER_ITEM}` }
}

// A shortcode argument, quoted if it has to be
const arg = (s: string) => (/^[^\s"'=]+$/.test(s) ? s : JSON.stringify(s))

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
  async loadComponents(ownerName, projectName, docPath, sources, fetched) {
    const body = await ProjectsService.postProjectQuartoComponents({
      owner_name: ownerName,
      project_name: projectName,
      quartoComponentsRequest: { path: docPath, sources },
    }).then((response) => response.data)
    return collectComponents(
      ownerName,
      projectName,
      QUARTO_KINDS,
      { ...body, written: body.extension ?? {} },
      fetched,
    )
  },
  comments: {
    list(text) {
      const threads = parseComments(text)
      const lineStarts = [0]
      for (let i = 0; i < text.length; i++) {
        if (text[i] === "\n") lineStarts.push(i + 1)
      }
      return {
        comments: threads.flatMap((t) =>
          t.entries.map((e, i) => ({
            id: i ? `${threadKey(t)}#${i}` : threadKey(t),
            parentId: i ? threadKey(t) : null,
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
          threads.map((t) => [threadKey(t), lineStarts[t.line - 1] + t.start]),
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
      // target, counting the times before it that the schema would
      const places =
        selected &&
        !/[\n[\]]/.test(selected) &&
        !selected.endsWith("\\") &&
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
