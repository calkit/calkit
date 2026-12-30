import { execFile } from "node:child_process";
import * as fs from "node:fs";
import * as path from "node:path";
import { promisify } from "node:util";
import * as zlib from "node:zlib";
import * as vscode from "vscode";

import { documentStageSource, reviewPath } from "./core";
import {
  LIGATURES,
  findInSource,
  findText,
  lineMap,
  normalizeSelection,
  paragraphLines,
  parseSynctex,
  synctexForward,
  synctexInputFile,
  synctexReverse,
  synctexTag,
  type PdfRect,
  type Synctex,
  type TexThread,
} from "./pdf";

const execFileAsync = promisify(execFile);

export const PDF_REVIEW_VIEW_TYPE = "calkit.pdfReview";
// What's shown in every viewer, and where each PDF was scrolled to
const PREFS_KEY = "calkit.pdfReview.prefs";
const VIEW_KEY = "calkit.pdfReview.view";

export interface PdfReviewDeps {
  getWorkspaceRoot: () => string | undefined;
  // The stages that may build a root-relative document or PDF
  getStages: (file: string) => Record<string, unknown>;
  // The project's publications, which can list reviews of a PDF
  getPublications: () => unknown[];
  getNonce: () => string;
  // Offer to upgrade the CLI, saying why
  promptUpgrade: (message: string) => void;
}

const TOO_OLD = "The calkit on your PATH is too old for comments.";

// A thread with where its paragraph is in the PDF, keyed so the webview can
// refer back to it whether or not it has an ID yet.
interface ThreadView extends TexThread {
  key: string;
  start?: PdfRect;
  end?: PdfRect;
}

// Where to open the source: in the viewer's group of tabs, beside it, or
// where it's showing if it is, else in the viewer's group
export type SourceColumn = "here" | "side" | "shown";

interface Viewer {
  panel: vscode.WebviewPanel;
  // Project-relative, as the CLI and SyncTeX see them
  pdf: string;
  tex?: string;
  synctex?: Synctex;
  // The source files as the PDF was built from them, so lines can be
  // followed after comments are added, which don't change the PDF
  built?: Record<string, string>;
  // Sources changed since the build with no snapshot, where comments can be
  // misplaced until it's rebuilt
  stale?: string[];
  ready: boolean;
  pendingReveal?: object;
}

// A PDF viewer for LaTeX and Markdown documents that shows the comment
// threads in their source, following the Calkit comment schema, and goes
// between the PDF and source with SyncTeX, or by text without it. A PDF
// with no source, e.g., a manuscript to peer review, has its comments kept
// in its review file instead, as numbered items saying where they're about.
export class PdfReviewProvider implements vscode.CustomReadonlyEditorProvider {
  private viewers = new Set<Viewer>();
  // Upgrading is offered once, not on every refresh of the comments
  private offeredUpgrade = false;

  constructor(
    private readonly context: vscode.ExtensionContext,
    private readonly deps: PdfReviewDeps,
  ) {
    // Comments are in the source, so any change to it can change them
    const texWatcher = vscode.workspace.createFileSystemWatcher(
      "**/*.{tex,typ,md,markdown}",
    );
    let debounce: ReturnType<typeof setTimeout> | undefined;
    const refresh = (): void => {
      clearTimeout(debounce);
      debounce = setTimeout(() => {
        for (const v of this.viewers) {
          void this.sendThreads(v);
        }
      }, 300);
    };
    texWatcher.onDidChange(refresh);
    texWatcher.onDidCreate(refresh);
    texWatcher.onDidDelete(refresh);
    context.subscriptions.push(texWatcher);
  }

  openCustomDocument(uri: vscode.Uri): vscode.CustomDocument {
    return { uri, dispose: () => undefined };
  }

  resolveCustomEditor(
    document: vscode.CustomDocument,
    panel: vscode.WebviewPanel,
  ): void {
    const root =
      this.deps.getWorkspaceRoot() ?? path.dirname(document.uri.fsPath);
    const pdf = rel(root, document.uri.fsPath);
    const stem = pdf.replace(/\.pdf$/i, "");
    const viewer: Viewer = { panel, pdf, ready: false };
    this.viewers.add(viewer);
    this.setOpenContext();
    const pdfjs = vscode.Uri.joinPath(
      this.context.extensionUri,
      "node_modules",
      "pdfjs-dist",
    );
    panel.webview.options = {
      enableScripts: true,
      localResourceRoots: [vscode.Uri.file(root), pdfjs],
    };
    // How it was last viewed, since a viewer is closed whenever its tab
    // swaps with the source
    const saved = {
      ...this.context.globalState.get<object>(PREFS_KEY),
      ...this.context.workspaceState.get<object>(`${VIEW_KEY}:${pdf}`),
    };
    panel.webview.html = buildHtml(
      panel.webview,
      pdfjs,
      this.deps.getNonce(),
      path.basename(pdf),
      saved,
    );
    // Rebuilding the PDF rewrites its SyncTeX file too
    const watcher = vscode.workspace.createFileSystemWatcher(
      new vscode.RelativePattern(
        vscode.Uri.file(path.dirname(document.uri.fsPath)),
        `${path.basename(stem)}.{pdf,synctex.gz,synctex}`,
      ),
    );
    let debounce: ReturnType<typeof setTimeout> | undefined;
    const reload = (): void => {
      clearTimeout(debounce);
      debounce = setTimeout(() => {
        viewer.synctex = undefined;
        this.sendPdf(viewer);
        void this.sendThreads(viewer);
      }, 300);
    };
    watcher.onDidChange(reload);
    watcher.onDidCreate(reload);
    panel.onDidDispose(() => {
      watcher.dispose();
      this.viewers.delete(viewer);
      this.setOpenContext();
    });
    panel.webview.onDidReceiveMessage((msg) =>
      this.onMessage(viewer, msg).catch((err) => {
        // Upgrading has already been offered
        const message = String(err?.message ?? err);
        if (!message.startsWith(TOO_OLD)) {
          void vscode.window.showErrorMessage(message);
        }
      }),
    );
  }

  // The document a PDF is built from. The project's config may not have
  // been read when a viewer opens, e.g., one restored at startup, so it's
  // looked for until it's found.
  private source(v: Viewer): string | undefined {
    if (v.tex === undefined) {
      const stem = v.pdf.replace(/\.pdf$/i, "");
      v.tex =
        documentStageSource(this.deps.getStages(v.pdf), v.pdf) ??
        [`${stem}.tex`, `${stem}.typ`].find((f) =>
          fs.existsSync(path.join(this.root(), f)),
        );
    }
    return v.tex;
  }

  // Show the comments in viewers whose source wasn't known until the
  // project's config was read, or whose review file it may have changed
  stagesChanged(): void {
    for (const v of this.viewers) {
      if (v.ready && v.tex === undefined) {
        void this.sendThreads(v);
      }
    }
  }

  // Show a source line in an open viewer of a PDF it's part of, returning
  // whether one was found. Without SyncTeX, the line's paragraph is found
  // in the PDF by its text.
  async reveal(
    file: string,
    line: number,
    column?: vscode.ViewColumn,
    keepShown = false,
  ): Promise<boolean> {
    for (const v of this.viewers) {
      const s = this.loadSynctex(v);
      const tag = s && synctexTag(s, file);
      let msg: object | undefined;
      if (s && tag !== undefined) {
        const rect = synctexForward(s, tag, this.lines(v, file).toBefore(line));
        msg = rect && { type: "reveal", rect };
      } else if (this.source(v)) {
        const para = await this.locate(v, [
          "--path",
          file,
          "--line",
          String(line),
        ]);
        msg =
          para?.path === file
            ? { type: "revealText", text: para.text }
            : undefined;
      }
      if (msg) {
        v.panel.reveal(
          keepShown && v.panel.visible ? v.panel.viewColumn : column,
        );
        if (v.ready) {
          void v.panel.webview.postMessage(msg);
        } else {
          v.pendingReveal = msg;
        }
        return true;
      }
    }
    return false;
  }

  // Run a calkit command on a file in the project, e.g., `new comment`
  private async calkit(
    command: string[],
    file: string,
    args: string[] = [],
  ): Promise<string> {
    try {
      const { stdout } = await execFileAsync(
        "calkit",
        [...command, file, ...args],
        { cwd: this.root(), maxBuffer: 64 * 1024 * 1024 },
      );
      return stdout;
    } catch (err) {
      const stderr = String((err as { stderr?: string }).stderr ?? "");
      if (/No such (command|option)/.test(stderr)) {
        if (!this.offeredUpgrade) {
          this.offeredUpgrade = true;
          this.deps.promptUpgrade(`${TOO_OLD} Upgrade it to use them here.`);
        }
        throw new Error(`${TOO_OLD} Upgrade it with: calkit upgrade`);
      }
      throw new Error(stderr.trim() || String((err as Error).message ?? err));
    }
  }

  // The source paragraph for some rendered text or a source line
  private async locate(
    v: Viewer,
    args: string[],
  ): Promise<
    { path: string; line: number; end_line: number; text: string } | undefined
  > {
    const tex = this.source(v);
    if (!tex) {
      return undefined;
    }
    try {
      return JSON.parse(
        await this.calkit(["latex", "comments", "locate"], tex, [
          ...args,
          "--json",
        ]),
      );
    } catch {
      return undefined;
    }
  }

  // Go to the source from the active viewer, for its context menu or the
  // shortcut, returning whether there was one
  goToSource(where: SourceColumn, fromMenu: boolean): boolean {
    const v = [...this.viewers].find((v) => v.panel.active);
    void v?.panel.webview.postMessage({ type: "goToSource", where, fromMenu });
    return v !== undefined;
  }

  // For the keybinding that goes from source to PDF
  private setOpenContext(): void {
    void vscode.commands.executeCommand(
      "setContext",
      "calkit.pdfReviewOpen",
      this.viewers.size > 0,
    );
  }

  private root(): string {
    return this.deps.getWorkspaceRoot() ?? "";
  }

  private loadSynctex(v: Viewer): Synctex | undefined {
    if (v.synctex) {
      return v.synctex;
    }
    const root = this.root();
    const stem = path.join(root, v.pdf.replace(/\.pdf$/i, ""));
    const file = [`${stem}.synctex.gz`, `${stem}.synctex`].find((f) =>
      fs.existsSync(f),
    );
    if (!file) {
      return undefined;
    }
    try {
      const data = fs.readFileSync(file);
      v.synctex = parseSynctex(
        (file.endsWith(".gz") ? zlib.gunzipSync(data) : data).toString(),
      );
    } catch {
      // Mid-write during a build; the watcher tries again when it's done
      return undefined;
    }
    // Sources not changed since the build are as built. The snapshot is
    // kept, since comments added later change them without a rebuild.
    const mtime = fs.statSync(file).mtimeMs;
    const key = `calkit.pdfReview.built:${v.pdf}`;
    const saved = this.context.workspaceState.get<{
      mtime: number;
      files: Record<string, string>;
      stale: string[];
    }>(key);
    if (saved?.mtime === mtime) {
      v.built = saved.files;
      v.stale = saved.stale;
      return v.synctex;
    }
    v.built = {};
    v.stale = [];
    for (const input of v.synctex.inputs.values()) {
      const f = synctexInputFile(input, (f) =>
        fs.existsSync(path.join(root, f)),
      );
      const abs = f && path.join(root, f);
      if (!f || !abs || !f.endsWith(".tex")) {
        continue;
      }
      if (fs.statSync(abs).mtimeMs <= mtime + 2000) {
        v.built[f] = fs.readFileSync(abs, "utf8");
      } else {
        v.stale.push(f);
      }
    }
    void this.context.workspaceState.update(key, {
      mtime,
      files: v.built,
      stale: v.stale,
    });
    return v.synctex;
  }

  // Line numbers between the source now and as the PDF was built from it
  private lines(
    v: Viewer,
    file: string,
  ): { toAfter: (line: number) => number; toBefore: (line: number) => number } {
    const built = v.built?.[file];
    const abs = path.join(this.root(), file);
    if (built === undefined || !fs.existsSync(abs)) {
      return { toAfter: (l) => l, toBefore: (l) => l };
    }
    return lineMap(built.split("\n"), fs.readFileSync(abs, "utf8").split("\n"));
  }

  private sendPdf(v: Viewer): void {
    const uri = vscode.Uri.file(path.join(this.root(), v.pdf));
    const url = v.panel.webview.asWebviewUri(uri).toString();
    void v.panel.webview.postMessage({
      type: "load",
      url: `${url}?v=${Date.now()}`,
    });
  }

  // Where comments on a PDF with no source go, if it's listed yet
  private review(v: Viewer): string | undefined {
    return reviewPath(this.deps.getPublications(), v.pdf);
  }

  private async sendThreads(v: Viewer): Promise<void> {
    const tex = this.source(v);
    let threads: TexThread[];
    try {
      threads = JSON.parse(
        await this.calkit(["list", "comments"], tex ?? v.pdf, ["--json"]),
      );
    } catch (err) {
      void v.panel.webview.postMessage({
        type: "status",
        text: `Couldn't list comments: ${(err as Error).message}`,
      });
      return;
    }
    const s = this.loadSynctex(v);
    const views: ThreadView[] = threads.map((t) => {
      const key = t.id ?? `${t.path}:${t.line}`;
      const tag = s ? synctexTag(s, t.path) : undefined;
      // A detached thread isn't about what's below it, so it has no place
      if (!s || tag === undefined || t.review || t.highlight?.detached) {
        return { ...t, key };
      }
      const { toBefore } = this.lines(v, t.path);
      const first = toBefore(t.anchor?.line ?? t.line + t.nlines);
      const last = toBefore(t.anchor?.end_line ?? t.line + t.nlines);
      return {
        ...t,
        key,
        start: synctexForward(s, tag, first),
        end: synctexForward(s, tag, last, true),
      };
    });
    void v.panel.webview.postMessage({
      type: "threads",
      threads: views,
      synctex: s !== undefined,
      stale: v.stale ?? [],
      // Null where comments go in the source, else the review file, or ""
      // if it isn't made yet
      review: tex ? null : this.review(v) ?? "",
    });
  }

  // Run a comments command that edits a file, after making sure the editor
  // doesn't hold unsaved changes the edit would clash with.
  private async edit(
    command: string[],
    file: string,
    args: string[] = [],
    edited = file,
  ): Promise<string> {
    const abs = path.join(this.root(), edited);
    const open = vscode.workspace.textDocuments.find(
      (d) => d.uri.fsPath === abs && d.isDirty,
    );
    if (open) {
      const choice = await vscode.window.showWarningMessage(
        `${edited} has unsaved changes. Save it before changing comments?`,
        "Save",
      );
      if (choice !== "Save" || !(await open.save())) {
        throw new Error("Comment not changed, since the file isn't saved.");
      }
    }
    return (await this.calkit(command, file, args)).trim();
  }

  // Open the source at a line, selecting some rendered text there if it
  // can be found, in the viewer's group of tabs, beside it, or where the
  // source is already showing
  private async openSource(
    v: Viewer,
    file: string,
    line: number,
    focus?: string,
    where: SourceColumn = "here",
  ): Promise<void> {
    const uri = vscode.Uri.file(path.join(this.root(), file));
    const visible = vscode.window.visibleTextEditors.find(
      (e) =>
        e.document.uri.fsPath === uri.fsPath &&
        e.viewColumn !== v.panel.viewColumn,
    );
    const lines = fs.readFileSync(uri.fsPath, "utf8").split("\n");
    const found = focus ? findInSource(lines, line, focus) : undefined;
    const start = new vscode.Position(
      Math.max((found?.line ?? line) - 1, 0),
      found?.start ?? 0,
    );
    const end = found ? new vscode.Position(found.line - 1, found.end) : start;
    await vscode.window.showTextDocument(uri, {
      viewColumn:
        where === "here"
          ? v.panel.viewColumn
          : visible?.viewColumn ??
            (where === "side" ? vscode.ViewColumn.Beside : v.panel.viewColumn),
      selection: new vscode.Range(start, end),
    });
  }

  private async onMessage(
    v: Viewer,
    msg: { type: string; [key: string]: unknown },
  ): Promise<void> {
    const root = this.root();
    // A thread's ID, or its line for one that doesn't have an ID yet
    const ref = (): string[] =>
      typeof msg.id === "string"
        ? ["--id", msg.id]
        : ["--line", String(msg.line)];
    switch (msg.type) {
      case "ready":
        v.ready = true;
        this.sendPdf(v);
        await this.sendThreads(v);
        if (v.pendingReveal) {
          void v.panel.webview.postMessage(v.pendingReveal);
          v.pendingReveal = undefined;
        }
        return;
      case "sourceAt": {
        const s = this.loadSynctex(v);
        const at =
          s &&
          synctexReverse(s, Number(msg.page), Number(msg.x), Number(msg.y));
        const file =
          at &&
          synctexInputFile(at.input, (f) => fs.existsSync(path.join(root, f)));
        const focus = typeof msg.focus === "string" ? msg.focus : undefined;
        const where: SourceColumn =
          msg.where === "side" || msg.where === "shown" ? msg.where : "here";
        if (at && file) {
          await this.openSource(
            v,
            file,
            this.lines(v, file).toAfter(at.line),
            focus,
            where,
          );
          return;
        }
        // Without SyncTeX, the paragraph with the clicked line's text, at
        // its line sharing the most words with it, or with the selection
        const para = await this.locate(v, [
          "--text",
          String(msg.context ?? ""),
        ]);
        if (!para) {
          void vscode.window.showInformationMessage("No source found there.");
          return;
        }
        const words = (t: string): Set<string> =>
          new Set(t.toLowerCase().match(/[a-z]{3,}/g) ?? []);
        const clicked = words(focus ?? String(msg.context ?? ""));
        const lines = fs
          .readFileSync(path.join(root, para.path), "utf8")
          .split("\n");
        let best = para.line;
        let bestScore = -1;
        for (let i = para.line; i <= para.end_line; i++) {
          const score = [...words(lines[i - 1] ?? "")].filter((w) =>
            clicked.has(w),
          ).length;
          if (score > bestScore) {
            best = i;
            bestScore = score;
          }
        }
        await this.openSource(v, para.path, best, focus, where);
        return;
      }
      case "locate": {
        // Where a selection's paragraph starts, so the webview can count
        // earlier occurrences of the selected text in it
        const s = this.loadSynctex(v);
        const at =
          s &&
          synctexReverse(s, Number(msg.page), Number(msg.x), Number(msg.y));
        let file =
          at &&
          synctexInputFile(at.input, (f) => fs.existsSync(path.join(root, f)));
        let start: PdfRect | undefined;
        let line: number | undefined;
        if (s && at && file) {
          const map = this.lines(v, file);
          line = map.toAfter(at.line);
          const lines = fs
            .readFileSync(path.join(root, file), "utf8")
            .split("\n");
          const para = paragraphLines(lines, line);
          const tag = synctexTag(s, file);
          start =
            tag === undefined
              ? undefined
              : synctexForward(s, tag, map.toBefore(para.start));
        }
        let text: string | undefined;
        if (line === undefined) {
          // Without SyncTeX, the paragraph with the selected line's text
          const para = await this.locate(v, [
            "--text",
            String(msg.context ?? ""),
          ]);
          file = para?.path;
          line = para?.line;
          text = para?.text;
        }
        void v.panel.webview.postMessage({
          type: "located",
          reqId: msg.reqId,
          file,
          line,
          start,
          text,
        });
        return;
      }
      case "add": {
        if (msg.review) {
          // Where it's about goes in the review file with it
          const args = ["-m", String(msg.text)];
          if (typeof msg.page === "number") {
            args.push("--page", String(msg.page));
          }
          if (typeof msg.pdfLine === "number") {
            args.push("--line", String(msg.pdfLine));
          }
          if (typeof msg.highlight === "string" && msg.highlight) {
            args.push("--highlight", msg.highlight);
          }
          if (typeof msg.section === "string" && msg.section) {
            args.push("--section", msg.section);
          }
          const review = this.review(v);
          await this.edit(["new", "comment"], v.pdf, args, review ?? v.pdf);
          break;
        }
        const args = ["--line", String(msg.line), "-m", String(msg.text)];
        if (typeof msg.highlight === "string" && msg.highlight) {
          args.push(
            "--highlight",
            msg.highlight,
            "--occ",
            String(msg.occ ?? 0),
          );
        }
        await this.edit(["new", "comment"], String(msg.file), args);
        break;
      }
      case "reply":
        await this.edit(["update", "comment"], String(msg.file), [
          ...ref(),
          "--reply",
          String(msg.text),
        ]);
        break;
      case "resolve":
        await this.edit(["update", "comment"], String(msg.file), [
          ...ref(),
          msg.resolved ? "--resolve" : "--reopen",
        ]);
        break;
      case "delete": {
        const choice = await vscode.window.showWarningMessage(
          msg.review
            ? "Delete this comment from the review?"
            : "Delete this comment thread and its replies?",
          { modal: true },
          "Delete",
        );
        if (choice !== "Delete") {
          return;
        }
        if (msg.review) {
          // Numbered in the review, so it's found through the PDF
          await this.edit(
            ["delete", "comment"],
            v.pdf,
            ["--id", String(msg.id)],
            String(msg.file),
          );
          break;
        }
        await this.edit(["delete", "comment"], String(msg.file), ref());
        break;
      }
      case "openSource":
        await this.openSource(
          v,
          String(msg.file),
          Number(msg.line),
          undefined,
          msg.where === "side" ? "side" : "here",
        );
        return;
      case "state": {
        const st = (msg.state ?? {}) as Record<string, unknown>;
        await this.context.globalState.update(PREFS_KEY, {
          showComments: st.showComments,
          showPanel: st.showPanel,
          panelWidth: st.panelWidth,
          showResolved: st.showResolved,
        });
        await this.context.workspaceState.update(`${VIEW_KEY}:${v.pdf}`, {
          scale: st.scale,
          scrollTop: st.scrollTop,
          reviewSection: st.reviewSection,
        });
        return;
      }
      case "openIssue":
        if (typeof msg.url === "string" && /^https?:\/\//.test(msg.url)) {
          await vscode.env.openExternal(vscode.Uri.parse(msg.url));
        }
        return;
      default:
        return;
    }
    await this.sendThreads(v);
  }
}

function rel(root: string, fsPath: string): string {
  return path.relative(root, fsPath).replace(/\\/g, "/");
}

function buildHtml(
  webview: vscode.Webview,
  pdfjs: vscode.Uri,
  nonce: string,
  title: string,
  saved: object,
): string {
  const uri = (...p: string[]): string =>
    webview.asWebviewUri(vscode.Uri.joinPath(pdfjs, ...p)).toString();
  const csp = webview.cspSource;
  const config = {
    lib: uri("legacy", "build", "pdf.min.mjs"),
    worker: uri("legacy", "build", "pdf.worker.min.mjs"),
    viewer: uri("legacy", "web", "pdf_viewer.mjs"),
    cMapUrl: `${uri("cmaps")}/`,
    standardFontDataUrl: `${uri("standard_fonts")}/`,
    wasmUrl: `${uri("wasm")}/`,
    iccUrl: `${uri("iccs")}/`,
  };
  return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-${nonce}' 'wasm-unsafe-eval' ${csp}; style-src 'unsafe-inline' ${csp}; img-src ${csp} data: blob:; font-src ${csp} data: blob:; connect-src ${csp}; worker-src blob:;">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>${escapeHtml(title)}</title>
<link rel="stylesheet" href="${uri("legacy", "web", "pdf_viewer.css")}">
<style>
  :root { --open: #e8a317; --resolved: #8a8a8a; --panel-width: 260px; }
  html, body { margin: 0; padding: 0; height: 100%; overflow: hidden;
    font-family: var(--vscode-font-family); font-size: var(--vscode-font-size);
    color: var(--vscode-foreground); background: var(--vscode-editor-background); }
  #toolbar { display: flex; align-items: center; gap: 6px; padding: 4px 8px;
    border-bottom: 1px solid var(--vscode-panel-border); height: 28px; box-sizing: content-box; }
  #toolbar .spacer { flex: 1; }
  #toolbar #status { opacity: 0.8; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  button { background: var(--vscode-button-secondaryBackground); color: var(--vscode-button-secondaryForeground);
    border: none; padding: 3px 8px; border-radius: 2px; cursor: pointer; font: inherit; }
  button:hover { background: var(--vscode-button-secondaryHoverBackground); }
  button.primary { background: var(--vscode-button-background); color: var(--vscode-button-foreground); }
  button.primary:hover { background: var(--vscode-button-hoverBackground); }
  button[aria-pressed="true"] { outline: 1px solid var(--vscode-focusBorder); }
  label { display: inline-flex; align-items: center; gap: 4px; white-space: nowrap; }
  #main { position: absolute; top: 37px; left: 0; right: 0; bottom: 0; display: flex; }
  #wrap { position: relative; flex: 1; }
  #viewerContainer { position: absolute; inset: 0; overflow: auto; outline: none; background: var(--vscode-editorWidget-background, #525659); }
  #side { width: var(--panel-width); flex: none; display: flex; flex-direction: column;
    border-left: 1px solid var(--vscode-panel-border); box-sizing: border-box; }
  #side-head { display: flex; align-items: center; justify-content: space-between; padding: 4px 4px 4px 8px;
    font-weight: 600; }
  #side-head button { background: none; padding: 0 6px; font-size: 16px; line-height: 1; }
  #panel { flex: 1; overflow-y: auto; padding: 0 8px 8px; box-sizing: border-box; }
  #resizer { width: 4px; cursor: col-resize; flex: none; }
  #resizer:hover, #resizer.dragging { background: var(--vscode-sash-hoverBorder, var(--vscode-focusBorder)); }
  body.no-panel #side, body.no-panel #resizer,
  body.no-comments #side, body.no-comments #resizer, body.no-comments .ck-layer { display: none; }
  .ck-layer { position: absolute; inset: 0; pointer-events: none; z-index: 5; }
  .ck-hl { position: absolute; background: rgba(255, 200, 0, 0.35); pointer-events: auto; cursor: pointer;
    mix-blend-mode: multiply; }
  .ck-hl.resolved { background: rgba(140, 140, 140, 0.25); }
  .ck-hl.selected { background: rgba(255, 160, 0, 0.6); }
  .ck-bar { position: absolute; width: 3px; background: var(--open); pointer-events: auto; cursor: pointer; }
  .ck-bar.resolved { background: var(--resolved); }
  .ck-pin { position: absolute; min-width: 18px; height: 18px; border-radius: 9px 9px 9px 2px; background: var(--open);
    color: #000; font: bold 11px sans-serif; display: flex; align-items: center; justify-content: center;
    pointer-events: auto; cursor: pointer; box-shadow: 0 1px 3px rgba(0,0,0,0.4); padding: 0 4px; box-sizing: border-box; }
  .ck-pin.resolved { background: var(--resolved); }
  .ck-pin.selected { outline: 2px solid var(--vscode-focusBorder); }
  .ck-flash { position: absolute; background: rgba(0, 120, 255, 0.25); border-radius: 2px; pointer-events: none;
    animation: ck-fade 1.6s ease-out forwards; }
  @keyframes ck-fade { 0%, 50% { opacity: 1; } 100% { opacity: 0; } }
  .thread { border: 1px solid var(--vscode-panel-border); border-left: 3px solid var(--open); border-radius: 3px;
    padding: 6px 8px; margin-bottom: 8px; cursor: pointer; }
  .thread.resolved { border-left-color: var(--resolved); opacity: 0.8; }
  .thread.selected { outline: 1px solid var(--vscode-focusBorder); }
  .thread .quote { border-left: 2px solid var(--vscode-textBlockQuote-border, #888); padding-left: 6px; margin: 2px 0 6px;
    font-style: italic; opacity: 0.85; }
  .msg { margin: 4px 0; }
  .msg .who { font-weight: 600; }
  .msg .when { opacity: 0.6; font-size: 0.9em; margin-left: 4px; }
  .msg .text { white-space: pre-wrap; word-wrap: break-word; }
  .thread .meta { display: flex; gap: 6px; align-items: center; font-size: 0.9em; opacity: 0.8; margin-bottom: 2px; }
  .thread .actions { display: none; gap: 4px; flex-wrap: wrap; margin-top: 6px; }
  .thread.selected .actions, .thread.composer .actions { display: flex; }
  textarea { width: 100%; box-sizing: border-box; min-height: 48px; resize: vertical; font: inherit;
    color: var(--vscode-input-foreground); background: var(--vscode-input-background);
    border: 1px solid var(--vscode-input-border, transparent); padding: 4px; }
  .badge { font-size: 0.85em; padding: 0 4px; border-radius: 2px; background: var(--vscode-badge-background);
    color: var(--vscode-badge-foreground); }
  a { color: var(--vscode-textLink-foreground); cursor: pointer; }
  #find { position: absolute; top: 0; right: 16px; z-index: 30; display: flex; align-items: center; gap: 2px;
    padding: 4px; background: var(--vscode-editorWidget-background, #252526);
    border: 1px solid var(--vscode-editorWidget-border, transparent); border-top: none;
    box-shadow: 0 2px 8px var(--vscode-widget-shadow, rgba(0, 0, 0, 0.36)); }
  #find[hidden] { display: none; }
  .badge { display: inline-block; min-width: 18px; margin-left: 6px; padding: 0 5px; box-sizing: border-box;
    border-radius: 9px; font-size: 11px; line-height: 18px; text-align: center;
    color: var(--vscode-badge-foreground, #fff); background: var(--vscode-badge-background, #4d4d4d); }
  .badge[hidden] { display: none; }
  #find input { width: 200px; font: inherit; padding: 3px 6px; outline: none;
    color: var(--vscode-input-foreground); background: var(--vscode-input-background);
    border: 1px solid var(--vscode-input-border, transparent); border-radius: 2px; }
  #find input:focus { border-color: var(--vscode-focusBorder); }
  #find.missing input { border-color: var(--vscode-inputValidation-errorBorder, #be1100); }
  #find-count { min-width: 64px; padding: 0 6px; white-space: nowrap; opacity: 0.8; }
  #find button { background: none; padding: 2px 6px; }
  #find button:hover { background: var(--vscode-toolbar-hoverBackground, rgba(90, 93, 94, 0.31)); }
  #select-actions { position: absolute; display: none; z-index: 20; gap: 4px; padding: 3px; border-radius: 4px;
    background: var(--vscode-editorWidget-background, #252526);
    border: 1px solid var(--vscode-editorWidget-border, var(--vscode-panel-border, #454545));
    box-shadow: 0 2px 8px var(--vscode-widget-shadow, rgba(0, 0, 0, 0.36)); }
  /* Secondary buttons are often translucent, which over a page of text is
     hard to read, so these sit on the widget's own background */
  #select-actions button:not(.primary) { background: transparent;
    color: var(--vscode-editorWidget-foreground, var(--vscode-foreground)); }
  #select-actions button:not(.primary):hover {
    background: var(--vscode-toolbar-hoverBackground, rgba(128, 128, 128, 0.25)); }
  .empty { opacity: 0.7; padding: 4px; }
  .review-bar { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; padding: 4px; margin-bottom: 6px; opacity: 0.85; }
  .review-bar a { cursor: pointer; text-decoration: underline; }
  .section-head { font-weight: 600; margin: 8px 0 4px; opacity: 0.85; }
  .section-pick { margin-top: 6px; gap: 6px; }
  .section-pick select { font: inherit; color: var(--vscode-dropdown-foreground); background: var(--vscode-dropdown-background);
    border: 1px solid var(--vscode-dropdown-border, transparent); }
</style>
</head>
<body>
<div id="toolbar">
  <button id="zoom-out" title="Zoom out">&minus;</button>
  <button id="zoom-in" title="Zoom in">+</button>
  <button id="fit" title="Fit width">Fit</button>
  <span id="page"></span>
  <span class="spacer"></span>
  <span id="status"></span>
  <label title="Show resolved threads"><input type="checkbox" id="show-resolved"> Resolved</label>
  <button id="toggle-comments" aria-pressed="true" title="Show or hide comments">Comments<span id="comment-count" class="badge" hidden></span></button>
</div>
<div id="main">
  <div id="wrap">
    <div id="viewerContainer" tabindex="-1"><div id="viewer" class="pdfViewer"></div></div>
    <div id="find" hidden>
      <input id="find-input" type="text" placeholder="Find" spellcheck="false" aria-label="Find">
      <span id="find-count"></span>
      <button id="find-prev" title="Previous match (Shift+Enter)" aria-label="Previous match">&uarr;</button>
      <button id="find-next" title="Next match (Enter)" aria-label="Next match">&darr;</button>
      <button id="find-close" title="Close (Escape)" aria-label="Close">&times;</button>
    </div>
    <div id="select-actions">
      <button id="select-comment" class="primary">Comment</button>
      <button id="select-source" title="Open the source at this text">Go to source</button>
      <button id="select-source-side" title="Open the source at this text, beside the PDF">To the side</button>
    </div>
  </div>
  <div id="resizer"></div>
  <aside id="side">
    <div id="side-head">Comments<button id="close-panel" title="Hide the comment threads, keeping them on the PDF">&times;</button></div>
    <div id="panel"></div>
  </aside>
</div>
<script nonce="${nonce}" type="module">
const config = ${JSON.stringify(config)};
const LIGATURES = ${JSON.stringify(LIGATURES)};
${findText.toString()}
${normalizeSelection.toString()}
const vscode = acquireVsCodeApi();
const state = Object.assign({ showComments: true, showPanel: true, panelWidth: 260, showResolved: false, scale: "page-width" }, ${JSON.stringify(
    saved,
  )}, vscode.getState() || {});
// Kept by the extension too, since the webview's own state goes when its
// tab is closed, e.g., swapping to the source and back
let saveTimer;
const save = () => {
  vscode.setState(state);
  clearTimeout(saveTimer);
  saveTimer = setTimeout(() => vscode.postMessage({ type: "state", state }), 300);
};
const pdfjsLib = await import(config.lib);
const { EventBus, PDFFindController, PDFLinkService, PDFViewer } = await import(config.viewer);
// A worker from another origin is refused, so it's loaded from a blob
const workerCode = await (await fetch(config.worker)).text();
pdfjsLib.GlobalWorkerOptions.workerPort = new Worker(
  URL.createObjectURL(new Blob([workerCode], { type: "text/javascript" })),
  { type: "module" },
);
const container = document.getElementById("viewerContainer");
const panel = document.getElementById("panel");
const statusEl = document.getElementById("status");
const selectBtn = document.getElementById("select-actions");
const eventBus = new EventBus();
const linkService = new PDFLinkService({ eventBus });
const findController = new PDFFindController({ linkService, eventBus });
const viewer = new PDFViewer({ container, eventBus, linkService, findController, removePageBorders: true });
linkService.setViewer(viewer);
let pdfDoc = null;
let threads = [];
let selected = null;
let composer = null;
// Null when comments go in the source, else the review file they go in,
// or "" when it isn't made yet
let review = null;
const textCache = new Map();
const pending = new Map();
let reqCounter = 0;

function setStatus(text) { statusEl.textContent = text || ""; statusEl.title = text || ""; }
function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}
function visible(t) { return state.showResolved || !t.resolved; }
function pageView(n) { return viewer.getPageView(n - 1); }
// SyncTeX measures from the top-left of the page in points; PDF.js from the
// bottom-left
function toViewport(n, x, y) {
  const vp = pageView(n).viewport;
  return vp.convertToViewportPoint(x, vp.viewBox[3] - y);
}
function fromViewport(n, vx, vy) {
  const vp = pageView(n).viewport;
  const [x, y] = vp.convertToPdfPoint(vx, vy);
  return { x, y: vp.viewBox[3] - y };
}
async function pageText(n) {
  if (!textCache.has(n)) {
    textCache.set(n, pdfDoc.getPage(n).then((p) => p.getTextContent()).then((tc) => {
      const view = pageView(n).viewport.viewBox;
      let span = 0;
      // The text layer has a span for each item with text, in order
      return tc.items.filter((it) => "str" in it).map((it) => ({
        str: it.str, x: it.transform[4], base: it.transform[5], width: it.width,
        height: it.height || Math.hypot(it.transform[2], it.transform[3]),
        top: view[3] - it.transform[5], span: it.str ? span++ : -1,
      }));
    }));
  }
  return textCache.get(n);
}
// Each occurrence of some text from the top of a line to either the bottom
// of one, or a place in the text, in reading order
async function occurrences(text, from, to) {
  const out = [];
  for (let n = from.page; n <= Math.min(to.page, pdfDoc.numPages); n++) {
    const items = await pageText(n);
    for (const r of findText(items, text)) {
      const y = items[r.start.item].top;
      if (n === from.page && y < from.y - 2) continue;
      if (n === to.page) {
        const { item, offset } = r.start;
        if (to.item === undefined ? y > to.y + 2 : item > to.item || (item === to.item && offset >= to.offset)) continue;
      }
      out.push({ page: n, range: r, items });
    }
  }
  return out;
}
// Where a page's content starts on screen, inside its border
function pageBox(div) {
  const r = div.getBoundingClientRect();
  return { left: r.left + div.clientLeft, top: r.top + div.clientTop };
}
// The text of the line nearest each of two heights on a page, and those
// between, as context for finding its paragraph in the source
async function lineText(n, y0, y1 = y0) {
  const items = (await pageText(n)).filter((it) => it.str.trim());
  const near = (y) => items.reduce((a, it) => (!a || Math.abs(it.top - y - 3) < Math.abs(a.top - y - 3) ? it : a), null);
  const a = near(y0), b = near(y1);
  if (!a) return "";
  return items.filter((it) => it.top >= a.top - 1 && it.top <= b.top + 1).map((it) => it.str).join(" ");
}
// A manuscript's line numbers down a page's margin, if it has them
async function marginNumbers(n) {
  const items = await pageText(n);
  const width = pageView(n).viewport.viewBox[2];
  const nums = items.filter((it) => /^\\d{1,5}$/.test(it.str.trim()) && (it.x < width * 0.15 || it.x > width * 0.85));
  // A run of them, not, e.g., a page number
  return nums.length >= 5 ? nums : [];
}
// The margin line number beside a height on a page, measured to the middle
// of a line of text
async function lineNumberAt(n, y) {
  const mid = (it) => it.top - it.height / 3;
  const near = (await marginNumbers(n)).reduce((a, it) => (!a || Math.abs(mid(it) - y) < Math.abs(mid(a) - y) ? it : a), null);
  return near && Math.abs(mid(near) - y) < near.height * 1.5 ? Number(near.str.trim()) : null;
}
// Where a review comment is about, from its page, line number, and quote,
// as the line it's on
async function placeReview(t) {
  if (!t.page || t.page > pdfDoc.numPages) return null;
  const items = await pageText(t.page);
  const shown = items.filter((x) => x.str.trim());
  if (!shown.length) return null;
  const numbered = t.pdf_line ? (await marginNumbers(t.page)).find((it) => Number(it.str.trim()) === t.pdf_line) : null;
  let line = numbered ?? null;
  if (t.highlight) {
    const hits = findText(items, t.highlight.text);
    const dist = (r) => (line ? Math.abs(items[r.start.item].top - line.top) : 0);
    const hit = hits.reduce((a, r) => (!a || dist(r) < dist(a) ? r : a), null);
    if (hit) line = items[hit.start.item];
  }
  line ??= shown.reduce((a, it) => (it.top < a.top ? it : a));
  const left = Math.min(...shown.map((x) => x.x));
  const right = Math.max(...shown.map((x) => x.x + x.width));
  const rect = { page: t.page, x: left, y: line.top - line.height, width: right - left, height: line.height * 1.25 };
  return { start: rect, end: rect };
}
// Where a paragraph is in the PDF from its text alone, for when there's no
// SyncTeX: runs of its words, from its start and end, that are found
const placeCache = new Map();
function findParagraph(text) {
  if (!placeCache.has(text)) placeCache.set(text, placeParagraph(text));
  return placeCache.get(text);
}
async function placeParagraph(text) {
  const words = text.split(/\\s+/).filter(Boolean);
  if (!words.length) return null;
  // Runs of fewer words for a short paragraph, e.g., an equation
  const sizes = [8, 5].filter((s) => s <= words.length);
  if (!sizes.length) sizes.push(words.length);
  const pages = [];
  for (let n = 1; n <= pdfDoc.numPages; n++) pages.push(await pageText(n));
  const hitsOf = (needle) => {
    const hits = [];
    pages.forEach((items, i) => findText(items, needle).forEach((r) => hits.push({ page: i + 1, items, r })));
    return hits;
  };
  const after = (h, s) => h.page > s.page || (h.page === s.page && h.r.start.item >= s.r.start.item);
  const rect = (h, item) => {
    const it = h.items[item];
    const shown = h.items.filter((x) => x.str.trim());
    const left = Math.min(...shown.map((x) => x.x));
    const right = Math.max(...shown.map((x) => x.x + x.width));
    return { page: h.page, x: left, y: it.top - it.height, width: right - left, height: it.height * 1.25 };
  };
  let start = null;
  let fallback = null;
  for (const size of sizes) {
    for (let i = 0; i + size <= words.length && i < 20 && !start; i++) {
      const hits = hitsOf(words.slice(i, i + size).join(" "));
      if (hits.length === 1) start = hits[0];
      else if (hits.length && !fallback) fallback = hits[0];
    }
  }
  start ??= fallback;
  if (!start) return null;
  let end = null;
  for (const size of sizes) {
    for (let i = words.length - size; i >= 0 && i > words.length - size - 20 && !end; i--) {
      end = hitsOf(words.slice(i, i + size).join(" ")).find((h) => after(h, start)) ?? null;
    }
  }
  return { start: rect(start, start.r.start.item), end: rect(end ?? start, (end ?? start).r.end.item) };
}
function spans(n) {
  return pageView(n)?.div?.querySelectorAll(".textLayer span:not(.markedContent, .highlight)") ?? [];
}
// Rectangles around a match, from the text layer where it's rendered, since
// that has the real glyph widths, otherwise estimated from the text items
function rangeRects(m) {
  const rects = [];
  const pv = pageView(m.page);
  const box = pageBox(pv.div);
  const domSpans = spans(m.page);
  for (let i = m.range.start.item; i <= m.range.end.item; i++) {
    const it = m.items[i];
    const len = Math.max(it.str.length, 1);
    const a = i === m.range.start.item ? m.range.start.offset : 0;
    const b = i === m.range.end.item ? m.range.end.offset : it.str.length;
    if (b <= a || !it.width) continue;
    const node = domSpans[it.span]?.firstChild;
    if (node?.nodeType === 3 && node.textContent === it.str) {
      const range = document.createRange();
      range.setStart(node, a);
      range.setEnd(node, b);
      for (const r of range.getClientRects()) {
        rects.push({ left: r.left - box.left, top: r.top - box.top, width: r.width, height: r.height });
      }
      continue;
    }
    const r = [
      ...pv.viewport.convertToViewportPoint(it.x + (it.width * a) / len, it.base - it.height * 0.25),
      ...pv.viewport.convertToViewportPoint(it.x + (it.width * b) / len, it.base + it.height * 0.85),
    ];
    rects.push({ left: Math.min(r[0], r[2]), top: Math.min(r[1], r[3]), width: Math.abs(r[2] - r[0]), height: Math.abs(r[3] - r[1]) });
  }
  return rects;
}
function layer(n) {
  const pv = pageView(n);
  if (!pv || !pv.div) return null;
  let el = pv.div.querySelector(".ck-layer");
  if (!el) {
    el = document.createElement("div");
    el.className = "ck-layer";
    pv.div.appendChild(el);
  }
  return el;
}
function addEl(parent, cls, box, t) {
  const el = document.createElement("div");
  el.className = cls + (t.resolved ? " resolved" : "") + (selected === t.key ? " selected" : "");
  Object.assign(el.style, { left: box.left + "px", top: box.top + "px" });
  if (box.width !== undefined) el.style.width = box.width + "px";
  if (box.height !== undefined) el.style.height = box.height + "px";
  el.addEventListener("click", (e) => { e.stopPropagation(); select(t.key, false); });
  parent.appendChild(el);
  return el;
}
let drawGen = 0;
async function draw() {
  if (!pdfDoc) return;
  const gen = ++drawGen;
  const drawn = new Map();
  for (let n = 1; n <= pdfDoc.numPages; n++) {
    const pv = pageView(n);
    pv?.div?.querySelector(".ck-layer")?.replaceChildren();
  }
  const pins = new Map();
  for (const t of threads) {
    if (!visible(t)) continue;
    if (!t.start && t.review && t.page) {
      const place = await placeReview(t);
      if (gen !== drawGen) return;
      if (place) Object.assign(t, place);
      else if (!t.unplaced) { t.unplaced = true; renderPanel(); }
    }
    if (!t.start && t.anchor) {
      const place = await findParagraph(t.anchor.text);
      if (gen !== drawGen) return;
      if (place) Object.assign(t, place);
      else if (!t.unplaced) { t.unplaced = true; renderPanel(); }
    }
    if (!t.start) continue;
    const startLayer = layer(t.start.page);
    if (!startLayer) continue;
    const end = t.end && t.end.page === t.start.page ? t.end : null;
    const view = pageView(t.start.page).viewport.viewBox;
    const [x0, y0] = toViewport(t.start.page, t.start.x + t.start.width + 4, t.start.y);
    const [, y1] = toViewport(t.start.page, 0, end ? end.y + end.height : view[3]);
    addEl(startLayer, "ck-bar", { left: x0, top: y0, height: Math.max(y1 - y0, 8) }, t);
    // Threads on the same paragraph fan out to the right
    const key = t.start.page + ":" + Math.round(t.start.y);
    const k = pins.get(key) ?? 0;
    pins.set(key, k + 1);
    const pin = addEl(startLayer, "ck-pin", { left: x0 + 6 + k * 22, top: y0 - 2 }, t);
    // A review's comments are numbered, and threads count their messages
    pin.textContent = t.review ? String(t.number ?? t.id) : String(t.messages.length);
    pin.title = (t.review ? (t.section ? t.section + " " : "") + (t.number ?? t.id) + ": " : t.messages[0]?.author + ": ") +
      t.messages[0]?.text;
    if (t.highlight && !t.highlight.detached) {
      const last = t.end ?? t.start;
      const found = await occurrences(t.highlight.text, t.start, {
        page: last.page, y: last.y + last.height,
      });
      if (gen !== drawGen) return;
      const m = found[t.highlight.occ] ?? found[0];
      if (m) {
        const hlLayer = layer(m.page);
        for (const r of rangeRects(m)) addEl(hlLayer, "ck-hl", r, t);
      }
    }
  }
}
function renderPanel() {
  const shown = threads.filter(visible);
  const parts = [];
  if (review !== null) {
    parts.push('<div class="review-bar"><span>Comments go in ' +
      (review ? '<a data-act="open-review" title="Open the review file beside the PDF, at its summary">' + esc(review) + "</a>" :
        "a review file beside this PDF") +
      '</span><button data-act="general">General comment</button></div>');
  }
  if (composer) {
    const where = composer.review ? reviewWhere(composer.page, composer.pdfLine) : "";
    parts.push('<div class="thread composer" data-key="__new">' + (where ? '<div class="meta">' + esc(where) + "</div>" : "") +
      (composer.text ? '<div class="quote">' + esc(composer.text) + "</div>" : "") +
      '<textarea id="new-text" placeholder="Add a comment"></textarea>' +
      (composer.review ? '<label class="section-pick">Add to <select id="new-section">' +
        reviewSections().map((x) => '<option' + (x === pickedSection() ? " selected" : "") + ">" + esc(x) + "</option>").join("") +
        "</select></label>" : "") +
      '<div class="actions"><button class="primary" data-act="save-new">Comment</button><button data-act="cancel-new">Cancel</button></div></div>');
  }
  if (!shown.length && !composer) {
    const hidden = threads.length - shown.length;
    parts.push('<div class="empty">No ' + (hidden ? "open " : "") + "comments. Select text in the PDF to add one." +
      (hidden ? " " + hidden + " resolved hidden." : "") + "</div>");
  }
  let heading;
  for (const t of shown) {
    if (t.review) {
      if (t.section && t.section !== heading) {
        heading = t.section;
        parts.push('<div class="section-head">' + esc(heading) + "</div>");
      }
      parts.push('<div class="thread' + (selected === t.key ? " selected" : "") + '" data-key="' + esc(t.key) + '">' +
        '<div class="meta"><span>' + esc((t.number ?? t.id) + ". " + reviewWhere(t.page, t.pdf_line, t.pdf_end_line)) + "</span>" +
        (t.unplaced ? '<span title="Its page or text was not found in the PDF">Not placed</span>' : "") + "</div>" +
        (t.highlight ? '<div class="quote">' + esc(t.highlight.text) + "</div>" : "") +
        '<div class="msg"><div class="text">' + esc(t.messages[0]?.text) + "</div></div>" +
        '<div class="actions"><button data-act="source" title="Edit it in the review file">Edit</button>' +
        '<button data-act="delete">Delete</button></div></div>');
      continue;
    }
    const msgs = t.messages.map((m) => '<div class="msg"><span class="who">' + esc(m.author) + '</span>' +
      (m.date ? '<span class="when">' + esc(m.date) + '</span>' : "") + '<div class="text">' + esc(m.text) + "</div></div>").join("");
    parts.push('<div class="thread' + (t.resolved ? " resolved" : "") + (selected === t.key ? " selected" : "") + '" data-key="' + esc(t.key) + '">' +
      '<div class="meta">' + (t.resolved ? '<span class="badge">Resolved</span>' : "") +
      (t.issue ? '<a data-act="issue" title="' + esc(t.issue) + '">Issue</a>' : "") +
      (!t.unplaced ? "" : '<span title="Its paragraph was not found in the PDF">Not placed</span>') + "</div>" +
      (t.highlight?.text ? '<div class="quote">' + esc(t.highlight.text) + (t.highlight.detached ? " (removed)" : "") + "</div>" : "") + msgs +
      '<div class="actions"><textarea placeholder="Reply"></textarea>' +
      '<button class="primary" data-act="reply">Reply</button>' +
      '<button data-act="resolve">' + (t.resolved ? "Reopen" : "Resolve") + "</button>" +
      '<button data-act="source">Source</button><button data-act="delete">Delete</button></div></div>');
  }
  // Keep anything typed but not yet sent
  const typed = new Map([...panel.querySelectorAll("textarea")].map((el) => [el.closest(".thread")?.dataset.key, el.value]));
  const focused = document.activeElement?.closest?.(".thread")?.dataset.key;
  panel.innerHTML = parts.join("");
  for (const el of panel.querySelectorAll("textarea")) {
    const key = el.closest(".thread")?.dataset.key;
    if (typed.get(key)) el.value = typed.get(key);
    if (key === focused) el.focus();
  }
  if (composer && !focused) panel.querySelector("#new-text")?.focus();
}
// The review's comments sections, plus major and minor ones to start
function reviewSections() {
  const found = [...new Set(threads.filter((t) => t.review && t.section).map((t) => t.section))];
  for (const x of ["Major comments", "Minor comments"]) {
    if (!found.some((f) => f.toLowerCase() === x.toLowerCase())) found.push(x);
  }
  return found;
}
// The section last added to, else the review's last, else major
function pickedSection() {
  const sections = reviewSections();
  if (sections.includes(state.reviewSection)) return state.reviewSection;
  return threads.filter((t) => t.review && t.section).at(-1)?.section ?? "Major comments";
}
// Where a review comment is about, as the review file writes it
function reviewWhere(page, line, endLine) {
  if (!page) return "General";
  const lines = line ? (endLine && endLine !== line ? ", lines " + line + "-" + endLine : ", line " + line) : "";
  return "Page " + page + lines;
}
function select(key, scroll) {
  selected = key;
  if (!state.showPanel) { state.showPanel = true; applyState(); }
  renderPanel();
  void draw();
  const t = threads.find((x) => x.key === key);
  panel.querySelector('[data-key="' + CSS.escape(key) + '"]')?.scrollIntoView({ block: "nearest" });
  if (scroll && t?.start) reveal(t.start);
}
function reveal(rect) {
  const pv = pageView(rect.page);
  if (!pv) return;
  const [x0, y0] = toViewport(rect.page, rect.x, rect.y);
  const [x1, y1] = toViewport(rect.page, rect.x + rect.width, rect.y + rect.height);
  container.scrollTo({ top: pv.div.offsetTop + y0 - container.clientHeight / 3 });
  const el = document.createElement("div");
  el.className = "ck-flash";
  Object.assign(el.style, { left: Math.min(x0, x1) + "px", top: Math.min(y0, y1) + "px",
    width: Math.max(Math.abs(x1 - x0), 20) + "px", height: Math.max(Math.abs(y1 - y0), 10) + "px" });
  pv.div.appendChild(el);
  setTimeout(() => el.remove(), 1700);
}
panel.addEventListener("click", (e) => {
  const act = e.target.closest("[data-act]")?.dataset.act;
  if (act === "open-review") { vscode.postMessage({ type: "openSource", file: review, line: 1, where: "side" }); return; }
  if (act === "general") { composer = { text: "", occ: 0, review: true }; renderPanel(); return; }
  const card = e.target.closest(".thread");
  if (!card) return;
  if (card.dataset.key === "__new") {
    if (act === "cancel-new") { composer = null; renderPanel(); }
    if (act === "save-new") {
      const text = panel.querySelector("#new-text").value.trim();
      if (!text || (!composer.file && !composer.review)) return;
      if (composer.review) {
        const section = panel.querySelector("#new-section")?.value;
        if (section) { state.reviewSection = section; save(); }
        vscode.postMessage({ type: "add", review: true, page: composer.page, pdfLine: composer.pdfLine, text, highlight: composer.text, section });
      } else {
        vscode.postMessage({ type: "add", file: composer.file, line: composer.line, text, highlight: composer.text, occ: composer.occ });
      }
      composer = null;
      setStatus("Saving comment\\u2026");
      renderPanel();
    }
    return;
  }
  const t = threads.find((x) => x.key === card.dataset.key);
  if (!t) return;
  const target = { file: t.path, id: t.id ?? undefined, line: t.id ? undefined : t.line };
  if (!act) { if (selected !== t.key) select(t.key, true); return; }
  if (act === "reply") {
    const text = card.querySelector("textarea").value.trim();
    if (text) vscode.postMessage({ type: "reply", ...target, text });
  } else if (act === "resolve") {
    vscode.postMessage({ type: "resolve", ...target, resolved: !t.resolved });
  } else if (act === "delete") {
    vscode.postMessage({ type: "delete", ...target, review: !!t.review });
  } else if (act === "source") {
    vscode.postMessage({ type: "openSource", file: t.path, line: t.line, where: t.review ? "side" : "here" });
  } else if (act === "issue") {
    vscode.postMessage({ type: "openIssue", url: t.issue });
  }
});
panel.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) {
    e.target.closest(".thread")?.querySelector("button.primary")?.click();
  }
});
// Selecting text offers to comment on it
container.addEventListener("mouseup", () => {
  setTimeout(() => {
    const sel = document.getSelection();
    const text = sel && !sel.isCollapsed ? normalizeSelection(sel.toString()) : "";
    if (!text || !sel.anchorNode || !container.contains(sel.anchorNode)) { selectBtn.style.display = "none"; return; }
    const rects = sel.getRangeAt(0).getClientRects();
    const lastRect = rects[rects.length - 1];
    const wrapRect = document.getElementById("wrap").getBoundingClientRect();
    selectBtn.style.left = (lastRect.right - wrapRect.left + 4) + "px";
    selectBtn.style.top = (lastRect.bottom - wrapRect.top + 4) + "px";
    selectBtn.style.display = "flex";
  }, 0);
});
container.addEventListener("scroll", () => { selectBtn.style.display = "none"; });
selectBtn.addEventListener("mousedown", (e) => e.preventDefault());
// How far into an element's text a point in it is
function offsetIn(el, node, offset) {
  if (node.nodeType !== 3) return 0;
  const r = document.createRange();
  r.setStart(el, 0);
  r.setEnd(node, offset);
  return r.toString().length;
}
// The selected text, where it starts on its page, and the lines it's on
async function selection() {
  const sel = document.getSelection();
  if (!sel || sel.isCollapsed) return null;
  const range = sel.getRangeAt(0);
  const rects = range.getClientRects();
  const startNode = range.startContainer;
  // Search matches split a text layer span, so it's the one around them
  let startEl = startNode.nodeType === 3 ? startNode.parentElement : startNode;
  if (startEl.classList.contains("highlight")) startEl = startEl.parentElement;
  const pageDiv = startEl.closest(".page");
  if (!rects.length || !pageDiv) return null;
  const n = Number(pageDiv.dataset.pageNumber);
  // Where the selection starts in the page's text items
  const domIndex = [...spans(n)].indexOf(startEl);
  const item = (await pageText(n)).findIndex((it) => it.span === domIndex && domIndex >= 0);
  const box = pageBox(pageDiv);
  const first = rects[0];
  const last = rects[rects.length - 1];
  const at = fromViewport(n, first.left - box.left + 1, first.top - box.top + first.height / 2);
  const atEnd = fromViewport(n, last.left - box.left, last.top - box.top + last.height / 2);
  return {
    text: normalizeSelection(sel.toString()), page: n, at, item,
    offset: offsetIn(startEl, startNode, range.startOffset),
    context: await lineText(n, at.y, atEnd.y),
  };
}
// Go to the source of the selection, or of a point on a page
async function sourceAt(point, where) {
  const sel = point ? null : await selection();
  if (sel) {
    vscode.postMessage({ type: "sourceAt", page: sel.page, x: sel.at.x, y: sel.at.y, context: sel.context, focus: sel.text, where });
  } else if (point) {
    const { page: n, at } = point;
    vscode.postMessage({ type: "sourceAt", page: n, x: at.x, y: at.y, context: await lineText(n, at.y), where });
  }
}
// The page and point there under a point in the window
function pointAt(cx, cy) {
  const pageDiv = document.elementFromPoint(cx, cy)?.closest(".page");
  if (!pageDiv) return null;
  const n = Number(pageDiv.dataset.pageNumber);
  const box = pageBox(pageDiv);
  return { page: n, at: fromViewport(n, cx - box.left, cy - box.top) };
}
for (const [id, where] of [["select-source", "here"], ["select-source-side", "side"]]) {
  document.getElementById(id).addEventListener("click", () => {
    selectBtn.style.display = "none";
    void sourceAt(null, where);
  });
}
document.getElementById("select-comment").addEventListener("click", async () => {
  selectBtn.style.display = "none";
  const sel = await selection();
  if (!sel) return;
  const { text, page: n, at, item: selItem, offset: selOffset, context } = sel;
  // A review comment says where it's about rather than going in the source
  if (review !== null) {
    composer = { text, occ: 0, review: true, page: n, pdfLine: await lineNumberAt(n, at.y) };
    state.showComments = true;
    state.showPanel = true;
    applyState();
    renderPanel();
    return;
  }
  const reqId = ++reqCounter;
  const located = new Promise((resolve) => pending.set(reqId, resolve));
  vscode.postMessage({ type: "locate", reqId, page: n, x: at.x, y: at.y, context });
  composer = { text, occ: 0 };
  state.showComments = true;
  state.showPanel = true;
  applyState();
  renderPanel();
  const loc = await located;
  if (!composer || composer.text !== text) return;
  if (!loc.file) {
    setStatus("Can't find the source of that text.");
    composer = null;
    renderPanel();
    return;
  }
  composer.file = loc.file;
  composer.line = loc.line;
  if (!loc.start && loc.text) loc.start = (await findParagraph(loc.text))?.start;
  // The highlight is the nth occurrence of its text in the paragraph
  if (loc.start) {
    const to = selItem >= 0 ? { page: n, item: selItem, offset: selOffset } : { page: n, y: at.y - 6 };
    const found = await occurrences(text, loc.start, to);
    composer.occ = found.length;
  }
});
// Ctrl or Cmd-click goes to the source, with Alt to open it beside
// The last point clicked, which the shortcut to the source goes from while
// it's in view
let clickedAt = null;
container.addEventListener("click", (e) => {
  const point = pointAt(e.clientX, e.clientY);
  if (point) clickedAt = point;
  if (point && (e.ctrlKey || e.metaKey)) void sourceAt(point, e.altKey ? "side" : "here");
});
// Where the context menu was opened, for its Go to Source items, which use
// the selection when it was opened on it
let contextAt = null;
container.addEventListener("contextmenu", (e) => {
  const sel = document.getSelection();
  const onSelection = !!sel && !sel.isCollapsed && [...sel.getRangeAt(0).getClientRects()].some(
    (r) => e.clientX >= r.left && e.clientX <= r.right && e.clientY >= r.top && e.clientY <= r.bottom);
  const point = pointAt(e.clientX, e.clientY);
  contextAt = point && { point: onSelection ? null : point };
});
// From the context menu, or else the shortcut, which goes from the
// selection, the point clicked, or a third of the way down the view, where
// going to the PDF puts the source
function goToSource(where, fromMenu) {
  if (fromMenu) {
    if (contextAt) void sourceAt(contextAt.point, where);
    return;
  }
  const sel = document.getSelection();
  if (sel && !sel.isCollapsed && sel.anchorNode && container.contains(sel.anchorNode)) {
    void sourceAt(null, where);
    return;
  }
  const view = container.getBoundingClientRect();
  const clicked = clickedAt && pageView(clickedAt.page);
  if (clicked) {
    const [x, y] = toViewport(clickedAt.page, clickedAt.at.x, clickedAt.at.y);
    const box = pageBox(clicked.div);
    if (box.top + y >= view.top && box.top + y <= view.bottom) {
      void sourceAt(clickedAt, where);
      return;
    }
  }
  const point = pointAt(view.left + view.width / 2, view.top + view.height / 3) ?? pointAt(view.left + view.width / 2, view.top + view.height / 2);
  if (point) void sourceAt(point, where);
}
function applyState() {
  document.body.classList.toggle("no-comments", !state.showComments);
  document.body.classList.toggle("no-panel", !state.showPanel);
  document.documentElement.style.setProperty("--panel-width", state.panelWidth + "px");
  document.getElementById("toggle-comments").setAttribute("aria-pressed", String(state.showComments));
  document.getElementById("show-resolved").checked = state.showResolved;
  save();
}
document.getElementById("toggle-comments").addEventListener("click", () => {
  state.showComments = !state.showComments;
  // Showing them again brings back the threads too
  if (state.showComments) state.showPanel = true;
  applyState();
});
document.getElementById("close-panel").addEventListener("click", () => {
  state.showPanel = false;
  applyState();
});
// Dragging the sidebar's edge resizes it
const resizer = document.getElementById("resizer");
resizer.addEventListener("pointerdown", (e) => {
  resizer.setPointerCapture(e.pointerId);
  resizer.classList.add("dragging");
  const move = (ev) => {
    state.panelWidth = Math.round(Math.min(Math.max(window.innerWidth - ev.clientX, 160), window.innerWidth * 0.6));
    document.documentElement.style.setProperty("--panel-width", state.panelWidth + "px");
  };
  const up = () => {
    resizer.classList.remove("dragging");
    resizer.removeEventListener("pointermove", move);
    save();
  };
  resizer.addEventListener("pointermove", move);
  resizer.addEventListener("pointerup", up, { once: true });
});
document.getElementById("show-resolved").addEventListener("change", (e) => {
  state.showResolved = e.target.checked;
  applyState();
  renderPanel();
  void draw();
});
const setScale = (v) => { viewer.currentScaleValue = v; state.scale = String(v); save(); };
document.getElementById("zoom-in").addEventListener("click", () => setScale(Math.min(viewer.currentScale * 1.1, 5)));
document.getElementById("zoom-out").addEventListener("click", () => setScale(Math.max(viewer.currentScale / 1.1, 0.25)));
document.getElementById("fit").addEventListener("click", () => setScale("page-width"));
eventBus.on("pagesinit", () => {
  viewer.currentScaleValue = state.scale;
  if (state.scrollTop) container.scrollTop = state.scrollTop;
});
eventBus.on("pagechanging", (e) => {
  document.getElementById("page").textContent = e.pageNumber + " / " + (pdfDoc?.numPages ?? "");
});
container.addEventListener("scroll", () => { state.scrollTop = container.scrollTop; save(); });
eventBus.on("textlayerrendered", () => void draw());
new ResizeObserver(() => { if (pdfDoc && state.scale === "page-width") viewer.currentScaleValue = "page-width"; }).observe(container);
async function load(url) {
  try {
    const doc = await pdfjsLib.getDocument({
      url, cMapUrl: config.cMapUrl, cMapPacked: true, standardFontDataUrl: config.standardFontDataUrl,
      wasmUrl: config.wasmUrl, iccUrl: config.iccUrl, useWorkerFetch: false, isEvalSupported: false,
    }).promise;
    const old = pdfDoc;
    pdfDoc = doc;
    textCache.clear();
    viewer.setDocument(doc);
    linkService.setDocument(doc);
    document.getElementById("page").textContent = "1 / " + doc.numPages;
    // pdf.js 6 destroys a document through its loading task
    void old?.loadingTask.destroy();
  } catch (err) {
    setStatus("Couldn't open the PDF: " + (err?.message ?? err));
  }
}
// Searching the PDF's text, with Cmd/Ctrl+F, as in an editor
const findBar = document.getElementById("find");
const findInput = document.getElementById("find-input");
const findCount = document.getElementById("find-count");
function find(type, previous = false) {
  eventBus.dispatch("find", { source: findBar, type, query: findInput.value, caseSensitive: false,
    entireWord: false, highlightAll: true, findPrevious: previous, matchDiacritics: false });
}
function openFind() {
  const text = document.getSelection()?.toString().trim();
  if (text && !text.includes("\\n")) findInput.value = normalizeSelection(text);
  findBar.hidden = false;
  findInput.focus();
  findInput.select();
  if (findInput.value) find("");
}
function closeFind() {
  findBar.hidden = true;
  eventBus.dispatch("findbarclose", { source: findBar });
  container.focus();
}
function showCount({ current, total }) {
  findCount.textContent = !findInput.value ? "" : total ? current + " of " + total : "No results";
  findBar.classList.toggle("missing", !!findInput.value && !total);
}
eventBus.on("updatefindmatchescount", (e) => showCount(e.matchesCount));
eventBus.on("updatefindcontrolstate", (e) => showCount(e.matchesCount));
findInput.addEventListener("input", () => find(""));
findInput.addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    find("again", e.shiftKey);
  } else if (e.key === "Escape") {
    e.preventDefault();
    closeFind();
  }
});
document.getElementById("find-prev").addEventListener("click", () => find("again", true));
document.getElementById("find-next").addEventListener("click", () => find("again"));
document.getElementById("find-close").addEventListener("click", closeFind);
window.addEventListener("keydown", (e) => {
  const mod = e.metaKey || e.ctrlKey;
  if (mod && !e.altKey && e.key.toLowerCase() === "f") {
    e.preventDefault();
    openFind();
  } else if (((mod && e.key.toLowerCase() === "g") || e.key === "F3") && !findBar.hidden && findInput.value) {
    e.preventDefault();
    find("again", e.shiftKey);
  } else if (e.key === "Escape" && !findBar.hidden && !e.target.closest?.("textarea")) {
    closeFind();
  }
});
window.addEventListener("message", (e) => {
  const msg = e.data;
  if (msg.type === "load") void load(msg.url);
  else if (msg.type === "threads") {
    threads = msg.threads;
    review = msg.review ?? null;
    const open = threads.filter((t) => !t.resolved).length;
    const count = document.getElementById("comment-count");
    count.textContent = String(open);
    count.hidden = !open;
    document.getElementById("toggle-comments").title = "Show or hide comments (" + open + " open, "
      + (threads.length - open) + " resolved)";
    // Which sources changed goes in the tooltip, since there can be many
    setStatus(msg.synctex && msg.stale.length ? "Rebuild to place comments exactly" : "");
    if (msg.synctex && msg.stale.length) statusEl.title = "Changed since this PDF was built: " + msg.stale.join(", ");
    renderPanel();
    void draw();
  } else if (msg.type === "status") setStatus(msg.text);
  else if (msg.type === "reveal") reveal(msg.rect);
  else if (msg.type === "revealText") void findParagraph(msg.text).then((p) => p ? reveal(p.start) : setStatus("Can't find that paragraph in the PDF."));
  else if (msg.type === "located") pending.get(msg.reqId)?.(msg);
  else if (msg.type === "goToSource") goToSource(msg.where, msg.fromMenu);
});
applyState();
vscode.postMessage({ type: "ready" });
</script>
</body>
</html>`;
}

function escapeHtml(s: string): string {
  return s.replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ] ?? c,
  );
}
