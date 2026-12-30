import { describe, expect, test } from "vitest";

import {
  decodeFigure,
  getFigureChange,
  mayBeFigure,
  parseFigure,
  summarizeChanges,
  type PlotlyFigure,
} from "./plotly";

function encode(value: unknown): string {
  const text = typeof value === "string" ? value : JSON.stringify(value);
  return btoa(String.fromCharCode(...new TextEncoder().encode(text)));
}

describe("parseFigure", () => {
  test("tells a Plotly figure from other JSON", () => {
    expect(mayBeFigure("figures/Drag.JSON")).toBe(true);
    expect(mayBeFigure("figures/drag.json.dvc")).toBe(false);
    // As Plotly writes one
    const figure = parseFigure(
      '{"data": [{"type": "bar", "x": [1], "y": [2]}], "layout": {}}',
    );
    expect(figure?.data).toHaveLength(1);
    expect(figure?.layout).toEqual({});
    expect(figure).not.toHaveProperty("frames");
    // A figure with nothing plotted yet, and one with frames
    expect(parseFigure('{"data": [], "layout": {"title": "Empty"}}')).toEqual({
      data: [],
      layout: { title: "Empty" },
    });
    expect(
      parseFigure('{"data": [], "layout": {}, "frames": [{"name": "a"}]}')
        ?.frames,
    ).toEqual([{ name: "a" }]);
    // Traces alone are a figure if each names its type
    expect(parseFigure('{"data": [{"type": "scatter"}]}')?.layout).toEqual({});
    expect(
      parseFigure('{"data": [{"type": "scatter"}], "layout": null}')?.layout,
    ).toEqual({});
    // Results and other JSON, some of which also has `data`
    for (const text of [
      "",
      "not json",
      "[1, 2, 3]",
      '"data"',
      '{"r_squared": 0.98}',
      '{"data": [1, 2, 3], "layout": {}}',
      '{"data": {"x": [1]}, "layout": {}}',
      '{"data": [{"id": 1, "name": "sample"}]}',
      '{"data": []}',
      '{"data": [{"type": "bar"}], "layout": "wide"}',
      '{"layout": {"title": "No data"}}',
    ]) {
      expect(parseFigure(text), text).toBeNull();
    }
    // Text outside ASCII survives base64
    const decoded = decodeFigure(
      encode({ data: [], layout: { title: "Drag · α = 5°" } }),
    );
    expect(decoded?.layout.title).toBe("Drag · α = 5°");
    expect(decodeFigure("not base64!")).toBeNull();
    expect(decodeFigure(encode({ r_squared: 0.98 }))).toBeNull();
  });
});

describe("getFigureChange", () => {
  test("says which figures in Git a pull request added or changed", () => {
    const figure = { data: [{ type: "bar", y: [1, 2] }], layout: {} };
    const edited = { data: [{ type: "bar", y: [1, 3] }], layout: {} };
    const inGit = (value: unknown) => ({
      content: encode(value),
      storage: "git",
    });
    expect(getFigureChange(inGit(figure), null)).toBe("new");
    expect(getFigureChange(inGit(figure), inGit(figure))).toBeNull();
    expect(getFigureChange(inGit(edited), inGit(figure))).toBe("changed");
    // Declared at the base, but not made until this branch
    expect(getFigureChange(inGit(figure), { storage: "dvc" })).toBe("new");
    // Moved from DVC into Git
    expect(
      getFigureChange(inGit(figure), {
        content: encode(edited),
        url: "https://storage.example.com/data/ab/cdef",
        storage: "dvc",
      }),
    ).toBe("changed");
    // JSON a project calls a figure that Plotly didn't write
    expect(getFigureChange(inGit({ mark: "bar" }), null)).toBeNull();
    expect(
      getFigureChange(inGit({ mark: "bar" }), inGit({ mark: "line" })),
    ).toBeNull();
    // DVC outputs are compared as DVC outputs, and a figure that's
    // declared without having been made has nothing to show
    expect(
      getFigureChange({ content: encode(figure), storage: "dvc" }, null),
    ).toBeNull();
    expect(getFigureChange({ storage: "dvc" }, null)).toBeNull();
    expect(getFigureChange({ storage: "git" }, null)).toBeNull();
    // Large files come as links, signed differently each time, to copies
    // stored by content hash
    const stored = (hash: string, signature: string) => ({
      url: `https://storage.example.com/data/${hash}?sig=${signature}`,
      storage: "git",
    });
    expect(getFigureChange(stored("ab/cdef", "1"), null)).toBe("new");
    expect(
      getFigureChange(stored("ab/cdef", "1"), stored("ab/cdef", "2")),
    ).toBeNull();
    expect(
      getFigureChange(stored("ab/cdef", "1"), stored("12/3456", "1")),
    ).toBe("changed");
    // One that grew past the inline limit
    expect(getFigureChange(stored("ab/cdef", "1"), inGit(figure))).toBe(
      "changed",
    );
  });
});

describe("summarizeChanges", () => {
  test("names what changed between two versions of a figure", () => {
    const before: PlotlyFigure = {
      data: [
        { type: "bar", name: "Stars", x: ["a", "b"], y: [1, 2] },
        { type: "bar", name: "Forks", x: ["a", "b"], y: [3, 4] },
        { type: "bar", name: "Issues", x: ["a"], y: [5], marker: { color: 1 } },
        { type: "bar", name: "Comments", x: ["a"], y: [6] },
        { type: "scatter", name: "Accounts", x: [1], y: [7] },
      ],
      layout: {
        title: { text: "Engagement", x: 0 },
        xaxis: { title: { text: "Month" }, range: [0, 1] },
        yaxis: { title: "Events", type: "linear" },
        yaxis2: { tickformat: ",d" },
        font: { size: 13 },
      },
    };
    const after: PlotlyFigure = {
      data: [
        // A point added
        { type: "bar", name: "Stars", x: ["a", "b", "c"], y: [1, 2, 3] },
        // The same points, with one's value changed
        { type: "bar", name: "Forks", x: ["a", "b"], y: [3, 5] },
        // Only how it's drawn, with its attributes in another order
        { name: "Issues", type: "bar", marker: { color: 2 }, y: [5], x: ["a"] },
        // "Comments" is gone, and "Accounts" is another kind of trace
        { type: "bar", name: "Accounts", x: [1], y: [7] },
        { type: "scatter", name: "Pull requests", x: [1], y: [8] },
      ],
      layout: {
        title: { text: "Engagement on GitHub", x: 0 },
        xaxis: { title: { text: "Month" }, range: [0, 2] },
        yaxis: { title: { text: "Events per month" }, type: "log" },
        yaxis2: { tickformat: ",.1f" },
        font: { size: 14 },
      },
    };
    expect(summarizeChanges(before, after)).toEqual([
      '"Stars": 2 → 3 points',
      '"Forks": data changed',
      '"Issues": style changed',
      '"Accounts": scatter → bar',
      '"Pull requests" added',
      '"Comments" removed',
      'Title: "Engagement" → "Engagement on GitHub"',
      "x axis range changed",
      'y axis title: "Events" → "Events per month", linear → log',
      "y axis 2 changed",
      "Layout changed",
    ]);
    // The same figure written with its keys in another order
    expect(
      summarizeChanges(before, {
        layout: Object.fromEntries(Object.entries(before.layout).reverse()),
        data: before.data.map((trace) =>
          Object.fromEntries(Object.entries(trace).reverse()),
        ),
      }),
    ).toEqual([]);
    // Unnamed traces, and ones sharing a name, are matched by position,
    // and arrays written as bytes are counted by their type's size
    const points = (n: number) => ({
      dtype: "f8",
      bdata: btoa(String.fromCharCode(...new Uint8Array(8 * n))),
    });
    expect(
      summarizeChanges(
        {
          data: [
            { type: "scatter", y: points(4) },
            { type: "heatmap", z: [[1, 2]] },
          ],
          layout: {},
        },
        {
          data: [
            { type: "scatter", y: points(5) },
            {
              type: "heatmap",
              z: [
                [1, 2],
                [3, 4],
              ],
            },
            { type: "scatter", y: [1] },
          ],
          layout: { title: "Drag" },
        },
      ),
    ).toEqual([
      "Trace 1: 4 → 5 points",
      "Trace 2: data changed",
      "Trace 3 added",
      'Title: "" → "Drag"',
    ]);
  });
});
