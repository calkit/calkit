// Regression test for issue #1084, built from calkit/example-basic's real API
// responses: its `figs-to-paper` map-paths stage copies `figures` to
// `paper/figures`, which is gitignored. The document does
// \includegraphics{figures/x-vs-y.png}, so without resolving the mapping the
// preview compiles with a missing figure.
import { beforeEach, describe, expect, it, vi } from "vitest"

const getProjectContents = vi.fn()
const getProjectPipeline = vi.fn()
const postProjectLatexComponents = vi.fn()

vi.mock("../client", () => ({
  ProjectsService: {
    getProjectContents: (...args: unknown[]) => getProjectContents(...args),
    getProjectPipeline: (...args: unknown[]) => getProjectPipeline(...args),
    postProjectLatexComponents: (...args: unknown[]) =>
      postProjectLatexComponents(...args),
  },
}))

const { loadCalkitComponents, loadLatexProject, loadsCalkit } = await import(
  "./latexProject"
)

// The `pipeline` section as the pipeline endpoint returns it.
const CALKIT_YAML = `pipeline:
  stages:
    analyze:
      kind: python-script
      script_path: scripts/analyze.py
      environment: py
      outputs:
        - figures/x-vs-y.png
    figs-to-paper:
      kind: map-paths
      paths:
        - kind: dir-to-dir-replace
          src: figures
          dest: paper/figures
    build-paper:
      kind: latex
      target_path: paper/paper.tex
      environment: tex
      outputs:
        - paper/paper.pdf
`

const b64 = (s: string) => Buffer.from(s, "utf-8").toString("base64")

const PAPER_TEX =
  "\\documentclass{article}\n\\includegraphics{figures/x-vs-y.png}\n"

// Only what's really readable: paper/figures is absent, exactly as the live
// API has it (404), and the figure lives at its source path, DVC-backed so it
// comes back as a signed URL rather than inline content.
const FILES: Record<string, any> = {
  "": {
    name: "",
    path: "",
    type: "dir",
    dir_items: [
      { name: "README.md", path: "README.md", type: "file" },
      { name: "figures", path: "figures", type: "dir" },
      { name: "paper", path: "paper", type: "dir" },
    ],
  },
  "README.md": {
    type: "file",
    content: b64("# Example\n\n![Fit](figures/x-vs-y.png)\n"),
  },
  paper: {
    name: "paper",
    path: "paper",
    type: "dir",
    dir_items: [
      { name: ".gitignore", path: "paper/.gitignore", type: "file" },
      { name: "paper.pdf", path: "paper/paper.pdf", type: "file" },
      { name: "paper.tex", path: "paper/paper.tex", type: "file" },
      { name: "references.bib", path: "paper/references.bib", type: "file" },
      { name: "results.tex", path: "paper/results.tex", type: "file" },
    ],
  },
  "paper/paper.tex": { type: "file", content: b64(PAPER_TEX) },
  "paper/sub": {
    name: "sub",
    path: "paper/sub",
    type: "dir",
    dir_items: [{ name: "doc.qmd", path: "paper/sub/doc.qmd", type: "file" }],
  },
  "paper/sub/doc.qmd": {
    type: "file",
    content: b64(
      "---\nbibliography: ../references.bib\n---\n\n" +
        "![Fit](../../figures/x-vs-y.png), ../../figures, ../paper.pdf, " +
        "../data.csv, and ../../../outside.bib\n",
    ),
  },
  "paper/data.csv": { type: "file", content: b64("x,y\n1,2\n") },
  "paper/references.bib": { type: "file", content: b64("@article{a}\n") },
  "paper/results.tex": { type: "file", content: b64("\\newcommand{\\r}{1}\n") },
  "paper/paper.pdf": { type: "file", content: b64("%PDF-1.4") },
  figures: {
    name: "figures",
    path: "figures",
    type: "dir",
    dir_items: [
      { name: ".gitignore", path: "figures/.gitignore", type: "file" },
      { name: "x-vs-y.png", path: "figures/x-vs-y.png", type: "file" },
    ],
  },
  "figures/x-vs-y.png": {
    type: "file",
    content: null,
    url: "https://storage.example/x-vs-y.png",
  },
}

describe("loadLatexProject with a map-paths stage (issue #1084)", () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    getProjectPipeline.mockResolvedValue({ data: { calkit_yaml: CALKIT_YAML } })
    getProjectContents.mockImplementation(
      async ({ path }: { path?: string }) => {
        const entry = FILES[path ?? ""]
        if (!entry) {
          throw new Error(`404 ${path}`)
        }
        return { data: entry }
      },
    )
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        ok: true,
        arrayBuffer: async () => new TextEncoder().encode("PNGDATA").buffer,
        text: async () => "PNGDATA",
      })),
    )
  })

  // Opened from the publications page, where the stage's deps are known.
  it("resolves a map-paths dep to its source", async () => {
    const files = await loadLatexProject(
      "calkit",
      "example-basic",
      "paper/paper.tex",
      [
        "paper/paper.tex",
        "paper/references.bib",
        ".calkit/env-locks/tex",
        "paper/figures",
        "paper/results.tex",
      ],
    )
    const fig = files.find((f) => f.path === "paper/figures/x-vs-y.png")
    // Seeded where the document expects it, with the source's bytes, and
    // flagged generated so the editor won't offer to commit to that path.
    expect(fig).toBeDefined()
    expect(fig?.kind).toBe("binary")
    expect(fig?.generated).toBe(true)
    expect(fig?.bytes?.length).toBeGreaterThan(0)
  })

  // Opened from the files page, which has no deps to go on. This is the case
  // the first fix missed: paper/figures is in neither the deps nor the
  // paper/ listing, so only the map-paths sweep finds it.
  it("finds a map-paths destination beside the document with no deps", async () => {
    const files = await loadLatexProject(
      "calkit",
      "example-basic",
      "paper/paper.tex",
    )
    expect(files.map((f) => f.path)).toContain("paper/figures/x-vs-y.png")
    // The document itself and its siblings still load
    expect(files.map((f) => f.path)).toContain("paper/paper.tex")
    expect(files.map((f) => f.path)).toContain("paper/references.bib")
    // Nothing is invented for the path that 404s
    expect(files.map((f) => f.path)).not.toContain("paper/figures")
  })

  // A README at the root would otherwise load every folder in the repo
  it("loads only the root's files and named paths for a root document", async () => {
    const files = await loadLatexProject(
      "calkit",
      "example-basic",
      "README.md",
      null,
      { kinds: { text: new Set(["md", "tex"]), binary: new Set(["png"]) } },
    )
    const paths = files.map((f) => f.path)
    expect(paths).toContain("README.md")
    expect(paths).toContain("figures/x-vs-y.png")
    expect(paths).not.toContain("paper/paper.tex")
    expect(paths).not.toContain("paper/references.bib")
  })

  // A bibliography or figure a document names outside its folder
  it("loads files a document names outside its folder", async () => {
    const files = await loadLatexProject(
      "calkit",
      "example-basic",
      "paper/sub/doc.qmd",
      null,
      {
        kinds: {
          text: new Set(["qmd", "bib", "tex", "csv"]),
          binary: new Set(["png"]),
        },
      },
    )
    const paths = files.map((f) => f.path)
    expect(paths).toContain("paper/sub/doc.qmd")
    expect(paths).toContain("paper/references.bib")
    expect(paths).toContain("figures/x-vs-y.png")
    // Not what it doesn't name, a folder, data, which only code reads, or
    // anything out of the project
    expect(paths).not.toContain("paper/paper.tex")
    expect(paths).not.toContain("paper/data.csv")
    expect(paths).toHaveLength(3)
  })

  it("still loads the project when there is no pipeline", async () => {
    getProjectPipeline.mockRejectedValue(new Error("no pipeline"))
    const files = await loadLatexProject(
      "calkit",
      "example-basic",
      "paper/paper.tex",
    )
    expect(files.map((f) => f.path)).toContain("paper/paper.tex")
    expect(files.map((f) => f.path)).not.toContain("paper/figures/x-vs-y.png")
  })
})

// calkit.sty's commands name project files by path, and Calkit brings them
// into _calkit/ beside the document, none of which is committed, so the
// editor asks the hub for it, then fetches each copy like any project file.
describe("loadCalkitComponents", () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    postProjectLatexComponents.mockResolvedValue({
      data: {
        loads_calkit: true,
        style: "% calkit.sty",
        values: "\\cksetvalue{results/m.json}{x}{n}{1.5}\n",
        copies: ["figures/x-vs-y.png"],
        fragments: { "fragments/paper/notes.tex/a.tex": "Noted.\n" },
        problems: ["figures/later.png is not in the project yet"],
      },
    })
    getProjectContents.mockImplementation(
      async ({ path }: { path?: string }) => {
        const entry = FILES[path ?? ""]
        if (!entry) {
          throw new Error(`404 ${path}`)
        }
        return { data: entry }
      },
    )
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        ok: true,
        arrayBuffer: async () => new TextEncoder().encode("PNGDATA").buffer,
        text: async () => "PNGDATA",
      })),
    )
  })

  it("only asks when a document loads calkit.sty", () => {
    expect(loadsCalkit(["\\usepackage{amsmath, calkit}\n"])).toBe(true)
    expect(loadsCalkit(["\\RequirePackage[final]{calkit}"])).toBe(true)
    expect(loadsCalkit(["% \\usepackage{calkit}\n\\usepackage{amsmath}"])).toBe(
      false,
    )
  })

  it("puts calkit.sty, values.tex, and the copies beside the document", async () => {
    const fetched = new Map()
    const sources = { "paper/paper.tex": "\\usepackage{calkit}" }
    // A signed URL that expired leaves the copy out, to be tried again,
    // rather than its error page in its place
    vi.mocked(fetch).mockResolvedValueOnce({
      ok: false,
      status: 400,
    } as Response)
    const failed = await loadCalkitComponents(
      "calkit",
      "example-basic",
      "paper/paper.tex",
      sources,
      fetched,
    )
    expect(failed.files.map((f) => f.path)).not.toContain(
      "paper/_calkit/figures/x-vs-y.png",
    )
    expect(fetched.size).toBe(0)
    getProjectContents.mockClear()
    const { files, problems } = await loadCalkitComponents(
      "calkit",
      "example-basic",
      "paper/paper.tex",
      sources,
      fetched,
    )
    // The editor's text goes along, so a new command works before saving
    expect(postProjectLatexComponents).toHaveBeenCalledWith(
      expect.objectContaining({
        latexComponentsRequest: { path: "paper/paper.tex", sources },
      }),
    )
    const byPath = Object.fromEntries(files.map((f) => [f.path, f]))
    expect(byPath["paper/calkit.sty"]?.text).toBe("% calkit.sty")
    expect(byPath["paper/_calkit/values.tex"]?.text).toContain("{1.5}")
    const fragment = byPath["paper/_calkit/fragments/paper/notes.tex/a.tex"]
    expect(fragment?.text).toBe("Noted.\n")
    expect(fragment?.generated).toBe(true)
    // Read from the figure's own path, and not editable
    const copy = byPath["paper/_calkit/figures/x-vs-y.png"]
    expect(copy?.kind).toBe("binary")
    expect(copy?.generated).toBe(true)
    expect(problems).toEqual(["figures/later.png is not in the project yet"])
    // Fetched once, however many times the document compiles
    await loadCalkitComponents(
      "calkit",
      "example-basic",
      "paper/paper.tex",
      sources,
      fetched,
    )
    expect(getProjectContents).toHaveBeenCalledTimes(1)
  })

  it("adds nothing for a document that doesn't load calkit.sty", async () => {
    postProjectLatexComponents.mockResolvedValue({
      data: { loads_calkit: false, copies: [], problems: [] },
    })
    const result = await loadCalkitComponents(
      "calkit",
      "example-basic",
      "paper/paper.tex",
      {},
      new Map(),
    )
    expect(result).toEqual({ files: [], problems: [] })
  })
})
