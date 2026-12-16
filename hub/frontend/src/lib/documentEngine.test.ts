import { describe, expect, it } from "vitest"

import {
  findSelection,
  flattenValues,
  getLabel,
  getValueArgs,
} from "./documentEngine"

describe("findSelection", () => {
  it("finds rendered text in the source", () => {
    const source =
      "# Results\n\nThe rate is *very*\nlow. The rate is `low`.\n\nThe end."
    const at = (r: [number, number] | null) => r && source.slice(...r)
    // Across a line break and emphasis, and its second occurrence
    expect(at(findSelection(source, "is very low", 0))).toBe("is *very*\nlow")
    expect(at(findSelection(source, "rate is low", 1))).toBe("rate is `low")
    expect(findSelection(source, "The rate", 1)?.[0]).toBe(
      source.lastIndexOf("The rate"),
    )
    // Past the last, the last; not there, or nothing selected, nothing
    expect(findSelection(source, "The rate", 5)?.[0]).toBe(
      source.lastIndexOf("The rate"),
    )
    expect(findSelection(source, "high", 0)).toBeNull()
    expect(findSelection(source, "  \n", 0)).toBeNull()
    // Regex characters are taken literally
    expect(findSelection("a (b) c", "(b)", 0)).toEqual([2, 5])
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
