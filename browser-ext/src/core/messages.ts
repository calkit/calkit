/**
 * The requests content scripts and pages send the service worker, what each
 * returns, and how they're sent.
 */
import type { AuthState } from "./auth";
import type { Hub } from "./hubs";
import type { PrintedNumbers } from "./latex";
import type { CheckoutStatus, LocalStatus } from "./local";
import type { SettingsUpdate, SettingsView } from "./storage";
import type {
  CalkitYamlInfo,
  ContentsItem,
  DvcOutput,
  TextDiff,
  FiguresPage,
  GithubRepo,
  ExportStage,
  ImportUpdate,
  PipelineRun,
  ProjectPipeline,
  PipelineRuns,
  StageFile,
  OverleafLookup,
  OverleafSyncResponse,
  OverleafSyncStatus,
  ProjectPublic,
  ProjectReleases,
  Provenance,
  PullRequestRefs,
  ProjectsPublic,
  ReleaseAuthor,
  ReferenceNote,
  ReferenceSearchMatch,
  References,
  Result,
  StageFromScriptOrNotebookResponse,
  Table,
} from "./types";

/**
 * A hub other than the configured one, named by its web URL.
 *
 * A project declares the hub it belongs to, so a surface that has read
 * that declaration can work with the project where it actually lives
 * without changing which hub the extension uses by default.
 */
export interface HubScoped {
  hubUrl?: string;
}

/**
 * Every operation a UI surface can ask the service worker to perform.
 *
 * These are named operations rather than a general "call this URL" proxy so a
 * content script can only do what the extension actually needs, and the token
 * stays in the service worker.
 */
export type Request =
  | ({ type: "auth.state" } & HubScoped)
  | ({ type: "auth.signIn" } & HubScoped)
  | { type: "auth.signOut" }
  | { type: "settings.get" }
  | { type: "settings.set"; update: SettingsUpdate }
  | { type: "hubs.get" }
  | {
      type: "projects.list";
      searchFor?: string;
      limit?: number;
      /**
       * Defaults to write, since every surface here either writes to a
       * project or offers to. Listing projects the user can only read
       * would put other people's projects in a picker whose actions
       * would then fail.
       */
      minAccessLevel?: "read" | "write";
      /** Only the project for this GitHub repo, e.g., "owner/repo". */
      githubRepo?: string;
    }
  | ({ type: "projects.byGithubRepo"; githubRepo: string } & HubScoped)
  | ({
      type: "projects.create";
      name: string;
      title: string;
      /**
       * Omitted when the repo doesn't exist yet, which is the hub's cue
       * to create one under the user's account.
       */
      gitRepoUrl?: string;
      isPublic: boolean;
    } & HubScoped)
  | { type: "github.calkitInfo"; githubRepo: string }
  | { type: "github.repos"; perPage?: number }
  | { type: "github.installations" }
  | ({
      type: "github.pullRequest";
      owner: string;
      project: string;
      number: number;
    } & HubScoped)
  | ({
      type: "project.contents";
      owner: string;
      project: string;
      path?: string;
      /** Git ref to read at, for comparing a branch against its base. */
      ref?: string;
    } & HubScoped)
  | ({
      type: "project.dvcOutputs";
      owner: string;
      project: string;
      /** Git ref to read at; the artifact URLs are that ref's versions. */
      ref?: string;
    } & HubScoped)
  | ({
      type: "project.textDiff";
      owner: string;
      project: string;
      path: string;
      base: string;
      head: string;
    } & HubScoped)
  | { type: "project.contentPaths"; owner: string; project: string }
  | { type: "project.figures"; owner: string; project: string }
  | { type: "project.tables"; owner: string; project: string }
  | { type: "project.results"; owner: string; project: string }
  | {
      type: "project.provenance";
      owner: string;
      project: string;
      path: string;
      /** A value in a results file; without one, the file comes back whole. */
      key?: string;
    }
  | {
      type: "project.stageFromScriptOrNotebook";
      owner: string;
      project: string;
      scriptPath: string;
      /** An uploaded script, base64-encoded. */
      content?: string;
      /** What the document shows, e.g., the figure at the cursor. */
      shows?: string;
      /** Which of the script's outputs that is. */
      produces?: string;
      /**
       * Data it reads from outside the project, to read from the project
       * instead, with any files uploaded, base64-encoded.
       */
      data?: {
        external: string;
        path: string;
        files: { path: string; content: string }[];
      }[];
      save?: boolean;
    }
  | {
      type: "project.recordOrigin";
      owner: string;
      project: string;
      path: string;
      /** One of calkit's `imported_from` forms, e.g., `{ url }`. */
      importedFrom?: Record<string, unknown>;
      createdBy?: { email: string; name?: string | null; with_ai?: string[] }[];
    }
  | { type: "project.pipeline"; owner: string; project: string }
  | { type: "project.pipelineRuns"; owner: string; project: string }
  | {
      /** The whole log of a run on this machine, as far as it's got. */
      type: "project.pipelineRunLog";
      owner: string;
      project: string;
      runId: string;
    }
  | {
      type: "project.startPipelineRun";
      owner: string;
      project: string;
      /** Whether to save and sync with Overleaf after, when run here. */
      sync?: boolean;
      /** Where, or else here when it's checked out here. */
      location?: "local" | "github-actions";
    }
  | {
      type: "project.updateImport";
      owner: string;
      project: string;
      path: string;
    }
  | {
      type: "project.addExportStage";
      owner: string;
      project: string;
      /** The file it's exported from, and the figure it's exported to. */
      source: string;
      output: string;
      /** The app a person exports it with, e.g., Photoshop. */
      app?: string;
      files?: StageFile[];
    }
  | { type: "project.releases"; owner: string; project: string }
  | {
      /**
       * Create a draft release of the whole project on an archival
       * service, from this machine, which uploads it and reserves a DOI.
       */
      type: "project.newRelease";
      owner: string;
      project: string;
      name: string;
      /** One of the services the project's releases come with. */
      service: string;
      /** For a project whose CITATION.cff has none. */
      authors?: ReleaseAuthor[];
    }
  | {
      /** Delete a draft release, from its archival service too. */
      type: "project.deleteRelease";
      owner: string;
      project: string;
      name: string;
    }
  | {
      /** The release being created or deleted on this machine, if any. */
      type: "project.releaseProgress";
      owner: string;
      project: string;
    }
  | { type: "content.imageDataUrl"; url: string }
  | { type: "content.dataUrl"; url: string }
  | {
      type: "overleaf.lookup";
      overleafProjectId: string;
      /** Searched first, being where the document most likely belongs. */
      activeProject?: string;
      refresh?: boolean;
    }
  | {
      type: "overleaf.status";
      owner: string;
      project: string;
      overleafProjectId?: string;
      path?: string;
      /**
       * False for what's known from the last pull from Overleaf, without
       * pulling, when answered on this machine, to show while it pulls.
       */
      pull?: boolean;
      /**
       * What Overleaf's editor has: every file's Git hash and the
       * documents' text, by path, so this machine's copy can be checked or
       * updated without downloading the project.
       */
      overleafFiles?: Record<string, string>;
      overleafTexts?: Record<string, string>;
    }
  | { type: "overleaf.sync"; owner: string; project: string; path: string }
  | { type: "overleaf.setToken"; token: string }
  | { type: "overleaf.connectSession" }
  | { type: "overleaf.connected" }
  | { type: "overleaf.giveLocalSession" }
  | { type: "overleaf.openTokenSettings" }
  | { type: "overleaf.tokenTab" }
  | { type: "overleaf.returnFromTokenTab" }
  | {
      type: "overleaf.import";
      owner: string;
      project: string;
      overleafProjectUrl: string;
      path: string;
      kind: string;
      title?: string;
    }
  | { type: "references.list"; owner: string; project: string }
  | {
      type: "references.search";
      projects: string[];
      doi?: string;
      arxivId?: string;
      title?: string;
    }
  | {
      type: "references.add";
      owner: string;
      project: string;
      path: string;
      key: string;
      entryType: string;
      fields: Record<string, string>;
    }
  | {
      type: "references.notes.get";
      owner: string;
      project: string;
      path: string;
      bibKey: string;
    }
  | {
      type: "references.notes.put";
      owner: string;
      project: string;
      path: string;
      bibKey: string;
      notes: ReferenceNote[];
    }
  | { type: "local.status" }
  | {
      type: "local.openProject";
      /** As "owner/name". */
      project: string;
      /** A file in it to open too, e.g., the script that makes a figure. */
      path?: string;
    }
  | {
      /**
       * Open a file an export stage reads, e.g., a slide deck, in its app
       * on this machine to edit it.
       */
      type: "local.openInApp";
      /** As "owner/name". */
      project: string;
      path: string;
    }
  | {
      type: "local.projectStatus";
      /** As "owner/name". */
      project: string;
    }
  | {
      /** A project's shells still running here, to show in terminals again. */
      type: "local.shells";
      /** As "owner/name". */
      project: string;
    }
  | {
      /** A LaTeX file in a synced folder, as it is on this machine. */
      type: "local.publicationSource";
      /** As "owner/name". */
      project: string;
      folder: string;
      /** As Overleaf names it. */
      path: string;
    }
  | {
      /** The SyncTeX of the PDF a synced folder builds to on this machine. */
      type: "local.publicationSynctex";
      /** As "owner/name". */
      project: string;
      folder: string;
    }
  | {
      /** A folder chosen in this machine's own dialog. */
      type: "local.chooseFolder";
      prompt: string;
    }
  | {
      /**
       * A folder on this machine made a project on a hub, with an Overleaf
       * project imported into it.
       */
      type: "local.createProject";
      /** Who'll own it, for the job until the hub names it. */
      owner: string;
      name: string;
      title: string;
      isPublic: boolean;
      folder: string;
      overleafProjectUrl: string;
      /** The document's folder in the project. */
      path: string;
      kind: string;
      hubUrl: string;
    }
  | {
      /** What creating a project on this machine is doing. */
      type: "local.createProgress";
      owner: string;
      name: string;
    }
  | {
      /** Everything in a project's checkout here saved, as 'calkit save -a'. */
      type: "local.save";
      /** As "owner/name". */
      project: string;
    }
  | {
      /**
       * Copy data a script reads from outside the project into it, on this
       * machine, pointing the script at the copy.
       */
      type: "project.moveExternalData";
      owner: string;
      project: string;
      scriptPath: string;
      /** As the script names it. */
      external: string;
      dest: string;
    }
  | {
      /** What likely makes a file with no origin, for someone to confirm. */
      type: "project.originSuggestions";
      owner: string;
      project: string;
      path: string;
    }
  | {
      /** Numbers the pipeline's notebooks printed, read on this machine. */
      type: "project.printedNumbers";
      owner: string;
      project: string;
    }
  | {
      /** Add a variable a notebook's cell makes as a value to save. */
      type: "project.addCellOutput";
      owner: string;
      project: string;
      notebook: string;
      stage: string;
      cell_id: string;
      variable_name: string;
    }
  | {
      /** Write a script that isn't in the project yet, never over one. */
      type: "local.newScript";
      /** As "owner/name". */
      project: string;
      path: string;
      text: string;
    }
  | { type: "local.openConnect" }
  /** Install the editor projects open in, i.e., VS Code. */
  | { type: "local.installEditor"; project: string }
  | {
      type: "local.checkout";
      /** As "owner/name". */
      project: string;
    }
  | {
      type: "local.chooseCheckout";
      project: string;
      path: string;
    }
  | {
      type: "local.clone";
      project: string;
      /** Where to, by default ~/calkit/NAME. */
      location?: string;
    };

export interface ResponseMap {
  "auth.state": AuthState;
  "auth.signIn": AuthState;
  "auth.signOut": AuthState;
  "settings.get": SettingsView;
  "settings.set": SettingsView;
  "hubs.get": { hubs: Hub[]; current: Hub };
  "projects.list": ProjectsPublic;
  "projects.byGithubRepo": ProjectsPublic;
  "projects.create": ProjectPublic;
  "github.calkitInfo": CalkitYamlInfo;
  "github.repos": GithubRepo[];
  "github.installations": { total_count: number };
  "github.pullRequest": PullRequestRefs;
  "project.contents": ContentsItem;
  "project.dvcOutputs": DvcOutput[];
  "project.textDiff": TextDiff;
  "project.contentPaths": string[];
  "project.figures": FiguresPage;
  "project.tables": Table[];
  "project.results": Result[];
  "project.provenance": Provenance;
  "project.stageFromScriptOrNotebook": StageFromScriptOrNotebookResponse;
  "project.recordOrigin": { path: string };
  "project.updateImport": ImportUpdate;
  "project.addExportStage": ExportStage;
  "project.pipeline": ProjectPipeline;
  "project.pipelineRuns": PipelineRuns;
  "project.startPipelineRun": PipelineRun;
  "project.pipelineRunLog": { log: string };
  "project.releases": ProjectReleases;
  "project.newRelease": null;
  "project.deleteRelease": null;
  "project.releaseProgress": {
    kind: "release" | "delete-release";
    name: string;
    /** The last thing it said it's doing. */
    text: string;
  } | null;
  "content.imageDataUrl": string;
  "content.dataUrl": string;
  "overleaf.lookup": OverleafLookup;
  "overleaf.status": OverleafSyncStatus[];
  "overleaf.sync": OverleafSyncResponse;
  "overleaf.setToken": { message: string };
  "overleaf.connectSession": { message: string };
  /** Where Overleaf credentials are; this machine's only checked without the hub's. */
  "overleaf.connected": { hub: boolean; local: boolean };
  "overleaf.giveLocalSession": { saved: boolean };
  "overleaf.openTokenSettings": null;
  "overleaf.tokenTab": { requested: boolean };
  "overleaf.returnFromTokenTab": { returned: boolean };
  "overleaf.import": { path: string; title: string };
  "references.list": References[];
  "references.search": ReferenceSearchMatch[];
  "references.add": { message: string };
  "references.notes.get": { notes: ReferenceNote[] };
  "references.notes.put": { notes: ReferenceNote[] };
  "local.status": LocalStatus;
  "local.openProject": Record<string, never>;
  /** The app it opened in, if known, e.g., PowerPoint. */
  "local.openInApp": { app: string | null };
  "local.projectStatus": { checkouts: CheckoutStatus[] };
  "local.shells": { id: string; name: string; created: string | null }[];
  "local.publicationSource": { path: string; text: string };
  "local.publicationSynctex": string | null;
  "local.chooseFolder": { path: string | null; empty: boolean };
  "local.save": null;
  "project.moveExternalData": { path: string; script_path: string };
  "project.originSuggestions": {
    kind: "script" | "notebook" | "exported";
    source: string;
    /** What a script or notebook writes that matched. */
    writes?: string;
  }[];
  "project.printedNumbers": PrintedNumbers[];
  "project.addCellOutput": {
    stage: string;
    outputs: Record<string, string>[];
    citations: string[];
    warning: string | null;
  };
  "local.createProject": { path: string; project: string };
  "local.createProgress": string | null;
  "local.newScript": Record<string, never>;
  "local.openConnect": null;
  "local.installEditor": null;
  /**
   * The checkout used for a project here, and the others, or none when the
   * extension isn't connected or the project isn't here; ``connected``
   * says which.
   */
  "local.checkout": {
    connected: boolean;
    path: string | null;
    paths: string[];
  };
  "local.chooseCheckout": { path: string; paths: string[] };
  "local.clone": { path: string };
}

/**
 * Sent from the service worker to a tab when its URL changes.
 *
 * GitHub and Overleaf are single-page apps, so the URL changes without a
 * document load. The service worker already hears about that through
 * chrome.tabs.onUpdated, which is why no content script has to poll for it.
 */
export interface UrlChanged {
  type: "url.changed";
  url: string;
}

/**
 * Sent from the service worker to every surface when a sign-in or sign-out
 * completes, so whichever surface started it, the others stop showing the
 * old state.
 */
export interface AuthChanged {
  type: "auth.changed";
}

/** Run a callback whenever someone signs in or out, from any surface. */
export function onAuthChange(callback: () => void): () => void {
  const listener = (message: AuthChanged) => {
    if (message?.type === "auth.changed") {
      callback();
    }
    return false;
  };
  try {
    chrome.runtime.onMessage.addListener(listener);
  } catch {
    return () => undefined;
  }
  return () => {
    try {
      chrome.runtime.onMessage.removeListener(listener);
    } catch {
      // Already gone with the context
    }
  };
}

/**
 * Whether this script can still reach the extension it was injected by.
 *
 * Reloading or updating an extension does not remove the content scripts it
 * already injected: they keep running in the page with their listeners and
 * handlers intact, but their connection to the extension is gone for good.
 * Every message such an orphan sends rejects, so anything that talks to the
 * service worker has to check first.
 */
export function isExtensionAlive(): boolean {
  try {
    return Boolean(chrome.runtime?.id);
  } catch {
    // Touching chrome.runtime can itself throw once the context is gone
    return false;
  }
}

/** Raised instead of messaging when the extension has been reloaded. */
export class ExtensionReloaded extends Error {
  constructor() {
    super("The Calkit extension was reloaded; refresh this page");
    this.name = "ExtensionReloaded";
  }
}

/**
 * Run a callback whenever the tab navigates, including within an SPA.
 *
 * Returns a function that stops listening, which a content script calls
 * when it finds itself orphaned so a dead copy goes quiet.
 */
export function onUrlChange(callback: (url: string) => void): () => void {
  const listener = (message: UrlChanged) => {
    if (message?.type === "url.changed") {
      callback(message.url);
    }
    return false;
  };
  try {
    chrome.runtime.onMessage.addListener(listener);
  } catch {
    return () => undefined;
  }
  return () => {
    try {
      chrome.runtime.onMessage.removeListener(listener);
    } catch {
      // Already gone with the context
    }
  };
}

export type Envelope<T> =
  | { ok: true; data: T }
  | {
      ok: false;
      error: string;
      notSignedIn?: boolean;
      /** HTTP status, when the failure came from a hub request. */
      status?: number;
    };

export class RequestFailed extends Error {
  readonly notSignedIn: boolean;
  /** Null when the request never reached a hub. */
  readonly status: number | null;

  constructor(
    message: string,
    notSignedIn: boolean,
    status: number | null = null,
  ) {
    super(message);
    this.name = "RequestFailed";
    this.notSignedIn = notSignedIn;
    this.status = status;
  }
}

/**
 * Whether a failure means this hub is older than this extension.
 *
 * Hubs are deployed separately from the extension, and self-hosted ones
 * more separately still, so an endpoint a feature needs may simply not
 * exist yet. That arrives as a 404 from a route that was never registered,
 * whose message is "Not Found" — indistinguishable, to the reader, from a
 * project or document that doesn't exist.
 */
export function isUnsupportedByHub(e: unknown): boolean {
  return e instanceof RequestFailed && e.status === 404;
}

/** Ask the service worker to run an operation, from any UI surface. */
export async function send<K extends Request["type"]>(
  request: Extract<Request, { type: K }>,
): Promise<ResponseMap[K]> {
  // Checking first turns an endless stream of unhandled rejections from an
  // orphaned content script into one error its caller can act on
  if (!isExtensionAlive()) {
    throw new ExtensionReloaded();
  }
  let envelope: Envelope<ResponseMap[K]>;
  try {
    envelope = (await chrome.runtime.sendMessage(request)) as Envelope<
      ResponseMap[K]
    >;
  } catch (e) {
    // The extension is still installed (checked above) but nothing answered,
    // which means the service worker did not start: a failed registration,
    // or a build that replaced its file while Chrome had it loaded. Chrome's
    // own wording for this is "Receiving end does not exist", which reads
    // like a bug in the page rather than something a reload fixes
    throw new RequestFailed(
      "The Calkit extension's background worker isn't running. " +
        "Reload the extension from chrome://extensions, then reload this page.",
      false,
    );
  }
  if (!envelope) {
    throw new RequestFailed("No response from the Calkit extension", false);
  }
  if (!envelope.ok) {
    throw new RequestFailed(
      envelope.error,
      Boolean(envelope.notSignedIn),
      envelope.status ?? null,
    );
  }
  return envelope.data;
}
