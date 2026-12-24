import { describe, expect, it } from "vitest"

import type { Presentation, Publication } from "../client"
import {
  getBuiltOutput,
  getDraftEngine,
  getFormatName,
  getSourcePath,
  listDocuments,
  matchesQuery,
} from "./documents"
import { markdownEngine } from "./markdownProject"
import { mystEngine } from "./mystProject"

describe("listDocuments", () => {
  it("lists every document in one shape with what shows and edits each", () => {
    const docs = listDocuments(
      [
        {
          path: "notes/plan.md",
          title: "Plan",
          google_doc_url: "https://docs.google.com/document/d/x/edit",
        },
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
      googleDocUrl: "https://docs.google.com/document/d/x/edit",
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
    expect(getBuiltOutput({ path: "fig.svg", content: "PHN2Zy8+" })).toEqual({
      format: "image",
      src: "data:image/svg+xml;base64,PHN2Zy8+",
    })
    expect(getBuiltOutput({ path: "a.docx", url: "x" })).toBeNull()
    // The hub's source for it comes first
    expect(
      getSourcePath({
        path: "d.pdf",
        title: "D",
        source_path: "d.docx",
        calkit_stage: { kind: "word-to-pdf", word_doc_path: "d.docx" },
      }),
    ).toBe("d.docx")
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

describe("getDraftEngine", () => {
  it("renders Markdown with MyST only when a MyST stage builds it", () => {
    expect(getDraftEngine("notes.md")).toBe(markdownEngine)
    expect(getDraftEngine("notes.md", "quarto")).toBe(markdownEngine)
    expect(getDraftEngine("paper/index.md", "myst")).toBe(mystEngine)
    expect(getDraftEngine("paper.qmd")?.name).toBe("Quarto")
    expect(getDraftEngine("paper.tex")).toBeNull()
    // Images it shows, also with spaces or in HTML, but not ones on the web
    expect(
      markdownEngine.syntax
        .find(
          [
            "![Fit](figures/fit.png)",
            '![Logo](https://x.io/l.png "Logo")',
            "![Two](<my figs/b.png>)",
            '<img alt="c" src="figures/c.svg" width="50%">',
          ].join("\n"),
        )
        .map((r) => r.path),
    ).toEqual(["figures/fit.png", "my figs/b.png", "figures/c.svg"])
  })
})
