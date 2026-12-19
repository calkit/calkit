import { describe, expect, it } from "vitest"

import type { Presentation, Publication } from "../client"
import {
  getBuiltOutput,
  getFormatName,
  getSourcePath,
  listDocuments,
  matchesQuery,
} from "./documents"

describe("listDocuments", () => {
  it("lists every document in one shape with what shows and edits each", () => {
    const docs = listDocuments(
      [
        { path: "notes/plan.md", title: "Plan" },
        {
          path: "docs",
          title: "Docs",
          files: ["docs/index.md"],
          detected: true,
        },
      ],
      [
        {
          path: "paper/main.pdf",
          title: "Paper",
          kind: "journal-article",
          stage: "build-paper",
          url: "https://storage/paper.pdf",
          calkit_stage: { kind: "latex", target_path: "paper/main.tex" },
          stage_status: { status: "stale" } as Publication["stage_status"],
        } as Publication,
        // A labeled source without a stage is its own source, not built
        { path: "draft/draft.qmd", title: "Draft", kind: "report" },
      ],
      [
        {
          path: "slides/talk.html",
          title: "Talk",
          kind: "slides",
          content: "PGgxPkhpPC9oMT4=",
          calkit_stage: { kind: "quarto", target_path: "slides/talk.qmd" },
        } as Presentation,
        // Not exported yet
        { path: "poster/poster.pdf", title: "Poster", kind: "poster" },
      ],
    )
    const byPath = Object.fromEntries(docs.map((d) => [d.path, d]))
    expect(byPath["notes/plan.md"]).toMatchObject({
      category: null,
      sourcePath: "notes/plan.md",
      built: null,
      stale: false,
    })
    expect(byPath.docs).toMatchObject({
      sourcePath: null,
      files: ["docs/index.md"],
      detected: true,
    })
    expect(byPath["paper/main.pdf"]).toMatchObject({
      category: "publication",
      sourcePath: "paper/main.tex",
      stageKind: "latex",
      stale: true,
      built: { format: "pdf", src: "https://storage/paper.pdf" },
    })
    expect(byPath["draft/draft.qmd"]).toMatchObject({
      sourcePath: "draft/draft.qmd",
      built: null,
    })
    expect(byPath["slides/talk.html"]).toMatchObject({
      category: "presentation",
      sourcePath: "slides/talk.qmd",
      built: { format: "html", src: "data:text/html;base64,PGgxPkhpPC9oMT4=" },
    })
    expect(byPath["poster/poster.pdf"].built).toBeNull()
  })
})

describe("getSourcePath and getBuiltOutput", () => {
  it("finds the source by stage kind, else the file itself", () => {
    const typst = {
      path: "out/paper.pdf",
      title: "P",
      calkit_stage: {
        kind: "typst",
        target_path: "paper.typ",
        wdir: "typst-paper",
      },
    } as Publication
    expect(getSourcePath(typst)).toBe("typst-paper/paper.typ")
    expect(getSourcePath({ path: "a/b.typ", title: "B" })).toBe("a/b.typ")
    expect(
      getBuiltOutput({ path: "fig.svg", title: "F", content: "PHN2Zy8+" }),
    ).toEqual({ format: "image", src: "data:image/svg+xml;base64,PHN2Zy8+" })
    expect(getBuiltOutput({ path: "a.docx", title: "A", url: "x" })).toBeNull()
    // One declared by its source shows what its stage built, once built
    const tex = { path: "paper/main.tex", title: "P", content: "\\doc" }
    expect(getBuiltOutput(tex)).toBeNull()
    expect(
      getBuiltOutput({ ...tex, built: { path: "paper/main.pdf", url: "u" } }),
    ).toEqual({ format: "pdf", src: "u" })
  })
})

describe("matchesQuery and getFormatName", () => {
  it("matches every word against title, path, type, and format", () => {
    const [doc] = listDocuments(
      [],
      [
        {
          path: "thesis/main.pdf",
          title: "My Thesis",
          kind: "phd-thesis",
          calkit_stage: { kind: "latex", target_path: "thesis/main.tex" },
        } as Publication,
      ],
      [],
    )
    expect(matchesQuery(doc, "")).toBe(true)
    expect(matchesQuery(doc, "thesis latex")).toBe(true)
    expect(matchesQuery(doc, "phd main.tex")).toBe(true)
    expect(matchesQuery(doc, "thesis quarto")).toBe(false)
    expect(getFormatName("docs")).toBe("Folder")
    expect(getFormatName("a/b.QMD")).toBe("Quarto")
  })
})
