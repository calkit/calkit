/**
 * A read-only preview of PowerPoint files, drawn with the same library as
 * the hub's, that follows the file as the pipeline rewrites it.
 */
import * as path from "node:path";
import * as vscode from "vscode";
import { getMissingReason } from "../app-files/core";
import { isOnThisMachine, openInApp } from "../app-files/view";

export const PPTX_PREVIEW_VIEW_TYPE = "calkit.pptxPreview";

export class PptxPreviewProvider
  implements vscode.CustomReadonlyEditorProvider
{
  constructor(
    private readonly extensionUri: vscode.Uri,
    private readonly getNonce: () => string,
  ) {}

  openCustomDocument(uri: vscode.Uri): vscode.CustomDocument {
    return { uri, dispose: () => undefined };
  }

  resolveCustomEditor(
    document: vscode.CustomDocument,
    panel: vscode.WebviewPanel,
  ): void {
    const { uri } = document;
    const { webview } = panel;
    const media = vscode.Uri.joinPath(this.extensionUri, "media");
    const [unzip, library] = ["jszip", "pptx-preview"].map((name) =>
      vscode.Uri.joinPath(this.extensionUri, "node_modules", name, "dist"),
    );
    webview.options = {
      enableScripts: true,
      localResourceRoots: [media, unzip, library],
    };
    // Sent as bytes, rather than fetched by the page, so a file in Git
    // history or linked outside the project shows too
    const load = async (): Promise<void> => {
      try {
        // Copied since a Node Buffer, as this can be, is sent as JSON
        const data = new Uint8Array(await vscode.workspace.fs.readFile(uri));
        await webview.postMessage({ type: "slides", data });
      } catch (error) {
        const reason =
          uri.scheme === "file" ? getMissingReason(uri.fsPath) : undefined;
        const message = error instanceof Error ? error.message : String(error);
        await webview.postMessage({
          type: "error",
          message: reason ?? message,
        });
      }
    };
    webview.onDidReceiveMessage((msg: { type?: string }) => {
      if (msg?.type === "ready") {
        void load();
      } else if (msg?.type === "openInApp") {
        void openInApp(uri);
      }
    });
    if (uri.scheme !== "git") {
      // Names are compared here, since one can have glob characters in it
      const watcher = vscode.workspace.createFileSystemWatcher(
        new vscode.RelativePattern(vscode.Uri.joinPath(uri, ".."), "*"),
      );
      const name = path.basename(uri.fsPath).normalize();
      let pending: ReturnType<typeof setTimeout> | undefined;
      const reload = (changed: vscode.Uri): void => {
        if (path.basename(changed.fsPath).normalize() === name) {
          clearTimeout(pending);
          pending = setTimeout(() => void load(), 300);
        }
      };
      watcher.onDidChange(reload);
      watcher.onDidCreate(reload);
      watcher.onDidDelete(reload);
      panel.onDidDispose(() => {
        clearTimeout(pending);
        watcher.dispose();
      });
    }
    const getUri = (dir: vscode.Uri, ...names: string[]): string =>
      webview.asWebviewUri(vscode.Uri.joinPath(dir, ...names)).toString();
    webview.html = buildPptxPreviewHtml(
      this.getNonce(),
      webview.cspSource,
      getUri(media, "pptx.css"),
      [
        getUri(unzip, "jszip.min.js"),
        getUri(library, "pptx-preview.umd.js"),
        getUri(media, "pptx.js"),
      ],
      isOnThisMachine(uri),
    );
  }
}

// The page, which can't reach the network, nor run anything a slide's text
// brings with it, which the library sets as HTML
export function buildPptxPreviewHtml(
  nonce: string,
  cspSource: string,
  stylesUri: string,
  scriptUris: string[],
  canOpenInApp: boolean,
): string {
  return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-${nonce}'; style-src 'unsafe-inline' ${cspSource}; img-src data: blob:; media-src data: blob:;">
<title>PowerPoint Preview</title>
<link rel="stylesheet" href="${stylesUri}">
</head>
<body>
<div id="toolbar">
  <button id="previous" aria-label="Previous slide" title="Previous slide" disabled>&#8249;</button>
  <span id="position"></span>
  <button id="next" aria-label="Next slide" title="Next slide" disabled>&#8250;</button>
  <span id="status" role="status">Loading</span>
  ${canOpenInApp ? '<button id="open-in-app">Open in Default App</button>' : ""}
</div>
<div id="viewport"></div>
${scriptUris
  .map((uri) => `<script nonce="${nonce}" src="${uri}"></script>`)
  .join("\n")}
</body>
</html>`;
}
