/**
 * Where the add-in reads a project from: its checkout on this machine,
 * through the local link, so what isn't pushed yet shows, or else the hub.
 */
import type {
  Figure,
  HubClient,
  ProjectRef,
  RepoInfo,
  Result,
  Table,
} from "./hub";
import type { LocalLink } from "./local";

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
  /**
   * The project's Git repo, or null if the source can't say, given the one
   * the presentation already records for it, if it does.
   */
  getRepoInfo(recorded: RepoInfo | null): Promise<RepoInfo | null>;
}

export class HubSource implements ProjectSource {
  readonly local = false;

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

  getFile(path: string): Promise<Uint8Array> {
    return this.client.getFile(this.project, path);
  }

  getRepoInfo(): Promise<RepoInfo | null> {
    return this.client.getRepoInfo(this.project);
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

  getRepoInfo(recorded: RepoInfo | null): Promise<RepoInfo | null> {
    return this.link.getRepoInfo(this.project, recorded);
  }
}
