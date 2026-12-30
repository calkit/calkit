/**
 * Calkit on this machine, reached through the link `calkit office link`
 * serves on localhost, so a deck can work with the project it's saved in:
 * its files as they are here, its status, and running, opening, and saving.
 */
import { decodeBase64, type ProjectRef, type Provenance } from "./hub";
import {
  getProjectUri,
  type Component,
  type ComponentKind,
  type FileSource,
  type LinkProject,
} from "./tags";

export const LOCAL_LINK_URL = "https://localhost:43117/";

/** Where a deck open in the app is, and the project it's in, if any. */
export interface DeckInfo {
  local: boolean;
  path?: string;
  root?: string | null;
  rel_path?: string | null;
  project?: string | null;
  export_stages?: string[];
  in_presentations?: boolean;
  hub_url?: string | null;
}

/** What a checkout has that isn't committed and pushed. */
export interface CheckoutStatus {
  path: string;
  branch: string | null;
  /** Up to 50 of them. */
  unsaved_files: string[];
  n_unsaved_files: number;
  commits_ahead: number;
  [key: string]: unknown;
}

export interface StageStatus {
  status: "up-to-date" | "stale" | "not-run" | "always-run";
  [key: string]: unknown;
}

/** A checkout's pipeline, as the hub summarizes one. */
export interface Pipeline {
  /** The stages, in calkit.yaml's order. */
  ck_stages: string[];
  stage_statuses: Record<string, StageStatus>;
  error?: string | null;
  [key: string]: unknown;
}

/**
 * A shape, or a value in its text, showing what one or more of the
 * project's files have, as `calkit office connect-pptx` finds them.
 */
export interface LinkSuggestion {
  slide: number;
  shape: string;
  index: number;
  kind: ComponentKind;
  candidates: Component[];
  /** e.g., "exact", "similar", "cells", or "formatted". */
  match: string;
  text: string | null;
  start: number | null;
}

export type JobKind = "run" | "save";

export interface Job {
  id: string;
  kind: string;
  status: "queued" | "running" | "succeeded" | "failed";
  output?: string | null;
  error?: string | null;
  progress?: unknown;
}

export class LocalLinkError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "LocalLinkError";
  }
}

/** A project on this machine, with the host of the hub it's on. */
export interface LocalProject extends ProjectRef {
  title: string | null;
  hub: string;
}

/** A request to the link, answered as the browser extension's host answers. */
export class LocalLink {
  private readonly url: string;
  private readonly fetchFn: typeof fetch;
  private nextId = 1;

  constructor(url = LOCAL_LINK_URL, fetchFn: typeof fetch = fetch) {
    this.url = url;
    this.fetchFn = fetchFn.bind(globalThis);
  }

  async request<T>(
    type: string,
    params: Record<string, unknown> = {},
    timeoutMs = 60_000,
  ): Promise<T> {
    const id = this.nextId++;
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    let resp: Response;
    try {
      resp = await this.fetchFn(this.url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...params, id, type }),
        signal: controller.signal,
      });
    } catch {
      throw new LocalLinkError("Calkit isn't running on this machine");
    } finally {
      clearTimeout(timer);
    }
    if (!resp.ok) {
      throw new LocalLinkError(`Calkit refused it (${resp.status})`);
    }
    const reply = (await resp.json()) as {
      ok: boolean;
      result?: T;
      error?: string;
    };
    if (!reply.ok) {
      // A request or job added since the Calkit here was released
      if (/^(Unknown request type|Unsupported job)/.test(reply.error ?? "")) {
        throw new LocalLinkError("Update Calkit: run 'calkit upgrade'");
      }
      throw new Error(reply.error || "It failed");
    }
    return reply.result as T;
  }

  /** Calkit's version here, or null if the link isn't running. */
  async ping(): Promise<string | null> {
    try {
      const result = await this.request<{ version: string }>("ping", {}, 3000);
      return result.version;
    } catch {
      return null;
    }
  }

  async listProjects(): Promise<LocalProject[]> {
    const result = await this.request<{ projects: LocalProject[] }>(
      "office.projects",
    );
    return result.projects;
  }

  getDeck(url: string): Promise<DeckInfo> {
    return this.request("office.deck", { url });
  }

  async getCheckout(project: ProjectRef): Promise<string | null> {
    const result = await this.request<{ path: string | null }>(
      "checkouts.get",
      { project: getProjectName(project) },
    );
    return result.path;
  }

  async getStatus(project: ProjectRef): Promise<CheckoutStatus | null> {
    const result = await this.request<{ checkouts: CheckoutStatus[] }>(
      "project.status",
      { project: getProjectName(project) },
    );
    return result.checkouts[0] ?? null;
  }

  getPipeline(project: ProjectRef): Promise<Pipeline> {
    return this.request(
      "project.pipeline",
      { project: getProjectName(project) },
      120_000,
    );
  }

  getProvenance(
    project: ProjectRef,
    path: string,
    fresh = false,
  ): Promise<Provenance> {
    return this.request(
      "project.provenance",
      { project: getProjectName(project), path, fresh },
      120_000,
    );
  }

  async listFigures(
    project: ProjectRef,
  ): Promise<Array<{ path: string; title: string }>> {
    const result = await this.request<{
      items: Array<{ path: string; title: string }>;
    }>("project.figures", { project: getProjectName(project) });
    return result.items;
  }

  listPaths(project: ProjectRef): Promise<string[]> {
    return this.request("project.contentPaths", {
      project: getProjectName(project),
    });
  }

  async getFile(project: ProjectRef, path: string): Promise<Uint8Array> {
    const result = await this.request<{ content: string }>("office.readFile", {
      project: getProjectName(project),
      path,
    });
    return decodeBase64(result.content);
  }

  /** What to record on a shape showing a file. */
  getFileSource(project: ProjectRef, path: string): Promise<FileSource> {
    return this.request("office.source", {
      project: getProjectName(project),
      path,
    });
  }

  /**
   * Whether what a presentation shows from a project named `linked`,
   * recorded as `sources`, is from the one here, e.g., it's been renamed.
   */
  async isFromProject(
    project: ProjectRef,
    linked: LinkProject,
    sources: FileSource[],
  ): Promise<boolean> {
    const result = await this.request<{ from_project: boolean }>(
      "office.isFromProject",
      {
        project: getProjectName(project),
        linked: getProjectUri(linked),
        sources,
      },
    );
    return result.from_project;
  }

  /** Open the project in its editor, e.g., VS Code, at a file if given. */
  async open(project: ProjectRef, path: string | null = null): Promise<void> {
    await this.request("project.open", {
      project: getProjectName(project),
      path,
    });
  }

  /** Open a file in the app it's edited in, e.g., a deck in PowerPoint. */
  async openInApp(project: ProjectRef, path: string): Promise<void> {
    await this.request("project.openInApp", {
      project: getProjectName(project),
      path,
    });
  }

  /** What a deck, as it's open, shows from the project, not yet linked. */
  async findComponents(
    project: ProjectRef,
    content: string,
  ): Promise<LinkSuggestion[]> {
    const result = await this.request<{ suggestions: LinkSuggestion[] }>(
      "office.findComponents",
      { project: getProjectName(project), content },
      300_000,
    );
    return result.suggestions;
  }

  /** Add a stage exporting a deck to a PDF beside it, committed. */
  addExportStage(
    project: ProjectRef,
    path: string,
  ): Promise<{ name: string; output: string }> {
    return this.request(
      "office.addExportStage",
      { project: getProjectName(project), path },
      120_000,
    );
  }

  startJob(
    project: ProjectRef,
    kind: JobKind,
    params: Record<string, unknown> = {},
  ): Promise<Job> {
    return this.request("job.start", {
      ...params,
      project: getProjectName(project),
      kind,
    });
  }

  getJob(jobId: string): Promise<Job> {
    return this.request("job.get", { job_id: jobId });
  }

  /** Wait for a job to finish, reporting what it's doing as it goes. */
  async waitForJob(
    job: Job,
    onProgress: (job: Job) => void = () => {},
    intervalMs = 1000,
  ): Promise<Job> {
    let current = job;
    while (current.status === "queued" || current.status === "running") {
      onProgress(current);
      await new Promise((resolve) => setTimeout(resolve, intervalMs));
      current = await this.getJob(current.id);
    }
    if (current.status === "failed") {
      throw new Error(current.error || "It failed");
    }
    return current;
  }
}

export function getProjectName(project: ProjectRef): string {
  return `${project.owner}/${project.name}`;
}

/** A project's reference from its `owner/name`, or null if it isn't one. */
export function parseProjectName(
  name: string | null | undefined,
): ProjectRef | null {
  const parts = (name ?? "").split("/");
  if (parts.length !== 2 || !parts[0] || !parts[1]) {
    return null;
  }
  return { owner: parts[0], name: parts[1] };
}

/** The projects whose title or `owner/name` has every word searched for. */
export function searchProjects(
  projects: LocalProject[],
  search: string,
): LocalProject[] {
  const words = search.toLowerCase().split(/\s+/).filter(Boolean);
  return projects.filter((p) => {
    const text = `${p.title ?? ""} ${getProjectName(p)}`.toLowerCase();
    return words.every((word) => text.includes(word));
  });
}

/** The last line a running job printed, to show what it's doing. */
export function getJobLine(job: Job): string {
  const lines = (job.output ?? "")
    .split("\n")
    .map((line) => line.trim())
    .filter((line) => line !== "");
  return lines.length ? lines[lines.length - 1] : "";
}
