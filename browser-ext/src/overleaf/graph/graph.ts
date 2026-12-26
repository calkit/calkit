/**
 * The graph of what a paper on Overleaf shows and everything upstream of
 * it in its project on this machine, drawn as VS Code's connections view
 * draws it, in a modal over Overleaf.
 */
import "./host";
import "../../../../vscode-ext/media/connections.js";
import "../../../../vscode-ext/media/connections.css";
import "./graph.css";
import {
  type ConnectionGraph,
  getLayout,
  getUpstreamGraph,
} from "../../../../vscode-ext/src/connections/core";
import { askLocal } from "../../core/local";
import { setViewHandler } from "./host";

const params = new URLSearchParams(window.location.search);
const project = params.get("project") ?? "";
// The Overleaf project the paper's in, to find it among the project's
const overleafId = params.get("overleaf") ?? "";
const scopeButton = document.getElementById("scope") as HTMLButtonElement;
const status = document.getElementById("status") as HTMLElement;
let graph: ConnectionGraph = { nodes: [], edges: [] };
let paperIds: string[] = [];
let wholeProject = false;
const collapsed = new Set<string>();

/** Show a message to the shared view, as VS Code posts them. */
function tellView(message: unknown): void {
  window.dispatchEvent(new MessageEvent("message", { data: message }));
}

/** Lay out the paper's part of the graph, or all of it, and draw it. */
function draw(): void {
  const shown =
    wholeProject || !paperIds.length
      ? graph
      : getUpstreamGraph(graph, paperIds);
  const layout = getLayout(shown, collapsed);
  // Nothing here connects a figure into a document by dragging, yet
  for (const box of layout.boxes) {
    box.accepts = false;
  }
  scopeButton.hidden = !paperIds.length;
  scopeButton.textContent = wholeProject ? "Paper only" : "Whole project";
  tellView({ type: "layout", layout });
}

/** Read the project's graph on this machine, then draw it. */
async function load(): Promise<void> {
  try {
    graph = await askLocal<ConnectionGraph>(
      { type: "project.connections", project },
      60_000,
    );
  } catch (e) {
    tellView({
      type: "error",
      message: e instanceof Error ? e.message : String(e),
    });
    return;
  }
  // The documents this Overleaf project holds copies of
  paperIds =
    graph.systems
      ?.filter(
        (s) =>
          s.kind === "overleaf" &&
          overleafId &&
          s.url?.replace(/\/+$/, "").endsWith(`/project/${overleafId}`),
      )
      .flatMap((s) => s.components ?? []) ?? [];
  draw();
}

/** Open a file in the project on this machine, saying why if it can't. */
/**
 * Open a file in the project on this machine, in the app it's edited in,
 * e.g., slides in PowerPoint, if it has one, or else the editor, saying why
 * if it can't.
 */
async function openLocally(path: string, inApp = false): Promise<void> {
  try {
    if (inApp) {
      try {
        await askLocal({ type: "project.openInApp", project, path });
        return;
      } catch (e) {
        // Calkit here from before it could, which opens it in the editor
        if (!(e instanceof Error && /unknown request type/i.test(e.message))) {
          throw e;
        }
      }
    }
    await askLocal({ type: "project.open", project, path });
  } catch (e) {
    status.textContent = e instanceof Error ? e.message : String(e);
  }
}

setViewHandler((msg) => {
  const components = graph.nodes.filter((n) => n.role === "component");
  if (msg.type === "refresh") {
    void load();
  } else if (msg.type === "expandAll") {
    collapsed.clear();
    draw();
  } else if (msg.type === "collapseAll") {
    components.forEach((n) => collapsed.add(n.id));
    draw();
  } else if (msg.type === "toggle" && msg.id) {
    if (!collapsed.delete(msg.id)) {
      collapsed.add(msg.id);
    }
    draw();
  } else if (msg.type === "question") {
    void openLocally("calkit.yaml");
  } else if (msg.type === "openSystem") {
    const url = graph.systems?.find((s) => s.id === msg.id)?.url;
    // Only web pages, since the address comes from the project
    if (url && /^https?:\/\//i.test(url)) {
      window.open(url, "_blank", "noopener");
    }
  } else if (msg.type === "select" && msg.id) {
    // A document's typed numbers are listed under its own id
    const node = graph.nodes.find(
      (n) => n.id === msg.id?.replace(/:typed-numbers$/, ""),
    );
    const path =
      node?.path ??
      (node?.role === "output" || node?.role === "source"
        ? node.id
        : undefined);
    if (path) {
      // A component made in another app, e.g., slides exported to a figure
      void openLocally(path, node?.role === "component" && !!node.system);
    }
  }
});
scopeButton.addEventListener("click", () => {
  wholeProject = !wholeProject;
  draw();
});
void load();
