/**
 * Bringing a presentation's linked shapes up to date with a project, and
 * putting new ones in, whichever app the presentation is in.
 */
import { load as loadYaml } from "js-yaml";

import { getPicture, type Picture } from "./figures";
import type { LinkedShape, PresentationHost } from "./host";
import type { RepoInfo } from "./hub";
import { getNames, type ProjectInfo } from "./project";
import type { ProjectSource } from "./source";
import { getTableRows, padRows } from "./tables";
import {
  getLabel,
  getTag,
  resolveComponent,
  TEXT_KINDS,
  VALUES_KINDS,
  type Component,
  type LinkProject,
} from "./tags";
import {
  getValuesRows,
  getValueText,
  isMapping,
  MissingKeyError,
  parseResults,
  resolveKey,
} from "./values";

/** Reads a project's files once each, however many shapes show them. */
export class ProjectFiles {
  private readonly read: (path: string) => Promise<Uint8Array>;
  private readonly bytes = new Map<string, Promise<Uint8Array>>();

  constructor(read: (path: string) => Promise<Uint8Array>) {
    this.read = read;
  }

  getBytes(path: string): Promise<Uint8Array> {
    let found = this.bytes.get(path);
    if (!found) {
      found = this.read(path);
      this.bytes.set(path, found);
    }
    return found;
  }

  async getText(path: string): Promise<string> {
    return new TextDecoder("utf-8", { ignoreBOM: true }).decode(
      await this.getBytes(path),
    );
  }

  async getPicture(path: string): Promise<Picture> {
    return getPicture(await this.getBytes(path), path);
  }

  /** The project's calkit.yaml, or nothing if it can't be read. */
  async getInfo(): Promise<ProjectInfo> {
    try {
      const info = loadYaml(await this.getText("calkit.yaml"));
      return info !== null && typeof info === "object"
        ? (info as ProjectInfo)
        : {};
    } catch {
      return {};
    }
  }

  /** A component with its name, if it has one, looked up in calkit.yaml. */
  async resolve(component: Component): Promise<Component> {
    if (!component.name) {
      return component;
    }
    return resolveComponent(component, getNames(await this.getInfo()));
  }

  /** Whether a component is shown in a table, rather than as text. */
  async isTable(linked: Component): Promise<boolean> {
    if (linked.kind !== "result") {
      return !TEXT_KINDS.includes(linked.kind);
    }
    const { path, key } = await this.resolve(linked);
    const data = parseResults(await this.getText(path), path);
    return isMapping(key === null ? data : resolveKey(data, key));
  }

  /** What a shape showing a value, or a result that's one, shows. */
  async getValueText(linked: Component): Promise<string> {
    const component = await this.resolve(linked);
    try {
      return getValueText(
        await this.getText(component.path),
        component.path,
        component.key,
        component.format,
      );
    } catch (e) {
      if (e instanceof MissingKeyError) {
        throw new Error(`${getLabel(component)} has no ${component.key}`);
      }
      throw e;
    }
  }

  /**
   * What a table showing a table, values, or a result shows: a table's
   * cells, header first, or each key beside its value.
   */
  async getTableRows(linked: Component): Promise<string[][]> {
    const component = await this.resolve(linked);
    if (component.format) {
      throw new Error("a format is only for a single value");
    }
    let rows: string[][];
    if (VALUES_KINDS.includes(component.kind)) {
      try {
        rows = getValuesRows(
          await this.getText(component.path),
          component.path,
          component.key,
        );
      } catch (e) {
        if (e instanceof MissingKeyError) {
          throw new Error(`${component.path} has no ${component.key}`);
        }
        throw e;
      }
    } else {
      const path = component.path;
      rows = getTableRows(await this.getText(path), path);
    }
    return padRows(rows);
  }
}

export interface SyncReport {
  nLinked: number;
  nUpdated: number;
  errors: string[];
}

function where(shape: { slideNumber: number; name: string }): string {
  return `slide ${shape.slideNumber}'s '${shape.name}'`;
}

/**
 * Bring every linked shape up to date, carrying on past ones that fail,
 * with links to the projects in `local` read as the presentation's own, and
 * record what it shows, with the repo it's from, as `getRepoInfo` gives it.
 */
export async function updateAll(
  host: PresentationHost,
  files: ProjectFiles,
  local: LinkProject[],
  getRepoInfo: ProjectSource["getRepoInfo"] = async () => null,
): Promise<SyncReport> {
  const { linked, bad } = await host.findLinkedShapes(local);
  const report: SyncReport = {
    nLinked: linked.length,
    nUpdated: 0,
    errors: bad.map((b) => `${where(b)}: ${b.error}`),
  };
  for (const shape of linked) {
    try {
      if (await updateShape(host, files, shape)) {
        report.nUpdated += 1;
      }
    } catch (e) {
      report.errors.push(
        `${where(shape)}: ${e instanceof Error ? e.message : String(e)}`,
      );
    }
  }
  // What the files shown were, so a copy can be checked for staleness,
  // recorded once every shape shows them
  if (linked.length && !report.errors.length) {
    const hashes: Record<string, string> = {};
    for (const shape of linked) {
      const { path } = await files.resolve(shape.component);
      hashes[path] ??= await getHash(await files.getBytes(path));
    }
    const recorded = await host.getSources();
    // Not knowing the repo is no reason to fail, or to drop a known one
    const repo = await getRepoInfo(readRepoInfo(recorded)).catch(() => null);
    const sources = getSources(recorded, hashes, repo);
    if (sources !== null) {
      await host.setSources(sources);
    }
  }
  return report;
}

async function getHash(bytes: Uint8Array): Promise<string> {
  const digest = await crypto.subtle.digest(
    "SHA-256",
    bytes as Uint8Array<ArrayBuffer>,
  );
  return Array.from(new Uint8Array(digest))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
}

/** What a sources record says as an object, or an empty one if unreadable. */
function readSources(recorded: string | null): Record<string, unknown> {
  try {
    const sources = JSON.parse(recorded ?? "null");
    return sources && typeof sources === "object" ? sources : {};
  } catch {
    return {};
  }
}

/** The repo a sources record names, or null if it names none. */
export function readRepoInfo(recorded: string | null): RepoInfo | null {
  const { git_repo_url: url, path } = readSources(recorded);
  if (typeof url !== "string" || !url) {
    return null;
  }
  return {
    git_repo_url: url,
    ...(typeof path === "string" && path ? { path } : {}),
  };
}

/**
 * The sources record to write for files with these hashes from a repo, or
 * from the recorded one if that's null, or null if the recorded one already
 * says that, so its commit, which the add-in can't know, is kept until a
 * file changes.
 */
export function getSources(
  recorded: string | null,
  hashes: Record<string, string>,
  repo: RepoInfo | null = null,
): string | null {
  const files = Object.fromEntries(
    Object.entries(hashes).sort(([a], [b]) => (a < b ? -1 : 1)),
  );
  const before = readSources(recorded);
  const known = repo ?? readRepoInfo(recorded) ?? {};
  const sameFiles = JSON.stringify(before.files) === JSON.stringify(files);
  if (
    sameFiles &&
    before.git_repo_url === known.git_repo_url &&
    before.path === known.path
  ) {
    return null;
  }
  // The commit still holds if only the repo is new
  return JSON.stringify({
    ...known,
    commit: (sameFiles && before.commit) || null,
    dirty: sameFiles ? before.dirty ?? null : null,
    files,
  });
}

function updateShape(
  host: PresentationHost,
  files: ProjectFiles,
  shape: LinkedShape,
): Promise<boolean> {
  const c = shape.component;
  if (c.kind === "figure") {
    return files
      .resolve(c)
      .then((r) => files.getPicture(r.path))
      .then((p) => host.updateFigure(shape, p));
  }
  if (TEXT_KINDS.includes(c.kind) && !shape.isTable) {
    return files.getValueText(c).then((t) => host.updateValue(shape, t));
  }
  return files.getTableRows(c).then((r) => host.updateTable(shape, r));
}

/** Put a new shape showing a component on the current slide. */
export async function insertComponent(
  host: PresentationHost,
  files: ProjectFiles,
  component: Component,
): Promise<void> {
  const tag = getTag(component);
  if (component.kind === "figure") {
    const { path } = await files.resolve(component);
    await host.insertFigure(tag, await files.getPicture(path));
  } else if (await files.isTable(component)) {
    await host.insertTable(tag, await files.getTableRows(component));
  } else {
    await host.insertValue(tag, await files.getValueText(component));
  }
}

/**
 * Put a value at the cursor in selected text, returning whether it shows
 * now, rather than when Calkit next fills the deck.
 */
export async function insertInlineValue(
  host: PresentationHost,
  files: ProjectFiles,
  component: Component,
): Promise<boolean> {
  return host.insertInlineValue(
    getTag(component),
    await files.getValueText(component),
  );
}
