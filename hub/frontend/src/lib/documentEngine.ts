/**
 * What the hub's document editor needs from each kind of document it edits,
 * e.g., Quarto or MyST: how to preview it, what Calkit shows in it and where
 * that came from, and its comment threads.
 */
import type { PanelComment } from "../components/Common/CommentsPanel"
import { type DocumentPreview, PREVIEW_DIR } from "./documentPreview"
import { type FileKinds, type ProjectFile, fetchOne } from "./latexProject"

// A figure, table, or value whose provenance says something's wrong
export interface FlaggedComponent {
  // A file as written, or a results file and key, e.g., results/m.json:x
  key: string
  state: string
  summary: string
}

export interface CommentEntry {
  author: string
  email: string | null
  date: string
  text: string
}

export interface CommentPlace {
  line: number
  highlight: string | null
  occ: number
}

export interface DocumentComments {
  // A file's threads as the comments panel shows them, the number still
  // open, and where each thread's text is, by its panel ID
  list(text: string): {
    comments: PanelComment[]
    open: number
    positions: Map<string, number>
  }
  // A new thread on what's selected, or the paragraph the cursor is in,
  // throwing if there's nowhere to put it
  add(text: string, from: number, to: number, entry: CommentEntry): string
  // Where that thread goes, for the hub to write it for someone asked only
  // to comment: the line it goes at or after, and the text it's about
  place(text: string, from: number, to: number): CommentPlace
  reply(text: string, id: string, entry: CommentEntry): string
  resolve(text: string, id: string, resolved: boolean): string
}

export interface DocumentComponents {
  // Project files the document reads
  files: ProjectFile[]
  // What Calkit writes for it, e.g., its extension, which replace any
  // copies committed to the project
  written: ProjectFile[]
  problems: string[]
  flagged: FlaggedComponent[]
  // Where each component is, relative to the document, by how the document
  // names it, e.g., a figure by the name calkit.yaml gives it
  urls: Record<string, string>
}

// A figure, table, file, or value a document shows, as written in it
export interface ComponentRef {
  kind: "figure" | "table" | "include" | "value"
  // Relative to the project; for a value, its results file or name
  path: string
  // A value's key, e.g., fit.slope
  key?: string
  // Where it's written in the source
  from: number
}

// An edit to a file, replacing `from` to `to`, or inserting at `from`
export interface SetupChange {
  path: string
  from: number
  to?: number
  insert: string
}

// How a kind of document writes Calkit's components
export interface ComponentSyntax {
  // Those a file shows, in order
  find(text: string): ComponentRef[]
  // Whether figures and tables take a label to refer to them by, which
  // plain Markdown has no way to
  labeled?: boolean
  // Source showing one, as a block or, for a value, inline
  figure(path: string, label: string, caption: string): string
  table(path: string, label: string, caption: string): string
  value(path: string, key: string, format: string): string
  // What the project needs before a component can go in `activePath`,
  // e.g., Quarto's filter listed in the front matter of `docPath`, given
  // the editor's text files by path: an edit, why none can be made, or
  // null if nothing
  getSetupChange?(
    activePath: string,
    docPath: string,
    texts: Map<string, string>,
  ): SetupChange | { problem: string } | null
}

// Words of a file name as an ID, e.g., fig-fit-results for fit_results.png
export function getLabel(prefix: string, path: string): string {
  const stem = (path.split("/").pop() ?? path).replace(/\.[^.]*$/, "")
  const words = stem.toLowerCase().replace(/[^a-z0-9]+/g, "-")
  return `${prefix}-${words.replace(/^-+|-+$/g, "") || "1"}`
}

// The values in a results file's data by dotted key, e.g., fit.slope,
// leaving out what's not a number, string, or bool
export function flattenValues(
  data: unknown,
  prefix = "",
): [string, string | number | boolean][] {
  if (data === null || typeof data !== "object") {
    return prefix && ["string", "number", "boolean"].includes(typeof data)
      ? [[prefix, data as string | number | boolean]]
      : []
  }
  if (Array.isArray(data)) return []
  return Object.entries(data).flatMap(([k, v]) =>
    flattenValues(v, prefix ? `${prefix}.${k}` : k),
  )
}

// A value's file and key from its shortcode or role arguments, given in
// order or by name, as `_ckvalue_args` in calkit/markdown.py reads them
export function getValueArgs(args: string): { path: string; key?: string } {
  const named: Record<string, string> = {}
  const plain: string[] = []
  const unquote = (v: string) => v.replace(/^(["'])([\s\S]*)\1$/, "$2")
  for (const m of args.matchAll(
    /([A-Za-z_][\w-]*)=("[^"]*"|'[^']*'|\S+)|("[^"]*"|'[^']*'|\S+)/g,
  )) {
    if (m[1]) named[m[1]] = unquote(m[2])
    else plain.push(unquote(m[3]))
  }
  return {
    path: named.name ?? named.path ?? named.src ?? plain[0] ?? "",
    key: named.key ?? plain[1],
  }
}

// An argument as `getValueArgs` and Calkit's parsers read it back: bare,
// or quoted, which can't hold its own quote
export function quoteValueArg(value: string): string {
  if (/^[^\s"'=`]+$/.test(value)) return value
  if (!value.includes('"')) return `"${value}"`
  if (!value.includes("'")) return `'${value}'`
  throw new Error(`Can't write ${value}, with both kinds of quote`)
}

// IDs for threads in the comments panel: a thread's own, or else one from
// what its first entry says, numbered if the same, so it stays the same
// when lines above it change
export function getThreadKeys(
  threads: { id: string | null; entry?: { author: string; text: string } }[],
): string[] {
  const seen = new Map<string, number>()
  return threads.map(({ id, entry }) => {
    if (id) return id
    const content = `${entry?.author ?? ""}\n${entry?.text ?? ""}`
    let hash = 5381
    for (let i = 0; i < content.length; i++) {
      hash = ((hash << 5) + hash + content.charCodeAt(i)) | 0
    }
    const base = `anon:${(hash >>> 0).toString(36)}`
    const n = seen.get(base) ?? 0
    seen.set(base, n + 1)
    return n ? `${base}:${n}` : base
  })
}

export interface DocumentEngine {
  // As people know it, e.g., "Quarto"
  name: string
  credit: { label: string; href: string }
  kinds: FileKinds
  // Extensions of what's edited here; the rest is only read
  editable: Set<string>
  // Whether a file is prose that comments can be on
  isProse(path: string): boolean
  // The file the preview shows while one is being edited
  getPreviewPath(activePath: string, docPath: string): string
  createPreview(): DocumentPreview
  // Whether its pages take the next draft in place, without reloading, as
  // a page that's only a picture of the document can, e.g., Typst's
  updatesInPlace?: boolean
  // How long typing pauses before the draft renders, for one that renders
  // faster or slower than most
  renderDelayMs?: number
  // What Calkit's extension or plugin needs to render a document, with
  // `sources` the editor's unsaved text and `fetched` files already read
  loadComponents(
    ownerName: string,
    projectName: string,
    docPath: string,
    sources: Record<string, string>,
    fetched: Map<string, ProjectFile | null>,
    // A branch, tag, or commit to read the project at, rather than its head
    ref?: string,
  ): Promise<DocumentComponents>
  comments: DocumentComments
  syntax: ComponentSyntax
  // A file's text with suggested changes written so it renders with them
  // tracked, i.e., what was put in and taken out shown as such, if it can
  // show that. Each change gives its lines in the text, from a line
  // numbered from 1, and the lines it replaced.
  markChanges?(
    text: string,
    changes: { newStart: number; oldLines: string[]; newLines: string[] }[],
  ): string
}

type ProvenanceNode = { value?: string; children?: ProvenanceNode[] }

function getText(nodes: ProvenanceNode[] | undefined): string {
  return (nodes ?? [])
    .map((n) => (n.value ?? "") + getText(n.children))
    .join("")
}

// What the hub found out of date, missing, or of unknown origin
export function getFlagged(provenance: unknown): FlaggedComponent[] {
  const out: FlaggedComponent[] = []
  const records = (provenance ?? {}) as Record<
    string,
    Record<
      string,
      { provenance?: { state?: string; summary?: ProvenanceNode[] } }
    >
  >
  for (const group of ["components", "values"]) {
    for (const [key, record] of Object.entries(records[group] ?? {})) {
      const state = record?.provenance?.state
      if (state && state !== "ok") {
        out.push({ key, state, summary: getText(record.provenance?.summary) })
      }
    }
  }
  return out
}

// Where the hub found each component, by how the document names it
export function getComponentUrls(provenance: unknown): Record<string, string> {
  const records = ((provenance ?? {}) as Record<string, unknown>).components
  const out: Record<string, string> = {}
  for (const [key, record] of Object.entries(records ?? {})) {
    const url = (record as { url?: unknown } | null)?.url
    if (typeof url === "string") out[key] = url
  }
  return out
}

/**
 * The files rendering needs, from what the hub said: what Calkit writes for
 * it, by project path, its record of where things came from, and the
 * project files to fetch, reusing those in `fetched`.
 */
export async function collectComponents(
  ownerName: string,
  projectName: string,
  kinds: FileKinds,
  body: {
    written: Record<string, string>
    files?: string[]
    provenance_path?: string | null
    provenance?: Record<string, unknown> | null
    problems?: string[]
  },
  fetched: Map<string, ProjectFile | null>,
  ref?: string,
): Promise<DocumentComponents> {
  // Never a project file where the preview keeps what the hub wrote, e.g.,
  // MyST's plugin, which would run
  const paths = (body.files ?? []).filter((p) => !p.startsWith(PREVIEW_DIR))
  await Promise.all(
    paths
      .filter((path) => !fetched.has(path))
      .map(async (path) => {
        // A failed read is tried again next time rather than kept
        const file = await fetchOne(
          ownerName,
          projectName,
          path,
          path,
          kinds,
          ref,
        ).catch(() => null)
        if (file) fetched.set(path, file)
      }),
  )
  const written: ProjectFile[] = Object.entries(body.written).map(
    ([path, text]) => ({ path, kind: "text", text, generated: true }),
  )
  if (body.provenance_path && body.provenance) {
    written.push({
      path: body.provenance_path,
      kind: "text",
      text: JSON.stringify(body.provenance),
      generated: true,
    })
  }
  const files: ProjectFile[] = []
  for (const path of paths) {
    const file = fetched.get(path)
    if (file) files.push({ ...file, generated: true })
  }
  return {
    files,
    written,
    problems: body.problems ?? [],
    flagged: getFlagged(body.provenance),
    urls: getComponentUrls(body.provenance),
  }
}

// Rendered punctuation, and what it may be in the source
const PUNCTUATION: Record<string, string> = {
  "'": "['‘’]",
  "‘": "['‘’]",
  "’": "['‘’]",
  '"': '["“”]',
  "“": '["“”]',
  "”": '["“”]',
  "–": "(?:–|--)",
  "—": "(?:—|---)",
  "…": "(?:…|\\.\\.\\.)",
}
// What the source can have between rendered words that doesn't show:
// whitespace, emphasis and code marks, escapes, links' brackets and
// targets, and attributes
const HIDDEN =
  "(?:[\\s*_`~^\\\\\\[]|\\]\\([^)\\n]*\\)|\\]\\[[^\\]\\n]*\\]|\\]|\\{[^{}\\n]*\\})"

// Where a render failed, as its error says
export interface RenderProblem {
  path: string
  // From 1, as errors count them
  line: number
  column: number
  message: string
}

/**
 * The places a render's error points to, e.g., to underline them in the
 * source, from reports like Quarto's, which say what went wrong, then the
 * file, line, and column in a box drawn around the line, then why. An error
 * that names no place gives none.
 */
export function getRenderProblems(error: string): RenderProblem[] {
  const out: RenderProblem[] = []
  let title = ""
  // Whether the last place found still lacks its reason
  let open = false
  // biome-ignore lint/suspicious/noControlCharactersInRegex: terminal colors
  for (const line of error.replace(/\x1b\[[0-9;]*m/g, "").split("\n")) {
    const headed = /^\s*(?:error|warning)(?:\[[^\]]*\])?:\s*(.+)$/i.exec(line)
    const placed = /[╭┌]─+\[\s*(.+?):(\d+):(\d+)\s*\]/.exec(line)
    const reason = /[╰└]─+\s*(.+)$/.exec(line)
    if (headed) {
      title = headed[1].trim()
      open = false
    } else if (placed) {
      out.push({
        path: placed[1],
        line: Number(placed[2]),
        column: Number(placed[3]),
        message: title || "Error",
      })
      open = true
    } else if (reason && open) {
      out[out.length - 1].message += `: ${reason[1].trim()}`
      open = false
    }
  }
  return out
}

/**
 * Where text selected in a rendered document is in its source, as the start
 * and end of the `n`th match, e.g., to comment on it, or null if there's no
 * such match or it's in front matter, e.g., a title. Rendered text loses
 * line breaks and inline markup, and has smart punctuation, so words may be
 * separated by whitespace, emphasis, or links' targets, and quotes and
 * dashes may be written plainly.
 */
export function findSelection(
  source: string,
  text: string,
  n: number,
): [number, number] | null {
  // Runs of letters and digits, and each other character, saying whether
  // whitespace came before it
  const tokens = [...text.matchAll(/(\s*)([\p{L}\p{N}]+|\S)/gu)]
  if (!tokens.length) return null
  const quote = (t: string) =>
    PUNCTUATION[t] ?? t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
  const pattern = tokens
    .map((m, i) =>
      i === 0 ? quote(m[2]) : `${HIDDEN}${m[1] ? "+" : "*"}${quote(m[2])}`,
    )
    .join("")
  const matches = [...source.matchAll(new RegExp(pattern, "gu"))]
  const m = matches[n]
  if (!m) return null
  // Front matter, e.g., a title, can't hold a comment
  const fm = /^---\r?\n[\s\S]*?\n(?:---|\.\.\.)[ \t]*(?:\r?\n|$)/.exec(source)
  if (fm && m.index < fm[0].length) return null
  return [m.index, m.index + m[0].length]
}
