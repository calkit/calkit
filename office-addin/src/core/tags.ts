/**
 * Calkit links: what links a shape in a presentation to a project's figure,
 * value, or table, the same in every app, as `calkit/presentations.py`
 * reads and writes them, in a shape's alt text title.
 *
 * A link is a URI of `calkit:` and a path from the project, with the kind
 * implied by the shape, e.g., `calkit:figures/rates.png` on a picture,
 * `calkit:results/cases.csv` on a table, or
 * `calkit:results/wake.json?key=mean_deficit&format=.2f` on a text box,
 * or a declared result by name, e.g., `calkit:?name=wake&key=n`.
 * Settings are encoded as Python's `urlencode` does, so both write the same
 * link, and unknown ones are kept.
 */

export const TAG_PREFIX = "calkit:";
export const TABLE_EXTENSIONS = [".csv", ".tsv"];

export type ComponentKind = "figure" | "value" | "table";

/** The settings a link names its value with, in the order they're written. */
export const SETTINGS = ["name", "key", "format"];

/**
 * A figure, value, or table a link names, with a declared result's `name`
 * instead of a path, and settings this version doesn't know in `options`.
 */
export interface Component {
  kind: ComponentKind;
  path: string;
  key: string | null;
  format: string | null;
  name?: string | null;
  options?: [string, string][];
}

/** A path with `.` and `..` resolved, as Python's `posixpath.normpath`. */
export function normPath(path: string): string {
  const absolute = path.startsWith("/");
  const parts: string[] = [];
  for (const part of path.split("/")) {
    if (part === "" || part === ".") {
      continue;
    }
    if (part === "..") {
      if (parts.length && parts[parts.length - 1] !== "..") {
        parts.pop();
      } else if (!absolute) {
        parts.push(part);
      }
      continue;
    }
    parts.push(part);
  }
  const joined = parts.join("/");
  if (absolute) {
    // POSIX keeps exactly two leading slashes, which nothing here needs
    return "/" + joined;
  }
  return joined || ".";
}

export function getExtension(path: string): string {
  const name = path.slice(path.lastIndexOf("/") + 1);
  const dot = name.lastIndexOf(".");
  return dot > 0 ? name.slice(dot).toLowerCase() : "";
}

/** Text encoded as Python's `quote_plus`, with `safe` left as it is. */
function encode(text: string, safe = ""): string {
  let out = encodeURIComponent(text)
    .replace(
      /[!'()*]/g,
      (c) => "%" + c.charCodeAt(0).toString(16).toUpperCase(),
    )
    .replace(/%20/g, "+");
  for (const c of safe) {
    out = out.split(encodeURIComponent(c)).join(c);
  }
  return out;
}

/** A link's settings, in a fixed order, as a query. */
function getQuery(component: Component): string {
  const settings: [string, string | null | undefined][] = [
    ["name", component.name],
    ["key", component.key],
    ["format", component.format],
  ];
  const parts = settings
    .filter((s): s is [string, string] => Boolean(s[1]))
    .concat(component.options ?? [])
    .map(([k, v]) => `${encode(k)}=${encode(v)}`);
  return parts.length ? "?" + parts.join("&") : "";
}

export function getTag(component: Component): string {
  const path = component.name
    ? ""
    : encode(component.path, "/").replace(/\+/g, "%20");
  return TAG_PREFIX + path + getQuery(component);
}

export function getFigureTag(path: string): string {
  const norm = normPath(path.replace(/\\/g, "/"));
  const kind = TABLE_EXTENSIONS.includes(getExtension(norm))
    ? "table"
    : "figure";
  return getTag({ kind, path: norm, key: null, format: null });
}

export function getValueTag(
  path: string,
  key: string,
  format: string | null = null,
): string {
  const norm = normPath(path.replace(/\\/g, "/"));
  return getTag({ kind: "value", path: norm, key, format: format || null });
}

/**
 * The component a link names: a value if it has a key, a table if it's a
 * CSV or TSV, and otherwise a figure, throwing for one that isn't Calkit's,
 * one to another project, or a path that leaves the project, since anyone
 * who can edit a presentation can link a shape.
 */
export function getComponent(tag: string | null | undefined): Component {
  const text = (tag ?? "").trim();
  if (!text.startsWith(TAG_PREFIX)) {
    throw new Error(`'${tag ?? ""}' isn't a Calkit link`);
  }
  const rest = text.slice(TAG_PREFIX.length);
  if (rest.startsWith("//")) {
    throw new Error(
      `'${tag}' links to another project, which isn't supported yet`,
    );
  }
  if (rest.includes("#")) {
    throw new Error(`'${tag}' has a '#'; a key is named with '?key='`);
  }
  const q = rest.indexOf("?");
  const rawPath = q < 0 ? rest : rest.slice(0, q);
  const known: Record<string, string> = {};
  const options: [string, string][] = [];
  for (const [k, v] of new URLSearchParams(q < 0 ? "" : rest.slice(q + 1))) {
    if (SETTINGS.includes(k) && !(k in known)) {
      known[k] = v;
    } else {
      options.push([k, v]);
    }
  }
  const name = known.name || null;
  const key = known.key || null;
  const format = known.format || null;
  let path: string;
  try {
    path = decodeURIComponent(rawPath);
  } catch {
    throw new Error(`'${tag}' has a badly encoded path`);
  }
  if (name !== null) {
    if (path) {
      throw new Error(`'${tag}' names both a path and a result`);
    }
    if (key === null) {
      throw new Error(`'${tag}' names a result without a key`);
    }
    return { kind: "value", path: "", key, format, name, options };
  }
  const norm = normPath(path.replace(/\\/g, "/"));
  if (
    !path ||
    norm.startsWith("/") ||
    norm.startsWith("../") ||
    norm === ".." ||
    (norm.length > 1 && norm[1] === ":")
  ) {
    throw new Error(`'${tag}' doesn't name a file in the project`);
  }
  if (key !== null) {
    return { kind: "value", path: norm, key, format, name: null, options };
  }
  const kind = TABLE_EXTENSIONS.includes(getExtension(norm))
    ? "table"
    : "figure";
  return { kind, path: norm, key: null, format: null, name: null, options };
}

/**
 * The link in a shape's alt text title, as an agent or Google Slides writes
 * it, which is newer than its tag's, since Calkit moves it there.
 */
export function readTag(title: string | null | undefined): string | null {
  return isTag(title) ? title!.trim() : null;
}

/** The text typed in a sentence to show a value there, filled by Calkit. */
export function getMarker(tag: string): string {
  return `{{${tag}}}`;
}

/** Whether text is a tag, e.g., in a field or a shape's hidden tags. */
export function isTag(text: string | null | undefined): boolean {
  return Boolean(text) && text!.trim().startsWith(TAG_PREFIX);
}

/**
 * The hidden shape tag naming the component a shape shows, kept there
 * rather than in alt text, which PowerPoint on a Mac shows people.
 */
export const COMPONENT_TAG = "CALKIT_COMPONENT";

/**
 * The hidden shape tag listing the values in a shape's sentences, which the
 * add-in records there since it can't make or read the fields that show
 * them, and which Calkit turns into fields, and fields into, on update.
 */
export const INLINE_VALUES_TAG = "CALKIT_VALUES";

/**
 * A value in a sentence: its tag, the text it shows, and where that starts,
 * counting each paragraph or line break as one character, as PowerPoint
 * does, which says which of several occurrences of the same text it is.
 */
export interface InlineValue {
  tag: string;
  text: string;
  start: number;
}

/** The values in sentences a shape's tag records, skipping bad ones. */
export function readInlineValues(
  text: string | null | undefined,
): InlineValue[] {
  let entries: unknown;
  try {
    entries = JSON.parse(text || "[]");
  } catch {
    return [];
  }
  if (!Array.isArray(entries)) {
    return [];
  }
  return entries.filter(
    (e): e is InlineValue =>
      typeof e === "object" &&
      e !== null &&
      isTag(e.tag) &&
      typeof e.text === "string" &&
      Number.isInteger(e.start),
  );
}

export function writeInlineValues(values: InlineValue[]): string {
  return JSON.stringify(
    values.map(({ tag, text, start }) => ({ tag, text, start })),
  );
}

/**
 * Where a value in a sentence is in its shape's text: the occurrence of its
 * text nearest where it was, or -1 if it's gone, e.g., edited.
 */
export function locateInlineValue(text: string, value: InlineValue): number {
  let best = -1;
  if (!value.text) {
    return best;
  }
  for (let i = text.indexOf(value.text); i >= 0; ) {
    if (best < 0 || Math.abs(i - value.start) < Math.abs(best - value.start)) {
      best = i;
    }
    i = text.indexOf(value.text, i + 1);
  }
  return best;
}

/**
 * Values in sentences after text from `from` changed length by `delta`,
 * e.g., one inserted or rewritten there, moved along with it.
 */
export function shiftInlineValues(
  values: InlineValue[],
  from: number,
  delta: number,
): InlineValue[] {
  return values.map((v) =>
    v.start >= from ? { ...v, start: v.start + delta } : v,
  );
}
