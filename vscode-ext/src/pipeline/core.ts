import type { DvcStage, StaleStageDetail } from "../types";

// Pure helpers (no vscode imports) for resolving pipeline stage outputs, so they
// can be unit-tested under plain `node --test` (where the `vscode` module is
// absent). The crux is iterate_over (DVC "matrix") stages: calkit writes their
// deps/outs templated with `${item.*}` placeholders plus a `matrix` of values,
// so the literal templated path never exists on disk and the concrete
// per-iteration files would otherwise go unrecognized as pipeline outputs.

// Expand a DVC `matrix` into the list of concrete `${item.*}` substitution maps,
// one per cartesian-product combination. Mirrors calkit's `_expand_matrix` in
// calkit/pipeline/core.py, including flattening nested-dict values (produced by
// list-of-lists iterations) into dotted "parent.child" keys.
export function expandDvcMatrix(
  matrix: Record<string, unknown[]>,
): Record<string, string>[] {
  let combos: Record<string, unknown>[] = [{}];
  for (const [key, values] of Object.entries(matrix)) {
    // calkit always writes matrix values as arrays, but a hand-edited dvc.yaml
    // could hold a scalar (which would iterate characters) or a non-iterable
    // (which would throw); skip anything that isn't an array so a malformed
    // file can't break the sidebar render.
    if (!Array.isArray(values)) {
      continue;
    }
    const next: Record<string, unknown>[] = [];
    for (const combo of combos) {
      for (const value of values) {
        next.push({ ...combo, [key]: value });
      }
    }
    combos = next;
  }
  return combos.map((combo) => flattenItem(combo));
}

// An item's values by their full names, e.g., `_arg0.site.lat`, as a stage
// refers to them as `${item._arg0.site.lat}`. Mirrors calkit's
// `_flatten_item`: a nested-dict value substitutes by its keys, at any depth,
// and any other value is a scalar substituting `${item.key}`.
function flattenItem(
  item: Record<string, unknown>,
  prefix = "",
): Record<string, string> {
  const flat: Record<string, string> = {};
  for (const [key, value] of Object.entries(item)) {
    if (value !== null && typeof value === "object") {
      Object.assign(
        flat,
        flattenItem(value as Record<string, unknown>, `${prefix}${key}.`),
      );
    } else {
      flat[`${prefix}${key}`] = toDvcStr(value);
    }
  }
  return flat;
}

// A value as DVC writes it into a templated string, e.g., `1e-06` rather than
// JavaScript's `0.000001`. Mirrors `to_str` in dvc/parsing/interpolate.py,
// which uses Python's `str`. A float with no fractional part, e.g., `1.0`,
// reads back from YAML as an integer, so it formats as `1`.
export function toDvcStr(value: unknown): string {
  if (typeof value === "boolean") {
    return value ? "true" : "false";
  }
  if (value === null) {
    return "None";
  }
  if (typeof value === "number" && Number.isFinite(value)) {
    if (Number.isInteger(value)) {
      return BigInt(value).toString();
    }
    // Python switches to exponents below 1e-4 and pads them to two digits
    if (Math.abs(value) < 1e-4) {
      return value
        .toExponential()
        .replace(
          /e([+-])(\d+)$/,
          (_, sign: string, exp: string) => `e${sign}${exp.padStart(2, "0")}`,
        );
    }
  }
  return String(value);
}

// Substitute one matrix combination's `${item.*}` placeholders into a template.
function applyMatrixItem(
  template: string,
  item: Record<string, string>,
): string {
  let result = template;
  for (const [variable, value] of Object.entries(item)) {
    result = result.split(`\${item.${variable}}`).join(value);
  }
  return result;
}

// The concrete output paths declared by a DVC stage. A plain stage returns its
// `outs` as written; an iterate_over stage has its templated `outs` expanded
// into one concrete path per iteration so the real files---rather than a
// single non-existent templated path---are recognized as pipeline outputs.
// Calkit writes an iterate_over stage as a `matrix`, or as a `foreach` over
// named items with its body under `do` when it iterates over a table.
export function dvcStageOutputPaths(stage: DvcStage): string[] {
  const foreach = getForeachItems(stage);
  const body = foreach ? stage.do ?? {} : stage;
  const rawPaths = (body.outs ?? []).flatMap((out) =>
    typeof out === "string" ? [out] : Object.keys(out),
  );
  const matrix = stage.matrix as Record<string, unknown[]> | undefined;
  const items = foreach
    ? Object.values(foreach).map(stringifyValues)
    : matrix && Object.keys(matrix).length > 0
    ? expandDvcMatrix(matrix)
    : undefined;
  if (!items) {
    return rawPaths;
  }
  return rawPaths.flatMap((p) =>
    p.includes("${item.") ? items.map((item) => applyMatrixItem(p, item)) : [p],
  );
}

// A `foreach` stage's items by name, or undefined if it isn't one.
function getForeachItems(
  stage: DvcStage,
): Record<string, Record<string, unknown>> | undefined {
  const foreach = stage.foreach;
  if (!foreach || typeof foreach !== "object" || Array.isArray(foreach)) {
    return undefined;
  }
  return foreach as Record<string, Record<string, unknown>>;
}

// An item's values as DVC fills them in. A row's values, e.g., a site's, are
// filled in by key, e.g., `${item.site.lat}`, and stand for its first value
// alone, as `{site}` does in calkit.yaml.
function stringifyValues(
  values: Record<string, unknown> | undefined,
): Record<string, string> {
  const result: Record<string, string> = {};
  for (const [key, value] of Object.entries(values ?? {})) {
    if (value !== null && typeof value === "object") {
      const row = value as Record<string, unknown>;
      const first = Object.values(row)[0];
      result[key] = first === undefined ? "" : toDvcStr(first);
      Object.assign(result, flattenItem(row, `${key}.`));
    } else {
      result[key] = toDvcStr(value);
    }
  }
  return result;
}

// One iteration of an iterate_over stage.
export interface StageIterationItem {
  // What DVC calls it, after the "@" in "stage@item"
  name: string;
  // Each argument's value, by the name calkit.yaml gives it
  values: Record<string, string>;
}

// The iterations of a stage in the compiled dvc.yaml, named as DVC names them.
// Mirrors calkit's `get_iteration_items`: a matrix item is named after its
// values joined by "-", except a table row, which DVC names after its position,
// e.g., "_arg00".
export function getStageIterationItems(
  stage: DvcStage | undefined,
): StageIterationItem[] {
  if (!stage) {
    return [];
  }
  const foreach = getForeachItems(stage);
  if (foreach) {
    return Object.entries(foreach).map(([name, values]) => ({
      name,
      values: stringifyValues(values),
    }));
  }
  const matrix = stage.matrix;
  if (!matrix || typeof matrix !== "object") {
    return [];
  }
  const keys = Object.keys(matrix).filter((k) => Array.isArray(matrix[k]));
  if (keys.length === 0) {
    return [];
  }
  let items: StageIterationItem[] = [{ name: "", values: {} }];
  for (const key of keys) {
    const next: StageIterationItem[] = [];
    for (const item of items) {
      matrix[key].forEach((value, i) => {
        const isRow = value !== null && typeof value === "object";
        const fragment = isRow ? `${key}${i}` : toDvcStr(value);
        next.push({
          name: item.name ? `${item.name}-${fragment}` : fragment,
          values: {
            ...item.values,
            ...(isRow
              ? stringifyValues(value as Record<string, unknown>)
              : { [key]: toDvcStr(value) }),
          },
        });
      });
    }
    items = next;
  }
  return items;
}

// How many iterations a stage has, without listing them.
export function countStageIterations(stage: DvcStage | undefined): number {
  const foreach = stage ? getForeachItems(stage) : undefined;
  if (foreach) {
    return Object.keys(foreach).length;
  }
  const lengths = Object.values(stage?.matrix ?? {})
    .filter(Array.isArray)
    .map((values) => values.length);
  return lengths.length ? lengths.reduce((a, b) => a * b, 1) : 0;
}

// Fill an iteration's values into a calkit.yaml path, e.g., "{name}.tex" or
// "{site.lat}.csv". Mirrors calkit's `fill_item_values`: other braces are
// left as they are.
export function fillItemValues(
  template: string,
  values: Record<string, string>,
): string {
  return template.replace(/\{(\w+(?:\.\w+)?)\}/g, (match, name: string) =>
    name in values ? values[name] : match,
  );
}

// A calkit.yaml path once per iteration, or as written if it isn't templated.
export function expandIteratedPath(
  template: string,
  items: StageIterationItem[],
): string[] {
  if (items.length === 0 || !template.includes("{")) {
    return [template];
  }
  return [
    ...new Set(items.map((item) => fillItemValues(template, item.values))),
  ];
}

// The pieces of a stage's configuration needed to attribute its DVC-reported
// changes to the meaningful categories shown in the sidebar (script, notebook,
// source, environment, declared inputs). Paths are repo-relative, matching how
// `calkit status` reports modified deps/outs.
export interface StageStaleContext {
  scriptPath?: string;
  notebookPath?: string;
  targetPath?: string;
  configuredInputs?: string[];
  // The environment's spec/lock files (e.g. pyproject.toml + uv.lock). When any
  // of these is a modified dep, the stage is stale because its environment
  // changed.
  envFilePaths?: string[];
  // The subproject the stage runs in, whose .calkit its bookkeeping is under
  projectDir?: string;
}

// How a stale stage's changes map onto the categories surfaced in the tree, so
// the sidebar can flag exactly which inputs/outputs/script/environment are out
// of date rather than just marking the whole stage stale.
export interface StaleClassification {
  modifiedInputs: Set<string>;
  modifiedOutputs: Set<string>;
  staleOutputs: Set<string>;
  scriptStale: boolean;
  notebookStale: boolean;
  sourceStale: boolean;
  envStale: boolean;
  commandModified: boolean;
  // Modified deps not attributable to any structured row above (e.g. an
  // auto-added module dependency). Internal `.calkit/` bookkeeping paths are
  // excluded since they mirror the script/notebook rows.
  extraModifiedInputs: string[];
}

// calkit tracks a notebook stage's *cleaned* copy under `.calkit/` as the DVC
// dep, so a source-notebook edit surfaces as a change to this path rather than
// the notebook's own path.
export function cleanedNotebookPath(
  notebookPath: string,
  projectDir = ".",
): string {
  if (projectDir === ".") {
    return `.calkit/notebooks/cleaned/${notebookPath}`;
  }
  const local = notebookPath.slice(projectDir.length + 1);
  return `${projectDir}/.calkit/notebooks/cleaned/${local}`;
}

// Attribute a stale stage's modified deps/outs to the script, notebook, source,
// environment, and declared inputs/outputs so the sidebar can show what is
// stale about it. Pure (no vscode imports) so it can be unit-tested.
export function classifyStaleStage(
  detail: StaleStageDetail,
  context: StageStaleContext,
): StaleClassification {
  const modifiedInputs = new Set(detail.modified_inputs ?? []);
  const projectDir = context.projectDir ?? ".";
  const modifiedOutputs = new Set(detail.modified_outputs ?? []);
  const staleOutputs = new Set(detail.stale_outputs ?? []);
  const scriptStale =
    !!context.scriptPath && modifiedInputs.has(context.scriptPath);
  const notebookStale =
    !!context.notebookPath &&
    (modifiedInputs.has(context.notebookPath) ||
      modifiedInputs.has(
        cleanedNotebookPath(context.notebookPath, projectDir),
      ));
  const sourceStale =
    !!context.targetPath && modifiedInputs.has(context.targetPath);
  const envFilePaths = context.envFilePaths ?? [];
  const envStale = envFilePaths.some((p) => modifiedInputs.has(p));
  // Deps already represented by a structured row, so they aren't repeated as
  // generic "extra" inputs.
  const covered = new Set<string>(context.configuredInputs ?? []);
  if (context.scriptPath) {
    covered.add(context.scriptPath);
  }
  if (context.notebookPath) {
    covered.add(context.notebookPath);
    covered.add(cleanedNotebookPath(context.notebookPath, projectDir));
  }
  if (context.targetPath) {
    covered.add(context.targetPath);
  }
  for (const p of envFilePaths) {
    covered.add(p);
  }
  const extraModifiedInputs = [...modifiedInputs].filter(
    (p) =>
      !covered.has(p) &&
      !p.startsWith(projectDir === "." ? ".calkit/" : `${projectDir}/.calkit/`),
  );
  return {
    modifiedInputs,
    modifiedOutputs,
    staleOutputs,
    scriptStale,
    notebookStale,
    sourceStale,
    envStale,
    commandModified: !!detail.modified_command,
    extraModifiedInputs,
  };
}

// What compiling names the stage detecting a stage's inputs, after it;
// mirrors DETECT_INPUTS_SUFFIX in calkit/pipeline/core.py
const DETECT_INPUTS_SUFFIX = "/detect-inputs";

// The stage one compiling made is for, with its item: ["S", "x"] for the
// stage item "x" compiled to, "S[x]", ["S", undefined] for the one detecting
// S's inputs, "S/detect-inputs", or undefined if it isn't one. A prefix,
// e.g., a subproject's "sub:", is kept on the stage's name. Mirrors calkit's
// `parse_generated_stage_name`.
export function parseGeneratedStageName(
  name: string,
): [string, string | undefined] | undefined {
  const prefix = name.slice(0, name.lastIndexOf(":") + 1);
  const bare = name.slice(prefix.length);
  // An item of DVC's own iterated stages, whatever its value ends with
  if (bare.includes("@")) {
    return undefined;
  }
  if (bare.endsWith(DETECT_INPUTS_SUFFIX) && bare !== DETECT_INPUTS_SUFFIX) {
    return [prefix + bare.slice(0, -DETECT_INPUTS_SUFFIX.length), undefined];
  }
  // Stage names have no "[", and items can have one
  const start = bare.indexOf("[");
  if (start > 0 && bare.endsWith("]") && start < bare.length - 2) {
    return [prefix + bare.slice(0, start), bare.slice(start + 1, -1)];
  }
  return undefined;
}

// The name a DVC stage is shown as: "S@x" for the stage item "x" compiled
// to, "S" for the one detecting S's inputs, and any other's own name.
// Mirrors calkit's `get_shown_stage_name`.
export function getShownStageName(name: string): string {
  const parsed = parseGeneratedStageName(name);
  if (!parsed) {
    return name;
  }
  const [stageName, itemName] = parsed;
  return itemName === undefined ? stageName : `${stageName}@${itemName}`;
}

// The name in calkit.yaml of the stage a DVC stage is compiled from, e.g.,
// "S" for "S@x", "S[x]", or "S/detect-inputs", which is how the sidebar
// keys stages. Mirrors calkit's `get_calkit_stage_name`.
export function getCalkitStageName(name: string): string {
  return getShownStageName(name).split("@")[0];
}

// DVC stages as the sidebar shows them: the stages an iterated stage's
// items compiled to as one stage iterating over them, and none for
// detecting a stage's inputs, which `calkit status` counts toward it.
export function foldDvcStages(
  stages: Record<string, DvcStage>,
): Record<string, DvcStage> {
  const folded: Record<string, DvcStage> = {};
  for (const [name, stage] of Object.entries(stages)) {
    const parsed = parseGeneratedStageName(name);
    if (!parsed) {
      folded[name] = stage;
      continue;
    }
    const [stageName, itemName] = parsed;
    if (itemName === undefined) {
      continue;
    }
    // Only its name is known of an item's values
    const into = (folded[stageName] ??= { foreach: {}, do: {} });
    const body = (into.do ??= {});
    into.foreach = { ...into.foreach, [itemName]: { item: itemName } };
    body.cmd ??= stage.cmd;
    for (const key of ["deps", "outs"] as const) {
      body[key] = [...(body[key] ?? []), ...(stage[key] ?? [])];
    }
  }
  return folded;
}

function unionPaths(
  a: string[] | undefined,
  b: string[] | undefined,
): string[] {
  return [...new Set([...(a ?? []), ...(b ?? [])])];
}

// Merge the per-stage staleness detail from `calkit status --json` down to
// base stage names. Iterated stages report one entry per item
// ("benchmark@zdt1"); the sidebar keys stages by the base name, so union
// each item's modified paths/flags under "benchmark".
export function collapseStaleStageDetails(
  raw: Record<string, StaleStageDetail>,
): Record<string, StaleStageDetail> {
  const merged: Record<string, StaleStageDetail> = {};
  for (const [key, detail] of Object.entries(raw)) {
    const base = getCalkitStageName(key);
    const existing = merged[base];
    if (!existing) {
      merged[base] = {
        stale_outputs: [...(detail.stale_outputs ?? [])],
        modified_inputs: [...(detail.modified_inputs ?? [])],
        modified_outputs: [...(detail.modified_outputs ?? [])],
        modified_command: !!detail.modified_command,
        always_run: !!detail.always_run,
        is_subproject: !!detail.is_subproject,
      };
      continue;
    }
    existing.stale_outputs = unionPaths(
      existing.stale_outputs,
      detail.stale_outputs,
    );
    existing.modified_inputs = unionPaths(
      existing.modified_inputs,
      detail.modified_inputs,
    );
    existing.modified_outputs = unionPaths(
      existing.modified_outputs,
      detail.modified_outputs,
    );
    existing.modified_command =
      existing.modified_command || !!detail.modified_command;
    existing.always_run = existing.always_run || !!detail.always_run;
    existing.is_subproject = existing.is_subproject || !!detail.is_subproject;
  }
  return merged;
}

// Normalize a stage dep/out entry to its path string. Calkit writes these
// as either a plain string or an object carrying a `path` (e.g. an out with
// `cache: false`); the sidebar routes every input/output row through this
// before building a filesystem path. Kept vscode-free so it can be tested.
export function outputEntryPath(
  output: string | { path: string; [key: string]: unknown },
): string {
  return typeof output === "string" ? output : output.path;
}
