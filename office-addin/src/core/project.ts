/**
 * What a project's calkit.yaml says that links need: the names components
 * are linked by, as `calkit.presentations.get_names` reads them in Python.
 */
import type { Names } from "./tags";

export type ProjectInfo = Record<string, unknown>;

/**
 * The components a project names, by kind and name, each with its path and
 * key, or none if a name is used twice for different files.
 * Only results, which are values, have names so far.
 */
export function getNames(info: ProjectInfo): Names {
  const values: Record<string, [string, string | null]> = {};
  for (const entry of Array.isArray(info.results) ? info.results : []) {
    if (entry === null || typeof entry !== "object" || Array.isArray(entry)) {
      continue;
    }
    const { name, path } = entry as Record<string, unknown>;
    if (!name || !path) {
      continue;
    }
    const norm = String(path).replace(/\\/g, "/");
    const known = values[String(name)];
    if (known && known[0] !== norm) {
      return {};
    }
    values[String(name)] = [norm, null];
  }
  return { values };
}
