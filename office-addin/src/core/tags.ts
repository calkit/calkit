/**
 * Calkit tags: what links a shape in a presentation to a project's figure,
 * value, or table, the same in every app, as `calkit/presentations.py`
 * reads them.
 *
 * A tag is `calkit:` and a path from the project, e.g.,
 * `calkit:figures/rates.png` for a figure,
 * `calkit:results/wake.json#mean_deficit:.2f` for a value, or
 * `calkit:results/cases.csv` for a table.
 */

export const TAG_PREFIX = "calkit:";
export const TABLE_EXTENSIONS = [".csv", ".tsv"];

export type ComponentKind = "figure" | "value" | "table";

/** A figure, value, or table a tag names. */
export interface Component {
  kind: ComponentKind;
  path: string;
  key: string | null;
  format: string | null;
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

export function getFigureTag(path: string): string {
  return TAG_PREFIX + normPath(path.replace(/\\/g, "/"));
}

export function getValueTag(
  path: string,
  key: string,
  format: string | null = null,
): string {
  const tag = `${getFigureTag(path)}#${key}`;
  return format ? `${tag}:${format}` : tag;
}

export function getTag(component: Component): string {
  return component.key === null
    ? getFigureTag(component.path)
    : getValueTag(component.path, component.key, component.format);
}

/**
 * The path, key, and format a tag names, with no key or format for a
 * figure or a table, throwing for text that isn't a tag.
 */
export function getTagParts(
  title: string | null | undefined,
): [string, string | null, string | null] {
  if (!title || !title.startsWith(TAG_PREFIX)) {
    throw new Error(`'${title ?? ""}' isn't a Calkit tag`);
  }
  const rest = title.slice(TAG_PREFIX.length).trim();
  const hash = rest.indexOf("#");
  if (hash < 0) {
    return [rest, null, null];
  }
  const path = rest.slice(0, hash);
  const keyAndFormat = rest.slice(hash + 1);
  const colon = keyAndFormat.lastIndexOf(":");
  if (colon < 0) {
    return [path, keyAndFormat, null];
  }
  const format = keyAndFormat.slice(colon + 1);
  return [path, keyAndFormat.slice(0, colon), format || null];
}

/**
 * The component a tag names: a value if it has a key, a table if it's a
 * CSV or TSV, and otherwise a figure, throwing for a path that leaves the
 * project, since anyone who can edit a presentation can tag a shape.
 */
export function getComponent(tag: string | null | undefined): Component {
  const [path, key, format] = getTagParts(tag);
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
    return { kind: "value", path: norm, key, format };
  }
  if (TABLE_EXTENSIONS.includes(getExtension(norm))) {
    return { kind: "table", path: norm, key: null, format: null };
  }
  return { kind: "figure", path: norm, key: null, format: null };
}

/**
 * The tag in a shape's alt text: the first line of its description, which
 * PowerPoint shows and LibreOffice keeps, or else its title, which is where
 * Google Slides keeps one, but which can be stale since PowerPoint hides it.
 */
export function readTag(
  title: string | null | undefined,
  description: string | null | undefined,
): string | null {
  const first = (description ?? "").trim().split(/\r?\n|\r/)[0] ?? "";
  for (const text of [first, title ?? ""]) {
    if (text.trim().startsWith(TAG_PREFIX)) {
      return text.trim();
    }
  }
  return null;
}

/**
 * A description with a tag as its first line, replacing a tag already
 * there and keeping whatever else describes the shape.
 */
export function setTagInDescription(
  description: string | null | undefined,
  tag: string,
): string {
  const lines = (description ?? "").split(/\r?\n|\r/);
  if (lines.length && lines[0].trim().startsWith(TAG_PREFIX)) {
    lines.shift();
  }
  const rest = lines.join("\n").trim();
  return rest ? `${tag}\n${rest}` : tag;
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
 * The hidden shape tag listing the values in a shape's sentences, which the
 * add-in records there since it can't make the field that shows one, and
 * which Calkit turns into fields when it next updates the deck.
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
