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
  panel.webview.html = buildConnectionsHtml(nonce);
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

// The page, which only draws the layouts it's sent and reports clicks
export function buildConnectionsHtml(nonce: string): string {
  return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-${nonce}'; style-src 'unsafe-inline';">
<title>Connections</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body { height: 100%; overflow: hidden; font-family: var(--vscode-font-family, system-ui, sans-serif); font-size: var(--vscode-font-size, 13px); color: var(--vscode-foreground, #333); background: var(--vscode-editor-background, #fff); }
  body { display: flex; flex-direction: column; --missing: var(--vscode-errorForeground, #d1242f); --muted: var(--vscode-descriptionForeground, #6e7781); --border: var(--vscode-panel-border, #c8ccd0); --box: var(--vscode-editorWidget-background, #f6f8fa); --accent: var(--vscode-focusBorder, #0969da); --pending: var(--vscode-editorWarning-foreground, #bf8700); --overleaf: #138a07; }
  #toolbar { display: flex; align-items: center; gap: 8px; padding: 8px 12px; border-bottom: 1px solid var(--border); flex-shrink: 0; }
  #status { flex: 1; color: var(--muted); }
  #status.missing { color: var(--missing); cursor: pointer; }
  button { background: var(--vscode-button-secondaryBackground, #eaeef2); color: var(--vscode-button-secondaryForeground, #24292f); border: none; padding: 3px 8px; cursor: pointer; border-radius: 2px; font: inherit; }
  button.primary { background: var(--vscode-button-background, #1f883d); color: var(--vscode-button-foreground, #fff); }
  button.primary:hover { background: var(--vscode-button-hoverBackground, #1a7f37); }
  button:not(.primary):hover { background: var(--vscode-button-secondaryHoverBackground, #d0d7de); }
  #viewport { flex: 1; overflow: hidden; cursor: grab; user-select: none; }
  #viewport.dragging { cursor: grabbing; }
  #message { padding: 24px; color: var(--muted); }
  svg { width: 100%; height: 100%; display: block; }
  text { fill: var(--vscode-foreground, #333); dominant-baseline: central; }
  .wire { fill: none; stroke: var(--muted); stroke-width: 1.5; opacity: 0.7; }
  .wire.lit { stroke: var(--accent); stroke-width: 2.5; opacity: 1; }
  .box > rect { fill: var(--box); stroke: var(--border); rx: 6; }
  .box.source > rect { rx: 15; }
  .box.missing > rect { stroke: var(--missing); stroke-dasharray: 5 3; }
  .question { cursor: pointer; }
  .question rect { fill: var(--box); stroke: var(--border); rx: 6; }
  .question:hover rect { stroke: var(--accent); }
  .question .mark { fill: none; stroke: var(--muted); stroke-width: 1.4; stroke-linecap: round; }
  .question.open .mark, .question.open .kind { stroke: none; fill: var(--pending); }
  .question.open .mark { fill: none; stroke: var(--pending); }
  .question .label { font-size: 0.92em; }
  .box.lit > rect { stroke: var(--accent); stroke-width: 2; }
  .grip { fill: transparent; cursor: crosshair; }
  .connectable:hover .port { fill: var(--accent); }
  .wire.drawing { stroke: var(--accent); stroke-width: 2; stroke-dasharray: 4 3; opacity: 1; pointer-events: none; }
  .connecting .box.accepts > rect { stroke: var(--accent); stroke-dasharray: 4 3; }
  .connecting .box.accepts.over > rect { stroke-dasharray: none; stroke-width: 2.5; }
  .box.unchecked > rect { stroke: var(--pending); stroke-dasharray: 5 3; }
  .box.unchecked .kind { fill: var(--pending); }
  .box .label { font-weight: 600; cursor: pointer; }
  .box.source .label, .row .label { font-weight: normal; }
  .box .label:hover, .row:hover .label { text-decoration: underline; }
  .kind, .summary { fill: var(--muted); font-size: 0.85em; }
  .system { fill: var(--accent); font-size: 0.85em; }
  .toggle { fill: var(--muted); cursor: pointer; }
  .divider { stroke: var(--border); }
  .row { cursor: pointer; }
  .row .port { fill: var(--muted); }
  .row.lit .port { fill: var(--accent); }
  .row.missing .port { fill: var(--vscode-editor-background, #fff); stroke: var(--missing); stroke-width: 1.5; }
  .row.missing text, .box.missing .label, .summary.missing { fill: var(--missing); }
  .row.typed-numbers text { fill: var(--muted); font-style: italic; }
  .box.copy .row:not(.missing) .port { display: none; }
  .wire.sync { stroke: var(--accent); stroke-dasharray: 2 4; stroke-width: 2; }
  .wire.store { stroke-dasharray: 6 4; }
  .wire.pending { stroke: var(--pending); }
  path.hit { fill: none; stroke: transparent; stroke-width: 14; }
  .wire-label { fill: var(--muted); font-size: 0.85em; paint-order: stroke; stroke: var(--vscode-editor-background, #fff); stroke-width: 4; }
  .wire-label.pending { fill: var(--pending); }
  .frame rect { fill: none; stroke: var(--border); stroke-width: 1.5; rx: 10; }
  .frame.project > text, .frame .title { font-weight: 600; }
  .frame.project > text { fill: var(--muted); }
  .frame.environment rect { stroke-dasharray: 3 3; stroke-width: 1; rx: 8; }
  .frame.environment > text { font-size: 0.85em; }
  .frame.environment.remote rect { stroke: var(--pending); }
  .frame.environment.lit rect { stroke: var(--accent); stroke-dasharray: none; stroke-width: 2; }
  .frame.copy rect { stroke: var(--accent); }
  .frame.copy .title { fill: var(--accent); }
  .frame.link { cursor: pointer; }
  .frame.link rect { stroke: var(--accent); stroke-dasharray: 5 4; fill: transparent; }
  .frame.link .title { fill: var(--accent); }
  .frame.link:hover rect { fill: var(--box); }
  body.vscode-dark, body.vscode-high-contrast { --overleaf: #4cae4f; }
  .frame.overleaf rect { stroke: var(--overleaf); }
  .frame.overleaf .title { fill: var(--overleaf); }
  .frame.storage rect { fill: var(--box); }
  .frame.storage:hover rect { stroke: var(--accent); }
  .frame .link { cursor: pointer; }
  .frame .link:hover { text-decoration: underline; }
  .frame .kind.link { fill: var(--vscode-textLink-foreground, #0969da); }
  .row.lit .label { fill: var(--accent); }
  #tooltip { position: fixed; z-index: 2; max-width: 420px; padding: 6px 9px; border: 1px solid var(--border); border-radius: 4px; background: var(--vscode-editorHoverWidget-background, #fff); color: var(--vscode-editorHoverWidget-foreground, #333); box-shadow: 0 2px 8px rgba(0, 0, 0, 0.2); pointer-events: none; line-height: 1.5; }
  #tooltip .strong { font-weight: 600; }
  #tooltip code { display: block; font-family: var(--vscode-editor-font-family, monospace); font-size: 0.9em; }
  .icon { fill: none; stroke: var(--muted); stroke-width: 1.3; stroke-linecap: round; stroke-linejoin: round; cursor: pointer; }
  .icon rect.hit { stroke: none; fill: transparent; }
  .icon.figure { stroke: var(--vscode-charts-green, #1a7f37); }
  .icon.table { stroke: var(--vscode-charts-purple, #8250df); }
  .icon.value { stroke: var(--vscode-charts-orange, #bc4c00); }
  .icon.dataset { stroke: var(--vscode-charts-blue, #0969da); }
  .box > .icon { stroke: var(--vscode-foreground, #333); }
  .row.missing .icon, .box.missing .icon { stroke: var(--missing); }
  .icon:hover { stroke: var(--accent); }
</style>
</head>
<body>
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
<script nonce="${nonce}">
(function () {
  const BOX_WIDTH = ${BOX_WIDTH}, HEADER = ${HEADER_HEIGHT}, ROW = ${ROW_HEIGHT}, SOURCE = ${SOURCE_HEIGHT}, FRAME_TITLE = ${FRAME_TITLE_HEIGHT}, ENV_TITLE = ${ENVIRONMENT_TITLE_HEIGHT};
  const NS = "http://www.w3.org/2000/svg";
  // One 16-pixel line drawing per kind of component and part
  const ICONS = {
    script: "M6 5L3 8l3 3M10 5l3 3-3 3",
    notebook: "M5 2h7a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H5zM5 2v12M3 5h2M3 8h2M3 11h2",
    document: "M4 2h5l3 3v9H4zM9 2v3h3M6 8.5h4M6 11h4",
    publication: "M4 2h5l3 3v9H4zM9 2v3h3M6 8.5h4M6 11h4",
    presentation: "M2 3h12v8H2zM8 11v3M5.5 14h5",
    export: "M8 2v8M5 7l3 3 3-3M3 13h10",
    "manual-step": "M8 7.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5zM3 14c0-3 2.2-4.5 5-4.5s5 1.5 5 4.5",
    command: "M3 4l4 4-4 4M8.5 12H13",
    figure: "M2 3h12v10H2zM3 11.5l3.5-4 2.5 3 2-2 2 2.5M10.5 6.2a.6.6 0 1 0 0-.1",
    table: "M2 3h12v10H2zM2 6.5h12M2 9.75h12M6.5 3v10",
    value: "M6 3L5 13M11 3l-1 10M3 6.5h10.5M2.5 10H13",
    "typed-number": "M6 3L5 13M11 3l-1 10M3 6.5h10.5M2.5 10H13",
    dataset: "M3 4.5c0-1.1 2.2-2 5-2s5 .9 5 2-2.2 2-5 2-5-.9-5-2zM3 4.5v7c0 1.1 2.2 2 5 2s5-.9 5-2v-7M3 8c0 1.1 2.2 2 5 2s5-.9 5-2",
    file: "M4 2h5l3 3v9H4zM9 2v3h3",
  };
  const SYSTEMS = { github: "GitHub", git: "Git remote", "calkit-hub": "Calkit Hub", dvc: "DVC remote", overleaf: "Overleaf", powerpoint: "PowerPoint", "google-slides": "Google Slides", "google-drawings": "Google Drawings", "google-docs": "Google Docs", "google-sheets": "Google Sheets", inkscape: "Inkscape", gimp: "GIMP", word: "Word" };
  const vscode = typeof acquireVsCodeApi === "function" ? acquireVsCodeApi() : { postMessage: function () {} };
  const viewport = document.getElementById("viewport");
  const tooltip = document.getElementById("tooltip");
  const svg = document.getElementById("svg");
  const canvas = document.getElementById("canvas");
  const status = document.getElementById("status");
  const message = document.getElementById("message");
  let layout = null, scale = 1, tx = 0, ty = 0, fitted = false, nextMissing = 0;
  function el(name, attrs, parent, text) {
    const node = document.createElementNS(NS, name);
    for (const key in attrs || {}) { node.setAttribute(key, attrs[key]); }
    if (text !== undefined) { node.textContent = text; }
    if (parent) { parent.appendChild(node); }
    return node;
  }
  // Shorten a label to fit, keeping its start
  function shorten(text, max) {
    return text.length > max ? text.slice(0, max - 1) + "\\u2026" : text;
  }
  // Draw a kind's icon with its top left corner at a point, which selects
  // what it stands for when clicked
  function drawIcon(kind, x, y, parent, onClick, title) {
    const g = el("g", { class: "icon " + kind, transform: "translate(" + x + "," + y + ")" }, parent);
    el("rect", { class: "hit", x: -2, y: -2, width: 20, height: 20 }, g);
    el("path", { d: ICONS[kind] || ICONS.file }, g);
    el("title", {}, g, title);
    g.addEventListener("click", function (event) { event.stopPropagation(); onClick(); });
    return g;
  }
  function post(type, id) { vscode.postMessage({ type: type, id: id }); }
  function apply() { canvas.setAttribute("transform", "translate(" + tx + "," + ty + ") scale(" + scale + ")"); }
  function fitView() {
    if (!layout || !layout.width) { return; }
    const w = viewport.clientWidth, h = viewport.clientHeight;
    scale = Math.min(1, w / layout.width, h / layout.height);
    tx = Math.max(0, (w - layout.width * scale) / 2);
    ty = Math.max(0, (h - layout.height * scale) / 2);
    apply();
  }
  function center(x, y) {
    tx = viewport.clientWidth / 2 - x * scale;
    ty = viewport.clientHeight / 2 - y * scale;
    apply();
  }
  // Light up the wires at something, and whatever is at their other ends
  function light(id, on) {
    canvas.querySelectorAll(".wire").forEach(function (wire) {
      const ends = [wire.dataset.source, wire.dataset.target];
      if (ends.indexOf(id) < 0) { return; }
      wire.classList.toggle("lit", on);
      ends.forEach(function (end) {
        const row = canvas.querySelector('.row[data-id="' + CSS.escape(end) + '"]');
        if (row) { row.classList.toggle("lit", on); }
      });
    });
  }
  // Light up the outputs kept in some storage, or the environments whose
  // images a registry holds
  function lightStored(frame, on) {
    canvas.querySelectorAll(".row").forEach(function (row) {
      if ((frame.storages || []).indexOf(row.dataset.storage) >= 0) { row.classList.toggle("lit", on); }
    });
    canvas.querySelectorAll(".frame.environment").forEach(function (env) {
      if ((frame.environments || []).indexOf(env.dataset.id.split("@")[0]) >= 0) { env.classList.toggle("lit", on); }
    });
  }
  // Show lines of text beside the pointer while it's over something
  function showTip(node, lines) {
    node.addEventListener("mousemove", function (event) {
      tooltip.textContent = "";
      lines.forEach(function (line) {
        const div = document.createElement(line.code ? "code" : "div");
        div.textContent = line.text;
        if (line.strong) { div.className = "strong"; }
        tooltip.appendChild(div);
      });
      tooltip.hidden = false;
      const rect = viewport.getBoundingClientRect();
      tooltip.style.left = Math.min(event.clientX + 14, rect.right - tooltip.offsetWidth - 8) + "px";
      tooltip.style.top = Math.min(event.clientY + 14, rect.bottom - tooltip.offsetHeight - 8) + "px";
    });
    node.addEventListener("mouseleave", function () { tooltip.hidden = true; });
  }
  // Let a connection be drawn from a port to a document, which shows what
  // the port stands for there
  let drawing = null;
  function makeConnectable(port, owner, id, x, y) {
    owner.classList.add("connectable");
    // Easier to grab than the dot
    const grip = el("circle", { class: "grip", cx: x, cy: y, r: 9 }, owner);
    el("title", {}, grip, "Drag to document to show there");
    grip.addEventListener("mousedown", function (event) {
      event.stopPropagation();
      event.preventDefault();
      drawing = { id: id, x: x, y: y, path: el("path", { class: "wire drawing" }, canvas) };
      canvas.classList.add("connecting");
    });
  }
  function getAcceptingBox(event) {
    const over = document.elementFromPoint(event.clientX, event.clientY);
    return over && over.closest ? over.closest(".box.accepts") : null;
  }
  function hover(node, id) {
    node.addEventListener("mouseenter", function () { light(id, true); });
    node.addEventListener("mouseleave", function () { light(id, false); });
  }
  function draw() {
    canvas.textContent = "";
    const empty = layout.boxes.length === 0;
    svg.toggleAttribute("hidden", empty);
    message.textContent = empty ? "No pipeline stages yet" : "";
    status.textContent = empty ? "" : layout.nMissing > 0 ? layout.nMissing + " missing origin" : "All origins defined";
    status.classList.toggle("missing", layout.nMissing > 0);
    const frameById = {};
    layout.frames.forEach(function (frame) { frameById[frame.id] = frame; });
    // What a place outside the project holds, and the commands that send
    // things there
    function describe(frame) {
      const name = SYSTEMS[frame.kind] || frame.label || frame.kind;
      const lines = [{ text: name + (frame.label && frame.label !== name ? ": " + frame.label : ""), strong: true }];
      if (frame.holds) { lines.push({ text: frame.holds }); }
      (frame.files || []).forEach(function (file) { lines.push({ text: "To push: " + file }); });
      (frame.commands || []).forEach(function (command, i) {
        if (i === 0) { lines.push({ text: "Sent by" }); }
        lines.push({ text: command, code: true });
      });
      return lines;
    }
    // The project, with the environments its components run in
    layout.frames.forEach(function (frame) {
      if (frame.role !== "project" && frame.role !== "environment") { return; }
      const g = el("g", { class: "frame " + frame.role + (frame.remote ? " remote" : "") }, canvas);
      g.dataset.id = frame.id;
      el("rect", { x: frame.x, y: frame.y, width: frame.width, height: frame.height }, g);
      if (frame.role === "project") {
        el("text", { x: frame.x + 14, y: frame.y + FRAME_TITLE / 2 + 2 }, g, "Local Calkit project");
        return;
      }
      const title = el("text", { x: frame.x + 10, y: frame.y + ENV_TITLE / 2 + 1 }, g, shorten(frame.label, 22));
      el("title", {}, title, "Environment " + frame.label);
      el("text", { class: "kind", x: frame.x + frame.width - 10, y: frame.y + ENV_TITLE / 2 + 1, "text-anchor": "end" }, g, frame.kind + (frame.remote ? " \u00B7 remote" : ""));
    });
    layout.wires.forEach(function (wire) {
      const bend = Math.max(40, (wire.x2 - wire.x1) / 2);
      const d = "M" + wire.x1 + "," + wire.y1 + " C" + (wire.x1 + bend) + "," + wire.y1 + " " + (wire.x2 - bend) + "," + wire.y2 + " " + wire.x2 + "," + wire.y2;
      const path = el("path", { class: "wire" + (wire.sync ? " sync" : "") + (wire.store ? " store" : "") + (wire.pending ? " pending" : ""), d: d }, canvas);
      path.dataset.source = wire.source;
      path.dataset.target = wire.target;
      if (!wire.sync && !wire.store) { return; }
      // Wide enough to point at, and saying what the sync has left to do
      const target = frameById[wire.store ? wire.target : wire.target.split("|")[0]];
      const hit = el("path", { class: "hit", d: d }, canvas);
      if (target) { showTip(hit, describe(target)); }
      if (wire.label) {
        const label = el("text", { class: "wire-label" + (wire.pending ? " pending" : ""), x: (wire.x1 + wire.x2) / 2, y: (wire.y1 + wire.y2) / 2 - 9, "text-anchor": "middle" }, canvas, wire.label);
        if (target) { showTip(label, describe(target)); }
      }
    });
    // Where a document with no copy on Overleaf yet can be linked to one
    layout.frames.forEach(function (frame) {
      if (frame.role !== "link") { return; }
      const g = el("g", { class: "frame link " + frame.kind }, canvas);
      el("rect", { x: frame.x, y: frame.y, width: frame.width, height: frame.height }, g);
      el("text", { class: "title", x: frame.x + 14, y: frame.y + 15 }, g, "+ Link to Overleaf");
      el("text", { class: "kind", x: frame.x + 14, y: frame.y + 32 }, g, shorten(frame.label || "", 36));
      showTip(g, [{ text: "Push " + frame.label + " and what it shows to new or existing Overleaf project", strong: true }, { text: "Sent by" }, { text: "calkit overleaf link <folder> --new", code: true }]);
      g.addEventListener("click", function () { post("link", frame.id.slice(5)); });
    });
    // What's outside the project: systems holding copies, and storage
    layout.frames.forEach(function (frame) {
      if (frame.role !== "copy" && frame.role !== "storage") { return; }
      const name = SYSTEMS[frame.kind] || frame.label || frame.kind;
      const g = el("g", { class: "frame " + frame.role + " " + frame.kind }, canvas);
      g.dataset.id = frame.id;
      el("rect", { x: frame.x, y: frame.y, width: frame.width, height: frame.height }, g);
      const titleY = frame.role === "storage" ? frame.y + 15 : frame.y + FRAME_TITLE / 2 + 2;
      const title = el("text", { class: "title" + (frame.url ? " link" : ""), x: frame.x + 14, y: titleY }, g, name + (frame.url ? " \u2197" : ""));
      if (frame.url) { title.addEventListener("click", function () { post("openSystem", frame.id); }); }
      showTip(frame.role === "storage" ? g : title, describe(frame));
      if (frame.role !== "storage") { return; }
      // Named for the project there, which opens it, or else what it holds
      const sub = el("text", { class: "kind" + (frame.url && frame.label ? " link" : ""), x: frame.x + 14, y: frame.y + 32 }, g, shorten(frame.label || frame.holds || "", 36));
      if (frame.url && frame.label) { sub.addEventListener("click", function () { post("openSystem", frame.id); }); }
      // Light up what's kept there
      g.addEventListener("mouseenter", function () { lightStored(frame, true); });
      g.addEventListener("mouseleave", function () { lightStored(frame, false); });
    });
    // What the project is for, each lighting up its evidence
    layout.questions.forEach(function (q) {
      const state = q.answered ? "answered" : "open";
      const g = el("g", { class: "question " + state }, canvas);
      el("rect", { x: q.x, y: q.y, width: q.width, height: q.height }, g);
      el("path", { class: "mark", transform: "translate(" + (q.x + 8) + "," + (q.y + 6) + ")", d: "M5.5 6a2.5 2.5 0 1 1 3.6 2.2c-.7.4-1.1.9-1.1 1.6M8 12.2v.1" }, g);
      q.lines.forEach(function (line, i) { el("text", { class: "label", x: q.x + 28, y: q.y + 14 + i * 15 }, g, line); });
      el("text", { class: "kind", x: q.x + 28, y: q.y + q.height - 11 }, g, state + " \u00B7 " + (q.nEvidence ? q.nEvidence + " evidence" : "no evidence"));
      showTip(g, [{ text: q.question, strong: true }].concat(q.hypothesis ? [{ text: "Hypothesis: " + q.hypothesis }] : [], q.answer ? [{ text: "Answer: " + q.answer }] : []));
      const show = function (on) {
        q.evidence.forEach(function (id) {
          const node = canvas.querySelector('.row[data-id="' + CSS.escape(id) + '"], .box[data-id="' + CSS.escape(id) + '"]');
          if (node) { node.classList.toggle("lit", on); }
          light(id, on);
        });
      };
      g.addEventListener("mouseenter", function () { show(true); });
      g.addEventListener("mouseleave", function () { show(false); });
      g.addEventListener("click", function () { post("question", q.id); });
    });
    layout.boxes.forEach(function (box) {
      const isSource = box.role === "source";
      // A copy opens in the system holding it, and folds with its original
      const inFrame = box.frame !== undefined;
      const name = inFrame ? SYSTEMS[box.frame.split(":")[0]] || box.frame : "";
      const pick = function (id) { return function () { inFrame ? post("openSystem", box.frame) : post("select", id); }; };
      const verb = function (row) { return inFrame ? "Open in " + name + ": " : row && row.missing ? "Define origin of " : "Open "; };
      const g = el("g", { class: "box " + box.role + (isSource && box.nMissing ? " missing" : "") + (box.unchecked ? " unchecked" : "") }, canvas);
      g.dataset.id = box.id;
      el("rect", { x: box.x, y: box.y, width: box.width, height: box.height }, g);
      const headerY = box.y + (isSource ? SOURCE : HEADER) / 2;
      const system = box.system ? SYSTEMS[box.system] || box.system : "";
      const tag = isSource ? (box.nMissing ? "missing origin" : box.unchecked ? "unchecked" : box.origin || "") : system;
      if (isSource && box.originDescription) {
        showTip(g, [{ text: "Imported from " + box.originDescription, strong: true }].concat(box.unchecked ? [{ text: "Can't be checked without URL, DOI, or project path" }] : []));
      }
      drawIcon(box.kind, box.x + (isSource ? 10 : 22), headerY - 8, g, pick(box.id), verb() + box.kind.replace("-", " ") + " " + box.label);
      const label = el("text", { class: "label", x: box.x + (isSource ? 32 : 44), y: headerY }, g, shorten(box.label, tag ? (isSource ? 15 : 17) : 24));
      el("title", {}, label, box.label);
      label.addEventListener("click", pick(box.id));
      el("text", { class: system && !isSource ? "system" : "kind", x: box.x + box.width - 10, y: headerY, "text-anchor": "end" }, g, tag);
      hover(g, box.id);
      if (box.accepts) { g.classList.add("accepts"); }
      if (isSource) {
        // What isn't made here can be shown in a document too
        const port = el("circle", { class: "port", cx: box.x + box.width, cy: headerY, r: 4 }, g);
        makeConnectable(port, g, box.id, box.x + box.width, headerY);
        return;
      }
      const toggle = el("text", { class: "toggle", x: box.x + 10, y: headerY }, g, box.collapsed ? "\\u25B8" : "\\u25BE");
      toggle.addEventListener("click", function () { post("toggle", inFrame ? box.id.slice(box.frame.length + 1) : box.id); });
      if (box.collapsed) {
        const parts = [box.summary];
        if (box.nMissing) { parts.push(box.nMissing + " missing origin"); }
        el("text", { class: "summary" + (box.nMissing ? " missing" : ""), x: box.x + 26, y: box.y + HEADER + 6 }, g, parts.filter(Boolean).join(" \\u00B7 "));
        return;
      }
      if (box.rows.length) { el("line", { class: "divider", x1: box.x, x2: box.x + box.width, y1: box.y + HEADER, y2: box.y + HEADER }, g); }
      box.rows.forEach(function (row) {
        const out = row.role === "output";
        const r = el("g", { class: "row " + row.role + (row.missing ? " missing" : "") }, g);
        r.dataset.id = row.id;
        if (row.storage && !inFrame) { r.dataset.storage = row.storage; }
        const y = row.y + ROW / 2;
        // Wide enough to click anywhere on the line
        el("rect", { x: box.x, y: row.y, width: box.width, height: ROW, fill: "transparent", stroke: "none" }, r);
        if (row.role !== "typed-numbers") {
          const port = el("circle", { class: "port", cx: out ? box.x + box.width : box.x, cy: y, r: 4 }, r);
          if (out && !inFrame) { makeConnectable(port, r, row.id, box.x + box.width, y); }
        }
        const what = row.kind.replace("-", " ") + " " + row.label;
        drawIcon(row.kind, out ? box.x + box.width - 28 : box.x + 12, y - 8, r, pick(row.id), row.role === "typed-numbers" ? "List typed numbers" : verb(row) + what);
        const text = el("text", { class: "label", x: out ? box.x + box.width - 34 : box.x + 34, y: y, "text-anchor": out ? "end" : "start" }, r, shorten(row.label, row.missing ? 16 : 26));
        el("title", {}, text, row.label);
        if (row.missing) { el("text", { class: "kind", x: box.x + box.width - 10, y: y, "text-anchor": "end" }, r, "missing origin"); }
        r.addEventListener("click", pick(row.id));
        hover(r, row.id);
      });
    });
    if (!fitted) { fitted = true; fitView(); }
  }
  window.addEventListener("message", function (event) {
    const msg = event.data || {};
    if (msg.type === "layout") { layout = msg.layout; draw(); }
    if (msg.type === "error") { svg.setAttribute("hidden", ""); status.textContent = ""; message.textContent = msg.message; }
  });
  document.getElementById("expand-all").addEventListener("click", function () { post("expandAll"); });
  document.getElementById("collapse-all").addEventListener("click", function () { post("collapseAll"); });
  document.getElementById("refresh").addEventListener("click", function () { post("refresh"); });
  document.getElementById("add").addEventListener("click", function () { post("add"); });
  document.getElementById("fit").addEventListener("click", fitView);
  // Step through what's missing an origin
  status.addEventListener("click", function () {
    const missing = canvas.querySelectorAll(".row.missing, .box.missing");
    if (!missing.length) { return; }
    const box = missing[nextMissing++ % missing.length].getBBox();
    center(box.x + box.width / 2, box.y + box.height / 2);
  });
  viewport.addEventListener("wheel", function (event) {
    event.preventDefault();
    const rect = viewport.getBoundingClientRect();
    const x = event.clientX - rect.left, y = event.clientY - rect.top;
    const next = Math.min(3, Math.max(0.15, scale * (event.deltaY < 0 ? 1.1 : 1 / 1.1)));
    tx = x - (x - tx) * (next / scale);
    ty = y - (y - ty) * (next / scale);
    scale = next;
    apply();
  }, { passive: false });
  let drag = null;
  viewport.addEventListener("mousedown", function (event) {
    drag = { x: event.clientX - tx, y: event.clientY - ty };
    viewport.classList.add("dragging");
  });
  window.addEventListener("mousemove", function (event) {
    if (drawing) {
      const rect = viewport.getBoundingClientRect();
      const x = (event.clientX - rect.left - tx) / scale, y = (event.clientY - rect.top - ty) / scale;
      const bend = Math.max(40, Math.abs(x - drawing.x) / 2);
      drawing.path.setAttribute("d", "M" + drawing.x + "," + drawing.y + " C" + (drawing.x + bend) + "," + drawing.y + " " + (x - bend) + "," + y + " " + x + "," + y);
      canvas.querySelectorAll(".box.over").forEach(function (box) { box.classList.remove("over"); });
      const target = getAcceptingBox(event);
      if (target) { target.classList.add("over"); }
      return;
    }
    if (!drag) { return; }
    tx = event.clientX - drag.x;
    ty = event.clientY - drag.y;
    apply();
  });
  window.addEventListener("mouseup", function (event) {
    if (drawing) {
      const target = getAcceptingBox(event);
      drawing.path.remove();
      canvas.classList.remove("connecting");
      canvas.querySelectorAll(".box.over").forEach(function (box) { box.classList.remove("over"); });
      if (target) { vscode.postMessage({ type: "connect", id: drawing.id, target: target.dataset.id }); }
      drawing = null;
    }
    drag = null;
    viewport.classList.remove("dragging");
  });
})();
</script>
</body>
</html>`;
}
