import { describe, expect, it } from "vitest";

import { getNames, getParameters } from "./project";

describe("getNames", () => {
  it("names results, or none if a name is used for two files", () => {
    expect(
      getNames({
        results: [
          { name: "wake", path: "results/wake.json" },
          { path: "results/unnamed.json" },
          "not an entry",
        ],
      }),
    ).toEqual({ result: { wake: ["results/wake.json", null] } });
    expect(
      getNames({
        results: [
          { name: "w", path: "a.json" },
          { name: "w", path: "b.json" },
        ],
      }),
    ).toEqual({});
    expect(getNames({})).toEqual({ result: {} });
  });
});

describe("getParameters", () => {
  const info = {
    parameters: {
      n: 3,
      speeds: [{ kind: "range", start: 0, stop: 6, step: 2 }, 10],
      steps: [{ range: { start: 0, stop: 0.3, step: 0.1 } }],
    },
    pipeline: {
      stages: {
        fit: {
          kind: "jupyter-notebook",
          parameters: { n_runs: "{n}", label: "fast" },
        },
        plot: { kind: "python-script" },
      },
    },
  };

  it("expands ranges, and fills in a notebook stage's from the project's", () => {
    expect(getParameters(info)).toEqual({
      n: 3,
      speeds: [0, 2, 4, 10],
      steps: [0, 0.1, 0.2],
    });
    expect(getParameters(info, "fit")).toEqual({ n_runs: 3, label: "fast" });
    expect(() => getParameters(info, "plot")).toThrow("no parameters of");
    expect(() => getParameters(info, "nope")).toThrow("no stage 'nope'");
    expect(getParameters({})).toEqual({});
  });
});
