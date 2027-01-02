import assert from "node:assert/strict";
import test, { after } from "node:test";

// Create minimal vscode stub
const vscodeStub = {
  TreeItem: class TreeItem {
    label: string;
    collapsibleState: number;
    description?: string;
    iconPath?: any;
    command?: any;
    tooltip?: string;
    constructor(label: string, collapsibleState: number) {
      this.label = label;
      this.collapsibleState = collapsibleState;
    }
  },
  EventEmitter: class EventEmitter {
    event = {};
    fire() {}
  },
  ThemeIcon: class ThemeIcon {
    constructor(
      public readonly id: string,
      public readonly color?: any,
    ) {}
  },
  ThemeColor: class ThemeColor {
    constructor(public readonly id: string) {}
  },
  MarkdownString: class MarkdownString {
    supportHtml = false;
    constructor(public readonly value: string) {}
  },
  TreeItemCollapsibleState: {
    None: 0,
    Collapsed: 1,
    Expanded: 2,
  },
  Uri: {
    file: (f: string) => ({ fsPath: f, scheme: "file", path: f }),
  },
  Range: class Range {
    constructor(
      public readonly startLine: number,
      public readonly startCharacter: number,
      public readonly endLine: number,
      public readonly endCharacter: number,
    ) {}
  },
};

// Inject it into require cache before importing sidebar.ts
import * as Module from "node:module";
const originalRequire = (Module as any).prototype.require;
(Module as any).prototype.require = function (id: string) {
  if (id === "vscode") {
    return vscodeStub;
  }
  return originalRequire.apply(this, arguments);
};

// Restore the real require so the patch does not leak into other test files.
after(() => {
  (Module as any).prototype.require = originalRequire;
});

// Loaded via runtime require (not a static import) so it resolves AFTER the
// require patch above, regardless of TS import-hoisting.
const { CalkitSidebarProvider, SidebarItem } =
  require("../sidebar") as typeof import("../sidebar");

test("sidebar provider does not throw on object-form inputs in getStageProps", () => {
  const provider = new CalkitSidebarProvider();

  provider.refresh(
    "/workspace",
    {
      pipeline: {
        stages: {
          teststage: {
            kind: "command",
            inputs: ["plain.txt", { path: "data/raw.csv" } as any],
          },
        },
      },
    },
    undefined,
    new Set(),
  );

  // We can synthesize a stage item and pass it to getChildren.
  const stageItem = new SidebarItem(
    "teststage",
    vscodeStub.TreeItemCollapsibleState.None,
    "stage",
    "teststage",
  );
  const children = provider.getChildren(stageItem);

  assert.ok(Array.isArray(children));

  // Verify that an Input row for 'data/raw.csv' exists
  const hasRawCsv = children.some((c) => c.description === "data/raw.csv");
  assert.ok(hasRawCsv, "Should find input row with description data/raw.csv");
});

test("markdown stages nest the stages their blocks declare", () => {
  // The blocks live in the Markdown file, not calkit.yaml, so listing them
  // flat buries the one stage the user actually wrote
  const provider = new CalkitSidebarProvider();
  const findBeforeExpanding = new CalkitSidebarProvider();
  provider.refresh(
    "/workspace",
    {
      pipeline: {
        stages: {
          "README.md": { kind: "markdown" },
          other: { kind: "command", command: "echo hi" },
        },
      },
    } as never,
    {
      stages: {
        "README.md/analysis": { cmd: "python a.py" },
        "README.md/figure": { cmd: "python f.py" },
        other: { cmd: "echo hi" },
      },
    } as never,
    new Set(["README.md/figure"]),
  );
  findBeforeExpanding.refresh(
    "/workspace",
    {
      pipeline: { stages: { "README.md": { kind: "markdown" } } },
    } as never,
    {
      stages: { "README.md/pdf": { cmd: "calkit latex from-markdown" } },
    } as never,
    new Set(),
  );
  // A block's stage can be found, e.g., to reveal it from its output,
  // before its file's stage has been expanded
  const pdfItem = findBeforeExpanding.findStageItem("README.md/pdf");
  assert.equal(String(pdfItem?.label), "pdf");
  assert.equal(
    String(findBeforeExpanding.getParent(pdfItem!)?.label),
    "README.md",
  );

  const top = provider.getChildren(
    new SidebarItem("Pipeline", 1, "section-pipeline", "pipeline"),
  ) as InstanceType<typeof SidebarItem>[];
  const labels = top.map((i) => String(i.label)).sort();
  assert.deepEqual(labels, ["README.md", "other"]);

  // The Markdown stage reports its blocks' combined state
  const mdItem = top.find((i) => String(i.label) === "README.md");
  assert.equal(mdItem?.description, "stale");

  // Expanding it shows the blocks, labelled by name but keeping the full
  // stage name as the id so running them still works
  const children = provider.getChildren(mdItem) as InstanceType<
    typeof SidebarItem
  >[];
  assert.deepEqual(
    children.map((i) => [String(i.label), i.nodeId]),
    [
      ["analysis", "README.md/analysis"],
      ["figure", "README.md/figure"],
    ],
  );

  // And they point back at the Markdown stage, not the section
  assert.equal(provider.getParent(children[0])?.nodeId, "README.md");
});

test("stages compiling made for one are folded into it", () => {
  const provider = new CalkitSidebarProvider();
  provider.refresh(
    "/workspace",
    {
      pipeline: {
        stages: {
          sim: { kind: "python-script", script_path: "sim.py" },
          "README.md": { kind: "markdown" },
        },
      },
    } as never,
    {
      stages: {
        "sim/detect-inputs": { cmd: "calkit detect stage-inputs sim" },
        "sim[a]": { cmd: "python sim.py a", outs: ["listed/a.csv"] },
        "sim[b]": { cmd: "python sim.py b", outs: ["listed/b.csv"] },
        "README.md/fig": { cmd: "python f.py" },
        "README.md/fig/detect-inputs": { cmd: "calkit detect" },
      },
    } as never,
    new Set(["sim"]),
  );
  const top = provider.getChildren(
    new SidebarItem("Pipeline", 1, "section-pipeline", "pipeline"),
  ) as InstanceType<typeof SidebarItem>[];
  assert.deepEqual(top.map((i) => String(i.label)).sort(), [
    "README.md",
    "sim",
  ]);
  assert.equal(
    String(top.find((i) => i.label === "sim")?.description),
    "stale, 2 iterations",
  );
  const md = top.find((i) => String(i.label) === "README.md");
  const children = provider.getChildren(md) as InstanceType<
    typeof SidebarItem
  >[];
  assert.deepEqual(
    children.map((i) => i.nodeId),
    ["README.md/fig"],
  );
});

test("a stage with no markdown parent still shows its properties", () => {
  const provider = new CalkitSidebarProvider();
  provider.refresh(
    "/workspace",
    {
      pipeline: {
        stages: { plain: { kind: "python-script", script_path: "a.py" } },
      },
    } as never,
    { stages: { plain: { cmd: "python a.py" } } } as never,
    new Set(),
  );
  const item = new SidebarItem("plain", 1, "stage", "plain");
  const children = provider.getChildren(item) as InstanceType<
    typeof SidebarItem
  >[];
  // Properties, not nested stages
  assert.ok(children.every((c) => c.nodeKind !== "stage"));
});

test("questions show their H A V V row once checked, and their sign-offs", () => {
  const provider = new CalkitSidebarProvider();
  const by = { name: "Ada", email: "ada@example.org" };
  provider.refresh(
    "/workspace",
    {
      questions: [
        {
          question: "Does it work?",
          hypothesis: "It does.",
          approach: "Fit it.",
          answer: "It does.",
          evidence: [{ kind: "result", path: "results/fit.json" }],
          verifications: [{ by, date: "2026-10-04" }],
          validations: [{ by, date: "2026-10-04", notes: "Read it." }],
        },
        "Why?",
      ],
    },
    undefined,
    new Set(),
  );
  const section = new SidebarItem(
    "Questions",
    vscodeStub.TreeItemCollapsibleState.Expanded,
    "section-questions",
  );
  // Before the check arrives, questions render as before
  let [first, second] = provider.getChildren(section);
  assert.equal(first.description, undefined);
  assert.equal((first.iconPath as any).color, undefined);
  provider.setQuestionChecks([
    {
      index: 1,
      question: "Does it work?",
      answered: true,
      status: "ok",
      evidence: [{ path: "results/fit.json", stage: "fit" }],
      hypothesis: true,
      approach: true,
      verifications: [{ by: "Ada", date: "2026-10-04", status: "current" }],
      validations: [
        {
          by: "Ada",
          date: "2026-10-04",
          status: "stale",
          message: "the question was edited after it",
        },
      ],
      verification_status: "current",
      validation_status: "stale",
    },
    undefined,
  ]);
  [first, second] = provider.getChildren(section);
  assert.equal(first.description, "H A V V!");
  assert.equal((first.iconPath as any).color.id, "charts.orange");
  assert.equal((first.tooltip as any).supportHtml, true);
  assert.match((first.tooltip as any).value, /\*\*Validated\*\*: stale/);
  // A question with no check gets no row
  assert.equal(second.description, undefined);
  // The approach sits between the hypothesis and the answer, and each
  // sign-off is a row with its status
  const props = provider.getChildren(first);
  assert.deepEqual(
    props.map((p) => p.label),
    [
      "Hypothesis",
      "Approach",
      "Answer",
      "results/fit.json",
      "Verified",
      "Validated",
    ],
  );
  const [verified, validated] = props.slice(-2);
  assert.equal(verified.description, "Ada, 2026-10-04");
  assert.equal(validated.description, "Ada, 2026-10-04, stale");
  assert.equal(
    validated.tooltip,
    "Read it.\n\nthe question was edited after it",
  );
  assert.equal((validated.iconPath as any).id, "warning");
  // Evidence with no kind is a file, opened at the lines it cites, unless a
  // key makes it a result
  provider.refresh(
    "/workspace",
    {
      questions: [
        {
          question: "Where did it go wrong?",
          answer: "In the write-up.",
          evidence: [
            { path: "results/run/RESULTS.md", lines: "8-12" },
            { kind: null, path: "logs/agent.txt", lines: 3 },
            { path: "results/fit.json", key: "E" },
            { kind: "figure", path: "figures/fit.png" },
          ],
        },
      ],
    },
    undefined,
    new Set(),
  );
  const [question] = provider.getChildren(section);
  const evidence = provider.getChildren(question).slice(1);
  assert.deepEqual(
    evidence.map((e) => e.description),
    [
      "results/run/RESULTS.md, lines 8–12",
      "logs/agent.txt, line 3",
      "results/fit.json",
      "figures/fit.png",
    ],
  );
  assert.deepEqual(
    evidence.map((e) => (e.iconPath as any).id),
    ["file", "file", "graph", "file-media"],
  );
  const selection = evidence[0].command?.arguments?.[1].selection;
  assert.equal(selection.startLine, 7);
  assert.equal(selection.endLine, 11);
  assert.equal(evidence[2].command?.arguments?.length, 1);
});

test("an artifact someone created has an origin, wherever it's recorded", () => {
  const provider = new CalkitSidebarProvider();
  provider.refresh(
    "/workspace",
    {
      datasets: [{ path: "data/other.csv" }],
      figures: [{ path: "figures/drawn.svg", created_by: { name: "Sam" } }],
      // Recorded under misc, as the hub once did for data
      misc: [
        {
          path: "data/runs",
          created_by: [{ name: "Pat Lee", email: "pat@example.com" }],
        },
      ],
    },
    undefined,
    new Set(),
    undefined,
    [],
    ["figures/plot.png"],
    ["data/runs"],
  );
  // Only what says nothing of where it came from needs attention
  assert.equal(provider.getAttentionCount(), 2);
  const p = provider as any;
  const runs = p
    .getArtifactItems("datasets")
    .find(
      (i: { description?: string; label?: string; tooltip?: string }) =>
        i.description === "data/runs",
    );
  assert.equal(runs.tooltip, "data/runs — created by Pat Lee");
  const props = p.getArtifactProps("data/runs", "dataset");
  const created = props.find(
    (i: { description?: string; label?: string; tooltip?: string }) =>
      i.label === "Created by",
  );
  assert.equal(created.description, "Pat Lee");
  const other = p
    .getArtifactItems("datasets")
    .find(
      (i: { description?: string; label?: string; tooltip?: string }) =>
        i.description === "data/other.csv",
    );
  assert.equal(other.tooltip, "data/other.csv — no source defined");
});

test("rows of files with an app of their own are marked for its menu", () => {
  const provider = new CalkitSidebarProvider();
  provider.refresh(
    "/workspace",
    {
      presentations: [
        { path: "deck.pptx", title: "Deck", stage: "deck" },
        { path: "talk.pptx", title: "Talk" },
      ],
      datasets: [{ path: "runs.parquet", title: "Runs", stage: "deck" }],
      pipeline: {
        stages: {
          deck: {
            kind: "quarto",
            target_path: "deck.qmd",
            outputs: ["deck.pptx", "deck.json"],
          },
        },
      },
    } as never,
    undefined,
    new Set(),
  );
  const p = provider as any;
  const getContexts = (items: InstanceType<typeof SidebarItem>[]) =>
    Object.fromEntries(items.map((i) => [i.description, i.contextValue]));
  assert.deepEqual(getContexts(p.getArtifactItems("presentations")), {
    "deck.pptx": "presentation-app-file",
    "talk.pptx": "presentation-no-provenance-app-file",
  });
  assert.deepEqual(getContexts(p.getArtifactItems("datasets")), {
    "runs.parquet": "dataset",
  });
  const rows = getContexts(
    provider.getChildren(
      new SidebarItem("deck", 1, "stage", "deck"),
    ) as InstanceType<typeof SidebarItem>[],
  );
  assert.equal(rows["deck.pptx"], "stage-prop-app-file");
  assert.equal(rows["deck.json"], "stage-prop");
});

test("an export stage shows its source, opening slides in their app", () => {
  const provider = new CalkitSidebarProvider();
  provider.refresh(
    "/workspace",
    {
      pipeline: {
        stages: {
          slides: {
            kind: "pptx-export",
            source_path: "figures/setup.pptx",
            outputs: [{ path: "figures/setup.png", slide: 1 }],
          },
          chart: {
            kind: "mermaid-export",
            source_path: "figures/flow.mmd",
            outputs: ["figures/flow.png"],
          },
        },
      },
    } as never,
    undefined,
    new Set(),
  );
  const getSource = (name: string) =>
    (
      provider.getChildren(
        new SidebarItem(name, 1, "stage", name),
      ) as InstanceType<typeof SidebarItem>[]
    ).find((c) => c.label === "Source");
  const slides = getSource("slides");
  assert.equal(slides?.description, "figures/setup.pptx");
  assert.equal(slides?.command?.command, "calkit-vscode.openInApp");
  assert.equal(
    slides?.command?.arguments?.[0].fsPath,
    "/workspace/figures/setup.pptx",
  );
  // Text, edited here
  assert.equal(getSource("chart")?.command?.command, "vscode.open");
});
