import assert from "node:assert/strict";
import test from "node:test";
import {
  classifyStaleStage,
  collapseStaleStageDetails,
  countStageIterations,
  dvcStageOutputPaths,
  expandDvcMatrix,
  expandIteratedPath,
  foldDvcStages,
  getCalkitStageName,
  getShownStageName,
  getStageIterationItems,
  parseGeneratedStageName,
  outputEntryPath,
  toDvcStr,
} from "../pipeline/core";

test("expandDvcMatrix produces the cartesian product, flattening nested values", () => {
  // Single arg (the common iterate_over case): one map per value.
  assert.deepEqual(expandDvcMatrix({ problem: ["zdt1", "zdt2"] }), [
    { problem: "zdt1" },
    { problem: "zdt2" },
  ]);
  // Multiple args: every combination, values stringified.
  assert.deepEqual(expandDvcMatrix({ problem: ["a"], seed: [1, 2] }), [
    { problem: "a", seed: "1" },
    { problem: "a", seed: "2" },
  ]);
  // Nested-dict values flatten to dotted keys.
  assert.deepEqual(expandDvcMatrix({ _arg0: [{ a: 1, b: 2 }] }), [
    { "_arg0.a": "1", "_arg0.b": "2" },
  ]);
  // At any depth, e.g., a site's row in a table's.
  assert.deepEqual(
    expandDvcMatrix({ _arg0: [{ site: { name: "A", lat: 1 }, n: 2 }] }),
    [{ "_arg0.site.name": "A", "_arg0.site.lat": "1", "_arg0.n": "2" }],
  );
  assert.deepEqual(
    dvcStageOutputPaths({
      matrix: {
        _arg0: [
          { site: { name: "A", lat: 1 }, n: 1 },
          { site: { name: "A", lat: 2 }, n: 1 },
        ],
      },
      outs: ["${item._arg0.site.name}-${item._arg0.site.lat}.csv"],
    }),
    ["A-1.csv", "A-2.csv"],
  );
  // An empty matrix yields a single empty combination.
  assert.deepEqual(expandDvcMatrix({}), [{}]);
  // A malformed (non-array) matrix value is skipped rather than throwing or
  // iterating a scalar's characters.
  assert.deepEqual(
    expandDvcMatrix({ bad: 5 as unknown as unknown[], problem: ["a"] }),
    [{ problem: "a" }],
  );
});

test("dvcStageOutputPaths expands matrix-templated outs into concrete files", () => {
  // Plain stage: outs returned as written, including object-form outs.
  assert.deepEqual(
    dvcStageOutputPaths({
      outs: ["results/summary.json", { "data/out.csv": { cache: false } }],
    }),
    ["results/summary.json", "data/out.csv"],
  );
  // iterate_over stage (mirrors xfo's benchmark): the ${item.*} template is
  // expanded once per matrix value.
  assert.deepEqual(
    dvcStageOutputPaths({
      outs: ["docs/paper/results/runs/${item.problem}.json"],
      matrix: { problem: ["zdt1", "zdt2", "vawt"] },
    }),
    [
      "docs/paper/results/runs/zdt1.json",
      "docs/paper/results/runs/zdt2.json",
      "docs/paper/results/runs/vawt.json",
    ],
  );
  // A non-templated out in a matrix stage is left untouched (no duplication).
  assert.deepEqual(
    dvcStageOutputPaths({
      outs: ["static/legend.json", "runs/${item.problem}.json"],
      matrix: { problem: ["a", "b"] },
    }),
    ["static/legend.json", "runs/a.json", "runs/b.json"],
  );
  // A stage iterating over a table is a foreach, with its body under do.
  assert.deepEqual(
    dvcStageOutputPaths({
      foreach: { "3-mm": { size: 3, unit: "mm" } },
      do: { outs: ["runs/${item.size}${item.unit}.json"] },
    }),
    ["runs/3mm.json"],
  );
  // No outs: empty list.
  assert.deepEqual(dvcStageOutputPaths({}), []);
});

test("getStageIterationItems names iterations like DVC and expands paths", () => {
  // Mirrors a mermaid stage iterating over one argument.
  const single = getStageIterationItems({
    matrix: { name: ["taxonomy", "evaluation"] },
  });
  assert.deepEqual(single, [
    { name: "taxonomy", values: { name: "taxonomy" } },
    { name: "evaluation", values: { name: "evaluation" } },
  ]);
  // Multiple arguments: every combination, named by values joined with "-".
  assert.deepEqual(
    getStageIterationItems({ matrix: { problem: ["a"], seed: [1, 2] } }),
    [
      { name: "a-1", values: { problem: "a", seed: "1" } },
      { name: "a-2", values: { problem: "a", seed: "2" } },
    ],
  );
  // A table row left in the matrix is named after its position.
  assert.deepEqual(
    getStageIterationItems({
      matrix: { _arg0: [{ size: 3, unit: "mm" }], seed: [1] },
    }),
    [{ name: "_arg00-1", values: { size: "3", unit: "mm", seed: "1" } }],
  );
  // A foreach keeps its item names.
  assert.deepEqual(
    getStageIterationItems({
      foreach: { "3-mm-1": { size: 3, unit: "mm", seed: 1 } },
      do: {},
    }),
    [{ name: "3-mm-1", values: { size: "3", unit: "mm", seed: "1" } }],
  );
  // A row's values are filled in by key, and its first stands for it.
  const sites = getStageIterationItems({
    foreach: { "A-1": { site: { name: "A", lat: 1.5 }, n: 1 } },
    do: { outs: ["${item.site.name}-${item.site.lat}.csv"] },
  });
  assert.deepEqual(sites, [
    {
      name: "A-1",
      values: { site: "A", "site.name": "A", "site.lat": "1.5", n: "1" },
    },
  ]);
  assert.deepEqual(expandIteratedPath("{site}/{site.lat}.csv", sites), [
    "A/1.5.csv",
  ]);
  assert.deepEqual(
    dvcStageOutputPaths({
      foreach: { "A-1": { site: { name: "A", lat: 1.5 }, n: 1 } },
      do: { outs: ["${item.site.name}-${item.site.lat}.csv"] },
    }),
    ["A-1.5.csv"],
  );
  // Not iterated, or no stage at all.
  assert.deepEqual(getStageIterationItems({ cmd: "echo" }), []);
  assert.deepEqual(getStageIterationItems(undefined), []);
  // Values are formatted as DVC formats them.
  assert.deepEqual(
    getStageIterationItems({ matrix: { tol: [1e-6], on: [true] } }),
    [{ name: "1e-06-true", values: { tol: "1e-06", on: "true" } }],
  );
  // Counted without listing them.
  assert.equal(
    countStageIterations({ matrix: { a: [1, 2, 3], b: [1, 2] } }),
    6,
  );
  assert.equal(countStageIterations({ foreach: { x: {}, y: {} }, do: {} }), 2);
  assert.equal(countStageIterations({ cmd: "echo" }), 0);
  assert.equal(countStageIterations(undefined), 0);
  // A templated path is filled in once per iteration; others stay as written,
  // as do braces that aren't an argument.
  assert.deepEqual(expandIteratedPath("figs/{name}.tex", single), [
    "figs/taxonomy.tex",
    "figs/evaluation.tex",
  ]);
  assert.deepEqual(expandIteratedPath("figs/main.tex", single), [
    "figs/main.tex",
  ]);
  assert.deepEqual(expandIteratedPath("figs/{other}/{name}.tex", single), [
    "figs/{other}/taxonomy.tex",
    "figs/{other}/evaluation.tex",
  ]);
  assert.deepEqual(expandIteratedPath("figs/{name}.tex", []), [
    "figs/{name}.tex",
  ]);
  // Iterations sharing a path list it once.
  assert.deepEqual(
    expandIteratedPath(
      "run.py",
      getStageIterationItems({ matrix: { n: [1, 2] } }),
    ),
    ["run.py"],
  );
});

test("toDvcStr formats values like Python's str", () => {
  const cases: [unknown, string][] = [
    [1e-6, "1e-06"],
    [1.5e-7, "1.5e-07"],
    [1e-100, "1e-100"],
    [0.0001, "0.0001"],
    [2.5, "2.5"],
    [10 ** 21, "1000000000000000000000"],
    [-3, "-3"],
    [true, "true"],
    [false, "false"],
    [null, "None"],
    ["a/b", "a/b"],
  ];
  for (const [value, expected] of cases) {
    assert.equal(toDvcStr(value), expected);
  }
});

test("classifyStaleStage attributes a script edit to the script row", () => {
  // Mirrors the adani plot-met-tower-wind-rose stage: editing its script makes
  // the script the modified dep and its outputs stale.
  const cls = classifyStaleStage(
    {
      modified_inputs: ["scripts/plot-met-tower-wind-rose.py"],
      modified_outputs: [],
      stale_outputs: [
        "figures/met-tower-wind-rose.png",
        "results/met-tower-wind-rose-stats.json",
      ],
      modified_command: false,
    },
    {
      scriptPath: "scripts/plot-met-tower-wind-rose.py",
      configuredInputs: ["data/met-tower/mast.xlsx"],
      envFilePaths: ["pyproject.toml", "uv.lock"],
    },
  );
  assert.equal(cls.scriptStale, true);
  assert.equal(cls.envStale, false);
  assert.equal(cls.commandModified, false);
  assert.equal(cls.staleOutputs.has("figures/met-tower-wind-rose.png"), true);
  // The declared input wasn't touched, and nothing falls through to "extra".
  assert.deepEqual(cls.extraModifiedInputs, []);
});

test("classifyStaleStage flags the environment when a lock file changed", () => {
  const cls = classifyStaleStage(
    { modified_inputs: ["uv.lock"], modified_command: false },
    {
      scriptPath: "scripts/run.py",
      envFilePaths: ["pyproject.toml", "uv.lock"],
    },
  );
  assert.equal(cls.envStale, true);
  assert.equal(cls.scriptStale, false);
  // The lock file is attributed to the environment, not surfaced as an input.
  assert.deepEqual(cls.extraModifiedInputs, []);
});

test("classifyStaleStage maps a notebook edit via its cleaned copy", () => {
  // calkit tracks the cleaned copy under .calkit/ as the DVC dep.
  const cls = classifyStaleStage(
    {
      modified_inputs: [".calkit/notebooks/cleaned/notebooks/explore.ipynb"],
    },
    { notebookPath: "notebooks/explore.ipynb" },
  );
  assert.equal(cls.notebookStale, true);
  // The internal cleaned path isn't surfaced as a stray "extra" input.
  assert.deepEqual(cls.extraModifiedInputs, []);
  // A subproject's cleaned copy is under its own .calkit
  const sub = classifyStaleStage(
    {
      modified_inputs: ["sub/.calkit/notebooks/cleaned/nb/explore.ipynb"],
    },
    { notebookPath: "sub/nb/explore.ipynb", projectDir: "sub" },
  );
  assert.equal(sub.notebookStale, true);
  assert.deepEqual(sub.extraModifiedInputs, []);
});

test("classifyStaleStage surfaces modified declared inputs and extra deps", () => {
  const cls = classifyStaleStage(
    {
      modified_inputs: [
        "data/in.csv", // a declared input
        "assessment/utils.py", // an auto-added module dep, not declared
      ],
      modified_outputs: ["data/out.parquet"],
      stale_outputs: ["data/out.parquet"],
    },
    {
      scriptPath: "scripts/process.py",
      configuredInputs: ["data/in.csv", "data/other.csv"],
      envFilePaths: ["pyproject.toml", "uv.lock"],
    },
  );
  assert.equal(cls.modifiedInputs.has("data/in.csv"), true);
  assert.equal(cls.modifiedInputs.has("data/other.csv"), false);
  assert.deepEqual(cls.extraModifiedInputs, ["assessment/utils.py"]);
  assert.equal(cls.modifiedOutputs.has("data/out.parquet"), true);
});

test("classifyStaleStage reports a changed command", () => {
  const cls = classifyStaleStage(
    { modified_command: true, modified_inputs: [] },
    { scriptPath: "scripts/run.py" },
  );
  assert.equal(cls.commandModified, true);
  assert.equal(cls.scriptStale, false);
});

test("outputEntryPath normalizes string and object-form deps/outs", () => {
  // Regression for #1031: object-form inputs/outputs (e.g. a dep written as
  // `- path: data.csv`, or an out carrying `cache: false`) reached path.join
  // as objects and crashed stage/notebook expansion. Every input/output row in
  // the sidebar routes through this helper, so both shapes must resolve to a
  // plain string path.
  assert.equal(outputEntryPath("data/raw.csv"), "data/raw.csv");
  assert.equal(outputEntryPath({ path: "data/raw.csv" }), "data/raw.csv");
  assert.equal(
    outputEntryPath({ path: "results/out.json", cache: false }),
    "results/out.json",
  );
});

test("stages compiling made are folded into the stage they're for", () => {
  assert.deepEqual(parseGeneratedStageName("run[a]"), ["run", "a"]);
  assert.deepEqual(parseGeneratedStageName("run[a[1]]"), ["run", "a[1]"]);
  assert.deepEqual(parseGeneratedStageName("run/detect-inputs"), [
    "run",
    undefined,
  ]);
  assert.deepEqual(parseGeneratedStageName("sub:run/detect-inputs"), [
    "sub:run",
    undefined,
  ]);
  assert.deepEqual(parseGeneratedStageName("a:b:run[x]"), ["a:b:run", "x"]);
  assert.deepEqual(parseGeneratedStageName("doc/fig[a]"), ["doc/fig", "a"]);
  for (const name of [
    "run",
    "run@a",
    "doc/fig",
    "run[]",
    "[a]",
    "run[a",
    "/detect-inputs",
    "sub:/detect-inputs",
    "run@T[K]",
    "run@a/detect-inputs",
  ]) {
    assert.equal(parseGeneratedStageName(name), undefined);
  }
  // Shown as an item, or as the stage, as calkit shows them
  assert.equal(getShownStageName("run[a]"), "run@a");
  assert.equal(getShownStageName("run/detect-inputs"), "run");
  assert.equal(getShownStageName("run@a"), "run@a");
  assert.equal(getCalkitStageName("run[a]"), "run");
  assert.equal(getCalkitStageName("sub:run/detect-inputs"), "sub:run");
  // An iterated stage's items' stages are one stage iterating over them,
  // and none detects a stage's inputs
  const folded = foldDvcStages({
    "run/detect-inputs": { cmd: "calkit detect stage-inputs run" },
    "run[a]": { cmd: "python run.py a", deps: ["run.py"], outs: ["a.csv"] },
    "run[b]": { cmd: "python run.py b", deps: ["run.py"], outs: ["b.csv"] },
    plot: { cmd: "python plot.py" },
  });
  assert.deepEqual(Object.keys(folded), ["run", "plot"]);
  assert.equal(countStageIterations(folded.run), 2);
  assert.deepEqual(dvcStageOutputPaths(folded.run), ["a.csv", "b.csv"]);
  assert.deepEqual(
    getStageIterationItems(folded.run).map((i) => i.values.item),
    ["a", "b"],
  );
  // The sidebar's stage is stale for all its items' reasons
  assert.deepEqual(
    collapseStaleStageDetails({
      "run@a": { modified_inputs: ["x.csv"] },
      "run@b": {
        modified_inputs: ["src/helper.py", "x.csv"],
        modified_command: true,
        stale_outputs: ["fig.png"],
      },
    }),
    {
      run: {
        stale_outputs: ["fig.png"],
        modified_inputs: ["x.csv", "src/helper.py"],
        modified_outputs: [],
        modified_command: true,
        always_run: false,
        is_subproject: false,
      },
    },
  );
});
