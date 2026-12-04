import { describe, expect, it } from "vitest"

import { formatProjectName, toBrowserPath, toRoutePath } from "./subprojects"

describe("subproject paths", () => {
  it("map a nested page to its name and back", () => {
    const cases: [string, string][] = [
      ["/o/paper/subprojects/figs", "/o/paper~figs"],
      [
        "/o/paper/subprojects/figs/files?path=a#b",
        "/o/paper~figs/files?path=a#b",
      ],
      [
        "/o/paper/subprojects/figs/subprojects/panel/pipeline",
        "/o/paper~figs~panel/pipeline",
      ],
    ]
    for (const [browser, route] of cases) {
      expect(toRoutePath(browser)).toBe(route)
      expect(toBrowserPath(route)).toBe(browser)
    }
    // An encoded separator is taken as one
    expect(toBrowserPath("/o/paper%7Efigs")).toBe("/o/paper/subprojects/figs")
  })

  it("leave other paths alone", () => {
    for (const path of [
      "/",
      "/o",
      "/o/paper",
      "/o/paper/files?path=subprojects/x",
      "/o/paper/subprojects",
      "/settings?tab=profile",
    ]) {
      expect(toRoutePath(path)).toBe(path)
      expect(toBrowserPath(path)).toBe(path)
    }
  })

  it("show a nested name with its superprojects", () => {
    expect(formatProjectName("paper~figs~panel")).toBe("paper › figs › panel")
    expect(formatProjectName("paper")).toBe("paper")
  })
})
