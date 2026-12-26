/**
 * The Calkit hub the add-in reads projects from: signing in with its device
 * flow, as the CLI and browser extension do, and the requests for a
 * project's figures, results, tables, and files.
 */

/** Where a hub's web app and API are. */
export interface Hub {
  webUrl: string;
  apiUrl: string;
}

/** Somewhere to keep the session, e.g., localStorage. */
export interface KeyValueStore {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}

export interface Credentials {
  accessToken: string;
  refreshToken: string | null;
  expiresAt: number;
}

export interface User {
  email: string;
  full_name?: string | null;
}

export interface Project {
  owner_account_name: string;
  name: string;
  title: string;
}

/**
 * The Git repo a project is in, as a shape records it: its web URL, and the
 * project's folder in it, unless it's at the top.
 */
export interface RepoInfo {
  git_repo_url?: string;
  project_path?: string;
}

/** Where a file came from, as the hub and the local link both say it. */
export interface Provenance {
  exists?: boolean;
  stage?: string | null;
  /** The app its stage exports with, e.g., Inkscape. */
  stage_app?: string | null;
  /** What to open to change it. */
  source?: string | null;
  /** Stages to run for it to be up to date, including ones it's made from. */
  stale_stages?: string[];
  stale_reason?: "pipeline" | "frozen" | null;
}

export interface Figure {
  path: string;
  title: string;
  description?: string | null;
  content?: string | null;
  url?: string | null;
  thumbnail?: string | null;
}

export interface Result {
  path: string;
  title: string;
  description?: string | null;
  key?: string | null;
}

export interface Table {
  path: string;
  title: string;
  description?: string | null;
}

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

export class NotSignedInError extends ApiError {
  constructor(message = "Not signed in") {
    super(401, message);
    this.name = "NotSignedInError";
  }
}

// Phrases the hub answers with when a token is missing, expired, or revoked,
// as the browser extension matches them, since a 401 or 403 alone can be
// about something else, e.g., a project the user can't read
const CREDENTIAL_FAILURES = [
  "could not validate credentials",
  "invalid token",
  "token invalid",
  "token has expired",
  "token has been deactivated",
  "invalid token scope",
  "not authenticated",
  "invalid refresh token",
  "refresh token has expired",
];
// Renewed a little early, so a request doesn't carry a token dying in flight
const REFRESH_MARGIN_MS = 30_000;

function isCredentialFailure(detail: string): boolean {
  const lowered = detail.toLowerCase();
  return CREDENTIAL_FAILURES.some((phrase) => lowered.includes(phrase));
}

async function readError(resp: Response): Promise<string> {
  try {
    const body = await resp.clone().json();
    if (typeof body?.detail === "string") {
      return body.detail;
    }
    if (Array.isArray(body?.detail) && body.detail.length) {
      return body.detail.map((d: { msg?: string }) => d.msg).join(", ");
    }
  } catch {
    // The status text says enough
  }
  return resp.statusText || `Request failed with status ${resp.status}`;
}

/** Encode each segment of a project path for a URL, keeping its slashes. */
export function encodePath(path: string): string {
  return path.split("/").map(encodeURIComponent).join("/");
}

/** Bytes from base64, as the hub sends file content. */
export function decodeBase64(text: string): Uint8Array {
  const binary = atob(text);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) {
    bytes[i] = binary.charCodeAt(i);
  }
  return bytes;
}

/** A client for one hub, keeping its session in `store`. */
export class HubClient {
  readonly hub: Hub;
  private readonly store: KeyValueStore;
  private readonly fetchFn: typeof fetch;

  constructor(hub: Hub, store: KeyValueStore, fetchFn?: typeof fetch) {
    this.hub = hub;
    this.store = store;
    // Bound, since a webview's fetch throws when called on another object
    this.fetchFn = fetchFn ?? fetch.bind(globalThis);
  }

  private get storeKey(): string {
    return `calkit.credentials.${this.hub.apiUrl}`;
  }

  getCredentials(): Credentials | null {
    const text = this.store.getItem(this.storeKey);
    if (!text) {
      return null;
    }
    try {
      return JSON.parse(text) as Credentials;
    } catch {
      return null;
    }
  }

  setCredentials(credentials: Credentials | null): void {
    if (credentials === null) {
      this.store.removeItem(this.storeKey);
    } else {
      this.store.setItem(this.storeKey, JSON.stringify(credentials));
    }
  }

  get signedIn(): boolean {
    return this.getCredentials() !== null;
  }

  private async refresh(): Promise<string> {
    const credentials = this.getCredentials();
    if (!credentials?.refreshToken) {
      this.setCredentials(null);
      throw new NotSignedInError();
    }
    const resp = await this.fetchFn(`${this.hub.apiUrl}/login/refresh`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: credentials.refreshToken }),
    });
    // A rejected refresh token never works again, but a 502 while the hub
    // restarts says nothing about it
    if (resp.status === 401 || resp.status === 403) {
      this.setCredentials(null);
      throw new NotSignedInError(await readError(resp));
    }
    if (!resp.ok) {
      throw new ApiError(resp.status, await readError(resp));
    }
    const token = await resp.json();
    this.setCredentials({
      accessToken: token.access_token,
      refreshToken: token.refresh_token ?? credentials.refreshToken,
      expiresAt: Date.now() + (token.expires_in ?? 1800) * 1000,
    });
    return token.access_token;
  }

  private async getAccessToken(): Promise<string> {
    const credentials = this.getCredentials();
    if (!credentials) {
      throw new NotSignedInError();
    }
    if (credentials.expiresAt - REFRESH_MARGIN_MS > Date.now()) {
      return credentials.accessToken;
    }
    return this.refresh();
  }

  /** Call the API with the session, renewing its token if it's rejected. */
  async request<T>(
    path: string,
    options: {
      method?: "GET" | "POST";
      query?: Record<string, string | number | boolean | null | undefined>;
      body?: unknown;
      anonymous?: boolean;
    } = {},
  ): Promise<T> {
    const url = new URL(this.hub.apiUrl + path);
    for (const [key, value] of Object.entries(options.query ?? {})) {
      if (value !== undefined && value !== null) {
        url.searchParams.set(key, String(value));
      }
    }
    const send = (token: string | null) =>
      this.fetchFn(url.toString(), {
        method: options.method ?? "GET",
        headers: {
          ...(options.body !== undefined
            ? { "Content-Type": "application/json" }
            : {}),
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
        body:
          options.body !== undefined ? JSON.stringify(options.body) : undefined,
      });
    let token = options.anonymous ? null : await this.getAccessToken();
    let resp = await send(token);
    if (
      !options.anonymous &&
      (resp.status === 401 || resp.status === 403) &&
      isCredentialFailure(await readError(resp))
    ) {
      token = await this.refresh();
      resp = await send(token);
    }
    if (!resp.ok) {
      const detail = await readError(resp);
      if (isCredentialFailure(detail)) {
        this.setCredentials(null);
        throw new NotSignedInError(detail);
      }
      throw new ApiError(resp.status, detail);
    }
    return (await resp.json()) as T;
  }

  /**
   * Sign in with the device flow: get a code, send the user to the hub to
   * approve it with `openUrl`, and poll until the hub hands over tokens or
   * `isCancelled` says they gave up.
   */
  async signIn(
    openUrl: (url: string) => void,
    isCancelled: () => boolean = () => false,
    hostname = "PowerPoint add-in",
  ): Promise<User> {
    const auth = await this.request<{
      device_code: string;
      verification_uri: string;
      expires_in: number;
      interval: number;
    }>("/login/device", {
      method: "POST",
      body: { hostname },
      anonymous: true,
    });
    openUrl(auth.verification_uri);
    const deadline = Date.now() + auth.expires_in * 1000;
    const intervalMs = Math.max(auth.interval, 1) * 1000;
    while (Date.now() < deadline) {
      await new Promise((resolve) => setTimeout(resolve, intervalMs));
      if (isCancelled()) {
        throw new Error("Sign-in canceled");
      }
      const resp = await this.fetchFn(`${this.hub.apiUrl}/login/device/token`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ device_code: auth.device_code }),
      });
      if (resp.status === 202) {
        continue;
      }
      if (!resp.ok) {
        throw new Error(`Sign-in failed: ${await readError(resp)}`);
      }
      const token = await resp.json();
      if (!token.access_token) {
        continue;
      }
      this.setCredentials({
        accessToken: token.access_token,
        refreshToken: token.refresh_token ?? null,
        expiresAt: Date.now() + (token.expires_in ?? 1800) * 1000,
      });
      return this.getUser();
    }
    throw new Error("Sign-in timed out");
  }

  signOut(): void {
    this.setCredentials(null);
  }

  getUser(): Promise<User> {
    return this.request<User>("/user");
  }

  async listProjects(search: string): Promise<Project[]> {
    const page = await this.request<{ data: Project[] }>("/projects", {
      query: {
        search_for: search || null,
        limit: 50,
        min_access_level: "read",
      },
    });
    return page.data;
  }

  private projectPath(project: ProjectRef): string {
    return (
      `/projects/${encodeURIComponent(project.owner)}/` +
      encodeURIComponent(project.name)
    );
  }

  /** A page of the project's figures, with small previews. */
  async listFigures(
    project: ProjectRef,
    search: string,
    offset = 0,
  ): Promise<{ items: Figure[]; total: number }> {
    return this.request(`${this.projectPath(project)}/figures`, {
      query: {
        q: search || null,
        offset,
        limit: 24,
        thumbnails: true,
      },
    });
  }

  listResults(project: ProjectRef): Promise<Result[]> {
    return this.request(`${this.projectPath(project)}/results`);
  }

  listTables(project: ProjectRef): Promise<Table[]> {
    return this.request(`${this.projectPath(project)}/tables`, {
      query: { include_content: false },
    });
  }

  async getRepoInfo(project: ProjectRef): Promise<RepoInfo> {
    const info = await this.request<{
      git_repo_url?: string | null;
      path?: string | null;
    }>(this.projectPath(project));
    const url = getWebUrl(info.git_repo_url ?? "");
    return {
      ...(url ? { git_repo_url: url } : {}),
      ...(info.path ? { project_path: info.path } : {}),
    };
  }

  getProvenance(project: ProjectRef, path: string): Promise<Provenance> {
    return this.request(`${this.projectPath(project)}/provenance`, {
      query: { path },
    });
  }

  /** Every file path in the project, for files nothing declares. */
  listPaths(project: ProjectRef): Promise<string[]> {
    return this.request(`${this.projectPath(project)}/contents-paths`);
  }

  /**
   * A file's bytes, inlined by the hub when it's small, or else from the
   * storage URL it gives.
   */
  async getFile(project: ProjectRef, path: string): Promise<Uint8Array> {
    return (await this.getFileAtCommit(project, path)).bytes;
  }

  /** A file's bytes, and the commit the hub read it at. */
  async getFileAtCommit(
    project: ProjectRef,
    path: string,
  ): Promise<{ bytes: Uint8Array; commit: string | null }> {
    const item = await this.request<{
      content?: string | null;
      url?: string | null;
      type?: string | null;
      commit_sha?: string | null;
    }>(`${this.projectPath(project)}/contents/${encodePath(path)}`);
    if (item.type === "dir") {
      throw new Error(`${path} is a folder`);
    }
    const commit = item.commit_sha ?? null;
    if (item.content) {
      return { bytes: decodeBase64(item.content), commit };
    }
    if (item.url) {
      const resp = await this.fetchFn(item.url);
      if (!resp.ok) {
        throw new ApiError(resp.status, `Failed to download ${path}`);
      }
      return { bytes: new Uint8Array(await resp.arrayBuffer()), commit };
    }
    throw new Error(`${path} isn't in the project's storage; push it`);
  }

  async getText(project: ProjectRef, path: string): Promise<string> {
    return new TextDecoder("utf-8", { ignoreBOM: true }).decode(
      await this.getFile(project, path),
    );
  }
}

/**
 * A repo's web URL without any credentials, as `calkit.git.get_web_url`
 * gives it, or null if it isn't on the web.
 */
export function getWebUrl(url: string): string | null {
  try {
    const { protocol, host, pathname } = new URL(url);
    return ["http:", "https:"].includes(protocol)
      ? `${protocol}//${host}${pathname
          .replace(/\/+$/, "")
          .replace(/\.git$/, "")}`
      : null;
  } catch {
    return null;
  }
}

/** A project by its owner and name, as the deck remembers it. */
export interface ProjectRef {
  owner: string;
  name: string;
}

/** A project's reference from how the hub lists it. */
export function getProjectRef(project: Project): ProjectRef {
  return { owner: project.owner_account_name, name: project.name };
}

/**
 * The hub serving the add-in, whose API is on its `api` subdomain, or one
 * the build names, e.g., for development.
 */
export function getServingHub(
  location: {
    origin: string;
    hostname: string;
    protocol: string;
    port: string;
  },
  apiUrl?: string,
  webUrl?: string,
): Hub {
  if (apiUrl) {
    // A path, e.g., '/_api', is the dev server proxying the API
    const absolute = apiUrl.startsWith("/") ? location.origin + apiUrl : apiUrl;
    return {
      webUrl: (webUrl || location.origin).replace(/\/+$/, ""),
      apiUrl: absolute.replace(/\/+$/, ""),
    };
  }
  const host = location.hostname.startsWith("api.")
    ? location.hostname
    : `api.${location.hostname}`;
  return {
    webUrl: location.origin,
    apiUrl: `${location.protocol}//${host}${
      location.port ? `:${location.port}` : ""
    }`,
  };
}
