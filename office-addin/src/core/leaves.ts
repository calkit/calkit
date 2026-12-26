/**
 * The values a results file holds, listed by the keys that reach them, so a
 * person can select one without knowing how the file is laid out.
 */

export interface Leaf {
  key: string;
  value: unknown;
}

/** Every number, string, and boolean in parsed results, by its key. */
export function listLeaves(data: unknown, prefix = ""): Leaf[] {
  if (Array.isArray(data)) {
    return data.flatMap((item, i) =>
      listLeaves(item, prefix ? `${prefix}.${i}` : String(i)),
    );
  }
  if (data !== null && typeof data === "object" && !(data instanceof Date)) {
    return Object.entries(data as Record<string, unknown>).flatMap(([k, v]) =>
      listLeaves(v, prefix ? `${prefix}.${k}` : k),
    );
  }
  return prefix ? [{ key: prefix, value: data }] : [];
}
