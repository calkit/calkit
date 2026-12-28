/**
 * The script behind a figure or value, edited beside it over Overleaf:
 * each pause in typing runs a draft on this machine and shows what it
 * makes, and saving runs the pipeline and syncs, so the paper catches up.
 * A notebook's cells are shown beside it to read instead, with the one
 * saving it marked, or on their own, at a cell, before anything's saved.
 */
import "./script-editor.css";
import { redo, redoDepth, undo, undoDepth } from "@codemirror/commands";
import { python } from "@codemirror/lang-python";
import { StreamLanguage } from "@codemirror/language";
import { julia } from "@codemirror/legacy-modes/mode/julia";
import { octave } from "@codemirror/legacy-modes/mode/octave";
import { r } from "@codemirror/legacy-modes/mode/r";
import { shell } from "@codemirror/legacy-modes/mode/shell";
import { Compartment, EditorState, type Extension } from "@codemirror/state";
import { oneDark } from "@codemirror/theme-one-dark";
import { keymap } from "@codemirror/view";
import { EditorView, basicSetup, minimalSetup } from "codemirror";
import * as pdfjsLib from "pdfjs-dist/legacy/build/pdf.mjs";
import workerUrl from "pdfjs-dist/legacy/build/pdf.worker.min.mjs?url";
import { askLocal } from "../../core/local";
import { type Provenance } from "../../core/types";

pdfjsLib.GlobalWorkerOptions.workerSrc = workerUrl;

interface Draft {
  script_path: string;
  language: string;
  outputs: string[];
  text: string;
  /** Started before, and neither saved nor discarded. */
  resumed: boolean;
}

/** A notebook's cells, as Calkit on this machine reads them. */
interface NotebookCode {
  notebook_path: string;
  /** What to highlight it as, if that's known. */
  language: string | null;
  cells: {
    kind: string;
    source: string;
    /** Values, by variable, and files the stage saves after it. */
    saves: string[];
  }[];
  /** The cell saving what's shown, if one's declared to. */
  cell_index: number | null;
}

interface FileChunk {
  size: number;
  /** Base64. */
  data: string;
}

/** What the page is opened on, from the content script that opens it. */
export interface ScriptEditorParams {
  /** As "owner/name". */
  project: string;
  stage: string;
  /** The figure, or the results file a value's in. */
  path: string;
  /** The value, in its results file. */
  key?: string;
  /** Set to read the notebook the stage runs, rather than edit a script. */
  notebook?: "1";
  /** The notebook's cell to mark, by ID, when it saves nothing yet. */
  cell?: string;
}

/** What the page tells the content script that opened it. */
export type FromScriptEditor = {
  calkit: "script-editor";
  type: "saved" | "discarded";
};

// Long enough for a slow stage, as the host allows
const RUN_TIMEOUT_MS = 11 * 60 * 1000;
// How long typing pauses before the draft runs
const PAUSE_MS = 800;

// The most of a table's rows shown, which is plenty to check it by
const MAX_TABLE_ROWS = 200;
const params = new URLSearchParams(window.location.search);
const parentOrigin = params.get("parent") ?? "";
if (!/^https:\/\/(www\.)?overleaf\.com$/.test(parentOrigin)) {
  throw new Error(`Not shown on a page it works with: ${parentOrigin}`);
}
const project = params.get("project") ?? "";
const stage = params.get("stage") ?? "";
const path = params.get("path") ?? "";
const key = params.get("key");
// New, so what it makes isn't there until it runs
const runAtOnce = params.get("run") === "1";
const notebook = params.get("notebook") === "1";
const cell = params.get("cell");
const shown = document.getElementById("shown") as HTMLElement;
const log = document.getElementById("log") as HTMLElement;
const status = document.getElementById("status") as HTMLElement;
const save = document.getElementById("save") as HTMLButtonElement;
const discard = document.getElementById("discard") as HTMLButtonElement;
const stop = document.getElementById("stop") as HTMLButtonElement;
const undoButton = document.getElementById("undo") as HTMLButtonElement;
const redoButton = document.getElementById("redo") as HTMLButtonElement;
// Colors that read on the page's background, light or dark, as it changes
const dark = window.matchMedia("(prefers-color-scheme: dark)");
const theme = new Compartment();
const languages: Record<string, () => Extension> = {
  python: () => python(),
  r: () => StreamLanguage.define(r),
  julia: () => StreamLanguage.define(julia),
  octave: () => StreamLanguage.define(octave),
  shell: () => StreamLanguage.define(shell),
};
let view: EditorView | null = null;
// The text last sent to run, the latest run, which stops any before it,
// and how many have been sent, so an older one's answer is ignored
let sentText: string | null = null;
let running: Promise<void> | null = null;
let n_runs = 0;
let pause: ReturnType<typeof setTimeout> | undefined;
let objectUrl: string | null = null;
// Saving or discarding, after which nothing's run or offered
let closing = false;

function setStatus(text: string, error = false): void {
  status.textContent = text;
  status.classList.toggle("error", error);
}

function tell(type: FromScriptEditor["type"]): void {
  window.parent.postMessage(
    { calkit: "script-editor", type } satisfies FromScriptEditor,
    parentOrigin,
  );
}

/** A file in the project, read a part at a time. */
async function readFile(filePath: string): Promise<Uint8Array> {
  const parts: Uint8Array[] = [];
  let offset = 0;
  let size = Infinity;
  while (offset < size) {
    const chunk = await askLocal<FileChunk>({
      type: "project.fileChunk",
      project,
      path: filePath,
      offset,
    });
    size = chunk.size;
    const bytes = Uint8Array.from(atob(chunk.data), (c) => c.charCodeAt(0));
    if (!bytes.length) {
      break;
    }
    parts.push(bytes);
    offset += bytes.length;
  }
  const all = new Uint8Array(offset);
  let at = 0;
  for (const part of parts) {
    all.set(part, at);
    at += part.length;
  }
  return all;
}

/** Show the figure or value as the project has it now. */
async function showResult(): Promise<void> {
  if (key !== null) {
    const provenance = await askLocal<Provenance>({
      type: "project.provenance",
      project,
      path,
      key,
    });
    const value = provenance.value;
    shown.replaceChildren(
      Object.assign(document.createElement("div"), {
        className: provenance.value_error ? "dim" : "value",
        textContent:
          provenance.value_error ??
          (typeof value === "object" ? JSON.stringify(value) : String(value)),
      }),
    );
    return;
  }
  const data = await readFile(path);
  // A table's first rows, as \\cktable lays it out
  if (/\.(csv|tsv)$/i.test(path)) {
    const delimiter = /\.tsv$/i.test(path) ? "\t" : ",";
    const rows = new TextDecoder()
      .decode(data)
      .split(/\r?\n/)
      .filter((row) => row.trim())
      .slice(0, MAX_TABLE_ROWS + 1)
      .map((row) =>
        row.split(delimiter).map((cell) => cell.trim().replace(/^"|"$/g, "")),
      );
    const table = document.createElement("table");
    for (const [i, row] of rows.entries()) {
      const tr = table.insertRow();
      for (const cell of row) {
        tr.append(
          Object.assign(document.createElement(i ? "td" : "th"), {
            textContent: cell,
          }),
        );
      }
    }
    shown.replaceChildren(table);
    return;
  }
  if (/\.pdf$/i.test(path)) {
    const doc = await pdfjsLib.getDocument({ data }).promise;
    const page = await doc.getPage(1);
    const box = shown.getBoundingClientRect();
    const unscaled = page.getViewport({ scale: 1 });
    const scale =
      Math.min(box.width / unscaled.width, box.height / unscaled.height, 3) *
      window.devicePixelRatio;
    const viewport = page.getViewport({ scale });
    const canvas = document.createElement("canvas");
    canvas.width = viewport.width;
    canvas.height = viewport.height;
    await page.render({ canvas, viewport }).promise;
    shown.replaceChildren(canvas);
    void doc.loadingTask.destroy();
    return;
  }
  const type = /\.svg$/i.test(path) ? "image/svg+xml" : "";
  const url = URL.createObjectURL(new Blob([data as BlobPart], { type }));
  const image = document.createElement("img");
  image.alt = path;
  image.src = url;
  shown.replaceChildren(image);
  if (objectUrl) {
    URL.revokeObjectURL(objectUrl);
  }
  objectUrl = url;
}

/**
 * Run the draft as it is now, which stops one still running, since only
 * the latest edit's result is wanted.
 */
function runDraft(): Promise<void> {
  const text = view?.state.doc.toString() ?? "";
  if (text === sentText) {
    return running ?? Promise.resolve();
  }
  sentText = text;
  const n = ++n_runs;
  setStatus("Running");
  shown.classList.add("stale");
  stop.hidden = false;
  running = (async () => {
    try {
      const ran = await askLocal<{
        ok: boolean;
        log: string;
        cancelled?: boolean;
      }>({ type: "draft.run", project, stage, text }, RUN_TIMEOUT_MS);
      if (n !== n_runs) {
        return;
      }
      discard.disabled = closing;
      if (ran.cancelled) {
        setStatus("Stopped");
        return;
      }
      log.hidden = ran.ok;
      log.textContent = ran.ok ? "" : ran.log || "Failed";
      if (ran.ok) {
        await showResult();
        setStatus("Unsaved changes");
      } else {
        setStatus("Failed", true);
      }
    } catch (e) {
      if (n === n_runs) {
        setStatus(e instanceof Error ? e.message : String(e), true);
      }
    } finally {
      if (n === n_runs) {
        shown.classList.remove("stale");
        stop.hidden = true;
      }
    }
  })();
  return running;
}

/** Stop the draft running, leaving the script as written. */
async function stopDraft(): Promise<void> {
  clearTimeout(pause);
  try {
    await askLocal({ type: "draft.cancel", project, stage });
  } catch (e) {
    setStatus(e instanceof Error ? e.message : String(e), true);
  }
  await running;
}

async function saveDraft(): Promise<void> {
  clearTimeout(pause);
  closing = true;
  save.disabled = true;
  discard.disabled = true;
  undoButton.disabled = true;
  redoButton.disabled = true;
  // The pipeline runs the script as it's saved, so the last edit's written
  await runDraft();
  try {
    await askLocal({ type: "draft.end", project, stage });
    tell("saved");
  } catch (e) {
    setStatus(e instanceof Error ? e.message : String(e), true);
    closing = false;
    save.disabled = false;
    discard.disabled = false;
  }
}

async function discardDraft(): Promise<void> {
  clearTimeout(pause);
  closing = true;
  save.disabled = true;
  discard.disabled = true;
  undoButton.disabled = true;
  redoButton.disabled = true;
  await stopDraft();
  try {
    await askLocal({ type: "draft.discard", project, stage });
    tell("discarded");
  } catch (e) {
    setStatus(e instanceof Error ? e.message : String(e), true);
    closing = false;
    save.disabled = false;
    discard.disabled = false;
  }
}

async function start(): Promise<void> {
  // A notebook's code cells, each highlighted, and its Markdown cells as
  // plain text, with the cell saving what's shown marked and scrolled to
  const showCells = (code: NotebookCode): void => {
    document.title = code.notebook_path;
    const cells = document.getElementById("editor") as HTMLElement;
    cells.classList.add("cells");
    const views: EditorView[] = [];
    let marked: HTMLElement | null = null;
    for (const [i, cell] of code.cells.entries()) {
      // A raw cell is neither, and an empty one has nothing to read
      if (!["code", "markdown"].includes(cell.kind) || !cell.source.trim()) {
        continue;
      }
      const box = document.createElement("div");
      box.className = `cell ${cell.kind}`;
      cells.append(box);
      if (cell.kind === "markdown") {
        box.textContent = cell.source;
        continue;
      }
      box.append(
        Object.assign(document.createElement("div"), {
          className: "cell-name",
          textContent:
            `Cell ${i + 1}` +
            (cell.saves.length ? `, saves ${cell.saves.join(", ")}` : ""),
        }),
      );
      if (i === code.cell_index) {
        box.classList.add("marked");
        marked = box;
      }
      views.push(
        new EditorView({
          doc: cell.source,
          parent: box,
          extensions: [
            minimalSetup,
            theme.of(dark.matches ? oneDark : []),
            languages[code.language ?? ""]?.() ?? [],
            EditorState.readOnly.of(true),
            EditorView.editable.of(false),
          ],
        }),
      );
    }
    dark.addEventListener("change", () => {
      for (const cellView of views) {
        cellView.dispatch({
          effects: theme.reconfigure(dark.matches ? oneDark : []),
        });
      }
    });
    // Once the cells above it have been measured, so it stays in view
    requestAnimationFrame(() => marked?.scrollIntoView({ block: "center" }));
    setStatus("Read-only");
  };
  setStatus("Opening");
  if (notebook) {
    try {
      showCells(
        await askLocal<NotebookCode>({
          type: "project.notebookCode",
          project,
          stage,
          ...(path ? { path } : {}),
          ...(key === null ? {} : { key }),
          ...(cell === null ? {} : { cell_id: cell }),
        }),
      );
    } catch (e) {
      setStatus(e instanceof Error ? e.message : String(e), true);
      return;
    }
    // Nothing's made from it yet, so the code has the page to itself
    if (!path) {
      document.getElementById("main")?.classList.add("code-only");
      return;
    }
  } else {
    let draft: Draft;
    try {
      draft = await askLocal<Draft>({ type: "draft.open", project, stage });
    } catch (e) {
      setStatus(e instanceof Error ? e.message : String(e), true);
      return;
    }
    document.title = draft.script_path;
    sentText = runAtOnce ? null : draft.text;
    view = new EditorView({
      doc: draft.text,
      parent: document.getElementById("editor") as HTMLElement,
      extensions: [
        basicSetup,
        theme.of(dark.matches ? oneDark : []),
        languages[draft.language]?.() ?? [],
        keymap.of([
          {
            key: "Mod-s",
            preventDefault: true,
            run: () => {
              void saveDraft();
              return true;
            },
          },
          {
            key: "Mod-Enter",
            run: () => {
              clearTimeout(pause);
              void runDraft();
              return true;
            },
          },
        ]),
        EditorView.updateListener.of((update) => {
          undoButton.disabled = closing || !undoDepth(update.state);
          redoButton.disabled = closing || !redoDepth(update.state);
          if (update.docChanged) {
            clearTimeout(pause);
            pause = setTimeout(() => void runDraft(), PAUSE_MS);
          }
        }),
      ],
    });
    dark.addEventListener(
      "change",
      () =>
        view?.dispatch({
          effects: theme.reconfigure(dark.matches ? oneDark : []),
        }),
    );
    view.focus();
    save.disabled = false;
    discard.disabled = !draft.resumed;
    setStatus(draft.resumed ? "Unsaved changes" : "");
    if (runAtOnce) {
      await runDraft();
      return;
    }
  }
  try {
    await showResult();
  } catch (e) {
    shown.replaceChildren(
      Object.assign(document.createElement("div"), {
        className: "dim",
        textContent: e instanceof Error ? e.message : String(e),
      }),
    );
  }
}

save.disabled = true;
discard.disabled = true;
// A notebook's only read, so there's nothing to undo, save, or discard
for (const button of [undoButton, redoButton, discard, save]) {
  button.hidden = notebook;
}
save.addEventListener("click", () => void saveDraft());
discard.addEventListener("click", () => void discardDraft());
stop.addEventListener("click", () => void stopDraft());
// Each undo or redo reruns the script after the pause, as typing does
for (const [button, command] of [
  [undoButton, undo],
  [redoButton, redo],
] as const) {
  button.addEventListener("click", () => {
    if (view) {
      command(view);
      view.focus();
    }
  });
}
void start();
