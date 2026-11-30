import assert from "node:assert/strict";
import test from "node:test";
import {
  BOX_WIDTH,
  getLayout,
  getMissingNodes,
  getTypedNumbers,
} from "../connections/core";
import type { ConnectionGraph } from "../connections/core";

const graph: ConnectionGraph = {
  nodes: [
    {
      id: "stage:paper",
      role: "component",
      kind: "publication",
      label: "main.tex",
      system: "overleaf",
    },
    { id: "stage:fit", role: "component", kind: "script", label: "fit.py" },
    {
      id: "data/raw.csv",
      role: "source",
      kind: "dataset",
      label: "raw.csv",
      missing: true,
    },
    {
      id: "figures/fit.png",
      role: "output",
      kind: "figure",
      label: "fit.png",
      parent: "stage:fit",
    },
    {
      id: "stage:paper:figures/fit.png",
      role: "input",
      kind: "figure",
      label: "fit.png",
      parent: "stage:paper",
    },
    {
      id: "stage:paper:paper/setup.png",
      role: "input",
      kind: "figure",
      label: "setup.png",
      parent: "stage:paper",
      missing: true,
    },
    {
      id: "stage:paper:paper/main.tex:12:4",
      role: "input",
      kind: "typed-number",
      label: "0.42",
      parent: "stage:paper",
      path: "paper/main.tex",
      line: 12,
    },
  ],
  edges: [
    { source: "data/raw.csv", target: "stage:fit" },
    { source: "figures/fit.png", target: "stage:paper:figures/fit.png" },
  ],
};

test("getLayout puts components in columns, with rows and wires", () => {
  const layout = getLayout(graph);
  const box = (id: string) => layout.boxes.find((b) => b.id === id)!;
  // What's used is left of what uses it
  assert.ok(box("data/raw.csv").x < box("stage:fit").x);
  assert.ok(box("stage:fit").x < box("stage:paper").x);
  assert.equal(layout.nMissing, 2);
  assert.deepEqual(
    getMissingNodes(graph).map((n) => n.id),
    ["data/raw.csv", "stage:paper:paper/setup.png"],
  );
  // A document lists what it shows, then its typed numbers together
  const paper = box("stage:paper");
  assert.deepEqual(
    paper.rows.map((r) => [r.label, r.role, r.missing]),
    [
      ["fit.png", "input", false],
      ["setup.png", "input", true],
      ["1 typed number", "typed-numbers", false],
    ],
  );
  assert.equal(paper.nMissing, 1);
  assert.equal(getTypedNumbers(graph, "stage:paper").length, 1);
  // A wire runs from the row something's made in to the row showing it
  const wire = layout.wires.find((w) => w.source === "figures/fit.png")!;
  assert.equal(wire.target, "stage:paper:figures/fit.png");
  assert.equal(wire.x1, box("stage:fit").x + BOX_WIDTH);
  assert.equal(wire.x2, paper.x);
  assert.ok(wire.y2 > paper.rows[0].y && wire.y2 < paper.rows[1].y);
  // Collapsed, a component has no rows, and wires end at the boxes
  const collapsed = getLayout(graph, new Set(["stage:paper", "stage:fit"]));
  const small = collapsed.boxes.find((b) => b.id === "stage:paper")!;
  assert.deepEqual(small.rows, []);
  assert.equal(small.summary, "shows 2");
  assert.ok(small.height < paper.height);
  assert.deepEqual(
    collapsed.wires.map((w) => [w.source, w.target]),
    [
      ["data/raw.csv", "stage:fit"],
      ["stage:fit", "stage:paper"],
    ],
  );
  assert.deepEqual(getLayout({ nodes: [], edges: [] }).boxes, []);
});
