import { describe, expect, it } from "vitest"

import { apiUrl } from "../../lib/core"
import { getDownloadUrl, inferKindFromPath } from "./SelectedItemInfo"

describe("inferKindFromPath", () => {
  it("detects results as the Results page does", () => {
    // Object-like files under a results folder, at any depth
    expect(inferKindFromPath("results/sup.json")).toBe("result")
    expect(inferKindFromPath("analysis/results/fit.yml")).toBe("result")
    // Rows are a table, not a result
    expect(inferKindFromPath("analysis/results/fit.csv")).toBeUndefined()
    expect(inferKindFromPath("result/summary.yaml")).toBe("result")
    // Or named results anywhere
    expect(inferKindFromPath("results.json")).toBe("result")
    expect(inferKindFromPath("sim/results.toml")).toBe("result")
    // But not a figure, a config, or something hidden
    expect(inferKindFromPath("results/plot.png")).toBe("figure")
    expect(inferKindFromPath("config/settings.json")).toBeUndefined()
    expect(inferKindFromPath(".cache/results/x.json")).toBeUndefined()
    // Other kinds are unchanged
    expect(inferKindFromPath("figures/plot.json")).toBe("figure")
    expect(inferKindFromPath("paper/main.pdf")).toBe("publication")
    expect(inferKindFromPath("notebooks/a.ipynb")).toBe("notebook")
  })
})

describe("getDownloadUrl", () => {
  it("links to a file's download at a branch or commit", () => {
    const base = `${apiUrl}/projects/ada/dye/download`
    expect(getDownloadUrl("ada", "dye", "data/run 1+2.csv", "1a2b3c")).toBe(
      `${base}/data/run%201%2B2.csv?ref=1a2b3c`,
    )
    expect(getDownloadUrl("ada", "dye", "starter.zip", "review/1")).toBe(
      `${base}/starter.zip?ref=review%2F1`,
    )
    // With no ref, it's the latest on the default branch
    expect(getDownloadUrl("ada", "dye", "starter.zip")).toBe(
      `${base}/starter.zip`,
    )
  })
})
