/**
 * Loads what a Quarto document needs to preview in the browser: the project
 * files beside it and in its stage's deps, and what Calkit's extension reads
 * for its values and components, which the hub works out.
 */
import { ProjectsService, type Publication } from "../client"
import {
  type FileKinds,
  type ProjectFile,
  ext,
  fetchOne,
  loadLatexProject,
} from "./latexProject"

export const QUARTO_KINDS: FileKinds = {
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
  ]),
  binary: new Set(["png", "jpg", "jpeg", "gif", "svg", "webp", "pdf"]),
}

// What coauthors edit here; the rest, e.g., results files, is only read
export const EDITABLE_EXT = new Set([
  "qmd",
  "md",
  "markdown",
  "yml",
  "yaml",
  "bib",
  "csl",
  "css",
  "scss",
])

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

export function loadQuartoProject(
  ownerName: string,
  projectName: string,
  docPath: string,
  deps?: string[] | null,
  opts?: { fresh?: boolean },
): Promise<ProjectFile[]> {
  return loadLatexProject(ownerName, projectName, docPath, deps, {
    ...opts,
    kinds: QUARTO_KINDS,
  })
}

// A figure, table, or value whose provenance says something's wrong
export interface FlaggedComponent {
  // A file as written, or a results file and key, e.g., results/m.json:x
  key: string
  state: string
  summary: string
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
 * What Calkit's extension needs to render the document at `docPath`: the
 * extension itself, where its components and values came from, and the
 * files they read, fetched like any other project file. `sources` is the
 * editor's text, which may not be committed. Files already fetched are
 * reused from `fetched`, by project path.
 */
export async function loadQuartoComponents(
  ownerName: string,
  projectName: string,
  docPath: string,
  sources: Record<string, string>,
  fetched: Map<string, ProjectFile | null>,
): Promise<{
  files: ProjectFile[]
  problems: string[]
  flagged: FlaggedComponent[]
}> {
  const body = await ProjectsService.postProjectQuartoComponents({
    owner_name: ownerName,
    project_name: projectName,
    quartoComponentsRequest: { path: docPath, sources },
  }).then((response) => response.data)
  await Promise.all(
    (body.files ?? [])
      .filter((path) => !fetched.has(path))
      .map(async (path) => {
        fetched.set(
          path,
          await fetchOne(
            ownerName,
            projectName,
            path,
            path,
            QUARTO_KINDS,
          ).catch(() => null),
        )
      }),
  )
  const files: ProjectFile[] = Object.entries(body.extension ?? {}).map(
    ([path, text]) => ({ path, kind: "text", text, generated: true }),
  )
  if (body.provenance_path && body.provenance) {
    files.push({
      path: body.provenance_path,
      kind: "text",
      text: JSON.stringify(body.provenance),
      generated: true,
    })
  }
  for (const path of body.files ?? []) {
    const file = fetched.get(path)
    if (file) files.push({ ...file, generated: true })
  }
  return {
    files,
    problems: body.problems ?? [],
    flagged: getFlagged(body.provenance),
  }
}
