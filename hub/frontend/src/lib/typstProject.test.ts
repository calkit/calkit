import { describe, expect, it } from "vitest"

import type { Publication } from "../client"
import { getTypstSourcePath, typstEngine } from "./typstProject"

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
})
