/**
 * The service worker: signs in, calls hubs and this machine, and answers
 * requests from content scripts and pages.
 */
import { ApiError, NotSignedInError, request } from "../core/api";
import {
  announceAuthChange,
  getAuthState,
  signIn,
  signOut,
} from "../core/auth";
import { hubUrlFromCalkitYaml } from "../core/calkit-yaml";
import {
  askLocal,
  disconnectLocal,
  forgetLocalStatus,
  getLocalStatus,
  getLocalSynctexText,
  LocalError,
  type LocalJob,
} from "../core/local";
import {
  HUBS,
  isLoopbackHost,
  resolveHubByWebUrl,
  visibleHubs,
  type Hub,
} from "../core/hubs";
import type { Envelope, Request } from "../core/messages";
import {
  getCurrentHub,
  getKnownEmail,
  getSettingsView,
  setSettings,
} from "../core/storage";
import type {
  CalkitYamlInfo,
  ContentsItem,
  DvcOutput,
  TextDiff,
  FiguresPage,
  GithubRepo,
  GoogleFile,
  GoogleFileExportStage,
  GoogleFileProject,
  ExportStage,
  ImportUpdate,
  PipelineRun,
  ProjectPipeline,
  PipelineRuns,
  OverleafLookup,
  OverleafSyncResponse,
  OverleafSyncStatus,
  ProjectPublic,
  ProjectsPublic,
  Provenance,
  PullRequestRefs,
  ReferenceNote,
  ReferenceSearchMatch,
  References,
  Result,
  StageFromScriptOrNotebookResponse,
  Table,
} from "../core/types";

function projectPath(owner: string, project: string): string {
  return `/projects/${encodeURIComponent(owner)}/${encodeURIComponent(
    project,
  )}`;
}

// The session Overleaf's web app signs in with, which lets the hub sync for
// users without Overleaf Premium, whose Git integration needs a token
const OVERLEAF_URL = "https://www.overleaf.com";
const OVERLEAF_SESSION_COOKIE = "overleaf_session2";
const OVERLEAF_GIT_SETTINGS = `${OVERLEAF_URL}/user/settings#git-integration`;
// Settings tabs opened to get a Git token, mapped to the tab that asked, kept
// in session storage since the service worker can stop between messages
const TOKEN_TABS_KEY = "overleafTokenTabs";

async function getTokenTabs(): Promise<Record<string, number>> {
  const stored = await chrome.storage.session.get(TOKEN_TABS_KEY);
  return (stored[TOKEN_TABS_KEY] as Record<string, number>) ?? {};
}

const MAX_PREVIEW_BYTES = 2_000_000;
const MAX_VIEWER_BYTES = 25_000_000;

/**
 * Read an artifact into a data URL so a panel can preview it.
 *
 * A panel lives in the host page's DOM, so the page's own content security
 * policy governs what it may load, and sites like GitHub don't allow images
 * from object storage. Fetching here instead works because the extension's
 * host permissions aren't subject to the page's policy, and the data URL that
 * comes back is something the page's policy does allow.
 */
async function fetchDataUrl(
  url: string,
  options: { imageOnly?: boolean; maxBytes?: number } = {},
): Promise<string> {
  const parsed = new URL(url);
  // Plain http only for this machine, where a development stack has no
  // certificates -- and where object storage answers on its own
  // subdomain, so the artifact URL isn't the hub's host
  if (
    parsed.protocol !== "https:" &&
    !(parsed.protocol === "http:" && isLoopbackHost(parsed.hostname))
  ) {
    throw new Error("Only https artifact URLs can be viewed");
  }
  const resp = await fetch(url);
  if (!resp.ok) {
    throw new Error(`Could not fetch artifact (${resp.status})`);
  }
  const blob = await resp.blob();
  if (options.imageOnly && !blob.type.startsWith("image/")) {
    throw new Error("Artifact is not an image");
  }
  if (blob.size > (options.maxBytes ?? MAX_PREVIEW_BYTES)) {
    throw new Error("Artifact is too large to view here; download it instead");
  }
  const buffer = new Uint8Array(await blob.arrayBuffer());
  // In chunks, because appending a character at a time reallocates the
  // string on every byte -- fine for a thumbnail, minutes of a frozen
  // service worker for the 25 MB a PDF is allowed to be. The chunk stays
  // well under the argument limit String.fromCharCode has when spread.
  const CHUNK = 0x8000;
  const parts: string[] = [];
  for (let i = 0; i < buffer.length; i += CHUNK) {
    parts.push(String.fromCharCode(...buffer.subarray(i, i + CHUNK)));
  }
  return `data:${blob.type};base64,${btoa(parts.join(""))}`;
}

/**
 * Read a repo's calkit.yaml straight from GitHub to learn which hub it
 * belongs to.
 *
 * This asks the project itself rather than asking a hub whether it has
 * heard of the repo, so a project on some other instance is recognised
 * instead of looking like it isn't a Calkit project at all. Only public
 * repos answer; a private one 404s here and the hub lookup covers it.
 */
async function readCalkitYaml(githubRepo: string): Promise<CalkitYamlInfo> {
  const url = `https://raw.githubusercontent.com/${githubRepo}/HEAD/calkit.yaml`;
  let resp: Response;
  try {
    resp = await fetch(url);
  } catch {
    return { present: false, hubUrl: null };
  }
  if (!resp.ok) {
    return { present: false, hubUrl: null };
  }
  // Resolved here, so the rule that an absent key means calkit.io lives
  // next to the parsing rather than in each caller
  return { present: true, hubUrl: hubUrlFromCalkitYaml(await resp.text()) };
}

// How long whether a project is on this machine is trusted, so each of
// a page's requests doesn't ask again
const LOCAL_CHECKOUT_TTL_MS = 30_000;
const JOB_POLL_MS = 2_000;

interface LocalCheckout {
  connected: boolean;
  path: string | null;
  paths: string[];
}

const localCheckouts = new Map<
  string,
  { at: number; checkout: Promise<LocalCheckout> }
>();

/**
 * The checkout of a project on this machine that answers for it instead
 * of the hub, if the extension is connected to Calkit here and it's
 * checked out.
 */
function getLocalCheckout(project: string): Promise<LocalCheckout> {
  const cached = localCheckouts.get(project);
  if (cached && Date.now() - cached.at < LOCAL_CHECKOUT_TTL_MS) {
    return cached.checkout;
  }
  const checkout = (async () => {
    const status = await getLocalStatus();
    if (!status.version) {
      return { connected: false, path: null, paths: [] };
    }
    try {
      const found = await askLocal<{ path: string | null; paths: string[] }>({
        type: "checkouts.get",
        project,
      });
      return { connected: true, ...found };
    } catch {
      return { connected: true, path: null, paths: [] };
    }
  })();
  localCheckouts.set(project, { at: Date.now(), checkout });
  return checkout;
}

// The job each script on this machine was last read in, by project and
// path, for making a stage from it
const detectJobs = new Map<string, string>();

/** Wait for a job Calkit here started to finish, failing if it did. */
async function waitForJob(job: LocalJob): Promise<LocalJob> {
  while (job.status === "queued" || job.status === "running") {
    await new Promise((resolve) => setTimeout(resolve, JOB_POLL_MS));
    job = await askLocal<LocalJob>({ type: "job.get", job_id: job.id });
  }
  if (job.status === "failed") {
    throw new LocalError(job.error ?? "It failed", job.error_status);
  }
  return job;
}

function toPipelineRun(job: LocalJob): PipelineRun {
  return {
    id: job.id,
    location: "local",
    status: job.status,
    created: job.created,
    started: job.started,
    finished: job.finished,
    git_rev: job.git_rev,
    branch: job.branch,
    error: job.error,
    output: job.output,
    progress: job.progress ?? null,
  };
}

/** The hub a message names, or the configured one. */
function hubFor(message: { hubUrl?: string }): Hub | undefined {
  return message.hubUrl ? resolveHubByWebUrl(message.hubUrl) : undefined;
}

async function handle(
  message: Request,
  sender: chrome.runtime.MessageSender,
): Promise<unknown> {
  switch (message.type) {
    case "auth.state":
      return getAuthState(hubFor(message));
    case "auth.signIn":
      return signIn(hubFor(message));
    case "auth.signOut":
      return signOut();
    case "settings.get":
      return getSettingsView();
    case "settings.set":
      return setSettings(message.update);
    case "hubs.get": {
      const current = await getCurrentHub();
      const settings = await getSettingsView();
      // A failed check hides a development hub, not the whole picker
      const permitted = await Promise.all(
        Object.values(HUBS).map((hub) =>
          chrome.permissions
            .contains({ origins: [`${hub.apiUrl}/*`] })
            .catch(() => false),
        ),
      );
      return {
        hubs: visibleHubs(
          await getKnownEmail(current.apiUrl),
          settings.hubName,
          Object.keys(HUBS).filter((_, i) => permitted[i]),
        ),
        current,
      };
    }
    case "projects.list":
      return request<ProjectsPublic>("/projects", {
        query: {
          search_for: message.searchFor,
          limit: message.limit ?? 100,
          min_access_level: message.minAccessLevel ?? "write",
          github_repo: message.githubRepo,
        },
      });
    case "projects.create":
      return request<ProjectPublic>("/projects", {
        method: "POST",
        body: {
          name: message.name,
          title: message.title,
          // Null rather than empty: the hub reads null as "make me one"
          // and validates anything else as a github.com URL
          git_repo_url: message.gitRepoUrl || null,
          git_repo_exists: Boolean(message.gitRepoUrl),
          is_public: message.isPublic,
        },
        hub: hubFor(message),
      });
    case "github.repos":
      // The hub proxies this with the user's GitHub token, so the repos
      // offered are the ones they can actually attach a project to
      return request<GithubRepo[]>("/user/github/repos", {
        query: { per_page: message.perPage ?? 100 },
      });
    case "github.installations":
      // Where the Calkit GitHub app is installed, without which the hub can't
      // create or update a project's repo
      return request<{ total_count: number }>("/user/github-app-installations");
    case "github.pullRequest":
      // Through the hub, which holds a GitHub token, so a private repo
      // resolves where an unauthenticated request would not
      return request<PullRequestRefs>(
        `${projectPath(message.owner, message.project)}/github-pulls/` +
          `${message.number}`,
        { hub: hubFor(message) },
      );
    case "github.calkitInfo":
      return readCalkitYaml(message.githubRepo);
    case "projects.byGithubRepo":
      // Read access on purpose, unlike the picker: browsing the DVC
      // artifacts behind a public repo you don't own is the point
      return request<ProjectsPublic>("/projects", {
        query: { github_repo: message.githubRepo },
        hub: hubFor(message),
      });
    case "project.contents":
      return request<ContentsItem>(
        `${projectPath(message.owner, message.project)}/contents`,
        {
          query: { path: message.path, ref: message.ref },
          hub: hubFor(message),
        },
      );
    case "project.dvcOutputs":
      return request<DvcOutput[]>(
        `${projectPath(message.owner, message.project)}/dvc-outputs`,
        { query: { ref: message.ref }, hub: hubFor(message) },
      );
    case "project.textDiff":
      return request<TextDiff>(
        `${projectPath(message.owner, message.project)}/dvc-outputs/text-diff`,
        {
          query: {
            path: message.path,
            base: message.base,
            head: message.head,
          },
          hub: hubFor(message),
        },
      );
    case "project.contentPaths": {
      // As they are on this machine, when it's here, including files not
      // saved yet, e.g., a script just written
      const local = `${message.owner}/${message.project}`;
      if ((await getLocalCheckout(local)).path) {
        return askLocal<string[]>({
          type: "project.contentPaths",
          project: local,
        });
      }
      return request<string[]>(
        `${projectPath(message.owner, message.project)}/contents-paths`,
      );
    }
    case "project.figures": {
      // As they are on this machine, when it's here, including ones not
      // pushed yet
      const local = `${message.owner}/${message.project}`;
      if ((await getLocalCheckout(local)).path) {
        return askLocal<FiguresPage>({
          type: "project.figures",
          project: local,
        });
      }
      // The hub pages at most 100 figures, so gather paths and titles only
      const items: FiguresPage["items"] = [];
      let total = 0;
      do {
        const page = await request<FiguresPage>(
          `${projectPath(message.owner, message.project)}/figures`,
          {
            query: {
              limit: 100,
              offset: items.length,
              include_content: false,
            },
          },
        );
        items.push(...page.items);
        total = page.items.length ? page.total : items.length;
      } while (items.length < total);
      return { items, total };
    }
    case "project.tables":
      return request<Table[]>(
        `${projectPath(message.owner, message.project)}/tables`,
      );
    case "project.results":
      return request<Result[]>(
        `${projectPath(message.owner, message.project)}/results`,
      );
    case "project.provenance": {
      // As it is on this machine, when it's here, including what isn't
      // pushed yet
      const local = `${message.owner}/${message.project}`;
      if ((await getLocalCheckout(local)).path) {
        return askLocal<Provenance>({
          type: "project.provenance",
          project: local,
          path: message.path,
          key: message.key,
        });
      }
      return request<Provenance>(
        `${projectPath(message.owner, message.project)}/provenance`,
        { query: { path: message.path, key: message.key } },
      );
    }
    case "project.stageFromScriptOrNotebook": {
      // Made from the script on this machine, and committed there, when
      // the project's here
      const local = `${message.owner}/${message.project}`;
      if ((await getLocalCheckout(local)).path) {
        const ask = (detectJob?: string) =>
          askLocal<StageFromScriptOrNotebookResponse>({
            type: "project.stageFromScriptOrNotebook",
            project: local,
            scriptPath: message.scriptPath,
            content: message.content,
            shows: message.shows,
            produces: message.produces,
            data: message.data ?? [],
            save: message.save ?? false,
            detectJob,
          });
        // Refused without reading the script
        if (message.content != null || message.data?.length) {
          return ask();
        }
        // Read in a job of its own, since that can take a while, e.g.,
        // for a notebook, and once for both seeing the stage and saving
        // it, unless the script's changed since
        const key = `${local}:${message.scriptPath}`;
        const known = detectJobs.get(key);
        if (known) {
          try {
            return await ask(known);
          } catch (e) {
            if (!/changed since it was read|No job/.test(String(e))) {
              throw e;
            }
          }
        }
        const job = await waitForJob(
          await askLocal<LocalJob>({
            type: "job.start",
            kind: "detect",
            project: local,
            scriptPath: message.scriptPath,
          }),
        );
        detectJobs.set(key, job.id);
        return ask(job.id);
      }
      return request<StageFromScriptOrNotebookResponse>(
        `${projectPath(message.owner, message.project)}` +
          "/pipeline/stages/from-script-or-notebook",
        {
          method: "POST",
          body: {
            script_path: message.scriptPath,
            content: message.content,
            shows: message.shows,
            produces: message.produces,
            data: message.data ?? [],
            save: message.save ?? false,
          },
        },
      );
    }
    case "project.recordOrigin": {
      // Recorded and committed on this machine when the project's here
      const local = `${message.owner}/${message.project}`;
      if ((await getLocalCheckout(local)).path) {
        return askLocal<{ path: string }>({
          type: "project.recordOrigin",
          project: local,
          path: message.path,
          importedFrom: message.importedFrom,
          createdBy: message.createdBy,
        });
      }
      // Recorded as a misc artifact, which the hub only takes for a path
      // nothing else declares
      return request<{ path: string }>(
        `${projectPath(message.owner, message.project)}/misc`,
        {
          method: "POST",
          body: {
            path: message.path,
            imported_from: message.importedFrom,
            created_by: message.createdBy,
            message: `Record where ${message.path} came from`,
          },
        },
      );
    }
    case "project.updateImport":
      return request<ImportUpdate>(
        `${projectPath(message.owner, message.project)}/imports/update`,
        { method: "POST", body: { path: message.path } },
      );
    case "project.pipeline": {
      // As it is on this machine, when it's here, rather than as pushed
      const project = `${message.owner}/${message.project}`;
      if ((await getLocalCheckout(project)).path) {
        return askLocal<ProjectPipeline>({ type: "project.pipeline", project });
      }
      return request<ProjectPipeline>(
        `${projectPath(message.owner, message.project)}/pipeline`,
      );
    }
    case "project.pipelineRuns": {
      // Run on this machine when it's here, rather than on GitHub Actions
      const project = `${message.owner}/${message.project}`;
      if ((await getLocalCheckout(project)).path) {
        const jobs = await askLocal<LocalJob[]>({
          type: "jobs.list",
          project,
          kind: "run",
        });
        const active = jobs.some(
          (j) => j.status === "queued" || j.status === "running",
        );
        return {
          runs: jobs.map(toPipelineRun),
          total: jobs.length,
          github_workflow: null,
          can_start: !active,
          cannot_start_reason: active
            ? "The pipeline is already running on this machine"
            : null,
        } satisfies PipelineRuns;
      }
      return request<PipelineRuns>(
        `${projectPath(message.owner, message.project)}/pipeline/runs`,
      );
    }
    case "project.pipelineRunLog":
      // Only runs on this machine keep a log here; GitHub has the others'
      return askLocal<{ log: string }>({
        type: "job.log",
        job_id: message.runId,
      });
    case "project.startPipelineRun": {
      const project = `${message.owner}/${message.project}`;
      const checkout = await getLocalCheckout(project);
      if (message.location === "local" && !checkout.path) {
        throw new Error(
          checkout.connected
            ? "Not on this machine; clone it from the Calkit panel first"
            : "Connect this machine first",
        );
      }
      if (
        message.location === "local" ||
        (!message.location && checkout.path)
      ) {
        return toPipelineRun(
          await askLocal<LocalJob>({
            type: "job.start",
            kind: "run",
            project,
            sync: message.sync ?? true,
          }),
        );
      }
      return request<PipelineRun>(
        `${projectPath(message.owner, message.project)}/pipeline/runs`,
        { method: "POST", body: { location: "github-actions" } },
      );
    }
    case "project.addExportStage": {
      const local = `${message.owner}/${message.project}`;
      if ((await getLocalCheckout(local)).path) {
        return askLocal<ExportStage>({
          type: "project.addExportStage",
          project: local,
          source: message.source,
          output: message.output,
          app: message.app || null,
          files: message.files ?? [],
        });
      }
      return request<ExportStage>(
        `${projectPath(message.owner, message.project)}/pipeline/stages/export`,
        {
          method: "POST",
          body: {
            source: message.source,
            output: message.output,
            app: message.app || null,
            files: message.files ?? [],
          },
        },
      );
    }
    case "content.imageDataUrl":
      return fetchDataUrl(message.url, { imageOnly: true });
    case "content.dataUrl":
      // The viewer page shows PDFs and notebooks too, which run
      // larger than an inline preview ever would
      return fetchDataUrl(message.url, { maxBytes: MAX_VIEWER_BYTES });
    case "overleaf.lookup": {
      // Calkit here knows its checkouts' Overleaf projects without the hub
      if ((await getLocalStatus()).version) {
        try {
          const found = await askLocal<OverleafLookup>({
            type: "overleaf.lookup",
            overleaf_project_id: message.overleafProjectId,
          });
          if (found.links.length) {
            return found;
          }
        } catch {
          // The hub may know it
        }
      }
      const lookup = await request<OverleafLookup>(
        `/user/overleaf-syncs/${encodeURIComponent(message.overleafProjectId)}`,
        {
          query: {
            active_project: message.activeProject,
            refresh: message.refresh,
          },
        },
      );
      // One the hub knows may be checked out here, e.g., without its
      // Overleaf link pulled yet
      await Promise.all(
        lookup.links.map(async (link) => {
          link.local_path = (
            await getLocalCheckout(
              `${link.project_owner_name}/${link.project_name}`,
            )
          ).path;
        }),
      );
      return lookup;
    }
    case "overleaf.status": {
      const project = `${message.owner}/${message.project}`;
      if ((await getLocalCheckout(project)).path) {
        const local = await askLocal<OverleafSyncStatus[]>({
          type: "overleaf.status",
          project,
          overleaf_project_id: message.overleafProjectId,
          path: message.path,
          pull: message.pull ?? true,
          overleaf_files: message.overleafFiles,
          overleaf_texts: message.overleafTexts,
        }).catch((e) => {
          if (/isn't synced with Overleaf/.test(String(e?.message ?? e))) {
            return null;
          }
          throw e;
        });
        // Unless the checkout here hasn't pulled a link the hub knows of
        if (local?.length) {
          return local;
        }
      }
      return request<OverleafSyncStatus[]>(
        `${projectPath(message.owner, message.project)}/overleaf-syncs/status`,
        {
          query: {
            overleaf_project_id: message.overleafProjectId,
            path: message.path,
          },
        },
      );
    }
    case "overleaf.sync": {
      // With 'calkit overleaf sync' in the checkout here
      const project = `${message.owner}/${message.project}`;
      if ((await getLocalCheckout(project)).path) {
        const job = await waitForJob(
          await askLocal<LocalJob>({
            type: "job.start",
            kind: "sync",
            project,
            path: message.path,
          }),
        );
        return job.result as unknown as OverleafSyncResponse;
      }
      return request<OverleafSyncResponse>(
        `${projectPath(message.owner, message.project)}/overleaf-syncs`,
        { method: "POST", body: { path: message.path } },
      );
    }
    case "overleaf.setToken": {
      const saved = await request<{ message: string }>("/user/overleaf-token", {
        method: "PUT",
        body: { token: message.token },
      });
      // So panels in other tabs stop asking for one
      void announceAuthChange();
      return saved;
    }
    case "overleaf.openTokenSettings": {
      const opener = sender.tab;
      const tab = await chrome.tabs.create({
        url: OVERLEAF_GIT_SETTINGS,
        openerTabId: opener?.id,
        index: opener ? opener.index + 1 : undefined,
      });
      if (tab.id !== undefined && opener?.id !== undefined) {
        const tabs = await getTokenTabs();
        tabs[tab.id] = opener.id;
        await chrome.storage.session.set({ [TOKEN_TABS_KEY]: tabs });
      }
      return null;
    }
    case "overleaf.tokenTab": {
      const tabs = await getTokenTabs();
      return {
        requested: sender.tab?.id !== undefined && sender.tab.id in tabs,
      };
    }
    case "overleaf.returnFromTokenTab": {
      // Back to the project that asked, closing the settings tab it opened
      const tabs = await getTokenTabs();
      const tabId = sender.tab?.id;
      if (tabId === undefined || !(tabId in tabs)) {
        return { returned: false };
      }
      const openerId = tabs[tabId];
      delete tabs[tabId];
      await chrome.storage.session.set({ [TOKEN_TABS_KEY]: tabs });
      try {
        const opener = await chrome.tabs.update(openerId, { active: true });
        if (opener?.windowId !== undefined) {
          await chrome.windows.update(opener.windowId, { focused: true });
        }
      } catch {
        // The project tab was closed meanwhile, so stay here
        return { returned: false };
      }
      await chrome.tabs.remove(tabId);
      return { returned: true };
    }
    case "overleaf.connectSession": {
      // Read here, since Overleaf keeps the cookie from page scripts, and
      // only when the user asks, so it's never held otherwise
      const cookie = await chrome.cookies.get({
        url: OVERLEAF_URL,
        name: OVERLEAF_SESSION_COOKIE,
      });
      if (!cookie) {
        throw new Error("Sign in to Overleaf first");
      }
      const saved = await request<{ message: string }>(
        "/user/overleaf-session",
        { method: "PUT", body: { session: cookie.value } },
      );
      void announceAuthChange();
      return saved;
    }
    case "overleaf.connected": {
      // Whether the hub can reach Overleaf for this user, with a login or a
      // token, either of which it says it doesn't have with a 404
      for (const path of ["/user/overleaf-session", "/user/overleaf-token"]) {
        try {
          await request(path);
          return { hub: true, local: false };
        } catch (e) {
          if (!(e instanceof ApiError && e.status === 404)) throw e;
        }
      }
      // Or only Calkit on this machine, e.g., from 'calkit overleaf login',
      // which only a project made here imports with
      try {
        const local = await askLocal<{ saved: boolean }>({
          type: "overleaf.credentialsSaved",
        });
        return { hub: false, local: local.saved };
      } catch {
        return { hub: false, local: false };
      }
    }
    case "overleaf.giveLocalSession": {
      // Read on a click in the browser, and given only to Calkit on this
      // machine, and only while a command there waits for it
      const cookie = await chrome.cookies.get({
        url: OVERLEAF_URL,
        name: OVERLEAF_SESSION_COOKIE,
      });
      if (!cookie) {
        throw new Error("Sign in to Overleaf first");
      }
      return askLocal<{ saved: boolean }>({
        type: "overleaf.saveSession",
        session: cookie.value,
      });
    }
    case "overleaf.import":
      return request<{ path: string; title: string }>(
        `${projectPath(message.owner, message.project)}/publications/overleaf`,
        {
          method: "POST",
          form: {
            path: message.path,
            kind: message.kind,
            overleaf_project_url: message.overleafProjectUrl,
            ...(message.title ? { title: message.title } : {}),
          },
        },
      );
    case "references.list":
      return request<References[]>(
        `${projectPath(message.owner, message.project)}/references`,
      );
    case "references.search":
      return request<ReferenceSearchMatch[]>("/references", {
        query: {
          // Repeated once per project, which is what the hub expects
          project: message.projects,
          doi: message.doi,
          arxiv_id: message.arxivId,
          title: message.title,
        },
      });
    case "references.add":
      return request<{ message: string }>(
        `${projectPath(message.owner, message.project)}/references/items`,
        {
          method: "POST",
          body: {
            path: message.path,
            key: message.key,
            type: message.entryType,
            fields: message.fields,
          },
        },
      );
    case "references.notes.get":
      return request<{ notes: ReferenceNote[] }>(
        `${projectPath(message.owner, message.project)}/references/items/` +
          `${encodeURIComponent(message.bibKey)}/notes`,
        { query: { path: message.path } },
      );
    case "references.notes.put":
      return request<{ notes: ReferenceNote[] }>(
        `${projectPath(message.owner, message.project)}/references/items/` +
          `${encodeURIComponent(message.bibKey)}/notes`,
        {
          method: "PUT",
          body: { path: message.path, notes: message.notes },
        },
      );
    case "google.fileProjects":
      return request<GoogleFileProject[]>(
        `/user/google/files/${encodeURIComponent(message.fileId)}/projects`,
      );
    case "google.projectFile":
      return request<GoogleFile>(
        `${projectPath(message.owner, message.project)}/google/files/` +
          encodeURIComponent(message.fileId),
      );
    case "google.addFile":
      return request<GoogleFileExportStage>(
        `${projectPath(message.owner, message.project)}/google/files/` +
          `${encodeURIComponent(message.fileId)}/stages`,
        { method: "POST", body: { outputs: message.outputs } },
      );
    case "local.status":
      return getLocalStatus();
    case "local.openProject":
      return askLocal({
        type: "project.open",
        project: message.project,
        path: message.path,
      });
    case "local.openInApp":
      return askLocal({
        type: "project.openInApp",
        project: message.project,
        path: message.path,
      });
    case "local.newScript":
      return askLocal({
        type: "project.newScript",
        project: message.project,
        path: message.path,
        text: message.text,
      });
    case "local.projectStatus":
      return askLocal({ type: "project.status", project: message.project });
    case "local.shells":
      // None from a Calkit that ends a page's shells with it
      return askLocal({ type: "shells.list", project: message.project }).catch(
        () => [],
      );
    case "local.publicationSource":
      return askLocal({
        type: "publication.source",
        project: message.project,
        folder: message.folder,
        path: message.path,
      });
    case "local.chooseFolder":
      // However long someone takes to choose
      return askLocal(
        { type: "folder.choose", prompt: message.prompt },
        30 * 60 * 1000,
      );
    case "local.publicationSynctex":
      return getLocalSynctexText(message.project, message.folder);
    case "local.openConnect": {
      // A page with only that step, since asking for the permission takes
      // a click on one of the extension's own pages
      const opener = sender.tab;
      await chrome.tabs.create({
        url: chrome.runtime.getURL("options.html#connect"),
        openerTabId: opener?.id,
        index: opener ? opener.index + 1 : undefined,
      });
      return null;
    }
    case "local.installEditor":
      await waitForJob(
        await askLocal<LocalJob>({
          type: "job.start",
          kind: "install-editor",
          project: message.project,
        }),
      );
      // So it's known to be installed now
      forgetLocalStatus();
      return null;
    case "local.checkout":
      return getLocalCheckout(message.project);
    case "local.chooseCheckout": {
      const chosen = await askLocal<{ path: string; paths: string[] }>({
        type: "checkouts.choose",
        project: message.project,
        path: message.path,
      });
      localCheckouts.delete(message.project);
      return chosen;
    }
    case "project.moveExternalData":
      return askLocal({
        type: "project.moveExternalData",
        project: `${message.owner}/${message.project}`,
        scriptPath: message.scriptPath,
        external: message.external,
        dest: message.dest,
      });
    case "project.originSuggestions": {
      // Read from the scripts on this machine, when the project's here
      const local = `${message.owner}/${message.project}`;
      if (!(await getLocalCheckout(local)).path) {
        return [];
      }
      return askLocal({
        type: "project.originSuggestions",
        project: local,
        path: message.path,
      });
    }
    case "project.printedNumbers": {
      // Read from the notebooks on this machine, when the project's here
      const local = `${message.owner}/${message.project}`;
      if (!(await getLocalCheckout(local)).path) {
        return [];
      }
      return askLocal({ type: "project.printedNumbers", project: local });
    }
    case "project.addCellOutput":
      return askLocal({
        type: "project.addCellOutput",
        project: `${message.owner}/${message.project}`,
        notebook: message.notebook,
        stage: message.stage,
        cell_id: message.cell_id,
        variable_name: message.variable_name,
      });
    case "local.save":
      await waitForJob(
        await askLocal<LocalJob>({
          type: "job.start",
          kind: "save",
          project: message.project,
        }),
      );
      return null;
    case "local.createProject": {
      const job = await waitForJob(
        await askLocal<LocalJob>({
          type: "job.start",
          kind: "create",
          project: `${message.owner}/${message.name}`,
          location: message.folder,
          hub: message.hubUrl,
          title: message.title,
          overleafProjectUrl: message.overleafProjectUrl,
          path: message.path,
          docKind: message.kind,
          isPublic: message.isPublic,
        }),
      );
      const made = job.result as { path: string; project: string };
      localCheckouts.delete(made.project);
      return made;
    }
    case "local.createProgress": {
      const [job] = await askLocal<LocalJob[]>({
        type: "jobs.list",
        project: `${message.owner}/${message.name}`,
        kind: "create",
      });
      if (!job || !["queued", "running"].includes(job.status)) return null;
      return job.steps?.[job.step ?? 0] ?? null;
    }
    case "local.clone": {
      const job = await waitForJob(
        await askLocal<LocalJob>({
          type: "job.start",
          kind: "clone",
          project: message.project,
          location: message.location,
        }),
      );
      // Found from now on, so the hub stops answering for it
      localCheckouts.delete(message.project);
      return { path: (job.result as { path: string }).path };
    }
  }
}

// Installing, updating, or reloading the extension cuts off the scripts in
// tabs already open, e.g., Overleaf, or never put them there, so new ones
// are put in rather than leaving those tabs needing a refresh
chrome.runtime.onInstalled.addListener((details) => {
  // A Chrome update leaves the extension, and so its scripts, running
  if (details.reason !== "install" && details.reason !== "update") {
    return;
  }
  void (async () => {
    for (const script of chrome.runtime.getManifest().content_scripts ?? []) {
      // Scripts in the page's own world don't depend on the extension, so
      // after a reload or update they're still running, but after the
      // first install they were never put in
      const main = (script as { world?: string }).world === "MAIN";
      if ((main && details.reason !== "install") || !script.js) {
        continue;
      }
      for (const tab of await chrome.tabs.query({ url: script.matches })) {
        if (tab.id !== undefined) {
          await chrome.scripting
            .executeScript({
              target: { tabId: tab.id },
              files: script.js,
              world: main ? "MAIN" : "ISOLATED",
            })
            .catch(() => undefined);
        }
      }
    }
  })();
});

/**
 * Put the Google Workspace script in docs.google.com once someone allows
 * the extension there from its options, and take it out when they stop.
 *
 * It's registered here rather than listed in the manifest, since a new
 * site there turns the extension off for everyone who has it until they
 * accept it. Chrome forgets registered scripts when the extension
 * updates, so this also runs each time the worker starts.
 */
async function syncGoogleScript(): Promise<void> {
  const permitted = await chrome.permissions.contains({
    origins: GOOGLE_ORIGINS,
  });
  const registered = (
    await chrome.scripting.getRegisteredContentScripts({
      ids: [GOOGLE_SCRIPT_ID],
    })
  ).length;
  if (permitted && !registered) {
    await chrome.scripting.registerContentScripts([
      {
        id: GOOGLE_SCRIPT_ID,
        matches: GOOGLE_MATCHES,
        js: ["content/google.js"],
        runAt: "document_idle",
      },
    ]);
    // Tabs already open get it too, rather than needing a refresh
    for (const tab of await chrome.tabs.query({ url: GOOGLE_MATCHES })) {
      if (tab.id !== undefined) {
        await chrome.scripting
          .executeScript({
            target: { tabId: tab.id },
            files: ["content/google.js"],
          })
          .catch(() => undefined);
      }
    }
  } else if (!permitted && registered) {
    await chrome.scripting.unregisterContentScripts({
      ids: [GOOGLE_SCRIPT_ID],
    });
  }
}

const GOOGLE_SCRIPT_ID = "google";
const GOOGLE_ORIGINS = ["https://docs.google.com/*"];
const GOOGLE_MATCHES = [
  "https://docs.google.com/document/*",
  "https://docs.google.com/presentation/*",
  "https://docs.google.com/spreadsheets/*",
  "https://docs.google.com/drawings/*",
];
chrome.permissions.onAdded.addListener(() => void syncGoogleScript());
chrome.permissions.onRemoved.addListener(() => void syncGoogleScript());
void syncGoogleScript().catch(() => undefined);

// Back from the reload the options page asks for once the extension may
// reach Calkit on this machine, to the same page it was, e.g., the one
// for connecting
void chrome.storage.local.get("reopenOptions").then(({ reopenOptions }) => {
  if (!reopenOptions) {
    return;
  }
  void chrome.storage.local.remove("reopenOptions");
  if (typeof reopenOptions === "string") {
    void chrome.tabs.create({
      url: chrome.runtime.getURL(`options.html${reopenOptions}`),
    });
  } else {
    void chrome.runtime.openOptionsPage();
  }
});

// Connecting or disconnecting this machine changes what panels already open
// show, e.g., Overleaf's, which would otherwise wait for a refresh
chrome.permissions.onAdded.addListener((added) => {
  if (added.permissions?.includes("nativeMessaging")) {
    forgetLocalStatus();
    localCheckouts.clear();
    void announceAuthChange();
  }
});
chrome.permissions.onRemoved.addListener((removed) => {
  if (removed.permissions?.includes("nativeMessaging")) {
    disconnectLocal();
    localCheckouts.clear();
    void announceAuthChange();
  }
});

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  // Only this extension's own pages and content scripts may drive the API.
  // Page scripts can't reach here (there's no externally_connectable), but
  // checking the sender keeps that guarantee explicit.
  if (sender.id !== chrome.runtime.id) {
    return false;
  }
  handle(message as Request, sender)
    .then((data) => sendResponse({ ok: true, data } as Envelope<unknown>))
    .catch((e: unknown) => {
      const error = e instanceof Error ? e.message : String(e);
      sendResponse({
        ok: false,
        error,
        notSignedIn: e instanceof NotSignedInError,
        // Carried across so a surface can tell a hub that lacks an endpoint
        // from one that answered with a real error
        status:
          e instanceof ApiError || e instanceof LocalError
            ? e.status
            : undefined,
      } as Envelope<unknown>);
    });
  // Keep the message channel open for the async response above
  return true;
});

// Tell a tab when its URL changes, including single-page-app navigation that
// fires no document load. Content scripts used to poll window.location on an
// interval for this; letting the browser report it means no timer runs in
// any page the extension touches.
// Only the two single-page apps need this; everywhere else a URL change
// comes with a document load that starts the content script afresh.
const SPA_HOSTS = [
  "github.com",
  "www.overleaf.com",
  "overleaf.com",
  "docs.google.com",
];

chrome.tabs.onUpdated.addListener((tabId, changeInfo) => {
  if (!changeInfo.url) {
    return;
  }
  let host: string;
  try {
    host = new URL(changeInfo.url).hostname;
  } catch {
    return;
  }
  if (!SPA_HOSTS.includes(host)) {
    return;
  }
  chrome.tabs
    .sendMessage(tabId, { type: "url.changed", url: changeInfo.url })
    // The tab may not have a content script of ours listening yet
    .catch(() => undefined);
});

/**
 * Ask, on an Overleaf page, whether Calkit on this machine may have the
 * browser's Overleaf session, when a command there is waiting for one,
 * e.g., `calkit overleaf link --new`, which opened Overleaf to get it.
 * Nothing's read until Connect is clicked, since anything on this machine
 * could have left the request.
 */
async function offerLocalOverleafSession(tabId: number): Promise<void> {
  if (!(await getLocalStatus()).version) {
    return;
  }
  const { wanted } = await askLocal<{ wanted: boolean }>({
    type: "overleaf.sessionWanted",
  });
  if (!wanted) {
    return;
  }
  await chrome.scripting.executeScript({
    target: { tabId },
    // Runs in the page, so it can only use what it's given and the
    // extension's messaging
    func: (type: string) => {
      const id = "calkit-session-request";
      if (document.getElementById(id)) {
        return;
      }
      const bar = document.createElement("div");
      bar.id = id;
      bar.style.cssText =
        "position:fixed;z-index:2147483647;top:12px;right:12px;display:flex;" +
        "gap:8px;align-items:center;padding:10px 12px;border-radius:8px;" +
        "background:#1b222c;color:#fff;box-shadow:0 4px 16px rgba(0,0,0,.3);" +
        "font:13px/1.4 -apple-system,BlinkMacSystemFont,sans-serif";
      const text = document.createElement("span");
      text.textContent = "Connect Calkit on this machine to Overleaf?";
      const button = (label: string, primary: boolean) => {
        const b = document.createElement("button");
        b.textContent = label;
        b.style.cssText =
          "border:0;border-radius:4px;padding:4px 10px;cursor:pointer;" +
          (primary
            ? "background:#009688;color:#fff"
            : "background:transparent;color:#cbd5e1");
        return b;
      };
      const connect = button("Connect", true);
      const dismiss = button("Dismiss", false);
      dismiss.addEventListener("click", () => bar.remove());
      connect.addEventListener("click", (event) => {
        // A person's click, not one a script on the page made
        if (!event.isTrusted) {
          return;
        }
        connect.disabled = true;
        text.textContent = "Connecting";
        chrome.runtime.sendMessage({ type }, (reply) => {
          text.textContent = reply?.ok
            ? "Connected Calkit to Overleaf"
            : reply?.error ?? "Couldn't connect";
          connect.remove();
          dismiss.textContent = "Close";
          if (reply?.ok) {
            setTimeout(() => bar.remove(), 4000);
          }
        });
      });
      bar.append(text, connect, dismiss);
      document.body.append(bar);
    },
    args: ["overleaf.giveLocalSession"],
  });
}

// Any Overleaf page finishing loading is a chance to, including the
// dashboard and the one signing in lands on
chrome.tabs.onUpdated.addListener((tabId, changeInfo, tab) => {
  if (changeInfo.status !== "complete" || !tab.url) {
    return;
  }
  let host: string;
  try {
    host = new URL(tab.url).hostname;
  } catch {
    return;
  }
  if (host === "www.overleaf.com" || host === "overleaf.com") {
    // An older Calkit doesn't know the question, which is no error here
    offerLocalOverleafSession(tabId).catch(() => undefined);
  }
});
