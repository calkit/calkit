/**
 * Bringing a presentation's linked shapes up to date with a project, and
 * putting new ones in, whichever app the presentation is in.
 */
import { load as loadYaml } from "js-yaml";

import { getPicture, type Picture } from "./figures";
import type { LinkedShape, PresentationHost } from "./host";
import { getNames, getParameters, type ProjectInfo } from "./project";
import { getTableRows, padRows } from "./tables";
import {
  getLabel,
  getTag,
  resolveComponent,
  TEXT_KINDS,
  type Component,
  type LinkProject,
} from "./tags";
import {
  getResultRows,
  getRows,
  getText,
  getValueText,
  MissingKeyError,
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

  /** What a shape showing a value or a parameter shows. */
  async getValueText(linked: Component): Promise<string> {
    const component = await this.resolve(linked);
    if (component.kind === "parameter") {
      const params = getParameters(await this.getInfo(), component.stage);
      if (!(component.name! in params)) {
        throw new Error(`There's no parameter '${component.name}'`);
      }
      return getText(params[component.name!], component.format);
    }
    if (component.key === null) {
      throw new Error(`${getTag(component)} has no key`);
    }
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
   * What a table showing a table, a result, or parameters shows: a
   * table's cells, header first, or keys beside their values.
   */
  async getTableRows(linked: Component): Promise<string[][]> {
    const component = await this.resolve(linked);
    let rows: string[][];
    if (component.kind === "parameters") {
      rows = getRows(getParameters(await this.getInfo(), component.stage));
      if (!rows.length) {
        throw new Error("There are no parameters");
      }
    } else if (component.kind === "result") {
      try {
        rows = getResultRows(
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
 * with links to the projects in `local` read as the presentation's own.
 */
export async function updateAll(
  host: PresentationHost,
  files: ProjectFiles,
  local: LinkProject[],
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
  if (TEXT_KINDS.includes(c.kind)) {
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
  } else if (TEXT_KINDS.includes(component.kind)) {
    await host.insertValue(tag, await files.getValueText(component));
  } else {
    await host.insertTable(tag, await files.getTableRows(component));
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
