import assert from "node:assert/strict";
import test from "node:test";
import {
  BOX_WIDTH,
  getBlankLatexDocument,
  getCkSnippet,
  getDataPaths,
  getFigureScript,
  getLayout,
  getMissingNodes,
  getResultScript,
  getSlug,
  getTypedNumbers,
  getUnlinkedDocuments,
  getUpstreamGraph,
  getWrappedLines,
  insertIntoDocument,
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
      "import os",
      "",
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
      'os.makedirs("figures", exist_ok=True)',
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

test("insertIntoDocument shows a figure, table, or value in a document", () => {
  // A result is a script that saves named values
  assert.equal(
    getResultScript(["data/raw.csv", "data/runs"], "results/rate.json"),
    [
      "import json",
      "import os",
      "",
      "import pandas as pd",
      "",
      'df = pd.read_csv("data/raw.csv")',
      "# Input: data/runs",
      "",
      "# Calculate values here; a document can cite each by its name",
      "results = {",
      '    "n_rows": len(df),',
      "}",
      'os.makedirs("results", exist_ok=True)',
      'with open("results/rate.json", "w") as f:',
      "    json.dump(results, f, indent=2)",
      "",
    ].join("\n"),
  );
  assert.ok(!getResultScript([], "r.json").includes("pandas"));
  // Each kind is shown with its own command, by its path in the project
  const figure = getCkSnippet({ kind: "figure", path: "figures/fit_1.png" })!;
  assert.deepEqual(figure.split("\n").slice(2, 5), [
    "  \\ckfigure[width=\\linewidth]{figures/fit_1.png}",
    "  \\caption{}",
    "  \\label{fig:fit-1}",
  ]);
  assert.ok(
    getCkSnippet({ kind: "table", path: "results/t.tex" })!.includes(
      "\\cktable{results/t.tex}",
    ),
  );
  assert.equal(
    getCkSnippet({ kind: "value", path: "results/fit.json", key: "rate" }),
    "\\ckvalue{results/fit.json}{rate}",
  );
  // A notebook's value is cited by the notebook
  assert.equal(
    getCkSnippet({
      kind: "value",
      path: ".calkit/notebooks/outputs/nbs/fit.ipynb/values.json",
      key: "k",
    }),
    "\\ckvalue{nbs/fit.ipynb}{k}",
  );
  assert.equal(
    getCkSnippet({ kind: "dataset", path: "data/raw.csv" }),
    undefined,
  );
  const text = [
    "\\documentclass{article}",
    "\\usepackage{graphicx}",
    "\\begin{document}",
    "Intro.",
    "More.",
    "\\end{document}",
    "",
  ].join("\n");
  // At the end, with calkit.sty loaded after the other packages, and the
  // lines it's on to select
  const atEnd = insertIntoDocument(text, figure);
  const lines = atEnd.text.split("\n");
  assert.equal(lines[2], "\\usepackage{calkit}");
  assert.deepEqual([atEnd.startLine, atEnd.endLine], [7, 12]);
  assert.equal(lines[6], "");
  assert.equal(lines[7], "\\begin{figure}");
  assert.equal(lines[12], "\\end{figure}");
  assert.equal(lines[13], "");
  assert.equal(lines[14], "\\end{document}");
  // After the cursor's line, when it's in the body, and not loaded twice
  const again = insertIntoDocument(
    atEnd.text,
    "\\ckvalue{results/fit.json}{rate}",
    4,
  );
  assert.equal(again.text.split("\n")[5], "\\ckvalue{results/fit.json}{rate}");
  assert.deepEqual([again.startLine, again.endLine], [5, 5]);
  assert.equal(again.text.match(/usepackage\{calkit\}/g)!.length, 1);
  // A cursor in the preamble doesn't put it there
  assert.equal(insertIntoDocument(text, figure, 0).startLine, 7);
  // Line endings are kept, and a file a document inputs gets no package
  const windows = insertIntoDocument(text.replace(/\n/g, "\r\n"), figure);
  assert.ok(!/[^\r]\n/.test(windows.text));
  assert.equal(windows.startLine, atEnd.startLine);
  assert.equal(
    insertIntoDocument("Some text.\n", "\\ckvalue{a.json}{b}").text,
    "Some text.\n\n\\ckvalue{a.json}{b}",
  );
  // A blank document loads what it needs to show things, with its title
  const blank = getBlankLatexDocument("Rates & 50% more");
  assert.ok(blank.includes("\\usepackage{calkit}"));
  assert.ok(blank.includes("\\title{Rates \\& 50\\% more}"));
  assert.equal(
    insertIntoDocument(blank, "\\ckvalue{a.json}{b}").text.match(
      /usepackage\{calkit\}/g,
    )!.length,
    1,
  );
  // What a connection can be drawn into is a LaTeX document
  const boxes = getLayout({
    nodes: [
      { ...graph.nodes[0], path: "paper/main.tex" },
      { ...graph.nodes[1], path: "fit.py" },
    ],
    edges: [],
  }).boxes;
  assert.deepEqual(
    boxes.map((b) => !!b.accepts),
    [true, false],
  );
});

test("getUpstreamGraph keeps components and everything upstream", () => {
  const wider: ConnectionGraph = {
    ...graph,
    nodes: [
      ...graph.nodes,
      // Downstream of the paper's figure, and unrelated to the paper
      {
        id: "stage:slides",
        role: "component",
        kind: "presentation",
        label: "slides",
      },
      {
        id: "stage:slides:figures/fit.png",
        role: "input",
        kind: "figure",
        label: "fit.png",
        parent: "stage:slides",
      },
      {
        id: "stage:other",
        role: "component",
        kind: "script",
        label: "other.py",
        environment: "py",
      },
      {
        id: "other.csv",
        role: "output",
        kind: "dataset",
        label: "other.csv",
        parent: "stage:other",
      },
    ],
    edges: [
      ...graph.edges,
      { source: "figures/fit.png", target: "stage:slides:figures/fit.png" },
    ],
    environments: [
      { ...graph.environments![0], components: ["stage:fit", "stage:other"] },
      { id: "env:r", name: "r", kind: "renv", components: ["stage:other"] },
    ],
  };
  const paper = getUpstreamGraph(wider, ["stage:paper"]);
  // The paper, what it shows, and what makes that, with its own parts
  assert.deepEqual(
    paper.nodes.map((n) => n.id),
    graph.nodes.map((n) => n.id),
  );
  assert.deepEqual(paper.edges, graph.edges);
  // Where copies of it are, not where things are stored, and only the
  // environments and questions about what's kept
  assert.deepEqual(paper.systems?.map((s) => s.id), ["overleaf:paper"]);
  assert.deepEqual(paper.environments, [
    { ...graph.environments![0], components: ["stage:fit"] },
  ]);
  assert.deepEqual(
    paper.questions?.map((q) => [q.id, q.evidence, q.n_evidence]),
    [["question:0", ["figures/fit.png"], 1]],
  );
  // Upstream of the fit, there's only its data
  assert.deepEqual(
    getUpstreamGraph(wider, ["stage:fit"]).nodes.map((n) => n.id),
    ["stage:fit", "data/raw.csv", "figures/fit.png"],
  );
  assert.deepEqual(getUpstreamGraph(wider, ["gone"]).nodes, []);
});
