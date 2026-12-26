/**
 * Markdown files in the editor and preview: running the stages they
 * declare, and editing the Google files their images come from.
 */
import * as fs from "fs";
import * as path from "path";
import * as vscode from "vscode";

import type { CalkitInfo } from "../types";
import {
  STAGE_NAME_SEPARATOR,
  findImageSources,
  findMarkdownStageBlocks,
  findProjectDir,
  markdownStageNameForFile,
} from "./core";

export interface MarkdownStageCodeLensDeps {
  getWorkspaceRoot: () => string | undefined;
  readCalkitConfig: (projectDir: string) => Promise<CalkitInfo | undefined>;
  runMarkdownStageCommand: string;
  editImageSourceCommand: string;
}

/** Where a Markdown file's project is, and what the file is called in it. */
export function resolveMarkdownProject(
  fsPath: string,
  workspaceRoot: string,
): { projectDir: string; relPath: string } | undefined {
  const projectDir = findProjectDir(fsPath, workspaceRoot, fs.existsSync, path);
  if (!projectDir) {
    return undefined;
  }
  return {
    projectDir,
    relPath: path.relative(projectDir, fsPath).replace(/\\/g, "/"),
  };
}

/** Puts a "Run stage" action above each stage declared in a Markdown file. */
export class MarkdownStageCodeLensProvider implements vscode.CodeLensProvider {
  private readonly _onDidChangeCodeLenses = new vscode.EventEmitter<void>();
  readonly onDidChangeCodeLenses = this._onDidChangeCodeLenses.event;

  constructor(private readonly deps: MarkdownStageCodeLensDeps) {}

  refresh(): void {
    this._onDidChangeCodeLenses.fire();
  }

  async provideCodeLenses(
    document: vscode.TextDocument,
  ): Promise<vscode.CodeLens[]> {
    const workspaceRoot = this.deps.getWorkspaceRoot();
    if (!workspaceRoot) {
      return [];
    }
    const project = resolveMarkdownProject(document.uri.fsPath, workspaceRoot);
    if (!project) {
      return [];
    }
    const config = await this.deps.readCalkitConfig(project.projectDir);
    // Only files the pipeline actually sources its stages from; an ordinary
    // Markdown file that happens to contain an annotation is not one.
    const mdStageName = markdownStageNameForFile(config, project.relPath);
    if (!mdStageName) {
      return [];
    }
    const text = document.getText();
    const stageLenses = findMarkdownStageBlocks(text).map((block) => {
      const stageName = mdStageName + STAGE_NAME_SEPARATOR + block.name;
      return new vscode.CodeLens(
        new vscode.Range(block.line, 0, block.line, 0),
        {
          title: `$(play) Run stage: ${block.name}`,
          command: this.deps.runMarkdownStageCommand,
          arguments: [stageName, project.projectDir],
        },
      );
    });
    const sourceLenses = findImageSources(text).map(
      (source) =>
        new vscode.CodeLens(new vscode.Range(source.line, 0, source.line, 0), {
          title: `$(edit) Edit in ${source.app}`,
          command: this.deps.editImageSourceCommand,
          arguments: [document.uri.fsPath, source.line],
        }),
    );
    return [...stageLenses, ...sourceLenses];
  }
}

// Minimal shapes of the markdown-it the preview passes its plugins
interface MdToken {
  type: string;
  content: string;
  map: [number, number] | null;
  meta: unknown;
}
interface MdState {
  tokens: MdToken[];
  Token: new (type: string, tag: string, nesting: number) => MdToken;
}
interface MarkdownIt {
  core: { ruler: { push: (name: string, rule: (s: MdState) => void) => void } };
  renderer: {
    rules: Record<
      string,
      (
        tokens: MdToken[],
        idx: number,
        options: unknown,
        env: { currentDocument?: vscode.Uri },
      ) => string
    >;
  };
}

/**
 * Show an edit link under each image the preview shows from a Google
 * file, which opens it through this extension's URI handler, since the
 * preview passes vscode: links on but not command: ones.
 */
export function extendMarkdownIt(
  md: MarkdownIt,
  handlerUri: string,
): MarkdownIt {
  const tokenType = "calkit_image_source";
  md.core.ruler.push("calkit_image_sources", (state) => {
    const tokens = state.tokens;
    for (let i = 0; i < tokens.length; i++) {
      const token = tokens[i];
      if (token.type !== "html_block" || !token.map) {
        continue;
      }
      // The comment alone, with a stand-in for the image after it, which is
      // the next block
      const [source] = findImageSources(token.content + "\n![](x.png)");
      if (!source) {
        continue;
      }
      // After the image's paragraph, or its <img> block
      let end = i + 1;
      if (tokens[end]?.type === "paragraph_open") {
        while (end < tokens.length && tokens[end].type !== "paragraph_close") {
          end += 1;
        }
      } else if (tokens[end]?.type !== "html_block") {
        continue;
      }
      const link = new state.Token(tokenType, "", 0);
      link.meta = { line: token.map[0], app: source.app };
      tokens.splice(end + 1, 0, link);
      i = end + 1;
    }
  });
  md.renderer.rules[tokenType] = (tokens, idx, _options, env) => {
    const meta = tokens[idx].meta as { line: number; app: string };
    const doc = env.currentDocument;
    if (!doc || doc.scheme !== "file") {
      return "";
    }
    const query = new URLSearchParams({
      path: doc.fsPath,
      line: String(meta.line),
    });
    const href = `${handlerUri}?${query.toString()}`;
    const escape = (s: string) =>
      s.replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;");
    return (
      `<p class="calkit-image-source"><small><a href="${escape(href)}">` +
      `Edit in ${escape(meta.app)}</a></small></p>\n`
    );
  };
  return md;
}

interface PendingExport {
  projectDir: string;
  stageName: string;
  imagePaths: string[];
  openedAt: number;
  // When coming back last exported nothing new, to wait before again
  unchangedAt: number;
}

export interface ImageSourceRoundTripDeps {
  getWorkspaceRoot: () => string | undefined;
  readCalkitConfig: (projectDir: string) => Promise<CalkitInfo | undefined>;
  runCalkit: (args: string[], cwd: string) => Promise<void>;
  log: (message: string) => void;
}

/**
 * Opens the Google file an image comes from, and when this window is
 * focused again, exports it, so the preview shows the edit.
 */
export class ImageSourceRoundTrip {
  // How long after opening a file coming back still exports it
  private static readonly WINDOW_MS = 30 * 60 * 1000;
  // Drive can take a few seconds to record an edit
  private static readonly RETRY_MS = 5000;
  // Coming back without editing doesn't export again until this passes
  private static readonly THROTTLE_MS = 60 * 1000;
  private readonly pending = new Map<string, PendingExport>();
  private exporting = false;

  constructor(private readonly deps: ImageSourceRoundTripDeps) {}

  async edit(fsPath: string, line: number): Promise<void> {
    const workspaceRoot = this.deps.getWorkspaceRoot();
    const rel = workspaceRoot ? path.relative(workspaceRoot, fsPath) : "..";
    // Only files in this workspace, since any page can link here
    if (!workspaceRoot || rel.startsWith("..") || path.isAbsolute(rel)) {
      return;
    }
    // As the editor shows it, since its line numbers came from there
    const open = vscode.workspace.textDocuments.find(
      (d) => d.uri.fsPath === fsPath,
    );
    let text: string;
    try {
      text = open?.getText() ?? (await fs.promises.readFile(fsPath, "utf8"));
    } catch {
      return;
    }
    const sources = findImageSources(text);
    const source = sources.find((s) => s.line === line);
    if (!source) {
      return;
    }
    await vscode.env.openExternal(vscode.Uri.parse(source.url));
    const project = resolveMarkdownProject(fsPath, workspaceRoot);
    if (!project) {
      return;
    }
    const config = await this.deps.readCalkitConfig(project.projectDir);
    const mdStageName = markdownStageNameForFile(config, project.relPath);
    if (!mdStageName) {
      void vscode.window.showInformationMessage(
        `Add ${project.relPath} to the pipeline as a markdown stage to keep ` +
          `its images from ${source.app} up to date`,
      );
      return;
    }
    const stageName = mdStageName + STAGE_NAME_SEPARATOR + source.name;
    const mdDir = path.dirname(fsPath);
    this.pending.set(project.projectDir + "\0" + stageName, {
      projectDir: project.projectDir,
      stageName,
      imagePaths: sources
        .filter((s) => s.name === source.name)
        .map((s) => path.resolve(mdDir, s.image)),
      openedAt: Date.now(),
      unchangedAt: 0,
    });
  }

  /** Export what was opened, now that this window is focused again. */
  async onDidFocus(): Promise<void> {
    if (this.exporting) {
      return;
    }
    const now = Date.now();
    for (const [key, item] of this.pending) {
      if (now - item.openedAt > ImageSourceRoundTrip.WINDOW_MS) {
        this.pending.delete(key);
      }
    }
    const due = [...this.pending].filter(
      ([, item]) => now - item.unchangedAt > ImageSourceRoundTrip.THROTTLE_MS,
    );
    if (!due.length) {
      return;
    }
    this.exporting = true;
    try {
      await vscode.window.withProgress(
        { location: vscode.ProgressLocation.Window, title: "Exporting" },
        async () => {
          for (const [key, item] of due) {
            const result = await this.export(item);
            // Each edit is exported on coming back, but coming back without
            // one waits a while before asking again
            item.unchangedAt = result === "unchanged" ? Date.now() : 0;
            if (result === "failed") {
              this.pending.delete(key);
            }
          }
        },
      );
    } finally {
      this.exporting = false;
    }
  }

  private async export(
    item: PendingExport,
  ): Promise<"changed" | "unchanged" | "failed"> {
    const getTimes = () =>
      item.imagePaths.map((p) => {
        try {
          return fs.statSync(p).mtimeMs;
        } catch {
          return 0;
        }
      });
    const before = getTimes().join();
    for (const delay of [0, ImageSourceRoundTrip.RETRY_MS]) {
      await new Promise((resolve) => setTimeout(resolve, delay));
      try {
        await this.deps.runCalkit(["run", item.stageName], item.projectDir);
      } catch (e) {
        this.deps.log(`Failed to export ${item.stageName}: ${e}`);
        void vscode.window.showWarningMessage(
          `Failed to export ${item.stageName}; see Calkit output`,
        );
        return "failed";
      }
      if (getTimes().join() !== before) {
        return "changed";
      }
    }
    return "unchanged";
  }
}
