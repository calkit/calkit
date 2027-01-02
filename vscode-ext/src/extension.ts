import * as path from "node:path";
import * as fs from "node:fs";
import { execFile, spawn } from "node:child_process";
import { promisify } from "node:util";
import * as http from "node:http";
import * as https from "node:https";
import * as net from "node:net";
import * as os from "node:os";
import * as vscode from "vscode";
import YAML from "yaml";
import { isAppControlBlock, isCliTimeout, missingInstallDirs } from "./cli";
import {
  compactSlurmOptions,
  findCalkitEnvKernelSourceCandidate,
  getDefaultSlurmOptions,
  getMissingSlurmResources,
  kernelRegistrationKinds,
  makeCalkitEnvKernelSourceCandidates,
  mergeSlurmOptions,
  parsePixiPackages,
  parseRemoteSshHost,
  parseSlurmServerOutput,
  parseUvPackages,
  SLURM_NODE_MARKER,
  slurmOptionsToOptionList,
  type CalkitEnvNotebookKernelSource,
  type CalkitEnvironment,
  type EnvKind,
  type SlurmLaunchOptions,
  getKernelMatchRank,
  getPythonEnvDir,
  type KernelController,
} from "./environments";
import {
  getConfiguredCandidateForNotebookPath as resolveConfiguredCandidateForNotebookPath,
  getNotebookHtmlPath,
  getStageNotebookPath,
  resolveNotebookEnvironmentName,
} from "./notebooks";
import type {
  CalkitInfo,
  DvcYaml,
  EnvDescription,
  PipelineStage,
  StaleStageDetail,
} from "./types";
import {
  dvcStageOutputPaths,
  collapseStaleStageDetails,
  expandIteratedPath,
  getCalkitStageName,
  getStageIterationItems,
} from "./pipeline/core";
import {
  collectSubprojects,
  findProjectDir,
  findUndeclaredProjectDir,
  mergeSubprojectConfigs,
  mergeSubprojectDvcYaml,
  qualifyEnvDescriptions,
  qualifyName,
  rebaseStages,
  splitQualifiedName,
  splitSubprojectPath,
  stageNameFromDvcAddress,
  type QuestionOrigin,
  type Subproject,
} from "./subprojects";
import { alignQuestionChecks, parseQuestionChecks } from "./questions";
import {
  formatYamlSyntaxError,
  yamlSyntaxError,
  type YamlSyntaxError,
} from "./yaml";
import { CalkitSidebarProvider } from "./sidebar";
import {
  resolveFigureRefStage,
  resolveImageRefToRepoRelative,
} from "./figures/core";
import {
  findMarkdownStageBlocks,
  markdownStagePath,
  splitMarkdownStageName,
} from "./markdown/core";
import {
  ImageSourceRoundTrip,
  MarkdownStageCodeLensProvider,
  extendMarkdownIt,
} from "./markdown/view";
import { isSyncedWithOverleaf } from "./overleaf/core";
import {
  checkOverleaf,
  registerOverleaf,
  runPipeline,
  setOverleafSynced,
  suggestCommitMessage,
} from "./overleaf/view";
import { registerCellOutputs } from "./cell-outputs/view";
import {
  documentStagePdf,
  documentStageSource,
  findLatexStage,
  latexStagePdf,
  latexStageSource,
  latexPreviewCommand,
  latexWorkingDiffPath,
  latexWorkshopBuildsWithCalkit,
  needsLatexStage,
  pipelineLatexDiffs,
  type PipelineLatexDiff,
} from "./latex/core";
import { PDF_REVIEW_VIEW_TYPE, PdfReviewProvider } from "./latex/review";
import { APP_FILE_EXTENSIONS } from "./app-files/core";
import { openInApp } from "./app-files/view";
import { PPTX_PREVIEW_VIEW_TYPE, PptxPreviewProvider } from "./pptx/view";
import { SourceComments } from "./comments/editor";
import {
  FigureSourceCodeLensProvider,
  openFiguresCarousel,
} from "./figures/view";
import {
  getDataPaths,
  getBlankLatexDocument,
  getCkSnippet,
  getFigureScript,
  getResultScript,
  insertIntoDocument,
  getSlug,
  getTypedNumbers,
} from "./connections/core";
import type { ConnectionGraph } from "./connections/core";
import { openConnectionsView } from "./connections/view";

const COMMAND_SELECT_ENV = "calkit-vscode.selectCalkitEnvironment";
const COMMAND_CREATE_ENV = "calkit-vscode.createCalkitEnvironment";
const COMMAND_EDIT_ENV = "calkit-vscode.editEnvironment";
const COMMAND_EDIT_NOTEBOOK_ENV = "calkit-vscode.editNotebookEnvironment";
const COMMAND_OPEN_STAGE_FILE = "calkit-vscode.openStageFile";
const COMMAND_START_SLURM = "calkit-vscode.startCalkitSlurmJob";
const COMMAND_STOP_SLURM = "calkit-vscode.stopCalkitSlurmJob";
const COMMAND_RESTART_JOB = "calkit-vscode.restartCalkitJob";
const COMMAND_SHOW_PROVENANCE = "calkit-vscode.showProvenance";
const COMMAND_RUN_STAGE = "calkit-vscode.runStage";
const COMMAND_RUN_STAGE_FOR_FILE = "calkit-vscode.runStageForFile";
const COMMAND_ADD_LATEX_STAGE = "calkit-vscode.addLatexStage";
const COMMAND_RUN_MARKDOWN_STAGE = "calkit-vscode.runMarkdownStage";
const COMMAND_EDIT_IMAGE_SOURCE = "calkit-vscode.editImageSource";
const COMMAND_RUN_PIPELINE = "calkit-vscode.runPipeline";
const COMMAND_SHOW_DAG = "calkit-vscode.showPipelineDag";
const COMMAND_SHOW_CONNECTIONS = "calkit-vscode.showConnections";
const COMMAND_NEW_STAGE = "calkit-vscode.newStage";
const COMMAND_EDIT_STAGE = "calkit-vscode.editStage";
const COMMAND_DEFINE_PROVENANCE = "calkit-vscode.defineProvenance";
const COMMAND_DEFINE_ARTIFACT_STAGE = "calkit-vscode.defineArtifactStage";
const COMMAND_DEFINE_ARTIFACT_IMPORT = "calkit-vscode.defineArtifactImport";
const COMMAND_DEFINE_ARTIFACT_CREATED = "calkit-vscode.defineArtifactCreated";
const COMMAND_RUN_ARTIFACT_STAGE = "calkit-vscode.runArtifactStage";
const COMMAND_RUN_NOTEBOOK_STAGE = "calkit-vscode.runNotebookStage";
const COMMAND_EDIT_NOTEBOOK_STAGE = "calkit-vscode.editNotebookStage";
const COMMAND_DEFINE_NOTEBOOK_STAGE = "calkit-vscode.defineNotebookStage";
const COMMAND_REFRESH_SIDEBAR = "calkit-vscode.refreshSidebar";
const COMMAND_SEARCH_SIDEBAR = "calkit-vscode.searchSidebar";
const COMMAND_CLEAR_SIDEBAR_SEARCH = "calkit-vscode.clearSidebarSearch";
const COMMAND_ENABLE_AUTO_REFRESH = "calkit-vscode.enableAutoRefresh";
const COMMAND_DISABLE_AUTO_REFRESH = "calkit-vscode.disableAutoRefresh";
const COMMAND_OPEN_CALKIT_YAML = "calkit-vscode.openCalkitYaml";
const COMMAND_OPEN_FIGURES_CAROUSEL = "calkit-vscode.openFiguresCarousel";
const COMMAND_OPEN_FILE_HISTORY = "calkit-vscode.openFileHistory";
const COMMAND_INIT_PROJECT = "calkit-vscode.initProject";
const COMMAND_OPEN_NOTEBOOK_HTML = "calkit-vscode.openNotebookHtml";
const COMMAND_PREVIEW_PLOTLY = "calkit-vscode.previewPlotlyFigure";
const COMMAND_PREVIEW_PLOTLY_TO_SIDE =
  "calkit-vscode.previewPlotlyFigureToSide";
const COMMAND_OPEN_PLOTLY_SOURCE = "calkit-vscode.openPlotlyAsSource";
const COMMAND_OPEN_STAGE_PDF = "calkit-vscode.openStagePdf";
const COMMAND_GO_TO_FIGURE_SOURCE = "calkit-vscode.goToFigureSource";
const COMMAND_DIFF_LATEX = "calkit-vscode.diffLatex";
const COMMAND_SHOW_LATEX_PDF = "calkit-vscode.showLatexPdf";
const COMMAND_SHOW_LATEX_SOURCE = "calkit-vscode.showLatexSource";
const COMMAND_PREVIEW_LATEX = "calkit-vscode.previewLatex";
const COMMAND_SHOW_IN_PDF = "calkit-vscode.showInPdf";
const COMMAND_SHOW_IN_PDF_TO_SIDE = "calkit-vscode.showInPdfToSide";
const COMMAND_PDF_GO_TO_SOURCE = "calkit-vscode.pdfGoToSource";
const COMMAND_PDF_GO_TO_SOURCE_TO_SIDE = "calkit-vscode.pdfGoToSourceToSide";
const COMMAND_TOGGLE_PDF_SOURCE = "calkit-vscode.togglePdfSource";
const COMMAND_OPEN_IN_APP = "calkit-vscode.openInApp";
const COMMAND_SAVE = "calkit-vscode.save";
const COMMAND_VIEW_STAGE = "calkit-vscode.viewStage";
const COMMAND_VIEW_ENVIRONMENT = "calkit-vscode.viewEnvironment";
const COMMAND_HIDE_SECTION = "calkit-vscode.hideSection";
const COMMAND_MANAGE_SECTIONS = "calkit-vscode.manageSections";
const COMMAND_ADD_QUESTION = "calkit-vscode.addQuestion";
const COMMAND_DELETE_QUESTION = "calkit-vscode.deleteQuestion";

// All sidebar sections in display order, for the "Manage sections" picker. The
// id is the suffix after "section-" used in calkit.sidebar.hiddenSections.
const SIDEBAR_SECTIONS: { id: string; label: string }[] = [
  { id: "questions", label: "Questions" },
  { id: "envs", label: "Environments" },
  { id: "pipeline", label: "Pipeline" },
  { id: "notebooks", label: "Notebooks" },
  { id: "figures", label: "Figures" },
  { id: "datasets", label: "Datasets" },
  { id: "documents", label: "Documents" },
  { id: "publications", label: "Publications" },
  { id: "overleaf", label: "Overleaf" },
  { id: "presentations", label: "Presentations" },
  { id: "results", label: "Results" },
];
const FIGURE_EXTENSIONS = new Set([
  ".png",
  ".jpg",
  ".jpeg",
  ".gif",
  ".svg",
  ".pdf",
  ".eps",
  ".tiff",
  ".tif",
]);
const DATASET_EXTENSIONS = new Set([
  ".csv",
  ".h5",
  ".hdf5",
  ".parquet",
  ".nc",
  ".zarr",
  ".feather",
  ".arrow",
  ".avro",
  ".json",
  ".jsonl",
  ".ndjson",
]);
const NOTEBOOK_EXTENSION = ".ipynb";
const STATE_KEY_NOTEBOOK_PROFILES = "calkit.notebook.launchProfiles";
const execFileAsync = promisify(execFile);
const DEFAULT_MIN_CALKIT_VERSION = "0.55.3";
const CLI_VERSION_CHECK_TIMEOUT_MS = 15_000;
const DEFAULT_NOTEBOOK_SLURM_TIME = "120";
const CALKIT_INSTALL_DOCS_URL = "https://docs.calkit.org/installation";
const SMART_APP_CONTROL_DOCS_URL = `${CALKIT_INSTALL_DOCS_URL}/#windows-smart-app-control`;
const WINDOWS_INSTALL_SCRIPT = "irm install-ps1.calkit.org | iex";
const WINDOWS_INSTALL_COMMAND = `powershell -ExecutionPolicy ByPass -c "${WINDOWS_INSTALL_SCRIPT}"`;
const UNIX_INSTALL_COMMAND = "curl -LsSf install.calkit.org | sh";
const MISSING_IJULIA_ERROR_TEXT =
  "IJulia is not installed in this Julia environment";

let outputChannel: vscode.OutputChannel;
let slurmStatusBarItem: vscode.StatusBarItem | undefined;
let jupyterServerProcess: import("node:child_process").ChildProcess | undefined;
let activeJupyterServerSession: ActiveJupyterServerSession | undefined;
let extensionContextRef: vscode.ExtensionContext | undefined;
const autoSelectingNotebookUris = new Set<string>();
const configuredNotebooksThisSession = new Set<string>();
const slurmAutoStartDeclinedThisSession = new Set<string>();
const slurmAutoStartSuppressedThisSession = new Set<string>();
let hasCheckedCalkitCli = false;
const pipelineOutputUris = new Set<string>();
const staleOutputUris = new Set<string>();
const staleStageNames = new Set<string>();
// What is stale about each stale stage (modified inputs/outputs, script,
// environment, command), keyed by base stage name. Surfaced as per-property
// markers under a stale stage in the sidebar.
let staleStageDetails: Record<string, StaleStageDetail> = {};
// Stages currently being executed by an in-progress `calkit run` (reported by
// `calkit status --json` as pipeline.running_stages); shown with a spinner.
const runningStageNames = new Set<string>();
// Imported artifacts (figures or publications with a non-empty imported_from)
// are legitimately not produced by the pipeline, so they're exempt from the
// "!" badge below.
const importedArtifactUris = new Set<string>();
const pipelineNotebookUris = new Set<string>();
// The root's config with its subprojects' folded in, which is what the
// sidebar and decorations show. Anything that writes reads the one project
// it writes to instead.
let currentCalkitConfig: CalkitInfo | undefined;
// Bumped by each refresh of the pipeline context, so one that a newer refresh
// has overtaken doesn't overwrite its state
let pipelineContextGeneration = 0;
// Subproject directories, relative to the workspace root
let currentSubprojectDirs: string[] = [];
let currentQuestionOrigins: QuestionOrigin[] = [];
let currentArtifactOrigins = new Map<string, string>();
// For telling open PDF viewers when the config has been read
let pdfReviewProvider: PdfReviewProvider | undefined;
// Whether a calkit.yaml exists in the workspace. The sidebar is gated on this:
// when false, the config passed to the sidebar is treated as undefined so the
// "Initialize Calkit Project" welcome view shows and no badge is displayed.
let currentCalkitYamlExists = false;
let currentDvcYaml: DvcYaml | undefined;
let currentEnvDescriptions: Record<string, EnvDescription> | undefined;
let currentDetectedNotebooks: string[] = [];
let currentDetectedFigures: string[] = [];
let currentDetectedDatasets: string[] = [];
let currentDetectedResults: string[] = [];
let currentDetectedPresentations: string[] = [];
let sidebarProvider: CalkitSidebarProvider | undefined;
let sidebarTreeView:
  | vscode.TreeView<import("./sidebar").SidebarItem>
  | undefined;
let refreshDebounceTimer: NodeJS.Timeout | undefined;

function log(message: string): void {
  if (outputChannel) {
    outputChannel.appendLine(message);
  }
}

interface NotebookLaunchProfile {
  notebookUri: string;
  environmentName: string;
  innerEnvironment: string;
  innerKind: EnvKind;
  outerSlurmEnvironment?: string;
  slurmOptions?: SlurmLaunchOptions;
  preferredPort?: number;
}

interface ActiveJupyterServerSession {
  kind: "slurm" | "docker" | "other";
  notebookUri?: string;
  // Where a SLURM job's server ended up, parsed from its output
  host?: string;
  port?: number;
}

export function activate(context: vscode.ExtensionContext): {
  extendMarkdownIt: (md: Parameters<typeof extendMarkdownIt>[0]) => unknown;
} {
  console.log("Calkit extension: activate() called");
  extensionContextRef = context;
  outputChannel = vscode.window.createOutputChannel("Calkit");
  context.subscriptions.push(outputChannel);
  // Tell Calkit what runs it, for those who share usage, which it does only
  // if turned on there and not turned off here
  process.env.CALKIT_CLIENT = "vscode";
  // What it was set to outside VS Code, e.g., to turn sharing off, stays
  const ownShareUsage = process.env.CALKIT_SHARE_USAGE;
  const applyTelemetrySetting = () => {
    if (!vscode.env.isTelemetryEnabled) {
      process.env.CALKIT_SHARE_USAGE = "false";
    } else if (ownShareUsage === undefined) {
      delete process.env.CALKIT_SHARE_USAGE;
    } else {
      process.env.CALKIT_SHARE_USAGE = ownShareUsage;
    }
  };
  applyTelemetrySetting();
  context.subscriptions.push(
    vscode.env.onDidChangeTelemetryEnabled(applyTelemetrySetting),
  );
  // Before anything runs calkit, which VS Code may not have on PATH
  const addedDirs = missingInstallDirs(
    process.env,
    os.homedir(),
    process.platform,
  );
  if (addedDirs.length) {
    process.env.PATH = [process.env.PATH, ...addedDirs]
      .filter(Boolean)
      .join(path.delimiter);
    log(`Added install folders missing from PATH: ${addedDirs.join(", ")}`);
  }
  slurmStatusBarItem = vscode.window.createStatusBarItem(
    vscode.StatusBarAlignment.Right,
    200,
  );
  slurmStatusBarItem.text = "$(server-process)";
  slurmStatusBarItem.name = "Calkit SLURM Job";
  slurmStatusBarItem.tooltip =
    "Calkit Jupyter SLURM job is running. Click to stop.";
  slurmStatusBarItem.command = COMMAND_STOP_SLURM;
  context.subscriptions.push(slurmStatusBarItem);
  log("Calkit extension activated");
  console.log("Calkit extension: outputChannel created and registered");

  context.subscriptions.push(
    vscode.commands.registerCommand(COMMAND_SELECT_ENV, async () => {
      return await selectCalkitEnvironment(context);
    }),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(COMMAND_CREATE_ENV, async () => {
      const workspaceRoot = getWorkspaceRoot();
      if (!workspaceRoot) {
        void vscode.window.showErrorMessage(
          "Open a workspace folder to create Calkit environments.",
        );
        return;
      }
      await showEnvCreatorWebview(context, workspaceRoot);
      await refreshNotebookToolbarContext(context);
    }),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(
      COMMAND_EDIT_ENV,
      async (item?: import("./sidebar").SidebarItem) => {
        const envName = item?.nodeId;
        if (!envName) {
          return;
        }
        const workspaceRoot = getWorkspaceRoot();
        if (!workspaceRoot) {
          return;
        }
        await openEnvironmentEditor(context, workspaceRoot, envName);
      },
    ),
  );

  // Edit the active notebook's configured environment (the inner environment,
  // which carries the package spec) straight from the notebook toolbar.
  context.subscriptions.push(
    vscode.commands.registerCommand(COMMAND_EDIT_NOTEBOOK_ENV, async () => {
      const workspaceRoot = getWorkspaceRoot();
      const projectRoot = getNotebookProjectRoot();
      if (!workspaceRoot || !projectRoot) {
        void vscode.window.showErrorMessage(
          "Open a workspace folder to edit Calkit environments.",
        );
        return;
      }
      const notebookRelativePath = getActiveNotebookRelativePath(projectRoot);
      if (!notebookRelativePath) {
        void vscode.window.showErrorMessage("No active notebook.");
        return;
      }
      const candidate = await getConfiguredCandidateForNotebookPath(
        projectRoot,
        notebookRelativePath,
      );
      if (!candidate) {
        void vscode.window.showInformationMessage(
          "No environment is configured for this notebook yet. " +
            "Use 'Select Notebook Environment' first.",
        );
        return;
      }
      // Named as the root sees it, unless the root doesn't declare its project
      const dir =
        path.relative(workspaceRoot, projectRoot).replace(/\\/g, "/") || ".";
      if (dir === "." || currentSubprojectDirs.includes(dir)) {
        await openEnvironmentEditor(
          context,
          workspaceRoot,
          qualifyName(dir, candidate.innerEnvironment),
        );
        return;
      }
      const env = (await readCalkitConfig(projectRoot))?.environments?.[
        candidate.innerEnvironment
      ];
      await showEnvCreatorWebview(
        context,
        projectRoot,
        candidate.innerEnvironment,
        env,
        typeof env?.path === "string" ? env.path : undefined,
      );
    }),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(
      COMMAND_OPEN_STAGE_FILE,
      async (item?: import("./sidebar").SidebarItem) => {
        const stageName = item?.nodeId;
        if (!stageName) {
          return;
        }
        const workspaceRoot = getWorkspaceRoot();
        if (!workspaceRoot) {
          return;
        }
        await openStageSourceFile(workspaceRoot, stageName);
      },
    ),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(COMMAND_START_SLURM, async () => {
      await startSlurmJobForActiveNotebook(context);
    }),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(COMMAND_STOP_SLURM, async () => {
      await stopSlurmJobForActiveNotebook(context);
    }),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(COMMAND_RESTART_JOB, async () => {
      await restartCalkitJobForActiveNotebook(context);
    }),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(
      COMMAND_SHOW_PROVENANCE,
      async (uri?: vscode.Uri) => {
        const fileUri = uri ?? vscode.window.activeTextEditor?.document.uri;
        if (!fileUri) {
          void vscode.window.showErrorMessage(
            "No file selected to show source for.",
          );
          return;
        }
        const workspaceRoot = getWorkspaceRoot();
        if (!workspaceRoot) {
          return;
        }
        const stageName = await findStageForFile(workspaceRoot, fileUri);
        if (!stageName) {
          void vscode.window.showErrorMessage(
            `No pipeline stage found for '${path.basename(fileUri.fsPath)}'.`,
          );
          return;
        }
        await revealStageInSidebar(stageName);
      },
    ),
  );

  context.subscriptions.push(
    vscode.window.registerCustomEditorProvider(
      PLOTLY_PREVIEW_VIEW_TYPE,
      new PlotlyPreviewProvider(context),
      { supportsMultipleEditorsPerDocument: true },
    ),
  );

  const pdfReview = new PdfReviewProvider(context, {
    getWorkspaceRoot,
    getStages: (file) => {
      const workspaceRoot = getWorkspaceRoot();
      return workspaceRoot
        ? getDocumentStages(workspaceRoot, file)
        : currentCalkitConfig?.pipeline?.stages ?? {};
    },
    getPublications: () => currentCalkitConfig?.publications ?? [],
    getNonce,
    promptUpgrade: (message) =>
      void promptCalkitInstallOrUpgrade({
        mode: "upgrade",
        title: "Calkit CLI upgrade required",
        message,
      }),
  });
  pdfReviewProvider = pdfReview;
  context.subscriptions.push(
    new SourceComments({
      promptUpgrade: (message) =>
        void promptCalkitInstallOrUpgrade({
          mode: "upgrade",
          title: "Calkit CLI upgrade required",
          message,
        }),
      log,
    }),
  );
  context.subscriptions.push(
    vscode.window.registerCustomEditorProvider(
      PDF_REVIEW_VIEW_TYPE,
      pdfReview,
      { webviewOptions: { retainContextWhenHidden: true } },
    ),
    vscode.window.registerCustomEditorProvider(
      PPTX_PREVIEW_VIEW_TYPE,
      new PptxPreviewProvider(context.extensionUri, getNonce),
      {
        supportsMultipleEditorsPerDocument: true,
        webviewOptions: { retainContextWhenHidden: true },
      },
    ),
  );

  const activeTabUri = (uri?: vscode.Uri): vscode.Uri | undefined =>
    uri ??
    vscode.window.activeTextEditor?.document.uri ??
    tabResourceUri(vscode.window.tabGroups.activeTabGroup.activeTab);

  context.subscriptions.push(
    vscode.commands.registerCommand(
      COMMAND_PREVIEW_PLOTLY,
      (uri?: vscode.Uri) => {
        const fileUri = activeTabUri(uri);
        if (fileUri) {
          // Replace the source in the same tab (toggleable back to source).
          void reopenEditorInPlace(fileUri, PLOTLY_PREVIEW_VIEW_TYPE);
        }
      },
    ),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(
      COMMAND_PREVIEW_PLOTLY_TO_SIDE,
      (uri?: vscode.Uri) => {
        const fileUri = activeTabUri(uri);
        if (fileUri) {
          void vscode.commands.executeCommand(
            "vscode.openWith",
            fileUri,
            PLOTLY_PREVIEW_VIEW_TYPE,
            { viewColumn: vscode.ViewColumn.Beside, preserveFocus: true },
          );
        }
      },
    ),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(
      COMMAND_OPEN_PLOTLY_SOURCE,
      (uri?: vscode.Uri) => {
        // Reopen the previewed figure as a plain text editor in the same tab.
        const fileUri = activeTabUri(uri);
        if (fileUri) {
          void reopenEditorInPlace(fileUri, "default");
        }
      },
    ),
  );

  // A document and the PDF its stage builds take each other's place,
  // like a Plotly figure and its preview, unless the other is open already,
  // in which case it's shown and both stay open. The other file opens in the
  // same group first, since closing the last tab first can close the group.
  const swapActiveTab = async (
    from: vscode.Uri,
    to: vscode.Uri,
    open: (column: vscode.ViewColumn) => Promise<unknown>,
  ): Promise<void> => {
    const active = vscode.window.tabGroups.activeTabGroup;
    const shown = [
      active,
      ...vscode.window.tabGroups.all.filter((group) => group !== active),
    ]
      .flatMap((group) => group.tabs)
      .find((tab) => tabResourceUri(tab)?.toString() === to.toString());
    if (shown) {
      await open(shown.group.viewColumn);
      return;
    }
    await open(vscode.ViewColumn.Active);
    const group = vscode.window.tabGroups.activeTabGroup;
    const previous = group.tabs.find(
      (tab) =>
        !tab.isActive && tabResourceUri(tab)?.toString() === from.toString(),
    );
    if (previous) {
      await vscode.window.tabGroups.close(previous);
    }
  };

  context.subscriptions.push(
    vscode.commands.registerCommand(
      COMMAND_SHOW_LATEX_PDF,
      async (uri?: vscode.Uri) => {
        const fileUri = activeTabUri(uri);
        const workspaceRoot = getWorkspaceRoot();
        if (!fileUri || !workspaceRoot) {
          return;
        }
        const docFile = path
          .relative(workspaceRoot, fileUri.fsPath)
          .replace(/\\/g, "/");
        const pdfFile = documentStagePdf(
          getDocumentStages(workspaceRoot, docFile),
          docFile,
        );
        if (!pdfFile) {
          void vscode.window.showInformationMessage(
            "No stage in the pipeline builds this document into a PDF.",
          );
          return;
        }
        const pdfUri = vscode.Uri.file(path.join(workspaceRoot, pdfFile));
        try {
          await vscode.workspace.fs.stat(pdfUri);
        } catch {
          void vscode.window.showInformationMessage(
            `${pdfFile} hasn't been built yet. Run the stage to build it first.`,
          );
          return;
        }
        await swapActiveTab(fileUri, pdfUri, (column) =>
          Promise.resolve(
            vscode.commands.executeCommand(
              "vscode.openWith",
              pdfUri,
              PDF_REVIEW_VIEW_TYPE,
              column,
            ),
          ),
        );
      },
    ),
  );

  // Go from a line of a document to where it is in the PDF, in the same group
  // of tabs, the one beside it, or where the PDF is showing
  const showInPdf = async (
    toSide: boolean,
    keepShown = false,
  ): Promise<void> => {
    const editor = vscode.window.activeTextEditor;
    const workspaceRoot = getWorkspaceRoot();
    if (!editor || !workspaceRoot) {
      return;
    }
    const texFile = path
      .relative(workspaceRoot, editor.document.uri.fsPath)
      .replace(/\\/g, "/");
    const line = editor.selection.active.line + 1;
    const column = toSide
      ? vscode.ViewColumn.Beside
      : editor.viewColumn ?? vscode.ViewColumn.Active;
    if (await pdfReview.reveal(texFile, line, column, keepShown)) {
      return;
    }
    // Not in an open PDF yet, so open the one its stage builds, or for a
    // file it inputs, the only one there is, in its own project if the root
    // doesn't declare it
    const stages = getDocumentStages(workspaceRoot, texFile);
    const projectDir = findUndeclaredProjectDir(
      texFile,
      (d) => fs.existsSync(path.join(workspaceRoot, d, "calkit.yaml")),
      currentSubprojectDirs,
    );
    const latexPdfs = Object.values(stages)
      .map((stage) => {
        const st = stage as {
          kind?: string;
          wdir?: string;
          target_path?: string;
        };
        return st?.kind === "latex" && st.target_path
          ? latexStagePdf(
              stages,
              path.posix.join(st.wdir ?? "", st.target_path),
            )
          : undefined;
      })
      .filter(
        (p): p is string =>
          p !== undefined &&
          (projectDir === undefined || p.startsWith(`${projectDir}/`)),
      );
    const pdfFile =
      documentStagePdf(stages, texFile) ??
      (latexPdfs.length === 1 ? latexPdfs[0] : undefined);
    const pdfUri = pdfFile
      ? vscode.Uri.file(path.join(workspaceRoot, pdfFile))
      : undefined;
    const built =
      pdfUri !== undefined &&
      (await vscode.workspace.fs.stat(pdfUri).then(
        () => true,
        () => false,
      ));
    if (!built) {
      void vscode.window.showInformationMessage(
        "No built PDF found for this document. Open its PDF first.",
      );
      return;
    }
    await vscode.commands.executeCommand(
      "vscode.openWith",
      pdfUri,
      PDF_REVIEW_VIEW_TYPE,
      column,
    );
    await pdfReview.reveal(texFile, line, column);
  };
  context.subscriptions.push(
    vscode.commands.registerCommand(COMMAND_SHOW_IN_PDF, () =>
      showInPdf(false),
    ),
    vscode.commands.registerCommand(COMMAND_SHOW_IN_PDF_TO_SIDE, () =>
      showInPdf(true),
    ),
    vscode.commands.registerCommand(COMMAND_PDF_GO_TO_SOURCE, () =>
      pdfReview.goToSource("here", true),
    ),
    vscode.commands.registerCommand(COMMAND_PDF_GO_TO_SOURCE_TO_SIDE, () =>
      pdfReview.goToSource("side", true),
    ),
    vscode.commands.registerCommand(COMMAND_TOGGLE_PDF_SOURCE, async () => {
      if (!pdfReview.goToSource("shown", false)) {
        await showInPdf(false, true);
      }
    }),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(
      COMMAND_SHOW_LATEX_SOURCE,
      async (uri?: vscode.Uri) => {
        const fileUri = activeTabUri(uri);
        const workspaceRoot = getWorkspaceRoot();
        if (!fileUri || !workspaceRoot) {
          return;
        }
        const pdfFile = path
          .relative(workspaceRoot, fileUri.fsPath)
          .replace(/\\/g, "/");
        const sourceFile = documentStageSource(
          getDocumentStages(workspaceRoot, pdfFile),
          pdfFile,
        );
        if (!sourceFile) {
          void vscode.window.showInformationMessage(
            "No stage in the pipeline builds this PDF.",
          );
          return;
        }
        const sourceUri = vscode.Uri.file(path.join(workspaceRoot, sourceFile));
        await swapActiveTab(fileUri, sourceUri, (column) =>
          Promise.resolve(
            vscode.window.showTextDocument(sourceUri, {
              viewColumn: column,
              preview: false,
            }),
          ),
        );
      },
    ),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(
      COMMAND_RUN_STAGE,
      (item?: import("./sidebar").SidebarItem) => {
        const workspaceRoot = getWorkspaceRoot();
        if (!workspaceRoot) {
          return;
        }
        const stageName = item?.nodeId;
        if (!stageName) {
          return;
        }
        runStageInTerminal(workspaceRoot, stageName);
      },
    ),
  );

  // Build a latex stage's document by itself, i.e., without DVC or its
  // upstream stages, with whatever their outputs are now. LaTeX Workshop
  // builds it when Calkit set it up to, so it stays the one builder on save
  // and of its viewer; otherwise this runs the stage's build in a terminal.
  context.subscriptions.push(
    vscode.commands.registerCommand(
      COMMAND_PREVIEW_LATEX,
      async (uri?: vscode.Uri) => {
        const fileUri = uri ?? vscode.window.activeTextEditor?.document.uri;
        const workspaceRoot = getWorkspaceRoot();
        if (!fileUri || !workspaceRoot) {
          return;
        }
        const texFile = path
          .relative(workspaceRoot, fileUri.fsPath)
          .replace(/\\/g, "/");
        const latexStage = findLatexStage(
          currentCalkitConfig?.pipeline?.stages ?? {},
          texFile,
        );
        if (!latexStage) {
          void vscode.window.showInformationMessage(
            "No latex stage in the pipeline builds this document.",
          );
          return;
        }
        // Both would write the same PDF
        if (runningStageNames.size > 0) {
          void vscode.window.showInformationMessage(
            "The pipeline is running; preview after it finishes.",
          );
          return;
        }
        const tools = vscode.workspace
          .getConfiguration("latex-workshop", fileUri)
          .get("latex.tools");
        // Saving with LaTeX Workshop's command doesn't start its own build
        // on save too
        if (isLatexWorkshopInstalled()) {
          await vscode.window.showTextDocument(fileUri);
          await vscode.commands.executeCommand(
            "latex-workshop.saveWithoutBuilding",
          );
          if (latexWorkshopBuildsWithCalkit(tools)) {
            await vscode.commands.executeCommand("latex-workshop.build");
            return;
          }
        } else {
          await vscode.workspace.save(fileUri);
        }
        const cmd = latexPreviewCommand(
          currentDvcYaml?.stages?.[latexStage.name]?.cmd,
          path.join(workspaceRoot, latexStage.wdir),
        );
        if (!cmd) {
          void vscode.window.showInformationMessage(
            `Stage '${latexStage.name}' isn't compiled yet; run it once first.`,
          );
          return;
        }
        const pdfFile = latexStagePdf(
          currentCalkitConfig?.pipeline?.stages ?? {},
          texFile,
        );
        if (pdfFile && isLatexWorkshopInstalled()) {
          ensurePdfRefreshWatcher(context, path.join(workspaceRoot, pdfFile));
        }
        const terminal = getOrCreateTerminal("calkit: preview", workspaceRoot);
        terminal.show(true);
        terminal.sendText(cmd);
      },
    ),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(
      COMMAND_RUN_MARKDOWN_STAGE,
      async (stageName?: string, projectDir?: string) => {
        const workspaceRoot = getWorkspaceRoot();
        if (!workspaceRoot || !stageName) {
          return;
        }
        // Run from a CodeLens in the document itself
        const active = vscode.window.activeTextEditor?.document.uri;
        if (active) {
          await saveIfOpen(active);
        }
        runStageInTerminal(workspaceRoot, stageName, projectDir);
      },
    ),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(
      COMMAND_RUN_STAGE_FOR_FILE,
      async (uri?: vscode.Uri) => {
        const fileUri = uri ?? vscode.window.activeTextEditor?.document.uri;
        if (!fileUri) {
          return;
        }
        const workspaceRoot = getWorkspaceRoot();
        if (!workspaceRoot) {
          return;
        }
        const stageName = await findStageForFile(workspaceRoot, fileUri);
        if (!stageName) {
          void vscode.window.showErrorMessage(
            `No pipeline stage found for '${path.basename(fileUri.fsPath)}'.`,
          );
          return;
        }
        await saveIfOpen(fileUri);
        // Run from a PDF, the document it's built from may have edits
        const relPath = path
          .relative(workspaceRoot, fileUri.fsPath)
          .replace(/\\/g, "/");
        const source = documentStageSource(
          getDocumentStages(workspaceRoot, relPath),
          relPath,
        );
        if (source) {
          await saveIfOpen(vscode.Uri.file(path.join(workspaceRoot, source)));
        }
        runStageInTerminal(workspaceRoot, stageName);
      },
    ),
  );

  // Add a stage that builds a LaTeX document and run it, with a TeX Live
  // environment if the project has none, which calkit xr creates
  context.subscriptions.push(
    vscode.commands.registerCommand(
      COMMAND_ADD_LATEX_STAGE,
      async (uri?: vscode.Uri) => {
        const fileUri = uri ?? vscode.window.activeTextEditor?.document.uri;
        const workspaceRoot = getWorkspaceRoot();
        if (!fileUri || !workspaceRoot) {
          return;
        }
        await saveIfOpen(fileUri);
        const projectDir = getNotebookProjectRoot(fileUri) ?? workspaceRoot;
        const relPath = path
          .relative(projectDir, fileUri.fsPath)
          .replace(/\\/g, "/");
        const prefix = path.relative(workspaceRoot, projectDir)
          ? `calkit -C ${shQuote(projectDir)}`
          : "calkit";
        const terminal = getOrCreateTerminal("calkit: run", workspaceRoot);
        terminal.show();
        terminal.sendText(`${prefix} xr ${shQuote(relPath)}`);
      },
    ),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(
      COMMAND_OPEN_STAGE_PDF,
      async (uri?: vscode.Uri) => {
        const fileUri = uri ?? vscode.window.activeTextEditor?.document.uri;
        if (!fileUri) {
          return;
        }
        const workspaceRoot = getWorkspaceRoot();
        if (!workspaceRoot) {
          return;
        }
        const stageName = await findStageForFile(workspaceRoot, fileUri);
        if (!stageName) {
          void vscode.window.showErrorMessage(
            `No pipeline stage found for '${path.basename(fileUri.fsPath)}'.`,
          );
          return;
        }
        const stage = currentCalkitConfig?.pipeline?.stages?.[stageName];
        const pdfRelPath = (Array.isArray(stage?.outputs) ? stage.outputs : [])
          .map((out) => (typeof out === "string" ? out : out.path))
          .find(
            (outPath) =>
              typeof outPath === "string" &&
              outPath.toLowerCase().endsWith(".pdf"),
          );
        if (!pdfRelPath) {
          void vscode.window.showErrorMessage(
            `Stage '${stageName}' has no PDF output to open.`,
          );
          return;
        }
        const pdfUri = vscode.Uri.file(path.join(workspaceRoot, pdfRelPath));
        try {
          await vscode.workspace.fs.stat(pdfUri);
        } catch {
          void vscode.window.showInformationMessage(
            `${pdfRelPath} hasn't been rendered yet. Run the stage to render the PDF first.`,
          );
          return;
        }
        await openPdfInLatexWorkshop(context, pdfUri);
      },
    ),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(
      COMMAND_DIFF_LATEX,
      async (uri?: vscode.Uri) => {
        const fileUri = uri ?? vscode.window.activeTextEditor?.document.uri;
        const workspaceRoot = getWorkspaceRoot();
        if (!fileUri || !workspaceRoot) {
          return;
        }
        // Run calkit with a cancellable progress notification, reporting a
        // failure with a way to see the output
        const runCalkit = (args: string[], title: string) => {
          log(`Running: calkit ${args.join(" ")}`);
          return vscode.window.withProgress(
            {
              location: vscode.ProgressLocation.Notification,
              title,
              cancellable: true,
            },
            async (_progress, token) => {
              const abort = new AbortController();
              token.onCancellationRequested(() => abort.abort());
              try {
                const { stdout, stderr } = await execFileAsync("calkit", args, {
                  cwd: workspaceRoot,
                  maxBuffer: 16 * 1024 * 1024,
                  signal: abort.signal,
                });
                log([stdout, stderr].filter(Boolean).join("\n").trim());
                return true;
              } catch (error: unknown) {
                if (abort.signal.aborted) {
                  return false;
                }
                const err = error as {
                  stdout?: string;
                  stderr?: string;
                  message?: string;
                };
                log([err.stdout, err.stderr].filter(Boolean).join("\n").trim());
                const errMsg = (err.stderr || err.message || String(error))
                  .trim()
                  .split("\n")
                  .pop();
                void vscode.window
                  .showErrorMessage(
                    `LaTeX diff failed: ${errMsg}`,
                    "View Output",
                  )
                  .then((choice) => {
                    if (choice === "View Output") {
                      outputChannel.show(true);
                    }
                  });
                return false;
              }
            },
          );
        };
        const openPdf = async (relPath: string) => {
          const pdfUri = vscode.Uri.file(path.join(workspaceRoot, relPath));
          if (isLatexWorkshopInstalled()) {
            await openPdfInLatexWorkshop(context, pdfUri);
          } else {
            await openInApp(pdfUri);
          }
        };
        let texFile = path
          .relative(workspaceRoot, fileUri.fsPath)
          .replace(/\\/g, "/");
        const stages = currentCalkitConfig?.pipeline?.stages ?? {};
        // A PDF a latex stage builds is diffed as the document it's built
        // from
        if (texFile.toLowerCase().endsWith(".pdf")) {
          const source = latexStageSource(stages, texFile);
          if (!source) {
            void vscode.window.showInformationMessage(
              "No LaTeX stage in the pipeline builds this PDF.",
            );
            return;
          }
          texFile = source;
        }
        // The newer side is the working tree, so unsaved edits belong in it
        await vscode.workspace.textDocuments
          .find((d) => d.uri.fsPath === fileUri.fsPath && d.isDirty)
          ?.save();
        // Offer the default branch, then branches and tags, then commits
        // that touched the document, and accept any typed revision
        const defaultItem: vscode.QuickPickItem = {
          label: "$(git-merge) Default branch",
          description: "merge base with this branch",
        };
        // The pipeline's own diffs of this document come first, marked with
        // whether they're current
        const pipelineItems = new Map<
          vscode.QuickPickItem,
          PipelineLatexDiff
        >();
        for (const diff of pipelineLatexDiffs(stages)) {
          if (diff.document !== texFile) {
            continue;
          }
          let built = true;
          try {
            await vscode.workspace.fs.stat(
              vscode.Uri.file(path.join(workspaceRoot, diff.path)),
            );
          } catch {
            built = false;
          }
          const status = !built
            ? "not built"
            : staleStageNames.has(diff.stage)
            ? "stale"
            : "up to date";
          pipelineItems.set(
            {
              label: `$(diff) ${diff.fromRef} against ${
                diff.toRef ?? "the working tree"
              }`,
              description: `pipeline, ${status}`,
              detail: status === "up to date" ? undefined : "Builds it first",
            },
            diff,
          );
        }
        const items: vscode.QuickPickItem[] = [];
        if (pipelineItems.size) {
          items.push(
            {
              label: "Kept by the pipeline",
              kind: vscode.QuickPickItemKind.Separator,
            },
            ...pipelineItems.keys(),
            {
              label: "Compare against",
              kind: vscode.QuickPickItemKind.Separator,
            },
          );
        }
        items.push(defaultItem);
        try {
          const { stdout } = await execFileAsync(
            "git",
            [
              "for-each-ref",
              "--sort=-committerdate",
              "--count=30",
              "--format=%(refname:short)|%(objecttype)|%(subject)",
              "refs/heads",
              "refs/tags",
              "refs/remotes",
            ],
            { cwd: workspaceRoot },
          );
          for (const line of stdout.split("\n").filter(Boolean)) {
            const [ref, type, ...subject] = line.split("|");
            if (ref.endsWith("/HEAD")) {
              continue;
            }
            items.push({
              label: `$(${type === "tag" ? "tag" : "git-branch"}) ${ref}`,
              description: subject.join("|"),
            });
          }
        } catch {
          // Not a Git repo; the CLI will say so
        }
        for (const commit of await getGitHistory(workspaceRoot, texFile)) {
          items.push({
            label: `$(git-commit) ${commit.shortHash}`,
            description: commit.subject,
            detail: `${commit.author}, ${commit.date}`,
          });
        }
        const picker = vscode.window.createQuickPick();
        picker.title = `Diff ${path.basename(texFile)} against...`;
        picker.placeholder = "Select or type a Git revision";
        picker.items = items;
        picker.onDidChangeValue((value) => {
          const typed = value.trim();
          picker.items =
            typed && !items.some((i) => i.label.endsWith(` ${typed}`))
              ? [{ label: typed, description: "revision" }, ...items]
              : items;
        });
        const picked = await new Promise<vscode.QuickPickItem | undefined>(
          (resolve) => {
            picker.onDidAccept(() => resolve(picker.selectedItems[0]));
            picker.onDidHide(() => resolve(undefined));
            picker.show();
          },
        );
        picker.dispose();
        if (!picked) {
          return;
        }
        const pipelineDiff = pipelineItems.get(picked);
        if (pipelineDiff) {
          // What's there opens straight away; a stale one is rebuilt after,
          // and the viewer reloads it when the new one lands
          const status = picked.description ?? "";
          if (!status.endsWith("not built")) {
            await openPdf(pipelineDiff.path);
          }
          if (!status.endsWith("up to date")) {
            const ok = await runCalkit(
              ["run", pipelineDiff.stage],
              `Building ${pipelineDiff.stage}...`,
            );
            ensureRunStatusPolling(context);
            if (ok && status.endsWith("not built")) {
              await openPdf(pipelineDiff.path);
            }
          }
          return;
        }
        const fromRef =
          picked === defaultItem
            ? undefined
            : picked.label.replace(/^\$\([^)]*\)\s*/, "");
        const outPath = latexWorkingDiffPath(texFile, fromRef);
        const args = [
          "latex",
          "diff",
          texFile,
          ...(fromRef ? ["--from", fromRef] : []),
          "-o",
          outPath,
        ];
        // A previous comparison against the same revision opens straight
        // away while it's brought up to date
        let existed = true;
        try {
          await vscode.workspace.fs.stat(
            vscode.Uri.file(path.join(workspaceRoot, outPath)),
          );
          await openPdf(outPath);
        } catch {
          existed = false;
        }
        const ok = await runCalkit(
          args,
          `${existed ? "Updating the diff" : "Diffing"} ${path.basename(
            texFile,
          )} against ${fromRef ?? "the default branch"}...`,
        );
        if (ok && !existed) {
          await openPdf(outPath);
        }
      },
    ),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(
      COMMAND_GO_TO_FIGURE_SOURCE,
      async (figureArg?: string | vscode.Uri) => {
        const workspaceRoot = getWorkspaceRoot();
        if (!workspaceRoot) {
          return;
        }
        // The CodeLens passes the figure path as a string. The editor context
        // menu and command palette pass the document Uri (or nothing), so in
        // those cases resolve the image reference on the cursor's line instead
        // (Markdown ![](...) or LaTeX \includegraphics{...}); the resulting
        // path may be extension-less for LaTeX.
        let relPath: string | undefined;
        if (typeof figureArg === "string") {
          relPath = figureArg;
        } else {
          const editor = vscode.window.activeTextEditor;
          if (editor) {
            const lineText = editor.document.lineAt(
              editor.selection.active.line,
            ).text;
            const target =
              /!\[[^\]]*\]\(\s*<?([^)\s>]+)>?/.exec(lineText)?.[1] ??
              /\\includegraphics\*?\s*(?:\[[^\]]*\])?\s*\{([^}]+)\}/
                .exec(lineText)?.[1]
                ?.trim();
            relPath = target
              ? resolveImageRefToRepoRelative(
                  editor.document.uri.fsPath,
                  target,
                  workspaceRoot,
                )
              : undefined;
          }
        }
        if (!relPath) {
          void vscode.window.showErrorMessage(
            "No figure reference found to go to source for.",
          );
          return;
        }
        const outputToStage = await buildOutputToStageMap(workspaceRoot);
        const stageName = resolveFigureRefStage(relPath, outputToStage);
        if (!stageName) {
          void vscode.window.showErrorMessage(
            `No pipeline stage produces '${path.basename(relPath)}'.`,
          );
          return;
        }
        await revealStageInSidebar(stageName, false);
        await openStageSourceFile(workspaceRoot, stageName);
      },
    ),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(COMMAND_RUN_PIPELINE, () => {
      const workspaceRoot = getWorkspaceRoot();
      if (workspaceRoot) {
        // Through the runner Run and Save uses, so neither interrupts the
        // other in the terminal they share
        void runPipeline(workspaceRoot);
      }
    }),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(COMMAND_SAVE, async () => {
      const workspaceRoot = getWorkspaceRoot();
      if (!workspaceRoot) {
        return;
      }
      const message = await vscode.window.showInputBox({
        title: "Calkit: Save",
        prompt: "Commit message for saving your work",
        placeHolder: "e.g. Update analysis figures",
        value: await suggestCommitMessage(workspaceRoot),
        ignoreFocusOut: true,
      });
      // Cancelled (Escape) returns undefined; an empty message is not allowed.
      if (message === undefined) {
        return;
      }
      const trimmed = message.trim();
      if (!trimmed) {
        void vscode.window.showErrorMessage(
          "A commit message is required to save.",
        );
        return;
      }
      const terminal = getOrCreateTerminal("calkit: save", workspaceRoot);
      terminal.show();
      terminal.sendText(`calkit save -a -m ${shQuote(trimmed)}`);
    }),
  );

  // Reveal a pipeline stage in the sidebar's Pipeline section, expanded. Invoked
  // by clicking a stage property under a figure/notebook, or its context menu.
  context.subscriptions.push(
    vscode.commands.registerCommand(
      COMMAND_VIEW_STAGE,
      async (item?: import("./sidebar").SidebarItem) => {
        const stageName = item?.nodeId;
        if (!stageName) {
          return;
        }
        await revealStageInSidebar(stageName);
      },
    ),
  );

  // Open a file in the app this machine opens its kind with, e.g., slides
  // in PowerPoint, from a menu, the sidebar, or the active editor
  void vscode.commands.executeCommand(
    "setContext",
    "calkit-vscode.appFileExtensions",
    APP_FILE_EXTENSIONS.flatMap((ext) => [ext, ext.toUpperCase()]),
  );
  context.subscriptions.push(
    vscode.commands.registerCommand(
      COMMAND_OPEN_IN_APP,
      async (from?: vscode.Uri | import("./sidebar").SidebarItem) => {
        // A file in the sidebar opens in an editor when clicked
        const uri =
          from && "nodeKind" in from
            ? (from.command?.arguments?.[0] as vscode.Uri | undefined)
            : activeTabUri(from);
        if (!uri) {
          void vscode.window.showErrorMessage("No file selected");
          return;
        }
        await openInApp(uri);
      },
    ),
  );
  // Reveal an environment in the sidebar's Environments section, expanded.
  context.subscriptions.push(
    vscode.commands.registerCommand(
      COMMAND_VIEW_ENVIRONMENT,
      async (item?: import("./sidebar").SidebarItem) => {
        const envName = item?.nodeId;
        if (!envName) {
          return;
        }
        const envItem = sidebarProvider?.findEnvItem(envName);
        if (envItem && sidebarTreeView) {
          await sidebarTreeView.reveal(envItem, {
            select: true,
            focus: true,
            expand: true,
          });
        }
      },
    ),
  );

  // Hide a sidebar section (right-click a section header). Persists in the
  // per-project calkit.sidebar.hiddenSections workspace setting.
  context.subscriptions.push(
    vscode.commands.registerCommand(
      COMMAND_HIDE_SECTION,
      async (item?: import("./sidebar").SidebarItem) => {
        const sectionId = item?.nodeKind?.replace(/^section-/, "");
        if (!sectionId) {
          return;
        }
        const hidden = getHiddenSections();
        hidden.add(sectionId);
        await vscode.workspace
          .getConfiguration("calkit")
          .update(
            "sidebar.hiddenSections",
            [...hidden],
            vscode.ConfigurationTarget.Workspace,
          );
      },
    ),
  );

  // Choose which sidebar sections are visible.
  context.subscriptions.push(
    vscode.commands.registerCommand(COMMAND_MANAGE_SECTIONS, async () => {
      const hidden = getHiddenSections();
      const picks = await vscode.window.showQuickPick(
        SIDEBAR_SECTIONS.map((s) => ({
          label: s.label,
          id: s.id,
          picked: !hidden.has(s.id),
        })),
        {
          canPickMany: true,
          title: "Calkit: visible sidebar sections",
          placeHolder: "Checked sections are shown",
        },
      );
      if (picks === undefined) {
        return; // cancelled
      }
      const visible = new Set(picks.map((p) => p.id));
      const nextHidden = SIDEBAR_SECTIONS.filter((s) => !visible.has(s.id)).map(
        (s) => s.id,
      );
      await vscode.workspace
        .getConfiguration("calkit")
        .update(
          "sidebar.hiddenSections",
          nextHidden,
          vscode.ConfigurationTarget.Workspace,
        );
    }),
  );

  // Add a project question (writes to calkit.yaml via the CLI).
  context.subscriptions.push(
    vscode.commands.registerCommand(COMMAND_ADD_QUESTION, async () => {
      const workspaceRoot = getWorkspaceRoot();
      if (!workspaceRoot) {
        return;
      }
      const question = await vscode.window.showInputBox({
        title: "Calkit: Add Question",
        prompt: "A question this project aims to answer",
        placeHolder: "e.g. Does wind farm control increase AEP?",
        ignoreFocusOut: true,
      });
      if (question === undefined || !question.trim()) {
        return;
      }
      try {
        await execFileAsync("calkit", ["new", "question", question.trim()], {
          cwd: workspaceRoot,
        });
      } catch (error) {
        const err = error as { stderr?: string; message?: string };
        void vscode.window.showErrorMessage(
          `Could not add question: ${(err.stderr || err.message || "").trim()}`,
        );
        return;
      }
      void refreshPipelineOutputContext(context);
    }),
  );

  // Remove a project question by its 1-based index (its nodeId), which counts
  // subprojects' questions too, so it's removed by its index where declared.
  context.subscriptions.push(
    vscode.commands.registerCommand(
      COMMAND_DELETE_QUESTION,
      async (item?: import("./sidebar").SidebarItem) => {
        const workspaceRoot = getWorkspaceRoot();
        const origin = currentQuestionOrigins[Number(item?.nodeId) - 1];
        if (!workspaceRoot || !origin) {
          return;
        }
        try {
          await execFileAsync(
            "calkit",
            ["rm", "question", String(origin.index)],
            { cwd: path.join(workspaceRoot, origin.dir) },
          );
        } catch (error) {
          const err = error as { stderr?: string; message?: string };
          void vscode.window.showErrorMessage(
            `Could not remove question: ${(
              err.stderr ||
              err.message ||
              ""
            ).trim()}`,
          );
          return;
        }
        void refreshPipelineOutputContext(context);
      },
    ),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(COMMAND_SHOW_DAG, () => {
      const workspaceRoot = getWorkspaceRoot();
      if (!workspaceRoot) {
        return;
      }
      showDagPanel(context, workspaceRoot);
    }),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(COMMAND_SHOW_CONNECTIONS, () => {
      const workspaceRoot = getWorkspaceRoot();
      if (!workspaceRoot) {
        return;
      }
      const openAt = async (relPath: string, line?: number): Promise<void> => {
        const uri = vscode.Uri.file(path.join(workspaceRoot, relPath));
        await vscode.commands.executeCommand(
          "vscode.open",
          uri,
          line === undefined
            ? undefined
            : { selection: new vscode.Range(line - 1, 0, line - 1, 0) },
        );
      };
      openConnectionsView(
        context,
        getNonce(),
        async () => {
          const { stdout } = await execFileAsync(
            "calkit",
            ["describe", "connections", "--json"],
            {
              cwd: workspaceRoot,
              timeout: 60_000,
              maxBuffer: 32 * 1024 * 1024,
            },
          );
          return JSON.parse(stdout) as ConnectionGraph;
        },
        async (node, graph) => {
          // Numbers to look over are listed, each opening where it's typed
          if (node.kind === "typed-numbers") {
            const picked = await vscode.window.showQuickPick(
              getTypedNumbers(graph, node.id).map((n) => ({
                label: n.label,
                description: `${n.path}:${n.line}`,
                detail: n.context,
                node: n,
              })),
              { placeHolder: "Typed numbers", matchOnDetail: true },
            );
            if (picked?.node.path) {
              await openAt(picked.node.path, picked.node.line);
            }
            return;
          }
          if (!node.path) {
            return;
          }
          // A typed number opens where it's typed, and anything else with
          // no origin gets one defined
          if (node.missing && node.line === undefined) {
            await vscode.commands.executeCommand(
              COMMAND_DEFINE_PROVENANCE,
              vscode.Uri.file(path.join(workspaceRoot, node.path)),
            );
            return;
          }
          await openAt(node.path, node.line);
        },
        async (graph) => {
          const kind = await vscode.window.showQuickPick(
            [
              {
                id: "figure",
                label: "$(graph-line) Figure",
                description: "New script that plots data",
              },
              {
                id: "document",
                label: "$(file-text) Document",
                description: "New LaTeX document, optionally from template",
              },
              {
                id: "result",
                label: "$(symbol-number) Result",
                description: "New script that calculates values",
              },
              {
                id: "stage",
                label: "$(code) Stage",
                description: "Script, notebook, or command",
              },
              { id: "environment", label: "$(package) Environment" },
              {
                id: "question",
                label: "$(question) Question",
                description: "What project is meant to answer",
              },
              {
                id: "overleaf",
                label: "$(cloud) Overleaf project",
                description: "New from document here, or existing",
              },
            ],
            { placeHolder: "Add to project" },
          );
          if (kind?.id === "stage") {
            await vscode.commands.executeCommand(COMMAND_NEW_STAGE);
          } else if (kind?.id === "question") {
            await vscode.commands.executeCommand("calkit-vscode.addQuestion");
          } else if (kind?.id === "environment") {
            await vscode.commands.executeCommand(COMMAND_CREATE_ENV);
          } else if (kind?.id === "overleaf") {
            await vscode.commands.executeCommand("calkit-vscode.addOverleaf");
          }
          if (kind?.id === "document") {
            // A document is a LaTeX file in a folder of its own, built by
            // a stage in an environment, and listed as a publication if
            // it's said what kind it is
            const flowTitle = "New document";
            const run = (args: string[]) =>
              execFileAsync("calkit", args, {
                cwd: workspaceRoot,
                timeout: 120_000,
              });
            const title = await vscode.window.showInputBox({
              title: flowTitle,
              prompt: "Title",
              ignoreFocusOut: true,
            });
            if (!title?.trim()) {
              return;
            }
            const folder = await vscode.window.showInputBox({
              title: flowTitle,
              prompt: "Folder in project to put it in",
              value: fs.existsSync(path.join(workspaceRoot, "paper"))
                ? getSlug(title)
                : "paper",
              ignoreFocusOut: true,
              validateInput: (value) =>
                /^[\w.-]+(\/[\w.-]+)*$/.test(value.trim()) &&
                !value.split("/").includes("..")
                  ? fs.existsSync(path.join(workspaceRoot, value.trim()))
                    ? "Folder already exists"
                    : undefined
                  : "Name a folder in the project",
            });
            if (!folder) {
              return;
            }
            const NOT_PUBLICATION = "Not a publication yet";
            const pubKind = await vscode.window.showQuickPick(
              [
                NOT_PUBLICATION,
                "journal-article",
                "conference-paper",
                "report",
                "thesis",
                "phd-thesis",
                "proposal",
                "book",
                "blog",
              ],
              {
                title: flowTitle,
                placeHolder: "Select kind to list it as publication",
                ignoreFocusOut: true,
              },
            );
            if (!pubKind) {
              return;
            }
            // Templates come with listing it, since that's what makes one
            const BLANK = "Blank";
            let template = BLANK;
            if (pubKind !== NOT_PUBLICATION) {
              let templates: { name: string; title: string }[] = [];
              try {
                const { stdout } = await run(["list", "templates", "--json"]);
                templates = JSON.parse(stdout).latex ?? [];
              } catch {
                // Only a blank one, then
              }
              const picked = await vscode.window.showQuickPick(
                [
                  { label: BLANK, name: BLANK },
                  ...templates.map((t) => ({
                    label: t.title,
                    description: t.name,
                    name: t.name,
                  })),
                ],
                {
                  title: flowTitle,
                  placeHolder: "Select template",
                  ignoreFocusOut: true,
                },
              );
              if (!picked) {
                return;
              }
              template = picked.name;
            }
            const NEW_ENV = "New TeX Live environment";
            const allEnvs = currentCalkitConfig?.environments ?? {};
            const latexEnvs = Object.entries(allEnvs)
              .filter(
                ([, env]) =>
                  env?.kind === "texlive" ||
                  (env?.kind === "docker" &&
                    /texlive|calkit\/latex/.test(
                      String((env as { image?: string }).image ?? ""),
                    )),
              )
              .map(([name]) => name);
            const envPick =
              latexEnvs.length === 0
                ? NEW_ENV
                : await vscode.window.showQuickPick([...latexEnvs, NEW_ENV], {
                    title: flowTitle,
                    placeHolder: "Select environment to build it in",
                    ignoreFocusOut: true,
                  });
            if (!envPick) {
              return;
            }
            const dir = folder.trim();
            const stageName = `build-${getSlug(dir)}`;
            let texPath = `${dir}/main.tex`;
            try {
              await vscode.window.withProgress(
                {
                  location: vscode.ProgressLocation.Notification,
                  title: `Adding document in ${dir}`,
                },
                async () => {
                  let envName = envPick;
                  if (envPick === NEW_ENV) {
                    envName = "tex" in allEnvs ? `tex-${getSlug(dir)}` : "tex";
                    await run([
                      "new",
                      "texlive-env",
                      "--name",
                      envName,
                      "--no-check",
                      "--no-commit",
                    ]);
                  }
                  if (template === BLANK) {
                    fs.mkdirSync(path.join(workspaceRoot, dir), {
                      recursive: true,
                    });
                    fs.writeFileSync(
                      path.join(workspaceRoot, texPath),
                      getBlankLatexDocument(title.trim()),
                    );
                  }
                  if (pubKind !== NOT_PUBLICATION) {
                    // Listed by its PDF, which a template names itself
                    await run([
                      "new",
                      "publication",
                      template === BLANK ? `${dir}/main.pdf` : dir,
                      "--title",
                      title.trim(),
                      "--kind",
                      pubKind,
                      "--stage",
                      stageName,
                      ...(template === BLANK ? [] : ["--template", template]),
                      "--no-commit",
                    ]);
                    const listed = YAML.parse(
                      fs.readFileSync(
                        path.join(workspaceRoot, "calkit.yaml"),
                        "utf8",
                      ),
                    )?.publications as { path?: string }[] | undefined;
                    const pdfPath = listed
                      ?.map((p) => p.path ?? "")
                      .find((p) => p.startsWith(`${dir}/`));
                    texPath = pdfPath
                      ? pdfPath.replace(/\.pdf$/, ".tex")
                      : texPath;
                  }
                  await run([
                    "new",
                    "latex-stage",
                    "--name",
                    stageName,
                    "--environment",
                    envName,
                    "--target",
                    texPath,
                    "--no-check",
                    "--no-commit",
                  ]);
                },
              );
            } catch (error) {
              void vscode.window.showErrorMessage(
                `Couldn't add document: ${
                  (error as { stderr?: string }).stderr?.trim() ||
                  (error instanceof Error ? error.message : String(error))
                }`,
              );
              return;
            }
            await openAt(texPath);
            return;
          }
          if (kind?.id !== "figure" && kind?.id !== "result") {
            return;
          }
          // A figure or result is a script in an environment, started
          // from the data it uses, as the hub's figure editor makes one
          const isFigure = kind.id === "figure";
          const what = isFigure ? "figure" : "result";
          const flowTitle = `New ${what}`;
          const title = await vscode.window.showInputBox({
            title: flowTitle,
            prompt: isFigure ? "What figure shows" : "What it calculates",
            ignoreFocusOut: true,
          });
          if (!title?.trim()) {
            return;
          }
          const slug = getSlug(title);
          const verb = isFigure ? "plot" : "calculate";
          const stageName = `${verb}-${slug}`;
          const outputPath = isFigure
            ? `figures/${slug}.png`
            : `results/${slug}.json`;
          const scriptPath = `scripts/${verb}_${slug.replace(/-/g, "_")}.py`;
          const scriptFsPath = path.join(workspaceRoot, scriptPath);
          if (
            fs.existsSync(scriptFsPath) ||
            graph.nodes.some((n) => n.stage === stageName)
          ) {
            void vscode.window.showErrorMessage(
              `${scriptPath} or stage ${stageName} already exists`,
            );
            return;
          }
          const dataPaths = getDataPaths(graph);
          const inputs =
            dataPaths.length === 0
              ? []
              : await vscode.window.showQuickPick(dataPaths, {
                  title: flowTitle,
                  placeHolder: `Select data to ${verb} from`,
                  canPickMany: true,
                  ignoreFocusOut: true,
                });
          if (inputs === undefined) {
            return;
          }
          const NEW_ENV = isFigure
            ? "New uv environment with matplotlib and pandas"
            : "New uv environment with pandas";
          // In the order the hub's figure editor prefers them
          const pythonKinds = ["uv", "uv-venv", "pixi", "conda", "venv"];
          const pythonEnvs = Object.entries(
            currentCalkitConfig?.environments ?? {},
          )
            .filter(([, env]) => pythonKinds.includes(String(env?.kind)))
            .sort(
              ([, a], [, b]) =>
                pythonKinds.indexOf(String(a?.kind)) -
                pythonKinds.indexOf(String(b?.kind)),
            )
            .map(([name]) => name);
          const envPick =
            pythonEnvs.length === 0
              ? NEW_ENV
              : await vscode.window.showQuickPick([...pythonEnvs, NEW_ENV], {
                  title: flowTitle,
                  placeHolder: "Select environment to run script in",
                  ignoreFocusOut: true,
                });
          if (envPick === undefined) {
            return;
          }
          const run = (args: string[]) =>
            execFileAsync("calkit", args, {
              cwd: workspaceRoot,
              timeout: 120_000,
            });
          try {
            await vscode.window.withProgress(
              {
                location: vscode.ProgressLocation.Notification,
                title: `Adding ${what} ${outputPath}`,
              },
              async () => {
                let envName = envPick;
                if (envPick === NEW_ENV) {
                  const taken = Object.keys(
                    currentCalkitConfig?.environments ?? {},
                  );
                  envName = taken.includes("py") ? `py-${slug}` : "py";
                  await run([
                    "new",
                    "uv-venv",
                    "--name",
                    envName,
                    "--path",
                    `.calkit/envs/${envName}/requirements.txt`,
                    "--no-check",
                    "--no-commit",
                    ...(isFigure ? ["matplotlib"] : []),
                    "pandas",
                  ]);
                }
                fs.mkdirSync(path.dirname(scriptFsPath), { recursive: true });
                fs.writeFileSync(
                  scriptFsPath,
                  isFigure
                    ? getFigureScript(inputs, outputPath)
                    : getResultScript(inputs, outputPath),
                );
                await run([
                  "new",
                  "python-script-stage",
                  "--name",
                  stageName,
                  "--script-path",
                  scriptPath,
                  "--environment",
                  envName,
                  ...inputs.flatMap((input) => ["--input", input]),
                  // Values are small text, so they're kept with the code
                  isFigure ? "--output" : "--out-git",
                  outputPath,
                  "--no-check",
                  "--no-commit",
                ]);
              },
            );
          } catch (error) {
            void vscode.window.showErrorMessage(
              `Couldn't add ${what}: ${
                (error as { stderr?: string }).stderr?.trim() ||
                (error instanceof Error ? error.message : String(error))
              }`,
            );
            return;
          }
          await openAt(scriptPath);
        },
        async (source, target) => {
          // Show what was dragged in the document it was dropped on, and
          // go there, with what was added selected
          if (!target.path || !source.path) {
            return;
          }
          let shown = { ...source };
          // A file of values is cited one value at a time
          if (!source.key && /\.(json|ya?ml)$/i.test(source.path)) {
            let names: string[] = [];
            try {
              const data = YAML.parse(
                fs.readFileSync(path.join(workspaceRoot, source.path), "utf8"),
              );
              names = Object.keys(data ?? {});
            } catch {
              // Not made yet, so its values can't be listed
            }
            const key =
              names.length > 0
                ? await vscode.window.showQuickPick(names, {
                    title: `Show value from ${source.label}`,
                    placeHolder: "Select value",
                  })
                : await vscode.window.showInputBox({
                    title: `Show value from ${source.label}`,
                    prompt: "Name of value in file",
                  });
            if (!key) {
              return;
            }
            shown = { ...source, key };
          }
          const snippet = getCkSnippet(shown);
          if (!snippet) {
            void vscode.window.showInformationMessage(
              `Can't show ${source.label} in LaTeX document`,
            );
            return;
          }
          const uri = vscode.Uri.file(path.join(workspaceRoot, target.path));
          const doc = await vscode.workspace.openTextDocument(uri);
          // Where the cursor is, if the document's open, or else its end
          const open = vscode.window.visibleTextEditors.find(
            (e) => e.document.uri.toString() === uri.toString(),
          );
          const result = insertIntoDocument(
            doc.getText(),
            snippet,
            open?.selection.active.line,
          );
          const edit = new vscode.WorkspaceEdit();
          edit.replace(
            uri,
            new vscode.Range(
              doc.positionAt(0),
              doc.positionAt(doc.getText().length),
            ),
            result.text,
          );
          // Saved so it shows here as connected, unless that would save
          // other edits nobody asked to
          const hadEdits = doc.isDirty;
          await vscode.workspace.applyEdit(edit);
          if (hadEdits) {
            void vscode.window.showInformationMessage(
              `Save ${path.basename(target.path)} to show connection`,
            );
          } else {
            await doc.save();
          }
          const selection = new vscode.Range(
            result.startLine,
            0,
            result.endLine,
            doc.lineAt(result.endLine).text.length,
          );
          const editor = await vscode.window.showTextDocument(doc, {
            viewColumn: open?.viewColumn ?? vscode.ViewColumn.Beside,
            selection,
          });
          editor.revealRange(
            selection,
            vscode.TextEditorRevealType.InCenterIfOutsideViewport,
          );
        },
        workspaceRoot,
      );
    }),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(COMMAND_NEW_STAGE, async () => {
      const workspaceRoot = getWorkspaceRoot();
      if (!workspaceRoot) {
        return;
      }
      await showStageEditor(context, workspaceRoot, undefined);
    }),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(
      COMMAND_EDIT_STAGE,
      async (item?: import("./sidebar").SidebarItem) => {
        const stageName = item?.nodeId;
        if (!stageName) {
          return;
        }
        const workspaceRoot = getWorkspaceRoot();
        if (!workspaceRoot) {
          return;
        }
        // A subproject's stage is edited in its own calkit.yaml, where its
        // paths and environment are named from there
        const project = projectForName(workspaceRoot, stageName);
        const stage = (await readCalkitConfig(project.projectDir))?.pipeline
          ?.stages?.[project.name];
        await showStageEditor(
          context,
          project.projectDir,
          undefined,
          undefined,
          project.name,
          stage,
        );
      },
    ),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(
      COMMAND_DEFINE_PROVENANCE,
      async (uri?: vscode.Uri) => {
        const fileUri = uri ?? vscode.window.activeTextEditor?.document.uri;
        if (!fileUri) {
          return;
        }
        const workspaceRoot = getWorkspaceRoot();
        if (!workspaceRoot) {
          return;
        }
        // Recorded where the file is declared, or else in the calkit.yaml
        // of the subproject it's in
        const { projectDir } = projectForArtifact(
          workspaceRoot,
          path.relative(workspaceRoot, fileUri.fsPath).replace(/\\/g, "/"),
        );
        await defineProvenance(context, projectDir, fileUri);
      },
    ),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(
      COMMAND_DEFINE_ARTIFACT_STAGE,
      async (item?: import("./sidebar").SidebarItem) => {
        const workspaceRoot = getWorkspaceRoot();
        if (!workspaceRoot) {
          return;
        }
        const artifactPath = item?.nodeId;
        if (!artifactPath) {
          return;
        }
        const artifactKind =
          item?.nodeKind === "dataset" ? "dataset" : "figure";
        const project = projectForArtifact(workspaceRoot, artifactPath);
        await showStageEditor(
          context,
          project.projectDir,
          project.path,
          undefined,
          undefined,
          undefined,
          artifactKind,
        );
      },
    ),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(
      COMMAND_DEFINE_ARTIFACT_IMPORT,
      async (item?: import("./sidebar").SidebarItem) => {
        const workspaceRoot = getWorkspaceRoot();
        if (!workspaceRoot) {
          return;
        }
        const artifactPath = item?.nodeId;
        if (!artifactPath) {
          return;
        }
        const artifactKind =
          item?.nodeKind === "dataset" ? "dataset" : "figure";
        const url = await vscode.window.showInputBox({
          prompt: `URL this ${artifactKind} was imported from`,
          placeHolder: "https://...",
        });
        if (!url) {
          return;
        }
        const project = projectForArtifact(workspaceRoot, artifactPath);
        try {
          await execFileAsync(
            "calkit",
            ["update", artifactKind, project.path, "--imported-from-url", url],
            { cwd: project.projectDir },
          );
          void refreshPipelineOutputContext(context);
        } catch (error: unknown) {
          const err = error as { stderr?: string; message?: string };
          void vscode.window.showErrorMessage(
            (err.stderr ?? err.message ?? String(error)).trim(),
          );
        }
      },
    ),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(
      COMMAND_DEFINE_ARTIFACT_CREATED,
      async (item?: import("./sidebar").SidebarItem) => {
        const workspaceRoot = getWorkspaceRoot();
        if (!workspaceRoot || !item?.nodeId) {
          return;
        }
        const project = projectForArtifact(workspaceRoot, item.nodeId);
        const marked = await markCreatedByMe(
          project.projectDir,
          item.nodeKind === "dataset" ? "dataset" : "figure",
          project.path,
        );
        if (marked) {
          void refreshPipelineOutputContext(context);
        }
      },
    ),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(
      COMMAND_RUN_ARTIFACT_STAGE,
      (item?: import("./sidebar").SidebarItem) => {
        const workspaceRoot = getWorkspaceRoot();
        if (!workspaceRoot || !item?.nodeId) {
          return;
        }
        const artifactPath = item.nodeId;
        const allEntries = [
          ...(currentCalkitConfig?.figures ?? []),
          ...(currentCalkitConfig?.datasets ?? []),
        ];
        const entry = allEntries.find((e) => e.path === artifactPath);
        const stageName =
          typeof entry?.stage === "string" ? entry.stage : undefined;
        if (!stageName) {
          void vscode.window.showErrorMessage(
            `No pipeline stage found for '${artifactPath}'.`,
          );
          return;
        }
        const terminal = getOrCreateTerminal("calkit: run", workspaceRoot);
        terminal.show(true);
        terminal.sendText(`calkit run ${shQuote(stageName)}`);
      },
    ),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(COMMAND_RUN_NOTEBOOK_STAGE, async () => {
      const workspaceRoot = getNotebookProjectRoot();
      if (!workspaceRoot) {
        return;
      }
      const notebookUri = vscode.window.activeNotebookEditor?.notebook.uri;
      if (!notebookUri) {
        return;
      }
      const stageName = await findStageForFile(workspaceRoot, notebookUri);
      if (!stageName) {
        void vscode.window.showErrorMessage(
          "No pipeline stage found for this notebook.",
        );
        return;
      }
      await saveIfOpen(notebookUri);
      // The stage name is the project's own, so the CLI is pointed there,
      // since the terminal may be reused from somewhere else
      runStageInTerminal(
        getWorkspaceRoot() ?? workspaceRoot,
        stageName,
        workspaceRoot,
      );
    }),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(COMMAND_EDIT_NOTEBOOK_STAGE, async () => {
      const workspaceRoot = getNotebookProjectRoot();
      if (!workspaceRoot) {
        return;
      }
      const notebookUri = vscode.window.activeNotebookEditor?.notebook.uri;
      if (!notebookUri) {
        return;
      }
      const stageName = await findStageForFile(workspaceRoot, notebookUri);
      if (!stageName) {
        void vscode.window.showErrorMessage(
          "No pipeline stage found for this notebook.",
        );
        return;
      }
      const project = projectForName(workspaceRoot, stageName);
      const stage = (await readCalkitConfig(project.projectDir))?.pipeline
        ?.stages?.[project.name];
      await showStageEditor(
        context,
        project.projectDir,
        undefined,
        undefined,
        project.name,
        stage,
      );
    }),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(
      COMMAND_DEFINE_NOTEBOOK_STAGE,
      async (arg?: unknown) => {
        const workspaceRoot = getWorkspaceRoot();
        if (!workspaceRoot) {
          return;
        }
        // The explorer passes the notebook; the toolbar passes its own context
        const notebookUri =
          arg instanceof vscode.Uri
            ? arg
            : vscode.window.activeNotebookEditor?.notebook.uri;
        if (!notebookUri) {
          return;
        }
        const projectDir = getNotebookProjectRoot(notebookUri) ?? workspaceRoot;
        const project = {
          projectDir,
          path: path
            .relative(projectDir, notebookUri.fsPath)
            .replace(/\\/g, "/"),
        };
        // The notebooks section is authoritative, then the kernel chosen in VS
        // Code, which is only usable if it's declared in the notebook's
        // project, where it was chosen
        const projectConfig = await readCalkitConfig(project.projectDir);
        const profile = getLaunchProfileForNotebookUri(
          context,
          notebookUri.toString(),
        );
        const envName =
          (projectConfig &&
            resolveNotebookEnvironmentName(projectConfig, project.path)) ||
          (profile?.environmentName &&
          projectConfig?.environments?.[profile.environmentName]
            ? profile.environmentName
            : undefined);
        const prefillStage = envName
          ? { kind: "jupyter-notebook", environment: envName }
          : { kind: "jupyter-notebook" };
        await showStageEditor(
          context,
          project.projectDir,
          undefined,
          project.path,
          undefined,
          prefillStage,
        );
      },
    ),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(
      COMMAND_OPEN_NOTEBOOK_HTML,
      async (nbPath?: string) => {
        const workspaceRoot = getWorkspaceRoot();
        if (!workspaceRoot) {
          return;
        }
        // From the sidebar we receive the notebook's relative path; from the
        // notebook toolbar we fall back to the active notebook editor.
        const notebookUri = nbPath
          ? vscode.Uri.file(path.join(workspaceRoot, nbPath))
          : vscode.window.activeNotebookEditor?.notebook.uri;
        if (!notebookUri) {
          return;
        }
        // Found from the project it runs in, declared by the root or not
        const projectRoot =
          getNotebookProjectRoot(notebookUri) ?? workspaceRoot;
        const relPath = path
          .relative(projectRoot, notebookUri.fsPath)
          .replace(/\\/g, "/");
        const { config } = await readMergedProject(projectRoot);
        const nbStage = Object.values(config?.pipeline?.stages ?? {}).find(
          (s) => getStageNotebookPath(s) === relPath,
        );
        const htmlRelPath = path.relative(
          workspaceRoot,
          path.join(
            projectRoot,
            getNotebookHtmlPath(relPath, nbStage, nbStage?.subproject_wdir),
          ),
        );
        if (!(await fileExists(path.join(workspaceRoot, htmlRelPath)))) {
          void vscode.window.showInformationMessage(
            `No executed HTML found for ${relPath}. Run the notebook to generate it.`,
          );
          return;
        }
        await openNotebookHtmlPreview(
          context,
          workspaceRoot,
          htmlRelPath,
          path.basename(relPath),
        );
      },
    ),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(COMMAND_OPEN_CALKIT_YAML, () => {
      const workspaceRoot = getWorkspaceRoot();
      if (!workspaceRoot) {
        return;
      }
      const fileUri = vscode.Uri.file(path.join(workspaceRoot, "calkit.yaml"));
      void vscode.commands.executeCommand("vscode.open", fileUri);
    }),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(COMMAND_REFRESH_SIDEBAR, async () => {
      // refreshPipelineOutputContext already re-scans detected files; force the
      // staleness check too, since the user explicitly asked to refresh, and
      // ask Overleaf what's changed there
      void refreshPipelineOutputContext(context, true);
      void checkOverleaf();
    }),
  );

  // Live text filter for the sidebar: typing narrows every section to matching
  // items (and hides sections with none). Enter keeps the filter, Escape
  // restores the previous one. A "Clear" title-bar button (shown while a filter
  // is active) resets it.
  const applySidebarFilter = (text: string): void => {
    sidebarProvider?.setFilter(text);
    const trimmed = text.trim();
    if (sidebarTreeView) {
      sidebarTreeView.message = trimmed
        ? `Filtering by "${trimmed}"`
        : undefined;
    }
    void vscode.commands.executeCommand(
      "setContext",
      "calkit-vscode.sidebarFiltered",
      trimmed.length > 0,
    );
  };
  context.subscriptions.push(
    vscode.commands.registerCommand(COMMAND_SEARCH_SIDEBAR, () => {
      const previous = sidebarProvider?.getFilter() ?? "";
      const input = vscode.window.createInputBox();
      input.title = "Filter Calkit sidebar";
      input.placeholder = "Filter items across all sections";
      input.value = previous;
      let accepted = false;
      input.onDidChangeValue((value) => applySidebarFilter(value));
      input.onDidAccept(() => {
        accepted = true;
        input.hide();
      });
      input.onDidHide(() => {
        if (!accepted) {
          applySidebarFilter(previous);
        }
        input.dispose();
      });
      input.show();
    }),
    vscode.commands.registerCommand(COMMAND_CLEAR_SIDEBAR_SEARCH, () =>
      applySidebarFilter(""),
    ),
  );

  // Two commands rather than one toggle: the sidebar menu shows whichever is
  // applicable (gated by the calkit-vscode.autoRefreshStatus context key), with
  // the "on" entry carrying a check glyph. This conveys state reliably in the
  // view-title overflow menu, where a `toggled` checkmark isn't rendered.
  const setAutoRefreshStatus = async (enabled: boolean): Promise<void> => {
    await vscode.workspace
      .getConfiguration("calkit")
      .update("autoRefreshStatus", enabled, vscode.ConfigurationTarget.Global);
    if (enabled) {
      // Just re-enabled: run a refresh now so status is current.
      void refreshPipelineOutputContext(context, true);
    }
  };
  context.subscriptions.push(
    vscode.commands.registerCommand(COMMAND_ENABLE_AUTO_REFRESH, () =>
      setAutoRefreshStatus(true),
    ),
    vscode.commands.registerCommand(COMMAND_DISABLE_AUTO_REFRESH, () =>
      setAutoRefreshStatus(false),
    ),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(COMMAND_INIT_PROJECT, () => {
      const workspaceRoot = getWorkspaceRoot();
      if (!workspaceRoot) {
        void vscode.window.showErrorMessage(
          "Open a folder before initializing a Calkit project.",
        );
        return;
      }
      // `calkit init` creates calkit.yaml; the calkit.yaml watcher then
      // refreshes the sidebar, replacing the welcome view with the project.
      const terminal = getOrCreateTerminal("calkit: init", workspaceRoot);
      terminal.show();
      terminal.sendText("calkit init");
    }),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(
      COMMAND_OPEN_FIGURES_CAROUSEL,
      async (item?: import("./sidebar").SidebarItem) => {
        const workspaceRoot = getWorkspaceRoot();
        if (!workspaceRoot) {
          return;
        }
        // Use the sidebar's merged set so the carousel matches the tree
        // (registered figures plus detected ones, minus those inside
        // already-registered figure/dataset folders).
        const allPaths = sidebarProvider?.mergedArtifactPaths("figures") ?? [];
        if (allPaths.length === 0) {
          void vscode.window.showInformationMessage("No figures found.");
          return;
        }
        // If triggered from a specific figure item, jump straight into the
        // carousel at that figure; otherwise open the gallery grid.
        const startPath = item?.nodeKind === "figure" ? item.nodeId : undefined;
        const startIndex = startPath
          ? Math.max(0, allPaths.indexOf(startPath))
          : 0;
        // Auto-detect each figure's producing stage so the carousel can surface
        // it even when the figure's calkit.yaml entry has no explicit stage.
        const outputToStage = await buildOutputToStageMap(workspaceRoot);
        const panel = openFiguresCarousel(
          context,
          workspaceRoot,
          allPaths,
          startIndex,
          startPath !== undefined,
          currentCalkitConfig?.figures ?? [],
          getNonce(),
          outputToStage,
          (stageName) => void revealStageInSidebar(stageName),
        );
        // The carousel webview isn't a figure file, so suppress the editor
        // title-bar "Show Source" button (which targets the active figure/
        // pipeline-output file) whenever the carousel is the active tab.
        const clearProvenanceContext = (): void => {
          void vscode.commands.executeCommand(
            "setContext",
            "calkit.activeFileIsFigureOutput",
            false,
          );
          void vscode.commands.executeCommand(
            "setContext",
            "calkit.activeFileIsPipelineOutput",
            false,
          );
        };
        if (panel.active) {
          clearProvenanceContext();
        }
        panel.onDidChangeViewState(
          (e) => {
            if (e.webviewPanel.active) {
              clearProvenanceContext();
            }
          },
          undefined,
          context.subscriptions,
        );
      },
    ),
  );

  context.subscriptions.push(
    vscode.commands.registerCommand(
      COMMAND_OPEN_FILE_HISTORY,
      async (item?: import("./sidebar").SidebarItem) => {
        const workspaceRoot = getWorkspaceRoot();
        if (!workspaceRoot) {
          return;
        }
        let filePath = item?.nodeId;
        if (!filePath) {
          const activeUri = vscode.window.activeTextEditor?.document.uri;
          if (activeUri) {
            filePath = path
              .relative(workspaceRoot, activeUri.fsPath)
              .replace(/\\/g, "/");
          }
        }
        if (!filePath) {
          void vscode.window.showErrorMessage("No file selected.");
          return;
        }
        await openFileHistoryPanel(context, workspaceRoot, filePath);
      },
    ),
  );

  sidebarProvider = new CalkitSidebarProvider();
  registerOverleaf(context, sidebarProvider, getWorkspaceRoot);
  // Documents cell outputs can be inserted in: what document stages build,
  // and the files they read, e.g., a thesis's chapters
  registerCellOutputs(context, getWorkspaceRoot, () => {
    const root = getWorkspaceRoot();
    const stages = currentCalkitConfig?.pipeline?.stages ?? {};
    const documents: string[] = [];
    for (const [name, stage] of Object.entries(stages)) {
      if (!["latex", "quarto", "markdown"].includes(String(stage.kind))) {
        continue;
      }
      if (typeof stage.target_path === "string") {
        const wdir = typeof stage.wdir === "string" ? stage.wdir : "";
        documents.push(path.posix.join(wdir, stage.target_path));
      }
      for (const dep of currentDvcYaml?.stages?.[name]?.deps ?? []) {
        const depPath = typeof dep === "string" ? dep : Object.keys(dep)[0];
        if (depPath && /\.(tex|qmd|md)$/i.test(depPath)) {
          documents.push(depPath);
        }
      }
    }
    // Not what Calkit or a stage writes, e.g., _calkit/values.tex or a
    // table a notebook saves
    const written = new Set(
      Object.values(currentDvcYaml?.stages ?? {}).flatMap((stage) =>
        dvcStageOutputPaths(stage),
      ),
    );
    const isWritten = (p: string) =>
      written.has(p) ||
      p.split("/").some((part) => part === "_calkit" || part === ".calkit");
    return root
      ? documents
          .map((d) => path.posix.normalize(d))
          .filter((d) => !isWritten(d))
          .map((d) => path.join(root, d))
      : [];
  });
  sidebarTreeView = vscode.window.createTreeView("calkit-sidebar", {
    treeDataProvider: sidebarProvider,
    showCollapseAll: true,
  });
  context.subscriptions.push(sidebarTreeView);

  context.subscriptions.push(
    vscode.window.onDidChangeActiveNotebookEditor(() => {
      void refreshNotebookToolbarContext(context);
      // Auto-select the configured environment once the notebook is actually the
      // active editor. onDidOpenNotebookDocument can fire before the editor is
      // active, and switching between already-open notebooks only fires this
      // event, so without this a notebook's environment is never auto-selected.
      void autoSelectEnvironmentForActiveNotebook(context);
    }),
  );

  context.subscriptions.push(
    vscode.window.onDidChangeActiveTextEditor((editor) => {
      void refreshActiveFileStageContext(editor?.document);
    }),
  );

  // Re-check pipeline status when a workspace file is saved, so a stage goes
  // stale in the sidebar right after editing its script/input/notebook without
  // a manual refresh (issue #959). The dvc.yaml/calkit.yaml watchers already
  // cover config edits. The scheduled refresh is debounced and only runs
  // `calkit status` when auto-refresh is enabled.
  const onDocumentSaved = (uri: vscode.Uri): void => {
    const root = getWorkspaceRoot();
    if (!root || uri.scheme !== "file") {
      return;
    }
    const rel = path.relative(root, uri.fsPath);
    if (rel.startsWith("..") || path.isAbsolute(rel)) {
      return; // saved file is outside the workspace
    }
    scheduleRefreshPipelineOutputContext(context);
  };
  context.subscriptions.push(
    vscode.workspace.onDidSaveTextDocument((doc) => onDocumentSaved(doc.uri)),
    vscode.workspace.onDidSaveNotebookDocument((doc) =>
      onDocumentSaved(doc.uri),
    ),
  );

  // Image/figure files open in a custom editor, so the active-text-editor event
  // above doesn't fire for them. Re-evaluate the figure-output context on tab
  // changes (a tab becoming active) and tab-group changes (the active split
  // changing) so the "Show Source" button tracks the active figure.
  const onTabChange = (): void => {
    void refreshActiveFileFigureOutputContext();
  };
  context.subscriptions.push(
    vscode.window.tabGroups.onDidChangeTabs(onTabChange),
    vscode.window.tabGroups.onDidChangeTabGroups(onTabChange),
  );

  context.subscriptions.push(
    vscode.workspace.onDidOpenNotebookDocument(() => {
      void autoSelectEnvironmentForActiveNotebook(context);
    }),
  );

  context.subscriptions.push(
    vscode.workspace.onDidCloseNotebookDocument((document) => {
      const closedNotebookUri = document.uri.toString();
      void stopSlurmJobForClosedNotebook(context, closedNotebookUri);
    }),
  );

  void ensureCalkitCliReady();

  // Keep the "Auto-refresh status" menu checkmark in sync with the setting.
  updateAutoRefreshContext();
  context.subscriptions.push(
    vscode.workspace.onDidChangeConfiguration((e) => {
      if (e.affectsConfiguration("calkit.autoRefreshStatus")) {
        updateAutoRefreshContext();
      }
      if (e.affectsConfiguration("calkit.sidebar.hiddenSections")) {
        renderSidebarFromState();
      }
    }),
  );

  void refreshNotebookToolbarContext(context);
  void autoSelectEnvironmentForActiveNotebook(context);
  void refreshPipelineOutputContext(context);
  void refreshActiveFileStageContext(vscode.window.activeTextEditor?.document);
  void refreshActiveFileFigureOutputContext();

  // Surfaces "Source: <stage>" CodeLenses on figure references in Quarto
  // (![](...)) and LaTeX (\includegraphics{...}) documents.
  const figureCodeLensProvider = new FigureSourceCodeLensProvider({
    getWorkspaceRoot,
    buildOutputToStageMap,
    goToFigureSourceCommand: COMMAND_GO_TO_FIGURE_SOURCE,
  });
  context.subscriptions.push(
    vscode.languages.registerCodeLensProvider(
      [
        { scheme: "file", pattern: "**/*.qmd" },
        { scheme: "file", pattern: "**/*.tex" },
      ],
      figureCodeLensProvider,
    ),
  );

  // Puts a "Run stage" action above each stage a Markdown file declares,
  // and an edit action above each image from a Google file
  const markdownStageCodeLensProvider = new MarkdownStageCodeLensProvider({
    getWorkspaceRoot,
    readCalkitConfig,
    runMarkdownStageCommand: COMMAND_RUN_MARKDOWN_STAGE,
    editImageSourceCommand: COMMAND_EDIT_IMAGE_SOURCE,
  });
  // Opens the Google file an image comes from, from the editor or preview,
  // and exports it when this window is focused again
  const imageSourceRoundTrip = new ImageSourceRoundTrip({
    getWorkspaceRoot,
    readCalkitConfig,
    runCalkit: async (args, cwd) => {
      const { stdout, stderr } = await execFileAsync("calkit", args, {
        cwd,
        maxBuffer: 16 * 1024 * 1024,
      });
      log([stdout, stderr].filter(Boolean).join("\n").trim());
    },
    log,
  });
  context.subscriptions.push(
    vscode.commands.registerCommand(
      COMMAND_EDIT_IMAGE_SOURCE,
      (fsPath: string, line: number) => imageSourceRoundTrip.edit(fsPath, line),
    ),
    vscode.window.registerUriHandler({
      handleUri: (uri) => {
        if (uri.path !== "/edit-image-source") {
          return;
        }
        const query = new URLSearchParams(uri.query);
        const fsPath = query.get("path");
        const line = Number(query.get("line"));
        if (fsPath && Number.isInteger(line)) {
          void imageSourceRoundTrip.edit(fsPath, line);
        }
      },
    }),
    vscode.window.onDidChangeWindowState((state) => {
      if (state.focused) {
        void imageSourceRoundTrip.onDidFocus();
      }
    }),
  );
  context.subscriptions.push(
    vscode.languages.registerCodeLensProvider(
      { scheme: "file", pattern: "**/*.md" },
      markdownStageCodeLensProvider,
    ),
  );

  // Set up PDF auto-refresh watchers for PDF-producing stages now and whenever
  // the pipeline config changes (the latter picks up newly added stages).
  const workspaceRootForPdfWatchers = getWorkspaceRoot();
  if (workspaceRootForPdfWatchers) {
    void setupStagePdfRefreshWatchers(context, workspaceRootForPdfWatchers);
  }

  // Watch for changes to dvc.yaml/calkit.yaml to keep pipeline output context fresh.
  const refreshPipelineDerived = (): void => {
    scheduleRefreshPipelineOutputContext(context);
    figureCodeLensProvider.refresh();
    // A file only gets stage lenses once calkit.yaml declares it, so these
    // have to be recomputed when that changes
    markdownStageCodeLensProvider.refresh();
    const root = getWorkspaceRoot();
    if (root) {
      void setupStagePdfRefreshWatchers(context, root);
    }
  };
  const dvcYamlWatcher =
    vscode.workspace.createFileSystemWatcher("**/dvc.yaml");
  context.subscriptions.push(dvcYamlWatcher);
  dvcYamlWatcher.onDidChange(refreshPipelineDerived);
  dvcYamlWatcher.onDidCreate(refreshPipelineDerived);
  dvcYamlWatcher.onDidDelete(refreshPipelineDerived);

  const calkitYamlWatcher =
    vscode.workspace.createFileSystemWatcher("**/calkit.yaml");
  context.subscriptions.push(calkitYamlWatcher);
  calkitYamlWatcher.onDidChange(refreshPipelineDerived);
  calkitYamlWatcher.onDidCreate(refreshPipelineDerived);
  calkitYamlWatcher.onDidDelete(refreshPipelineDerived);

  // Watch DVC's rwlock to detect when a `calkit run` starts/finishes (it holds
  // this lock while running) and drive the running-stage spinners. We only poll
  // `calkit status` while the lock indicates activity, where it takes the cheap,
  // lock-free path — avoiding contention with the run itself.
  const rwlockWorkspaceRoot = getWorkspaceRoot();
  if (rwlockWorkspaceRoot) {
    const rwlockWatcher = vscode.workspace.createFileSystemWatcher(
      new vscode.RelativePattern(
        vscode.Uri.file(path.join(rwlockWorkspaceRoot, ".dvc", "tmp")),
        "rwlock",
      ),
    );
    let rwlockDebounce: ReturnType<typeof setTimeout> | undefined;
    const onRwlockEvent = (): void => {
      if (Date.now() < suppressRwlockUntil) {
        return;
      }
      // Coalesce bursts of lock activity (e.g. dvc push/pull touching rwlock)
      // into a single status check.
      if (rwlockDebounce !== undefined) {
        clearTimeout(rwlockDebounce);
      }
      rwlockDebounce = setTimeout(() => {
        rwlockDebounce = undefined;
        ensureRunStatusPolling(context);
      }, 1000);
    };
    rwlockWatcher.onDidCreate(onRwlockEvent);
    rwlockWatcher.onDidChange(onRwlockEvent);
    rwlockWatcher.onDidDelete(onRwlockEvent);
    context.subscriptions.push(rwlockWatcher);
  }

  // Proposed API: shows Calkit in the top-level kernel source list.
  // This must never break activation when proposed APIs are unavailable.
  registerKernelSourceIfAvailable(context);

  console.log("Calkit extension: activate() completed successfully");
  // The Markdown preview's edit links under images from Google files
  const editImageSourceUri = `${vscode.env.uriScheme}://${context.extension.id}/edit-image-source`;
  return {
    extendMarkdownIt: (md) => extendMarkdownIt(md, editImageSourceUri),
  };
}

async function ensureCalkitCliReady(): Promise<void> {
  if (hasCheckedCalkitCli) {
    return;
  }
  hasCheckedCalkitCli = true;

  const minimumVersion = DEFAULT_MIN_CALKIT_VERSION;
  const workspaceRoot = getWorkspaceRoot();

  try {
    const { stdout, stderr } = await execFileAsync("calkit", ["--version"], {
      cwd: workspaceRoot,
      timeout: CLI_VERSION_CHECK_TIMEOUT_MS,
    });
    const output = `${stdout ?? ""}\n${stderr ?? ""}`;
    const installedVersion = extractFirstSemver(output);

    if (!installedVersion) {
      log(
        `Could not parse Calkit CLI version from 'calkit --version' output:\n  stdout: ${JSON.stringify(
          stdout,
        )}\n  stderr: ${JSON.stringify(stderr)}`,
      );
      return;
    }

    if (compareSemver(installedVersion, minimumVersion) < 0) {
      await promptCalkitInstallOrUpgrade({
        mode: "upgrade",
        title: "Calkit CLI upgrade required",
        message: `Detected Calkit ${installedVersion}, but this extension requires version ${minimumVersion} or newer.`,
      });
      return;
    }

    log(
      `Calkit CLI check passed (installed=${installedVersion}, min=${minimumVersion})`,
    );
  } catch (error) {
    if (isCliTimeout(error)) {
      log(
        `Calkit CLI check timed out after ${CLI_VERSION_CHECK_TIMEOUT_MS} ms; skipping install prompt.`,
      );
      return;
    }
    const details = error instanceof Error ? error.message : String(error);
    log(`Calkit CLI check failed: ${details}`);
    // Installing again wouldn't help when Windows won't run what's there
    if (isAppControlBlock(error, process.platform)) {
      const choice = await vscode.window.showWarningMessage(
        "Windows blocked the Calkit CLI from running. Smart App Control does this to unsigned programs it doesn't trust.",
        "Learn More",
      );
      if (choice === "Learn More") {
        await vscode.env.openExternal(
          vscode.Uri.parse(SMART_APP_CONTROL_DOCS_URL),
        );
      }
      return;
    }
    await promptCalkitInstallOrUpgrade({
      mode: "install",
      title: "Calkit CLI not found",
      message:
        "This extension requires the Calkit CLI in your PATH. Install it to use notebook environment features.",
    });
  }
}

function extractFirstSemver(input: string): string | undefined {
  // Prefer "Calkit X.Y.Z..." label (what `calkit --version` outputs)
  const labelMatch = input.match(/calkit\s+(\d+)\.(\d+)\.(\d+)/i);
  if (labelMatch?.[1] && labelMatch?.[2] && labelMatch?.[3]) {
    return `${labelMatch[1]}.${labelMatch[2]}.${labelMatch[3]}`;
  }
  // Fallback: any bare semver pattern in the output
  const match = input.match(/\b(\d+)\.(\d+)\.(\d+)/);
  return match?.[1] && match?.[2] && match?.[3]
    ? `${match[1]}.${match[2]}.${match[3]}`
    : undefined;
}

function compareSemver(a: string, b: string): number {
  const pa = a.split(".").map((n) => Number.parseInt(n, 10));
  const pb = b.split(".").map((n) => Number.parseInt(n, 10));
  const len = Math.max(pa.length, pb.length);
  for (let i = 0; i < len; i++) {
    const av = Number.isFinite(pa[i]) ? pa[i] : 0;
    const bv = Number.isFinite(pb[i]) ? pb[i] : 0;
    if (av > bv) {
      return 1;
    }
    if (av < bv) {
      return -1;
    }
  }
  return 0;
}

async function promptCalkitInstallOrUpgrade(options: {
  mode: "install" | "upgrade";
  title: string;
  message: string;
}): Promise<void> {
  const primaryAction = options.mode === "install" ? "Install" : "Upgrade";
  const choice = await vscode.window.showWarningMessage(
    options.message,
    { modal: false, detail: options.title },
    primaryAction,
    "Open Install Docs",
  );

  if (choice === "Open Install Docs") {
    await vscode.env.openExternal(vscode.Uri.parse(CALKIT_INSTALL_DOCS_URL));
    return;
  }

  if (choice !== primaryAction) {
    return;
  }

  const selected = await pickCalkitSetupCommand(options.mode);
  if (!selected) {
    return;
  }
  // The PowerShell installer runs as the terminal's own shell rather than as
  // text typed into one. VS Code hands these arguments to the process
  // directly, so nothing can strip the quotes that keep `irm ... | iex`
  // inside -Command; when they were stripped, the outer shell took the pipe
  // and fed the script to `iex` a line at a time, which fails (issue #1569).
  const terminal = selected.powershell
    ? vscode.window.createTerminal({
        name: "Calkit Setup",
        env: getTerminalEnv(),
        shellPath: "powershell.exe",
        shellArgs: [
          "-NoExit",
          "-ExecutionPolicy",
          "ByPass",
          "-Command",
          WINDOWS_INSTALL_SCRIPT,
        ],
      })
    : vscode.window.createTerminal({
        name: "Calkit Setup",
        env: getTerminalEnv(),
      });
  terminal.show(true);
  if (!selected.powershell) {
    terminal.sendText(selected.command, true);
  }
  void vscode.window.showInformationMessage(
    "Started Calkit setup command in terminal. After it finishes, reload VS Code.",
  );
}

interface CalkitSetupCommand extends vscode.QuickPickItem {
  /** The command line, as documented. */
  command: string;
  /** Run it as a PowerShell process instead of typing it into a terminal. */
  powershell?: boolean;
}

async function pickCalkitSetupCommand(
  mode: "install" | "upgrade",
): Promise<CalkitSetupCommand | undefined> {
  const isWindows = process.platform === "win32";
  const installItems: CalkitSetupCommand[] = [
    {
      label: "Official installer (recommended)",
      description: isWindows ? WINDOWS_INSTALL_COMMAND : UNIX_INSTALL_COMMAND,
      command: isWindows ? WINDOWS_INSTALL_COMMAND : UNIX_INSTALL_COMMAND,
      powershell: isWindows,
    },
    {
      label: "uv tool",
      description:
        mode === "install"
          ? "uv tool install calkit-python"
          : "uv tool upgrade calkit-python",
      command:
        mode === "install"
          ? "uv tool install calkit-python"
          : "uv tool upgrade calkit-python",
    },
    {
      label: "pip",
      description: "python -m pip install --upgrade calkit-python",
      command: "python -m pip install --upgrade calkit-python",
    },
    {
      label: "Windows PowerShell installer",
      description: WINDOWS_INSTALL_COMMAND,
      command: WINDOWS_INSTALL_COMMAND,
      powershell: true,
    },
    {
      label: "Linux/macOS installer",
      description: UNIX_INSTALL_COMMAND,
      command: UNIX_INSTALL_COMMAND,
    },
  ];

  const selected = await vscode.window.showQuickPick(installItems, {
    title: mode === "install" ? "Install Calkit CLI" : "Upgrade Calkit CLI",
    placeHolder: "Choose an installation command to run in terminal",
    matchOnDescription: true,
  });
  return selected;
}

export function deactivate(): void {
  // Shut down any running SLURM jobs for notebook kernels
  terminateJupyterServerProcess("extension deactivation");
}

async function fetchEnvDescriptions(
  workspaceRoot: string,
  subprojectDirs: string[],
): Promise<Record<string, EnvDescription> | undefined> {
  // The CLI describes only the project it's run in
  const described = await Promise.all(
    [".", ...subprojectDirs].map(async (dir) => {
      try {
        const { stdout } = await execFileAsync(
          "calkit",
          ["describe", "envs", "--json"],
          { cwd: path.join(workspaceRoot, dir), timeout: 15_000 },
        );
        return qualifyEnvDescriptions(
          dir,
          JSON.parse(stdout) as Record<string, EnvDescription>,
        );
      } catch (error) {
        log(`Failed to fetch env descriptions in ${dir}: ${String(error)}`);
        return undefined;
      }
    }),
  );
  if (described.every((d) => d === undefined)) {
    return undefined;
  }
  return Object.assign({}, ...described);
}

async function readDvcYaml(
  workspaceRoot: string,
): Promise<DvcYaml | undefined> {
  const fileUri = vscode.Uri.file(path.join(workspaceRoot, "dvc.yaml"));
  try {
    const bytes = await vscode.workspace.fs.readFile(fileUri);
    const raw = Buffer.from(bytes).toString("utf8");
    return (YAML.parse(raw) as DvcYaml | undefined) ?? {};
  } catch (error) {
    if (isFileNotFoundError(error)) {
      return {};
    }
    // Logged rather than shown: dvc.yaml is generated from calkit.yaml, so a
    // syntax error in it is already being reported against its source, and a
    // read that lands mid-write shouldn't raise a notification.
    const syntaxError = yamlSyntaxError(error);
    log(
      syntaxError
        ? formatYamlSyntaxError("dvc.yaml", syntaxError)
        : `Failed to read dvc.yaml: ${String(error)}`,
    );
    return undefined;
  }
}

function buildPipelineOutputMapFromYaml(
  workspaceRoot: string,
  dvcYaml: DvcYaml | undefined,
): Map<string, string> {
  const result = new Map<string, string>();
  if (!dvcYaml?.stages) {
    return result;
  }
  for (const [stageName, stage] of Object.entries(dvcYaml.stages)) {
    for (const outputPath of dvcStageOutputPaths(stage)) {
      result.set(
        path.join(workspaceRoot, outputPath),
        getCalkitStageName(stageName),
      );
    }
  }
  return result;
}

class PipelineOutputDecorationProvider
  implements vscode.FileDecorationProvider
{
  private readonly _onDidChangeFileDecorations = new vscode.EventEmitter<
    vscode.Uri[] | undefined
  >();
  readonly onDidChangeFileDecorations = this._onDidChangeFileDecorations.event;

  // Passing undefined invalidates all decorations (used when the project's
  // Calkit status flips, since the affected files aren't otherwise tracked).
  refresh(uris?: vscode.Uri[]): void {
    this._onDidChangeFileDecorations.fire(uris);
  }

  provideFileDecoration(uri: vscode.Uri): vscode.FileDecoration | undefined {
    // Only Calkit projects have a pipeline, so outside one nothing is "not
    // produced by the pipeline".
    if (!currentCalkitYamlExists) {
      return undefined;
    }
    const ext = path.extname(uri.fsPath).toLowerCase();
    if (pipelineOutputUris.has(uri.fsPath)) {
      if (staleOutputUris.has(uri.fsPath)) {
        return {
          tooltip: "Calkit pipeline output — stage is stale, needs re-run",
          color: new vscode.ThemeColor("list.warningForeground"),
        };
      }
      return undefined;
    }
    if (
      (FIGURE_EXTENSIONS.has(ext) && !importedArtifactUris.has(uri.fsPath)) ||
      (ext === NOTEBOOK_EXTENSION &&
        !pipelineNotebookUris.has(uri.fsPath) &&
        !uri.fsPath.includes(
          `${path.sep}.calkit${path.sep}notebooks${path.sep}`,
        ))
    ) {
      return {
        badge: "!",
        tooltip: "Not produced by the pipeline — right-click to define source",
      };
    }
    return undefined;
  }
}

let decorationProvider: PipelineOutputDecorationProvider | undefined;

function updateSidebarBadge(): void {
  if (!sidebarTreeView || !sidebarProvider) {
    return;
  }
  const count = sidebarProvider.getAttentionCount();
  sidebarTreeView.badge =
    count > 0
      ? {
          value: count,
          tooltip: `${count} item${count === 1 ? "" : "s"} need attention`,
        }
      : undefined;
}

// Reveal a pipeline stage in the sidebar's Pipeline section, expanded and
// selected. Shared by the "Show Source" affordances (editor toolbar, figures
// carousel) and the stage context menu.
async function revealStageInSidebar(
  stageName: string,
  focus = true,
): Promise<void> {
  const stageItem = sidebarProvider?.findStageItem(stageName);
  if (stageItem && sidebarTreeView) {
    await sidebarTreeView.reveal(stageItem, {
      select: true,
      focus,
      expand: true,
    });
  }
}

const DETECTED_FILES_EXCLUDE =
  "**/{.*,__pycache__,node_modules,venv,env,site-packages}/**";

// True if a relative path equals, or lives inside, any of the given directories.
function isUnderAnyDir(relPath: string, dirs: string[]): boolean {
  return dirs.some((d) => relPath === d || relPath.startsWith(d + "/"));
}

// Repo-relative paths of any Git submodules, read from .gitmodules. Artifacts
// living inside a submodule belong to that submodule's project, not this one,
// so they shouldn't be auto-detected here.
async function getSubmodulePaths(workspaceRoot: string): Promise<string[]> {
  try {
    const raw = await vscode.workspace.fs.readFile(
      vscode.Uri.file(path.join(workspaceRoot, ".gitmodules")),
    );
    const paths: string[] = [];
    for (const line of Buffer.from(raw).toString("utf8").split(/\r?\n/)) {
      const match = line.match(/^\s*path\s*=\s*(.+?)\s*$/);
      if (match) {
        paths.push(match[1].replace(/\\/g, "/"));
      }
    }
    return paths;
  } catch {
    // No .gitmodules (or unreadable): no submodules to exclude.
    return [];
  }
}

// Auto-detected figure/dataset paths from the calkit CLI. `calkit list
// figures|datasets --json` applies the shared detection heuristic (narrow
// figure/data directory names; git- and DVC-tracked files considered; declared
// artifacts reserved so they aren't listed twice) and flags auto-detected
// entries with `detected: true`; we keep only those, since declared artifacts
// already come from calkit.yaml.
// Each subproject is listed from its own directory, so what it declares
// keeps its files from being detected, and the root's listing skips them.
async function listDetectedArtifacts(
  workspaceRoot: string,
  kind: "figures" | "datasets" | "results" | "presentations",
  subprojectDirs: string[],
): Promise<string[]> {
  const listed = await Promise.all(
    [".", ...subprojectDirs].map(async (dir) => {
      try {
        const { stdout } = await execFileAsync(
          "calkit",
          ["list", kind, "--json"],
          { cwd: path.join(workspaceRoot, dir), timeout: 30_000 },
        );
        const entries = JSON.parse(stdout) as {
          path?: string;
          detected?: boolean;
        }[];
        return entries
          .filter((e) => e.detected === true && typeof e.path === "string")
          .map((e) => path.posix.join(dir, e.path as string))
          .filter((p) => splitSubprojectPath(p, subprojectDirs).dir === dir);
      } catch (error) {
        log(`Failed to list detected ${kind} in ${dir}: ${String(error)}`);
        return [];
      }
    }),
  );
  return listed.flat().sort();
}

async function scanDetectedFiles(
  workspaceRoot: string,
  calkitYamlExists: boolean,
  generation: number,
): Promise<void> {
  // Outside a Calkit project the sidebar shows the welcome view, so detected
  // files are never displayed. Skip the scan (including the `calkit list`
  // subprocesses, which would otherwise run and fail on every refresh).
  if (!calkitYamlExists) {
    currentDetectedNotebooks = [];
    currentDetectedFigures = [];
    currentDetectedDatasets = [];
    currentDetectedResults = [];
    currentDetectedPresentations = [];
    return;
  }
  const [
    notebookUris,
    submodulePaths,
    detectedFigures,
    detectedDatasets,
    detectedResults,
    detectedPresentations,
  ] = await Promise.all([
    vscode.workspace.findFiles(
      `**/*${NOTEBOOK_EXTENSION}`,
      DETECTED_FILES_EXCLUDE,
    ),
    getSubmodulePaths(workspaceRoot),
    listDetectedArtifacts(workspaceRoot, "figures", currentSubprojectDirs),
    listDetectedArtifacts(workspaceRoot, "datasets", currentSubprojectDirs),
    listDetectedArtifacts(workspaceRoot, "results", currentSubprojectDirs),
    listDetectedArtifacts(
      workspaceRoot,
      "presentations",
      currentSubprojectDirs,
    ),
  ]);
  // Left to the refresh that overtook this one
  if (generation !== pipelineContextGeneration) {
    return;
  }
  const toRel = (u: vscode.Uri): string =>
    path.relative(workspaceRoot, u.fsPath).replace(/\\/g, "/");
  // A nested project the root doesn't declare has its own notebooks, as a
  // submodule does
  const isProject = (d: string) =>
    fs.existsSync(path.join(workspaceRoot, d, "calkit.yaml"));
  currentDetectedNotebooks = notebookUris
    .map(toRel)
    .filter(
      (rel) =>
        !isUnderAnyDir(rel, submodulePaths) &&
        findUndeclaredProjectDir(rel, isProject, currentSubprojectDirs) ===
          undefined,
    )
    .sort();
  currentDetectedFigures = detectedFigures;
  currentDetectedDatasets = detectedDatasets;
  currentDetectedResults = detectedResults;
  currentDetectedPresentations = detectedPresentations;
}

function scheduleRefreshPipelineOutputContext(
  context: vscode.ExtensionContext,
): void {
  if (refreshDebounceTimer !== undefined) {
    clearTimeout(refreshDebounceTimer);
  }
  // Debounce generously: a `git pull`/`stash` churns calkit.yaml and dvc.yaml,
  // and each refresh can run `calkit status`; coalescing avoids stacking those
  // (which holds DVC locks and stalls Git operations — see issue #938).
  refreshDebounceTimer = setTimeout(() => {
    refreshDebounceTimer = undefined;
    void refreshPipelineOutputContext(context);
  }, 1500);
}

// Whether automatic `calkit status` checks (which detect stale pipeline stages)
// run on file-change/activation refreshes. When disabled, the cheap parts of
// the refresh still run; the staleness check only runs when forced via the
// Refresh button.
function isAutoRefreshStatusEnabled(): boolean {
  return vscode.workspace
    .getConfiguration("calkit")
    .get<boolean>("autoRefreshStatus", true);
}

// Mirror the auto-refresh setting into a context key so the sidebar menu item
// can show a checkmark (toggled: calkit-vscode.autoRefreshStatus).
function updateAutoRefreshContext(): void {
  void vscode.commands.executeCommand(
    "setContext",
    "calkit-vscode.autoRefreshStatus",
    isAutoRefreshStatusEnabled(),
  );
}

async function refreshPipelineOutputContext(
  context: vscode.ExtensionContext,
  force = false,
): Promise<void> {
  const workspaceRoot = getWorkspaceRoot();
  if (!workspaceRoot) {
    return;
  }
  const generation = ++pipelineContextGeneration;
  const superseded = (): boolean => {
    if (generation === pipelineContextGeneration) {
      return false;
    }
    // The newer refresh may not check status, so a forced check still runs
    if (force) {
      ensureRunStatusPolling(context);
    }
    return true;
  };
  const {
    config: calkitConfig,
    dvcYaml,
    subprojects,
    questionOrigins,
    artifactOrigins,
  } = await readMergedProject(workspaceRoot);
  const subprojectDirs = subprojects.map((sp) => sp.dir);
  const envDescriptions = await fetchEnvDescriptions(
    workspaceRoot,
    subprojectDirs,
  );
  if (superseded()) {
    return;
  }
  currentDvcYaml = dvcYaml;
  currentCalkitConfig = calkitConfig;
  currentSubprojectDirs = subprojectDirs;
  undeclaredProjectStages.clear();
  currentQuestionOrigins = questionOrigins;
  currentArtifactOrigins = artifactOrigins;
  currentEnvDescriptions = envDescriptions;
  pdfReviewProvider?.stagesChanged();
  void refreshActiveFileStageContext(vscode.window.activeTextEditor?.document);
  void refreshActiveFileFigureOutputContext();
  // Gate the sidebar on the presence of a calkit.yaml file. When absent, the
  // tree is left empty so the "Initialize Calkit Project" welcome view shows.
  const calkitYamlExists = await fileExists(
    path.join(workspaceRoot, "calkit.yaml"),
  );
  if (superseded()) {
    return;
  }
  const calkitStatusChanged = calkitYamlExists !== currentCalkitYamlExists;
  currentCalkitYamlExists = calkitYamlExists;
  void vscode.commands.executeCommand(
    "setContext",
    "calkit-vscode.hasProject",
    calkitYamlExists,
  );
  const syncsWithOverleaf =
    calkitYamlExists &&
    isSyncedWithOverleaf(
      calkitConfig,
      await fileExists(
        path.join(workspaceRoot, ".calkit", "overleaf-sync.json"),
      ),
    );
  void vscode.commands.executeCommand(
    "setContext",
    "calkit-vscode.syncsWithOverleaf",
    syncsWithOverleaf,
  );
  setOverleafSynced(workspaceRoot, syncsWithOverleaf);
  const outputMap = buildPipelineOutputMapFromYaml(workspaceRoot, dvcYaml);
  const prevPaths = new Set([
    ...pipelineOutputUris,
    ...importedArtifactUris,
    ...pipelineNotebookUris,
  ]);
  pipelineOutputUris.clear();
  importedArtifactUris.clear();
  pipelineNotebookUris.clear();
  for (const absPath of outputMap.keys()) {
    pipelineOutputUris.add(absPath);
  }
  for (const artifact of [
    ...(calkitConfig?.figures ?? []),
    ...(calkitConfig?.publications ?? []),
  ]) {
    if (artifact.imported_from) {
      importedArtifactUris.add(path.join(workspaceRoot, artifact.path));
    }
  }
  for (const stage of Object.values(calkitConfig?.pipeline?.stages ?? {})) {
    // Run as a notebook, or rendered by Quarto
    const stageNbPath = getStageNotebookPath(stage);
    if (
      stageNbPath &&
      (stage.kind === "jupyter-notebook" || stage.kind === "quarto")
    ) {
      pipelineNotebookUris.add(path.join(workspaceRoot, stageNbPath));
    }
  }
  // For explorer menus; resourcePath's form varies by platform, so list both
  void vscode.commands.executeCommand(
    "setContext",
    "calkit-vscode.stagedNotebooks",
    [...pipelineNotebookUris].flatMap((p) => [p, vscode.Uri.file(p).path]),
  );
  if (!decorationProvider) {
    decorationProvider = new PipelineOutputDecorationProvider();
    context.subscriptions.push(
      vscode.window.registerFileDecorationProvider(decorationProvider),
    );
  }
  const changedUris = [
    ...new Set([
      ...prevPaths,
      ...pipelineOutputUris,
      ...importedArtifactUris,
      ...pipelineNotebookUris,
    ]),
  ].map((p) => vscode.Uri.file(p));
  // When the project gains/loses calkit.yaml, invalidate all decorations so the
  // "not produced by the pipeline" badges appear or clear across the tree; the
  // affected figure/notebook files aren't in changedUris otherwise.
  decorationProvider.refresh(calkitStatusChanged ? undefined : changedUris);
  await scanDetectedFiles(workspaceRoot, calkitYamlExists, generation);
  if (superseded()) {
    return;
  }
  renderSidebarFromState();
  // Run the staleness check after the fast decoration pass: "not produced
  // by the pipeline" badges are applied immediately, and stale-output
  // decorations follow once calkit status finishes. The check is skipped on
  // automatic refreshes when auto-refresh is disabled; the Refresh button
  // forces it.
  if (force || isAutoRefreshStatusEnabled()) {
    ensureRunStatusPolling(context);
    void refreshQuestionChecks(workspaceRoot, force);
  }
}

// Section ids the user has chosen to hide (calkit.sidebar.hiddenSections,
// stored per-project in .vscode/settings.json).
function getHiddenSections(): Set<string> {
  return new Set(
    vscode.workspace
      .getConfiguration("calkit")
      .get<string[]>("sidebar.hiddenSections", []),
  );
}

// Re-render the sidebar from the current cached pipeline state (config, stale
// stages, running stages, detected files, hidden sections).
function renderSidebarFromState(): void {
  const workspaceRoot = getWorkspaceRoot();
  if (!workspaceRoot) {
    return;
  }
  sidebarProvider?.refresh(
    workspaceRoot,
    currentCalkitYamlExists ? currentCalkitConfig : undefined,
    currentDvcYaml,
    staleStageNames,
    currentEnvDescriptions,
    currentDetectedNotebooks,
    currentDetectedFigures,
    currentDetectedDatasets,
    runningStageNames,
    currentDetectedResults,
    currentDetectedPresentations,
    getHiddenSections(),
    staleStageDetails,
  );
  updateSidebarBadge();
}

// Apply a fresh set of stale stage names: update stage badges, per-output file
// decorations, and the sidebar (only re-rendering on an actual change).
function applyStaleStages(
  workspaceRoot: string,
  freshStaleStageNames: Set<string>,
  freshStaleStageDetails: Record<string, StaleStageDetail> = {},
): void {
  const outputMap = buildPipelineOutputMapFromYaml(
    workspaceRoot,
    currentDvcYaml,
  );
  const nextStale = new Set<string>();
  for (const [absPath, stageName] of outputMap) {
    if (freshStaleStageNames.has(stageName)) {
      nextStale.add(absPath);
    }
  }
  const prevStale = new Set(staleOutputUris);
  staleOutputUris.clear();
  for (const p of nextStale) {
    staleOutputUris.add(p);
  }
  const prevStageNames = new Set(staleStageNames);
  staleStageNames.clear();
  for (const n of freshStaleStageNames) {
    staleStageNames.add(n);
  }
  const prevDetails = staleStageDetails;
  staleStageDetails = freshStaleStageDetails;
  const changedUris = [...new Set([...prevStale, ...staleOutputUris])].map(
    (p) => vscode.Uri.file(p),
  );
  if (changedUris.length > 0 && decorationProvider) {
    decorationProvider.refresh(changedUris);
  }
  const staleChanged =
    prevStageNames.size !== staleStageNames.size ||
    [...staleStageNames].some((n) => !prevStageNames.has(n)) ||
    // The set of stale stages can be unchanged while *what* is stale about them
    // changes (e.g. a different input edited), so compare the details too.
    JSON.stringify(prevDetails) !== JSON.stringify(staleStageDetails);
  if (staleChanged) {
    renderSidebarFromState();
  }
}

// Apply a fresh set of running stage names (re-rendering only on change).
function applyRunningStages(freshRunning: Set<string>): void {
  const changed =
    freshRunning.size !== runningStageNames.size ||
    [...freshRunning].some((n) => !runningStageNames.has(n));
  if (!changed) {
    return;
  }
  runningStageNames.clear();
  for (const n of freshRunning) {
    runningStageNames.add(n);
  }
  renderSidebarFromState();
}

// True while a poll loop is active, so refreshes/lock events don't start a
// second loop. The loop runs only while a pipeline run is in progress (when
// `calkit status` takes the cheap, lock-free path), plus one final check that
// recomputes staleness once the run finishes.
let runStatusPolling = false;
// Ignore rwlock file-watcher events for a short window around our own status
// call: the not-running status path itself takes the DVC lock (touching
// rwlock), which would otherwise re-trigger the watcher into an endless poll.
let suppressRwlockUntil = 0;
const RUN_STATUS_POLL_INTERVAL_MS = 2500;

async function pollPipelineRunStatus(
  context: vscode.ExtensionContext,
): Promise<void> {
  const workspaceRoot = getWorkspaceRoot();
  if (!workspaceRoot) {
    runStatusPolling = false;
    return;
  }
  let running = false;
  try {
    suppressRwlockUntil = Date.now() + 5000;
    const { stdout } = await execFileAsync(
      "calkit",
      ["status", "--json", "-c", "pipeline"],
      { cwd: workspaceRoot, timeout: 60_000 },
    );
    suppressRwlockUntil = Date.now() + 5000;
    const status = JSON.parse(stdout) as {
      pipeline?: {
        running?: boolean;
        running_stages?: string[];
        stale_stage_names?: string[];
        stale_stages?: Record<string, StaleStageDetail>;
        errors?: string[];
      };
    };
    const pipeline = status?.pipeline ?? {};
    running = pipeline.running === true;
    if (running) {
      // While a run holds the lock, calkit can't compute staleness, so only
      // update the spinners and keep the previous stale badges. An iterate_over
      // sweep reports its expanded DVC items (e.g. "benchmark@zdt1"); the
      // sidebar keys stages by the base name, so collapse "stage@item" back to
      // "stage" to drive the parent stage's spinner, as with a stage compiling
      // made for one, e.g., "benchmark/detect-inputs". A subproject's stages
      // come back as DVC addresses, named here as they are when stale.
      applyRunningStages(
        new Set(
          (pipeline.running_stages ?? []).map((name) =>
            getCalkitStageName(stageNameFromDvcAddress(name)),
          ),
        ),
      );
    } else if (pipeline.errors?.length) {
      // Staleness couldn't be worked out, e.g., while another status check
      // holds DVC's lock, so the previous stale badges are kept
      applyRunningStages(new Set());
      log(`Pipeline status unavailable: ${pipeline.errors.join("; ")}`);
    } else {
      applyRunningStages(new Set());
      // Stale iterate_over items are likewise reported per expansion
      // ("benchmark@zdt1"); collapse to the base stage so the sidebar badge
      // and stale-output decorations match.
      applyStaleStages(
        workspaceRoot,
        new Set(
          (pipeline.stale_stage_names ?? []).map((name) =>
            getCalkitStageName(name),
          ),
        ),
        collapseStaleStageDetails(pipeline.stale_stages ?? {}),
      );
    }
  } catch (error) {
    log(`Pipeline status check failed: ${String(error)}`);
  }
  if (running) {
    setTimeout(
      () => void pollPipelineRunStatus(context),
      RUN_STATUS_POLL_INTERVAL_MS,
    );
  } else {
    runStatusPolling = false;
  }
}

// Each question's status from `calkit check questions`, shown in the sidebar.
// It reads Git history, so it runs in the background, one at a time, with a
// request made while one runs queued to run after it, and only when what it
// reads has changed, unless forced.
let questionChecksRunning = false;
let questionChecksQueued = false;
let questionChecksForced = false;
let questionChecksInputs: string | undefined;

async function refreshQuestionChecks(
  workspaceRoot: string,
  force = false,
): Promise<void> {
  questionChecksForced ||= force;
  if (questionChecksRunning) {
    questionChecksQueued = true;
    return;
  }
  questionChecksRunning = true;
  try {
    do {
      questionChecksQueued = false;
      const questions = currentCalkitConfig?.questions ?? [];
      if (!questions.length) {
        sidebarProvider?.setQuestionChecks([]);
        continue;
      }
      // What the check reads: the commit, and each project's calkit.yaml,
      // dvc.lock, and evidence
      let head = "";
      try {
        ({ stdout: head } = await execFileAsync("git", ["rev-parse", "HEAD"], {
          cwd: workspaceRoot,
        }));
      } catch {
        // No commits yet
      }
      const paths = [
        ...new Set(currentQuestionOrigins.map((o) => o.dir)),
      ].flatMap((dir) =>
        ["calkit.yaml", "dvc.lock"].map((f) => path.join(dir, f)),
      );
      questions.forEach((q, n) => {
        const dir = currentQuestionOrigins[n]?.dir ?? ".";
        for (const ev of typeof q === "string" ? [] : q.evidence ?? []) {
          if (ev.path) {
            paths.push(path.join(dir, ev.path));
          }
        }
      });
      const mtimes = await Promise.all(
        paths.map((p) =>
          fs.promises.stat(path.join(workspaceRoot, p)).then(
            (stat) => stat.mtimeMs,
            () => 0,
          ),
        ),
      );
      const inputs = JSON.stringify([head.trim(), paths, mtimes]);
      if (!questionChecksForced && inputs === questionChecksInputs) {
        continue;
      }
      questionChecksForced = false;
      questionChecksInputs = inputs;
      let stdout = "";
      try {
        suppressRwlockUntil = Date.now() + 5000;
        // Without the pipeline, since the sidebar already knows which stages
        // are stale and asking DVC is the slow part
        ({ stdout } = await execFileAsync(
          "calkit",
          ["check", "questions", "--json", "--no-pipeline"],
          { cwd: workspaceRoot, timeout: 120_000, maxBuffer: 32 * 1024 * 1024 },
        ));
      } catch (error) {
        // It exits nonzero when a question fails, with the report still on
        // stdout; with no report, e.g., an older CLI, questions show no status
        stdout = String((error as { stdout?: unknown }).stdout ?? "");
        if (!stdout.trim()) {
          log(`Question check failed: ${String(error)}`);
        }
      } finally {
        suppressRwlockUntil = Date.now() + 5000;
      }
      sidebarProvider?.setQuestionChecks(
        alignQuestionChecks(
          parseQuestionChecks(stdout),
          currentQuestionOrigins,
        ),
      );
    } while (questionChecksQueued);
  } finally {
    questionChecksRunning = false;
  }
}

// Run a status check (and, while a run is in progress, a poll loop that drives
// the running spinners until it finishes). When idle, the single check doubles
// as the staleness refresh. No-op if a loop is already active.
function ensureRunStatusPolling(context: vscode.ExtensionContext): void {
  if (runStatusPolling) {
    return;
  }
  runStatusPolling = true;
  void pollPipelineRunStatus(context);
}

function getNonce(): string {
  const chars =
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789";
  return Array.from(
    { length: 32 },
    () => chars[Math.floor(Math.random() * chars.length)],
  ).join("");
}

async function getDagMermaid(
  workspaceRoot: string,
): Promise<string | undefined> {
  try {
    const { stdout } = await execFileAsync(
      "calkit",
      ["dvc", "dag", "--mermaid"],
      { cwd: workspaceRoot, timeout: 15_000 },
    );
    return stdout.trim();
  } catch {
    return undefined;
  }
}

function showDagPanel(
  context: vscode.ExtensionContext,
  workspaceRoot: string,
): void {
  const nonce = getNonce();
  const panel = vscode.window.createWebviewPanel(
    "calkit.dag",
    "Pipeline DAG",
    vscode.ViewColumn.Active,
    { enableScripts: true },
  );
  context.subscriptions.push(panel);
  panel.webview.html = buildDagHtml(nonce);
  getDagMermaid(workspaceRoot)
    .then((mermaid) => {
      void panel.webview.postMessage({
        command: "dagReady",
        mermaid: mermaid ?? null,
      });
    })
    .catch(() => {
      void panel.webview.postMessage({ command: "dagReady", mermaid: null });
    });
}

function buildDagHtml(nonce: string): string {
  return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-${nonce}' https://cdn.jsdelivr.net; style-src 'unsafe-inline'; img-src data: blob:;">
<title>Pipeline DAG</title>
<style>
  body { font-family: var(--vscode-font-family); font-size: var(--vscode-font-size); color: var(--vscode-foreground); padding: 16px; margin: 0; display: flex; flex-direction: column; height: 100vh; box-sizing: border-box; }
  #toolbar { display: flex; align-items: center; gap: 8px; margin-bottom: 8px; flex-shrink: 0; }
  h1 { font-size: 1.2em; margin: 0; flex: 1; }
  button { background: var(--vscode-button-background); color: var(--vscode-button-foreground); border: none; padding: 3px 8px; cursor: pointer; border-radius: 2px; font-size: 1em; }
  button:hover { background: var(--vscode-button-hoverBackground); }
  #zoom-label { font-size: 0.85em; color: var(--vscode-descriptionForeground); min-width: 3em; text-align: right; }
  #viewport { flex: 1; overflow: auto; cursor: grab; user-select: none; }
  #viewport.dragging { cursor: grabbing; }
  #canvas { display: inline-block; transform-origin: 0 0; }
  #dag-error { color: var(--vscode-descriptionForeground); font-style: italic; }
  .spinner { width: 18px; height: 18px; border: 2px solid var(--vscode-foreground); border-top-color: transparent; border-radius: 50%; animation: spin 0.7s linear infinite; margin-top: 20px; }
  @keyframes spin { to { transform: rotate(360deg); } }
</style>
</head>
<body>
<div id="toolbar">
  <h1>Pipeline DAG</h1>
  <button id="btn-zoom-out" title="Zoom out">−</button>
  <span id="zoom-label">100%</span>
  <button id="btn-zoom-in" title="Zoom in">+</button>
  <button id="btn-reset" title="Reset zoom">Reset</button>
</div>
<div id="viewport"><div id="canvas"><div class="spinner"></div></div></div>
<script nonce="${nonce}" src="https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.min.js"></script>
<script nonce="${nonce}">
  const isDark = document.body.classList.contains('vscode-dark') || document.body.classList.contains('vscode-high-contrast');
  mermaid.initialize({ startOnLoad: false, theme: isDark ? 'dark' : 'default' });

  let scale = 1;
  const viewport = document.getElementById('viewport');
  const canvas = document.getElementById('canvas');
  const zoomLabel = document.getElementById('zoom-label');

  function applyZoom() {
    canvas.style.transform = 'scale(' + scale + ')';
    zoomLabel.textContent = Math.round(scale * 100) + '%';
  }
  function zoomBy(delta, originX, originY) {
    const prev = scale;
    scale = Math.min(4, Math.max(0.1, scale * (1 + delta)));
    if (originX !== undefined) {
      // Adjust scroll so zoom is centered on cursor
      viewport.scrollLeft = (viewport.scrollLeft + originX) * (scale / prev) - originX;
      viewport.scrollTop  = (viewport.scrollTop  + originY) * (scale / prev) - originY;
    }
    applyZoom();
  }

  document.getElementById('btn-zoom-in').addEventListener('click', function() { zoomBy(0.2); });
  document.getElementById('btn-zoom-out').addEventListener('click', function() { zoomBy(-0.2); });
  document.getElementById('btn-reset').addEventListener('click', function() { scale = 1; applyZoom(); });

  viewport.addEventListener('wheel', function(e) {
    e.preventDefault();
    const rect = viewport.getBoundingClientRect();
    const ox = e.clientX - rect.left;
    const oy = e.clientY - rect.top;
    zoomBy(e.deltaY < 0 ? 0.1 : -0.1, ox, oy);
  }, { passive: false });

  // Pan by drag
  let dragStart = null;
  let scrollStart = null;
  viewport.addEventListener('mousedown', function(e) {
    if (e.button !== 0) { return; }
    dragStart = { x: e.clientX, y: e.clientY };
    scrollStart = { left: viewport.scrollLeft, top: viewport.scrollTop };
    viewport.classList.add('dragging');
  });
  window.addEventListener('mousemove', function(e) {
    if (!dragStart) { return; }
    viewport.scrollLeft = scrollStart.left - (e.clientX - dragStart.x);
    viewport.scrollTop  = scrollStart.top  - (e.clientY - dragStart.y);
  });
  window.addEventListener('mouseup', function() {
    dragStart = null;
    viewport.classList.remove('dragging');
  });

  window.addEventListener('message', function(event) {
    const msg = event.data;
    if (msg.command !== 'dagReady') { return; }
    if (!msg.mermaid) {
      canvas.innerHTML = '<span id="dag-error">Pipeline diagram unavailable.</span>';
      return;
    }
    canvas.innerHTML = '<div class="mermaid"></div>';
    const el = canvas.querySelector('.mermaid');
    el.textContent = msg.mermaid;
    mermaid.run({ nodes: [el] }).catch(function(err) {
      canvas.innerHTML = '<span id="dag-error">Could not render diagram: ' + String(err) + '</span>';
    });
  });
</script>
</body>
</html>`;
}

/**
 * Record a figure or dataset as created by whoever Git commits as, e.g.,
 * drawn or measured by them, asking for an email if Git has none.
 */
async function markCreatedByMe(
  projectDir: string,
  artifactKind: "figure" | "dataset",
  relPath: string,
): Promise<boolean> {
  const getGitConfig = async (key: string): Promise<string> => {
    try {
      const { stdout } = await execFileAsync("git", ["config", key], {
        cwd: projectDir,
      });
      return stdout.trim();
    } catch {
      return "";
    }
  };
  const name = await getGitConfig("user.name");
  const email =
    (await getGitConfig("user.email")) ||
    (await vscode.window.showInputBox({
      title: "Created by me",
      prompt: "Your email",
      validateInput: (v) => (v.includes("@") ? undefined : "Not an email"),
    }));
  if (!email) {
    return false;
  }
  try {
    await execFileAsync(
      "calkit",
      [
        "update",
        artifactKind,
        relPath,
        "--created-by-email",
        email,
        ...(name ? ["--created-by-name", name] : []),
      ],
      { cwd: projectDir },
    );
  } catch (err) {
    const stderr = (err as { stderr?: string }).stderr;
    void vscode.window.showErrorMessage(
      stderr?.trim().replace(/^Error: /, "") ||
        `Failed to update ${artifactKind}: ${String(err)}`,
    );
    return false;
  }
  void vscode.window.showInformationMessage(
    `Marked '${path.basename(relPath)}' as created by ${name || email}`,
  );
  return true;
}

async function defineProvenance(
  context: vscode.ExtensionContext,
  workspaceRoot: string,
  fileUri: vscode.Uri,
): Promise<void> {
  const relPath = path
    .relative(workspaceRoot, fileUri.fsPath)
    .replace(/\\/g, "/");
  const ext = path.extname(fileUri.fsPath).toLowerCase();
  const isNotebook = ext === NOTEBOOK_EXTENSION;
  const artifactKind: "figure" | "dataset" = DATASET_EXTENSIONS.has(ext)
    ? "dataset"
    : "figure";

  const choiceStage = "$(play) Produced by a script or notebook";
  const choiceImported = "$(cloud-download) Imported from an external source";
  const choiceCreated =
    artifactKind === "dataset"
      ? "$(person) Collected or measured by me"
      : "$(person) Drawn or made by me";
  const notebookChoiceStage =
    "$(play) Run this notebook and record as a pipeline stage";

  const picked = await vscode.window.showQuickPick(
    isNotebook
      ? [notebookChoiceStage, choiceImported]
      : [choiceStage, choiceImported, choiceCreated],
    {
      title: `Define source for ${path.basename(fileUri.fsPath)}`,
      placeHolder: "How is this file produced?",
    },
  );
  if (!picked) {
    return;
  }

  if (picked === choiceCreated) {
    await markCreatedByMe(workspaceRoot, artifactKind, relPath);
    return;
  }

  if (picked === choiceImported) {
    const source = await vscode.window.showInputBox({
      title: "Mark as Imported",
      prompt: "Where was this file imported from?",
      placeHolder:
        "URL, DOI, Git repo, someone/some-project/path, or a description",
    });
    if (!source) {
      return;
    }
    try {
      await execFileAsync(
        "calkit",
        ["update", artifactKind, relPath, "--imported-from", source],
        { cwd: workspaceRoot },
      );
    } catch (err) {
      void vscode.window.showErrorMessage(
        `Failed to update ${artifactKind}: ${String(err)}`,
      );
      return;
    }
    void vscode.window.showInformationMessage(
      `Marked '${path.basename(fileUri.fsPath)}' as imported from '${source}'.`,
    );
    return;
  }

  // "Produced by script/notebook" path — open the stage editor
  await showStageEditor(
    context,
    workspaceRoot,
    isNotebook ? undefined : relPath,
    isNotebook ? relPath : undefined,
    undefined,
    undefined,
    isNotebook ? undefined : artifactKind,
  );
}

const SOURCE_GLOB = "**/*.{py,ipynb,R,jl,m,tex}";
const SOURCE_EXCLUDE =
  "**/{.calkit,.dvc,node_modules,.git,__pycache__,.ipynb_checkpoints}/**";
const ALL_FILES_EXCLUDE = "**/{.*}/**";

const KIND_BY_EXT: Record<string, string> = {
  ".ipynb": "jupyter-notebook",
  ".py": "script",
  ".R": "script",
  ".jl": "script",
  ".m": "script",
  ".tex": "latex",
};

// Repo-relative paths of files Git does not ignore (tracked plus untracked but
// not gitignored). Used to keep gitignored files — e.g. scripts inside a
// virtualenv — out of the stage source suggestions. Returns undefined when the
// listing fails (not a Git repo, git unavailable) so callers fall back to
// showing everything.
async function getGitVisibleFiles(
  workspaceRoot: string,
): Promise<Set<string> | undefined> {
  try {
    const { stdout } = await execFileAsync(
      "git",
      ["ls-files", "--cached", "--others", "--exclude-standard", "-z"],
      { cwd: workspaceRoot, maxBuffer: 64 * 1024 * 1024, timeout: 30_000 },
    );
    return new Set(
      stdout
        .split("\0")
        .filter((p) => p.length > 0)
        .map((p) => p.replace(/\\/g, "/")),
    );
  } catch {
    return undefined;
  }
}

// The workspaceRoot here is the project the stage is in, which is a
// subproject's directory when editing one of its stages.
async function showStageEditor(
  context: vscode.ExtensionContext,
  workspaceRoot: string,
  prefillOutput?: string,
  prefillSource?: string,
  editStageName?: string,
  existingStage?: import("./types").PipelineStage,
  artifactKind?: "figure" | "dataset",
): Promise<void> {
  const nonce = getNonce();
  const [sourceUris, allUris, gitVisibleFiles, projectConfig] =
    await Promise.all([
      vscode.workspace.findFiles(SOURCE_GLOB, SOURCE_EXCLUDE),
      vscode.workspace.findFiles("**/*", ALL_FILES_EXCLUDE),
      getGitVisibleFiles(workspaceRoot),
      readCalkitConfig(workspaceRoot),
    ]);
  const toProjectRelative = (u: vscode.Uri): string =>
    path.relative(workspaceRoot, u.fsPath).replace(/\\/g, "/");
  // Don't suggest gitignored source files (e.g. scripts inside a venv). When
  // the Git listing is unavailable, keep everything.
  const workspaceFiles = sourceUris
    .map(toProjectRelative)
    .filter((rel) => !rel.startsWith("../"))
    .filter((rel) => !gitVisibleFiles || gitVisibleFiles.has(rel))
    .sort();
  // Outputs are left unfiltered: a stage output may legitimately be a
  // DVC-tracked (and therefore gitignored) file.
  const allProjectFiles = allUris
    .map(toProjectRelative)
    .filter((rel) => !rel.startsWith("../"))
    .sort();
  // The calkit run terminal is shared, so it opens at the root and a
  // subproject's commands say where to run
  const terminalCwd = getWorkspaceRoot() ?? workspaceRoot;
  const calkitCmd = path.relative(terminalCwd, workspaceRoot)
    ? `calkit -C ${shQuote(workspaceRoot)}`
    : "calkit";
  const envs = projectConfig?.environments ?? {};
  const envEntries = Object.entries(envs).map(([name, env]) => ({
    name,
    kind: typeof env.kind === "string" ? env.kind : "",
  }));

  const isEdit = editStageName !== undefined;
  const panel = vscode.window.createWebviewPanel(
    "calkit.stageEditor",
    isEdit ? `Edit Stage: ${editStageName}` : "New Pipeline Stage",
    vscode.ViewColumn.Active,
    { enableScripts: true },
  );
  context.subscriptions.push(panel);
  panel.webview.html = buildStageEditorHtml(
    nonce,
    workspaceFiles,
    allProjectFiles,
    envEntries,
    prefillOutput,
    prefillSource,
    editStageName,
    existingStage,
  );

  panel.webview.onDidReceiveMessage(
    async (msg: {
      command: string;
      stageName: string;
      source: string;
      environment: string;
      output: string;
      outputStorage: string;
      inputs: string[];
      outputs: { path: string; storage: "dvc" | "git" }[];
      andRun: boolean;
    }) => {
      if (msg.command === "create") {
        const args: string[] = [];
        if (msg.environment) {
          args.push("-e", msg.environment);
        }
        if (msg.stageName) {
          args.push("--stage", msg.stageName);
        }
        for (const i of msg.inputs ?? []) {
          if (i) {
            args.push("-i", i);
          }
        }
        // calkit xr only supports DVC-tracked outputs (-o); Git-tracked
        // outputs are applied afterward via `calkit update stage`.
        const dvcOuts = (msg.outputs ?? [])
          .filter((o) => o.storage !== "git")
          .map((o) => o.path)
          .filter(Boolean);
        const gitOuts = (msg.outputs ?? [])
          .filter((o) => o.storage === "git")
          .map((o) => o.path)
          .filter(Boolean);
        for (const o of dvcOuts) {
          args.push("-o", o);
        }
        if (gitOuts.length > 0 && !msg.stageName) {
          void vscode.window.showErrorMessage(
            "A stage name is required to record Git-tracked outputs.",
          );
          return;
        }
        args.push(msg.source);
        // Link artifact → stage in calkit.yaml before running xr so both writes don't race
        if (artifactKind && prefillOutput && msg.stageName) {
          await execFileAsync(
            "calkit",
            ["update", artifactKind, prefillOutput, "--stage", msg.stageName],
            { cwd: workspaceRoot },
          ).catch((err: unknown) => {
            void vscode.window.showErrorMessage(
              `Failed to link ${artifactKind} to stage: ${String(err)}`,
            );
          });
        }
        const terminal = getOrCreateTerminal("calkit: run", terminalCwd);
        terminal.show();
        let cmd = `${calkitCmd} xr ${args.map(shQuote).join(" ")}`;
        if (gitOuts.length > 0) {
          const gitOutArgs = ["update", "stage", msg.stageName];
          for (const o of gitOuts) {
            gitOutArgs.push("--set-outputs-git", o);
          }
          cmd += ` && ${calkitCmd} ${gitOutArgs.map(shQuote).join(" ")}`;
        }
        terminal.sendText(cmd);
        void panel.dispose();
      } else if (msg.command === "save" && editStageName) {
        const updateArgs: string[] = ["update", "stage", editStageName];
        if (msg.environment !== undefined) {
          updateArgs.push("--environment", msg.environment);
        }
        for (const i of msg.inputs) {
          updateArgs.push("--set-inputs", i);
        }
        if (msg.inputs.length === 0) {
          updateArgs.push("--set-inputs", "");
        }
        const dvcOuts = msg.outputs
          .filter((o) => o.storage !== "git")
          .map((o) => o.path);
        const gitOuts = msg.outputs
          .filter((o) => o.storage === "git")
          .map((o) => o.path);
        for (const o of dvcOuts) {
          updateArgs.push("--set-outputs", o);
        }
        if (dvcOuts.length === 0) {
          updateArgs.push("--set-outputs", "");
        }
        for (const o of gitOuts) {
          updateArgs.push("--set-outputs-git", o);
        }
        if (gitOuts.length === 0) {
          updateArgs.push("--set-outputs-git", "");
        }
        void execFileAsync("calkit", updateArgs, { cwd: workspaceRoot })
          .then(() => {
            if (msg.andRun) {
              const terminal = getOrCreateTerminal("calkit: run", terminalCwd);
              terminal.show();
              terminal.sendText(`${calkitCmd} run ${shQuote(editStageName)}`);
            }
            void panel.dispose();
          })
          .catch((err: unknown) => {
            void vscode.window.showErrorMessage(
              `Failed to update stage: ${String(err)}`,
            );
          });
      }
    },
    undefined,
    context.subscriptions,
  );
}

function buildStageEditorHtml(
  nonce: string,
  workspaceFiles: string[],
  allProjectFiles: string[],
  envEntries: { name: string; kind: string }[],
  prefillOutput?: string,
  prefillSource?: string,
  editStageName?: string,
  existingStage?: import("./types").PipelineStage,
): string {
  const isEdit = editStageName !== undefined;
  const existingEnv =
    typeof existingStage?.environment === "string"
      ? existingStage.environment
      : "";
  const existingInputs = Array.isArray(existingStage?.inputs)
    ? (existingStage.inputs as string[]).filter((i) => typeof i === "string")
    : [];
  type OutputEntry = { path: string; storage: "dvc" | "git" };
  const existingOutputs: OutputEntry[] = Array.isArray(existingStage?.outputs)
    ? (
        existingStage.outputs as (string | { path: string; storage?: string })[]
      ).map((o) =>
        typeof o === "string"
          ? { path: o, storage: "dvc" as const }
          : {
              path: o.path,
              storage: (o.storage === "git" ? "git" : "dvc") as "dvc" | "git",
            },
      )
    : prefillOutput
    ? [{ path: prefillOutput, storage: "dvc" as const }]
    : [];

  // Source info for edit mode
  const sourceFile =
    typeof existingStage?.notebook_path === "string"
      ? existingStage.notebook_path
      : typeof existingStage?.script_path === "string"
      ? existingStage.script_path
      : typeof existingStage?.target_path === "string"
      ? existingStage.target_path
      : "";
  const stageKind =
    typeof existingStage?.kind === "string" ? existingStage.kind : "";

  const sourceOptions = workspaceFiles
    .map(
      (f) =>
        `<option value="${escHtml(f)}"${
          f === prefillSource ? " selected" : ""
        }>${escHtml(f)}</option>`,
    )
    .join("\n");
  const envOptions = [
    `<option value=""${!existingEnv ? " selected" : ""}>${
      isEdit ? "— none —" : "Detect automatically"
    }</option>`,
    ...envEntries.map(
      (e) =>
        `<option value="${escHtml(e.name)}"${
          e.name === existingEnv ? " selected" : ""
        }>${escHtml(e.name)}${e.kind ? ` (${escHtml(e.kind)})` : ""}</option>`,
    ),
    // Keep one that isn't listed, e.g., a nested slurm:uv env, rather than
    // silently dropping it
    ...(existingEnv && !envEntries.some((e) => e.name === existingEnv)
      ? [
          `<option value="${escHtml(existingEnv)}" selected>${escHtml(
            existingEnv,
          )}</option>`,
        ]
      : []),
    `<option value="__new__">New environment (enter spec path below)…</option>`,
  ].join("\n");

  const inputsJson = JSON.stringify(existingInputs);
  const outputsJson = JSON.stringify(existingOutputs); // [{path, storage}]

  const createSection = !isEdit
    ? `
<div class="field">
  <label>Source file</label>
  <select id="source">${sourceOptions}</select>
  <div id="kind-hint"></div>
</div>
<div class="field">
  <label>Stage name</label>
  <input id="stage-name" type="text" placeholder="Auto-generated if blank" />
</div>`
    : `
<div class="field">
  <label>Stage</label>
  <div class="info-row">${escHtml(editStageName ?? "")}</div>
</div>
${
  stageKind
    ? `<div class="field"><label>Kind</label><div class="info-row">${escHtml(
        stageKind,
      )}</div></div>`
    : ""
}
${
  sourceFile
    ? `<div class="field"><label>Source</label><div class="info-row">${escHtml(
        sourceFile,
      )}</div></div>`
    : ""
}`;

  const buttons = !isEdit
    ? `<button id="btn-create">Create Stage &amp; Run</button>`
    : `<button id="btn-save">Save</button> <button id="btn-save-run" style="margin-left:8px">Save &amp; Run</button>`;

  return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-${nonce}'; style-src 'unsafe-inline';">
<title>${isEdit ? "Edit Stage" : "New Pipeline Stage"}</title>
<style>
  body { font-family: var(--vscode-font-family); font-size: var(--vscode-font-size); color: var(--vscode-foreground); padding: 20px; max-width: 580px; }
  h1 { font-size: 1.2em; margin-bottom: 18px; }
  .field { margin-bottom: 14px; }
  label { display: block; margin-bottom: 4px; font-weight: 600; color: var(--vscode-descriptionForeground); font-size: 0.85em; text-transform: uppercase; letter-spacing: 0.04em; }
  input, select { width: 100%; box-sizing: border-box; background: var(--vscode-input-background); color: var(--vscode-input-foreground); border: 1px solid var(--vscode-input-border, #555); padding: 5px 8px; font-size: 1em; font-family: inherit; border-radius: 2px; }
  input:focus, select:focus { outline: 1px solid var(--vscode-focusBorder); border-color: var(--vscode-focusBorder); }
  .info-row { padding: 4px 0; color: var(--vscode-foreground); opacity: 0.8; }
  #kind-hint { font-size: 0.8em; color: var(--vscode-descriptionForeground); margin-top: 3px; height: 1.2em; }
  #new-env-row { margin-top: 6px; display: none; }
  .list-section { border: 1px solid var(--vscode-input-border, #555); border-radius: 2px; padding: 6px 8px; }
  .list-item { display: flex; gap: 6px; margin-bottom: 4px; align-items: center; position: relative; }
  .list-item input { flex: 1; min-width: 0; }
  .remove-btn { background: none; border: none; color: var(--vscode-descriptionForeground); cursor: pointer; font-size: 1.1em; padding: 2px 4px; margin-top: 0; flex-shrink: 0; }
  .remove-btn:hover { color: var(--vscode-foreground); }
  .add-btn { background: none; border: none; color: var(--vscode-textLink-foreground); cursor: pointer; font-size: 0.9em; padding: 2px 0; margin-top: 4px; }
  .add-btn:hover { text-decoration: underline; }
  .actions { margin-top: 20px; }
  button { background: var(--vscode-button-background); color: var(--vscode-button-foreground); border: none; padding: 7px 18px; cursor: pointer; font-size: 1em; border-radius: 2px; margin-top: 0; }
  button:hover { background: var(--vscode-button-hoverBackground); }
  .ac-wrap { position: relative; flex: 1; min-width: 0; }
  .ac-wrap input { width: 100%; box-sizing: border-box; }
  .ac-dropdown { position: absolute; top: 100%; left: 0; right: 0; z-index: 100; background: var(--vscode-input-background); border: 1px solid var(--vscode-focusBorder); list-style: none; margin: 0; padding: 0; max-height: 180px; overflow-y: auto; }
  .ac-dropdown li { padding: 4px 8px; cursor: pointer; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .ac-dropdown li:hover, .ac-dropdown li.ac-sel { background: var(--vscode-list-hoverBackground); }
</style>
</head>
<body>
<h1>${
    isEdit
      ? `Edit Stage: ${escHtml(editStageName ?? "")}`
      : "New Pipeline Stage"
  }</h1>
${createSection}
<div class="field">
  <label>Environment</label>
  <select id="env">${envOptions}</select>
  <div id="new-env-row">
    <input id="new-env-path" type="text" placeholder="e.g. pyproject.toml, environment.yml, Dockerfile" />
  </div>
</div>
<div class="field">
  <label>Inputs</label>
  <div class="list-section">
    <div id="inputs-list"></div>
    <button class="add-btn" id="add-input">+ Add input</button>
  </div>
</div>
<div class="field">
  <label>Outputs</label>
  <div class="list-section">
    <div id="outputs-list"></div>
    <button class="add-btn" id="add-output">+ Add output</button>
  </div>
</div>
<div class="actions">${buttons}</div>
<script nonce="${nonce}">
  const vscode = acquireVsCodeApi();
  const kindByExt = ${JSON.stringify(KIND_BY_EXT)};
  const isEdit = ${JSON.stringify(isEdit)};
  const allProjectFiles = ${JSON.stringify(allProjectFiles)};

  function getKind(filePath) {
    const dot = filePath.lastIndexOf('.');
    return dot >= 0 ? (kindByExt[filePath.slice(dot)] ?? 'script') : '';
  }
  function slugify(s) {
    return s.replace(/[^a-zA-Z0-9]+/g, '-').replace(/^-|-$/g, '').toLowerCase();
  }
  function attachAutocomplete(inp) {
    let dropdown = null;
    let selIdx = -1;
    function close() {
      if (dropdown) { dropdown.remove(); dropdown = null; }
      selIdx = -1;
    }
    function open(items) {
      close();
      if (!items.length) return;
      dropdown = document.createElement('ul');
      dropdown.className = 'ac-dropdown';
      items.forEach(function(text, i) {
        const li = document.createElement('li');
        li.textContent = text;
        li.addEventListener('mousedown', function(e) {
          e.preventDefault();
          inp.value = text;
          close();
        });
        dropdown.appendChild(li);
      });
      inp.closest('.ac-wrap').appendChild(dropdown);
    }
    function highlight(idx) {
      if (!dropdown) return;
      const items = dropdown.querySelectorAll('li');
      items.forEach(function(li, i) { li.classList.toggle('ac-sel', i === idx); });
      if (idx >= 0 && items[idx]) items[idx].scrollIntoView({ block: 'nearest' });
    }
    inp.addEventListener('input', function() {
      const val = inp.value.toLowerCase();
      const filtered = allProjectFiles.filter(function(f) { return f.toLowerCase().includes(val); }).slice(0, 30);
      open(filtered);
      selIdx = -1;
    });
    inp.addEventListener('keydown', function(e) {
      if (!dropdown) {
        if (e.key === 'ArrowDown') {
          e.preventDefault();
          const filtered = allProjectFiles.filter(function(f) { return f.toLowerCase().includes(inp.value.toLowerCase()); }).slice(0, 30);
          open(filtered);
          selIdx = 0;
          highlight(selIdx);
        }
        return;
      }
      const items = dropdown.querySelectorAll('li');
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        selIdx = Math.min(selIdx + 1, items.length - 1);
        highlight(selIdx);
      } else if (e.key === 'ArrowUp') {
        e.preventDefault();
        selIdx = Math.max(selIdx - 1, -1);
        highlight(selIdx);
      } else if (e.key === 'Enter' && selIdx >= 0) {
        e.preventDefault();
        inp.value = items[selIdx].textContent;
        close();
      } else if (e.key === 'Escape') {
        close();
      } else if (e.key === 'Tab') {
        if (selIdx >= 0) { inp.value = items[selIdx].textContent; }
        close();
      }
    });
    inp.addEventListener('blur', function() { setTimeout(close, 150); });
  }
  function makeListItem(listEl, value, withStorage) {
    const row = document.createElement('div');
    row.className = 'list-item';
    const wrap = document.createElement('div');
    wrap.className = 'ac-wrap';
    const inp = document.createElement('input');
    inp.type = 'text';
    inp.value = (withStorage ? value.path : value) || '';
    attachAutocomplete(inp);
    wrap.appendChild(inp);
    row.appendChild(wrap);
    if (withStorage) {
      const sel = document.createElement('select');
      sel.className = 'storage-sel';
      sel.style.width = 'auto';
      sel.style.flexShrink = '0';
      [['dvc', 'DVC'], ['git', 'Git']].forEach(function([s, label]) {
        const opt = document.createElement('option');
        opt.value = s;
        opt.textContent = label;
        if (s === (value.storage || 'dvc')) { opt.selected = true; }
        sel.appendChild(opt);
      });
      row.appendChild(sel);
    }
    const btn = document.createElement('button');
    btn.className = 'remove-btn';
    btn.textContent = '×';
    btn.title = 'Remove';
    btn.addEventListener('click', function() { row.remove(); });
    row.appendChild(btn);
    listEl.appendChild(row);
    return inp;
  }
  function getInputValues(listEl) {
    return Array.from(listEl.querySelectorAll('input')).map(function(i) { return i.value.trim(); }).filter(Boolean);
  }
  function getOutputValues(listEl) {
    return Array.from(listEl.querySelectorAll('.list-item')).map(function(row) {
      const path = row.querySelector('input').value.trim();
      const sel = row.querySelector('select.storage-sel');
      return path ? { path: path, storage: sel ? sel.value : 'dvc' } : null;
    }).filter(Boolean);
  }

  const inputsList = document.getElementById('inputs-list');
  const outputsList = document.getElementById('outputs-list');
  const envEl = document.getElementById('env');
  const newEnvRow = document.getElementById('new-env-row');
  const newEnvPath = document.getElementById('new-env-path');

  // Pre-populate lists
  ${inputsJson}.forEach(function(v) { makeListItem(inputsList, v, false); });
  ${outputsJson}.forEach(function(v) { makeListItem(outputsList, v, true); });

  document.getElementById('add-input').addEventListener('click', function() {
    const inp = makeListItem(inputsList, '', false);
    inp.focus();
  });
  document.getElementById('add-output').addEventListener('click', function() {
    const inp = makeListItem(outputsList, { path: '', storage: 'dvc' }, true);
    inp.focus();
  });

  envEl.addEventListener('change', function() {
    newEnvRow.style.display = envEl.value === '__new__' ? 'block' : 'none';
  });

  function resolvedEnv() {
    return envEl.value === '__new__' ? newEnvPath.value.trim() : envEl.value;
  }

  if (!isEdit) {
    const sourceEl = document.getElementById('source');
    const stageNameEl = document.getElementById('stage-name');
    const kindHint = document.getElementById('kind-hint');
    let stageNameEdited = false;

    function firstOutputPath() {
      const first = outputsList.querySelector('input');
      return first ? first.value.trim() : '';
    }
    function updateKindHint() {
      const kind = getKind(sourceEl.value);
      kindHint.textContent = kind ? 'Kind: ' + kind : '';
    }
    function updateStageName() {
      if (!stageNameEdited) {
        const out = firstOutputPath();
        stageNameEl.value = out
          ? slugify(out.replace(/\\.[^.]+$/, ''))
          : slugify(sourceEl.value.replace(/\\.[^.]+$/, ''));
      }
    }
    sourceEl.addEventListener('change', function() { updateKindHint(); updateStageName(); });
    outputsList.addEventListener('input', updateStageName);
    stageNameEl.addEventListener('input', function() { stageNameEdited = true; });
    updateKindHint();
    updateStageName();

    document.getElementById('btn-create').addEventListener('click', function() {
      if (!sourceEl.value) { return; }
      const outs = getOutputValues(outputsList);
      const primaryOut = outs.length > 0 ? outs[0] : null;
      vscode.postMessage({
        command: 'create',
        source: sourceEl.value,
        environment: resolvedEnv(),
        output: primaryOut ? primaryOut.path : '',
        outputStorage: primaryOut ? primaryOut.storage : 'dvc',
        stageName: stageNameEl.value.trim(),
        inputs: getInputValues(inputsList),
        outputs: outs,
        andRun: true,
      });
    });
  } else {
    function save(andRun) {
      vscode.postMessage({
        command: 'save',
        environment: resolvedEnv(),
        inputs: getInputValues(inputsList),
        outputs: getOutputValues(outputsList),
        andRun,
      });
    }
    document.getElementById('btn-save').addEventListener('click', function() { save(false); });
    document.getElementById('btn-save-run').addEventListener('click', function() { save(true); });
  }
</script>
</body>
</html>`;
}

function escHtml(s: string): string {
  return s
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

// ─── File history panel ───────────────────────────────────────────────────────

interface CommitInfo {
  hash: string;
  shortHash: string;
  subject: string;
  author: string;
  date: string;
}

function readGitFileAtRef(
  workspaceRoot: string,
  ref: string,
  filePath: string,
): Promise<Buffer> {
  return new Promise((resolve, reject) => {
    const chunks: Buffer[] = [];
    const proc = spawn("git", ["show", `${ref}:${filePath}`], {
      cwd: workspaceRoot,
    });
    proc.stdout.on("data", (chunk: Buffer) => chunks.push(chunk));
    proc.on("error", reject);
    proc.on("close", (code) => {
      if (code === 0) {
        resolve(Buffer.concat(chunks));
      } else {
        reject(new Error(`git show exited with code ${code}`));
      }
    });
  });
}

function extToMime(ext: string): string {
  const map: Record<string, string> = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".pdf": "application/pdf",
    ".html": "text/html",
    ".htm": "text/html",
  };
  return map[ext.toLowerCase()] ?? "application/octet-stream";
}

async function getGitHistory(
  workspaceRoot: string,
  filePath: string,
): Promise<CommitInfo[]> {
  try {
    const { stdout } = await execFileAsync(
      "git",
      [
        "log",
        "--follow",
        "-n",
        "50",
        "--format=%H|%h|%s|%an|%ai",
        "--",
        filePath,
      ],
      { cwd: workspaceRoot },
    );
    return stdout
      .trim()
      .split("\n")
      .filter(Boolean)
      .map((line) => {
        const [hash, shortHash, ...rest] = line.split("|");
        const subject = rest.slice(0, -2).join("|");
        const author = rest[rest.length - 2];
        const date = rest[rest.length - 1];
        return { hash, shortHash, subject, author, date };
      });
  } catch {
    return [];
  }
}

async function openFileHistoryPanel(
  context: vscode.ExtensionContext,
  workspaceRoot: string,
  filePath: string,
): Promise<void> {
  const ext = path.extname(filePath).toLowerCase();
  const mime = extToMime(ext);
  const absPath = path.join(workspaceRoot, filePath);

  const panel = vscode.window.createWebviewPanel(
    "calkit.fileHistory",
    `History: ${path.basename(filePath)}`,
    vscode.ViewColumn.Active,
    { enableScripts: true },
  );
  context.subscriptions.push(panel);

  const nonce = getNonce();
  const history = await getGitHistory(workspaceRoot, filePath);

  // Load current HEAD content from disk
  let headDataUri = "";
  try {
    const buf = await import("node:fs/promises").then((fs) =>
      fs.readFile(absPath),
    );
    headDataUri = `data:${mime};base64,${buf.toString("base64")}`;
  } catch {
    // file may not exist on disk yet
  }

  panel.webview.html = buildFileHistoryHtml(
    nonce,
    filePath,
    ext,
    mime,
    history,
    headDataUri,
  );

  panel.webview.onDidReceiveMessage(
    async (msg: { command: string; ref: string }) => {
      if (msg.command !== "getContent") {
        return;
      }
      let dataUri = "";
      try {
        const buf = await readGitFileAtRef(workspaceRoot, msg.ref, filePath);
        dataUri = `data:${mime};base64,${buf.toString("base64")}`;
      } catch {
        // file may not exist at this ref (e.g. DVC-tracked)
        try {
          const dvcBuf = await readGitFileAtRef(
            workspaceRoot,
            msg.ref,
            `${filePath}.dvc`,
          );
          void panel.webview.postMessage({
            command: "contentError",
            ref: msg.ref,
            reason: `DVC-tracked file. Pointer at this commit:\n${dvcBuf
              .toString("utf8")
              .trim()}`,
          });
          return;
        } catch {
          void panel.webview.postMessage({
            command: "contentError",
            ref: msg.ref,
            reason: "File not found in git at this commit.",
          });
          return;
        }
      }
      void panel.webview.postMessage({
        command: "content",
        ref: msg.ref,
        dataUri,
      });
    },
    undefined,
    context.subscriptions,
  );
}

function buildFileHistoryHtml(
  nonce: string,
  filePath: string,
  ext: string,
  _mime: string,
  history: CommitInfo[],
  headDataUri: string,
): string {
  const isImage =
    ext === ".png" ||
    ext === ".jpg" ||
    ext === ".jpeg" ||
    ext === ".gif" ||
    ext === ".svg";
  const isPdf = ext === ".pdf";
  const isHtml = ext === ".html" || ext === ".htm";
  const isRenderable = isImage || isPdf || isHtml;

  const historyJson = JSON.stringify(history);

  return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data: blob:; frame-src data: blob:; object-src data: blob:; script-src 'nonce-${nonce}'; style-src 'unsafe-inline';">
<title>History: ${escHtml(path.basename(filePath))}</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body { height: 100%; font-family: var(--vscode-font-family); font-size: var(--vscode-font-size); color: var(--vscode-foreground); background: var(--vscode-editor-background); overflow: hidden; }
  #root { display: flex; height: 100vh; }

  /* History sidebar */
  #sidebar { width: 210px; flex-shrink: 0; border-right: 1px solid var(--vscode-panel-border, #444); display: flex; flex-direction: column; overflow: hidden; }
  #sidebar-header { padding: 8px 10px; font-size: 0.8em; font-weight: 600; text-transform: uppercase; letter-spacing: 0.05em; color: var(--vscode-descriptionForeground); border-bottom: 1px solid var(--vscode-panel-border, #444); flex-shrink: 0; }
  #commits { overflow-y: auto; flex: 1; }
  .commit { padding: 8px 10px; cursor: pointer; border-bottom: 1px solid var(--vscode-panel-border, #333); position: relative; }
  .commit:hover { background: var(--vscode-list-hoverBackground); }
  .commit.selected-a { background: var(--vscode-list-activeSelectionBackground); color: var(--vscode-list-activeSelectionForeground); }
  .commit.selected-b { background: color-mix(in srgb, var(--vscode-list-activeSelectionBackground) 60%, purple 40%); color: var(--vscode-list-activeSelectionForeground); }
  .commit-hash { font-family: monospace; font-size: 0.8em; opacity: 0.7; }
  .commit-subject { font-size: 0.85em; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 175px; margin: 2px 0 1px; }
  .commit-meta { font-size: 0.75em; opacity: 0.6; }
  .badge { display: inline-block; font-size: 0.7em; font-weight: 700; padding: 1px 5px; border-radius: 3px; margin-left: 4px; vertical-align: middle; }
  .badge-a { background: #1a6fb5; color: #fff; }
  .badge-b { background: #7b31c9; color: #fff; }
  #clear-btn { display: none; margin: 6px 10px; background: none; border: 1px solid var(--vscode-panel-border, #444); color: var(--vscode-foreground); padding: 3px 10px; cursor: pointer; font-size: 0.82em; border-radius: 3px; }
  #clear-btn:hover { background: var(--vscode-list-hoverBackground); }

  /* Main view */
  #main { flex: 1; display: flex; flex-direction: column; overflow: hidden; min-width: 0; }
  #toolbar { padding: 6px 12px; border-bottom: 1px solid var(--vscode-panel-border, #444); font-size: 0.82em; color: var(--vscode-descriptionForeground); flex-shrink: 0; display: flex; align-items: center; gap: 8px; }
  .ref-badge { font-family: monospace; font-size: 0.95em; padding: 1px 6px; border-radius: 3px; color: #fff; }
  .ref-badge.a { background: #1a6fb5; }
  .ref-badge.b { background: #7b31c9; }
  #view-area { flex: 1; overflow: hidden; display: flex; min-height: 0; }
  .pane { flex: 1; overflow: auto; display: flex; align-items: center; justify-content: center; position: relative; min-width: 0; }
  .pane + .pane { border-left: 1px solid var(--vscode-panel-border, #444); }
  .pane img { max-width: 100%; max-height: 100%; object-fit: contain; display: block; }
  .pane embed, .pane iframe { width: 100%; height: 100%; border: none; background: white; }
  .pane-label { position: absolute; top: 6px; left: 8px; font-size: 0.75em; font-weight: 700; padding: 1px 6px; border-radius: 3px; color: #fff; z-index: 1; }
  .pane-label.a { background: #1a6fb5; }
  .pane-label.b { background: #7b31c9; }
  .no-render, .loading, .err { color: var(--vscode-descriptionForeground); font-size: 0.88em; padding: 20px; text-align: center; white-space: pre-wrap; }
  .err { color: var(--vscode-errorForeground, #f44); }
</style>
</head>
<body>
<div id="root">
  <div id="sidebar">
    <div id="sidebar-header">Version History</div>
    <button id="clear-btn">Clear selection</button>
    <div id="commits"></div>
  </div>
  <div id="main">
    <div id="toolbar"><span id="toolbar-text">Current version</span></div>
    <div id="view-area">
      <div class="pane" id="pane-a"></div>
      <div class="pane" id="pane-b" style="display:none"></div>
    </div>
  </div>
</div>
<script nonce="${nonce}">
  const vscode = acquireVsCodeApi();
  const history = ${historyJson};
  const isRenderable = ${JSON.stringify(isRenderable)};
  const isImage = ${JSON.stringify(isImage)};
  const isPdf = ${JSON.stringify(isPdf)};
  const isHtml = ${JSON.stringify(isHtml)};
  const headDataUri = ${JSON.stringify(headDataUri)};
  const fileName = ${JSON.stringify(path.basename(filePath))};

  let refA = null;
  let refB = null;
  const pending = {}; // ref -> [resolve, reject]

  const commitsEl = document.getElementById('commits');
  const paneA = document.getElementById('pane-a');
  const paneB = document.getElementById('pane-b');
  const toolbarText = document.getElementById('toolbar-text');
  const clearBtn = document.getElementById('clear-btn');

  // ── Build commit list ──
  if (history.length === 0) {
    commitsEl.innerHTML = '<div class="commit" style="cursor:default;opacity:0.6">No history found.</div>';
  } else {
    history.forEach(function(c) {
      const el = document.createElement('div');
      el.className = 'commit';
      el.dataset.hash = c.shortHash;
      el.innerHTML =
        '<div class="commit-hash">' + esc(c.shortHash) + '</div>' +
        '<div class="commit-subject">' + esc(c.subject) + '</div>' +
        '<div class="commit-meta">' + esc(formatDate(c.date)) + ' · ' + esc(c.author) + '</div>';
      el.addEventListener('click', function() { onCommitClick(c.shortHash); });
      commitsEl.appendChild(el);
    });
  }

  function formatDate(iso) {
    try { return new Date(iso).toLocaleDateString(); } catch { return iso; }
  }
  function esc(s) {
    return String(s || '').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
  }

  // ── Pane rendering ──
  function renderInPane(paneEl, dataUri, label) {
    paneEl.innerHTML = '';
    if (label) {
      const lb = document.createElement('div');
      lb.className = 'pane-label ' + label;
      lb.textContent = label.toUpperCase();
      paneEl.appendChild(lb);
    }
    if (!isRenderable) {
      const msg = document.createElement('div');
      msg.className = 'no-render';
      msg.textContent = 'Preview not available for this file type.';
      paneEl.appendChild(msg);
      return;
    }
    if (isImage) {
      const img = document.createElement('img');
      img.src = dataUri;
      paneEl.appendChild(img);
    } else if (isPdf) {
      const embed = document.createElement('embed');
      embed.src = dataUri;
      embed.type = 'application/pdf';
      embed.style.cssText = 'width:100%;height:100%;border:none';
      paneEl.appendChild(embed);
    } else if (isHtml) {
      const frame = document.createElement('iframe');
      frame.src = dataUri;
      frame.style.cssText = 'width:100%;height:100%;border:none';
      paneEl.appendChild(frame);
    }
  }

  function showLoading(paneEl, label) {
    paneEl.innerHTML = '';
    if (label) {
      const lb = document.createElement('div');
      lb.className = 'pane-label ' + label;
      lb.textContent = label.toUpperCase();
      paneEl.appendChild(lb);
    }
    const msg = document.createElement('div');
    msg.className = 'loading';
    msg.textContent = 'Loading…';
    paneEl.appendChild(msg);
  }

  function showError(paneEl, label, reason) {
    paneEl.innerHTML = '';
    if (label) {
      const lb = document.createElement('div');
      lb.className = 'pane-label ' + label;
      lb.textContent = label.toUpperCase();
      paneEl.appendChild(lb);
    }
    const msg = document.createElement('div');
    msg.className = 'err';
    msg.textContent = reason;
    paneEl.appendChild(msg);
  }

  // ── Toolbar ──
  function updateToolbar() {
    if (!refA && !refB) {
      toolbarText.textContent = 'Current version · ' + fileName;
      clearBtn.style.display = 'none';
    } else if (refA && !refB) {
      toolbarText.innerHTML = '<span class="ref-badge a">A</span> <code>' + esc(refA) + '</code> · click another commit to compare';
      clearBtn.style.display = 'inline-block';
    } else {
      toolbarText.innerHTML = '<span class="ref-badge a">A</span> <code>' + esc(refA) + '</code> &nbsp; vs &nbsp; <span class="ref-badge b">B</span> <code>' + esc(refB) + '</code>';
      clearBtn.style.display = 'inline-block';
    }
  }

  function updateCommitHighlights() {
    commitsEl.querySelectorAll('.commit').forEach(function(el) {
      el.classList.remove('selected-a', 'selected-b');
      const h = el.dataset.hash;
      if (h === refA) el.classList.add('selected-a');
      else if (h === refB) el.classList.add('selected-b');
      // update badges inside
      el.querySelectorAll('.badge').forEach(function(b) { b.remove(); });
      const hashEl = el.querySelector('.commit-hash');
      if (h === refA) { const b = document.createElement('span'); b.className = 'badge badge-a'; b.textContent = 'A'; hashEl.appendChild(b); }
      if (h === refB) { const b = document.createElement('span'); b.className = 'badge badge-b'; b.textContent = 'B'; hashEl.appendChild(b); }
    });
  }

  // ── Fetch content ──
  function getContent(ref) {
    return new Promise(function(resolve, reject) {
      pending[ref] = [resolve, reject];
      vscode.postMessage({ command: 'getContent', ref: ref });
    });
  }

  window.addEventListener('message', function(event) {
    const msg = event.data;
    if (msg.command === 'content') {
      if (pending[msg.ref]) { pending[msg.ref][0](msg.dataUri); delete pending[msg.ref]; }
    } else if (msg.command === 'contentError') {
      if (pending[msg.ref]) { pending[msg.ref][1](new Error(msg.reason)); delete pending[msg.ref]; }
    }
  });

  // ── Navigation ──
  function onCommitClick(hash) {
    if (!refA || refA === hash) {
      refA = hash;
      refB = null;
    } else if (!refB) {
      refB = hash;
    } else {
      refA = hash;
      refB = null;
    }
    updateCommitHighlights();
    updateToolbar();
    refreshView();
  }

  clearBtn.addEventListener('click', function() {
    refA = null;
    refB = null;
    updateCommitHighlights();
    updateToolbar();
    refreshView();
  });

  function refreshView() {
    if (!refA && !refB) {
      // Show current disk version
      paneB.style.display = 'none';
      paneA.style.flex = '1';
      if (headDataUri) {
        renderInPane(paneA, headDataUri, null);
      } else {
        showError(paneA, null, 'File not available on disk.');
      }
      return;
    }
    if (refA && !refB) {
      paneB.style.display = 'none';
      paneA.style.flex = '1';
      showLoading(paneA, 'a');
      getContent(refA).then(function(uri) {
        renderInPane(paneA, uri, 'a');
      }).catch(function(e) {
        showError(paneA, 'a', e.message);
      });
      return;
    }
    // Compare mode
    paneB.style.display = '';
    paneA.style.flex = '1';
    paneB.style.flex = '1';
    showLoading(paneA, 'a');
    showLoading(paneB, 'b');
    getContent(refA).then(function(uri) { renderInPane(paneA, uri, 'a'); }).catch(function(e) { showError(paneA, 'a', e.message); });
    getContent(refB).then(function(uri) { renderInPane(paneB, uri, 'b'); }).catch(function(e) { showError(paneB, 'b', e.message); });
  }

  // ── Init ──
  updateToolbar();
  refreshView();
</script>
</body>
</html>`;
}

function getOrCreateTerminal(name: string, cwd: string): vscode.Terminal {
  const existing = vscode.window.terminals.find((t) => t.name === name);
  if (existing) {
    return existing;
  }
  return vscode.window.createTerminal({ name, cwd, env: getTerminalEnv() });
}

/**
 * What tells Calkit, in a terminal the extension runs it in, that VS Code
 * ran it and whether telemetry is off here, since a terminal doesn't get the
 * extension's own environment.
 */
function getTerminalEnv(): Record<string, string> {
  const env: Record<string, string> = { CALKIT_CLIENT: "vscode" };
  if (process.env.CALKIT_SHARE_USAGE !== undefined) {
    env.CALKIT_SHARE_USAGE = process.env.CALKIT_SHARE_USAGE;
  }
  return env;
}

// Save a file if it's open with unsaved changes, so a stage runs on what's
// in the editor
async function saveIfOpen(uri: vscode.Uri): Promise<void> {
  const open = [
    ...vscode.workspace.textDocuments,
    ...vscode.workspace.notebookDocuments,
  ].find((d) => d.uri.fsPath === uri.fsPath);
  if (open?.isDirty) {
    await open.save();
  }
}

function runStageInTerminal(
  workspaceRoot: string,
  stageName: string,
  projectDir?: string,
): void {
  const terminal = getOrCreateTerminal("calkit: run", workspaceRoot);
  terminal.show();
  // A project can live in a subdirectory of the workspace without being
  // declared as a subproject, so point the CLI at it rather than assuming
  // the terminal is already in the right place. The path is absolute
  // because the terminal is reused, and the user may have cd'd it
  // somewhere else since it was created.
  const prefix =
    projectDir && path.relative(workspaceRoot, projectDir)
      ? `calkit -C ${shQuote(projectDir)}`
      : "calkit";
  terminal.sendText(`${prefix} run ${shQuote(stageName)}`);
}

function isLatexWorkshopInstalled(): boolean {
  return (
    vscode.extensions.getExtension("James-Yu.latex-workshop") !== undefined
  );
}

// PDFs that already have an auto-refresh watcher this session (keyed by fsPath),
// so we don't stack watchers on the same file.
const pdfRefreshWatchers = new Set<string>();

// Watch a PDF and ask LaTeX Workshop to reload it whenever it changes on disk.
// LaTeX Workshop only watches PDFs produced by its own LaTeX builds, so a PDF
// rendered by a Calkit stage (Quarto, LaTeX, etc.) never refreshes on its own;
// latex-workshop.refresh-viewer reloads all open viewers from disk.
function ensurePdfRefreshWatcher(
  context: vscode.ExtensionContext,
  pdfFsPath: string,
): void {
  if (pdfRefreshWatchers.has(pdfFsPath)) {
    return;
  }
  pdfRefreshWatchers.add(pdfFsPath);
  const watcher = vscode.workspace.createFileSystemWatcher(
    new vscode.RelativePattern(
      vscode.Uri.file(path.dirname(pdfFsPath)),
      path.basename(pdfFsPath),
    ),
  );
  let debounce: ReturnType<typeof setTimeout> | undefined;
  const refresh = (): void => {
    if (debounce) {
      clearTimeout(debounce);
    }
    // Coalesce the burst of events a render produces and let the writer finish.
    debounce = setTimeout(() => {
      void vscode.commands.executeCommand("latex-workshop.refresh-viewer");
    }, 200);
  };
  watcher.onDidChange(refresh);
  watcher.onDidCreate(refresh);
  context.subscriptions.push(watcher);
}

// Set up auto-refresh watchers for every PDF declared as a pipeline stage
// output, so re-rendering any PDF-producing stage reloads its LaTeX Workshop
// viewer regardless of how the PDF was opened.
async function setupStagePdfRefreshWatchers(
  context: vscode.ExtensionContext,
  workspaceRoot: string,
): Promise<void> {
  if (!isLatexWorkshopInstalled()) {
    return;
  }
  const outputToStage = await buildOutputToStageMap(workspaceRoot);
  for (const outPath of outputToStage.keys()) {
    if (outPath.toLowerCase().endsWith(".pdf")) {
      ensurePdfRefreshWatcher(context, path.join(workspaceRoot, outPath));
    }
  }
}

// Open a PDF in LaTeX Workshop's viewer (and ensure it auto-reloads on change).
async function openPdfInLatexWorkshop(
  context: vscode.ExtensionContext,
  pdfUri: vscode.Uri,
): Promise<void> {
  if (!isLatexWorkshopInstalled()) {
    void vscode.window.showErrorMessage(
      "Opening the rendered PDF requires the LaTeX Workshop extension " +
        "(James-Yu.latex-workshop).",
    );
    return;
  }
  try {
    await vscode.commands.executeCommand(
      "vscode.openWith",
      pdfUri,
      "latex-workshop-pdf-hook",
      vscode.ViewColumn.Active,
    );
  } catch (error) {
    void vscode.window.showErrorMessage(
      `Could not open the PDF in LaTeX Workshop: ${String(error)}`,
    );
    return;
  }
  ensurePdfRefreshWatcher(context, pdfUri.fsPath);
}

// Open a stage's source file (notebook/script/target), opening .ipynb in the
// notebook editor. Shared by the sidebar "Open stage file" action and figure
// go-to-source navigation.
async function openStageSourceFile(
  workspaceRoot: string,
  stageName: string,
): Promise<void> {
  // A stage declared in a Markdown file has no source file of its own, so
  // open the file that declares it and go to the block
  const md = splitMarkdownStageName(stageName, currentCalkitConfig);
  if (md) {
    const mdPath = markdownStagePath(currentCalkitConfig, md.markdownStageName);
    if (mdPath) {
      const uri = vscode.Uri.file(path.join(workspaceRoot, mdPath));
      const doc = await vscode.workspace.openTextDocument(uri);
      const block = findMarkdownStageBlocks(doc.getText()).find(
        (b) => b.name === md.blockName,
      );
      const editor = await vscode.window.showTextDocument(doc);
      if (block) {
        const pos = new vscode.Position(block.line, 0);
        editor.selection = new vscode.Selection(pos, pos);
        editor.revealRange(
          new vscode.Range(pos, pos),
          vscode.TextEditorRevealType.InCenter,
        );
      }
      return;
    }
  }
  const stage = currentCalkitConfig?.pipeline?.stages?.[stageName];
  const rawPath =
    (typeof stage?.notebook_path === "string"
      ? stage.notebook_path
      : undefined) ??
    (typeof stage?.script_path === "string" ? stage.script_path : undefined) ??
    (typeof stage?.target_path === "string" ? stage.target_path : undefined);
  // A stage with no source file of its own, e.g., a command, is defined in
  // calkit.yaml, so open it there
  if (!rawPath) {
    if (!(await openStageDefinition(workspaceRoot, stageName))) {
      void vscode.window.showErrorMessage(
        `No source file found for stage '${stageName}'.`,
      );
    }
    return;
  }
  // An iterated stage's source may be templated, e.g., "{name}.tex", so
  // select which iteration's to open
  const filePaths = stage?.iterate_over
    ? expandIteratedPath(
        rawPath,
        getStageIterationItems(currentDvcYaml?.stages?.[stageName]),
      )
    : [rawPath];
  const filePath =
    filePaths.length > 1
      ? await vscode.window.showQuickPick(filePaths, {
          placeHolder: "Select file to open",
        })
      : filePaths[0];
  if (!filePath) {
    return;
  }
  const fileUri = vscode.Uri.file(path.join(workspaceRoot, filePath));
  if (filePath.endsWith(".ipynb")) {
    await vscode.commands.executeCommand(
      "vscode.openWith",
      fileUri,
      "jupyter-notebook",
    );
  } else {
    await vscode.window.showTextDocument(fileUri);
  }
}

// Open the calkit.yaml a stage is defined in at its definition. Returns false
// if it isn't defined in one, e.g., a stage only in dvc.yaml.
async function openStageDefinition(
  workspaceRoot: string,
  stageName: string,
): Promise<boolean> {
  const project = projectForName(workspaceRoot, stageName);
  const uri = vscode.Uri.file(path.join(project.projectDir, "calkit.yaml"));
  let doc: vscode.TextDocument;
  try {
    doc = await vscode.workspace.openTextDocument(uri);
  } catch {
    return false;
  }
  const stages = YAML.parseDocument(doc.getText()).getIn([
    "pipeline",
    "stages",
  ]);
  const pair = YAML.isMap(stages)
    ? stages.items.find(
        (item) => YAML.isScalar(item.key) && item.key.value === project.name,
      )
    : undefined;
  const offset = YAML.isScalar(pair?.key) ? pair.key.range?.[0] : undefined;
  if (offset === undefined) {
    return false;
  }
  const editor = await vscode.window.showTextDocument(doc);
  const pos = doc.positionAt(offset);
  editor.selection = new vscode.Selection(pos, pos);
  editor.revealRange(
    new vscode.Range(pos, pos),
    vscode.TextEditorRevealType.InCenter,
  );
  return true;
}

// Map of repo-relative output path -> name of the stage that produces it,
// across both calkit pipeline stages and dvc.yaml stages. Calkit stages win on
// conflict, matching findStageProducingOutput's lookup order.
async function buildOutputToStageMap(
  workspaceRoot: string,
): Promise<Map<string, string>> {
  const { dvcYaml, config: calkitConfig } =
    await readMergedProject(workspaceRoot);
  const map = new Map<string, string>();
  for (const [stageName, stage] of Object.entries(
    calkitConfig?.pipeline?.stages ?? {},
  )) {
    for (const outPath of pipelineStageOutputPaths(stage)) {
      if (!map.has(outPath)) {
        map.set(outPath, stageName);
      }
    }
  }
  for (const [stageName, stage] of Object.entries(dvcYaml?.stages ?? {})) {
    for (const outPath of dvcStageOutputPaths(stage)) {
      if (!map.has(outPath)) {
        map.set(outPath, getCalkitStageName(stageName));
      }
    }
  }
  return map;
}

async function findStageForFile(
  workspaceRoot: string,
  fileUri: vscode.Uri,
): Promise<string | undefined> {
  const relPath = path
    .relative(workspaceRoot, fileUri.fsPath)
    .replace(/\\/g, "/");
  const { dvcYaml, config: calkitConfig } =
    await readMergedProject(workspaceRoot);
  for (const [stageName, stage] of Object.entries(dvcYaml?.stages ?? {})) {
    if (dvcStageOutputPaths(stage).includes(relPath)) {
      return getCalkitStageName(stageName);
    }
  }
  for (const [stageName, stage] of Object.entries(
    calkitConfig?.pipeline?.stages ?? {},
  )) {
    // A root stage's paths are relative to its wdir; a subproject's were
    // rebased onto the root, dropping it
    const wdir = typeof stage.wdir === "string" ? stage.wdir : "";
    const isFile = (p: unknown) =>
      typeof p === "string" &&
      path.posix.join(wdir, p.replace(/\\/g, "/")) === relPath;
    if (
      isFile(stage.notebook_path) ||
      isFile(stage.script_path) ||
      isFile(stage.target_path) ||
      pipelineStageOutputPaths(stage).includes(relPath)
    ) {
      return stageName;
    }
    // A markdown stage stands in for the stages its blocks declare, and
    // its target_path is the file itself
    if (
      stage.kind === "markdown" &&
      typeof stage.target_path === "string" &&
      stage.target_path.replace(/\\/g, "/") === relPath
    ) {
      return stageName;
    }
  }
  return undefined;
}

// Repo-relative output paths declared on a calkit pipeline stage.
function pipelineStageOutputPaths(
  stage: import("./types").PipelineStage,
): string[] {
  return (Array.isArray(stage.outputs) ? stage.outputs : []).map((out) =>
    typeof out === "string" ? out : out.path,
  );
}

// Name of the pipeline stage that produces the given file as an output (via a
// calkit pipeline stage's outputs or a dvc.yaml stage's outs), if any.
async function findStageProducingOutput(
  workspaceRoot: string,
  fileUri: vscode.Uri,
): Promise<string | undefined> {
  const relPath = path
    .relative(workspaceRoot, fileUri.fsPath)
    .replace(/\\/g, "/");
  const { dvcYaml, config: calkitConfig } =
    await readMergedProject(workspaceRoot);
  for (const [stageName, stage] of Object.entries(
    calkitConfig?.pipeline?.stages ?? {},
  )) {
    if (pipelineStageOutputPaths(stage).includes(relPath)) {
      return stageName;
    }
  }
  for (const [stageName, stage] of Object.entries(dvcYaml?.stages ?? {})) {
    if (dvcStageOutputPaths(stage).includes(relPath)) {
      return getCalkitStageName(stageName);
    }
  }
  return undefined;
}

// Whether the text is a Plotly figure spec: a JSON object whose top-level
// "data" is an array of traces (the defining feature of a Plotly figure).
function isPlotlyJsonText(text: string): boolean {
  try {
    const obj = JSON.parse(text) as { data?: unknown };
    return typeof obj === "object" && obj !== null && Array.isArray(obj.data);
  } catch {
    return false;
  }
}

async function selectCalkitEnvironment(
  context: vscode.ExtensionContext,
): Promise<string | undefined> {
  const workspaceRoot = getNotebookProjectRoot();
  if (!workspaceRoot) {
    void vscode.window.showErrorMessage(
      "Open a workspace folder to use Calkit notebook environments.",
    );
    return undefined;
  }

  let picked: CalkitEnvNotebookKernelSource | undefined;
  let config: CalkitInfo | undefined;
  while (!picked) {
    config = await readCalkitConfig(workspaceRoot);
    if (!config) {
      return undefined;
    }

    const environments = config.environments ?? {};
    const candidates = makeCalkitEnvKernelSourceCandidates(environments);
    const items: Array<
      | (CalkitEnvNotebookKernelSource & { action: "select" })
      | vscode.QuickPickItem
    > = candidates.map((candidate) => ({
      ...candidate,
      action: "select",
    }));

    items.push({
      label: "$(add) Create new Calkit environment...",
    });

    const selected = await vscode.window.showQuickPick(items, {
      placeHolder: "Select a Calkit environment for this notebook",
      matchOnDescription: true,
      matchOnDetail: true,
    });

    if (!selected) {
      await refreshNotebookToolbarContext(context);
      return undefined;
    }

    if ((selected as { action?: string }).action === "select") {
      picked = selected as CalkitEnvNotebookKernelSource;
      break;
    }

    picked = await runCreateNotebookEnvironmentCreationFlow(workspaceRoot);
  }

  if (!picked) {
    await refreshNotebookToolbarContext(context);
    return undefined;
  }

  // Re-read config after selection/create flow so SLURM defaults reflect the
  // latest calkit.yaml state (especially right after creating environments).
  config = await readCalkitConfig(workspaceRoot);
  if (!config) {
    await refreshNotebookToolbarContext(context);
    return undefined;
  }

  const targetNotebookUri = getActiveNotebookUriKey();
  if (!targetNotebookUri) {
    await refreshNotebookToolbarContext(context);
    return undefined;
  }

  // Save the environment selection to calkit.yaml
  const notebookRelativePath = getNotebookRelativePathForUri(
    workspaceRoot,
    targetNotebookUri,
  );
  if (notebookRelativePath) {
    await saveNotebookEnvironmentSelection(
      workspaceRoot,
      notebookRelativePath,
      picked.environmentName,
    );
  }

  // uv environments should only register/check the kernel and then select it.
  // No Jupyter server launch is needed for this path.
  if (picked.innerKind === "uv") {
    const kernelId = await registerAndSelectKernel(
      workspaceRoot,
      picked.innerEnvironment,
      "-e",
      targetNotebookUri,
      picked.innerKind,
    );
    await refreshNotebookToolbarContext(context);
    return kernelId;
  }

  let slurmOptions: SlurmLaunchOptions | undefined;
  if (picked.outerSlurmEnvironment) {
    slurmOptions = await chooseSlurmOptionsForLaunch(
      picked.outerSlurmEnvironment,
      getDefaultSlurmOptions(
        config?.environments?.[picked.outerSlurmEnvironment],
      ),
      getLaunchProfileForNotebookUri(context, targetNotebookUri)?.slurmOptions,
    );
    if (!slurmOptions) {
      await refreshNotebookToolbarContext(context);
      return undefined;
    }
  }

  await saveLaunchProfileForNotebookUri(context, targetNotebookUri, {
    environmentName: picked.environmentName,
    innerEnvironment: picked.innerEnvironment,
    innerKind: picked.innerKind,
    outerSlurmEnvironment: picked.outerSlurmEnvironment,
    slurmOptions,
    preferredPort: getDefaultPort(),
  });

  if (picked.outerSlurmEnvironment) {
    slurmAutoStartSuppressedThisSession.delete(targetNotebookUri);
  }

  // For local/non-nested environments, only register/check the kernel and
  // then select it in VS Code. No server launch is needed here.
  if (
    !picked.outerSlurmEnvironment &&
    needsKernelRegistration(picked.innerKind)
  ) {
    const kernelId = await registerAndSelectKernel(
      workspaceRoot,
      picked.innerEnvironment,
      "-e",
      targetNotebookUri,
      picked.innerKind,
    );
    await refreshNotebookToolbarContext(context);
    return kernelId;
  }

  // Docker and Slurm environments need tokenized servers
  const needsToken =
    picked.outerSlurmEnvironment || picked.innerKind === "docker";
  const serverToken = needsToken ? createServerToken() : undefined;
  const port = getDefaultPort();
  let dockerContainerName: string | undefined;
  if (!picked.outerSlurmEnvironment && picked.innerKind === "docker") {
    dockerContainerName = getManagedDockerContainerName(
      picked.innerEnvironment,
      port,
    );
    await stopManagedDockerContainerIfExists(dockerContainerName);
    const portIsFree = await waitForPortToBeFree(port, 7_000);
    if (!portIsFree) {
      void vscode.window.showErrorMessage(
        `Cannot start Docker notebook server: localhost:${port} is already in use. Stop the process using that port or change 'calkit.notebook.defaultJupyterPort'.`,
      );
      return undefined;
    }
  }

  const expectedKernel = picked.outerSlurmEnvironment
    ? await getExpectedKernelSpecForEnvironment(
        workspaceRoot,
        picked.innerEnvironment,
        "-e",
      )
    : undefined;

  const launchCmd = buildLaunchCommand(
    picked,
    workspaceRoot,
    config,
    port,
    slurmOptions,
    serverToken,
    dockerContainerName,
    expectedKernel?.kernelName,
    notebookRelativePath,
  );

  startServerInBackground(launchCmd, workspaceRoot, {
    kind: picked.outerSlurmEnvironment
      ? "slurm"
      : picked.innerKind === "docker"
      ? "docker"
      : "other",
    notebookUri: targetNotebookUri,
  });

  // SLURM servers run on a compute node we only learn once the job starts
  let uri = serverToken
    ? `http://localhost:${port}/lab?token=${encodeURIComponent(serverToken)}`
    : `http://localhost:${port}/lab`;
  if (!picked.outerSlurmEnvironment) {
    await vscode.env.clipboard.writeText(uri);
  }
  const kernelsBeforeConnect =
    await getResolvedKernelIdsForActiveNotebook(targetNotebookUri);

  // Docker and Slurm environments require connecting to an existing server
  if (picked.outerSlurmEnvironment || picked.innerKind === "docker") {
    const envType = picked.outerSlurmEnvironment ? "Slurm" : "Docker";
    const runConnectFlow = async (): Promise<string | undefined> => {
      if (picked.outerSlurmEnvironment && serverToken) {
        const slurmUri = await waitForSlurmServerUri(
          serverToken,
          targetNotebookUri,
        );
        if (!slurmUri) {
          await refreshNotebookToolbarContext(context);
          return undefined;
        }
        uri = slurmUri;
        await vscode.env.clipboard.writeText(uri);
      }
      const serverReady = picked.outerSlurmEnvironment
        ? await waitForServerReady(uri, {
            sessionKind: "slurm",
            notebookUri: targetNotebookUri,
          })
        : await vscode.window.withProgress(
            {
              location: vscode.ProgressLocation.Notification,
              title: `${envType} notebook server starting...`,
              cancellable: false,
            },
            async () => {
              return await waitForServerReady(uri, {
                sessionKind: "docker",
                notebookUri: targetNotebookUri,
              });
            },
          );

      const connected = serverReady
        ? await selectExistingJupyterServer(uri)
        : false;

      // For Docker, we don't need to register a kernel separately since it should
      // be in the image, but we can try to select it if needed
      let selectedKernelId: string | undefined;
      if (picked.outerSlurmEnvironment && connected) {
        const expectedKernel = await getExpectedKernelSpecForEnvironment(
          workspaceRoot,
          picked.innerEnvironment,
          "-e",
        );
        selectedKernelId = expectedKernel
          ? await trySelectExpectedKernelFromAvailableCandidates({
              kernelName: expectedKernel.kernelName,
              displayName: expectedKernel.displayName,
              existingKernelIds: kernelsBeforeConnect,
              requireNewKernel: true,
              notebookUri: targetNotebookUri,
            })
          : undefined;
      } else if (picked.innerKind === "docker" && connected) {
        // After connecting to a Docker-backed server, try selecting a sensible
        // default kernel automatically before falling back to manual selection.
        selectedKernelId = await tryAutoSelectBestAvailableKernel({
          existingKernelIds: kernelsBeforeConnect,
          requireNewKernel: true,
        });
      }

      if (!connected) {
        const launchState =
          picked.outerSlurmEnvironment &&
          !hasRunningServerSession("slurm", targetNotebookUri)
            ? "failed to start"
            : "started";
        void vscode.window.showWarningMessage(
          `${envType} server ${launchState}, but VS Code could not auto-connect. URI copied: ${uri}`,
        );
      }

      const hasSelectedKernel =
        await hasAnyKernelSelectedForActiveNotebook(targetNotebookUri);

      if (!selectedKernelId && !hasSelectedKernel) {
        void vscode.window
          .showInformationMessage(
            `Launched ${envType} Jupyter server. Select the kernel manually if needed.`,
            "Select Kernel",
          )
          .then(async (action) => {
            if (action === "Select Kernel") {
              await openKernelPicker();
            }
          });
      }

      await refreshNotebookToolbarContext(context);
      return selectedKernelId;
    };

    return picked.outerSlurmEnvironment
      ? await withKernelProgress(
          "Starting Jupyter SLURM job and selecting kernel...",
          runConnectFlow,
        )
      : await runConnectFlow();
  }

  const serverReady = await vscode.window.withProgress(
    {
      location: vscode.ProgressLocation.Notification,
      title: "Jupyter notebook server starting...",
      cancellable: false,
    },
    async () => {
      return await waitForServerReady(uri);
    },
  );
  const connected = serverReady
    ? await selectExistingJupyterServer(uri)
    : false;

  const action = await vscode.window.showInformationMessage(
    connected
      ? "Launched Jupyter via Calkit."
      : `Launched Jupyter via Calkit. Could not auto-connect yet; URI copied: ${uri}`,
    "Select Kernel",
  );

  if (action === "Select Kernel") {
    await openKernelPicker();
  }

  await refreshNotebookToolbarContext(context);
  return undefined;
}

function getWorkspaceRoot(): string | undefined {
  return vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
}

// Stages of projects inside the workspace the root doesn't declare, by
// directory, cleared when the pipeline is reread, e.g., any calkit.yaml changes
const undeclaredProjectStages = new Map<
  string,
  Record<string, PipelineStage>
>();

// The stages that may build a root-relative document into a PDF, which for
// one in a project the root doesn't declare as a subproject, e.g., a Git
// submodule, include that project's
function getDocumentStages(
  workspaceRoot: string,
  relPath: string,
): Record<string, unknown> {
  const stages = currentCalkitConfig?.pipeline?.stages ?? {};
  const dir = findUndeclaredProjectDir(
    relPath,
    (d) => fs.existsSync(path.join(workspaceRoot, d, "calkit.yaml")),
    currentSubprojectDirs,
  );
  if (dir === undefined) {
    return stages;
  }
  let cached = undeclaredProjectStages.get(dir);
  if (cached === undefined) {
    let config: CalkitInfo | undefined;
    try {
      config =
        YAML.parse(
          fs.readFileSync(path.join(workspaceRoot, dir, "calkit.yaml"), "utf8"),
        ) ?? undefined;
    } catch {
      config = undefined;
    }
    cached = rebaseStages(dir, config?.pipeline?.stages);
    undeclaredProjectStages.set(dir, cached);
  }
  return { ...stages, ...cached };
}

// The root's calkit.yaml and dvc.yaml with every subproject's folded in.
// Only for reading: writing this back would copy the subprojects into the
// root.
async function readMergedProject(workspaceRoot: string): Promise<{
  config: CalkitInfo | undefined;
  dvcYaml: DvcYaml | undefined;
  subprojects: Subproject[];
  questionOrigins: QuestionOrigin[];
  artifactOrigins: Map<string, string>;
}> {
  const [config, dvcYaml] = await Promise.all([
    readCalkitConfig(workspaceRoot),
    readDvcYaml(workspaceRoot),
  ]);
  if (!config) {
    return {
      config,
      dvcYaml,
      subprojects: [],
      questionOrigins: [],
      artifactOrigins: new Map(),
    };
  }
  const found = await collectSubprojects(
    config,
    async (dir) => {
      const projectDir = path.join(workspaceRoot, dir);
      return (await fileExists(path.join(projectDir, "calkit.yaml")))
        ? readCalkitConfig(projectDir)
        : undefined;
    },
    (dir) =>
      fs.promises
        .realpath(path.join(workspaceRoot, dir))
        .catch(() => path.join(workspaceRoot, dir)),
  );
  const subprojects: Subproject[] = await Promise.all(
    found.map(async (sp) => ({
      ...sp,
      dvcYaml: await readDvcYaml(path.join(workspaceRoot, sp.dir)),
    })),
  );
  const merged = mergeSubprojectConfigs(config, subprojects);
  return {
    config: merged.config,
    dvcYaml: dvcYaml && mergeSubprojectDvcYaml(dvcYaml, subprojects),
    subprojects,
    questionOrigins: merged.questionOrigins,
    artifactOrigins: merged.artifactOrigins,
  };
}

// The project a sidebar name or root-relative path belongs to, and what it's
// called there, for commands that write to that project's calkit.yaml.
function projectForName(
  workspaceRoot: string,
  name: string,
): { projectDir: string; name: string } {
  const split = splitQualifiedName(name, currentSubprojectDirs);
  return { projectDir: path.join(workspaceRoot, split.dir), name: split.name };
}

function projectForPath(
  workspaceRoot: string,
  relPath: string,
): { projectDir: string; path: string } {
  const split = splitSubprojectPath(relPath, currentSubprojectDirs);
  return { projectDir: path.join(workspaceRoot, split.dir), path: split.path };
}

// An artifact is edited where it's declared, falling back to the project its
// file is in
function projectForArtifact(
  workspaceRoot: string,
  relPath: string,
): { projectDir: string; path: string } {
  const dir = currentArtifactOrigins.get(relPath);
  if (dir === undefined) {
    return projectForPath(workspaceRoot, relPath);
  }
  return {
    projectDir: path.join(workspaceRoot, dir),
    path: dir === "." ? relPath : path.posix.relative(dir, relPath),
  };
}

async function readCalkitConfig(
  workspaceRoot: string,
): Promise<CalkitInfo | undefined> {
  const fileUri = vscode.Uri.file(path.join(workspaceRoot, "calkit.yaml"));
  try {
    const bytes = await vscode.workspace.fs.readFile(fileUri);
    const raw = Buffer.from(bytes).toString("utf8");
    const parsed = YAML.parse(raw) as CalkitInfo | undefined;
    clearYamlProblem(fileUri);
    return parsed ?? {};
  } catch (error) {
    if (isFileNotFoundError(error)) {
      clearYamlProblem(fileUri);
      return {};
    }
    reportYamlProblem(fileUri, error);
    return undefined;
  }
}

// A file we can't read is reported once per distinct problem: the config is
// re-read on every refresh, so a broken file would otherwise stack up an
// unbounded pile of identical notifications.
const reportedYamlProblems = new Map<string, string>();

function clearYamlProblem(fileUri: vscode.Uri): void {
  reportedYamlProblems.delete(fileUri.fsPath);
}

function reportYamlProblem(fileUri: vscode.Uri, error: unknown): void {
  const fileName = path.basename(fileUri.fsPath);
  const syntaxError = yamlSyntaxError(error);
  const message = syntaxError
    ? formatYamlSyntaxError(fileName, syntaxError)
    : `Failed to read ${fileName}: ${String(error)}`;
  log(message);
  if (reportedYamlProblems.get(fileUri.fsPath) === message) {
    return;
  }
  reportedYamlProblems.set(fileUri.fsPath, message);
  // Not awaited: reads happen during refreshes that shouldn't block on the
  // user dismissing a notification.
  void (async () => {
    const openAction = `Open ${fileName}`;
    const choice = await vscode.window.showErrorMessage(message, openAction);
    if (choice === openAction) {
      await revealYamlProblem(fileUri, syntaxError);
    }
  })().catch((openError: unknown) => {
    // The file can be deleted, or lose read permission, between the
    // notification and the click, so opening it is allowed to fail.
    const failure = `Failed to open ${fileName}: ${String(openError)}`;
    log(failure);
    void vscode.window.showErrorMessage(failure);
  });
}

async function revealYamlProblem(
  fileUri: vscode.Uri,
  syntaxError: YamlSyntaxError | undefined,
): Promise<void> {
  const document = await vscode.workspace.openTextDocument(fileUri);
  const editor = await vscode.window.showTextDocument(document);
  if (syntaxError?.line === undefined) {
    return;
  }
  // The parser reports one-based positions, and it can point past the end of
  // the file, so clamp before jumping there.
  const line = Math.min(syntaxError.line - 1, document.lineCount - 1);
  const position = document.validatePosition(
    new vscode.Position(
      Math.max(line, 0),
      Math.max((syntaxError.column ?? 1) - 1, 0),
    ),
  );
  editor.selection = new vscode.Selection(position, position);
  editor.revealRange(
    new vscode.Range(position, position),
    vscode.TextEditorRevealType.InCenter,
  );
}

async function fileExists(fsPath: string): Promise<boolean> {
  try {
    await vscode.workspace.fs.stat(vscode.Uri.file(fsPath));
    return true;
  } catch {
    return false;
  }
}

// The resource backing a tab, for text and custom editor tabs (both expose a
// `uri` on their input).
function tabResourceUri(tab: vscode.Tab | undefined): vscode.Uri | undefined {
  const input = tab?.input;
  if (input && typeof input === "object" && "uri" in input) {
    return (input as { uri?: vscode.Uri }).uri;
  }
  return undefined;
}

// Open a resource with a given editor in place of the active tab, so source and
// preview share one tab (toggle), like the built-in image/markdown editors.
// Closing the active tab first avoids opening a second tab for the same file.
async function reopenEditorInPlace(
  fileUri: vscode.Uri,
  viewType: string,
): Promise<void> {
  const activeTab = vscode.window.tabGroups.activeTabGroup.activeTab;
  const activeUri = tabResourceUri(activeTab);
  if (activeTab && activeUri?.toString() === fileUri.toString()) {
    await vscode.window.tabGroups.close(activeTab);
  }
  await vscode.commands.executeCommand("vscode.openWith", fileUri, viewType);
}

// Render a notebook's executed HTML in a webview, embedding the (self-contained
// nbconvert) document in an iframe so its own scripts and styles load normally.
async function openNotebookHtmlPreview(
  context: vscode.ExtensionContext,
  workspaceRoot: string,
  htmlRelPath: string,
  title: string,
): Promise<void> {
  const absUri = vscode.Uri.file(path.join(workspaceRoot, htmlRelPath));
  const dirUri = vscode.Uri.joinPath(absUri, "..");
  const panel = vscode.window.createWebviewPanel(
    "calkit.notebookHtml",
    title,
    vscode.ViewColumn.Active,
    // The workspace too, since a Quarto website keeps its libraries at the
    // output root, e.g., ../site_libs from a notebook in a subfolder
    {
      enableScripts: true,
      localResourceRoots: [dirUri, vscode.Uri.file(workspaceRoot)],
    },
  );
  context.subscriptions.push(panel);
  // nbconvert output is a self-contained document (inline styles, base64
  // images, scripts from CDNs), so render it as the webview's own content.
  // Loading it via an iframe + asWebviewUri renders blank, so embed it directly.
  // Quarto's links its libraries in a folder beside it, so relative URLs
  // resolve from there. That base would make in-page links, e.g., a table of
  // contents, navigate away, so they scroll instead.
  try {
    const bytes = await vscode.workspace.fs.readFile(absUri);
    const base =
      `<base href="${panel.webview.asWebviewUri(dirUri)}/">` +
      "<script>document.addEventListener('click', (e) => {" +
      "const a = e.target.closest && e.target.closest('a[href^=\"#\"]');" +
      "if (!a) return; e.preventDefault();" +
      "const id = decodeURIComponent(a.getAttribute('href').slice(1));" +
      "const el = id && document.getElementById(id);" +
      "if (el) el.scrollIntoView(); else if (!id) window.scrollTo(0, 0);" +
      "});</script>";
    const html = Buffer.from(bytes).toString("utf8");
    panel.webview.html = /<head[^>]*>/i.test(html)
      ? html.replace(/<head[^>]*>/i, (head) => head + base)
      : base + html;
  } catch {
    panel.webview.html = `<!DOCTYPE html><body style="font-family: var(--vscode-font-family); padding: 16px;">Could not read ${escHtml(
      htmlRelPath,
    )}.</body>`;
  }
}

// Webview HTML that renders a Plotly figure (a JSON spec whose "data" is an
// array of traces) by fetching the file and handing it to Plotly.js.
function buildPlotlyPreviewHtml(
  webview: vscode.Webview,
  fileUri: vscode.Uri,
): string {
  const nonce = getNonce();
  const src = webview.asWebviewUri(fileUri);
  const cspSource = webview.cspSource;
  return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-${nonce}' https://cdn.jsdelivr.net; style-src 'unsafe-inline'; img-src ${cspSource} data:; connect-src ${cspSource};">
<style>
  html, body { margin: 0; padding: 0; height: 100%; background: var(--vscode-editor-background); color: var(--vscode-foreground); font-family: var(--vscode-font-family); }
  #plot { width: 100%; }
  #err { padding: 16px; color: var(--vscode-errorForeground); white-space: pre-wrap; }
</style>
</head>
<body>
<div id="plot"></div>
<div id="err" style="display:none"></div>
<script nonce="${nonce}" src="https://cdn.jsdelivr.net/npm/plotly.js-dist-min@2/plotly.min.js"></script>
<script nonce="${nonce}">
  fetch(${JSON.stringify(src.toString())})
    .then(function(r) { return r.json(); })
    .then(function(spec) {
      if (typeof Plotly === 'undefined') { throw new Error('Plotly failed to load.'); }
      const layout = Object.assign({}, spec.layout || {});
      // Keep the figure's own height (or Plotly's ~450px default), shrinking it
      // to fit the viewport if it would otherwise overflow.
      const avail = window.innerHeight - 16;
      const desired = layout.height || 450;
      if (desired > avail) { layout.height = avail; }
      Plotly.newPlot('plot', spec.data || [], layout, {responsive: true});
    })
    .catch(function(e) {
      document.getElementById('plot').style.display = 'none';
      const err = document.getElementById('err');
      err.style.display = 'block';
      err.textContent = 'Could not render Plotly figure: ' + e.message;
    });
</script>
</body>
</html>`;
}

// Custom editor that previews a Plotly JSON figure in place of the text editor,
// so it can be toggled with "Reopen as Source" like the built-in image/markdown
// editors. Registered with "option" priority so plain text stays the default.
const PLOTLY_PREVIEW_VIEW_TYPE = "calkit.plotlyPreview";
// Context key tracking whether a Plotly preview is the active editor, used to
// show the "Reopen as Source" title-bar button.
const PLOTLY_PREVIEW_ACTIVE_CONTEXT = "calkit.plotlyPreviewActive";
// Context key tracking whether the active Plotly preview's figure is a pipeline
// output, used to show the "Show Source" (reveal producing stage) button.
const PLOTLY_PREVIEW_IS_OUTPUT_CONTEXT = "calkit.plotlyPreviewIsPipelineOutput";

class PlotlyPreviewProvider
  implements vscode.CustomReadonlyEditorProvider<vscode.CustomDocument>
{
  constructor(private readonly context: vscode.ExtensionContext) {}

  openCustomDocument(uri: vscode.Uri): vscode.CustomDocument {
    return { uri, dispose: () => {} };
  }

  resolveCustomEditor(
    document: vscode.CustomDocument,
    webviewPanel: vscode.WebviewPanel,
  ): void {
    const workspaceRoot = getWorkspaceRoot();
    webviewPanel.webview.options = {
      enableScripts: true,
      localResourceRoots: workspaceRoot
        ? [vscode.Uri.file(workspaceRoot)]
        : undefined,
    };
    webviewPanel.webview.html = buildPlotlyPreviewHtml(
      webviewPanel.webview,
      document.uri,
    );
    // Drive context keys from this panel's active state so the title-bar
    // buttons ("Reopen as Source", and "Show Source" for pipeline outputs)
    // appear whenever a preview is focused.
    const updateContext = async (): Promise<void> => {
      const active = webviewPanel.active;
      const workspaceRoot = getWorkspaceRoot();
      const isOutput =
        active && workspaceRoot
          ? (await findStageProducingOutput(workspaceRoot, document.uri)) !==
            undefined
          : false;
      await Promise.all([
        vscode.commands.executeCommand(
          "setContext",
          PLOTLY_PREVIEW_ACTIVE_CONTEXT,
          active,
        ),
        vscode.commands.executeCommand(
          "setContext",
          PLOTLY_PREVIEW_IS_OUTPUT_CONTEXT,
          isOutput,
        ),
      ]);
    };
    void updateContext();
    this.context.subscriptions.push(
      webviewPanel.onDidChangeViewState(() => void updateContext()),
      webviewPanel.onDidDispose(() => {
        void vscode.commands.executeCommand(
          "setContext",
          PLOTLY_PREVIEW_ACTIVE_CONTEXT,
          false,
        );
        void vscode.commands.executeCommand(
          "setContext",
          PLOTLY_PREVIEW_IS_OUTPUT_CONTEXT,
          false,
        );
      }),
    );
  }
}

function isFileNotFoundError(error: unknown): boolean {
  if (!(error instanceof Error)) {
    return false;
  }
  const message = error.message.toLowerCase();
  return (
    message.includes("filenotfound") ||
    message.includes("no such file") ||
    message.includes("entry not found")
  );
}

async function saveNotebookEnvironmentSelection(
  workspaceRoot: string,
  notebookPath: string,
  environmentName: string,
): Promise<boolean> {
  try {
    // Use Calkit CLI to properly save the notebook environment
    // The CLI handles formatting and determines whether to use notebooks or pipeline section
    const { stderr } = await execFileAsync(
      "calkit",
      ["update", "notebook", notebookPath, "--set-env", environmentName],
      {
        cwd: workspaceRoot,
      },
    );

    if (stderr) {
      log(`calkit update notebook warning: ${stderr}`);
    }

    log(
      `Saved environment '${environmentName}' for notebook '${notebookPath}'`,
    );
    return true;
  } catch (error: unknown) {
    const err = error as {
      stdout?: string;
      stderr?: string;
      message?: string;
    };
    const details = (err.stderr || err.stdout || err.message || "").trim();
    log(`Failed to save environment selection: ${details}`);
    void vscode.window.showWarningMessage(
      `Failed to save environment to calkit.yaml: ${
        details || "unknown error"
      }`,
    );
    return false;
  }
}

async function runCreateEnvironmentWizard(
  workspaceRoot: string,
  options?: {
    includeSlurm?: boolean;
    title?: string;
    placeHolder?: string;
  },
): Promise<string | undefined> {
  const config = (await readCalkitConfig(workspaceRoot)) ?? {};
  const environments = config.environments ?? {};
  for (;;) {
    const kindItems = [
      {
        label: "conda",
        description: "Conda environment.yml-based environment",
      },
      {
        label: "julia",
        description: "Julia Project.toml-based environment",
      },
      {
        label: "uv",
        description: "uv pyproject.toml-based environment",
      },
    ];
    if (options?.includeSlurm ?? true) {
      kindItems.splice(2, 0, {
        label: "slurm",
        description: "Remote SLURM scheduler environment",
      });
    }

    const kindPick = await vscode.window.showQuickPick(kindItems, {
      title: options?.title ?? "Create Calkit environment",
      placeHolder: options?.placeHolder ?? "Select environment kind",
    });
    if (!kindPick) {
      return undefined;
    }

    if (kindPick.label === "conda") {
      const created = await runCreateCondaEnvironmentWizard(
        workspaceRoot,
        environments,
      );
      if (created === "__back__") {
        continue;
      }
      return created;
    }

    if (kindPick.label === "julia") {
      const created = await runCreateJuliaEnvironmentWizard(
        workspaceRoot,
        environments,
      );
      if (created === "__back__") {
        continue;
      }
      return created;
    }

    if (kindPick.label === "slurm") {
      const created = await runCreateSlurmEnvironmentWizard(
        workspaceRoot,
        environments,
      );
      if (created === "__back__") {
        continue;
      }
      return created;
    }

    const created = await runCreateUvEnvironmentWizard(
      workspaceRoot,
      environments,
    );
    if (created === "__back__") {
      continue;
    }
    return created;
  }
}

async function readUvPackages(
  workspaceRoot: string,
  specPath: string,
): Promise<string[]> {
  try {
    const absPath = path.join(workspaceRoot, specPath);
    const raw = (
      await vscode.workspace.fs.readFile(vscode.Uri.file(absPath))
    ).toString();
    return parseUvPackages(raw);
  } catch {
    return [];
  }
}

async function readJuliaPackages(
  workspaceRoot: string,
  specPath: string,
): Promise<string[]> {
  try {
    const absPath = path.join(workspaceRoot, specPath);
    const raw = (
      await vscode.workspace.fs.readFile(vscode.Uri.file(absPath))
    ).toString();
    const match = raw.match(/\[deps\]([\s\S]*?)(?:\[|$)/);
    if (!match) {
      return [];
    }
    return match[1]
      .split("\n")
      .map((l) => l.split("=")[0].trim())
      .filter(Boolean);
  } catch {
    return [];
  }
}

async function readCondaPackages(
  workspaceRoot: string,
  specPath: string,
): Promise<{ conda: string[]; pip: string[] }> {
  try {
    const absPath = path.join(workspaceRoot, specPath);
    const raw = (
      await vscode.workspace.fs.readFile(vscode.Uri.file(absPath))
    ).toString();
    const parsed = (await import("yaml")).parse(raw) as {
      dependencies?: unknown[];
    } | null;
    const deps = parsed?.dependencies ?? [];
    const conda = deps.filter((d): d is string => typeof d === "string");
    const pipDict = deps.find(
      (d): d is { pip: string[] } =>
        typeof d === "object" && d !== null && "pip" in d,
    );
    const pip = Array.isArray(pipDict?.pip)
      ? pipDict.pip.filter((p): p is string => typeof p === "string")
      : [];
    return { conda, pip };
  } catch {
    return { conda: [], pip: [] };
  }
}

// Read a pixi feature's conda and PyPI package names from pixi.toml. Packages
// for a calkit pixi env live under a feature named after the environment.
async function readPixiPackages(
  workspaceRoot: string,
  specPath: string,
  featureName: string,
): Promise<{ conda: string[]; pip: string[] }> {
  try {
    const absPath = path.join(workspaceRoot, specPath);
    const raw = (
      await vscode.workspace.fs.readFile(vscode.Uri.file(absPath))
    ).toString();
    return parsePixiPackages(raw, featureName);
  } catch {
    return { conda: [], pip: [] };
  }
}

async function showEnvCreatorWebview(
  context: vscode.ExtensionContext,
  workspaceRoot: string,
  editEnvName?: string,
  existingEnv?: import("./environments").CalkitEnvironment,
  specPath?: string,
): Promise<void> {
  const isEdit = editEnvName !== undefined;
  const kind = typeof existingEnv?.kind === "string" ? existingEnv.kind : "uv";
  let condaPackages: { conda: string[]; pip: string[] } = {
    conda: [],
    pip: [],
  };
  let uvPackages: string[] = [];
  let juliaPackages: string[] = [];
  if (isEdit && specPath) {
    if (kind === "conda") {
      condaPackages = await readCondaPackages(workspaceRoot, specPath);
    } else if (kind === "pixi") {
      condaPackages = await readPixiPackages(
        workspaceRoot,
        specPath,
        editEnvName,
      );
    } else if (kind === "uv" || kind === "uv-venv") {
      uvPackages = await readUvPackages(workspaceRoot, specPath);
    } else if (kind === "julia") {
      juliaPackages = await readJuliaPackages(workspaceRoot, specPath);
    }
  }
  const nonce = getNonce();
  const panel = vscode.window.createWebviewPanel(
    "calkit.envCreator",
    isEdit ? `Edit Environment: ${editEnvName}` : "New Environment",
    vscode.ViewColumn.Active,
    { enableScripts: true },
  );
  context.subscriptions.push(panel);
  panel.webview.html = buildEnvCreatorHtml(
    nonce,
    editEnvName,
    existingEnv,
    specPath,
    condaPackages.conda,
    condaPackages.pip,
    uvPackages,
    juliaPackages,
  );
  panel.webview.onDidReceiveMessage(
    (msg: {
      command: string;
      name: string;
      kind: string;
      packages: string[];
      pipPackages: string[];
      origPackages: string[];
      origPipPackages: string[];
      pythonVersion: string;
      condaPath: string;
      juliaVersion: string;
      juliaPath: string;
      image: string;
      base: string;
      dockerfilePath: string;
      host: string;
      defaultOptions: string[];
      defaultSetup: string[];
    }) => {
      if (msg.command !== "create" && msg.command !== "save") {
        return;
      }
      const args: string[] = [];
      if (msg.command === "save") {
        if (msg.kind === "conda" || msg.kind === "pixi") {
          // conda and pixi share the same conda + pip package interface; only
          // the update subcommand differs.
          const subcommand = msg.kind === "pixi" ? "pixi-env" : "conda-env";
          args.push("update", subcommand, "-n", msg.name);
          const origSet = new Set(msg.origPackages);
          const newSet = new Set(msg.packages);
          for (const p of msg.packages) {
            if (!origSet.has(p)) {
              args.push("--add", p);
            }
          }
          for (const p of msg.origPackages) {
            if (!newSet.has(p)) {
              args.push("--rm", p);
            }
          }
          const origPipSet = new Set(msg.origPipPackages);
          const newPipSet = new Set(msg.pipPackages);
          for (const p of msg.pipPackages) {
            if (!origPipSet.has(p)) {
              args.push("--add-pip", p);
            }
          }
          for (const p of msg.origPipPackages) {
            if (!newPipSet.has(p)) {
              args.push("--rm-pip", p);
            }
          }
        } else if (msg.kind === "uv" || msg.kind === "uv-venv") {
          args.push("update", "uv-env", "-n", msg.name, "--no-check");
          const origSet = new Set(msg.origPackages);
          const newSet = new Set(msg.packages);
          for (const p of msg.packages) {
            if (!origSet.has(p)) {
              args.push("--add", p);
            }
          }
          for (const p of msg.origPackages) {
            if (!newSet.has(p)) {
              args.push("--rm", p);
            }
          }
        } else if (msg.kind === "julia") {
          args.push("update", "julia-env", "-n", msg.name, "--no-check");
          const origSet = new Set(msg.origPackages);
          const newSet = new Set(msg.packages);
          for (const p of msg.packages) {
            if (!origSet.has(p)) {
              args.push("--add", p);
            }
          }
          for (const p of msg.origPackages) {
            if (!newSet.has(p)) {
              args.push("--rm", p);
            }
          }
        } else if (msg.kind === "docker") {
          args.push("update", "docker-env", "-n", msg.name);
          if (msg.image) {
            args.push("--image", msg.image);
          }
        } else if (msg.kind === "slurm") {
          args.push("update", "slurm-env", "-n", msg.name);
          if (msg.host) {
            args.push("--host", msg.host);
          }
          for (const opt of msg.defaultOptions) {
            args.push("--set-default-options", opt);
          }
          if (msg.defaultOptions.length === 0) {
            args.push("--set-default-options", "");
          }
          for (const cmd of msg.defaultSetup) {
            args.push("--set-default-setup", cmd);
          }
          if (msg.defaultSetup.length === 0) {
            args.push("--set-default-setup", "");
          }
        }
      } else {
        if (msg.kind === "uv") {
          args.push("new", "uv-env", "-n", msg.name, "--no-commit");
          if (msg.pythonVersion) {
            args.push("--python", msg.pythonVersion);
          }
          for (const pkg of msg.packages) {
            args.push(pkg);
          }
        } else if (msg.kind === "conda") {
          args.push("new", "conda-env", "-n", msg.name, "--no-commit");
          if (msg.condaPath) {
            args.push("--path", msg.condaPath);
          }
          for (const pkg of msg.packages) {
            args.push(pkg);
          }
        } else if (msg.kind === "docker") {
          args.push("new", "docker-env", "-n", msg.name);
          if (msg.base) {
            args.push("--from", msg.base);
            if (msg.dockerfilePath) {
              args.push("--path", msg.dockerfilePath);
            }
          } else if (msg.image) {
            args.push("--image", msg.image);
          }
          args.push("--no-check", "--no-commit");
        } else if (msg.kind === "julia") {
          args.push("new", "julia-env", "-n", msg.name);
          if (msg.juliaPath) {
            args.push("--path", msg.juliaPath);
          }
          if (msg.juliaVersion) {
            args.push("--julia", msg.juliaVersion);
          }
          args.push("--no-commit");
          for (const pkg of msg.packages) {
            args.push(pkg);
          }
        } else if (msg.kind === "slurm") {
          args.push(
            "new",
            "slurm-env",
            "-n",
            msg.name,
            "--host",
            msg.host,
            "--no-commit",
          );
          for (const opt of msg.defaultOptions) {
            args.push("--default-option", opt);
          }
          for (const cmd of msg.defaultSetup) {
            args.push("--default-setup", cmd);
          }
        }
      }
      const progressTitle = isEdit
        ? "Saving environment..."
        : "Creating environment...";
      const successMsg = isEdit
        ? `Environment '${msg.name}' updated.`
        : `Environment '${msg.name}' created successfully.`;
      void vscode.window.withProgress(
        {
          location: vscode.ProgressLocation.Notification,
          title: progressTitle,
          cancellable: false,
        },
        async () => {
          try {
            await execFileAsync("calkit", args, { cwd: workspaceRoot });
            void vscode.window.showInformationMessage(successMsg);
            void refreshPipelineOutputContext(context);
            panel.dispose();
          } catch (error: unknown) {
            const err = error as {
              stderr?: string;
              stdout?: string;
              message?: string;
            };
            const output = [err.stdout, err.stderr]
              .filter(Boolean)
              .join("\n")
              .trim();
            if (output) {
              log(output);
            }
            const errMsg = (err.stderr ?? err.message ?? String(error)).trim();
            void vscode.window
              .showErrorMessage(errMsg, "View Output")
              .then((choice) => {
                if (choice === "View Output") {
                  outputChannel.show(true);
                }
              });
            // Reset the form's submit button/spinner; the failure is shown
            // in the error popup above, not as inline text in the webview.
            void panel.webview.postMessage({ command: "error" });
          }
        },
      );
    },
  );
}

function buildEnvCreatorHtml(
  nonce: string,
  editEnvName?: string,
  existingEnv?: import("./environments").CalkitEnvironment,
  specPath?: string,
  editCondaPackages: string[] = [],
  editPipPackages: string[] = [],
  editUvPackages: string[] = [],
  editJuliaPackages: string[] = [],
): string {
  const isEdit = editEnvName !== undefined;
  const kind = typeof existingEnv?.kind === "string" ? existingEnv.kind : "uv";
  const existingImage =
    typeof existingEnv?.image === "string" ? existingEnv.image : "";
  const existingHost =
    typeof existingEnv?.host === "string" ? existingEnv.host : "";
  const existingOptions = Array.isArray(existingEnv?.default_options)
    ? (existingEnv.default_options as string[]).filter(
        (s) => typeof s === "string",
      )
    : [];
  const existingSetup = Array.isArray(existingEnv?.default_setup)
    ? (existingEnv.default_setup as string[]).filter(
        (s) => typeof s === "string",
      )
    : [];

  const optionsJson = JSON.stringify(existingOptions);
  const setupJson = JSON.stringify(existingSetup);

  const title = isEdit
    ? `Edit Environment: ${escHtml(editEnvName ?? "")}`
    : "New Environment";
  const btnLabel = isEdit ? "Save" : "Create";
  const spinnerLabel = isEdit ? "Saving..." : "Creating...";
  const postCommand = isEdit ? "save" : "create";

  const nameField = isEdit
    ? `<div class="field"><label>Name</label><div class="info-row">${escHtml(
        editEnvName ?? "",
      )}</div></div>`
    : `<div class="field"><label>Name</label><input id="name" type="text" required placeholder="e.g. default" /></div>`;

  const kindField = isEdit
    ? `<div class="field"><label>Kind</label><div class="info-row">${escHtml(
        kind,
      )}</div></div>`
    : `<div class="field"><label>Kind</label>
<select id="kind">
  <option value="uv">uv</option>
  <option value="conda">conda</option>
  <option value="julia">julia</option>
  <option value="docker">docker</option>
  <option value="slurm">slurm</option>
</select>
</div>`;

  const uvPackagesJson = JSON.stringify(editUvPackages);
  const juliaPackagesJson = JSON.stringify(editJuliaPackages);

  const uvSection =
    isEdit && kind !== "uv" && kind !== "uv-venv"
      ? ""
      : `
<div id="section-uv">
${
  isEdit
    ? `${
        specPath
          ? `  <div class="field"><label>Spec file</label><div class="info-row">${escHtml(
              specPath,
            )}</div></div>`
          : ""
      }
  <div class="field">
    <label>Packages</label>
    <div class="list-section">
      <div id="uv-packages-list"></div>
      <button class="add-btn" id="add-uv-package">+ Add package</button>
    </div>
  </div>`
    : `  <div class="field">
    <label>Python version <span style="font-weight:normal;text-transform:none">(optional)</span></label>
    <input id="python-version" type="text" placeholder="e.g. 3.11" />
  </div>
  <div class="field">
    <label>Packages</label>
    <div class="list-section">
      <div id="uv-packages-list"></div>
      <button class="add-btn" id="add-uv-package">+ Add package</button>
    </div>
  </div>`
}
</div>`;

  const juliaSection =
    isEdit && kind !== "julia"
      ? ""
      : `
<div id="section-julia"${!isEdit ? ' style="display:none"' : ""}>
${
  isEdit
    ? `${
        specPath
          ? `  <div class="field"><label>Spec file</label><div class="info-row">${escHtml(
              specPath,
            )}</div></div>`
          : ""
      }
  <div class="field">
    <label>Packages</label>
    <div class="list-section">
      <div id="julia-packages-list"></div>
      <button class="add-btn" id="add-julia-package">+ Add package</button>
    </div>
  </div>`
    : `  <div class="field">
    <label>Packages</label>
    <div class="list-section">
      <div id="julia-packages-list"></div>
      <button class="add-btn" id="add-julia-package">+ Add package</button>
    </div>
  </div>
  <div class="field">
    <label>Julia version <span style="font-weight:normal;text-transform:none">(optional)</span></label>
    <input id="julia-version" type="text" placeholder="auto-detected, e.g. 1.10" />
  </div>
  <div class="field">
    <label>Project path <span style="font-weight:normal;text-transform:none">(optional)</span></label>
    <input id="julia-path" type="text" placeholder="Project.toml" />
  </div>`
}
</div>`;

  const condaPackagesJson = JSON.stringify(editCondaPackages);
  const pipPackagesJson = JSON.stringify(editPipPackages);

  const condaSection =
    isEdit && kind !== "conda" && kind !== "pixi"
      ? ""
      : `
<div id="section-conda"${!isEdit ? ' style="display:none"' : ""}>
${
  isEdit
    ? `${
        specPath
          ? `  <div class="field"><label>Spec file</label><div class="info-row">${escHtml(
              specPath,
            )}</div></div>`
          : ""
      }
  <div class="field">
    <label>Conda packages</label>
    <div class="list-section">
      <div id="conda-packages-list"></div>
      <button class="add-btn" id="add-conda-package">+ Add package</button>
    </div>
  </div>
  <div class="field">
    <label>pip packages</label>
    <div class="list-section">
      <div id="pip-packages-list"></div>
      <button class="add-btn" id="add-pip-package">+ Add pip package</button>
    </div>
  </div>`
    : `  <div class="field">
    <label>Packages</label>
    <div class="list-section">
      <div id="conda-packages-list"></div>
      <button class="add-btn" id="add-conda-package">+ Add package</button>
    </div>
  </div>
  <div class="field">
    <label>Spec path <span style="font-weight:normal;text-transform:none">(optional)</span></label>
    <input id="conda-path" type="text" placeholder="environment.yml" />
  </div>`
}
</div>`;

  const dockerSection =
    isEdit && kind !== "docker"
      ? ""
      : `
<div id="section-docker"${!isEdit ? ' style="display:none"' : ""}>
  <div class="field">
    <label>Image</label>
    <input id="docker-image" type="text" value="${escHtml(
      existingImage,
    )}" placeholder="e.g. ubuntu:22.04 or myregistry/myimage:latest" />
  </div>
${
  !isEdit
    ? `  <div class="field">
    <label>Build from <span style="font-weight:normal;text-transform:none">(optional)</span></label>
    <input id="docker-base" type="text" placeholder="base image for Dockerfile, e.g. ubuntu:22.04" />
  </div>
  <div class="field" id="dockerfile-path-field" style="display:none">
    <label>Dockerfile path <span style="font-weight:normal;text-transform:none">(optional)</span></label>
    <input id="dockerfile-path" type="text" placeholder="Dockerfile" />
  </div>`
    : ""
}
</div>`;

  const slurmSection =
    isEdit && kind !== "slurm"
      ? ""
      : `
<div id="section-slurm"${!isEdit ? ' style="display:none"' : ""}>
  <div class="field">
    <label>Host</label>
    <input id="slurm-host" type="text" value="${escHtml(
      existingHost,
    )}" placeholder="e.g. myserver.edu" />
  </div>
  <div class="field">
    <label>Default options</label>
    <div class="list-section">
      <div id="slurm-options-list"></div>
      <button class="add-btn" id="add-slurm-option">+ Add option</button>
    </div>
  </div>
  <div class="field">
    <label>Default setup</label>
    <div class="list-section">
      <div id="slurm-setup-list"></div>
      <button class="add-btn" id="add-slurm-setup">+ Add command</button>
    </div>
  </div>
</div>`;

  return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-${nonce}'; style-src 'unsafe-inline';">
<title>${title}</title>
<style>
  body { font-family: var(--vscode-font-family); font-size: var(--vscode-font-size); color: var(--vscode-foreground); padding: 20px; max-width: 580px; }
  h1 { font-size: 1.2em; margin-bottom: 18px; }
  .field { margin-bottom: 14px; }
  label { display: block; margin-bottom: 4px; font-weight: 600; color: var(--vscode-descriptionForeground); font-size: 0.85em; text-transform: uppercase; letter-spacing: 0.04em; }
  input, select { width: 100%; box-sizing: border-box; background: var(--vscode-input-background); color: var(--vscode-input-foreground); border: 1px solid var(--vscode-input-border, #555); padding: 5px 8px; font-size: 1em; font-family: inherit; border-radius: 2px; }
  input:focus, select:focus { outline: 1px solid var(--vscode-focusBorder); border-color: var(--vscode-focusBorder); }
  .info-row { padding: 5px 0; color: var(--vscode-foreground); }
  .info-note { font-size: 0.9em; color: var(--vscode-descriptionForeground); padding: 4px 0; }
  .info-note code { font-family: var(--vscode-editor-font-family, monospace); }
  .list-section { border: 1px solid var(--vscode-input-border, #555); border-radius: 2px; padding: 6px 8px; }
  .list-item { display: flex; gap: 6px; margin-bottom: 4px; align-items: center; }
  .list-item input { flex: 1; }
  .remove-btn { background: none; border: none; color: var(--vscode-descriptionForeground); cursor: pointer; font-size: 1.1em; padding: 2px 4px; flex-shrink: 0; }
  .remove-btn:hover { color: var(--vscode-foreground); }
  .add-btn { background: none; border: none; color: var(--vscode-textLink-foreground); cursor: pointer; font-size: 0.9em; padding: 2px 0; margin-top: 4px; }
  .add-btn:hover { text-decoration: underline; }
  .actions { margin-top: 20px; }
  button.primary { background: var(--vscode-button-background); color: var(--vscode-button-foreground); border: none; padding: 7px 18px; cursor: pointer; font-size: 1em; border-radius: 2px; }
  button.primary:hover { background: var(--vscode-button-hoverBackground); }
  button.primary:disabled { opacity: 0.6; cursor: not-allowed; }
  .error-msg { color: var(--vscode-errorForeground, #f44); margin-top: 8px; font-size: 0.92em; display: none; }
  .spinner-text { margin-left: 10px; font-size: 0.92em; color: var(--vscode-descriptionForeground); display: none; }
</style>
</head>
<body>
<h1>${title}</h1>
${nameField}
${kindField}
${uvSection}
${juliaSection}
${condaSection}
${dockerSection}
${slurmSection}
<div class="actions">
  <button class="primary" id="btn-submit">${btnLabel}</button>
  <span class="spinner-text" id="spinner-text">${spinnerLabel}</span>
</div>
<div class="error-msg" id="error-msg"></div>
<script nonce="${nonce}">
  const vscode = acquireVsCodeApi();
  const isEdit = ${isEdit};
  const fixedKind = ${isEdit ? `'${escHtml(kind)}'` : "null"};

  function getKind() {
    if (fixedKind) { return fixedKind; }
    return document.getElementById('kind').value;
  }

  ${
    !isEdit
      ? `
  const kindEl = document.getElementById('kind');
  const sections = {
    uv: document.getElementById('section-uv'),
    julia: document.getElementById('section-julia'),
    conda: document.getElementById('section-conda'),
    docker: document.getElementById('section-docker'),
    slurm: document.getElementById('section-slurm'),
  };
  function showSection(k) {
    for (const [key, el] of Object.entries(sections)) {
      if (el) { el.style.display = key === k ? '' : 'none'; }
    }
  }
  kindEl.addEventListener('change', function() { showSection(kindEl.value); });
  `
      : ""
  }

  function makeListItem(listEl, value, placeholder) {
    const row = document.createElement('div');
    row.className = 'list-item';
    const inp = document.createElement('input');
    inp.type = 'text';
    inp.placeholder = placeholder || '';
    if (value) { inp.value = value; }
    const btn = document.createElement('button');
    btn.className = 'remove-btn';
    btn.textContent = '\\u00d7';
    btn.title = 'Remove';
    btn.addEventListener('click', function() { row.remove(); });
    row.appendChild(inp);
    row.appendChild(btn);
    listEl.appendChild(row);
    return inp;
  }
  function getListValues(listEl) {
    return Array.from(listEl.querySelectorAll('input')).map(function(i) { return i.value.trim(); }).filter(Boolean);
  }

  // Pre-populate package lists
  const uvPkgList = document.getElementById('uv-packages-list');
  const juliaPkgList = document.getElementById('julia-packages-list');
  const condaPkgList = document.getElementById('conda-packages-list');
  const pipPkgList = document.getElementById('pip-packages-list');
  if (uvPkgList) {
    for (const v of ${uvPackagesJson}) { makeListItem(uvPkgList, v, 'e.g. numpy'); }
  }
  if (juliaPkgList) {
    for (const v of ${juliaPackagesJson}) { makeListItem(juliaPkgList, v, 'e.g. Plots'); }
  }
  if (condaPkgList) {
    for (const v of ${condaPackagesJson}) { makeListItem(condaPkgList, v, 'e.g. numpy'); }
  }
  if (pipPkgList) {
    for (const v of ${pipPackagesJson}) { makeListItem(pipPkgList, v, 'e.g. requests'); }
  }

  // Pre-populate slurm lists
  const slurmOptList = document.getElementById('slurm-options-list');
  const slurmSetupList = document.getElementById('slurm-setup-list');
  if (slurmOptList) {
    for (const v of ${optionsJson}) { makeListItem(slurmOptList, v, '--gpus=1'); }
  }
  if (slurmSetupList) {
    for (const v of ${setupJson}) { makeListItem(slurmSetupList, v, 'module load julia/1.11'); }
  }

  if (document.getElementById('add-uv-package')) {
    document.getElementById('add-uv-package').addEventListener('click', function() {
      makeListItem(uvPkgList, '', 'e.g. numpy').focus();
    });
  }
  if (document.getElementById('add-julia-package')) {
    document.getElementById('add-julia-package').addEventListener('click', function() {
      makeListItem(juliaPkgList, '', 'e.g. Plots').focus();
    });
  }
  if (document.getElementById('add-conda-package')) {
    document.getElementById('add-conda-package').addEventListener('click', function() {
      makeListItem(condaPkgList, '', 'e.g. numpy').focus();
    });
  }
  if (document.getElementById('add-pip-package')) {
    document.getElementById('add-pip-package').addEventListener('click', function() {
      makeListItem(pipPkgList, '', 'e.g. requests').focus();
    });
  }
  ${
    !isEdit
      ? `
  const dockerBaseEl = document.getElementById('docker-base');
  const dockerfilePathField = document.getElementById('dockerfile-path-field');
  if (dockerBaseEl) {
    dockerBaseEl.addEventListener('input', function() {
      dockerfilePathField.style.display = dockerBaseEl.value.trim() ? '' : 'none';
    });
  }`
      : ""
  }

  if (document.getElementById('add-slurm-option')) {
    document.getElementById('add-slurm-option').addEventListener('click', function() {
      makeListItem(slurmOptList, '', '--gpus=1').focus();
    });
  }
  if (document.getElementById('add-slurm-setup')) {
    document.getElementById('add-slurm-setup').addEventListener('click', function() {
      makeListItem(slurmSetupList, '', 'module load julia/1.11').focus();
    });
  }

  const btnSubmit = document.getElementById('btn-submit');
  const spinnerText = document.getElementById('spinner-text');
  const errorMsg = document.getElementById('error-msg');

  btnSubmit.addEventListener('click', function() {
    const kind = getKind();
    const name = isEdit ? ${
      isEdit ? JSON.stringify(editEnvName ?? "") : "''"
    } : document.getElementById('name').value.trim();
    if (!name) {
      errorMsg.textContent = 'Name is required.';
      errorMsg.style.display = 'block';
      return;
    }
    if (kind === 'slurm' && !document.getElementById('slurm-host').value.trim()) {
      errorMsg.textContent = 'Host is required for SLURM environments.';
      errorMsg.style.display = 'block';
      return;
    }
    errorMsg.style.display = 'none';
    btnSubmit.disabled = true;
    spinnerText.style.display = 'inline';
    let packages = [];
    if (kind === 'uv' || kind === 'uv-venv') {
      packages = uvPkgList ? getListValues(uvPkgList) : [];
    } else if (kind === 'julia') {
      packages = juliaPkgList ? getListValues(juliaPkgList) : [];
    } else if (kind === 'conda' || kind === 'pixi') {
      packages = condaPkgList ? getListValues(condaPkgList) : [];
    }
    const pipPackages = pipPkgList ? getListValues(pipPkgList) : [];
    const origPackages = kind === 'uv' || kind === 'uv-venv' ? ${uvPackagesJson}
      : kind === 'julia' ? ${juliaPackagesJson}
      : ${condaPackagesJson};
    vscode.postMessage({
      command: '${postCommand}',
      name,
      kind,
      packages,
      pipPackages,
      origPackages,
      origPipPackages: ${pipPackagesJson},
      pythonVersion: document.getElementById('python-version') ? document.getElementById('python-version').value.trim() : '',
      condaPath: document.getElementById('conda-path') ? document.getElementById('conda-path').value.trim() : '',
      juliaVersion: document.getElementById('julia-version') ? document.getElementById('julia-version').value.trim() : '',
      juliaPath: document.getElementById('julia-path') ? document.getElementById('julia-path').value.trim() : '',
      image: document.getElementById('docker-image') ? document.getElementById('docker-image').value.trim() : '',
      base: document.getElementById('docker-base') ? document.getElementById('docker-base').value.trim() : '',
      dockerfilePath: document.getElementById('dockerfile-path') ? document.getElementById('dockerfile-path').value.trim() : '',
      host: document.getElementById('slurm-host') ? document.getElementById('slurm-host').value.trim() : '',
      defaultOptions: slurmOptList ? getListValues(slurmOptList) : [],
      defaultSetup: slurmSetupList ? getListValues(slurmSetupList) : [],
    });
  });

  window.addEventListener('message', function(event) {
    const msg = event.data;
    if (msg.command === 'error') {
      // The host shows the failure in an error popup; just reset the form
      // state here without duplicating the message as red inline text.
      btnSubmit.disabled = false;
      spinnerText.style.display = 'none';
    }
  });
</script>
</body>
</html>`;
}

type WizardStepResult<T> =
  | { kind: "value"; value: T }
  | { kind: "back" }
  | { kind: "cancel" };

async function showInputBoxStep(options: {
  title: string;
  prompt?: string;
  value?: string;
  placeHolder?: string;
  validateInput?: (
    value: string,
  ) => string | undefined | Promise<string | undefined>;
  canGoBack?: boolean;
}): Promise<WizardStepResult<string>> {
  const input = vscode.window.createInputBox();
  input.title = options.title;
  input.prompt = options.prompt;
  input.value = options.value ?? "";
  input.placeholder = options.placeHolder;
  if (options.canGoBack) {
    input.buttons = [vscode.QuickInputButtons.Back];
  }

  return await new Promise<WizardStepResult<string>>((resolve) => {
    let done = false;
    const finish = (result: WizardStepResult<string>) => {
      if (done) {
        return;
      }
      done = true;
      input.hide();
      input.dispose();
      resolve(result);
    };

    input.onDidTriggerButton((button) => {
      if (button === vscode.QuickInputButtons.Back) {
        finish({ kind: "back" });
      }
    });

    input.onDidAccept(async () => {
      const current = input.value;
      const validationMessage = options.validateInput
        ? await options.validateInput(current)
        : undefined;
      if (validationMessage) {
        input.validationMessage = validationMessage;
        return;
      }
      finish({ kind: "value", value: current });
    });

    input.onDidHide(() => {
      if (!done) {
        finish({ kind: "cancel" });
      }
    });

    input.show();
  });
}

async function runCreateSlurmEnvironmentWizard(
  workspaceRoot: string,
  environments: Record<string, CalkitEnvironment>,
): Promise<string | "__back__" | undefined> {
  let name = "cluster";
  let host = await suggestSlurmHost(workspaceRoot);
  let defaults: SlurmLaunchOptions = {};
  let step = 0;

  while (step >= 0) {
    if (step === 0) {
      const nameStep = await showInputBoxStep({
        title: "Environment name",
        prompt: "Unique environment name in calkit.yaml",
        value: name,
        canGoBack: true,
        validateInput: (value) => {
          const trimmed = value.trim();
          if (trimmed.length === 0) {
            return "Environment name is required";
          }
          if (trimmed.includes(":")) {
            return "Environment names cannot contain ':'";
          }
          if (trimmed in environments) {
            return "An environment with this name already exists";
          }
          return undefined;
        },
      });
      if (nameStep.kind === "cancel") {
        return undefined;
      }
      if (nameStep.kind === "back") {
        return "__back__";
      }
      name = nameStep.value.trim();
      step = 1;
      continue;
    }

    if (step === 1) {
      const hostStep = await showInputBoxStep({
        title: "SLURM environment host",
        prompt: "Host where SLURM commands should run",
        value: host,
        placeHolder: "e.g., hpc.my-org.edu",
        canGoBack: true,
        validateInput: (value) =>
          value.trim().length === 0 ? "Host is required" : undefined,
      });
      if (hostStep.kind === "cancel") {
        return undefined;
      }
      if (hostStep.kind === "back") {
        step = 0;
        continue;
      }
      host = hostStep.value.trim();
      step = 2;
      continue;
    }

    const optionsStep = await askForSlurmOptionsWizard(defaults);
    if (optionsStep.kind === "cancel") {
      return undefined;
    }
    if (optionsStep.kind === "back") {
      step = 1;
      continue;
    }
    defaults = optionsStep.value;

    const setupStep = await askForSlurmSetupCommandsStep();
    if (setupStep.kind === "cancel") {
      return undefined;
    }
    if (setupStep.kind === "back") {
      step = 2;
      continue;
    }
    const setupCommands = setupStep.value;

    const args = ["new", "slurm-env", "--name", name, "--host", host];
    for (const option of slurmOptionsToOptionList(defaults)) {
      args.push("--default-option", option);
    }
    for (const cmd of setupCommands) {
      args.push("--default-setup", cmd);
    }
    args.push("--no-commit");

    try {
      await execFileAsync("calkit", args, {
        cwd: workspaceRoot,
      });
    } catch (error: unknown) {
      const err = error as {
        stdout?: string;
        stderr?: string;
        message?: string;
      };
      const details = (err.stderr || err.stdout || err.message || "").trim();
      log(`Failed to create SLURM environment: ${details}`);
      void vscode.window.showErrorMessage(
        `Failed to create SLURM environment: ${details || "unknown error"}`,
      );
      return undefined;
    }

    void vscode.window.showInformationMessage(
      `Created SLURM environment '${name}' in calkit.yaml.`,
    );
    return name;
  }

  return undefined;
}

async function runCreateNotebookEnvironmentCreationFlow(
  workspaceRoot: string,
): Promise<CalkitEnvNotebookKernelSource | undefined> {
  let outerSlurmEnvironment: string | undefined;

  for (;;) {
    const createdEnvironmentName = await runCreateEnvironmentWizard(
      workspaceRoot,
      outerSlurmEnvironment
        ? {
            includeSlurm: false,
            title: `Create inner environment for ${outerSlurmEnvironment}`,
            placeHolder: "Select environment kind to run inside SLURM",
          }
        : undefined,
    );

    if (!createdEnvironmentName) {
      return undefined;
    }

    const config = await readCalkitConfig(workspaceRoot);
    if (!config) {
      return undefined;
    }

    const environments = config.environments ?? {};
    const createdEnvironment = environments[createdEnvironmentName];
    if (!createdEnvironment) {
      void vscode.window.showWarningMessage(
        `Created environment '${createdEnvironmentName}' was not found in calkit.yaml.`,
      );
      return undefined;
    }

    if (createdEnvironment.kind === "slurm") {
      outerSlurmEnvironment = createdEnvironmentName;
      const nextAction = await vscode.window.showInformationMessage(
        `Created SLURM environment '${createdEnvironmentName}'. Create an inner environment for notebook kernels now?`,
        "Create Inner Environment",
        "Back to Environment List",
      );
      if (nextAction === "Create Inner Environment") {
        continue;
      }
      return undefined;
    }

    const environmentName = outerSlurmEnvironment
      ? `${outerSlurmEnvironment}:${createdEnvironmentName}`
      : createdEnvironmentName;
    return findCalkitEnvKernelSourceCandidate(environments, environmentName);
  }
}

async function runCreateJuliaEnvironmentWizard(
  workspaceRoot: string,
  environments: Record<string, CalkitEnvironment>,
): Promise<string | "__back__" | undefined> {
  const detectedJulia = await detectJuliaVersion(workspaceRoot);

  let name = "main";
  let projectTomlPath = "Project.toml";
  let juliaVersion = detectedJulia;
  let step = 0;

  while (step >= 0) {
    if (step === 0) {
      const nameStep = await showInputBoxStep({
        title: "Environment name",
        prompt: "Unique environment name in calkit.yaml",
        value: name,
        canGoBack: true,
        validateInput: (value) => {
          const trimmed = value.trim();
          if (trimmed.length === 0) {
            return "Environment name is required";
          }
          if (trimmed.includes(":")) {
            return "Environment names cannot contain ':'";
          }
          if (trimmed in environments) {
            return "An environment with this name already exists";
          }
          return undefined;
        },
      });
      if (nameStep.kind === "cancel") {
        return undefined;
      }
      if (nameStep.kind === "back") {
        return "__back__";
      }
      name = nameStep.value.trim();
      step = 1;
      continue;
    }

    if (step === 1) {
      const pathStep = await showInputBoxStep({
        title: "Julia project path",
        prompt:
          "Path to Project.toml or the Julia project folder, relative to the repo root",
        value: projectTomlPath,
        canGoBack: true,
        validateInput: (value) => {
          const trimmed = value.trim();
          if (trimmed.length === 0) {
            return "Path is required";
          }
          return undefined;
        },
      });
      if (pathStep.kind === "cancel") {
        return undefined;
      }
      if (pathStep.kind === "back") {
        step = 0;
        continue;
      }
      projectTomlPath = normalizeJuliaProjectTomlPath(
        pathStep.value.trim(),
        workspaceRoot,
      );
      step = 2;
      continue;
    }

    const versionStep = await showInputBoxStep({
      title: "Julia version (optional)",
      prompt: "Use detected version or specify a different major.minor version",
      value: juliaVersion,
      canGoBack: true,
      validateInput: (value) => {
        const trimmed = value.trim();
        if (trimmed.length === 0) {
          return "Julia version is required";
        }
        return undefined;
      },
    });
    if (versionStep.kind === "cancel") {
      return undefined;
    }
    if (versionStep.kind === "back") {
      step = 1;
      continue;
    }
    juliaVersion = versionStep.value.trim();

    try {
      const args: string[] = [
        "new",
        "julia-env",
        "--name",
        name,
        "--path",
        projectTomlPath,
      ];
      // Only pass --julia if it's different from the detected version
      if (juliaVersion !== detectedJulia) {
        args.push("--julia");
        args.push(juliaVersion);
      }
      args.push("--no-commit");

      await execFileAsync("calkit", args, { cwd: workspaceRoot });

      void vscode.window.showInformationMessage(
        `Created Julia environment '${name}' in calkit.yaml.`,
      );
      return name;
    } catch (error: unknown) {
      const err = error as {
        stderr?: string;
        message?: string;
      };
      const details = (err.stderr || err.message || "").trim();
      log(`Failed to create julia environment: ${details}`);
      void vscode.window.showErrorMessage(
        `Failed to create julia environment: ${details || "unknown error"}`,
      );
      return undefined;
    }
  }

  return undefined;
}

async function detectJuliaVersion(workspaceRoot: string): Promise<string> {
  try {
    const { stdout } = await execFileAsync("julia", ["--version"], {
      cwd: workspaceRoot,
      timeout: 5_000,
    });
    const versionMatch = stdout.match(/(\d+)\.(\d+)/);
    if (versionMatch) {
      return `${versionMatch[1]}.${versionMatch[2]}`;
    }
  } catch {
    // Fall back to a reasonable default when julia is unavailable.
  }
  return "1.10";
}

function normalizeJuliaProjectTomlPath(
  inputPath: string,
  workspaceRoot: string,
): string {
  const normalized = toRepoRelativePath(inputPath.trim(), workspaceRoot);
  if (normalized.length === 0) {
    return normalized;
  }
  if (path.basename(normalized) === "Project.toml") {
    return normalized;
  }
  return path.join(normalized, "Project.toml");
}

function toRepoRelativePath(inputPath: string, workspaceRoot: string): string {
  if (!inputPath || !path.isAbsolute(inputPath)) {
    return inputPath;
  }
  return path.relative(workspaceRoot, inputPath);
}

// Prefer the name used to log in over this node's own, since clusters often
// have several login nodes behind one name. Short names are likely local SSH
// aliases, which don't work for anyone else.
async function suggestSlurmHost(workspaceRoot: string): Promise<string> {
  const remoteHost = parseRemoteSshHost(
    vscode.workspace.workspaceFolders?.[0]?.uri.authority ?? "",
  );
  if (remoteHost?.includes(".")) {
    return remoteHost;
  }
  try {
    const { stdout } = await execFileAsync("hostname", [], {
      cwd: workspaceRoot,
      timeout: 2_000,
    });
    const hostname = stdout.trim();
    if (hostname.length > 0) {
      return hostname;
    }
  } catch {
    // Fallback if hostname cannot be detected.
  }
  return "localhost";
}

async function chooseSlurmOptionsForLaunch(
  environmentName: string,
  envDefaults: SlurmLaunchOptions | undefined,
  previous: SlurmLaunchOptions | undefined,
): Promise<SlurmLaunchOptions | undefined> {
  const values = await askForMissingSlurmResources(
    environmentName,
    envDefaults,
    previous,
  );
  if (!values) {
    return undefined;
  }
  const choice = await vscode.window.showQuickPick(
    [
      {
        label: "Use saved/default SLURM options",
        description: slurmOptionsToOptionList(values).join(" "),
        action: "use",
      },
      {
        label: "Modify SLURM options...",
        description: "Edit partition, time, CPUs, memory, GPUs, and more",
        action: "edit",
      },
    ],
    {
      title: "SLURM launch options",
      placeHolder: "Choose how to launch the SLURM notebook session",
      ignoreFocusOut: true,
    },
  );
  if (!choice) {
    return undefined;
  }
  if (choice.action === "use") {
    return values;
  }
  return await askForSlurmOptions(values);
}

async function askForSlurmSetupCommandsStep(): Promise<
  WizardStepResult<string[]>
> {
  const setupCommands: string[] = [];
  let addMore = true;

  while (addMore) {
    const result = await showInputBoxStep({
      title: "SLURM setup command",
      prompt:
        "Enter a shell command to run before SLURM jobs (e.g., 'module load julia/1.11')",
      value: "",
      placeHolder: "leave blank to skip",
      canGoBack: setupCommands.length > 0,
    });

    if (result.kind === "cancel") {
      return result;
    }

    if (result.kind === "back") {
      if (setupCommands.length === 0) {
        return { kind: "back" };
      }
      // Remove the last command
      setupCommands.pop();
      continue;
    }

    const trimmedCmd = result.value.trim();
    if (trimmedCmd.length > 0) {
      setupCommands.push(trimmedCmd);
    } else {
      addMore = false;
    }
  }

  return { kind: "value", value: setupCommands };
}

const SLURM_OPTION_PROMPTS: Record<
  keyof SlurmLaunchOptions,
  { title: string; prompt: string }
> = {
  partition: {
    title: "--partition",
    prompt: "Partition (queue) to run in",
  },
  time: {
    title: "--time",
    prompt: "Time limit, in minutes or as HH:MM:SS",
  },
  cpus: { title: "--cpus-per-task", prompt: "Number of CPUs" },
  mem: { title: "--mem", prompt: "Memory, e.g., 16G" },
  gpus: {
    title: "--gpus",
    prompt: "GPU count or type:count, e.g., 1 or a100:1",
  },
  extra: {
    title: "Additional srun options",
    prompt: "Raw options appended as-is, e.g., --account=myaccount",
  },
};

// Ask for SLURM options one at a time, so Back steps through them
async function askForSlurmOptionFields(
  fields: Array<keyof SlurmLaunchOptions>,
  initial: SlurmLaunchOptions,
  options?: { canGoBack?: boolean; titleNote?: string },
): Promise<WizardStepResult<SlurmLaunchOptions>> {
  const values: SlurmLaunchOptions = { ...initial };
  let step = 0;
  while (step < fields.length) {
    const field = fields[step];
    const { title, prompt } = SLURM_OPTION_PROMPTS[field];
    const result = await showInputBoxStep({
      title: `SLURM ${title}${options?.titleNote ?? ""} (${step + 1}/${
        fields.length
      })`,
      prompt,
      value: values[field] ?? "",
      placeHolder: "leave blank for the cluster default",
      canGoBack: step > 0 || options?.canGoBack,
    });
    if (result.kind === "cancel") {
      return result;
    }
    if (result.kind === "back") {
      if (step === 0) {
        return result;
      }
      step--;
      continue;
    }
    values[field] = result.value;
    step++;
  }
  return { kind: "value", value: compactSlurmOptions(values) };
}

async function askForSlurmOptionsWizard(
  defaults: SlurmLaunchOptions,
): Promise<WizardStepResult<SlurmLaunchOptions>> {
  return await askForSlurmOptionFields(
    ["partition", "time", "cpus", "mem", "gpus", "extra"],
    defaults,
    { canGoBack: true },
  );
}

// Ask for the resources an environment leaves unset, so a notebook job doesn't
// silently get the cluster's defaults. Previous answers are prefilled.
async function askForMissingSlurmResources(
  environmentName: string,
  envDefaults: SlurmLaunchOptions | undefined,
  previous: SlurmLaunchOptions | undefined,
): Promise<SlurmLaunchOptions | undefined> {
  const values = mergeSlurmOptions(
    mergeSlurmOptions({ time: DEFAULT_NOTEBOOK_SLURM_TIME }, previous),
    envDefaults,
  );
  const missing = getMissingSlurmResources(envDefaults);
  if (missing.length === 0) {
    return values;
  }
  const result = await askForSlurmOptionFields(missing, values, {
    titleNote: ` (not set in '${environmentName}')`,
  });
  return result.kind === "value" ? result.value : undefined;
}

async function runCreateCondaEnvironmentWizard(
  workspaceRoot: string,
  environments: Record<string, CalkitEnvironment>,
): Promise<string | "__back__" | undefined> {
  let name = "my-conda-env";
  let envPath = "environment.yml";
  let step = 0;

  while (step >= 0) {
    if (step === 0) {
      const nameStep = await showInputBoxStep({
        title: "Environment name",
        prompt: "Unique environment name in calkit.yaml",
        value: name,
        canGoBack: true,
        validateInput: (value) => {
          const trimmed = value.trim();
          if (trimmed.length === 0) {
            return "Environment name is required";
          }
          if (trimmed.includes(":")) {
            return "Environment names cannot contain ':'";
          }
          if (trimmed in environments) {
            return "An environment with this name already exists";
          }
          return undefined;
        },
      });
      if (nameStep.kind === "cancel") {
        return undefined;
      }
      if (nameStep.kind === "back") {
        return "__back__";
      }
      name = nameStep.value.trim();
      step = 1;
      continue;
    }

    const pathStep = await showInputBoxStep({
      title: "Conda environment.yml path",
      prompt: "Path to conda environment file, relative to the repo root",
      value: envPath,
      placeHolder: "e.g., environment.yml or env/conda-env.yml",
      canGoBack: true,
      validateInput: (value) => {
        const trimmed = value.trim();
        if (trimmed.length === 0) {
          return "Path is required";
        }
        if (!trimmed.endsWith(".yml") && !trimmed.endsWith(".yaml")) {
          return "Path must end with .yml or .yaml";
        }
        return undefined;
      },
    });
    if (pathStep.kind === "cancel") {
      return undefined;
    }
    if (pathStep.kind === "back") {
      step = 0;
      continue;
    }
    envPath = toRepoRelativePath(pathStep.value.trim(), workspaceRoot);

    try {
      await execFileAsync(
        "calkit",
        ["new", "conda-env", "--name", name, "--path", envPath, "--no-commit"],
        { cwd: workspaceRoot },
      );

      void vscode.window.showInformationMessage(
        `Created Conda environment '${name}' in calkit.yaml.`,
      );
      return name;
    } catch (error: unknown) {
      const err = error as {
        stderr?: string;
        message?: string;
      };
      const details = (err.stderr || err.message || "").trim();
      log(`Failed to create conda environment: ${details}`);
      void vscode.window.showErrorMessage(
        `Failed to create conda environment: ${details || "unknown error"}`,
      );
      return undefined;
    }
  }

  return undefined;
}

async function runCreateUvEnvironmentWizard(
  workspaceRoot: string,
  environments: Record<string, CalkitEnvironment>,
): Promise<string | "__back__" | undefined> {
  let name = "py";
  let pyprojectPath = "pyproject.toml";
  let step = 0;

  while (step >= 0) {
    if (step === 0) {
      const nameStep = await showInputBoxStep({
        title: "Environment name",
        prompt: "Unique environment name in calkit.yaml",
        value: name,
        canGoBack: true,
        validateInput: (value) => {
          const trimmed = value.trim();
          if (trimmed.length === 0) {
            return "Environment name is required";
          }
          if (trimmed.includes(":")) {
            return "Environment names cannot contain ':'";
          }
          if (trimmed in environments) {
            return "An environment with this name already exists";
          }
          return undefined;
        },
      });
      if (nameStep.kind === "cancel") {
        return undefined;
      }
      if (nameStep.kind === "back") {
        return "__back__";
      }
      name = nameStep.value.trim();
      step = 1;
      continue;
    }

    const pathStep = await showInputBoxStep({
      title: "uv pyproject.toml path",
      prompt: "Path to pyproject.toml, relative to the repo root",
      value: pyprojectPath,
      placeHolder: "e.g., pyproject.toml or .calkit/envs/my-uv/pyproject.toml",
      canGoBack: true,
      validateInput: (value) => {
        const trimmed = value.trim();
        if (trimmed.length === 0) {
          return "Path is required";
        }
        if (!trimmed.endsWith("pyproject.toml")) {
          return "Path must end with pyproject.toml";
        }
        return undefined;
      },
    });
    if (pathStep.kind === "cancel") {
      return undefined;
    }
    if (pathStep.kind === "back") {
      step = 0;
      continue;
    }
    pyprojectPath = toRepoRelativePath(pathStep.value.trim(), workspaceRoot);

    try {
      await execFileAsync(
        "calkit",
        [
          "new",
          "uv-env",
          "--name",
          name,
          "--path",
          pyprojectPath,
          "--no-commit",
          // Only notebooks use this wizard, and they need a kernel
          "ipykernel",
        ],
        { cwd: workspaceRoot },
      );

      void vscode.window.showInformationMessage(
        `Created uv environment '${name}' in calkit.yaml.`,
      );
      return name;
    } catch (error: unknown) {
      const err = error as {
        stderr?: string;
        message?: string;
      };
      const details = (err.stderr || err.message || "").trim();
      log(`Failed to create uv environment: ${details}`);
      void vscode.window.showErrorMessage(
        `Failed to create uv environment: ${details || "unknown error"}`,
      );
      return undefined;
    }
  }

  return undefined;
}

function getActiveNotebookUriKey(): string | undefined {
  return vscode.window.activeNotebookEditor?.notebook.uri.toString();
}

function getNotebookRelativePathForUri(
  workspaceRoot: string,
  notebookUri: string,
): string | undefined {
  const uri = vscode.Uri.parse(notebookUri);
  const relativePath = path.relative(workspaceRoot, uri.fsPath);
  return relativePath.replace(/\\/g, "/");
}

// The project a notebook runs in: the nearest folder above it with a
// calkit.yaml, declared as a subproject or not, or else the workspace root.
// Its environments and stages are found, and its commands run, from there.
function getNotebookProjectRoot(
  notebookUri?: vscode.Uri | string,
): string | undefined {
  const workspaceRoot = getWorkspaceRoot();
  const uri =
    typeof notebookUri === "string"
      ? vscode.Uri.parse(notebookUri)
      : notebookUri ?? vscode.window.activeNotebookEditor?.notebook.uri;
  if (!workspaceRoot || !uri) {
    return workspaceRoot;
  }
  const relPath = path.relative(workspaceRoot, uri.fsPath).replace(/\\/g, "/");
  return path.join(
    workspaceRoot,
    findProjectDir(relPath, (d) =>
      fs.existsSync(path.join(workspaceRoot, d, "calkit.yaml")),
    ),
  );
}

function getActiveNotebookRelativePath(
  workspaceRoot: string,
): string | undefined {
  const notebookUri = vscode.window.activeNotebookEditor?.notebook.uri;
  if (!notebookUri) {
    return undefined;
  }
  const notebookPath = notebookUri.fsPath;
  const relativePath = path.relative(workspaceRoot, notebookPath);
  // Use forward slashes for consistency in calkit.yaml
  return relativePath.replace(/\\/g, "/");
}

function getNotebookLaunchProfiles(
  context: vscode.ExtensionContext,
): Record<string, NotebookLaunchProfile> {
  return (
    context.workspaceState.get<Record<string, NotebookLaunchProfile>>(
      STATE_KEY_NOTEBOOK_PROFILES,
      {},
    ) ?? {}
  );
}

async function saveLaunchProfileForNotebookUri(
  context: vscode.ExtensionContext,
  notebookUri: string,
  profile: Omit<NotebookLaunchProfile, "notebookUri">,
): Promise<void> {
  const allProfiles = getNotebookLaunchProfiles(context);
  allProfiles[notebookUri] = {
    notebookUri,
    ...profile,
  };
  await context.workspaceState.update(STATE_KEY_NOTEBOOK_PROFILES, allProfiles);
}

function getLaunchProfileForActiveNotebook(
  context: vscode.ExtensionContext,
): NotebookLaunchProfile | undefined {
  const notebookUri = getActiveNotebookUriKey();
  if (!notebookUri) {
    return undefined;
  }
  return getLaunchProfileForNotebookUri(context, notebookUri);
}

function getLaunchProfileForNotebookUri(
  context: vscode.ExtensionContext,
  notebookUri: string,
): NotebookLaunchProfile | undefined {
  return getNotebookLaunchProfiles(context)[notebookUri];
}

function hasRunningServerSession(
  kind: ActiveJupyterServerSession["kind"],
  notebookUri?: string,
): boolean {
  if (
    !isProcessRunning(jupyterServerProcess) ||
    activeJupyterServerSession?.kind !== kind
  ) {
    return false;
  }
  if (notebookUri && activeJupyterServerSession.notebookUri !== notebookUri) {
    return false;
  }
  return true;
}

// Open the environment editor webview for a named environment, resolving its
// spec file the same way for the sidebar "Edit Environment" action and the
// notebook toolbar "Edit Notebook Environment" action.
async function openEnvironmentEditor(
  context: vscode.ExtensionContext,
  workspaceRoot: string,
  envName: string,
): Promise<void> {
  // A subproject's environment is edited in its own calkit.yaml, with its
  // spec path from there
  const project = projectForName(workspaceRoot, envName);
  const env = (await readCalkitConfig(project.projectDir))?.environments?.[
    project.name
  ];
  const descSpecPath = currentEnvDescriptions?.[envName]?.spec_path;
  const specPath = descSpecPath
    ? path
        .relative(project.projectDir, path.join(workspaceRoot, descSpecPath))
        .replace(/\\/g, "/")
    : typeof env?.path === "string"
    ? env.path
    : undefined;
  await showEnvCreatorWebview(
    context,
    project.projectDir,
    project.name,
    env,
    specPath,
  );
}

async function getConfiguredCandidateForNotebookPath(
  workspaceRoot: string,
  notebookRelativePath: string,
): Promise<CalkitEnvNotebookKernelSource | undefined> {
  const info = await readCalkitConfig(workspaceRoot);
  if (!info) {
    return undefined;
  }

  return resolveConfiguredCandidateForNotebookPath(info, notebookRelativePath);
}

async function autoSelectEnvironmentForActiveNotebook(
  context: vscode.ExtensionContext,
): Promise<void> {
  const workspaceRoot = getNotebookProjectRoot();
  if (!workspaceRoot) {
    return;
  }

  const notebookUri = getActiveNotebookUriKey();
  if (!notebookUri) {
    return;
  }

  if (autoSelectingNotebookUris.has(notebookUri)) {
    return;
  }

  const notebookRelativePath = getActiveNotebookRelativePath(workspaceRoot);
  if (!notebookRelativePath) {
    return;
  }

  const configuredCandidate = await getConfiguredCandidateForNotebookPath(
    workspaceRoot,
    notebookRelativePath,
  );
  if (!configuredCandidate) {
    log(
      `No environment configured in calkit.yaml for notebook ${notebookRelativePath}`,
    );
    return;
  }

  // Show the SLURM auto-start confirmation as early as possible when there is
  // no active session, so users don't wait through kernel checks first.
  if (
    configuredCandidate.outerSlurmEnvironment &&
    !hasRunningServerSession("slurm", notebookUri)
  ) {
    if (slurmAutoStartSuppressedThisSession.has(notebookUri)) {
      log(
        `Skipping auto-start for '${configuredCandidate.environmentName}' because this notebook's SLURM session was stopped and requires explicit restart.`,
      );
      await refreshNotebookToolbarContext(context);
      return;
    }

    if (slurmAutoStartDeclinedThisSession.has(notebookUri)) {
      log(
        `Skipping auto-start for '${configuredCandidate.environmentName}' because it was declined earlier in this session.`,
      );
      await refreshNotebookToolbarContext(context);
      return;
    }

    const shouldStart = await confirmAutoStartSlurmNotebookSession(
      configuredCandidate.environmentName,
      notebookRelativePath,
    );
    if (!shouldStart) {
      slurmAutoStartDeclinedThisSession.add(notebookUri);
      await refreshNotebookToolbarContext(context);
      return;
    }

    slurmAutoStartDeclinedThisSession.delete(notebookUri);
  }

  const config = await readCalkitConfig(workspaceRoot);
  if (!config) {
    return;
  }

  // If this notebook has already been configured in this session,
  // check if the kernel matches and skip if it does.
  // This avoids re-checking the environment when switching tabs.
  if (configuredNotebooksThisSession.has(notebookUri)) {
    const expectedKernelName = await getExpectedKernelNameForEnvironment(
      workspaceRoot,
      configuredCandidate.innerEnvironment,
      "-e",
    );
    if (expectedKernelName) {
      const selectedKernelName =
        getSelectedKernelNameForActiveNotebook(notebookUri);
      const hasMatchingServer = configuredCandidate.outerSlurmEnvironment
        ? hasRunningServerSession("slurm", notebookUri)
        : true;
      if (selectedKernelName === expectedKernelName && hasMatchingServer) {
        log(
          `Notebook kernel '${selectedKernelName}' already matches the calkit environment '${configuredCandidate.environmentName}'; skipping re-selection.`,
        );
        return;
      }
    }
  }

  autoSelectingNotebookUris.add(notebookUri);

  try {
    log(
      `Auto-selecting calkit.yaml environment '${configuredCandidate.environmentName}' for notebook ${notebookRelativePath}.`,
    );

    if (configuredCandidate.outerSlurmEnvironment) {
      await saveLaunchProfileForNotebookUri(context, notebookUri, {
        environmentName: configuredCandidate.environmentName,
        innerEnvironment: configuredCandidate.innerEnvironment,
        innerKind: configuredCandidate.innerKind,
        outerSlurmEnvironment: configuredCandidate.outerSlurmEnvironment,
        // Kept for prefilling; the launch merges in the env's defaults
        slurmOptions: getLaunchProfileForNotebookUri(context, notebookUri)
          ?.slurmOptions,
        preferredPort: getDefaultPort(),
      });

      if (hasRunningServerSession("slurm", notebookUri)) {
        log(
          `Reusing running SLURM notebook session for '${configuredCandidate.environmentName}' and ensuring the kernel is selected.`,
        );
        const expectedKernel = await getExpectedKernelSpecForEnvironment(
          workspaceRoot,
          configuredCandidate.innerEnvironment,
          "-e",
        );
        const kernelId = expectedKernel
          ? await trySelectExpectedKernelFromAvailableCandidates({
              kernelName: expectedKernel.kernelName,
              displayName: expectedKernel.displayName,
              notebookUri,
            })
          : undefined;
        if (kernelId) {
          configuredNotebooksThisSession.add(notebookUri);
        }
      } else {
        log(
          `Auto-starting SLURM notebook session for '${configuredCandidate.environmentName}'.`,
        );
        const connected = await startSlurmJobForActiveNotebook(
          context,
          notebookUri,
        );
        if (connected) {
          configuredNotebooksThisSession.add(notebookUri);
        }
      }

      await refreshNotebookToolbarContext(context);
      return;
    }

    const kernelId = await registerAndSelectKernel(
      workspaceRoot,
      configuredCandidate.innerEnvironment,
      "-e",
      notebookUri,
      configuredCandidate.innerKind,
    );
    if (kernelId) {
      log(
        `Auto-selected kernel ${kernelId} for environment ${configuredCandidate.environmentName}`,
      );
      configuredNotebooksThisSession.add(notebookUri);
    }

    await refreshNotebookToolbarContext(context);
  } finally {
    autoSelectingNotebookUris.delete(notebookUri);
  }
}

async function askForSlurmOptions(
  defaults: SlurmLaunchOptions,
): Promise<SlurmLaunchOptions | undefined> {
  const result = await askForSlurmOptionFields(
    ["partition", "time", "cpus", "mem", "gpus", "extra"],
    defaults,
  );
  return result.kind === "value" ? result.value : undefined;
}

async function confirmAutoStartSlurmNotebookSession(
  environmentName: string,
  notebookPath: string,
): Promise<boolean> {
  const choice = await vscode.window.showWarningMessage(
    `Notebook '${notebookPath}' is configured to run in '${environmentName}', which starts a SLURM job. Start it now?`,
    "Start SLURM Job",
    "Not Now",
  );
  return choice === "Start SLURM Job";
}

function getDefaultPort(): number {
  const configured = vscode.workspace
    .getConfiguration("calkit.notebook")
    .get<number>("defaultJupyterPort", 8888);
  return configured > 0 ? configured : 8888;
}

function buildLaunchCommand(
  picked: CalkitEnvNotebookKernelSource,
  workspaceRoot: string,
  config: CalkitInfo,
  port: number,
  slurmOptions?: SlurmLaunchOptions,
  serverToken?: string,
  dockerContainerName?: string,
  defaultKernelName?: string,
  notebookRelativePath?: string,
): string {
  const cdPart = `cd ${shQuote(workspaceRoot)}`;
  const checkPart = `calkit check env -n ${shQuote(picked.innerEnvironment)}`;
  // For non-docker environments, check the kernel (with --no-check to skip
  // redundant env check since we already do calkit check env above)
  const kernelCheckPart =
    picked.innerKind !== "docker"
      ? `calkit nb check-kernel -e ${shQuote(
          picked.innerEnvironment,
        )} --no-check`
      : "";

  // Docker and Slurm need ip=0.0.0.0 and token for external access
  const needsExternalAccess =
    picked.outerSlurmEnvironment || picked.innerKind === "docker";
  const defaultKernelFlag = buildDefaultKernelFlag(defaultKernelName);
  const jupyterPart = needsExternalAccess
    ? `calkit jupyter lab --ip=0.0.0.0 --no-browser --port=${port}${
        serverToken ? ` --IdentityProvider.token=${shQuote(serverToken)}` : ""
      }${defaultKernelFlag}`
    : `calkit jupyter lab --no-browser --IdentityProvider.token='' --ServerApp.password='' --port=${port}${defaultKernelFlag}`;

  const xenvPart = `calkit xenv -n ${shQuote(
    picked.innerEnvironment,
  )} -- ${jupyterPart}`;

  const prefixParts = [cdPart];
  // Check env first, then check kernel (without redundant env check)
  if (picked.innerKind === "docker") {
    prefixParts.push(checkPart);
  } else {
    prefixParts.push(checkPart, kernelCheckPart);
  }

  if (!picked.outerSlurmEnvironment) {
    // uv/julia kernels can be registered up front and used directly by Jupyter.
    if (needsKernelRegistration(picked.innerKind)) {
      return `${prefixParts.join(" && ")} && ${jupyterPart}`;
    }

    // Docker environments launch Jupyter inside the container
    if (picked.innerKind === "docker") {
      return buildDockerRunCommand(
        picked,
        workspaceRoot,
        config,
        port,
        serverToken,
        dockerContainerName,
      );
    }
    return `${prefixParts.join(" && ")} && ${xenvPart}`;
  }

  const slurmSetupCommands = getEffectiveSlurmSetupCommands(
    config,
    picked,
    notebookRelativePath,
  );
  const opts = slurmOptionsToOptionList(slurmOptions ?? {});
  // For a SLURM outer environment, run jupyter directly under srun.
  // Run checks and launch in the same remote shell so setup side effects
  // (e.g., module loads) apply to both kernel checks and Jupyter startup.
  // The server runs on a compute node, so it must listen on all interfaces
  // for VS Code to reach it from the login node.
  const rawJupyterCmd = `calkit jupyter lab --ip=0.0.0.0 --no-browser --port=${port}${
    serverToken ? ` --IdentityProvider.token=${shQuote(serverToken)}` : ""
  }${defaultKernelFlag}`;
  const remoteParts = [
    `echo "${SLURM_NODE_MARKER}$(hostname)"`,
    ...slurmSetupCommands,
    checkPart,
    ...(picked.innerKind === "docker" ? [] : [kernelCheckPart]),
    rawJupyterCmd,
  ];
  const remoteCmd = remoteParts.join(" && ");
  const srunOptions = opts.join(" ");
  const srunPart =
    `srun -J ckvscode --kill-on-bad-exit ${srunOptions} bash -lc ${shQuote(
      remoteCmd,
    )}`.trim();
  return `${cdPart} && ${srunPart}`;
}

function getEffectiveSlurmSetupCommands(
  config: CalkitInfo,
  picked: CalkitEnvNotebookKernelSource,
  notebookRelativePath?: string,
): string[] {
  if (!picked.outerSlurmEnvironment) {
    return [];
  }
  const env = config.environments?.[picked.outerSlurmEnvironment];
  const envSetup = Array.isArray(env?.default_setup)
    ? env.default_setup
        .map((cmd) => (typeof cmd === "string" ? cmd.trim() : ""))
        .filter((cmd) => cmd.length > 0)
    : [];
  const stageSetup = getNotebookStageSlurmSetupCommands(
    config,
    notebookRelativePath,
    picked.environmentName,
  );
  const merged = [...envSetup, ...stageSetup];
  return merged.filter((cmd, idx) => merged.indexOf(cmd) === idx);
}

function getNotebookStageSlurmSetupCommands(
  config: CalkitInfo,
  notebookRelativePath: string | undefined,
  environmentName: string,
): string[] {
  if (!notebookRelativePath) {
    return [];
  }
  const targetPath = normalizeConfigPath(notebookRelativePath);
  const stages = config.pipeline?.stages;
  if (!stages) {
    return [];
  }
  for (const stage of Object.values(stages)) {
    if (stage.kind !== "jupyter-notebook") {
      continue;
    }
    if (stage.environment !== environmentName) {
      continue;
    }
    const stagePath =
      typeof stage.notebook_path === "string"
        ? normalizeConfigPath(stage.notebook_path)
        : undefined;
    if (stagePath !== targetPath) {
      continue;
    }
    const setup = stage.slurm?.setup;
    if (!Array.isArray(setup)) {
      return [];
    }
    return setup
      .map((cmd) => (typeof cmd === "string" ? cmd.trim() : ""))
      .filter((cmd) => cmd.length > 0);
  }
  return [];
}

function normalizeConfigPath(pathText: string): string {
  return pathText.replace(/\\/g, "/");
}

function buildDefaultKernelFlag(kernelName?: string): string {
  return kernelName?.trim()
    ? ` --MappingKernelManager.default_kernel_name=${shQuote(
        kernelName.trim(),
      )}`
    : "";
}

function buildDockerRunCommand(
  picked: CalkitEnvNotebookKernelSource,
  workspaceRoot: string,
  config: CalkitInfo,
  port: number,
  serverToken?: string,
  containerName?: string,
): string {
  const env = config.environments?.[picked.innerEnvironment];
  if (!env) {
    throw new Error(`Environment ${picked.innerEnvironment} not found`);
  }

  const image = env.image || picked.innerEnvironment;
  const wdir = env.wdir || "/work";

  const dockerArgs: string[] = ["docker", "run"];

  // Platform
  if (env.platform) {
    dockerArgs.push("--platform", env.platform);
  }

  // Environment variables
  if (env.env_vars) {
    for (const [key, value] of Object.entries(env.env_vars)) {
      dockerArgs.push("-e", `${key}=${value}`);
    }
  }

  // GPUs
  if (env.gpus) {
    dockerArgs.push("--gpus", env.gpus);
  }

  // Port mapping - ensure Jupyter port is mapped
  const portMapped = env.ports?.some((p: string) => p.includes(`${port}`));
  if (!portMapped) {
    dockerArgs.push("-p", `${port}:${port}`);
  }
  if (env.ports) {
    for (const portSpec of env.ports) {
      // Skip if we already added this port
      if (!portSpec.includes(`${port}`)) {
        dockerArgs.push("-p", portSpec);
      }
    }
  }

  // User mapping (defaults to current user)
  if (env.user !== undefined) {
    dockerArgs.push("--user", env.user);
  }

  // Additional args from environment config
  if (env.args) {
    dockerArgs.push(...env.args);
  }

  // Standard docker run flags for background execution
  dockerArgs.push("--rm");
  if (containerName) {
    dockerArgs.push("--name", containerName);
  }

  // Working directory and volume mount
  dockerArgs.push("-w", wdir);
  dockerArgs.push("-v", `${workspaceRoot}:${wdir}`);

  // Image name
  dockerArgs.push(image);

  // Jupyter command (no need for --ip=0.0.0.0 with port mapping)
  const tokenArg = serverToken
    ? `--IdentityProvider.token=${shQuote(serverToken)}`
    : "";
  dockerArgs.push(
    "sh",
    "-c",
    `jupyter lab --no-browser --port=${port} ${tokenArg}`.trim(),
  );

  const dockerCmd = dockerArgs.map(shQuote).join(" ");

  // Prepend environment check to lock the environment
  const cdPart = `cd ${shQuote(workspaceRoot)}`;
  const checkPart = `calkit check env -n ${shQuote(picked.innerEnvironment)}`;

  return `${cdPart} && ${checkPart} && ${dockerCmd}`;
}

function needsKernelRegistration(kind: EnvKind): boolean {
  return kernelRegistrationKinds.has(kind);
}

function createServerToken(): string {
  return `calkit-${Math.random().toString(36).slice(2, 12)}`;
}

function getManagedDockerContainerName(envName: string, port: number): string {
  const safeEnv = envName.toLowerCase().replace(/[^a-z0-9_.-]/g, "-");
  return `calkit-nb-${safeEnv}-${port}`;
}

async function stopManagedDockerContainerIfExists(
  containerName: string,
): Promise<void> {
  try {
    await execFileAsync("docker", ["rm", "-f", containerName]);
    log(`Removed existing managed Docker container: ${containerName}`);
  } catch {
    // Container not found or not running; nothing to do.
  }
}

async function waitForPortToBeFree(
  port: number,
  timeoutMs = 5_000,
): Promise<boolean> {
  const started = Date.now();
  while (Date.now() - started < timeoutMs) {
    if (await isPortFree(port)) {
      return true;
    }
    await sleep(250);
  }
  return false;
}

async function isPortFree(port: number): Promise<boolean> {
  return await new Promise<boolean>((resolve) => {
    const server = net.createServer();
    server.unref();

    server.once("error", (err: NodeJS.ErrnoException) => {
      if (err.code === "EADDRINUSE") {
        resolve(false);
      } else {
        resolve(false);
      }
    });

    server.listen(port, "127.0.0.1", () => {
      server.close(() => resolve(true));
    });
  });
}

async function selectExistingJupyterServer(uri: string): Promise<boolean> {
  // Try a few command shapes; Jupyter command contracts vary across versions.
  const attempts: Array<{ command: string; args: unknown[] }> = [
    { command: "jupyter.selectjupyteruri", args: [uri] },
    { command: "jupyter.selectjupyteruri", args: [{ uri }] },
    { command: "jupyter.commandLineSelectJupyterURI", args: [uri] },
    { command: "jupyter.selectjupyteruri", args: [] },
  ];

  for (const attempt of attempts) {
    try {
      await vscode.commands.executeCommand(attempt.command, ...attempt.args);
      return true;
    } catch {
      // Try next command signature.
    }
  }

  return false;
}

async function switchToLocalJupyterServerSilently(): Promise<boolean> {
  // Best effort: move notebooks off a dead remote server after SLURM stop.
  const attempts: Array<{ command: string; args: unknown[] }> = [
    { command: "jupyter.selectjupyteruri", args: ["local"] },
    { command: "jupyter.selectjupyteruri", args: [{ uri: "local" }] },
    { command: "jupyter.commandLineSelectJupyterURI", args: ["local"] },
    { command: "jupyter.selectjupyteruri", args: [""] },
    { command: "jupyter.selectjupyteruri", args: [{ uri: "" }] },
  ];

  for (const attempt of attempts) {
    try {
      await vscode.commands.executeCommand(attempt.command, ...attempt.args);
      return true;
    } catch {
      // Try next signature.
    }
  }

  return false;
}

async function waitForServerReady(
  uri: string,
  options?: {
    sessionKind?: ActiveJupyterServerSession["kind"];
    notebookUri?: string;
  },
  timeoutMs = 300_000,
  pollMs = 1_000,
): Promise<boolean> {
  const started = Date.now();
  while (Date.now() - started < timeoutMs) {
    if (
      options?.sessionKind &&
      !hasRunningServerSession(options.sessionKind, options.notebookUri)
    ) {
      return false;
    }
    if (await isHttpEndpointReachable(uri)) {
      return true;
    }
    await sleep(pollMs);
  }
  return false;
}

// Wait for a SLURM job's Jupyter server to report its compute node and port,
// which can take a while if the job is queued.
async function waitForSlurmServerUri(
  serverToken: string,
  notebookUri?: string,
  timeoutMs = 300_000,
  pollMs = 1_000,
): Promise<string | undefined> {
  const started = Date.now();
  while (Date.now() - started < timeoutMs) {
    if (!hasRunningServerSession("slurm", notebookUri)) {
      void vscode.window.showWarningMessage(
        "SLURM Jupyter server failed to start. See Calkit output for details.",
      );
      return undefined;
    }
    const { host, port } = activeJupyterServerSession ?? {};
    if (host && port) {
      return `http://${host}:${port}/lab?token=${encodeURIComponent(
        serverToken,
      )}`;
    }
    await sleep(pollMs);
  }
  void vscode.window.showWarningMessage(
    "SLURM job has not started Jupyter after 5 minutes (may be queued). See Calkit output.",
  );
  return undefined;
}

async function isHttpEndpointReachable(targetUrl: string): Promise<boolean> {
  return await new Promise<boolean>((resolve) => {
    let parsed: URL;
    try {
      parsed = new URL(targetUrl);
    } catch {
      resolve(false);
      return;
    }

    const client = parsed.protocol === "https:" ? https : http;
    const req = client.request(
      {
        method: "GET",
        hostname: parsed.hostname,
        port: parsed.port,
        path: `${parsed.pathname}${parsed.search}`,
        timeout: 1_500,
      },
      (res) => {
        // Any HTTP response means the server is accepting connections.
        res.resume();
        resolve(true);
      },
    );

    req.on("timeout", () => {
      req.destroy();
      resolve(false);
    });
    req.on("error", () => resolve(false));
    req.end();
  });
}

async function registerAndSelectKernel(
  workspaceRoot: string,
  envName: string,
  envFlag: "-n" | "-e",
  expectedNotebookUri?: string,
  kind?: EnvKind,
): Promise<string | undefined> {
  log(`Registering and selecting kernel for env: ${envName} (kind=${kind})`);

  return await withKernelProgress(
    "Checking environment and setting kernel...",
    async () => {
      const kernelSpec = await getExpectedKernelSpecForEnvironment(
        workspaceRoot,
        envName,
        envFlag,
        true,
      );
      if (!kernelSpec) {
        return undefined;
      }

      const { kernelName, displayName } = kernelSpec;
      log(`Extracted kernel name: ${kernelName}`);

      const selectedKernelId = await tryAutoSelectKernel(
        kernelName,
        displayName,
        expectedNotebookUri,
      );

      if (selectedKernelId) {
        log(`Kernel selection successful`);
        return selectedKernelId;
      }

      log(`Kernel selection failed or unconfirmed`);
      // Picked again when it's showing, e.g., after switching back to it
      if (!getNotebookEditorForUri(expectedNotebookUri)) {
        return undefined;
      }
      void vscode.window.showWarningMessage(
        `Kernel '${kernelName}' was registered but auto-selection timed out. It should appear in the notebook kernel picker (top-right).`,
      );
      return undefined;
    },
  );
}

async function tryAutoSelectKernel(
  kernelName: string,
  displayName?: string,
  expectedNotebookUri?: string,
): Promise<string | undefined> {
  const editor = getNotebookEditorForUri(expectedNotebookUri);
  if (!editor) {
    if (expectedNotebookUri) {
      log(
        `No notebook editor found for kernel selection (target=${expectedNotebookUri})`,
      );
    } else {
      log("No active notebook editor found for kernel selection");
    }
    return undefined;
  }

  log(`Attempting to select kernel: ${kernelName}`);
  const editorId = getActiveNotebookEditorId() ?? "(none)";
  log(`Editor ID: ${editorId}`);

  const selectedKernelId = await trySelectKernelViaNotebookApi(
    editor,
    kernelName,
    displayName,
  );
  if (selectedKernelId) {
    log(`Successfully selected kernel controller: ${selectedKernelId}`);
    return selectedKernelId;
  }

  log(`Failed to select kernel: ${kernelName}`);
  return undefined;
}

async function trySelectExpectedKernelFromAvailableCandidates(options: {
  kernelName: string;
  displayName?: string;
  existingKernelIds?: Set<string>;
  requireNewKernel?: boolean;
  notebookUri?: string;
}): Promise<string | undefined> {
  const editor = getNotebookEditorForUri(options.notebookUri);
  if (!editor) {
    return undefined;
  }

  const existingIds = options.existingKernelIds ?? new Set<string>();
  const requireNewKernel = options.requireNewKernel ?? false;

  for (let attempt = 0; attempt < 15; attempt++) {
    const resolved = await getResolvedNotebookKernels(editor);
    if (!Array.isArray(resolved) || resolved.length === 0) {
      await sleep(400);
      continue;
    }

    const candidates = resolved.filter((kernel) => {
      const id = kernel.id ?? "";
      return id.includes("/");
    });

    const candidatePool = requireNewKernel
      ? candidates.filter((kernel) => {
          const id = kernel.id ?? "";
          return id.length > 0 && !existingIds.has(id);
        })
      : candidates;

    if (requireNewKernel && candidatePool.length === 0) {
      await sleep(400);
      continue;
    }

    const matchingCandidates = candidatePool.filter((candidate) =>
      kernelMatchesPreference(
        candidate,
        options.kernelName,
        options.displayName,
      ),
    );

    if (matchingCandidates.length === 0) {
      await sleep(400);
      continue;
    }

    const sorted = [...matchingCandidates].sort((a, b) => {
      const sa = scoreKernelCandidate(
        a,
        "",
        options.kernelName,
        options.displayName,
      );
      const sb = scoreKernelCandidate(
        b,
        "",
        options.kernelName,
        options.displayName,
      );
      return sb - sa;
    });

    for (const candidate of sorted) {
      const id = candidate.id ?? "";
      const slash = id.indexOf("/");
      if (slash <= 0 || slash >= id.length - 1) {
        continue;
      }

      const extension = id.slice(0, slash);
      const controllerId = id.slice(slash + 1);

      try {
        await vscode.commands.executeCommand("notebook.selectKernel", {
          extension,
          id: controllerId,
          notebookEditor: editor,
          skipIfAlreadySelected: false,
        });
        await sleep(500);

        if (
          await isKernelSelectedForActiveNotebook(options.kernelName, editor)
        ) {
          log(`Selected expected server kernel: ${id}`);
          return id;
        }

        log(
          `Selected expected kernel candidate '${id}', but metadata confirmation timed out. Assuming selection succeeded.`,
        );
        return id;
      } catch {
        // Try next candidate.
      }
    }

    await sleep(400);
  }

  log(
    `Could not find expected kernel '${options.kernelName}' from connected server candidates.`,
  );
  return undefined;
}

async function tryAutoSelectBestAvailableKernel(options?: {
  existingKernelIds?: Set<string>;
  requireNewKernel?: boolean;
  preferredKernelName?: string;
  preferredDisplayName?: string;
  requirePreferredMatch?: boolean;
}): Promise<string | undefined> {
  const editor = vscode.window.activeNotebookEditor;
  if (!editor) {
    return undefined;
  }

  const languageHint = getNotebookLanguageHint(editor).toLowerCase();
  const existingIds = options?.existingKernelIds ?? new Set<string>();
  const requireNewKernel = options?.requireNewKernel ?? false;
  const preferredKernelName = options?.preferredKernelName;
  const preferredDisplayName = options?.preferredDisplayName;
  const requirePreferredMatch = options?.requirePreferredMatch ?? false;

  for (let attempt = 0; attempt < 15; attempt++) {
    const resolved = await getResolvedNotebookKernels(editor);

    if (!Array.isArray(resolved) || resolved.length === 0) {
      await sleep(400);
      continue;
    }

    const candidates = resolved.filter((k) => {
      const id = k.id ?? "";
      return id.includes("/");
    });

    const newCandidates = candidates.filter((k) => {
      const id = k.id ?? "";
      return id.length > 0 && !existingIds.has(id);
    });

    const candidatePool = newCandidates.length > 0 ? newCandidates : candidates;
    if (requireNewKernel && newCandidates.length === 0) {
      await sleep(400);
      continue;
    }

    const preferredCandidates =
      preferredKernelName || preferredDisplayName
        ? candidatePool.filter((candidate) =>
            kernelMatchesPreference(
              candidate,
              preferredKernelName,
              preferredDisplayName,
            ),
          )
        : [];
    if (
      requirePreferredMatch &&
      (preferredKernelName || preferredDisplayName) &&
      preferredCandidates.length === 0
    ) {
      await sleep(400);
      continue;
    }

    const selectionPool =
      preferredCandidates.length > 0 ? preferredCandidates : candidatePool;

    const sorted = [...selectionPool].sort((a, b) => {
      const sa = scoreKernelCandidate(
        a,
        languageHint,
        preferredKernelName,
        preferredDisplayName,
      );
      const sb = scoreKernelCandidate(
        b,
        languageHint,
        preferredKernelName,
        preferredDisplayName,
      );
      return sb - sa;
    });

    for (const candidate of sorted) {
      const id = candidate.id ?? "";
      const slash = id.indexOf("/");
      if (slash <= 0 || slash >= id.length - 1) {
        continue;
      }

      const extension = id.slice(0, slash);
      const controllerId = id.slice(slash + 1);

      try {
        await vscode.commands.executeCommand("notebook.selectKernel", {
          extension,
          id: controllerId,
          notebookEditor: editor,
          skipIfAlreadySelected: false,
        });
        await sleep(400);

        if (await hasAnyKernelSelectedForActiveNotebook()) {
          log(`Auto-selected best available kernel: ${id}`);
          return id;
        }
      } catch {
        // Try next candidate.
      }
    }

    await sleep(400);
  }

  return undefined;
}

function scoreKernelCandidate(
  kernel: {
    id?: string;
    label?: string;
    description?: string;
    detail?: string;
  },
  languageHint: string,
  preferredKernelName?: string,
  preferredDisplayName?: string,
): number {
  const id = (kernel.id ?? "").toLowerCase();
  const label = (kernel.label ?? "").toLowerCase();
  const desc = (kernel.description ?? "").toLowerCase();
  const detail = (kernel.detail ?? "").toLowerCase();

  let score = 0;

  if (id.startsWith("ms-toolsai.jupyter/")) {
    score += 50;
  }

  // A closer match comes first, e.g., the kernel registered for the
  // environment before another one whose name starts the same
  score +=
    1000 *
    getKernelMatchRank(
      kernel,
      preferredKernelName,
      preferredDisplayName,
      kernelEnvDirs.get((preferredKernelName ?? "").toLowerCase()),
    );

  if (languageHint.length > 0) {
    if (
      label.includes(languageHint) ||
      desc.includes(languageHint) ||
      detail.includes(languageHint)
    ) {
      score += 100;
    }
  }

  if (
    languageHint === "python" &&
    (label.includes("ipykernel") || label.includes("python"))
  ) {
    score += 30;
  }
  if (languageHint === "julia" && label.includes("julia")) {
    score += 30;
  }
  if (languageHint === "r" && label.includes("r")) {
    score += 30;
  }

  return score;
}

function kernelMatchesPreference(
  kernel: KernelController,
  kernelName?: string,
  displayName?: string,
): boolean {
  return (
    getKernelMatchRank(
      kernel,
      kernelName,
      displayName,
      kernelEnvDirs.get((kernelName ?? "").toLowerCase()),
    ) > 0
  );
}

function getNotebookLanguageHint(editor: vscode.NotebookEditor): string {
  const metadata = editor.notebook.metadata as any;
  const fromMetadata =
    metadata?.language_info?.name ?? metadata?.metadata?.language_info?.name;
  if (typeof fromMetadata === "string" && fromMetadata.trim()) {
    return fromMetadata.trim();
  }

  const firstCodeCell = editor.notebook
    .getCells()
    .find((cell) => cell.kind === vscode.NotebookCellKind.Code);
  if (firstCodeCell?.document.languageId) {
    return firstCodeCell.document.languageId;
  }

  return "";
}

async function getResolvedNotebookKernels(
  editor: vscode.NotebookEditor,
): Promise<
  Array<{ id?: string; label?: string; description?: string; detail?: string }>
> {
  const resolved = (await vscode.commands.executeCommand(
    "_resolveNotebookKernels",
    {
      viewType: editor.notebook.notebookType,
      uri: editor.notebook.uri,
    },
  )) as Array<{
    id?: string;
    label?: string;
    description?: string;
    detail?: string;
  }>;
  return Array.isArray(resolved) ? resolved : [];
}

async function getResolvedKernelIdsForActiveNotebook(
  notebookUri?: string,
): Promise<Set<string>> {
  const editor = getNotebookEditorForUri(notebookUri);
  if (!editor) {
    return new Set<string>();
  }

  const kernels = await getResolvedNotebookKernels(editor);
  const ids = kernels
    .map((k) => k.id)
    .filter((id): id is string => typeof id === "string" && id.length > 0);
  return new Set(ids);
}

async function trySelectKernelViaNotebookApi(
  editor: vscode.NotebookEditor,
  kernelName: string,
  displayName?: string,
): Promise<string | undefined> {
  type ResolvedKernel = {
    id?: string;
    label?: string;
    description?: string;
    detail?: string;
  };

  try {
    const normalizedDisplay = (displayName ?? "").toLowerCase();
    const normalizedKernel = kernelName.toLowerCase();

    // Jupyter kernel discovery can lag behind check-kernel. Poll briefly.
    let candidate: ResolvedKernel | undefined;
    for (let attempt = 0; attempt < 10; attempt++) {
      const resolved = (await vscode.commands.executeCommand(
        "_resolveNotebookKernels",
        {
          viewType: editor.notebook.notebookType,
          uri: editor.notebook.uri,
        },
      )) as ResolvedKernel[];

      if (!Array.isArray(resolved) || resolved.length === 0) {
        log(
          `No kernels returned by _resolveNotebookKernels (attempt ${
            attempt + 1
          }/10)`,
        );
        await sleep(300);
        continue;
      }

      log(`Resolved ${resolved.length} kernels (attempt ${attempt + 1}/10)`);

      // The closest match, waiting for Jupyter to list the kernel just
      // registered rather than settling for a loose match to another
      let rank = 0;
      candidate = undefined;
      for (const k of resolved) {
        const kRank = getKernelMatchRank(
          k,
          normalizedKernel,
          normalizedDisplay,
          kernelEnvDirs.get(normalizedKernel),
        );
        if (k.id && kRank > rank) {
          candidate = k;
          rank = kRank;
        }
      }
      // A loose match may be another environment named alike, so it's
      // never taken
      if (rank < 2) {
        candidate = undefined;
      }
      if (candidate?.id) {
        break;
      }

      await sleep(300);
    }

    if (!candidate?.id) {
      log(
        `No matching controller found for kernel '${kernelName}' (${
          displayName ?? "no display name"
        })`,
      );
      return undefined;
    }

    const slash = candidate.id.indexOf("/");
    if (slash <= 0 || slash >= candidate.id.length - 1) {
      log(
        `Resolved controller id is not in extension/id format: ${candidate.id}`,
      );
      return undefined;
    }

    const extension = candidate.id.slice(0, slash);
    const id = candidate.id.slice(slash + 1);

    log(`Selecting kernel controller for '${kernelName}'`);
    await vscode.commands.executeCommand("notebook.selectKernel", {
      extension,
      id,
      notebookEditor: editor,
      skipIfAlreadySelected: false,
    });

    // Give VS Code/Jupyter time to bind the selected controller and update metadata.
    await sleep(500);

    if (await isKernelSelectedForActiveNotebook(kernelName, editor)) {
      log(`Kernel selection confirmed in notebook metadata`);
      return candidate.id;
    }

    // Selection may have succeeded even though metadata check failed
    // (metadata update can be delayed in some VS Code versions).
    // Log the situation but still return success if controller was actually selected.
    log(
      `Kernel controller was selected but metadata confirmation timed out. Assuming selection succeeded.`,
    );
    return candidate.id;
  } catch (err) {
    log(
      `Controller selection failed: ${
        err instanceof Error ? err.message : String(err)
      }`,
    );
  }

  return undefined;
}

async function isKernelSelectedForActiveNotebook(
  kernelName: string,
  editor?: vscode.NotebookEditor,
): Promise<boolean> {
  // Let Jupyter update notebook metadata after a kernel change.
  await sleep(250);
  const targetEditor = editor ?? vscode.window.activeNotebookEditor;
  const md = targetEditor?.notebook.metadata as any;
  const selectedName =
    md?.kernelspec?.name ?? md?.metadata?.kernelspec?.name ?? "";
  const notebookPath = targetEditor?.notebook.uri.fsPath;

  log(`Checking kernel selection - notebook: ${notebookPath}`);
  log(
    `Current kernel metadata: ${
      typeof selectedName === "string" ? selectedName : "(not set)"
    }`,
  );
  log(`Expected kernel: ${kernelName}`);

  // Check for exact match on the kernel name
  const isSelected =
    typeof selectedName === "string" && selectedName === kernelName;
  if (!isSelected) {
    // Log additional debugging info when not selected
    log(`Full metadata object: ${JSON.stringify(md, null, 2)}`);
  }
  return isSelected;
}

function getNotebookEditorForUri(
  notebookUri?: string,
): vscode.NotebookEditor | undefined {
  if (!notebookUri) {
    return vscode.window.activeNotebookEditor;
  }

  const active = vscode.window.activeNotebookEditor;
  if (active?.notebook.uri.toString() === notebookUri) {
    return active;
  }

  return vscode.window.visibleNotebookEditors.find(
    (editor) => editor.notebook.uri.toString() === notebookUri,
  );
}

async function hasAnyKernelSelectedForActiveNotebook(
  notebookUri?: string,
): Promise<boolean> {
  // Give Jupyter a brief moment to attach kernelspec metadata after connect.
  await sleep(200);
  const md = getNotebookEditorForUri(notebookUri)?.notebook.metadata as any;
  const selectedName =
    md?.kernelspec?.name ?? md?.metadata?.kernelspec?.name ?? "";
  return typeof selectedName === "string" && selectedName.trim().length > 0;
}

function getSelectedKernelNameForActiveNotebook(
  notebookUri?: string,
): string | undefined {
  const md = getNotebookEditorForUri(notebookUri)?.notebook.metadata as any;
  const selectedName =
    md?.kernelspec?.name ?? md?.metadata?.kernelspec?.name ?? "";
  return typeof selectedName === "string" && selectedName.trim().length > 0
    ? selectedName
    : undefined;
}

async function getExpectedKernelNameForEnvironment(
  workspaceRoot: string,
  envName: string,
  envFlag: "-n" | "-e",
): Promise<string | undefined> {
  const result = await getExpectedKernelSpecForEnvironment(
    workspaceRoot,
    envName,
    envFlag,
  );
  return result?.kernelName;
}

async function getExpectedKernelSpecForEnvironment(
  workspaceRoot: string,
  envName: string,
  envFlag: "-n" | "-e",
  allowAutoInstallPrompt = false,
): Promise<{ kernelName: string; displayName?: string } | undefined> {
  const runCheckKernel = async (): Promise<{
    kernelSpec?: { kernelName: string; displayName?: string };
    details?: string;
  }> => {
    try {
      const args = [
        "nb",
        "check-kernel",
        envFlag,
        envName,
        "--json",
        "--auto-add-deps",
      ];
      const { stdout, stderr } = await execFileAsync("calkit", args, {
        cwd: workspaceRoot,
      });
      log(`calkit output: ${stdout}`);
      const kernelSpec = parseCheckKernelJson(stdout);
      if (!kernelSpec) {
        const details = `${stderr || stdout || "Invalid JSON output"}`.trim();
        return { details };
      }
      return { kernelSpec };
    } catch (error: unknown) {
      const err = error as {
        stdout?: string;
        stderr?: string;
        message?: string;
      };
      const details = (err.stderr || err.stdout || err.message || "").trim();
      return { details };
    }
  };

  const firstAttempt = await runCheckKernel();
  if (firstAttempt.kernelSpec) {
    return firstAttempt.kernelSpec;
  }

  const details = firstAttempt.details || "unknown error";
  const missingIJulia = details.includes(MISSING_IJULIA_ERROR_TEXT);
  if (allowAutoInstallPrompt && missingIJulia) {
    const choice = await vscode.window.showWarningMessage(
      "IJulia is missing from this Julia environment. Install it now so the notebook kernel can be registered?",
      "Install IJulia",
      "Cancel",
    );
    if (choice === "Install IJulia") {
      const secondAttempt = await runCheckKernel();
      if (secondAttempt.kernelSpec) {
        return secondAttempt.kernelSpec;
      }
      const retryDetails = secondAttempt.details || "unknown error";
      log(`Error after auto-install retry: ${retryDetails}`);
      void vscode.window.showErrorMessage(
        `Failed to run 'calkit nb check-kernel ${envFlag} ${envName}' after installing IJulia: ${retryDetails}`,
      );
      return undefined;
    }
    return undefined;
  }

  if (allowAutoInstallPrompt) {
    log(`Error: ${details}`);
    void vscode.window.showErrorMessage(
      `Failed to run 'calkit nb check-kernel ${envFlag} ${envName}': ${details}`,
    );
  }

  if (!allowAutoInstallPrompt) {
    return undefined;
  }

  return undefined;
}

// The folder each registered kernel's environment is in, by kernel name in
// lowercase, which picks its controller out from others named alike
const kernelEnvDirs = new Map<string, string>();

function parseCheckKernelJson(
  stdout: string,
): { kernelName: string; displayName?: string } | undefined {
  try {
    const jsonMatch = stdout.match(/\{[\s\S]*\}/);
    if (!jsonMatch) {
      return undefined;
    }
    const result = JSON.parse(jsonMatch[0]);
    const kernelName = result.kernel_name;
    if (typeof kernelName !== "string" || kernelName.length === 0) {
      return undefined;
    }
    const displayName =
      typeof result.display_name === "string" && result.display_name.length > 0
        ? result.display_name
        : undefined;
    if (typeof result.python === "string" && result.python) {
      kernelEnvDirs.set(
        kernelName.toLowerCase(),
        getPythonEnvDir(result.python),
      );
    }
    return { kernelName, displayName };
  } catch {
    return undefined;
  }
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function getActiveNotebookEditorId(): string | undefined {
  const editorAny = vscode.window.activeNotebookEditor as
    | (vscode.NotebookEditor & { id?: string })
    | undefined;
  if (!editorAny?.id) {
    return undefined;
  }
  return editorAny.id;
}

async function openKernelPicker(): Promise<void> {
  if (!vscode.window.activeNotebookEditor) {
    void vscode.window.showWarningMessage(
      "Open a notebook editor first, then select a kernel.",
    );
    return;
  }

  const editorId = getActiveNotebookEditorId();
  const args = editorId ? { notebookEditorId: editorId } : undefined;
  try {
    if (args) {
      await vscode.commands.executeCommand("notebook.selectKernel", args);
    } else {
      await vscode.commands.executeCommand("notebook.selectKernel");
    }
  } catch {
    // Fallback to no-args invocation for VS Code versions that ignore args.
    await vscode.commands.executeCommand("notebook.selectKernel");
  }
}

function shQuote(input: string): string {
  return `'${input.replace(/'/g, `'\\''`)}'`;
}

async function startSlurmJobForActiveNotebook(
  context: vscode.ExtensionContext,
  notebookUri?: string,
): Promise<boolean> {
  const workspaceRoot = getNotebookProjectRoot(notebookUri);
  if (!workspaceRoot) {
    void vscode.window.showErrorMessage(
      "Open a workspace folder to start a Calkit Jupyter SLURM job.",
    );
    return false;
  }

  const targetNotebookUri = notebookUri ?? getActiveNotebookUriKey();
  const profile = targetNotebookUri
    ? getLaunchProfileForNotebookUri(context, targetNotebookUri)
    : undefined;
  if (!profile?.outerSlurmEnvironment) {
    void vscode.window.showInformationMessage(
      "No saved SLURM notebook profile for this notebook. Select a nested slurm:environment first.",
    );
    return false;
  }

  if (targetNotebookUri) {
    slurmAutoStartSuppressedThisSession.delete(targetNotebookUri);
    slurmAutoStartDeclinedThisSession.delete(targetNotebookUri);
  }

  const config = await readCalkitConfig(workspaceRoot);
  if (!config?.environments) {
    void vscode.window.showErrorMessage(
      "Could not read environments from calkit.yaml.",
    );
    return false;
  }

  const slurmOptions = await askForMissingSlurmResources(
    profile.outerSlurmEnvironment,
    getDefaultSlurmOptions(config.environments[profile.outerSlurmEnvironment]),
    profile.slurmOptions,
  );
  if (!slurmOptions) {
    return false;
  }
  await saveLaunchProfileForNotebookUri(context, profile.notebookUri, {
    ...profile,
    slurmOptions,
  });
  const picked: CalkitEnvNotebookKernelSource = {
    label: profile.environmentName,
    description: `${profile.outerSlurmEnvironment} + ${profile.innerKind}`,
    detail: "Resume SLURM notebook session",
    environmentName: profile.environmentName,
    innerEnvironment: profile.innerEnvironment,
    innerKind: profile.innerKind,
    outerSlurmEnvironment: profile.outerSlurmEnvironment,
    outerKind: "slurm",
  };

  const port = profile.preferredPort ?? getDefaultPort();
  const serverToken = createServerToken();

  return await withKernelProgress(
    "Starting Jupyter SLURM job and selecting kernel...",
    async () => {
      const expectedKernel = await getExpectedKernelSpecForEnvironment(
        workspaceRoot,
        profile.innerEnvironment,
        "-e",
      );
      const launchCmd = buildLaunchCommand(
        picked,
        workspaceRoot,
        config,
        port,
        slurmOptions,
        serverToken,
        undefined,
        expectedKernel?.kernelName,
        getNotebookRelativePathForUri(workspaceRoot, profile.notebookUri),
      );

      startServerInBackground(launchCmd, workspaceRoot, {
        kind: "slurm",
        notebookUri: profile.notebookUri,
      });

      const kernelsBeforeConnect = await getResolvedKernelIdsForActiveNotebook(
        profile.notebookUri,
      );
      const uri = await waitForSlurmServerUri(serverToken, profile.notebookUri);
      if (!uri) {
        await refreshNotebookToolbarContext(context);
        return false;
      }
      await vscode.env.clipboard.writeText(uri);
      const serverReady = await waitForServerReady(uri, {
        sessionKind: "slurm",
        notebookUri: profile.notebookUri,
      });
      const connected = serverReady
        ? await selectExistingJupyterServer(uri)
        : false;

      let selectedKernelId: string | undefined;
      if (connected) {
        const expectedKernel = await getExpectedKernelSpecForEnvironment(
          workspaceRoot,
          profile.innerEnvironment,
          "-e",
        );
        selectedKernelId = expectedKernel
          ? await trySelectExpectedKernelFromAvailableCandidates({
              kernelName: expectedKernel.kernelName,
              displayName: expectedKernel.displayName,
              existingKernelIds: kernelsBeforeConnect,
              requireNewKernel: true,
              notebookUri: profile.notebookUri,
            })
          : undefined;
      }

      if (!connected) {
        const launchState = hasRunningServerSession(
          "slurm",
          profile.notebookUri,
        )
          ? "started"
          : "failed to start";
        void vscode.window.showWarningMessage(
          `SLURM server ${launchState}, but VS Code could not auto-connect. URI copied: ${uri}`,
        );
      } else if (!selectedKernelId) {
        void vscode.window.showInformationMessage(
          "Connected to SLURM server. Select kernel manually if needed.",
        );
      }

      await refreshNotebookToolbarContext(context);
      return connected;
    },
  );
}

async function stopSlurmJobForActiveNotebook(
  context: vscode.ExtensionContext,
): Promise<void> {
  const runningProcess = jupyterServerProcess;
  if (!runningProcess) {
    void vscode.window.showInformationMessage(
      "No running Calkit Jupyter SLURM job.",
    );
    await refreshNotebookToolbarContext(context);
    return;
  }
  if (
    !isProcessRunning(runningProcess) ||
    activeJupyterServerSession?.kind !== "slurm"
  ) {
    void vscode.window.showInformationMessage(
      "No running Calkit Jupyter SLURM job.",
    );
    await refreshNotebookToolbarContext(context);
    return;
  }

  terminateJupyterServerProcess("user requested SLURM stop");
  log("Stopped Jupyter SLURM job by user request");
  const stoppedNotebookUri =
    activeJupyterServerSession?.notebookUri ?? getActiveNotebookUriKey();
  activeJupyterServerSession = undefined;
  jupyterServerProcess = undefined;

  if (stoppedNotebookUri) {
    slurmAutoStartSuppressedThisSession.add(stoppedNotebookUri);
    slurmAutoStartDeclinedThisSession.delete(stoppedNotebookUri);
  }

  // Best effort to break Jupyter's reconnect loop to a dead remote kernel.
  await switchToLocalJupyterServerSilently();

  // Actively select the inner environment's local kernel to break the
  // "Reconnecting to the kernel..." loop. Using the inner environment from the
  // launch profile gives the best chance of landing on the right kernel.
  const workspaceRoot = getNotebookProjectRoot(stoppedNotebookUri);
  const stoppedProfile = stoppedNotebookUri
    ? getLaunchProfileForNotebookUri(context, stoppedNotebookUri)
    : undefined;

  let kernelSelected: string | undefined;
  if (workspaceRoot && stoppedProfile?.innerEnvironment) {
    const kernelSpec = await getExpectedKernelSpecForEnvironment(
      workspaceRoot,
      stoppedProfile.innerEnvironment,
      "-e",
    );
    if (kernelSpec) {
      kernelSelected = await tryAutoSelectKernel(
        kernelSpec.kernelName,
        kernelSpec.displayName,
        stoppedNotebookUri,
      );
    }
  }

  if (!kernelSelected) {
    kernelSelected = await tryAutoSelectBestAvailableKernel(
      stoppedProfile?.innerEnvironment
        ? { preferredKernelName: stoppedProfile.innerEnvironment }
        : {},
    );
  }

  if (!kernelSelected) {
    // Couldn't auto-select a kernel; open the kernel picker as a fallback so
    // the user can choose one and the reconnect loop is broken.
    const editorId = getActiveNotebookEditorId();
    try {
      await vscode.commands.executeCommand(
        "notebook.selectKernel",
        editorId ? { notebookEditorId: editorId } : undefined,
      );
    } catch {
      // Not critical; suppress.
    }
  }

  await refreshNotebookToolbarContext(context);
}

async function stopSlurmJobForClosedNotebook(
  context: vscode.ExtensionContext,
  notebookUri: string,
): Promise<void> {
  const runningProcess = jupyterServerProcess;
  if (
    !runningProcess ||
    !isProcessRunning(runningProcess) ||
    activeJupyterServerSession?.kind !== "slurm" ||
    activeJupyterServerSession.notebookUri !== notebookUri
  ) {
    return;
  }

  terminateJupyterServerProcess("notebook closed");
  log(`Stopped SLURM notebook job because notebook was closed: ${notebookUri}`);
  activeJupyterServerSession = undefined;
  jupyterServerProcess = undefined;

  // Notebook is gone; clear session-only auto-start state for this URI.
  slurmAutoStartSuppressedThisSession.delete(notebookUri);
  slurmAutoStartDeclinedThisSession.delete(notebookUri);

  await switchToLocalJupyterServerSilently();
  await refreshNotebookToolbarContext(context);
}

async function restartCalkitJobForActiveNotebook(
  context: vscode.ExtensionContext,
): Promise<void> {
  const sessionKindToRestart = activeJupyterServerSession?.kind;

  // First, stop any running server
  const runningProcess = jupyterServerProcess;
  if (runningProcess && isProcessRunning(runningProcess)) {
    terminateJupyterServerProcess("server restart");
    log("Stopped notebook server to restart");
    activeJupyterServerSession = undefined;
    jupyterServerProcess = undefined;
    // Give the server a moment to shut down
    await new Promise((resolve) => setTimeout(resolve, 500));
  }

  // Then, start a new server based on the session type
  if (sessionKindToRestart === "slurm") {
    await startSlurmJobForActiveNotebook(context);
  } else if (sessionKindToRestart === "docker") {
    // For Docker, we would need to trigger the docker container restart
    // For now, just show an info message
    void vscode.window.showInformationMessage(
      "Docker server restarted. You may need to reconnect.",
    );
    await refreshNotebookToolbarContext(context);
  } else {
    void vscode.window.showInformationMessage(
      "No running notebook server to restart.",
    );
  }
}

// Whether a stage builds the active file into a PDF, for the buttons that go
// between them. It depends on the config as well as the file, so it's
// refreshed when either changes.
async function refreshActiveFileBuildsPdfContext(
  document: vscode.TextDocument | undefined,
): Promise<void> {
  const workspaceRoot = getWorkspaceRoot();
  const relPath =
    workspaceRoot !== undefined && document !== undefined
      ? path.relative(workspaceRoot, document.uri.fsPath).replace(/\\/g, "/")
      : undefined;
  const buildsPdf =
    workspaceRoot !== undefined &&
    relPath !== undefined &&
    documentStagePdf(getDocumentStages(workspaceRoot, relPath), relPath) !==
      undefined;
  await vscode.commands.executeCommand(
    "setContext",
    "calkit.activeFileBuildsPdf",
    buildsPdf,
  );
}

async function refreshActiveFileStageContext(
  document: vscode.TextDocument | undefined,
): Promise<void> {
  const workspaceRoot = getWorkspaceRoot();
  const fileUri = document?.uri;
  let hasStage = false;
  let isPipelineOutput = false;
  let needsStage = false;
  if (workspaceRoot && fileUri) {
    const [stageForFile, producingStage] = await Promise.all([
      findStageForFile(workspaceRoot, fileUri),
      findStageProducingOutput(workspaceRoot, fileUri),
    ]);
    hasStage = stageForFile !== undefined;
    isPipelineOutput = producingStage !== undefined;
    if (!hasStage && path.extname(fileUri.fsPath).toLowerCase() === ".tex") {
      const { dvcYaml } = await readMergedProject(workspaceRoot);
      needsStage = needsLatexStage(
        path.relative(workspaceRoot, fileUri.fsPath).replace(/\\/g, "/"),
        document?.getText() ?? "",
        dvcYaml?.stages ?? {},
      );
    }
  }
  const isPlotly =
    document !== undefined &&
    path.extname(document.uri.fsPath).toLowerCase() === ".json" &&
    isPlotlyJsonText(document.getText());
  await Promise.all([
    refreshActiveFileBuildsPdfContext(document),
    vscode.commands.executeCommand(
      "setContext",
      "calkit.activeFileHasStage",
      hasStage,
    ),
    vscode.commands.executeCommand(
      "setContext",
      "calkit.activeFileNeedsLatexStage",
      needsStage,
    ),
    vscode.commands.executeCommand(
      "setContext",
      "calkit.activeFileIsPipelineOutput",
      isPipelineOutput,
    ),
    vscode.commands.executeCommand(
      "setContext",
      "calkit.activeFileIsPlotly",
      isPlotly,
    ),
  ]);
}

// Figure files (images) open in a custom editor, not a text editor, so
// refreshActiveFileStageContext (driven by onDidChangeActiveTextEditor) never
// sees them. Drive a separate context key off the active tab's resource so the
// "Show Source" toolbar button appears for figures that are pipeline outputs,
// mirroring how PDFs get the button. PDFs are excluded here since they already
// trigger via `resourceExtname == .pdf` in the menu's `when`.
async function refreshActiveFileFigureOutputContext(): Promise<void> {
  const uri = tabResourceUri(vscode.window.tabGroups.activeTabGroup.activeTab);
  const workspaceRoot = getWorkspaceRoot();
  let isFigureOutput = false;
  let pdfHasStage = false;
  if (uri && workspaceRoot) {
    const ext = path.extname(uri.fsPath).toLowerCase();
    if (FIGURE_EXTENSIONS.has(ext) && ext !== ".pdf") {
      isFigureOutput =
        (await findStageProducingOutput(workspaceRoot, uri)) !== undefined;
    }
    // A PDF opens in the review editor, so its play button is keyed here
    if (ext === ".pdf") {
      pdfHasStage = (await findStageForFile(workspaceRoot, uri)) !== undefined;
    }
  }
  await Promise.all([
    vscode.commands.executeCommand(
      "setContext",
      "calkit.activeFileIsFigureOutput",
      isFigureOutput,
    ),
    vscode.commands.executeCommand(
      "setContext",
      "calkit.activePdfHasStage",
      pdfHasStage,
    ),
  ]);
}

async function refreshNotebookToolbarContext(
  context: vscode.ExtensionContext,
): Promise<void> {
  const profile = getLaunchProfileForActiveNotebook(context);
  const hasResumableSlurm = Boolean(profile?.outerSlurmEnvironment);
  const isRunningSlurm = hasRunningServerSession("slurm");
  const isRunningDocker = hasRunningServerSession("docker");
  const workspaceRoot = getNotebookProjectRoot();
  const notebookUri = vscode.window.activeNotebookEditor?.notebook.uri;
  let notebookHasStage = false;
  let notebookHasEnvironment = false;
  if (workspaceRoot && notebookUri) {
    const stageName = await findStageForFile(workspaceRoot, notebookUri);
    notebookHasStage = stageName !== undefined;
    const notebookRelativePath = getActiveNotebookRelativePath(workspaceRoot);
    if (notebookRelativePath) {
      const candidate = await getConfiguredCandidateForNotebookPath(
        workspaceRoot,
        notebookRelativePath,
      );
      notebookHasEnvironment = candidate !== undefined;
    }
  }

  await vscode.commands.executeCommand(
    "setContext",
    "calkit.notebookHasEnvironment",
    notebookHasEnvironment,
  );
  await vscode.commands.executeCommand(
    "setContext",
    "calkit.hasResumableSlurmSession",
    hasResumableSlurm,
  );
  await vscode.commands.executeCommand(
    "setContext",
    "calkit.hasRunningSlurmSession",
    isRunningSlurm,
  );
  await vscode.commands.executeCommand(
    "setContext",
    "calkit.hasRunningDockerSession",
    isRunningDocker,
  );
  await vscode.commands.executeCommand(
    "setContext",
    "calkit.notebookHasStage",
    notebookHasStage,
  );

  if (slurmStatusBarItem) {
    if (isRunningSlurm) {
      slurmStatusBarItem.show();
    } else {
      slurmStatusBarItem.hide();
    }
  }
}

async function setKernelCheckingState(isChecking: boolean): Promise<void> {
  await vscode.commands.executeCommand(
    "setContext",
    "calkit.isSettingKernel",
    isChecking,
  );
}

async function withKernelProgress<T>(
  message: string,
  task: () => Promise<T>,
): Promise<T> {
  return vscode.window.withProgress(
    {
      location: vscode.ProgressLocation.Notification,
      title: message,
      cancellable: false,
    },
    async () => {
      await setKernelCheckingState(true);
      try {
        return await task();
      } finally {
        await setKernelCheckingState(false);
      }
    },
  );
}

function isProcessRunning(
  process: import("node:child_process").ChildProcess | undefined,
): boolean {
  return Boolean(process && process.exitCode === null && !process.killed);
}

function terminateJupyterServerProcess(reason: string): void {
  const runningProcess = jupyterServerProcess;
  if (!runningProcess || !isProcessRunning(runningProcess)) {
    return;
  }

  terminateChildProcessTree(runningProcess);
  log(`Stopped managed notebook server process (${reason})`);
  jupyterServerProcess = undefined;
  activeJupyterServerSession = undefined;
}

function terminateChildProcessTree(
  child: import("node:child_process").ChildProcess,
): void {
  const pid = child.pid;
  if (!pid) {
    child.kill();
    return;
  }

  if (process.platform === "win32") {
    const killer = spawn("taskkill", ["/PID", String(pid), "/T", "/F"], {
      stdio: "ignore",
      windowsHide: true,
    });
    killer.on("error", () => {
      child.kill();
    });
    return;
  }

  try {
    // Kill the process group so shell children like srun are terminated too.
    process.kill(-pid, "SIGTERM");
    setTimeout(() => {
      try {
        process.kill(-pid, "SIGKILL");
      } catch {
        // Ignore if the process group already exited.
      }
    }, 2_000);
  } catch {
    child.kill();
  }
}

function startServerInBackground(
  command: string,
  cwd: string,
  session: ActiveJupyterServerSession,
): void {
  if (
    jupyterServerProcess &&
    jupyterServerProcess.exitCode === null &&
    !jupyterServerProcess.killed
  ) {
    log("Stopping previous Calkit server process");
    terminateJupyterServerProcess("starting a new server");
  }

  log(`Starting server in background: ${command}`);
  const child = spawn(command, {
    cwd,
    shell: true,
    detached: process.platform !== "win32",
    env: process.env,
  });
  jupyterServerProcess = child;
  activeJupyterServerSession = session;
  // Accumulate SLURM output until we know which node and port to connect to
  const slurmOutput = { stdout: "", stderr: "" };
  const findSlurmServer = (stream: "stdout" | "stderr", chunk: string) => {
    if (session.kind !== "slurm" || (session.host && session.port)) {
      return;
    }
    slurmOutput[stream] += chunk;
    // Parse streams separately so joining them can't end a partial line
    const fromStdout = parseSlurmServerOutput(slurmOutput.stdout);
    const fromStderr = parseSlurmServerOutput(slurmOutput.stderr);
    const host = fromStdout.host ?? fromStderr.host;
    const port = fromStdout.port ?? fromStderr.port;
    session.host = host;
    session.port = port;
    if (host && port) {
      log(`SLURM Jupyter server is on ${host}:${port}`);
    }
  };

  child.stdout?.on("data", (chunk: Buffer | string) => {
    findSlurmServer("stdout", chunk.toString());
    const text = chunk.toString().trim();
    if (text) {
      log(`[server] ${text}`);
    }
  });

  child.stderr?.on("data", (chunk: Buffer | string) => {
    findSlurmServer("stderr", chunk.toString());
    const text = chunk.toString().trim();
    if (text) {
      log(`[server:err] ${text}`);
    }
  });

  child.on("error", (error) => {
    log(`Background server failed to start: ${String(error)}`);
    void vscode.window.showErrorMessage(
      `Failed to start Calkit notebook server in background: ${String(error)}`,
    );
  });

  child.on("close", (code, signal) => {
    log(
      `Background server exited (code=${code ?? "null"}, signal=${
        signal ?? "null"
      })`,
    );
    if (jupyterServerProcess === child) {
      jupyterServerProcess = undefined;
      activeJupyterServerSession = undefined;
      if (extensionContextRef) {
        void refreshNotebookToolbarContext(extensionContextRef);
      }
    }
  });
}

function registerKernelSourceIfAvailable(
  context: vscode.ExtensionContext,
): void {
  try {
    const notebooksAny = vscode.notebooks as any;
    if (typeof notebooksAny.registerKernelSourceActionProvider !== "function") {
      return;
    }

    const provider = {
      provideNotebookKernelSourceActions: async () => {
        return [
          {
            label: "Calkit environments...",
            detail: "Select a Calkit environment and kernel",
            command: {
              title: "Calkit environments...",
              command: COMMAND_SELECT_ENV,
            },
          },
        ];
      },
    };

    context.subscriptions.push(
      notebooksAny.registerKernelSourceActionProvider(
        "jupyter-notebook",
        provider,
      ),
    );
  } catch (error) {
    console.warn(
      "Calkit: notebook kernel source proposal unavailable; using stable command/toolbar entry points only.",
      error,
    );
  }
}
