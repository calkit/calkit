// Load the files a publication needs to compile in the browser. Driven by the
// publication's pipeline-stage deps when available (the authoritative list,
// including figures outside the .tex's own directory and DVC-tracked outputs),
// plus a scan of the .tex's own directory. Files are seeded at their full repo
// paths so relative refs like \includegraphics{../figures/x.png} resolve.
import jsYaml from "js-yaml"

import {
  type GetProjectContentsResponse,
  ProjectsService,
  type Publication,
} from "../client"
import { decodeBase64Utf8 } from "./strings"

// Resolve the LaTeX source path for a publication. Prefer the Calkit pipeline
// stage definition: a latex stage's target_path is the file to edit, relative
// to the stage's wdir (which defaults to the project root). A publication
// built by a non-latex stage has no LaTeX source to edit. Publications
// without a stage definition fall back to the output-path heuristic,
// e.g., paper.pdf -> paper.tex, unless they're another format, e.g., .qmd.
export function getLatexSourcePath(publication: Publication): string | null {
  const stage = publication.calkit_stage as
    | { kind?: string; target_path?: string; wdir?: string }
    | null
    | undefined
  if (stage) {
    if (stage.kind !== "latex" || !stage.target_path) {
      return null
    }
    const wdir = stage.wdir?.replace(/\/+$/, "")
    return wdir && wdir !== "."
      ? `${wdir}/${stage.target_path}`
      : stage.target_path
  }
  if (!/\.(tex|pdf)$/i.test(publication.path ?? "")) return null
  return publication.path.replace(/\.[^/.]+$/, ".tex")
}

export const TEXT_EXT = new Set([
  "tex",
  "bib",
  "cls",
  "sty",
  "bst",
  "bbl",
  "ltx",
  "def",
  "clo",
  "cfg",
])
const IMG_EXT = new Set(["png", "jpg", "jpeg", "pdf", "eps", "gif"])

// Which files, by extension, a document's editor loads, and which of those
// are text
export interface FileKinds {
  text: Set<string>
  binary: Set<string>
}

const LATEX_KINDS: FileKinds = { text: TEXT_EXT, binary: IMG_EXT }
const SKIP_PREFIXES = [".calkit/", ".git/", ".dvc/"]
const MAX_FILES = 150
const MAX_DEPTH = 5
// How many files outside its folder a document's text can bring in
const MAX_NAMED_OUTSIDE = 30
// Text a renderer reads from outside a document's folder: bibliographies,
// citation styles, and what the document includes, not data or notebooks
const OUTSIDE_TEXT_EXT = new Set([
  "bib",
  "yml",
  "yaml",
  "csl",
  "bst",
  "qmd",
  "md",
  "markdown",
  "tex",
  "typ",
  "sty",
  "cls",
])

export interface ProjectFile {
  path: string
  kind: "text" | "binary"
  text?: string
  bytes?: Uint8Array
  // True when the pipeline writes this path (it was read from somewhere else),
  // so the editor must not offer to commit edits to it.
  generated?: boolean
}

// A path a map-paths stage produces, and where its content comes from. The
// destination of such a stage is written when the pipeline runs and is neither
// in Git nor in DVC storage (its DVC out is uncached), so reading it directly
// gets nothing — the source is the only place the content exists.
export interface MapPathsRule {
  src: string
  dest: string
  // Whether this maps a whole directory tree rather than a single file.
  isDir: boolean
}

export function ext(p: string): string {
  const i = p.lastIndexOf(".")
  return i < 0 ? "" : p.slice(i + 1).toLowerCase()
}

function relevant(name: string, kinds: FileKinds): boolean {
  const e = ext(name)
  return kinds.text.has(e) || kinds.binary.has(e)
}

function base64ToBytes(b64: string): Uint8Array {
  const bin = atob(b64)
  const out = new Uint8Array(bin.length)
  for (let i = 0; i < bin.length; i++) {
    out[i] = bin.charCodeAt(i)
  }
  return out
}

function trimSlashes(p: string): string {
  return p.replace(/^\/+|\/+$/g, "")
}

// Read every map-paths stage out of calkit.yaml as a destination -> source
// rule. Exported for unit testing.
export function parseMapPathsRules(calkitYaml: string): MapPathsRule[] {
  let doc: unknown
  try {
    doc = jsYaml.load(calkitYaml)
  } catch {
    return []
  }
  const stages = (doc as any)?.pipeline?.stages
  if (!stages || typeof stages !== "object") {
    return []
  }
  const rules: MapPathsRule[] = []
  for (const stage of Object.values(stages as Record<string, any>)) {
    if (stage?.kind !== "map-paths" || !Array.isArray(stage.paths)) {
      continue
    }
    for (const p of stage.paths) {
      const src = typeof p?.src === "string" ? trimSlashes(p.src) : ""
      const dest = typeof p?.dest === "string" ? trimSlashes(p.dest) : ""
      if (!src || !dest) {
        continue
      }
      if (p.kind === "file-to-file") {
        rules.push({ src, dest, isDir: false })
      } else if (p.kind === "file-to-dir") {
        // The copy keeps the source's filename inside the destination dir.
        rules.push({
          src,
          dest: `${dest}/${src.split("/").pop()}`,
          isDir: false,
        })
      } else {
        // dir-to-dir-merge and dir-to-dir-replace both mirror the tree.
        rules.push({ src, dest, isDir: true })
      }
    }
  }
  return rules
}

// Where to actually read a path whose content a map-paths stage produces, or
// null when nothing maps to it.
function mapToSource(path: string, rules: MapPathsRule[]): string | null {
  for (const rule of rules) {
    if (!rule.isDir) {
      if (path === rule.dest) {
        return rule.src
      }
    } else if (path === rule.dest) {
      return rule.src
    } else if (path.startsWith(`${rule.dest}/`)) {
      return rule.src + path.slice(rule.dest.length)
    }
  }
  return null
}

async function getContents(
  ownerName: string,
  projectName: string,
  path: string,
  ref?: string,
): Promise<GetProjectContentsResponse | null> {
  try {
    return await ProjectsService.getProjectContents({
      owner_name: ownerName,
      project_name: projectName,
      path: path || undefined,
      ref,
    }).then((response) => response.data)
  } catch {
    return null
  }
}

// Walk a directory, accumulating repo path -> path to read its content from.
// The two differ only under a map-paths destination, where `virtualDir` is
// where the files belong for the compile and `dir` is where they really live.
async function listDir(
  ownerName: string,
  projectName: string,
  dir: string,
  depth: number,
  acc: Map<string, string>,
  virtualDir: string = dir,
  kinds: FileKinds = LATEX_KINDS,
  ref?: string,
): Promise<void> {
  if (depth > MAX_DEPTH || acc.size >= MAX_FILES) {
    return
  }
  const res = await getContents(ownerName, projectName, dir, ref)
  if (!res) {
    return
  }
  for (const item of res.dir_items ?? []) {
    if (acc.size >= MAX_FILES) {
      break
    }
    if (SKIP_PREFIXES.some((p) => `${item.path}/`.startsWith(p))) {
      continue
    }
    const virtualPath =
      virtualDir === dir
        ? item.path
        : `${virtualDir}/${item.path.slice(dir.length + 1)}`
    if (item.type === "dir") {
      await listDir(
        ownerName,
        projectName,
        item.path,
        depth + 1,
        acc,
        virtualPath,
        kinds,
        ref,
      )
    } else if (relevant(item.name, kinds)) {
      acc.set(virtualPath, item.path)
    }
  }
}

// Expand a pipeline-stage dep (a file or a directory) into concrete file paths.
async function expandDep(
  ownerName: string,
  projectName: string,
  dep: string,
  acc: Map<string, string>,
  rules: MapPathsRule[],
  kinds: FileKinds = LATEX_KINDS,
  ref?: string,
): Promise<void> {
  if (SKIP_PREFIXES.some((p) => dep.startsWith(p)) || dep.startsWith(".")) {
    return
  }
  let readPath = dep
  let res = await getContents(ownerName, projectName, dep, ref)
  if (!res) {
    // A dep that isn't readable is often a map-paths destination, which only
    // exists after the pipeline has run — read the source it's copied from.
    const src = mapToSource(dep, rules)
    if (!src) {
      return
    }
    readPath = src
    res = await getContents(ownerName, projectName, src, ref)
    if (!res) {
      return
    }
  }
  if (res.type === "dir") {
    await listDir(ownerName, projectName, readPath, 0, acc, dep, kinds, ref)
  } else if (relevant(dep, kinds)) {
    acc.set(dep, readPath)
  }
}

export async function fetchOne(
  ownerName: string,
  projectName: string,
  path: string,
  readPath: string = path,
  kinds: FileKinds = LATEX_KINDS,
  ref?: string,
): Promise<ProjectFile | null> {
  const res = await getContents(ownerName, projectName, readPath, ref)
  if (!res) {
    return null
  }
  const generated = readPath !== path
  // A signed URL that expired answers with an error page, which must not
  // become the file
  const download = async (url: string) => {
    const response = await fetch(url)
    if (!response.ok) {
      throw new Error(`${path} not downloaded (${response.status})`)
    }
    return response
  }
  if (kinds.text.has(ext(path))) {
    // Files over the API's inline-content size limit come back as a signed
    // URL with no `content` — fetch the text so large sources aren't empty.
    let text = ""
    if (res.content) {
      text = decodeBase64Utf8(res.content)
    } else if (res.url) {
      text = await (await download(res.url)).text()
    }
    return { path, kind: "text", text, generated }
  }
  let bytes: Uint8Array | null = null
  if (res.content) {
    bytes = base64ToBytes(res.content)
  } else if (res.url) {
    bytes = new Uint8Array(await (await download(res.url)).arrayBuffer())
  }
  if (!bytes) {
    return null
  }
  return { path, kind: "binary", bytes, generated }
}

export async function loadLatexProject(
  ownerName: string,
  projectName: string,
  texPath: string,
  deps?: string[] | null,
  // `ref` reads the project at a branch, tag, or commit rather than its head
  opts?: { fresh?: boolean; kinds?: FileKinds; ref?: string },
): Promise<ProjectFile[]> {
  const kinds = opts?.kinds ?? LATEX_KINDS
  const ref = opts?.ref
  // The content endpoint serves a cached server-side clone (default TTL), so a
  // plain load can miss others' just-pushed commits. When refreshing (the
  // editor's "Pull updates"), force one ttl=0 read first to make the server
  // re-pull from origin; that warms the cache so the reads below see the latest
  // without each re-pulling.
  if (opts?.fresh && !ref) {
    try {
      await ProjectsService.getProjectContents({
        owner_name: ownerName,
        project_name: projectName,
        ttl: 0,
      }).then((response) => response.data)
    } catch {
      // Best effort: if the refresh call fails, fall through to normal reads.
    }
  }
  // Repo path -> the path to read its content from; the same except under a
  // map-paths destination.
  const paths = new Map<string, string>([[texPath, texPath]])
  // Always read the pipeline, even with no deps to expand: a map-paths
  // destination inside the paper directory (example-basic copies `figures`
  // to `paper/figures`) is gitignored, so it appears in neither the deps nor
  // the directory scan, and the sweep below is the only thing that finds it.
  let rules: MapPathsRule[] = []
  try {
    const pipeline = await ProjectsService.getProjectPipeline({
      owner_name: ownerName,
      project_name: projectName,
      ref,
    }).then((response) => response.data)
    if (pipeline?.calkit_yaml) {
      rules = parseMapPathsRules(pipeline.calkit_yaml)
    }
  } catch {
    // Best effort: without the pipeline, map-paths paths just don't resolve.
  }
  // Deps first (authoritative, and they can point outside the paper
  // directory), so they're never crowded out of the MAX_FILES budget by the
  // scans below.
  for (const dep of deps ?? []) {
    await expandDep(ownerName, projectName, dep, paths, rules, kinds, ref)
  }
  const dir = texPath.includes("/")
    ? texPath.slice(0, texPath.lastIndexOf("/"))
    : ""
  // Map-paths destinations that land beside the document. The pipeline writes
  // these, so they're absent from Git and from the listing below, but the
  // document references them as if they were there.
  for (const rule of rules) {
    const underDir =
      dir === "" || rule.dest === dir || rule.dest.startsWith(`${dir}/`)
    if (underDir && !paths.has(rule.dest)) {
      await expandDep(
        ownerName,
        projectName,
        rule.dest,
        paths,
        rules,
        kinds,
        ref,
      )
    }
  }
  // Then always scan the .tex's own directory. A latex stage's deps are usually
  // just the target .tex, but a paper directory routinely also holds the class,
  // style, and bib-style files it needs (e.g. a journal's jfm.cls). Those aren't
  // pipeline deps, and without them the in-browser compile dies with
  // "File `jfm.cls' not found".
  // A document at the project's root, e.g., its README, would make that the
  // whole repo, so there only the root's own files load, by starting the walk
  // at its depth limit, plus the paths its text names. One in a folder also
  // gets the files its text names outside that folder that a renderer
  // reads, e.g., a bibliography at `../references.bib`.
  const source = await fetchOne(
    ownerName,
    projectName,
    texPath,
    texPath,
    kinds,
    ref,
  ).catch(() => null)
  const named = new Set<string>()
  if (dir === "") {
    for (const path of source?.text?.match(/[\w.-]+(?:\/[\w.-]+)+/g) ?? []) {
      named.add(path)
    }
  } else {
    const outside = source?.text?.match(/(?:\.\.\/)+[\w.-]+(?:\/[\w.-]+)*/g)
    for (const path of outside ?? []) {
      const parts = dir.split("/")
      const rest = path.split("/")
      while (rest[0] === ".." && parts.length) {
        rest.shift()
        parts.pop()
      }
      // Not one that leaves the project, or that only code would read
      const e = ext(path)
      if (
        rest[0] !== ".." &&
        (kinds.binary.has(e) || OUTSIDE_TEXT_EXT.has(e)) &&
        named.size < MAX_NAMED_OUTSIDE
      ) {
        named.add([...parts, ...rest].join("/"))
      }
    }
  }
  for (const path of named) {
    if (relevant(path, kinds) && !paths.has(path)) {
      await expandDep(ownerName, projectName, path, paths, rules, kinds, ref)
    }
  }
  await listDir(
    ownerName,
    projectName,
    dir,
    dir === "" ? MAX_DEPTH : 0,
    paths,
    dir,
    kinds,
    ref,
  )
  const files = await Promise.all(
    [...paths].map(([path, readPath]) =>
      fetchOne(ownerName, projectName, path, readPath, kinds, ref).catch(
        () => null,
      ),
    ),
  )
  // Only the project's own files go here. Anything missing from the in-browser
  // TeX bundle (e.g. revtex4-1.cls for AASTeX) is fetched on demand by the
  // engine's kpathsea hook into an in-memory dir, so it never appears in the
  // editor's working folder. See texmf-proxy/ and VITE_TEXMF_PROXY.
  return files.filter((f): f is ProjectFile => f !== null)
}

/** A path a map-paths stage maps into a paper's directory. */
export interface MappedPath {
  stage: string
  src: string
  dest: string
}

/**
 * The copies map-paths stages make under a paper's directory, from the
 * project's calkit.yaml text. An empty paper directory (a root-level
 * paper) means every copy counts.
 */
export function mappedPaths(
  calkitYaml: string | null | undefined,
  paperDir: string,
): MappedPath[] {
  if (!calkitYaml) return []
  let stages: Record<string, { kind?: string; paths?: unknown }> = {}
  try {
    const doc = jsYaml.load(calkitYaml) as {
      pipeline?: { stages?: typeof stages }
    } | null
    stages = doc?.pipeline?.stages ?? {}
  } catch {
    return []
  }
  const out: MappedPath[] = []
  for (const [name, stage] of Object.entries(stages)) {
    if (stage?.kind !== "map-paths" || !Array.isArray(stage.paths)) continue
    for (const p of stage.paths as { src?: string; dest?: string }[]) {
      if (!p?.src || !p?.dest) continue
      if (
        !paperDir ||
        p.dest === paperDir ||
        p.dest.startsWith(`${paperDir}/`)
      ) {
        out.push({ stage: name, src: p.src, dest: p.dest })
      }
    }
  }
  return out
}

// calkit.sty's commands, e.g. \ckvalue{results/m.json}{rmse}, name project
// files by path. Calkit brings what they name into _calkit/ beside the
// document before it compiles, and none of that is committed, so the
// browser asks the hub for it.
const LOADS_CALKIT_RE =
  /^[^%\n]*\\(?:usepackage|RequirePackage)\s*(?:\[[^\]]*\])?\s*\{[^}]*\bcalkit\b[^}]*\}/m

export function loadsCalkit(texts: Iterable<string>): boolean {
  for (const text of texts) {
    if (LOADS_CALKIT_RE.test(text)) return true
  }
  return false
}

// What the document at `texPath` needs beside it for calkit.sty's commands:
// calkit.sty itself, _calkit/values.tex, any fragments of files it includes,
// and a copy of each figure or table, fetched like any other project file.
// `sources` is the
// editor's text, which may not be committed. Copies already fetched are
// reused from `fetched`, by project path.
export async function loadCalkitComponents(
  ownerName: string,
  projectName: string,
  texPath: string,
  sources: Record<string, string>,
  fetched: Map<string, ProjectFile | null>,
): Promise<{ files: ProjectFile[]; problems: string[] }> {
  const body = await ProjectsService.postProjectLatexComponents({
    owner_name: ownerName,
    project_name: projectName,
    latexComponentsRequest: { path: texPath, sources },
  }).then((response) => response.data)
  if (!body.loads_calkit) {
    return { files: [], problems: [] }
  }
  const dir = texPath.includes("/")
    ? texPath.slice(0, texPath.lastIndexOf("/"))
    : ""
  const beside = (p: string) => (dir ? `${dir}/${p}` : p)
  await Promise.all(
    (body.copies ?? [])
      .filter((rel) => !fetched.has(rel))
      .map(async (rel) => {
        // A failed read is tried again next time rather than kept
        const file = await fetchOne(
          ownerName,
          projectName,
          beside(`_calkit/${rel}`),
          rel,
        ).catch(() => null)
        if (file) fetched.set(rel, file)
      }),
  )
  const files: ProjectFile[] = [
    {
      path: beside("calkit.sty"),
      kind: "text",
      text: body.style ?? "",
      generated: true,
    },
    {
      path: beside("_calkit/values.tex"),
      kind: "text",
      text: body.values ?? "",
      generated: true,
    },
  ]
  for (const [rel, text] of Object.entries(body.fragments ?? {})) {
    files.push({
      path: beside(`_calkit/${rel}`),
      kind: "text",
      text,
      generated: true,
    })
  }
  for (const rel of body.copies ?? []) {
    const file = fetched.get(rel)
    if (file) files.push(file)
  }
  return { files, problems: body.problems ?? [] }
}
