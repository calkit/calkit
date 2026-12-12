/**
 * The connections view: a webview drawing a project's components, what each
 * shows and makes, and the connections between them, with what's missing an
 * origin marked.
 */
import * as path from "node:path";
import * as vscode from "vscode";
import {
  BOX_WIDTH,
  ENVIRONMENT_TITLE_HEIGHT,
  FRAME_TITLE_HEIGHT,
  HEADER_HEIGHT,
  ROW_HEIGHT,
  SOURCE_HEIGHT,
  getLayout,
} from "./core";
import type { ConnectionGraph, ConnectionNode } from "./core";

type ViewMessage = {
  // What a connection was drawn to
  target?: string;
  type?:
    | "toggle"
    | "expandAll"
    | "collapseAll"
    | "refresh"
    | "add"
    | "link"
    | "connect"
    | "question"
    | "select"
    | "openSystem";
  id?: string;
};

// Open the view. The caller supplies how to read the graph and what
// selecting a node does, so this module stays free of extension-global state.
export function openConnectionsView(
  context: vscode.ExtensionContext,
  nonce: string,
  loadGraph: () => Promise<ConnectionGraph>,
  onSelect: (node: ConnectionNode, graph: ConnectionGraph) => void,
  onAdd: (graph: ConnectionGraph) => Promise<void>,
  onConnect: (source: ConnectionNode, target: ConnectionNode) => Promise<void>,
  workspaceRoot: string,
): vscode.WebviewPanel {
  const panel = vscode.window.createWebviewPanel(
    "calkit.connections",
    "Connections",
    vscode.ViewColumn.Active,
    { enableScripts: true, retainContextWhenHidden: true },
  );
  context.subscriptions.push(panel);
  let graph: ConnectionGraph = { nodes: [], edges: [] };
  const collapsed = new Set<string>();
  const postLayout = (): void => {
    void panel.webview.postMessage({
      type: "layout",
      layout: getLayout(graph, collapsed),
    });
  };
  const load = async (): Promise<void> => {
    try {
      graph = await loadGraph();
      postLayout();
    } catch (error) {
      void panel.webview.postMessage({
        type: "error",
        message: error instanceof Error ? error.message : String(error),
      });
    }
  };
  // Whatever changes the project's components or pipeline shows here
  // without asking, e.g., an origin defined from this view
  const watcher = vscode.workspace.createFileSystemWatcher(
    new vscode.RelativePattern(
      workspaceRoot,
      "{calkit.yaml,dvc.yaml,dvc.lock}",
    ),
  );
  let pending: ReturnType<typeof setTimeout> | undefined;
  const reload = (): void => {
    clearTimeout(pending);
    pending = setTimeout(() => void load(), 500);
  };
  watcher.onDidChange(reload);
  watcher.onDidCreate(reload);
  watcher.onDidDelete(reload);
  panel.onDidDispose(() => {
    clearTimeout(pending);
    watcher.dispose();
  });
  panel.webview.html = buildConnectionsHtml(
    nonce,
    panel.webview,
    context.extensionUri,
  );
  const showError = (error: unknown): void => {
    void vscode.window.showErrorMessage(
      error instanceof Error ? error.message : String(error),
    );
  };
  panel.webview.onDidReceiveMessage(
    (msg: ViewMessage) => {
      const components = graph.nodes.filter((n) => n.role === "component");
      if (msg?.type === "refresh") {
        void load();
      } else if (msg?.type === "add") {
        // Whatever was added shows once it's there
        void onAdd(graph).then(load, showError);
      } else if (msg?.type === "expandAll") {
        collapsed.clear();
        postLayout();
      } else if (msg?.type === "collapseAll") {
        components.forEach((n) => collapsed.add(n.id));
        postLayout();
      } else if (msg?.type === "toggle" && typeof msg.id === "string") {
        if (!collapsed.delete(msg.id)) {
          collapsed.add(msg.id);
        }
        postLayout();
      } else if (msg?.type === "connect") {
        const source = graph.nodes.find((n) => n.id === msg.id);
        const target = graph.nodes.find((n) => n.id === msg.target);
        if (source && target) {
          void onConnect(source, target).then(load, showError);
        }
      } else if (msg?.type === "question") {
        // Open calkit.yaml where the question is written
        const asked = graph.questions?.find((q) => q.id === msg.id);
        const uri = vscode.Uri.file(path.join(workspaceRoot, "calkit.yaml"));
        void vscode.workspace.openTextDocument(uri).then((doc) => {
          const start = asked?.question.split(/\s+/).slice(0, 4).join(" ");
          const offset = start ? doc.getText().indexOf(start) : -1;
          const position = doc.positionAt(Math.max(offset, 0));
          return vscode.window.showTextDocument(doc, {
            selection: new vscode.Range(position, position),
          });
        });
      } else if (msg?.type === "link") {
        const texPath = graph.nodes.find((n) => n.id === msg.id)?.path;
        if (texPath) {
          void vscode.commands.executeCommand(
            "calkit-vscode.linkOverleaf",
            texPath,
          );
        }
      } else if (msg?.type === "openSystem") {
        const url = graph.systems?.find((s) => s.id === msg.id)?.url;
        // Only web pages, since the address comes from the project
        if (url && /^https?:\/\//i.test(url)) {
          void vscode.env.openExternal(vscode.Uri.parse(url));
        }
      } else if (msg?.type === "select" && typeof msg.id === "string") {
        // A document's typed numbers are listed under its own id
        const id = msg.id.replace(/:typed-numbers$/, "");
        const node = graph.nodes.find((n) => n.id === id);
        if (node) {
          onSelect(
            id === msg.id ? node : { ...node, kind: "typed-numbers" },
            graph,
          );
        }
      }
    },
    undefined,
    context.subscriptions,
  );
  void load();
  return panel;
}

// The page, which only draws the layouts it's sent and reports clicks, with
// its script and styles in media/, shared with the browser extension
export function buildConnectionsHtml(
  nonce: string,
  webview: vscode.Webview,
  extensionUri: vscode.Uri,
): string {
  const media = (name: string): string =>
    webview
      .asWebviewUri(vscode.Uri.joinPath(extensionUri, "media", name))
      .toString();
  const sizes = JSON.stringify({
    boxWidth: BOX_WIDTH,
    header: HEADER_HEIGHT,
    row: ROW_HEIGHT,
    source: SOURCE_HEIGHT,
    frameTitle: FRAME_TITLE_HEIGHT,
    environmentTitle: ENVIRONMENT_TITLE_HEIGHT,
  });
  return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-${nonce}'; style-src 'unsafe-inline' ${
    webview.cspSource
  };">
<title>Connections</title>
<link rel="stylesheet" href="${media("connections.css")}">
</head>
<body data-sizes='${sizes}'>
<div id="toolbar">
  <span id="status">Loading</span>
  <button id="add" class="primary">+ Add</button>
  <button id="expand-all">Expand all</button>
  <button id="collapse-all">Collapse all</button>
  <button id="fit">Fit</button>
  <button id="refresh">Refresh</button>
</div>
<div id="tooltip" hidden></div>
<div id="viewport"><div id="message"></div><svg id="svg" hidden><g id="canvas"></g></svg></div>
<script nonce="${nonce}" src="${media("connections.js")}"></script>
</body>
</html>`;
}
