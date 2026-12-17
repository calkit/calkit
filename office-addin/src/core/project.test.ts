import { describe, expect, it } from "vitest";

import { getNames } from "./project";

describe("getNames", () => {
  it("names results as values, or none if a name is used for two files", () => {
    expect(
      getNames({
        results: [
          { name: "wake", path: "results/wake.json" },
          { path: "results/unnamed.json" },
          "not an entry",
        ],
      }),
    ).toEqual({ values: { wake: ["results/wake.json", null] } });
    expect(
      getNames({
        results: [
          { name: "w", path: "a.json" },
          { name: "w", path: "b.json" },
        ],
      }),
    ).toEqual({});
    expect(getNames({})).toEqual({ values: {} });
  });
});
