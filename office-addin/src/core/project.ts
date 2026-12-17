/**
 * What a project's calkit.yaml says that links need: the names components
 * are linked by, as `calkit.presentations.get_names` reads them in Python.
 */
import type { Names } from "./tags";

export type ProjectInfo = Record<string, unknown>;

/** A path joined to a stage's working directory, without `.` or `..`. */
function normalize(path: string, wdir = ""): string {
  const parts: string[] = [];
  for (const part of `${wdir}/${path}`.replace(/\\/g, "/").split("/")) {
    if (part === "..") {
      parts.pop();
    } else if (part && part !== ".") {
      parts.push(part);
    }
  }
  return parts.join("/");
}

/**
 * The components a project names, by kind and name, each with its path and
 * key, as documents read them: from the figures and tables sections,
 * results, where one with a key names a value, and stage outputs, with the
 * values they name.
 */
export function getNames(info: ProjectInfo): Names {
  const names: Record<string, Record<string, [string, string | null]>> = {};
  const add = (
    kind: string,
    name: unknown,
    path: unknown,
    key: unknown = null,
    wdir = "",
  ) => {
    if (typeof name === "string" && name && typeof path === "string" && path) {
      names[kind] ??= {};
      names[kind][name] = [normalize(path, wdir), key ? String(key) : null];
    }
  };
  const getList = (value: unknown): Record<string, unknown>[] =>
    Array.isArray(value)
      ? value.filter(
          (v): v is Record<string, unknown> =>
            v !== null && typeof v === "object" && !Array.isArray(v),
        )
      : [];
  for (const [section, kind] of [
    ["figures", "figure"],
    ["tables", "table"],
  ]) {
    for (const entry of getList(info[section])) {
      add(kind, entry.name, entry.path);
    }
  }
  for (const entry of getList(info.results)) {
    add(entry.key ? "value" : "result", entry.name, entry.path, entry.key);
  }
  const pipeline = info.pipeline as Record<string, unknown> | undefined;
  const stages = pipeline?.stages;
  if (stages && typeof stages === "object" && !Array.isArray(stages)) {
    for (const stage of Object.values(stages)) {
      if (!stage || typeof stage !== "object") {
        continue;
      }
      const { outputs, wdir } = stage as Record<string, unknown>;
      const dir = wdir ? String(wdir) : "";
      for (const output of getList(outputs)) {
        // One naming values is a result, which needn't say so
        const kind = output.kind || (output.values ? "result" : null);
        if (kind === "figure" || kind === "table" || kind === "result") {
          add(kind, output.name, output.path, null, dir);
        }
        for (const value of getList(output.values)) {
          if (value.key) {
            add("value", value.name, output.path, value.key, dir);
          }
        }
      }
    }
  }
  return names as Names;
}
