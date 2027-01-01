/**
 * Opening a file in the app this machine opens its kind with.
 */
import * as path from "node:path";
import * as vscode from "vscode";
import {
  copyOutOfDvcCache,
  getMissingReason,
  getUnsafeReason,
  isAppFile,
} from "./core";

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
    await vscode.env.openExternal(uri);
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    void vscode.window.showErrorMessage(
      getMissingReason(uri.fsPath) ?? `Couldn't open ${name}: ${message}`,
    );
  }
}
