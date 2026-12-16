/**
 * What the hub's document editor needs from each kind of document it edits,
 * e.g., Quarto or MyST: how to preview it, what Calkit shows in it and where
 * that came from, and its comment threads.
 */
import type { PanelComment } from "../components/Common/CommentsPanel"
import type { DocumentPreview } from "./documentPreview"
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

// How a kind of document writes Calkit's components
export interface ComponentSyntax {
  // Those a file shows, in order
  find(text: string): ComponentRef[]
  // Source showing one, as a block or, for a value, inline
  figure(path: string, label: string, caption: string): string
  table(path: string, label: string, caption: string): string
  value(path: string, key: string, format: string): string
  // What a file needs before it can show a block component, e.g., Quarto's
  // filter listed in its front matter, given the project's other text
  // files, or null if nothing
  getSetupChange?(
    text: string,
    others: Map<string, string>,
  ): { from: number; insert: string } | null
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

// Shortcode or role arguments, split on spaces outside quotes
export function splitArgs(args: string): string[] {
  return [...args.matchAll(/"([^"]*)"|'([^']*)'|(\S+)/g)].map(
    (m) => m[1] ?? m[2] ?? m[3],
  )
}

// A value's file and key from its arguments, given in order or by name
export function getValueArgs(args: string): { path: string; key?: string } {
  const named: Record<string, string> = {}
  const plain: string[] = []
  for (const a of splitArgs(args)) {
    const m = /^(\w+)=(.*)$/.exec(a)
    if (m) named[m[1]] = m[2].replace(/^["']|["']$/g, "")
    else plain.push(a)
  }
  return { path: named.src ?? plain[0] ?? "", key: named.key ?? plain[1] }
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
  ): Promise<DocumentComponents>
  comments: DocumentComments
  syntax: ComponentSyntax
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
): Promise<DocumentComponents> {
  await Promise.all(
    (body.files ?? [])
      .filter((path) => !fetched.has(path))
      .map(async (path) => {
        fetched.set(
          path,
          await fetchOne(ownerName, projectName, path, path, kinds).catch(
            () => null,
          ),
        )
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
  for (const path of body.files ?? []) {
    const file = fetched.get(path)
    if (file) files.push({ ...file, generated: true })
  }
  return {
    files,
    written,
    problems: body.problems ?? [],
    flagged: getFlagged(body.provenance),
  }
}

/**
 * Where text selected in a rendered document is in its source, as the start
 * and end of the `n`th match, or the last if there are fewer, e.g., to
 * comment on it. Rendered text loses line breaks and inline markup, so
 * words may be separated by whitespace or emphasis and code marks.
 */
export function findSelection(
  source: string,
  text: string,
  n: number,
): [number, number] | null {
  const words = text.split(/\s+/).filter(Boolean)
  if (!words.length) return null
  const quote = (w: string) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
  const re = new RegExp(words.map(quote).join("[\\s*_`~]+"), "g")
  const matches = [...source.matchAll(re)]
  if (!matches.length) return null
  const m = matches[Math.min(n, matches.length - 1)]
  return [m.index, m.index + m[0].length]
}
