import { describe, expect, it } from "vitest"

import type { Publication } from "../client"
import {
  getQuartoSetupChange,
  getQuartoSourcePath,
  quartoEngine,
} from "./quartoProject"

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
    // The selected occurrence, counting past existing marks, and none in code
    const marked = "The [!! cat][>> a]{#c-1} sat and the cat ran with a cat."
    const at = marked.indexOf("the cat") + 4
    expect(quartoEngine.comments.add(marked, at, at + 3, entry("b"))).toMatch(
      /^The \[!! cat\]\[>> a\]\{#c-1\} sat and the \[!! cat\]\[>> b\]\{[^}]*\} ran with a cat\.$/,
    )
    const code = "Use `alpha` here."
    expect(quartoEngine.comments.add(code, 5, 10, entry("c"))).toMatch(
      /^Use `alpha` here\.\[>> c\]\{/,
    )
  })

  it("finds and writes Calkit's components", () => {
    const { syntax } = quartoEngine
    const text = [
      syntax.figure("figures/fit.png", "fig-fit", "The fit."),
      "",
      `R² is ${syntax.value("results/my fit.json", "r2", ".3f")}, and`,
      "{{< ckvalue src=results/m.json key=rmse >}}.",
      "```markdown",
      "::: {.cktable src=x.csv}",
      "```",
      syntax.table("data/cal.csv", "tbl-cal", "Offsets."),
    ].join("\n")
    expect(text.split("\n").slice(0, 3)).toEqual([
      '::: {#fig-fit .ckfigure src="figures/fit.png"}',
      "The fit.",
      ":::",
    ])
    expect(syntax.find(text).map((c) => [c.kind, c.path, c.key])).toEqual([
      ["figure", "figures/fit.png", undefined],
      ["value", "results/my fit.json", "r2"],
      ["value", "results/m.json", "rmse"],
      ["table", "data/cal.csv", undefined],
    ])
  })

  it("lists Calkit's filter in front matter before a block component", () => {
    const apply = (text: string, others = new Map<string, string>()) => {
      const change = getQuartoSetupChange(text, others)
      return change
        ? text.slice(0, change.from) + change.insert + text.slice(change.from)
        : text
    }
    expect(apply("---\ntitle: T\n---\n\nText.\n")).toBe(
      "---\nfilters:\n  - at: pre-ast\n    path: calkit\ntitle: T\n---\n\nText.\n",
    )
    expect(apply("---\nfilters:\n  - other.lua\n---\n")).toBe(
      "---\nfilters:\n  - at: pre-ast\n    path: calkit\n  - other.lua\n---\n",
    )
    expect(apply("Text.\n")).toBe(
      "---\nfilters:\n  - at: pre-ast\n    path: calkit\n---\n\nText.\n",
    )
    // Not when it's listed already, here or for the project
    const listed = "---\nfilters:\n  - at: pre-ast\n    path: calkit\n---\n"
    expect(getQuartoSetupChange(listed, new Map())).toBeNull()
    expect(
      getQuartoSetupChange(
        "Text.\n",
        new Map([["paper/_quarto.yml", "filters:\n  - path: calkit\n"]]),
      ),
    ).toBeNull()
  })
})
