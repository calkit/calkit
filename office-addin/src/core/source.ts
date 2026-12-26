/**
 * Where the add-in reads a project from: its checkout on this machine,
 * through the local link, so what isn't pushed yet shows, or else the hub.
 */
import type {
  Figure,
  HubClient,
  ProjectRef,
  Provenance,
  RepoInfo,
  Result,
  Table,
} from "./hub";
import type { LocalLink } from "./local";
import { isSameProject, type FileSource, type LinkProject } from "./tags";

export interface ProjectSource {
  readonly project: ProjectRef;
  /** Whether it's the checkout on this machine rather than the hub. */
  readonly local: boolean;
  listFigures(search: string): Promise<Figure[]>;
  /** Results and tables the project declares, if the source knows them. */
  listResults(): Promise<Result[]>;
  listTables(): Promise<Table[]>;
  listPaths(): Promise<string[]>;
  getFile(path: string): Promise<Uint8Array>;
  /** What to record on a shape showing a file with these bytes. */
  getFileSource(path: string, bytes: Uint8Array): Promise<FileSource>;
  /**
   * Where a file came from, with `fresh` for a pipeline checked just now
   * rather than moments ago, e.g., before a script was edited.
   */
  getProvenance(path: string, fresh?: boolean): Promise<Provenance>;
}

export async function getHash(bytes: Uint8Array): Promise<string> {
  const digest = await crypto.subtle.digest(
    "SHA-256",
    bytes as Uint8Array<ArrayBuffer>,
  );
  return Array.from(new Uint8Array(digest))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
}

export class HubSource implements ProjectSource {
  readonly local = false;
  private readonly commits = new Map<string, string | null>();
  private repo: Promise<RepoInfo> | null = null;

  constructor(
    private readonly client: HubClient,
    readonly project: ProjectRef,
  ) {}

  async listFigures(search: string): Promise<Figure[]> {
    return (await this.client.listFigures(this.project, search)).items;
  }

  listResults(): Promise<Result[]> {
    return this.client.listResults(this.project);
  }

  listTables(): Promise<Table[]> {
    return this.client.listTables(this.project);
  }

  listPaths(): Promise<string[]> {
    return this.client.listPaths(this.project);
  }

  async getFile(path: string): Promise<Uint8Array> {
    const { bytes, commit } = await this.client.getFileAtCommit(
      this.project,
      path,
    );
    this.commits.set(path, commit);
    return bytes;
  }

  async getFileSource(path: string, bytes: Uint8Array): Promise<FileSource> {
    // Not knowing the repo is no reason to fail
    this.repo ??= this.client.getRepoInfo(this.project).catch(() => ({}));
    const commit = this.commits.get(path) ?? null;
    return {
      sha256: await getHash(bytes),
      commit,
      dirty: commit === null ? null : false,
      ...(await this.repo),
    };
  }

  getProvenance(path: string): Promise<Provenance> {
    return this.client.getProvenance(this.project, path);
  }
}

export class LocalSource implements ProjectSource {
  readonly local = true;

  constructor(
    private readonly link: LocalLink,
    readonly project: ProjectRef,
  ) {}

  async listFigures(search: string): Promise<Figure[]> {
    const q = search.toLowerCase();
    return (await this.link.listFigures(this.project)).filter(
      (f) =>
        f.path.toLowerCase().includes(q) || f.title.toLowerCase().includes(q),
    );
  }

  async listResults(): Promise<Result[]> {
    return [];
  }

  async listTables(): Promise<Table[]> {
    return [];
  }

  listPaths(): Promise<string[]> {
    return this.link.listPaths(this.project);
  }

  getFile(path: string): Promise<Uint8Array> {
    return this.link.getFile(this.project, path);
  }

  async getFileSource(path: string, bytes: Uint8Array): Promise<FileSource> {
    const source = await this.link.getFileSource(this.project, path);
    const sha256 = await getHash(bytes);
    // Changed since it was read, so which version was shown isn't known
    return source.sha256 === sha256
      ? source
      : { ...source, sha256, commit: null, dirty: null };
  }

  getProvenance(path: string, fresh = false): Promise<Provenance> {
    return this.link.getProvenance(this.project, path, fresh);
  }
}

/** Where what a presentation shows can be read from. */
export interface Origins {
  /** The project the presentation is in, or was last updated in. */
  current: { project: LinkProject; source: ProjectSource } | null;
  /** The link to this machine, or null if it isn't running. */
  link: LocalLink | null;
  client: HubClient;
}

/**
 * Where a project a presentation shows files from is read: the one it's in,
 * including if that's since been renamed or forked, going by the `recorded`
 * sources, else its checkout on this machine, else its hub, if that's the
 * one serving the add-in.
 */
export async function openProject(
  { current, link, client }: Origins,
  project: LinkProject,
  recorded: FileSource[],
): Promise<ProjectSource> {
  const { owner, name } = project;
  const hub = new URL(client.hub.webUrl).host.toLowerCase();
  if (current) {
    const { source } = current;
    if (
      source.local
        ? isSameProject(current.project, project) ||
          (link !== null &&
            (await link.isFromProject(source.project, project, recorded)))
        : isSameProject(current.project, project) && project.hub === hub
    ) {
      return source;
    }
  }
  if (link !== null && (await link.getCheckout({ owner, name })) !== null) {
    return new LocalSource(link, { owner, name });
  }
  if (hub !== project.hub) {
    throw new Error(`not on this machine, and on another hub, ${project.hub}`);
  }
  if (!client.signedIn) {
    throw new Error("not on this machine; sign in to read it from the hub");
  }
  return new HubSource(client, { owner, name });
}
