import { describe, expect, it } from "vitest"

import type { Publication } from "../client"
import {
  escapeTypstMarkup,
  getTypstSetupChange,
  getTypstSourcePath,
  typstEngine,
  unescapeTypst,
} from "./typstProject"

const entry = (text: string) => ({
  author: "A",
  email: null,
  date: "2026-12-15 09:00",
  text,
})

describe("Typst engine", () => {
  it("finds a publication's document", () => {
    const pub = (stage: object) =>
      ({ calkit_stage: stage }) as unknown as Publication
    expect(
      getTypstSourcePath(pub({ kind: "typst", target_path: "paper.typ" })),
    ).toBe("paper.typ")
    expect(
      getTypstSourcePath(
        pub({ kind: "typst", target_path: "paper.typ", wdir: "paper/" }),
      ),
    ).toBe("paper/paper.typ")
    expect(
      getTypstSourcePath(pub({ kind: "latex", target_path: "main.tex" })),
    ).toBeNull()
  })

  it("adds, replies to, and resolves threads above paragraphs", () => {
    const text =
      '#import "calkit.typ": *\n\n= Results\n\nThe rate is low,\nand the rate holds.\n'
    // The second "rate", in the same paragraph
    const from = text.lastIndexOf("rate")
    let t = typstEngine.comments.add(text, from, from + 4, entry("Units?"))
    expect(t.split("\n").slice(4, 6)).toEqual([
      expect.stringMatching(
        /^\/\/ COMMENT id=\w{8} highlight=\{text: "rate", occ: 1\}$/,
      ),
      "//   A (2026-12-15 09:00):",
    ])
    let listed = typstEngine.comments.list(t)
    const id = listed.comments[0].id
    expect([listed.open, listed.comments[0].highlightText]).toEqual([1, "rate"])
    // It points at the paragraph it's about
    expect(t.slice(listed.positions.get(id))).toMatch(/^The rate/)
    t = typstEngine.comments.reply(t, id, entry("Per day."))
    t = typstEngine.comments.resolve(t, id, true)
    listed = typstEngine.comments.list(t)
    expect(listed.open).toBe(0)
    expect(listed.comments.map((c) => [c.parentId, c.comment])).toEqual([
      [null, "Units?"],
      [id, "Per day."],
    ])
    // A selection with markup in it comments on the paragraph, unhighlighted
    const marked = "Some *strong* words.\n"
    const added = typstEngine.comments.add(marked, 0, 12, entry("Hm."))
    expect(added.startsWith("// COMMENT")).toBe(true)
    expect(
      typstEngine.comments.list(added).comments[0].highlightText,
    ).toBeNull()
    // LaTeX's are left alone
    expect(typstEngine.comments.list("% COMMENT\n%   A:\n%     x\n").open).toBe(
      0,
    )
  })

  it("finds and writes Calkit's components", () => {
    const { syntax } = typstEngine
    const text = [
      '// #ckfigure("old.png")',
      syntax.figure("figures/fit.png", "fig-fit", "The fit."),
      `R² is ${syntax.value("results/fit.json", "r2", ".3f")} and`,
      "#ckvalue(",
      '  "results/fit.json",',
      '  "rmse",',
      ")",
      syntax.table("data/cal.csv", "tbl-cal", "Offsets."),
    ].join("\n")
    expect(text.split("\n").slice(1, 3)).toEqual([
      '#ckfigure("figures/fit.png", caption: [The fit.]) <fig-fit>',
      'R² is #ckvalue("results/fit.json", "r2", format: ".3f") and',
    ])
    expect(
      syntax
        .find(text)
        .map((c) => [c.kind, c.path, c.key, text.slice(c.from, c.from + 3)]),
    ).toEqual([
      ["figure", "figures/fit.png", undefined, "#ck"],
      ["value", "results/fit.json", "r2", "#ck"],
      ["value", "results/fit.json", "rmse", "#ck"],
      ["table", "data/cal.csv", undefined, "#ck"],
    ])
    // Strings with Typst's escapes, an unknown one read as calkit/typst.py
    // does, and a // in one that isn't a comment
    const tricky = [
      '#link("https://x.org")[site] #ckvalue("caf\\u{e9}.json", "C:\\Users")',
      '#ckvalue("a\\qb.json", "k") // #ckvalue("gone.json", "k")',
    ].join("\n")
    expect(syntax.find(tricky).map((c) => [c.path, c.key])).toEqual([
      ["café.json", "C:Users"],
      ["aqb.json", "k"],
    ])
    expect(unescapeTypst("\\u{110000}")).toBe("\\u{110000}")
    // Captions and strings written so Typst reads them as text
    expect(
      syntax.figure("a\\b.png", "fig-a", "Cost in $ for #1 @ <5> [x] *y*"),
    ).toBe(
      '#ckfigure("a\\\\b.png", caption: [Cost in \\$ for \\#1 \\@ \\<5\\> \\[x\\] \\*y\\*]) <fig-a>',
    )
    expect(escapeTypstMarkup("= not a heading // nor a comment")).toBe(
      "\\= not a heading \\// nor a comment",
    )
  })

  it("imports Calkit's library where a component goes", () => {
    const apply = (text: string) => {
      const change = getTypstSetupChange(
        "a.typ",
        "a.typ",
        new Map([["a.typ", text]]),
      )
      return change
        ? text.slice(0, change.from) + change.insert + text.slice(change.from)
        : text
    }
    expect(apply("= Intro\n")).toBe('#import "calkit.typ": *\n= Intro\n')
    expect(apply('#import "@preview/x:0.1.0": y\n= Intro\n')).toBe(
      '#import "@preview/x:0.1.0": y\n#import "calkit.typ": *\n= Intro\n',
    )
    const imported = '#import "calkit.typ": ckvalue\n'
    expect(apply(imported)).toBe(imported)
    expect(apply('// #import "calkit.typ": *\n')).toMatch(/^#import "calkit/)
  })
})
