// Subsets of the hub's API schema, covering only the fields this extension
// reads. The hub's OpenAPI client is the full definition; duplicating a
// little here keeps the extension free of a build-time dependency on it.

export interface UserPublic {
  id: string;
  email: string;
  full_name?: string | null;
  account_name?: string | null;
  github_username?: string | null;
}

export interface ProjectPublic {
  id: string;
  name: string;
  title: string;
  description?: string | null;
  git_repo_url: string;
  // Its folder in the repo, if it isn't the repo's root
  path?: string | null;
  is_public: boolean;
  owner_account_name: string;
  current_user_access?: "read" | "write" | "admin" | "owner" | null;
}

export interface ProjectsPublic {
  data: ProjectPublic[];
  count: number;
}

export interface StageStatus {
  status:
    | "up-to-date"
    | "stale"
    | "not-run"
    | "unknown"
    | "always-run"
    | "frozen";
  modified_command: boolean;
  modified_inputs: string[];
  modified_outputs: string[];
  missing_outputs: string[];
}

export interface OverleafSyncStatusFile {
  path: string;
  project_path: string;
  state: "new" | "modified" | "deleted";
  figure: boolean;
  stage?: string | null;
  stage_status?: StageStatus | null;
}

export interface OverleafSyncStatus {
  path: string;
  /** Whether Overleaf was asked just now, when answered on this machine. */
  pulled?: boolean;
  overleaf_project_id?: string | null;
  overleaf_url?: string | null;
  last_sync_commit?: string | null;
  project_commit: string;
  overleaf_commit: string;
  commits_from_overleaf: number;
  files_to_push: OverleafSyncStatusFile[];
  files_to_delete: OverleafSyncStatusFile[];
  in_sync: boolean;
}

export interface OverleafLinkPublic {
  overleaf_project_id: string;
  path: string;
  project_owner_name: string;
  project_name: string;
  project_title: string;
  current_user_access?: "read" | "write" | "admin" | "owner" | null;
  /** Its repo on GitHub, e.g., `https://github.com/owner/name`. */
  github_repo_url?: string | null;
  /**
   * The checkout on this machine that answers for it, when the extension
   * is connected to Calkit here, rather than the hub.
   */
  local_path?: string | null;
}

export interface OverleafLookup {
  links: OverleafLinkPublic[];
  /** Projects read during this lookup, and how many were left. */
  projects_scanned: number;
  projects_remaining: number;
}

export interface OverleafSyncResponse {
  commits_from_overleaf: number;
  overleaf_commit: string;
  project_commit: string;
  committed_overleaf: boolean;
  committed_project: boolean;
}

export interface ContentsItemBase {
  name: string;
  path: string;
  type?: string | null;
  size?: number | null;
  in_repo: boolean;
  content?: string | null;
  url?: string | null;
  calkit_object?: Record<string, unknown> | null;
  storage?: "git" | "dvc" | "dvc-zip" | null;
  /** Content hash of a DVC output; equal hashes mean the same file. */
  md5?: string | null;
  stage?: string | null;
}

export interface TextDiffSegment {
  kind: "equal" | "insert" | "delete";
  text: string;
  /** An equal segment standing in for text that was left out. */
  elided: boolean;
}

/** A word-level comparison of one PDF's text at two refs. */
export interface TextDiff {
  path: string;
  base_ref: string;
  head_ref: string;
  identical: boolean;
  segments: TextDiffSegment[];
  truncated: boolean;
}

/** A DVC-tracked output as it stands at one Git ref. */
export interface DvcOutput {
  path: string;
  name: string;
  type?: string | null;
  size?: number | null;
  md5?: string | null;
  storage?: "dvc" | "dvc-zip" | null;
  /** Presigned, and specific to this ref's version of the artifact. */
  url?: string | null;
}

export interface ContentsItem extends ContentsItemBase {
  dir_items?: ContentsItemBase[] | null;
}

export interface Figure {
  path: string;
  title: string;
  description?: string | null;
  stage?: string | null;
  stage_status?: StageStatus | null;
  url?: string | null;
  content?: string | null;
  storage?: "git" | "dvc" | "dvc-zip" | null;
}

export interface FiguresPage {
  items: Figure[];
  total: number;
}

export interface Table {
  path: string;
  title: string;
  stage?: string | null;
  stage_status?: StageStatus | null;
}

export interface Result {
  path: string;
  title: string;
  key?: string | null;
  stage?: string | null;
  stage_status?: StageStatus | null;
}

/** Where a path, or one value in a results file, came from. */
export interface Provenance {
  path: string;
  key?: string | null;
  exists: boolean;
  value?: unknown;
  value_error?: string | null;
  stage?: string | null;
  stage_kind?: string | null;
  /** The app an export stage runs, e.g., Inkscape. */
  stage_app?: string | null;
  /** What to edit to change it: the stage's script, notebook, or document. */
  source?: string | null;
  command?: string | null;
  /** What a manual step says to do. */
  message?: string | null;
  inputs: string[];
  stage_status?: StageStatus | null;
  stale_reason?: "pipeline" | "frozen" | null;
  /** Where a copy, e.g., one put beside a document, came from. */
  copied_from?: string | null;
  copy_stage?: string | null;
  /**
   * Where calkit.yaml says something no stage makes came from, e.g., an
   * import or who created it, maybe recorded for a folder it's in.
   */
  origin?: string | null;
  origin_url?: string | null;
  origin_path?: string | null;
  /** Imported from a Git repo or another project, so it can be updated. */
  updatable?: boolean;
  /** Whether its source has something newer, if that's known. */
  update_available?: boolean | null;
  /** Data behind it, however far back, nothing records the origin of. */
  gaps?: ProvenanceGap[];
}

/** The stage exporting a figure from the file it's drawn in. */
export interface ExportStage {
  name: string;
  /** As written under its name in calkit.yaml. */
  stage: Record<string, unknown>;
  /** The app that exports it as the pipeline runs, if one does. */
  exported_by?: string | null;
  saved: boolean;
}

/** A file a new stage needs, uploaded or already in the project. */
export interface StageFile {
  path: string;
  /** Uploaded, base64-encoded. */
  content?: string;
  /** Recorded as created by whoever adds it, e.g., a Photoshop file. */
  created_by_me?: boolean;
}

export interface ImportUpdate {
  path: string;
  /** Whether the file changed, not only the commit it's recorded at. */
  changed: boolean;
  rev?: string | null;
}

/** A stage made from a script, as `calkit xr` makes one, maybe saved. */
export interface StageFromScriptOrNotebookResponse {
  stage_name: string;
  stage_yaml: string;
  environment: string;
  environment_is_new: boolean;
  environment_spec_path?: string | null;
  environment_spec_content?: string | null;
  dependencies: string[];
  inputs: string[];
  outputs: string[];
  /** Found by reading it or declared by its stage, not just shown. */
  found_outputs?: string[];
  /** Inputs that aren't in the project and that no stage produces. */
  missing_inputs: string[];
  /** Data read from outside the project, as the script names it. */
  external_inputs?: string[];
  /** Data paths changed to read from the project instead, as named. */
  rewritten?: string[];
  /** Which output is what the document shows. */
  produces?: string | null;
  /** Documents changed to show it from there, with `\ckfigure`. */
  included_in: string[];
  saved: boolean;
  git_repo_url: string;
}

/** The project's pipeline, as the hub summarizes it. */
export interface ProjectPipeline {
  /** Stages calkit.yaml declares, in its order. */
  ck_stages: string[];
  stage_statuses: Record<string, StageStatus>;
  status: "up-to-date" | "stale" | "unknown";
  error?: string | null;
  /** The compiled DVC stages, by name, with what each runs and reads. */
  dvc_stages?: Record<
    string,
    {
      cmd?: string | string[];
      deps?: string[] | null;
      outs?: (string | Record<string, unknown>)[] | null;
    }
  >;
}

/** A run of the pipeline, wherever it ran. */
export interface PipelineRun {
  id: string;
  location: "github-actions" | "local";
  status: "queued" | "running" | "succeeded" | "failed" | "canceled";
  created: string;
  started?: string | null;
  finished?: string | null;
  url?: string | null;
  git_rev?: string | null;
  branch?: string | null;
  started_by?: string | null;
  /** By file name. */
  github_workflow?: string | null;
  /** Unknown for one just started, until GitHub lists it. */
  github_run_id?: number | null;
  /** For one on this machine, why it failed, and the end of its output. */
  error?: string | null;
  output?: string | null;
  /** For one on this machine that's running, what it's doing now. */
  progress?: RunProgress | null;
}

/** How far a run on this machine has got, from what it's printed. */
export interface RunProgress {
  phase: "starting" | "syncing" | "running" | "finishing" | "saving";
  /** The stage running now, if one is, e.g., "sweep@1". */
  stage: string | null;
  n_done: number;
  /** Unknown until the pipeline's been compiled. */
  n_stages: number | null;
}

export interface PipelineRuns {
  /** Newest first. */
  runs: PipelineRun[];
  total: number;
  github_workflow?: string | null;
  can_start: boolean;
  cannot_start_reason?: string | null;
}

export interface ProvenanceGap {
  path: string;
  steps: { path: string; stage?: string | null }[];
  /** Imported, but from somewhere only described, which nobody can check. */
  unchecked?: boolean;
}

export interface ReferenceEntry {
  type: string;
  key: string;
  file_path?: string | null;
  url?: string | null;
  attrs: Record<string, string>;
  zotero_item_key?: string | null;
  has_pdf: boolean;
  note_count: number;
}

export interface ReferenceZoteroLink {
  library_type: "user" | "group";
  library_id: string;
  collection_key: string;
  collection_name?: string | null;
  last_synced?: string | null;
}

export interface References {
  path: string;
  entries?: ReferenceEntry[] | null;
  zotero?: ReferenceZoteroLink | null;
  stages?: string[] | null;
}

export interface ReferenceSearchMatch {
  project_owner_name: string;
  project_name: string;
  project_title: string;
  path: string;
  key: string;
  type: string;
  title?: string | null;
  doi?: string | null;
  note_count: number;
  /** Null when the caller passed no filter and everything came back. */
  matched_on: "doi" | "arxiv_id" | "title" | null;
}

export interface ReferenceNote {
  text: string;
  highlight?: { position: Record<string, unknown>; quote: string } | null;
}

/**
 * What a repo's calkit.yaml says about itself, read straight from GitHub.
 *
 * A project declares the hub it belongs to, so the file is a more direct
 * answer than asking one hub whether it knows the repo. An absent `hub`
 * key means calkit.io, matching the Python package.
 */
export interface CalkitYamlInfo {
  present: boolean;
  /**
   * Hub the project belongs to, already resolved: a declared hub, or
   * calkit.io when the file names none. Null only when there's no
   * calkit.yaml to read, where the repo isn't a Calkit project at all.
   */
  hubUrl: string | null;
}

/** A release of a project, as its calkit.yaml records it. */
export interface ProjectRelease {
  name: string;
  kind?: string | null;
  path?: string | string[] | null;
  /** Where it is, e.g., "zenodo", or nothing for one kept in the project. */
  publisher?: string | null;
  date?: string | null;
  doi?: string | null;
  url?: string | null;
  internal?: boolean;
  /**
   * On an archival service but not published, as far as the project on
   * this machine says, which the hub doesn't.
   */
  draft?: boolean | null;
}

/** Who a release is by, as calkit names an author's fields. */
export interface ReleaseAuthor {
  first_name: string;
  last_name: string;
  affiliation?: string | null;
  orcid?: string | null;
}

/** A project's releases, as recorded, and how a new one would be made. */
export interface ProjectReleases {
  releases: ProjectRelease[];
  /** The archival services a new one can go to, from calkit.releases. */
  services: { id: string; name: string }[];
  /** Only from this machine, where a new one is made. */
  new?: {
    name: string;
    /** The service used by default. */
    service: string;
    /** Those in CITATION.cff, or else the user, to start from. */
    authors: ReleaseAuthor[];
    user_author: Partial<Record<keyof ReleaseAuthor, string | null>> | null;
    /** What it's licensed as when the project has no license file. */
    license_ids: string[] | null;
  } | null;
}

/** The fields of a GitHub repo the extension uses, from GET /user/github/repos. */
export interface GithubRepo {
  full_name: string;
  name: string;
  description?: string | null;
  private: boolean;
}

/** The refs a pull request compares, from the GitHub API. */
export interface PullRequestRefs {
  number: number;
  title: string;
  head_ref: string;
  base_ref: string;
  head_sha: string;
  base_sha: string;
}
