/**
 * Updating the components a presentation includes, i.e., the figures,
 * values, and tables its shapes are linked to, each from its own project,
 * saying which are out of date there first, and including new ones,
 * whichever app the presentation is in. It's one-way: a component is edited
 * at its source, never in the presentation.
 */
import { load as loadYaml } from "js-yaml";

import { getPicture, type Picture } from "./figures";
import type { BadLink, LinkedShape, PresentationHost } from "./host";
import type { Provenance } from "./hub";
import { getNames, type ProjectInfo } from "./project";
import { getHash, type ProjectSource } from "./source";
import { getTableRows, padRows } from "./tables";
import {
  getLabel,
  getProjectUri,
  getShownName,
  getTag,
  getUpdatedSource,
  resolveComponent,
  TEXT_KINDS,
  VALUES_KINDS,
  type Component,
  type FileSource,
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

/** The shapes showing one project's files, and where those are read. */
export interface ProjectGroup {
  /** The project's `owner/name`, or what stands for one without them. */
  label: string;
  shapes: LinkedShape[];
  /** Null if it can't be reached, for the reason in `error`. */
  source: ProjectSource | null;
  files: ProjectFiles | null;
  error: string | null;
}

/** Shapes showing files whose stages are out of date in their project. */
export interface StaleGroup {
  group: ProjectGroup;
  nStale: number;
  /** The stages to run, which are only those behind what's shown. */
  stages: string[];
}

export interface UpdateReport {
  /** How many follow their files, so not those locked to a version. */
  nLinked: number;
  nUpdated: number;
  errors: string[];
  /** Projects with files shown that aren't committed, and which those are. */
  uncommitted: Array<{ group: ProjectGroup; paths: string[] }>;
}

function where(shape: { slideNumber: number; name: string }): string {
  return `slide ${shape.slideNumber}'s '${getShownName(shape.name)}'`;
}

function getMessage(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

/**
 * Shapes by the project they show files from, `current` for links naming
 * none, each opened once with `open`, leaving out shapes locked to a version.
 */
export async function groupByProject(
  linked: LinkedShape[],
  current: LinkProject | null,
  open: (
    project: LinkProject,
    recorded: FileSource[],
  ) => Promise<ProjectSource>,
): Promise<ProjectGroup[]> {
  const byUri = new Map<
    string,
    { project: LinkProject | null; shapes: LinkedShape[] }
  >();
  for (const shape of linked) {
    if (shape.component.rev) {
      continue;
    }
    const project = shape.component.project ?? current;
    const uri = project ? getProjectUri(project) : "";
    const found = byUri.get(uri) ?? { project, shapes: [] };
    found.shapes.push(shape);
    byUri.set(uri, found);
  }
  const groups: ProjectGroup[] = [];
  for (const { project, shapes } of byUri.values()) {
    if (project === null) {
      groups.push({
        label: "no project",
        shapes,
        source: null,
        files: null,
        error: "select a project",
      });
      continue;
    }
    const label = `${project.owner}/${project.name}`;
    try {
      const recorded = shapes.flatMap((s) => (s.source ? [s.source] : []));
      const source = await open(project, recorded);
      // One that's been renamed is in the same place under both names
      const same = groups.find((g) => g.source === source);
      if (same) {
        same.shapes.push(...shapes);
        continue;
      }
      groups.push({
        label: `${source.project.owner}/${source.project.name}`,
        shapes,
        source,
        files: new ProjectFiles((path) => source.getFile(path)),
        error: null,
      });
    } catch (e) {
      groups.push({
        label,
        shapes,
        source: null,
        files: null,
        error: getMessage(e),
      });
    }
  }
  return groups;
}

/** The stages to run for a file to be up to date in its project. */
export function getStaleStages(provenance: Provenance): string[] {
  if (provenance.stale_stages) {
    return provenance.stale_stages;
  }
  // A Calkit older than this says only whether the stage making it is
  return provenance.stale_reason === "pipeline" && provenance.stage
    ? [provenance.stage.split("@")[0]]
    : [];
}

/**
 * The groups showing files that are out of date in their own project, so
 * updating would put old ones in, and why any couldn't be checked.
 */
export async function findStale(
  groups: ProjectGroup[],
): Promise<{ stale: StaleGroup[]; errors: string[] }> {
  const stale: StaleGroup[] = [];
  const errors: string[] = [];
  for (const group of groups) {
    const { source, files } = group;
    if (!source || !files) {
      continue;
    }
    const stagesByPath = new Map<string, string[]>();
    let nStale = 0;
    try {
      for (const shape of group.shapes) {
        let path: string;
        try {
          path = (await files.resolve(shape.component)).path;
        } catch {
          // Updating it says why
          continue;
        }
        if (!stagesByPath.has(path)) {
          const fresh = !stagesByPath.size;
          stagesByPath.set(
            path,
            getStaleStages(await source.getProvenance(path, fresh)),
          );
        }
        nStale += stagesByPath.get(path)!.length ? 1 : 0;
      }
    } catch (e) {
      errors.push(`Couldn't check ${group.label}: ${getMessage(e)}`);
    }
    if (nStale) {
      const stages = [...new Set([...stagesByPath.values()].flat())];
      stale.push({ group, nStale, stages });
    }
  }
  return { stale, errors };
}

/** What to record about the file a component shows. */
async function getFileSource(
  source: ProjectSource,
  files: ProjectFiles,
  component: Component,
): Promise<FileSource> {
  const { path } = await files.resolve(component);
  const bytes = await files.getBytes(path);
  try {
    return await source.getFileSource(path, bytes);
  } catch {
    // Its content still says whether there's a newer one
    return { sha256: await getHash(bytes), commit: null, dirty: null };
  }
}

/**
 * Whether there's a newer version of what a shape shows, or null if that
 * can't be told, since it doesn't record which it shows.
 */
export async function hasNewer(
  files: ProjectFiles,
  shape: LinkedShape,
): Promise<boolean | null> {
  if (!shape.source) {
    return null;
  }
  const { path } = await files.resolve(shape.component);
  return (await getHash(await files.getBytes(path))) !== shape.source.sha256;
}

/**
 * Bring every shape in these groups up to date from its own project,
 * carrying on past ones that fail, and record which version each shows.
 */
export async function updateGroups(
  host: PresentationHost,
  groups: ProjectGroup[],
  bad: BadLink[] = [],
): Promise<UpdateReport> {
  const report: UpdateReport = {
    nLinked: groups.reduce((n, g) => n + g.shapes.length, 0),
    nUpdated: 0,
    errors: bad.map((b) => `${where(b)}: ${b.error}`),
    uncommitted: [],
  };
  for (const group of groups) {
    const { source, files, shapes } = group;
    if (!source || !files) {
      const n = shapes.length;
      report.errors.push(`${group.label} (${n} left as is): ${group.error}`);
      continue;
    }
    const uncommitted = new Set<string>();
    // Each file's asked about once, however many shapes show it
    const sources = new Map<string, FileSource>();
    for (const shape of shapes) {
      try {
        const updated = await updateShape(host, files, shape);
        report.nUpdated += updated ? 1 : 0;
        const { path } = await files.resolve(shape.component);
        const now =
          sources.get(path) ??
          (await getFileSource(source, files, shape.component));
        sources.set(path, now);
        // An updated picture is a new shape, with nothing recorded yet
        const record =
          getUpdatedSource(shape.source ?? null, now) ??
          (updated ? shape.source : null);
        if (record) {
          await host.recordSource(shape, shape.tag, record);
          shape.source = record;
        }
        if (shape.source?.dirty) {
          uncommitted.add(path);
        }
      } catch (e) {
        report.errors.push(`${where(shape)}: ${getMessage(e)}`);
      }
    }
    if (uncommitted.size) {
      report.uncommitted.push({ group, paths: [...uncommitted] });
    }
  }
  return report;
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

/**
 * Put a new shape showing a component on the current slide, recording which
 * version it shows.
 */
export async function insertComponent(
  host: PresentationHost,
  source: ProjectSource,
  files: ProjectFiles,
  component: Component,
): Promise<void> {
  const tag = getTag(component);
  let shape;
  if (component.kind === "figure") {
    const { path } = await files.resolve(component);
    shape = await host.insertFigure(tag, await files.getPicture(path));
  } else if (await files.isTable(component)) {
    shape = await host.insertTable(tag, await files.getTableRows(component));
  } else {
    shape = await host.insertValue(tag, await files.getValueText(component));
  }
  const record = await getFileSource(source, files, component);
  await host.recordSource(shape, tag, record);
}

/**
 * Put a value at the cursor in selected text, returning whether it shows
 * now, rather than when Calkit next fills the deck.
 */
export async function insertInlineValue(
  host: PresentationHost,
  source: ProjectSource,
  files: ProjectFiles,
  component: Component,
): Promise<boolean> {
  const tag = getTag(component);
  const shape = await host.insertInlineValue(
    tag,
    await files.getValueText(component),
  );
  if (shape === null) {
    return false;
  }
  const record = await getFileSource(source, files, component);
  await host.recordSource(shape, tag, record);
  return true;
}
