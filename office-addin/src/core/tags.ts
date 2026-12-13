/**
 * Calkit links: what links a shape in a presentation to a project's figure,
 * value, or table, the same in every app, as `calkit/presentations.py`
 * reads and writes them, in a shape's hidden tag.
 *
 * A link is a URI naming the project's hub, owner, and name, a path from
 * the project, and settings, starting with the kind of component, e.g.,
 * `calkit://calkit.io/alice/wake/figures/rates.png?kind=figure` on a
 * picture, `calkit://calkit.io/alice/wake/results/wake.json?kind=value&key=n`
 * on a text box, or a declared result by name, e.g.,
 * `calkit://calkit.io/alice/wake?kind=value&name=wake&key=n`.
 * A project without an owner and name writes it relative to the project
 * holding the deck, e.g., `calkit:figures/rates.png?kind=figure`.
 * Settings are encoded as Python's `urlencode` does, so both write the same
 * link, and unknown ones are kept.
 */

export const TAG_PREFIX = "calkit:";
export const TABLE_EXTENSIONS = [".csv", ".tsv"];
const KINDS = ["figure", "value", "table"] as const;

export type ComponentKind = (typeof KINDS)[number];

/** The settings a link names its component with, in the order written. */
export const SETTINGS = ["kind", "name", "key", "format"];

/** A project as links name it: its hub's host, owner, and name. */
export interface LinkProject {
  hub: string;
  owner: string;
  name: string;
}

export function getProjectUri(project: LinkProject): string {
  return `${TAG_PREFIX}//${project.hub}/${project.owner}/${project.name}`;
}

/** The project a URI like 'calkit://calkit.io/alice/wake' names, or null. */
export function parseProjectUri(
  uri: string | null | undefined,
): LinkProject | null {
  const text = (uri ?? "").trim();
  if (!text.startsWith(TAG_PREFIX + "//")) {
    return null;
  }
  const parts = text.slice(TAG_PREFIX.length + 2).split("/");
  if (parts.length !== 3 || !parts.every(Boolean)) {
    return null;
  }
  return { hub: parts[0].toLowerCase(), owner: parts[1], name: parts[2] };
}

export function isSameProject(a: LinkProject, b: LinkProject): boolean {
  return a.hub === b.hub && a.owner === b.owner && a.name === b.name;
}

/**
 * A figure, value, or table a link names, with a declared result's `name`
 * instead of a path, settings this version doesn't know in `options`, and
 * the project it names, or none for the one holding the presentation.
 */
export interface Component {
  kind: ComponentKind;
  path: string;
  key: string | null;
  format: string | null;
  name?: string | null;
  options?: [string, string][];
  project?: LinkProject | null;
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
    ["kind", component.kind],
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
  const base = component.project
    ? getProjectUri(component.project) + (path ? "/" : "")
    : TAG_PREFIX;
  return base + path + getQuery(component);
}

export function getFigureTag(
  path: string,
  project: LinkProject | null = null,
): string {
  const norm = normPath(path.replace(/\\/g, "/"));
  const kind = TABLE_EXTENSIONS.includes(getExtension(norm))
    ? "table"
    : "figure";
  return getTag({ kind, path: norm, key: null, format: null, project });
}

export function getValueTag(
  path: string,
  key: string,
  format: string | null = null,
  project: LinkProject | null = null,
): string {
  const norm = normPath(path.replace(/\\/g, "/"));
  return getTag({
    kind: "value",
    path: norm,
    key,
    format: format || null,
    project,
  });
}

/**
 * The component a link names, throwing for one that isn't Calkit's, one
 * without a kind, one to a project not in `local`, i.e., the one holding
 * the presentation, as it's called now or was when last updated, or a path
 * that leaves the project, since anyone who can edit a presentation can
 * link a shape.
 */
export function getComponent(
  tag: string | null | undefined,
  local: LinkProject[] = [],
): Component {
  const text = (tag ?? "").trim();
  if (!text.startsWith(TAG_PREFIX)) {
    throw new Error(`'${tag ?? ""}' isn't a Calkit link`);
  }
  const rest = text.slice(TAG_PREFIX.length);
  if (rest.includes("#")) {
    throw new Error(`'${tag}' has a '#'; a key is named with '?key='`);
  }
  const q = rest.indexOf("?");
  let rawPath = q < 0 ? rest : rest.slice(0, q);
  let project: LinkProject | null = null;
  if (rawPath.startsWith("//")) {
    const parts = rawPath.slice(2).split("/");
    if (parts.length < 3 || !parts.slice(0, 3).every(Boolean)) {
      throw new Error(`'${tag}' doesn't name a project's hub, owner, and name`);
    }
    project = { hub: parts[0].toLowerCase(), owner: parts[1], name: parts[2] };
    rawPath = parts.slice(3).join("/");
  }
  const known: Record<string, string> = {};
  const options: [string, string][] = [];
  for (const [k, v] of new URLSearchParams(q < 0 ? "" : rest.slice(q + 1))) {
    if (SETTINGS.includes(k) && !(k in known)) {
      known[k] = v;
    } else {
      options.push([k, v]);
    }
  }
  const kind = known.kind || null;
  if (kind === null) {
    throw new Error(
      `'${tag}' has no kind, e.g., '?kind=figure', '?kind=value', or '?kind=table'`,
    );
  }
  if (!(KINDS as readonly string[]).includes(kind)) {
    throw new Error(
      `'${tag}' has kind '${kind}', but a presentation shows a figure, value, or table`,
    );
  }
  const name = known.name || null;
  const key = known.key || null;
  const format = known.format || null;
  if (kind === "value" && key === null) {
    throw new Error(`'${tag}' names a value without a key`);
  }
  if (kind !== "value" && (key !== null || format !== null || name !== null)) {
    throw new Error(
      `'${tag}' is a ${kind}, which takes no key, format, or name`,
    );
  }
  if (project !== null && !local.some((p) => isSameProject(p, project!))) {
    throw new Error(
      `'${tag}' links to another project, ${getProjectUri(
        project,
      )}, which isn't supported yet`,
    );
  }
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
    return { kind: "value", path: "", key, format, name, options, project };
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
  return {
    kind: kind as ComponentKind,
    path: norm,
    key,
    format,
    name: null,
    options,
    project,
  };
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
