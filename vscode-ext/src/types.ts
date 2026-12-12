import type { CalkitEnvironment } from "./environments";

export interface PipelineStage {
  kind?: string;
  notebook_path?: string;
  script_path?: string;
  target_path?: string;
  path?: string;
  environment?: string;
  inputs?: string[];
  outputs?: (
    | string
    | { path: string; storage?: string; [key: string]: unknown }
  )[];
  slurm?: {
    setup?: string[];
    [key: string]: unknown;
  };
  scheduler?: {
    log_path?: string;
    [key: string]: unknown;
  };
  // When present, the stage is run once per iteration; its declared outputs are
  // templated with calkit's `{arg_name}` placeholders.
  iterate_over?: unknown;
  // Not in calkit.yaml: where a stage merged in from a subproject runs,
  // relative to the root, for paths derived from it since its own are
  // already made relative to the root.
  subproject_wdir?: string;
  [key: string]: unknown;
}

export interface NotebookEntry {
  path: string;
  environment?: string;
  stage?: string;
}

export interface FigureEntry {
  path: string;
  stage?: string;
  imported_from?: unknown;
  created_by?: unknown;
  [key: string]: unknown;
}

export interface DatasetEntry {
  path: string;
  stage?: string;
  imported_from?: unknown;
  [key: string]: unknown;
}

// Figures, datasets, results, presentations, and publications all share the
// same basic shape in calkit.yaml (a path with optional title/stage/provenance).
export interface ArtifactEntry {
  path: string;
  title?: string;
  stage?: string;
  // Not in calkit.yaml: the stages that produce it, as `calkit list` says,
  // for one whose own path no stage declares, e.g., a folder whose files
  // are each an output, and the files in it nothing accounts for
  stages?: string[];
  files_without_origin?: string[];
  imported_from?: unknown;
  [key: string]: unknown;
}

// Where `calkit list` says an artifact comes from: the stages that produce
// it, or, for a folder stages write only part of, the files in it nothing
// accounts for
export interface ListedOrigin {
  stages: string[];
  filesWithoutOrigin: string[];
}

// A question can be a plain string or, in the richer schema, an object with a
// hypothesis, answer, and supporting evidence (figures or results). See the
// Python `Question` model in calkit/models/core.py. Evidence with no kind is
// a plain file, optionally at some lines, unless it has a key or values,
// which makes it a result.
export interface QuestionEvidence {
  kind?: string | null;
  path?: string;
  key?: string;
  values?: Record<string, string>;
  lines?: number | string;
  explanation?: string;
  [key: string]: unknown;
}

// A person's sign-off on a question, as a verification (the stages implement
// the approach) or a validation (the approach suits the question and the
// evidence justifies the answer)
export interface SignOffEntry {
  by?: { name?: string; email?: string; with_ai?: string | string[] };
  date?: string;
  notes?: string;
  [key: string]: unknown;
}

export interface QuestionEntry {
  question: string;
  hypothesis?: string;
  approach?: string;
  // A mapping keyed by "if <condition>", "elif <condition>" and "else" picks
  // its wording from the evidence.
  answer?: string | Record<string, string>;
  evidence?: QuestionEvidence[];
  notes?: string;
  verifications?: SignOffEntry[];
  validations?: SignOffEntry[];
  [key: string]: unknown;
}

// What `calkit check questions --json` reports for one sign-off and one
// question. See `SignOffCheck` and `QuestionCheck` in calkit/questions.py.
// Fields an older CLI doesn't report are optional.
export interface SignOffCheck {
  by: string;
  date?: string | null;
  notes?: string | null;
  with_ai?: string[];
  status: "current" | "stale" | "unchecked";
  commit?: string | null;
  message?: string | null;
}

export type SignOffStatus = "none" | "current" | "stale";

export interface QuestionCheck {
  index: number;
  // The subproject it belongs to, relative to the project, if not this one
  project?: string | null;
  question: string;
  answered: boolean;
  status:
    | "ok"
    | "stale"
    | "frozen"
    | "missing"
    | "error"
    | "unanswered"
    | "no-evidence";
  message?: string | null;
  evidence?: { path?: string; stage?: string | null; status?: string }[];
  hypothesis?: boolean;
  approach?: boolean;
  stages?: string[];
  verifications?: SignOffCheck[];
  validations?: SignOffCheck[];
  verification_status?: SignOffStatus;
  validation_status?: SignOffStatus;
}

export interface CalkitInfo {
  name?: string;
  environments?: Record<string, CalkitEnvironment>;
  notebooks?: NotebookEntry[];
  questions?: (string | QuestionEntry)[];
  figures?: FigureEntry[];
  datasets?: DatasetEntry[];
  // Anything else, which can record who created it or where it came from
  misc?: ArtifactEntry[];
  results?: ArtifactEntry[];
  publications?: ArtifactEntry[];
  presentations?: ArtifactEntry[];
  apps?: Record<string, AppEntry>;
  subprojects?: { path?: string; [key: string]: unknown }[];
  pipeline?: {
    stages?: Record<string, PipelineStage>;
  };
}

// An app in the project's ``apps`` mapping. ``stage`` is what ties it back
// to the notebook or script that builds it.
export interface AppEntry {
  kind?: string;
  path?: string;
  title?: string;
  description?: string;
  stage?: string;
}

export interface EnvDescription {
  kind?: string;
  spec_path?: string;
  lock_path?: string;
  prefix?: string;
  python?: string;
}

// Per-stage staleness detail from `calkit status --json` (the Python
// `StaleStage` model). Used to show *what* is stale about a stage in the
// sidebar, not just that it is.
export interface StaleStageDetail {
  stale_outputs?: string[];
  modified_inputs?: string[];
  modified_outputs?: string[];
  modified_command?: boolean;
  always_run?: boolean;
  is_subproject?: boolean;
}

export interface DvcStage {
  cmd?: string;
  deps?: (string | Record<string, unknown>)[];
  outs?: (string | Record<string, unknown>)[];
  params?: unknown[];
  desc?: string;
  // Present on iterate_over stages: a map of arg name to its list of values.
  // The deps/outs are templated with `${item.<arg>}` against this.
  matrix?: Record<string, unknown[]>;
  // Present instead of a matrix on stages iterating over a table: items by
  // the name DVC gives each, with the stage's body under `do`.
  foreach?: Record<string, Record<string, unknown>>;
  do?: DvcStage;
  [key: string]: unknown;
}

export interface DvcYaml {
  stages?: Record<string, DvcStage>;
}
