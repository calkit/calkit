/**
 * The project's documents in one shape, whether declared as documents,
 * publications, or presentations, with what drafts, edits, and shows each,
 * for the Documents page and the Publications and Presentations views of it.
 */
import type {
  Presentation,
  Document as ProjectDocument,
  Publication,
} from "../client"
import type { DocumentEngine } from "./documentEngine"
import { getLatexSourcePath } from "./latexProject"
import { markdownEngine } from "./markdownProject"
import { getMystSourcePath, mystEngine } from "./mystProject"
import { getQuartoSourcePath, quartoEngine } from "./quartoProject"
import { getTypstSourcePath, typstEngine } from "./typstProject"

export type DocCategory = "publication" | "presentation"

// Typed against the client, so a kind added on the backend fails to compile
// until it has a label here
export const PUBLICATION_KINDS: Record<
  NonNullable<Publication["kind"]>,
  string
> = {
  "journal-article": "Journal article",
  "conference-paper": "Conference paper",
  proposal: "Proposal",
  report: "Report",
  blog: "Blog",
  book: "Book",
  thesis: "Thesis",
  "phd-thesis": "PhD thesis",
}

export const PRESENTATION_KINDS: Record<
  NonNullable<Presentation["kind"]>,
  string
> = {
  slides: "Slides",
  poster: "Poster",
}

// What the pipeline built from a document, which is what viewing shows
export interface BuiltOutput {
  format: "pdf" | "html" | "image" | "pptx"
  // A data URI or a URL
  src: string
}

export interface ListedDoc {
  // As declared, which is how it's addressed, e.g., in a link
  path: string
  title: string
  description?: string | null
  category: DocCategory | null
  kind?: string | null
  // What it's written in, which the hub drafts from and edits, if known
  sourcePath: string | null
  stage?: string | null
  stageKind?: string | null
  // Whether what was built no longer matches its source
  stale: boolean
  built: BuiltOutput | null
  // For a folder of documents, the ones in it
  files?: string[] | null
  // Found in the repo rather than declared
  detected?: boolean
  // The Google Docs document it's synced with
  googleDocUrl?: string | null
  publication?: Publication
  presentation?: Presentation
}

export type EditorKind = "latex" | "quarto" | "typst" | "myst"

// The editor a document opens in, from its extension. Markdown previews
// with MyST, which renders plain Markdown too.
export function getEditorKind(path: string): EditorKind | null {
  if (/\.tex$/i.test(path)) return "latex"
  if (/\.qmd$/i.test(path)) return "quarto"
  if (/\.typ$/i.test(path)) return "typst"
  if (/\.(md|markdown)$/i.test(path)) return "myst"
  return null
}

// What renders a document's source as a draft in the browser, if anything:
// Markdown with MyST only when a MyST stage builds it, else as it reads
export function getDraftEngine(
  path: string,
  stageKind?: string | null,
): DocumentEngine | null {
  const kind = getEditorKind(path)
  if (kind === "quarto") return quartoEngine
  if (kind === "typst") return typstEngine
  if (kind === "myst") return stageKind === "myst" ? mystEngine : markdownEngine
  return null
}

const FORMAT_NAMES: Record<string, string> = {
  tex: "LaTeX",
  qmd: "Quarto",
  typ: "Typst",
  md: "Markdown",
  markdown: "Markdown",
  pdf: "PDF",
  docx: "Word",
  pptx: "PowerPoint",
  html: "HTML",
}

// What a document is written in, from its extension
export function getFormatName(path: string): string {
  const name = path.split("/").pop() ?? ""
  if (!name.includes(".")) return "Folder"
  const ext = name.split(".").pop()?.toLowerCase() ?? ""
  return FORMAT_NAMES[ext] ?? ext.toUpperCase()
}

export function getKindName(doc: ListedDoc): string | null {
  if (!doc.category) return null
  const names: Record<string, string> =
    doc.category === "presentation" ? PRESENTATION_KINDS : PUBLICATION_KINDS
  return (
    (doc.kind && names[doc.kind]) ||
    (doc.category === "publication" ? "Publication" : "Presentation")
  )
}

// The source a publication or presentation is built from, or its own file
// when that's a source, e.g., a labeled document without a stage
export function getSourcePath(
  artifact: Publication | Presentation,
): string | null {
  if (artifact.source_path) return artifact.source_path
  if (getEditorKind(artifact.path)) return artifact.path
  // Presentations carry the same stage fields
  const pub = artifact as Publication
  return (
    getQuartoSourcePath(pub) ??
    getTypstSourcePath(pub) ??
    getMystSourcePath(pub) ??
    getLatexSourcePath(pub)
  )
}

// How a built file shows, from its extension, if it can
export function getBuiltFormat(path: string): BuiltOutput["format"] | null {
  const ext = path.split(".").pop()?.toLowerCase() ?? ""
  const formats: Record<string, BuiltOutput["format"]> = {
    pdf: "pdf",
    html: "html",
    htm: "html",
    png: "image",
    jpg: "image",
    jpeg: "image",
    svg: "image",
    pptx: "pptx",
    ppt: "pptx",
  }
  return formats[ext] ?? null
}

// What the pipeline built, if it's there to show
export function getBuiltOutput(
  artifact: Pick<Publication, "path" | "url" | "content">,
): BuiltOutput | null {
  const ext = artifact.path.split(".").pop()?.toLowerCase() ?? ""
  const format = getBuiltFormat(artifact.path)
  if (!format) return null
  if (artifact.url) return { format, src: String(artifact.url) }
  if (!artifact.content) return null
  const types: Record<BuiltOutput["format"], string> = {
    pdf: "application/pdf",
    html: "text/html",
    image: ext === "svg" ? "image/svg+xml" : `image/${ext}`,
    pptx: "application/vnd.openxmlformats-officedocument.presentationml.presentation",
  }
  return { format, src: `data:${types[format]};base64,${artifact.content}` }
}

function getStageKind(artifact: Publication | Presentation): string | null {
  const stage = artifact.calkit_stage as { kind?: unknown } | null | undefined
  return typeof stage?.kind === "string" ? stage.kind : null
}

// Every document the project declares or holds, labeled ones last
export function listDocuments(
  documents: ProjectDocument[],
  publications: Publication[],
  presentations: Presentation[],
): ListedDoc[] {
  return [
    ...documents.map(
      (d): ListedDoc => ({
        path: d.path,
        title: d.title,
        description: d.description,
        category: null,
        sourcePath: d.source_path ?? (getEditorKind(d.path) ? d.path : null),
        stage: d.stage,
        stageKind:
          d.stage_kind ??
          // Declared by what its stage builds, e.g., a LaTeX document's PDF
          (d.source_path && d.source_path !== d.path
            ? { tex: "latex", typ: "typst" }[
                d.source_path.split(".").pop()?.toLowerCase() ?? ""
              ] ?? null
            : null),
        stale: false,
        built: null,
        files: d.files,
        detected: d.detected,
        googleDocUrl: d.google_doc_url,
      }),
    ),
    ...publications.map(
      (p): ListedDoc => ({
        path: p.path,
        title: p.title,
        description: p.description,
        category: "publication",
        kind: p.kind,
        sourcePath: getSourcePath(p),
        stage: p.stage,
        stageKind: getStageKind(p),
        stale: p.stage_status?.status === "stale",
        built: getBuiltOutput(p),
        publication: p,
      }),
    ),
    ...presentations.map(
      (p): ListedDoc => ({
        path: p.path,
        title: p.title,
        description: p.description,
        category: "presentation",
        kind: p.kind,
        sourcePath: getSourcePath(p),
        stage: p.stage,
        stageKind: getStageKind(p),
        stale: p.stage_status?.status === "stale",
        built: getBuiltOutput(p),
        presentation: p,
      }),
    ),
  ]
}

// Whether a document matches every word searched for, in its title, path,
// description, type, or format
export function matchesQuery(doc: ListedDoc, query: string): boolean {
  const haystack = [
    doc.title,
    doc.path,
    doc.sourcePath ?? "",
    doc.description ?? "",
    getKindName(doc) ?? "",
    getFormatName(doc.sourcePath ?? doc.path),
  ]
    .join(" ")
    .toLowerCase()
  return query
    .toLowerCase()
    .split(/\s+/)
    .filter(Boolean)
    .every((word) => haystack.includes(word))
}

// Where a document's comments go: in its source when it has one the hub
// can write threads into, else on the hub
export function keepsCommentsInSource(doc: ListedDoc): boolean {
  return Boolean(doc.sourcePath && getEditorKind(doc.sourcePath))
}
