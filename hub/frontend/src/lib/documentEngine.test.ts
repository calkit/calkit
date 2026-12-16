import { describe, expect, it } from "vitest"

import { findSelection } from "./documentEngine"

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
})
