import { describe, expect, it } from "vitest"

import {
  findSelection,
  flattenValues,
  getComponentUrls,
  getLabel,
  getRenderProblems,
  getThreadKeys,
  getValueArgs,
  quoteValueArg,
} from "./documentEngine"

describe("getRenderProblems", () => {
  it("finds where a render's error points", () => {
    const error = [
      "Error: Parse error",
      "   ╭─[ paper/paper.qmd:8:20 ]",
      "   │",
      " 8 │ Sure, this is from `someone",
      "   │                    ┬  ",
      "   │                    ╰── unexpected character or token here",
      "───╯",
      "\x1b[31mError[E1]:\x1b[0m Unknown shortcode",
      "   ╭─[ paper/intro.qmd:2:1 ]",
      "───╯",
    ].join("\n")
    expect(getRenderProblems(error)).toEqual([
      {
        path: "paper/paper.qmd",
        line: 8,
        column: 20,
        message: "Parse error: unexpected character or token here",
      },
      {
        path: "paper/intro.qmd",
        line: 2,
        column: 1,
        message: "Unknown shortcode",
      },
    ])
    // One that names no place has none
    expect(getRenderProblems("TypeError: x is undefined")).toEqual([])
    expect(getRenderProblems("")).toEqual([])
  })
})

describe("findSelection", () => {
  it("finds rendered text in the source", () => {
    const source =
      "# Results\n\nThe rate is *very*\nlow. The rate is `low`.\n\nThe end."
    const at = (r: [number, number] | null) => r && source.slice(...r)
    // Across a line break and emphasis, and its second occurrence
    expect(at(findSelection(source, "is very low", 0))).toBe("is *very*\nlow")
    expect(at(findSelection(source, "rate is low", 0))).toBe("rate is `low")
    expect(findSelection(source, "The rate", 1)?.[0]).toBe(
      source.lastIndexOf("The rate"),
    )
    // Past the last, not there, or nothing selected, nothing
    expect(findSelection(source, "The rate", 5)).toBeNull()
    expect(findSelection(source, "high", 0)).toBeNull()
    expect(findSelection(source, "  \n", 0)).toBeNull()
    // Regex characters are taken literally
    expect(findSelection("a (b) c", "(b)", 0)).toEqual([2, 5])
    // Smart punctuation from plain, and across a link's target
    const plain = 'It\'s a "test" -- see [the docs](https://x.org) here...'
    const find = (t: string) => {
      const r = findSelection(plain, t, 0)
      return r && plain.slice(...r)
    }
    expect(find("It’s a “test” – see the docs here…")).toBe(plain)
    expect(find("docs here")).toBe("docs](https://x.org) here")
    // Never in front matter, e.g., a title the page shows
    const titled = "---\ntitle: Results\n---\n\nResults are in.\n"
    expect(findSelection(titled, "Results", 0)).toBeNull()
    expect(findSelection(titled, "Results", 1)?.[0]).toBe(
      titled.lastIndexOf("Results"),
    )
  })

  it("labels files, reads value arguments, and lists results' values", () => {
    expect(getLabel("fig", "figures/Fit_Results v2.png")).toBe(
      "fig-fit-results-v2",
    )
    expect(getLabel("tbl", "_.csv")).toBe("tbl-1")
    expect(getValueArgs('"my results.json" fit.slope .2f')).toEqual({
      path: "my results.json",
      key: "fit.slope",
    })
    expect(getValueArgs('key=rmse src="m.json"')).toEqual({
      path: "m.json",
      key: "rmse",
    })
    // By name as Calkit reads it, quoted with spaces
    expect(getValueArgs("name=fit key='a b'")).toEqual({
      path: "fit",
      key: "a b",
    })
    expect(getValueArgs('path="my results.json" key=x')).toEqual({
      path: "my results.json",
      key: "x",
    })
    // Written so they read back
    expect(
      ["a.json", "my fit.json", "{value:.1f} m/s", 'say "x"', "k=v"].map(
        quoteValueArg,
      ),
    ).toEqual([
      "a.json",
      '"my fit.json"',
      '"{value:.1f} m/s"',
      "'say \"x\"'",
      '"k=v"',
    ])
    expect(() => quoteValueArg(`it's "x"`)).toThrow()
    // Threads without IDs keyed by what they say, numbered when the same
    const entry = { author: "A", text: "Hm." }
    const keys = getThreadKeys([
      { id: "c-1" },
      { id: null, entry },
      { id: null, entry },
    ])
    expect(keys[0]).toBe("c-1")
    expect(keys[2]).toBe(`${keys[1]}:1`)
    expect(getThreadKeys([{ id: null, entry }])[0]).toBe(keys[1])
    expect(
      flattenValues({
        n: 400,
        fit: { slope: 2.5, ok: true },
        xs: [1],
        z: null,
      }),
    ).toEqual([
      ["n", 400],
      ["fit.slope", 2.5],
      ["fit.ok", true],
    ])
  })
})

describe("getComponentUrls", () => {
  it("says where the hub found what a document names", () => {
    // By name or by path, relative to the document, leaving out values
    // and anything the hub gave no place for
    expect(
      getComponentUrls({
        components: {
          fit: { kind: "figure", url: "../../figures/fit.png" },
          "figures/sine.png": { url: "../../figures/sine.png" },
          missing: { kind: "table" },
        },
        values: { "results/fit.json:rmse": {} },
      }),
    ).toEqual({
      fit: "../../figures/fit.png",
      "figures/sine.png": "../../figures/sine.png",
    })
    expect(getComponentUrls(null)).toEqual({})
  })
})
