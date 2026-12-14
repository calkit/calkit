import { describe, expect, it } from "vitest"

import type { Publication } from "../client"
import { getQuartoSourcePath, quartoEngine } from "./quartoProject"

const entry = (text: string) => ({
  author: "A",
  email: null,
  date: "2026-12-14 09:00",
  text,
})

describe("Quarto engine", () => {
  it("finds a publication's document", () => {
    const pub = (stage: object) =>
      ({ calkit_stage: stage }) as unknown as Publication
    expect(
      getQuartoSourcePath(
        pub({ kind: "quarto", target_path: "report.qmd", wdir: "site" }),
      ),
    ).toBe("site/report.qmd")
    expect(
      getQuartoSourcePath(pub({ kind: "quarto", target_path: "report.ipynb" })),
    ).toBeNull()
  })

  it("adds, replies to, and resolves threads as editorial marks", () => {
    const text = "# Results\n\nThe rate is low.\n"
    const from = text.indexOf("rate")
    let t = quartoEngine.comments.add(text, from, from + 4, entry("Units?"))
    expect(t).toMatch(/The \[!! rate\]\[>> Units\?\]\{#c-\w+ author="A"/)
    let listed = quartoEngine.comments.list(t)
    const id = listed.comments[0].id
    expect(t.slice(listed.positions.get(id))).toMatch(/^\[!! rate\]/)
    t = quartoEngine.comments.reply(t, id, entry("Per day."))
    t = quartoEngine.comments.resolve(t, id, true)
    listed = quartoEngine.comments.list(t)
    expect(listed.open).toBe(0)
    expect(listed.comments.map((c) => c.comment)).toEqual([
      "Units?",
      "Per day.",
    ])
  })
})
