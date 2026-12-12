/**
 * Shows what a document's calkit.sty commands show in Overleaf's visual
 * editor, in place of them, as Overleaf does for its own commands: a
 * figure, a table, or a value.
 *
 * What's shown is what the PDF built on Overleaf shows: the copies Calkit
 * put in `_calkit/` beside the document there, which a sync brings up to
 * date, rather than what the project has now.
 */
import { type Citation, getShownValue } from "../core/latex";
import {
  type ShownData,
  getFigureCssWidth,
  getPlainTex,
  getShownData,
  getShownTable,
  getValueName,
} from "../core/shown";
import { el } from "../core/ui";
import { toEditor } from "./citations";
import { currentProjectId, getOverleafDoc, getOverleafTree } from "./index";

// Formats a browser shows in an image, unlike, e.g., a PDF
const IMAGE_RE = /\.(png|jpe?g|gif|webp)$/i;
// How long Overleaf's file tree is taken as current, so the commands in a
// document, drawn together, are filled from one reading of it
const TREE_MS = 2000;
// How long its `_calkit/values.tex` is, unless something says it changed,
// so putting the cursor in a command and out again doesn't read it again
const VALUES_MS = 30 * 1000;

type Tree = NonNullable<Awaited<ReturnType<typeof getOverleafTree>>>;

// What was last read from Overleaf, and when
let lastTree: { at: number; tree: Promise<Tree | null> } | null = null;
let lastValues: {
  at: number;
  docId: string;
  read: Promise<{ sha: string; data: ShownData }>;
} | null = null;
// What that came to, to tell if it has changed
let lastSignature: string | null = null;

/**
 * Read what the open document's commands show from Overleaf: each file
 * Calkit put in `_calkit/`, by its path in the project, with its hash, and
 * what `_calkit/values.tex` holds.
 */
async function getSource(
  projectId: string,
): Promise<{ files: Map<string, string>; data: ShownData } | null> {
  if (!lastTree || Date.now() - lastTree.at >= TREE_MS) {
    lastTree = { at: Date.now(), tree: getOverleafTree() };
  }
  const tree = await lastTree.tree;
  if (!tree) {
    return null;
  }
  // Beside the document TeX builds, which may be above the open one,
  // e.g., a chapter's
  const open = tree.docs.find((doc) => doc.id === tree.openDocId)?.path;
  const parts = (open ?? "").split("/").slice(0, -1);
  const paths = [...tree.docs, ...tree.files].map((entry) => entry.path);
  let dir = "_calkit/";
  for (let n = parts.length; n >= 0; n--) {
    const candidate = [...parts.slice(0, n), "_calkit", ""].join("/");
    if (paths.some((path) => path.startsWith(candidate))) {
      dir = candidate;
      break;
    }
  }
  const values = tree.docs.find((doc) => doc.path === `${dir}values.tex`);
  if (
    values &&
    (lastValues?.docId !== values.id || Date.now() - lastValues.at >= VALUES_MS)
  ) {
    lastValues = {
      at: Date.now(),
      docId: values.id,
      read: getOverleafDoc(projectId, values, false)
        .then((doc) => ({ sha: doc.sha, data: getShownData(doc.text) }))
        .catch(() => ({ sha: "", data: getShownData("") })),
    };
  }
  const read =
    values && lastValues
      ? await lastValues.read
      : { sha: "", data: getShownData("") };
  const files = new Map(
    tree.files
      .filter((file) => file.path.startsWith(dir))
      .map((file) => [file.path.slice(dir.length), file.hash]),
  );
  lastSignature = JSON.stringify([dir, read.sha, [...files]]);
  return { files, data: read.data };
}

/**
 * Fill the element the editor put in place of a command with what the
 * command shows, leaving it as it is, with the command in it, if that
 * can't be found, e.g., before the first sync, or shown, e.g., a PDF.
 */
export async function fillShown(id: string, citation: Citation): Promise<void> {
  const projectId = currentProjectId;
  if (!projectId) {
    return;
  }
  const found = await getSource(projectId);
  // Made as the editor draws, so it may not be on the page quite yet
  let host = document.getElementById(id);
  for (let i = 0; i < 20 && !host; i++) {
    await new Promise((resolve) => requestAnimationFrame(resolve));
    host = document.getElementById(id);
  }
  if (!host || !found) {
    return;
  }
  const path = citation.path.trim();
  let content: HTMLElement | string | null = null;
  if (citation.kind === "figure") {
    const hash = found.files.get(path);
    if (hash && /^[0-9a-f]{40}$/.test(hash) && IMAGE_RE.test(path)) {
      // Sized and styled as Overleaf does a figure it shows itself
      content = el("img", {
        class: "ol-cm-graphics",
        attrs: { src: `/project/${projectId}/blob/${hash}`, alt: path },
        style: { width: getFigureCssWidth(citation.options) },
      });
    }
  } else if (citation.kind === "value") {
    const value = found.data.values.get(getValueName(path, citation.key ?? ""));
    if (value) {
      content =
        value.kind === "n"
          ? getShownValue(Number(value.text), citation.options)
          : getPlainTex(value.text);
    }
  } else if (citation.kind === "table") {
    const table = found.data.tables.get(path);
    if (table) {
      const shown = getShownTable(table, citation.options);
      const align = { l: "left", c: "center", r: "right" } as Record<
        string,
        string
      >;
      const row = (cells: string[], tag: "th" | "td") =>
        el(
          "tr",
          {},
          cells.map((text, i) =>
            el(tag, { text, style: { textAlign: align[shown.align[i]] } }),
          ),
        );
      content = el("table", {}, [
        ...(shown.headings
          ? [el("thead", {}, [row(shown.headings, "th")])]
          : []),
        el(
          "tbody",
          {},
          shown.rows.map((cells) => row(cells, "td")),
        ),
      ]);
    }
  }
  // Nothing to show would leave nothing to click on to edit the command
  if (!content) {
    return;
  }
  host.replaceChildren(content);
  host.classList.add("calkit-shown-filled");
}

/**
 * Show what the commands show again if it has changed, e.g., with a sync,
 * reading it afresh to tell.
 */
export async function refreshShown(): Promise<void> {
  const projectId = currentProjectId;
  const signature = lastSignature;
  lastTree = null;
  lastValues = null;
  if (
    projectId &&
    (await getSource(projectId)) &&
    lastSignature !== signature
  ) {
    toEditor({ type: "redraw" });
  }
}
