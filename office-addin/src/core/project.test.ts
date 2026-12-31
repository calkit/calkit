import { describe, expect, it } from "vitest";

import { getNames } from "./project";

describe("getNames", () => {
  it("reads names as documents do", () => {
    expect(
      getNames({
        figures: [{ path: "figures/fit.png", name: "fit" }],
        tables: [{ path: "data/cal.csv", name: "cal" }],
        results: [
          { path: "data/params.json", key: "n", name: "n-points" },
          { path: "results/all.json", name: "everything" },
          { path: "results/unnamed.json" },
          "not an entry",
        ],
        pipeline: {
          stages: {
            fit: {
              wdir: "sub",
              outputs: [
                "figures/plain.png",
                {
                  path: "fit.json",
                  kind: "result",
                  name: "fit-results",
                  values: [{ name: "fit-slope", key: "fit.slope" }],
                },
                // Naming values doesn't make it a result
                {
                  path: "other.json",
                  name: "other",
                  values: [{ name: "other-x", key: "x" }],
                },
              ],
            },
          },
        },
      }),
    ).toEqual({
      figure: { fit: ["figures/fit.png", null] },
      table: { cal: ["data/cal.csv", null] },
      value: {
        "fit-slope": ["sub/fit.json", "fit.slope"],
        "other-x": ["sub/other.json", "x"],
      },
      result: {
        "n-points": ["data/params.json", "n"],
        everything: ["results/all.json", null],
        "fit-results": ["sub/fit.json", null],
      },
    });
    expect(getNames({})).toEqual({});
  });
});
