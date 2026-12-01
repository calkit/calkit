import assert from "node:assert/strict";
import test from "node:test";
import {
  BOX_WIDTH,
  getDataPaths,
  getFigureScript,
  getLayout,
  getMissingNodes,
  getSlug,
  getTypedNumbers,
  getUnlinkedDocuments,
  getWrappedLines,
} from "../connections/core";
import type { ConnectionGraph } from "../connections/core";

const graph: ConnectionGraph = {
  nodes: [
    {
      id: "stage:paper",
      role: "component",
      kind: "publication",
      label: "main.tex",
    },
    {
      id: "stage:fit",
      role: "component",
      kind: "script",
      label: "fit.py",
      environment: "py",
    },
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
      storage: "dvc",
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
  systems: [
    {
      id: "overleaf:paper",
      kind: "overleaf",
      role: "copy",
      url: "https://overleaf.com/project/1",
      components: ["stage:paper"],
      n_files_to_push: 2,
    },
    {
      id: "hub",
      kind: "calkit-hub",
      role: "storage",
      storages: ["git", "dvc"],
      commands: ["calkit push"],
    },
    { id: "git", kind: "github", role: "storage", via: "hub" },
    { id: "dvc:s3", kind: "dvc", role: "storage", via: "hub" },
  ],
  questions: [
    {
      id: "question:0",
      question: "How fast does the dye fade at each temperature we measured?",
      answer: "Fast.",
      answered: true,
      n_evidence: 2,
      evidence: ["figures/fit.png", "gone.png"],
    },
    { id: "question:1", question: "Does it scale?" },
  ],
  environments: [
    {
      id: "env:py",
      name: "py",
      kind: "slurm",
      remote: true,
      components: ["stage:fit"],
    },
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
  // Overleaf is a frame right of the project, around a copy of the paper
  // listing what it shows, tied to the original
  const frame = layout.frames.find((f) => f.role === "copy")!;
  const copy = box("overleaf:paper|stage:paper");
  assert.equal(frame.kind, "overleaf");
  assert.equal(copy.frame, "overleaf:paper");
  assert.ok(frame.x > paper.x + BOX_WIDTH);
  assert.ok(copy.x > frame.x && copy.y > frame.y);
  assert.ok(copy.y + copy.height < frame.y + frame.height);
  assert.ok(layout.width > frame.x + frame.width);
  assert.deepEqual(
    copy.rows.map((r) => [r.id, r.missing]),
    [
      ["overleaf:paper|stage:paper:figures/fit.png", false],
      ["overleaf:paper|stage:paper:paper/setup.png", true],
    ],
  );
  const sync = layout.wires.find((w) => w.sync)!;
  assert.deepEqual([sync.source, sync.target], ["stage:paper", copy.id]);
  // With what's waiting to go there
  assert.deepEqual([sync.label, sync.pending], ["2 to push", true]);
  // The project is a frame around everything in it, tied to its storage,
  // which is under the systems with copies
  const project = layout.frames.find((f) => f.role === "project")!;
  for (const id of ["data/raw.csv", "stage:fit", "stage:paper"]) {
    assert.ok(box(id).x > project.x && box(id).y > project.y);
    assert.ok(box(id).x + BOX_WIDTH < project.x + project.width);
    assert.ok(box(id).y + box(id).height < project.y + project.height);
  }
  const storage = layout.frames.find((f) => f.role === "storage")!;
  assert.deepEqual(storage.commands, ["calkit push"]);
  assert.ok(storage.y > frame.y + frame.height);
  assert.ok(storage.y + storage.height <= project.y + project.height);
  const stores = layout.wires.filter((w) => w.store);
  assert.deepEqual(
    stores.map((w) => [w.source, w.target]),
    [
      ["project", "hub"],
      ["hub", "git"],
      ["hub", "dvc:s3"],
    ],
  );
  assert.equal(stores[0].x1, project.x + project.width);
  // What the hub passes things on to is right of it, one under another
  const frameAt = (id: string) => layout.frames.find((f) => f.id === id)!;
  assert.ok(frameAt("git").x > storage.x + storage.width);
  assert.equal(frameAt("git").y, storage.y);
  assert.ok(frameAt("dvc:s3").y > frameAt("git").y + frameAt("git").height);
  assert.ok(layout.width > frameAt("git").x + frameAt("git").width);
  assert.ok(layout.height > frameAt("dvc:s3").y + frameAt("dvc:s3").height);
  // What's kept there is marked on the row it's made in
  assert.equal(box("stage:fit").rows[0].storage, "dvc");
  // An environment is a frame around the components that run in it
  const env = layout.frames.find((f) => f.role === "environment")!;
  assert.deepEqual([env.label, env.kind, env.remote], ["py", "slurm", true]);
  const fit = box("stage:fit");
  assert.equal(fit.environment, "env:py");
  assert.ok(env.x < fit.x && env.y < fit.y);
  assert.ok(env.y + env.height > fit.y + fit.height);
  // Questions are above the components, wrapped, with evidence that's drawn
  assert.deepEqual(getWrappedLines("a bb ccc dddd", 5, 2), [
    "a bb",
    "ccc\u2026",
  ]);
  const [asked, open] = layout.questions;
  assert.deepEqual(asked.lines, [
    "How fast does the dye fade at",
    "each temperature we measured?",
  ]);
  assert.deepEqual(asked.evidence, ["figures/fit.png"]);
  assert.deepEqual([asked.answered, asked.nEvidence], [true, 2]);
  assert.deepEqual([open.answered, open.nEvidence], [false, 0]);
  assert.ok(asked.y > project.y && asked.y + asked.height < fit.y);
  assert.ok(open.x > asked.x);
  // Collapsed, a component has no rows, and wires end at the boxes
  const collapsed = getLayout(graph, new Set(["stage:paper", "stage:fit"]));
  const small = collapsed.boxes.find((b) => b.id === "stage:paper")!;
  assert.deepEqual(small.rows, []);
  // Evidence in a folded component is the component
  assert.deepEqual(collapsed.questions[0].evidence, ["stage:fit"]);
  assert.equal(small.summary, "shows 2");
  assert.ok(small.height < paper.height);
  assert.deepEqual(
    collapsed.wires
      .filter((w) => !w.sync && !w.store)
      .map((w) => [w.source, w.target]),
    [
      ["data/raw.csv", "stage:fit"],
      ["stage:fit", "stage:paper"],
    ],
  );
  // A LaTeX document with no copy anywhere gets a place to link one
  const unlinked: ConnectionGraph = {
    nodes: [{ ...graph.nodes[0], path: "paper/main.tex" }],
    edges: [],
  };
  assert.deepEqual(
    getUnlinkedDocuments(unlinked).map((n) => n.id),
    ["stage:paper"],
  );
  const link = getLayout(unlinked).frames.find((f) => f.role === "link")!;
  assert.deepEqual([link.id, link.label], ["link:stage:paper", "main.tex"]);
  assert.ok(link.x > getLayout(unlinked).boxes[0].x + BOX_WIDTH);
  assert.deepEqual(
    getUnlinkedDocuments({ ...unlinked, systems: graph.systems }),
    [],
  );
  const empty = getLayout({ nodes: [], edges: [] });
  assert.deepEqual([empty.boxes, empty.frames, empty.width], [[], [], 0]);
});

test("getFigureScript starts a figure from the data selected for it", () => {
  assert.equal(
    getSlug("Decay rate vs. temperature!"),
    "decay-rate-vs-temperature",
  );
  assert.equal(getSlug("  "), "figure");
  // Data is what's named or declared as it, once per path, not values in it
  assert.deepEqual(
    getDataPaths({
      nodes: [
        ...graph.nodes,
        {
          id: "results/fit.json",
          role: "output",
          kind: "file",
          label: "fit.json",
          path: "results/fit.json",
        },
        {
          id: "results/fit.json#rate",
          role: "output",
          kind: "value",
          label: "rate",
          path: "results/fit.json",
          key: "rate",
        },
        {
          id: "data/raw.csv",
          role: "source",
          kind: "dataset",
          label: "raw.csv",
          path: "data/raw.csv",
        },
      ],
      edges: [],
    }),
    ["results/fit.json", "data/raw.csv"],
  );
  // Each table is loaded, anything else named, and the plot saved
  assert.equal(
    getFigureScript(
      ["data/raw.csv", "data/runs", "data/more.h5"],
      "figures/decay.png",
    ),
    [
      "import matplotlib.pyplot as plt",
      "import pandas as pd",
      "",
      'df = pd.read_csv("data/raw.csv")',
      "# Input: data/runs",
      'df2 = pd.read_hdf("data/more.h5")',
      "",
      "fig, ax = plt.subplots(figsize=(5, 3.5))",
      "# Select the columns to plot; df.columns lists them",
      "df.plot(ax=ax)",
      "fig.tight_layout()",
      'fig.savefig("figures/decay.png", dpi=150)',
      "",
    ].join("\n"),
  );
  assert.ok(
    getFigureScript([], "figures/a.png").includes(
      "# Load the data and plot it here",
    ),
  );
});
