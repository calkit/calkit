/**
 * Calkit links, which say what a shape in a presentation includes from a
 * project, i.e., a figure, table, value, values, or result, the same in
 * every app, as `calkit/presentations.py` reads and writes them, in a
 * shape's hidden tag.
 *
 * A result is what the project declares as one, a single value or a set,
 * and a key picks what's nested in it.
 *
 * A link is a URI naming the project's hub, owner, and name, the component
 * by its path from the project or by its name, never both, and settings,
 * starting with its kind, e.g.,
 * `calkit://calkit.io/alice/wake/figures/rates.png?kind=figure` on a
 * picture, `calkit://calkit.io/alice/wake/results/runs.csv?kind=table` on a
 * table, `calkit://calkit.io/alice/wake/results/wake.json?kind=value&key=n`
 * on a text box, or a named result, e.g.,
 * `calkit://calkit.io/alice/wake?kind=result&name=wake` on a table.
 * Names are unique within a kind, so a value and a result can share one.
 * A project without an owner and name writes it relative to the project
 * holding the deck, e.g., `calkit:figures/rates.png?kind=figure`.
 * Settings are encoded as Python's `urlencode` does, so both write the same
 * link, and unknown ones are kept.
 */

export const TAG_PREFIX = "calkit:";
export const TABLE_EXTENSIONS = [".csv", ".tsv"];
const KINDS = ["figure", "table", "value", "values", "result"] as const;

export type ComponentKind = (typeof KINDS)[number];

/**
 * What shapes show components as: text for one value, a table for rows, or
 * either for a result, which can be one value or a set.
 */
export const TEXT_KINDS: readonly ComponentKind[] = ["value", "result"];
export const VALUES_KINDS: readonly ComponentKind[] = ["values", "result"];
export const TABLE_KINDS: readonly ComponentKind[] = ["table", ...VALUES_KINDS];

/**
 * Names by kind, each standing for a path and, for a value or a result
 * that's only part of a file, its key.
 */
export type Names = Record<string, Record<string, [string, string | null]>>;

/** The settings a link names its component with, in the order written. */
export const SETTINGS = ["kind", "name", "key", "format", "rev"];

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
 * A figure, table, value, values, or result a link names, with a `name`
 * instead of a path until it's looked up, the part of its key that comes
 * from its name in `nameKey`, settings this version doesn't know in
 * `options`, the project it names, or none for the one holding the
 * presentation, and the version it's locked to in `rev`, if any.
 */
export interface Component {
  kind: ComponentKind;
  path: string;
  key: string | null;
  format: string | null;
  name?: string | null;
  options?: [string, string][];
  project?: LinkProject | null;
  nameKey?: string | null;
  rev?: string | null;
}

/** What a component is called in messages: its path, or else its name. */
export function getLabel(component: Component): string {
  return component.path || component.name || "";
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

/** Whether a normalized path from the project stays in it. */
function isInProject(path: string): boolean {
  return !(
    path.startsWith("/") ||
    path.startsWith("../") ||
    path === ".." ||
    (path.length > 1 && path[1] === ":")
  );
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
  // The part of a key that comes from the name isn't the link's
  const key =
    component.key && component.nameKey
      ? component.key.slice(component.nameKey.length + 1)
      : component.key;
  const settings: [string, string | null | undefined][] = [
    ["kind", component.kind],
    ["name", component.name],
    ["key", key],
    ["format", component.format],
    ["rev", component.rev],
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
 * without a kind, or a path that leaves the project, since anyone who can
 * edit a presentation can link a shape.
 */
export function getComponent(tag: string | null | undefined): Component {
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
      `'${tag}' has kind '${kind}', but a presentation shows a figure, ` +
        "table, value, values, or result",
    );
  }
  const kind_ = kind as ComponentKind;
  const name = known.name || null;
  const key = known.key || null;
  const format = known.format || null;
  const rev = known.rev || null;
  // Each kind takes only the settings that say which one and how it shows
  const allowed = {
    figure: ["name"],
    table: ["name"],
    value: ["name", "key", "format"],
    values: ["name", "key"],
    result: ["name", "key", "format"],
  }[kind_];
  const given: [string, string | null][] = [
    ["name", name],
    ["key", key],
    ["format", format],
  ];
  const extra = given
    .filter(([s, v]) => v !== null && !allowed.includes(s))
    .map(([s]) => s);
  if (extra.length) {
    throw new Error(
      `'${tag}' is a ${kind}, which takes no ${extra.join(" or ")}`,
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
      throw new Error(`'${tag}' names both a path and a ${kind}`);
    }
    if (kind_ === "value" && key !== null) {
      throw new Error(
        `'${tag}' names a value, which takes no key; only a result's ` +
          "name takes one",
      );
    }
    return { kind: kind_, path: "", key, format, name, options, project, rev };
  }
  if (kind_ === "value" && key === null) {
    throw new Error(`'${tag}' names a value by path without a key`);
  }
  const norm = normPath(path.replace(/\\/g, "/"));
  if (!path || !isInProject(norm)) {
    throw new Error(`'${tag}' doesn't name a file in the project`);
  }
  return {
    kind: kind_,
    path: norm,
    key,
    format,
    name: null,
    options,
    project,
    rev,
  };
}

/**
 * A component with its name looked up in `names`, which maps kinds to
 * names to paths and keys, throwing for one that isn't declared.
 */
export function resolveComponent(
  component: Component,
  names: Names,
): Component {
  if (!component.name) {
    return component;
  }
  const found = names[component.kind]?.[component.name];
  if (!found) {
    const other = Object.keys(names).find((k) => names[k][component.name!]);
    throw new Error(
      `no ${component.kind} is named '${component.name}'` +
        (other ? `, but a ${other} is` : ""),
    );
  }
  const [path, nameKey] = found;
  const norm = normPath(path.replace(/\\/g, "/"));
  if (!isInProject(norm)) {
    throw new Error(
      `${component.kind} '${component.name}' is outside the project`,
    );
  }
  return {
    ...component,
    path: norm,
    key: [nameKey, component.key].filter(Boolean).join(".") || null,
    nameKey,
  };
}

/**
 * The link in a shape's alt text title, as an agent or Google Slides writes
 * it, which is newer than its tag's, since Calkit moves it there.
 */
export function readTag(title: string | null | undefined): string | null {
  return isTag(title) ? title!.trim() : null;
}

// Names PowerPoint and Google Slides give shapes, so ones nobody chose, and
// a name with its shape's link in it, both as calkit/presentations.py has them
const DEFAULT_NAME =
  /^(?:(?:Picture|Graphic|Image|TextBox|Text Box|Table|Rectangle|Oval|Title|Subtitle|Rectangle: Rounded Corners|(?:Content |Picture |Text |Table )?Placeholder) \d+|Google Shape;\d+;\S+)$/;
const BACKUP_NAME = /^(.*?) \((calkit:.+)\)$/;

/**
 * A linked shape's name with its link in it, or its name as it is, if
 * someone chose it, since LibreOffice keeps a shape's name when it saves a
 * deck, but not its hidden tags.
 */
export function getBackupName(name: string, tag: string): string {
  if (readBackupName(name) === null && !DEFAULT_NAME.test(name)) {
    return name;
  }
  let component: Component;
  try {
    component = getComponent(tag);
  } catch {
    return name;
  }
  const key = component.key ? `, ${component.key}` : "";
  return `${getLabel(component)}${key} (${tag.trim()})`;
}

/** The link in a shape's name, if there's one. */
export function readBackupName(name: string): string | null {
  return BACKUP_NAME.exec(name)?.[2] ?? null;
}

/** A shape's name without its link, for messages. */
export function getShownName(name: string): string {
  return BACKUP_NAME.exec(name)?.[1] ?? name;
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
 * The hidden shape tag recording what each file a shape shows was when it
 * was put there, by its link, so a slide copied to another presentation
 * still says where it's from.
 */
export const SOURCES_TAG = "CALKIT_SOURCES";

/**
 * What a file was when a shape showed it, as
 * `calkit.presentations.get_file_source` gives it: its hash, the commit it's
 * from, whether it differed from that, null if that isn't known, and the
 * repo it's in, with the project's folder there, unless it's at the top.
 */
export interface FileSource {
  sha256: string;
  commit: string | null;
  dirty: boolean | null;
  git_repo_url?: string;
  project_path?: string;
}

/** The sources a shape's tag records, by link, skipping bad ones. */
export function readSources(
  text: string | null | undefined,
): Record<string, FileSource> {
  let sources: unknown;
  try {
    sources = JSON.parse(text || "{}");
  } catch {
    return {};
  }
  if (
    typeof sources !== "object" ||
    sources === null ||
    Array.isArray(sources)
  ) {
    return {};
  }
  return Object.fromEntries(
    Object.entries(sources).filter(
      ([, s]) =>
        typeof s === "object" && s !== null && typeof s.sha256 === "string",
    ),
  );
}

/** A link as sources are recorded by, however it was written. */
export function getSourceKey(tag: string): string {
  try {
    return getTag(getComponent(tag));
  } catch {
    return tag;
  }
}

/**
 * What a shape should record about the file it shows, given what it records
 * already, or null to keep that, as
 * `calkit.presentations.get_updated_source` decides it: it's kept while the
 * content is the same, unless it doesn't say which commit or repo has it.
 */
export function getUpdatedSource(
  recorded: FileSource | null,
  current: FileSource,
): FileSource | null {
  const isCommitted = (s: FileSource) => Boolean(s.commit) && s.dirty === false;
  if (recorded === null || recorded.sha256 !== current.sha256) {
    return current;
  }
  if (isCommitted(current) && !isCommitted(recorded)) {
    return current;
  }
  if (current.git_repo_url && !recorded.git_repo_url) {
    const { git_repo_url, project_path } = current;
    return {
      ...recorded,
      git_repo_url,
      ...(project_path ? { project_path } : {}),
    };
  }
  return null;
}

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
