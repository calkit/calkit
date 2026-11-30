/**
 * The connections view: a webview drawing a project's components, what each
 * shows and makes, and the connections between them, with what's missing an
 * origin marked.
 */
import * as vscode from "vscode";
import {
  BOX_WIDTH,
  HEADER_HEIGHT,
  ROW_HEIGHT,
  SOURCE_HEIGHT,
  getLayout,
} from "./core";
import type { ConnectionGraph, ConnectionNode } from "./core";

type ViewMessage = {
  type?: "toggle" | "expandAll" | "collapseAll" | "refresh" | "select";
  id?: string;
};

// Open the view. The caller supplies how to read the graph and what
// selecting a node does, so this module stays free of extension-global state.
export function openConnectionsView(
  context: vscode.ExtensionContext,
  nonce: string,
  loadGraph: () => Promise<ConnectionGraph>,
  onSelect: (node: ConnectionNode, graph: ConnectionGraph) => void,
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
  panel.webview.html = buildConnectionsHtml(nonce);
  panel.webview.onDidReceiveMessage(
    (msg: ViewMessage) => {
      const components = graph.nodes.filter((n) => n.role === "component");
      if (msg?.type === "refresh") {
        void load();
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
  body { display: flex; flex-direction: column; --missing: var(--vscode-errorForeground, #d1242f); --muted: var(--vscode-descriptionForeground, #6e7781); --border: var(--vscode-panel-border, #c8ccd0); --box: var(--vscode-editorWidget-background, #f6f8fa); --accent: var(--vscode-focusBorder, #0969da); }
  #toolbar { display: flex; align-items: center; gap: 8px; padding: 8px 12px; border-bottom: 1px solid var(--border); flex-shrink: 0; }
  #status { flex: 1; color: var(--muted); }
  #status.missing { color: var(--missing); cursor: pointer; }
  button { background: var(--vscode-button-secondaryBackground, #eaeef2); color: var(--vscode-button-secondaryForeground, #24292f); border: none; padding: 3px 8px; cursor: pointer; border-radius: 2px; font: inherit; }
  button:hover { background: var(--vscode-button-secondaryHoverBackground, #d0d7de); }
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
</style>
</head>
<body>
<div id="toolbar">
  <span id="status">Loading</span>
  <button id="expand-all">Expand all</button>
  <button id="collapse-all">Collapse all</button>
  <button id="fit">Fit</button>
  <button id="refresh">Refresh</button>
</div>
<div id="viewport"><div id="message"></div><svg id="svg" hidden><g id="canvas"></g></svg></div>
<script nonce="${nonce}">
(function () {
  const BOX_WIDTH = ${BOX_WIDTH}, HEADER = ${HEADER_HEIGHT}, ROW = ${ROW_HEIGHT}, SOURCE = ${SOURCE_HEIGHT};
  const NS = "http://www.w3.org/2000/svg";
  const SYSTEMS = { overleaf: "Overleaf", powerpoint: "PowerPoint", "google-slides": "Google Slides", inkscape: "Inkscape", gimp: "GIMP", word: "Word" };
  const vscode = typeof acquireVsCodeApi === "function" ? acquireVsCodeApi() : { postMessage: function () {} };
  const viewport = document.getElementById("viewport");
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
  // Shorten a label to fit, keeping its end, which says more in a path
  function fit(text, max) {
    return text.length > max ? text.slice(0, max - 1) + "\\u2026" : text;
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
    layout.wires.forEach(function (wire) {
      const bend = Math.max(40, (wire.x2 - wire.x1) / 2);
      const path = el("path", {
        class: "wire",
        d: "M" + wire.x1 + "," + wire.y1 + " C" + (wire.x1 + bend) + "," + wire.y1 + " " + (wire.x2 - bend) + "," + wire.y2 + " " + wire.x2 + "," + wire.y2,
      }, canvas);
      path.dataset.source = wire.source;
      path.dataset.target = wire.target;
    });
    layout.boxes.forEach(function (box) {
      const isSource = box.role === "source";
      const g = el("g", { class: "box " + box.role + (isSource && box.nMissing ? " missing" : "") }, canvas);
      g.dataset.id = box.id;
      el("rect", { x: box.x, y: box.y, width: box.width, height: box.height }, g);
      const headerY = box.y + (isSource ? SOURCE : HEADER) / 2;
      const system = box.system ? SYSTEMS[box.system] || box.system : "";
      const tag = isSource ? (box.nMissing ? "missing origin" : box.origin || box.kind) : system || box.kind;
      const label = el("text", { class: "label", x: box.x + (isSource ? 14 : 26), y: headerY }, g, fit(box.label, isSource ? 18 : 20));
      el("title", {}, label, box.label);
      label.addEventListener("click", function () { post("select", box.id); });
      el("text", { class: system && !isSource ? "system" : "kind", x: box.x + box.width - 10, y: headerY, "text-anchor": "end" }, g, tag);
      hover(g, box.id);
      if (isSource) { return; }
      const toggle = el("text", { class: "toggle", x: box.x + 10, y: headerY }, g, box.collapsed ? "\\u25B8" : "\\u25BE");
      toggle.addEventListener("click", function () { post("toggle", box.id); });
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
        const y = row.y + ROW / 2;
        // Wide enough to click anywhere on the line
        el("rect", { x: box.x, y: row.y, width: box.width, height: ROW, fill: "transparent", stroke: "none" }, r);
        if (row.role !== "typed-numbers") { el("circle", { class: "port", cx: out ? box.x + box.width : box.x, cy: y, r: 4 }, r); }
        const text = el("text", { class: "label", x: out ? box.x + box.width - 12 : box.x + 12, y: y, "text-anchor": out ? "end" : "start"}, r, fit(row.label, 22));
        el("title", {}, text, row.label);
        el("text", { class: "kind", x: out ? box.x + 12 : box.x + box.width - 12, y: y, "text-anchor": out ? "start" : "end" }, r, row.missing ? "missing origin" : row.role === "typed-numbers" ? "" : row.kind);
        r.addEventListener("click", function () { post("select", row.id); });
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
    if (!drag) { return; }
    tx = event.clientX - drag.x;
    ty = event.clientY - drag.y;
    apply();
  });
  window.addEventListener("mouseup", function () { drag = null; viewport.classList.remove("dragging"); });
})();
</script>
</body>
</html>`;
}
