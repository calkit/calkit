import { describe, expect, it } from "vitest"

import type { Publication } from "../client"
import { getMystSourcePath, mystEngine } from "./mystProject"

const entry = (text: string) => ({
  author: "A",
  email: null,
  date: "2026-12-14 09:00",
  text,
})

describe("MyST engine", () => {
  it("finds a publication's document", () => {
    const pub = (stage: object, deps: string[] = []) =>
      ({ calkit_stage: stage, stage_info: { deps } }) as unknown as Publication
    expect(
      getMystSourcePath(pub({ kind: "myst", target_path: "paper/main.md" })),
    ).toBe("paper/main.md")
    // A project's index, or else its first document among the inputs
    const deps = ["paper/myst.yml", "paper/intro.md", "paper/index.md"]
    expect(
      getMystSourcePath(pub({ kind: "myst", target_path: "paper" }, deps)),
    ).toBe("paper/index.md")
    expect(
      getMystSourcePath(
        pub({ kind: "myst", target_path: "myst.yml", wdir: "paper" }, deps),
      ),
    ).toBe("paper/index.md")
    expect(
      getMystSourcePath(
        pub({ kind: "myst", target_path: "paper" }, ["paper/intro.md"]),
      ),
    ).toBe("paper/intro.md")
    expect(
      getMystSourcePath(pub({ kind: "latex", target_path: "paper/main.tex" })),
    ).toBeNull()
  })

  it("adds, replies to, and resolves threads above blocks", () => {
    const text = "---\ntitle: T\n---\n\n# Results\n\nThe rate is low.\n"
    const from = text.indexOf("rate")
    let t = mystEngine.comments.add(text, from, from + 4, entry("Units?"))
    expect(t.split("\n").slice(6, 8)).toEqual([
      expect.stringMatching(
        /^<!-- COMMENT id=\w{8} highlight=\{text: "rate"\}$/,
      ),
      "  A (2026-12-14 09:00):",
    ])
    let listed = mystEngine.comments.list(t)
    const id = listed.comments[0].id
    expect([listed.open, listed.comments[0].highlightText]).toEqual([1, "rate"])
    // It points at the paragraph it's about
    expect(t.slice(listed.positions.get(id))).toMatch(/^The rate/)
    t = mystEngine.comments.reply(t, id, entry("Per day."))
    t = mystEngine.comments.resolve(t, id, true)
    listed = mystEngine.comments.list(t)
    expect(listed.open).toBe(0)
    expect(listed.comments.map((c) => [c.parentId, c.comment])).toEqual([
      [null, "Units?"],
      [id, "Per day."],
    ])
    // A selection with Markdown in it comments on the block, unhighlighted
    const md = "Some *emphasis* here.\n"
    const added = mystEngine.comments.add(md, 0, 15, entry("Hm."))
    expect(mystEngine.comments.list(added).comments[0].highlightText).toBeNull()
    // Front matter can't hold one
    expect(() => mystEngine.comments.add(text, 5, 10, entry("x"))).toThrow()
  })

  it("finds and writes Calkit's components", () => {
    const { syntax } = mystEngine
    const text = [
      syntax.figure("figures/fit.png", "fig-fit", "The fit."),
      "",
      `R² is ${syntax.value("results/fit.json", "r2", ".3f")}.`,
      "````markdown",
      ":::{cktable} x.csv",
      "````",
      syntax.table("data/cal.csv", "tbl-cal", "Offsets."),
    ].join("\n")
    expect(text.split("\n").slice(0, 5)).toEqual([
      ":::{ckfigure} figures/fit.png",
      ":label: fig-fit",
      "The fit.",
      ":::",
      "",
    ])
    expect(syntax.find(text).map((c) => [c.kind, c.path, c.key])).toEqual([
      ["figure", "figures/fit.png", undefined],
      ["value", "results/fit.json", "r2"],
      ["table", "data/cal.csv", undefined],
    ])
    // Arguments quoted as Calkit reads them
    const value = syntax.value("my fit.json", "a", "{value:.1f} m/s")
    expect(value).toBe('{ckvalue}`"my fit.json" a "{value:.1f} m/s"`')
    expect(syntax.find(value)[0]).toMatchObject({
      path: "my fit.json",
      key: "a",
    })
  })

  it("lists Calkit's plugin in the nearest myst.yml", () => {
    const apply = (yml: string, path = "paper/myst.yml") => {
      const texts = new Map([
        ["paper/ch/a.md", "Text.\n"],
        [path, yml],
      ])
      const change = mystEngine.syntax.getSetupChange?.(
        "paper/ch/a.md",
        "paper/index.md",
        texts,
      )
      if (!change) return yml
      if ("problem" in change) return change.problem
      expect(change.path).toBe(path)
      return yml.slice(0, change.from) + change.insert + yml.slice(change.from)
    }
    expect(apply("version: 1\nproject:\n  title: T\n")).toBe(
      "version: 1\nproject:\n  plugins:\n    - _plugins/calkit.mjs\n  title: T\n",
    )
    expect(apply("project:\n  plugins:\n    - other.mjs\n")).toBe(
      "project:\n  plugins:\n    - _plugins/calkit.mjs\n    - other.mjs\n",
    )
    expect(apply("version: 1\n", "myst.yml")).toBe(
      "project:\n  plugins:\n    - _plugins/calkit.mjs\nversion: 1\n",
    )
    const listed = "project:\n  plugins: [_plugins/calkit.mjs]\n"
    expect(apply(listed)).toBe(listed)
    expect(apply("project:\n  plugins: [other.mjs]\n")).toMatch(/^Builds need/)
    expect(apply("version: 1\n", "other/myst.yml")).toBe("version: 1\n")
  })
})
