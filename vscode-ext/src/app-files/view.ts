/**
 * Opening a file in the app this machine opens its kind with.
 */
import * as path from "node:path";
import * as vscode from "vscode";
import { PDF_REVIEW_VIEW_TYPE } from "../latex/review";
import {
  copyOutOfDvcCache,
  getMissingReason,
  getUnsafeReason,
  isAppFile,
} from "./core";

// Kinds of files that show in an editor when this machine's apps can't reach
// them
const EDITOR_EXTENSIONS = new Set([
  ...[".pptx", ".csv", ".html", ".htm", ".svg"],
  ...[".png", ".jpg", ".jpeg", ".gif"],
]);

// Whether a file is on the machine showing the window, whose apps could
// open it, rather than, e.g., on a server, in a container, or in Git history
export function isOnThisMachine(uri: vscode.Uri): boolean {
  return (
    uri.scheme === "file" &&
    vscode.env.remoteName === undefined &&
    vscode.env.uiKind === vscode.UIKind.Desktop
  );
}

export async function openInApp(uri: vscode.Uri): Promise<void> {
  const name = path.basename(uri.fsPath);
  if (!isOnThisMachine(uri)) {
    const extension = path.extname(name).toLowerCase();
    if (extension === ".pdf") {
      await vscode.commands.executeCommand(
        "vscode.openWith",
        uri,
        PDF_REVIEW_VIEW_TYPE,
      );
      return;
    }
    if (EDITOR_EXTENSIONS.has(extension)) {
      await vscode.commands.executeCommand("vscode.open", uri);
      return;
    }
    const show = "Show in Explorer";
    const choice = await vscode.window.showErrorMessage(
      `${name} isn't on this machine. Download it from Explorer to open it.`,
      show,
    );
    if (choice === show) {
      await vscode.commands.executeCommand("revealInExplorer", uri);
    }
    return;
  }
  // openExternal reports success even when nothing opens, so what would stop
  // it is checked first
  const reason = getMissingReason(uri.fsPath);
  if (reason) {
    void vscode.window.showErrorMessage(reason);
    return;
  }
  try {
    // Checked after the copy, since the cache's own names have no extension
    const copied =
      isAppFile(uri.fsPath) && (await copyOutOfDvcCache(uri.fsPath));
    const unsafeReason = getUnsafeReason(uri.fsPath);
    if (unsafeReason) {
      void vscode.window.showErrorMessage(unsafeReason);
      return;
    }
    if (copied) {
      vscode.window.setStatusBarMessage(
        `Copied ${name} out of DVC cache to open it`,
        5000,
      );
    }
    // As a string, which VS Code takes though its types don't say so, since
    // it encodes a Uri twice, so a name with # or ? in it isn't found.
    // Windows needs the drive's colon as is.
    const url = uri.toString().replace(/^(file:\/\/\/[a-z])%3A/i, "$1:");
    await vscode.env.openExternal(url as unknown as vscode.Uri);
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    void vscode.window.showErrorMessage(
      getMissingReason(uri.fsPath) ?? `Couldn't open ${name}: ${message}`,
    );
  }
}
