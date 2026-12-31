/**
 * Plotly figures saved as JSON: telling one from other JSON, whether a pull
 * request changed one, and what changed in it.
 */

/** A trace's or a layout's attributes, by name. */
type Attributes = Record<string, unknown>;

export interface PlotlyFigure {
  data: Attributes[];
  layout: Attributes;
  frames?: unknown[];
}

/** A file as a hub read it at one ref. */
export interface FileVersion {
  /** Base64, when the file is small enough to come inline. */
  content?: string | null;
  /** Where a larger file's copy is, which the hub stores by content hash. */
  url?: string | null;
  storage?: string | null;
}

// What a trace plots, as opposed to how it's drawn
const DATA_KEYS = [
  "x",
  "y",
  "z",
  "values",
  "labels",
  "parents",
  "ids",
  "r",
  "theta",
  "lat",
  "lon",
  "locations",
  "a",
  "b",
  "c",
  "open",
  "high",
  "low",
  "close",
  "dimensions",
  "cells",
  "node",
  "link",
  "error_x",
  "error_y",
];

function isAttributes(value: unknown): value is Attributes {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Whether a path could be a Plotly figure's, which its content settles. */
export function mayBeFigure(path: string): boolean {
  return /\.json$/i.test(path);
}

/** The Plotly figure that text is, or null if it's anything else. */
export function parseFigure(text: string): PlotlyFigure | null {
  let parsed: unknown;
  try {
    parsed = JSON.parse(text);
  } catch {
    return null;
  }
  if (!isAttributes(parsed)) {
    return null;
  }
  const { data, frames } = parsed;
  const layout = parsed.layout ?? undefined;
  if (!Array.isArray(data) || !data.every(isAttributes)) {
    return null;
  }
  if (layout !== undefined && !isAttributes(layout)) {
    return null;
  }
  // Other JSON has `data` too, so a figure without a layout needs traces
  // that each say their type, as the ones Plotly writes do
  if (
    layout === undefined &&
    !(data.length && data.every((trace) => typeof trace.type === "string"))
  ) {
    return null;
  }
  return {
    data,
    layout: layout ?? {},
    ...(Array.isArray(frames) ? { frames } : {}),
  };
}

/** The Plotly figure a file's base64 content is, or null if it isn't one. */
export function decodeFigure(content: string): PlotlyFigure | null {
  let bytes: Uint8Array;
  try {
    bytes = Uint8Array.from(atob(content), (c) => c.charCodeAt(0));
  } catch {
    return null;
  }
  return parseFigure(new TextDecoder().decode(bytes));
}

/**
 * What a pull request did to a figure committed to Git, given the file at
 * its head and at its base: null if nothing, or if it isn't a Plotly figure.
 */
export function getFigureChange(
  after: FileVersion,
  before: FileVersion | null,
): "new" | "changed" | null {
  // Anything else is a DVC output, or declared without having been made
  if (after.storage !== "git") {
    return null;
  }
  if (after.content == null && !after.url) {
    return null;
  }
  // A file too large to come inline can't be checked here, so it's taken
  // for the figure the project says it is
  if (after.content != null && !decodeFigure(after.content)) {
    return null;
  }
  if (!before || (before.content == null && !before.url)) {
    return "new";
  }
  if (after.content != null && before.content != null) {
    return after.content === before.content ? null : "changed";
  }
  if (after.url && before.url) {
    // Each link is signed afresh, but its path is the content's hash
    const getPath = (url: string) => new URL(url).pathname;
    return getPath(after.url) === getPath(before.url) ? null : "changed";
  }
  return "changed";
}

/**
 * What differs between two versions of a figure, e.g., `"Stars": 27 → 28
 * points`, in the order a reader would look: traces, then title and axes.
 *
 * Two figures side by side show that something moved, but not whether a
 * point was added or only a color changed.
 */
export function summarizeChanges(
  before: PlotlyFigure,
  after: PlotlyFigure,
): string[] {
  // With keys sorted, so the same attributes in another order are equal
  const serialize = (value: unknown): string | undefined =>
    JSON.stringify(value, (_key, item: unknown) =>
      isAttributes(item)
        ? Object.fromEntries(
            Object.entries(item).sort(([a], [b]) => (a < b ? -1 : 1)),
          )
        : item,
    );
  const same = (a: unknown, b: unknown) => serialize(a) === serialize(b);
  const getText = (title: unknown): string => {
    if (typeof title === "string") {
      return title;
    }
    return isAttributes(title) && typeof title.text === "string"
      ? title.text
      : "";
  };
  const countPoints = (trace: Attributes): number | null => {
    for (const key of DATA_KEYS) {
      const values = trace[key];
      if (Array.isArray(values)) {
        return Array.isArray(values[0]) ? null : values.length;
      }
      // How Plotly writes a NumPy array: its bytes in base64, and its type,
      // whose digit is the bytes each number takes
      if (
        isAttributes(values) &&
        typeof values.bdata === "string" &&
        typeof values.dtype === "string" &&
        values.shape === undefined
      ) {
        const nPadding = values.bdata.match(/=*$/)?.[0].length ?? 0;
        const nBytes = (values.bdata.length * 3) / 4 - nPadding;
        const itemSize = Number(values.dtype.match(/\d/)?.[0]);
        return itemSize ? Math.floor(nBytes / itemSize) : null;
      }
    }
    return null;
  };
  const changes: string[] = [];
  // Traces are matched by name, or by position if any is unnamed or two
  // share a name
  const named = [before, after].every((figure) => {
    const names = figure.data.map((trace) => trace.name);
    return (
      names.every((name) => typeof name === "string" && name) &&
      new Set(names).size === names.length
    );
  });
  const getLabel = (trace: Attributes, index: number) =>
    named ? `"${String(trace.name)}"` : `Trace ${index + 1}`;
  const unmatched = new Map(
    before.data.map((trace, index) => [getLabel(trace, index), trace]),
  );
  after.data.forEach((trace, index) => {
    const label = getLabel(trace, index);
    const old = unmatched.get(label);
    unmatched.delete(label);
    if (!old) {
      changes.push(`${label} added`);
      return;
    }
    if (same(old, trace)) {
      return;
    }
    if (old.type !== trace.type) {
      // Plotly draws a trace that names no type as a scatter
      changes.push(
        `${label}: ${String(old.type ?? "scatter")} \u2192 ` +
          `${String(trace.type ?? "scatter")}`,
      );
      return;
    }
    const nBefore = countPoints(old);
    const nAfter = countPoints(trace);
    if (nBefore !== nAfter && nBefore !== null && nAfter !== null) {
      changes.push(`${label}: ${nBefore} \u2192 ${nAfter} points`);
    } else if (DATA_KEYS.some((key) => !same(old[key], trace[key]))) {
      changes.push(`${label}: data changed`);
    } else {
      changes.push(`${label}: style changed`);
    }
  });
  for (const label of unmatched.keys()) {
    changes.push(`${label} removed`);
  }
  // The title and each axis by name; whatever else differs is one entry
  let otherChanged = false;
  const keys = new Set([
    ...Object.keys(before.layout),
    ...Object.keys(after.layout),
  ]);
  for (const key of [...keys].sort()) {
    const old = before.layout[key];
    const current = after.layout[key];
    if (same(old, current)) {
      continue;
    }
    const axis = key.match(/^([xyz])axis(\d*)$/);
    if (key === "title" && getText(old) !== getText(current)) {
      changes.push(`Title: "${getText(old)}" \u2192 "${getText(current)}"`);
    } else if (axis) {
      const oldAxis = isAttributes(old) ? old : {};
      const currentAxis = isAttributes(current) ? current : {};
      const found = [
        getText(oldAxis.title) !== getText(currentAxis.title)
          ? `title: "${getText(oldAxis.title)}" \u2192 ` +
            `"${getText(currentAxis.title)}"`
          : null,
        same(oldAxis.range, currentAxis.range) ? null : "range changed",
        oldAxis.type !== currentAxis.type
          ? `${String(oldAxis.type ?? "auto")} \u2192 ` +
            `${String(currentAxis.type ?? "auto")}`
          : null,
      ].filter(Boolean);
      changes.push(
        `${axis[1]} axis${axis[2] ? ` ${axis[2]}` : ""} ` +
          (found.length ? found.join(", ") : "changed"),
      );
    } else {
      otherChanged = true;
    }
  }
  if (otherChanged) {
    changes.push("Layout changed");
  }
  return changes;
}
