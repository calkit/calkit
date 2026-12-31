/**
 * Comment threads kept in LaTeX, Typst, Quarto, and Markdown source, shown
 * at what they're about in the text editor with VS Code's comments, where
 * they can be started, replied to, resolved, and deleted. The CLI reads and
 * writes them, so they're placed by the same rules everywhere.
 */
import { execFile } from "node:child_process";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { promisify } from "node:util";
import * as vscode from "vscode";

import { findProjectDir } from "../markdown/core";
import {
  getCommentFormat,
  getNewThreadArgs,
  getThreadKey,
  getThreadRange,
  getThreadRefArgs,
  parseCommentDate,
  type SourceThread,
} from "./core";

const execFileAsync = promisify(execFile);

export const SOURCE_COMMENTS_CONTROLLER = "calkit-source-comments";
export const COMMAND_COMMENT_CREATE = "calkit-vscode.comments.create";
export const COMMAND_COMMENT_REPLY = "calkit-vscode.comments.reply";
export const COMMAND_COMMENT_RESOLVE = "calkit-vscode.comments.resolve";
export const COMMAND_COMMENT_REOPEN = "calkit-vscode.comments.reopen";
export const COMMAND_COMMENT_DELETE = "calkit-vscode.comments.delete";

const TOO_OLD = "The calkit on your PATH is too old for comments here.";

export interface SourceCommentsDeps {
  // Offer to upgrade the CLI, saying why
  promptUpgrade: (message: string) => void;
  log: (message: string) => void;
}

export class SourceComments implements vscode.Disposable {
  private controller: vscode.CommentController;
  // Each open document's threads, by key
  private threads = new Map<string, Map<string, vscode.CommentThread>>();
  // The CLI arguments that find each listed thread in its file, if any do
  private listed = new WeakMap<vscode.CommentThread, string[] | undefined>();
  // Each document's latest listing, so an older one finishing late is
  // dropped
  private generation = new Map<string, number>();
  private timers = new Map<string, ReturnType<typeof setTimeout>>();
  // A thread just started here, shown open when it's listed
  private expandKey?: string;
  // Upgrading is offered once, not on every refresh
  private offeredUpgrade = false;
  private disposables: vscode.Disposable[] = [];

  constructor(private readonly deps: SourceCommentsDeps) {
    this.controller = vscode.comments.createCommentController(
      SOURCE_COMMENTS_CONTROLLER,
      "Calkit",
    );
    this.controller.options = { placeHolder: "Comment", prompt: "Comment" };
    this.controller.commentingRangeProvider = {
      provideCommentingRanges: (doc) =>
        this.projectDir(doc)
          ? [new vscode.Range(0, 0, Math.max(doc.lineCount - 1, 0), 0)]
          : [],
    };
    this.disposables.push(
      this.controller,
      vscode.workspace.onDidOpenTextDocument((doc) => this.schedule(doc, 0)),
      vscode.workspace.onDidSaveTextDocument((doc) => this.schedule(doc, 0)),
      // Edits move threads, and a file changed outside, e.g., by the CLI,
      // is reloaded
      vscode.workspace.onDidChangeTextDocument((e) =>
        this.schedule(e.document, 500),
      ),
      vscode.workspace.onDidCloseTextDocument((doc) => this.clear(doc)),
      vscode.commands.registerCommand(
        COMMAND_COMMENT_CREATE,
        (reply: vscode.CommentReply) => this.run(() => this.create(reply)),
      ),
      vscode.commands.registerCommand(
        COMMAND_COMMENT_REPLY,
        (reply: vscode.CommentReply) =>
          this.run(async () => {
            if (!reply.text.trim()) {
              return;
            } else if (this.listed.has(reply.thread)) {
              await this.edit(reply.thread, ["--reply", reply.text]);
            } else {
              await this.create(reply);
            }
          }),
      ),
      vscode.commands.registerCommand(
        COMMAND_COMMENT_RESOLVE,
        (thread: vscode.CommentThread) =>
          this.run(() => this.edit(thread, ["--resolve"])),
      ),
      vscode.commands.registerCommand(
        COMMAND_COMMENT_REOPEN,
        (thread: vscode.CommentThread) =>
          this.run(() => this.edit(thread, ["--reopen"])),
      ),
      vscode.commands.registerCommand(
        COMMAND_COMMENT_DELETE,
        (thread: vscode.CommentThread) => this.run(() => this.delete(thread)),
      ),
    );
    for (const doc of vscode.workspace.textDocuments) {
      this.schedule(doc, 0);
    }
  }

  dispose(): void {
    for (const timer of this.timers.values()) {
      clearTimeout(timer);
    }
    for (const threads of this.threads.values()) {
      for (const thread of threads.values()) {
        thread.dispose();
      }
    }
    for (const d of this.disposables) {
      d.dispose();
    }
  }

  // The Calkit project a document with comment threads is in, if it is,
  // where the CLI runs for it
  private projectDir(doc: vscode.TextDocument): string | undefined {
    const folder = vscode.workspace.getWorkspaceFolder(doc.uri);
    if (
      doc.uri.scheme !== "file" ||
      !folder ||
      !getCommentFormat(doc.fileName)
    ) {
      return undefined;
    }
    return findProjectDir(
      doc.uri.fsPath,
      folder.uri.fsPath,
      fs.existsSync,
      path,
    );
  }

  private schedule(doc: vscode.TextDocument, delay: number): void {
    if (!this.projectDir(doc)) {
      return;
    }
    const key = doc.uri.toString();
    clearTimeout(this.timers.get(key));
    this.timers.set(
      key,
      setTimeout(() => {
        this.timers.delete(key);
        void this.refresh(doc);
      }, delay),
    );
  }

  private clear(doc: vscode.TextDocument): void {
    const key = doc.uri.toString();
    clearTimeout(this.timers.get(key));
    this.timers.delete(key);
    this.generation.delete(key);
    for (const thread of this.threads.get(key)?.values() ?? []) {
      thread.dispose();
    }
    this.threads.delete(key);
  }

  // List a document's threads and show them. Unsaved text is listed from a
  // copy, so threads stay at what they're about while it's edited.
  private async refresh(doc: vscode.TextDocument): Promise<void> {
    const dir = this.projectDir(doc);
    if (!dir || doc.isClosed) {
      return;
    }
    const key = doc.uri.toString();
    const gen = (this.generation.get(key) ?? 0) + 1;
    this.generation.set(key, gen);
    let text = doc.getText();
    let file = doc.uri.fsPath;
    let tmp: string | undefined;
    try {
      if (doc.isDirty) {
        tmp = fs.mkdtempSync(path.join(os.tmpdir(), "calkit-comments-"));
        file = path.join(tmp, path.basename(file));
        fs.writeFileSync(file, text);
      } else {
        // As the CLI reads it, which may be newer than what's shown
        text = fs.readFileSync(file, "utf8");
      }
      const listed: SourceThread[] = JSON.parse(
        await this.calkit(["list", "comments", file, "--json"], dir),
      );
      if (this.generation.get(key) !== gen || doc.isClosed) {
        return;
      }
      // Without those in files it inputs
      const own = listed.filter(
        (t) => path.resolve(dir, t.path) === path.resolve(file),
      );
      this.show(doc, own, text.split(/\r?\n/));
    } catch (err) {
      this.deps.log(
        `Couldn't list comments in ${doc.uri.fsPath}: ${
          (err as Error).message
        }`,
      );
    } finally {
      if (tmp) {
        fs.rmSync(tmp, { recursive: true, force: true });
      }
    }
  }

  // Update the shown threads in place, so a reply being written isn't lost
  private show(
    doc: vscode.TextDocument,
    listed: SourceThread[],
    lines: string[],
  ): void {
    const key = doc.uri.toString();
    const old =
      this.threads.get(key) ?? new Map<string, vscode.CommentThread>();
    const next = new Map<string, vscode.CommentThread>();
    for (const t of listed) {
      const k = getThreadKey(t);
      const r = getThreadRange(t, lines);
      const range = new vscode.Range(
        r.startLine,
        r.startChar,
        r.endLine,
        r.endChar,
      );
      let thread = old.get(k);
      old.delete(k);
      if (!thread) {
        thread = this.controller.createCommentThread(doc.uri, range, []);
        thread.collapsibleState =
          k === this.expandKey
            ? vscode.CommentThreadCollapsibleState.Expanded
            : vscode.CommentThreadCollapsibleState.Collapsed;
      } else if (!thread.range?.isEqual(range)) {
        thread.range = range;
      }
      if (k === this.expandKey) {
        this.expandKey = undefined;
      }
      thread.comments = t.messages.map((m) => ({
        body: m.text,
        mode: vscode.CommentMode.Preview,
        author: { name: m.author || "Unknown" },
        timestamp: parseCommentDate(m.date),
      }));
      thread.label = t.highlight?.text
        ? `"${t.highlight.text}"${t.highlight.detached ? " (removed)" : ""}`
        : undefined;
      thread.state = t.resolved
        ? vscode.CommentThreadState.Resolved
        : vscode.CommentThreadState.Unresolved;
      const ref = getThreadRefArgs(t, listed);
      thread.contextValue = !ref
        ? "readonly"
        : t.resolved
        ? "resolved"
        : "open";
      thread.canReply = ref !== undefined;
      this.listed.set(thread, ref);
      next.set(k, thread);
    }
    for (const thread of old.values()) {
      thread.dispose();
    }
    this.threads.set(key, next);
  }

  // Run a command's work, showing what went wrong
  private async run(work: () => Promise<void>): Promise<void> {
    try {
      await work();
    } catch (err) {
      const message = String((err as Error)?.message ?? err);
      // Upgrading has already been offered
      if (!message.startsWith(TOO_OLD)) {
        void vscode.window.showErrorMessage(message);
      }
    }
  }

  // The document a thread is in, saved, since the CLI edits the file, and
  // the project it's in
  private async open(
    thread: vscode.CommentThread,
  ): Promise<{ doc: vscode.TextDocument; dir: string }> {
    const doc = await vscode.workspace.openTextDocument(thread.uri);
    const dir = this.projectDir(doc);
    if (!dir) {
      throw new Error("Comments need a file in a Calkit project.");
    }
    if (doc.isDirty && !(await doc.save())) {
      throw new Error("Comment not saved: unsaved changes.");
    }
    return { doc, dir };
  }

  // Start a thread on the range VS Code made it for
  private async create(reply: vscode.CommentReply): Promise<void> {
    const { thread, text } = reply;
    if (!text.trim()) {
      return;
    }
    const { doc, dir } = await this.open(thread);
    const format = getCommentFormat(doc.fileName);
    if (!format) {
      return;
    }
    const r = thread.range ?? new vscode.Range(0, 0, 0, 0);
    const args = getNewThreadArgs(format, doc.getText().split(/\r?\n/), {
      startLine: r.start.line,
      startChar: r.start.character,
      endLine: r.end.line,
      endChar: r.end.character,
    });
    const added: SourceThread = JSON.parse(
      await this.calkit(
        ["new", "comment", doc.uri.fsPath, ...args, "-m", text, "--json"],
        dir,
      ),
    );
    this.expandKey = getThreadKey(added);
    thread.dispose();
    await this.refresh(doc);
  }

  // Reply to, resolve, or reopen a listed thread
  private async edit(
    thread: vscode.CommentThread,
    args: string[],
  ): Promise<void> {
    const ref = this.listed.get(thread);
    if (!ref) {
      return;
    }
    const { doc, dir } = await this.open(thread);
    await this.calkit(
      ["update", "comment", doc.uri.fsPath, ...ref, ...args],
      dir,
    );
    await this.refresh(doc);
  }

  private async delete(thread: vscode.CommentThread): Promise<void> {
    if (!this.listed.has(thread)) {
      // One being started, not written yet
      thread.dispose();
      return;
    }
    const ref = this.listed.get(thread);
    if (!ref) {
      return;
    }
    const choice = await vscode.window.showWarningMessage(
      "Delete thread and its replies?",
      { modal: true },
      "Delete",
    );
    if (choice !== "Delete") {
      return;
    }
    const { doc, dir } = await this.open(thread);
    await this.calkit(["delete", "comment", doc.uri.fsPath, ...ref], dir);
    await this.refresh(doc);
  }

  private async calkit(args: string[], cwd: string): Promise<string> {
    try {
      const { stdout } = await execFileAsync("calkit", args, {
        cwd,
        maxBuffer: 64 * 1024 * 1024,
      });
      return stdout;
    } catch (err) {
      const stderr = String((err as { stderr?: string }).stderr ?? "");
      if (/No such (command|option)/.test(stderr)) {
        if (!this.offeredUpgrade) {
          this.offeredUpgrade = true;
          this.deps.promptUpgrade(`${TOO_OLD} Upgrade it to use them.`);
        }
        throw new Error(`${TOO_OLD} Upgrade it with: calkit upgrade`);
      }
      throw new Error(stderr.trim() || String((err as Error).message ?? err));
    }
  }
}
