import { describe, expect, it } from "vitest"

import type { Publication } from "../client"
import {
  getQuartoSetupChange,
  getQuartoSourcePath,
  isBalanced,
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
    // One without an ID is found by what it says after lines above change,
    // and one that's gone says so
    const bare = 'Text.[>> Old note.]{author="B"}\n'
    const key = quartoEngine.comments.list(bare).comments[0].id
    const shifted = `New line.\n\n${bare}`
    expect(
      quartoEngine.comments.list(
        quartoEngine.comments.resolve(shifted, key, true),
      ).open,
    ).toBe(0)
    expect(() => quartoEngine.comments.resolve(text, key, true)).toThrow()
    const code = "Use `alpha` here."
    expect(quartoEngine.comments.add(code, 5, 10, entry("c"))).toMatch(
      /^Use `alpha` here\.\n\[>> c\]\{/,
    )
  })

  it("puts a thread on nothing at the top, after front matter", () => {
    const text = "---\ntitle: Paper\n---\n\nFirst one.\n\nSecond one.\n"
    const added = quartoEngine.comments.add(text, 0, 0, entry("Overall?"))
    const lines = added.split("\n")
    expect(lines.slice(0, 4)).toEqual(["---", "title: Paper", "---", ""])
    expect(lines[4]).toMatch(/^\[>> Overall\?\]/)
    expect(lines.slice(5, 7)).toEqual(["", "First one."])
    expect(quartoEngine.comments.add("One.\n", 0, 0, entry("Hm?"))).toMatch(
      /^\[>> Hm\?\][^\n]*\n\nOne\.\n$/,
    )
    // Replies each go on a line of their own, read back with the thread,
    // which resolves and takes more in place
    const key = quartoEngine.comments.list(added).comments[0].id
    let replied = quartoEngine.comments.reply(added, key, entry("Yes."))
    replied = quartoEngine.comments.reply(replied, key, entry("OK."))
    const out = replied.split("\n")
    expect(out[5]).toMatch(/^\[>> Yes\.\]\{reply-to=/)
    expect(out[6]).toMatch(/^\[>> OK\.\]\{reply-to=/)
    expect(out.slice(7, 9)).toEqual(["", "First one."])
    const listed = quartoEngine.comments.list(replied).comments
    expect(listed.map((c) => c.comment)).toEqual(["Overall?", "Yes.", "OK."])
    expect(listed.filter((c) => c.parentId === null)).toHaveLength(1)
    const resolved = quartoEngine.comments.resolve(replied, key, true)
    expect(resolved.split("\n")).toHaveLength(out.length)
    expect(quartoEngine.comments.list(resolved).open).toBe(0)
    // But stay in a line that goes on, e.g., after a highlight
    const mid = quartoEngine.comments.add("A word here.\n", 2, 6, entry("Why?"))
    const midKey = quartoEngine.comments.list(mid).comments[0].id
    expect(
      quartoEngine.comments.reply(mid, midKey, entry("So.")).split("\n"),
    ).toHaveLength(2)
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
    const apply = (text: string, others: [string, string][] = []) => {
      const texts = new Map([["doc.qmd", text], ...others])
      const change = getQuartoSetupChange("doc.qmd", "doc.qmd", texts)
      if (change && "problem" in change) throw new Error(change.problem)
      return change
        ? text.slice(0, change.from) +
            change.insert +
            text.slice(change.to ?? change.from)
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
    // An unindented list keeps its indentation, and a flow list or a lone
    // filter is written again as a block list
    expect(apply("---\nfilters:\n- other.lua\ntitle: T\n---\n")).toBe(
      "---\nfilters:\n- at: pre-ast\n  path: calkit\n- other.lua\ntitle: T\n---\n",
    )
    const block =
      "filters:\n  - at: pre-ast\n    path: calkit\n  - a.lua\n  - b.lua\n"
    expect(apply("---\nfilters: [a.lua,\n  b.lua]\ntitle: T\n---\n")).toBe(
      `---\n${block}title: T\n---\n`,
    )
    expect(apply("---\nfilters: a.lua\n---\n")).toBe(
      "---\nfilters:\n  - at: pre-ast\n    path: calkit\n  - a.lua\n---\n",
    )
    // Not when it's listed already, here or for the project
    const listed = "---\nfilters:\n  - at: pre-ast\n    path: calkit\n---\n"
    expect(apply(listed)).toBe(listed)
    expect(apply("---\nfilters: [calkit]\n---\n")).toBe(
      "---\nfilters: [calkit]\n---\n",
    )
    expect(
      apply("Text.\n", [["paper/_quarto.yml", "filters:\n  - path: calkit\n"]]),
    ).toBe("Text.\n")
    // An include's component needs it in the document
    const texts = new Map([
      ["doc.qmd", "Text.\n"],
      ["part.qmd", "More.\n"],
    ])
    expect(getQuartoSetupChange("part.qmd", "doc.qmd", texts)).toMatchObject({
      path: "doc.qmd",
      from: 0,
    })
  })

  it("highlights only text with balanced markup", () => {
    expect(
      ["is *very", "*very important*", "very", 'say "hi', "fit_results"].map(
        isBalanced,
      ),
    ).toEqual([false, true, true, false, true])
    const text = "This is *very important* work.\n"
    const from = text.indexOf("is *")
    const added = quartoEngine.comments.add(text, from, from + 8, entry("Hm."))
    expect(added).toMatch(/^This is \*very important\* work\.\n\[>> Hm\.\]/)
  })

  it("writes values Calkit can read back", () => {
    const { syntax } = quartoEngine
    expect(syntax.value("my fit.json", "a", "{value:.1f} m/s")).toBe(
      '{{< ckvalue "my fit.json" a "{value:.1f} m/s" >}}',
    )
    expect(
      syntax.find(syntax.value("f.json", "k", 'say "x"'))[0],
    ).toMatchObject({ path: "f.json", key: "k" })
  })
})
