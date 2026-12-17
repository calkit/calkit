/**
 * What a project's calkit.yaml says that links need: the names components
 * are linked by, and the parameters, the project's inputs, as
 * `calkit.presentations` reads them in Python.
 */
import type { Names } from "./tags";

export type ProjectInfo = Record<string, unknown>;

function isMapping(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

/**
 * The components a project names, by kind and name, each with its path and
 * key, or none if a name is used twice for different files.
 * Only results have names so far.
 */
export function getNames(info: ProjectInfo): Names {
  const results: Record<string, [string, string | null]> = {};
  for (const entry of Array.isArray(info.results) ? info.results : []) {
    if (!isMapping(entry)) {
      continue;
    }
    const { name, path } = entry;
    if (!name || !path) {
      continue;
    }
    const norm = String(path).replace(/\\/g, "/");
    const known = results[String(name)];
    if (known && known[0] !== norm) {
      return {};
    }
    results[String(name)] = [norm, null];
  }
  return { result: results };
}

/** The values of a range, e.g., `{kind: range, start: 0, stop: 6, step: 2}`. */
function getRangeValues(item: unknown): number[] | null {
  if (!isMapping(item)) {
    return null;
  }
  // Ranges were written nested under 'range' before they had a kind
  const range =
    !("kind" in item) && isMapping(item.range)
      ? { kind: "range", ...item.range }
      : item;
  const { kind, start, stop } = range;
  const step = range.step ?? 1;
  if (
    kind !== "range" ||
    typeof start !== "number" ||
    typeof stop !== "number" ||
    typeof step !== "number" ||
    step <= 0
  ) {
    return null;
  }
  // As many decimal places as the most precise of its numbers
  const places = Math.max(
    ...[start, stop, step].map((n) => (String(n).split(".")[1] ?? "").length),
  );
  const values = [];
  for (let n = start; n < stop; n += step) {
    values.push(Number(n.toFixed(places)));
  }
  return values;
}

/**
 * A project's parameters, or those scoped to a notebook `stage`, with
 * `{name}` replaced by the project's parameter, and ranges expanded into
 * their values.
 */
export function getParameters(
  info: ProjectInfo,
  stage: string | null = null,
): Record<string, unknown> {
  const project = info.parameters ?? {};
  if (!isMapping(project)) {
    throw new Error("calkit.yaml's parameters aren't keys and values");
  }
  let params: Record<string, unknown> = { ...project };
  if (stage !== null) {
    const pipeline = isMapping(info.pipeline) ? info.pipeline : {};
    const stages = isMapping(pipeline.stages) ? pipeline.stages : {};
    const cfg = stages[stage];
    if (!isMapping(cfg)) {
      throw new Error(`The pipeline has no stage '${stage}'`);
    }
    if (cfg.kind !== "jupyter-notebook" || !isMapping(cfg.parameters)) {
      throw new Error(`Stage '${stage}' has no parameters of its own`);
    }
    params = {};
    for (const [k, v] of Object.entries(cfg.parameters)) {
      const name =
        typeof v === "string" && v.startsWith("{") && v.endsWith("}")
          ? v.slice(1, -1)
          : null;
      const value = name !== null && name in project ? project[name] : v;
      params[k] = getRangeValues(value) ?? value;
    }
  }
  return Object.fromEntries(
    Object.entries(params).map(([k, v]) => [
      k,
      Array.isArray(v)
        ? v.flatMap((item) => getRangeValues(item) ?? [item])
        : v,
    ]),
  );
}
