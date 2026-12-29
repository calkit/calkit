import { describe, expect, it } from "vitest"
import { getPatchChanges } from "./patch"

describe("getPatchChanges", () => {
  it("splits a diff into its changes, placed in the changed file", () => {
    const patch = [
      "@@ -1,7 +1,7 @@",
      " # Title",
      " ",
      "-Teh first.",
      "+The first.",
      " ",
      " Kept.",
      "-Gone.",
      " Last of it.",
      "@@ -20,2 +19,4 @@ ## Later",
      " Before.",
      "+Added one.",
      "+Added two.",
      " After.",
      "\\ No newline at end of file",
    ].join("\n")
    expect(getPatchChanges(patch)).toEqual([
      { newStart: 3, oldLines: ["Teh first."], newLines: ["The first."] },
      // Only taken out, so where it would go back
      { newStart: 6, oldLines: ["Gone."], newLines: [] },
      { newStart: 20, oldLines: [], newLines: ["Added one.", "Added two."] },
    ])
    // A file's only line, and a file emptied, whose hunk has no lines of
    // its own to count from
    expect(getPatchChanges("@@ -1 +1 @@\n-teh\n+the")).toEqual([
      { newStart: 1, oldLines: ["teh"], newLines: ["the"] },
    ])
    expect(getPatchChanges("@@ -1,2 +0,0 @@\n-a\n-b")).toEqual([
      { newStart: 1, oldLines: ["a", "b"], newLines: [] },
    ])
  })
})
