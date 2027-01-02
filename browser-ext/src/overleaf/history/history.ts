/**
 * The versions of a figure, table, or value a document shows, over
 * Overleaf: each is shown as it was, with what restoring it would put
 * back, which the content script that opened the page then runs and syncs.
 */
import "../script-editor/script-editor.css";
import "./history.css";
import { type FileChunk, readFileParts, showFile } from "../../core/file-view";
import { askLocal } from "../../core/local";

/** A commit at which it changed. */
interface Version {
  git_rev: string;
  date: string;
  author: string;
  message: string;
  /** What a value was then. */
  value?: unknown;
}

/** What restoring it to a version would do. */
interface RestorePlan {
  stage: string | null;
  /** Why there's nothing to restore, if so. */
  reason: string | null;
  /** What it was made from that's changed since, which is put back. */
  paths: string[];
  /** Those with unsaved changes, which it won't overwrite. */
  unsaved: string[];
  /** Those neither Git nor DVC keeps. */
  not_restorable: string[];
  command_changed: boolean;
}

/** What the page is opened on, from the content script that opens it. */
export interface HistoryParams {
  /** As "owner/name". */
  project: string;
  /** The figure or table, or the results file a value's in. */
  path: string;
  /** The value, in its results file. */
  key?: string;
  /** Whether it can only be looked at, e.g., without write access. */
  readonly?: boolean;
}

/** What the page tells the content script that opened it. */
export type FromHistory = {
  calkit: "history";
  type: "restore";
  git_rev: string;
};

/** What the content script tells the page. */
export type ToHistory = { calkit: "history"; type: "failed"; error: string };

// What can be shown as it was, as Calkit on this machine reads it
const SHOWN_RE = /\.(png|jpe?g|gif|svg|webp|pdf|csv|tsv)$/i;
const params = new URLSearchParams(window.location.search);
const parentOrigin = params.get("parent") ?? "";
if (!/^https:\/\/(www\.)?overleaf\.com$/.test(parentOrigin)) {
  throw new Error(`Not shown on a page it works with: ${parentOrigin}`);
}
const project = params.get("project") ?? "";
const path = params.get("path") ?? "";
const key = params.get("key");
const readonly = params.get("readonly") === "1";
const list = document.getElementById("versions") as HTMLElement;
const shown = document.getElementById("shown") as HTMLElement;
const plan = document.getElementById("plan") as HTMLElement;
const status = document.getElementById("status") as HTMLElement;
const restore = document.getElementById("restore") as HTMLButtonElement;
// The version shown, and how many have been, so an older one's answer is
// ignored
let selected: Version | null = null;
let n_selected = 0;

function setStatus(text: string, error = false): void {
  status.textContent = text;
  status.classList.toggle("error", error);
}

function make(tag: string, className: string, text: string): HTMLElement {
  return Object.assign(document.createElement(tag), {
    className,
    textContent: text,
  });
}

function getValueText(value: unknown): string {
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}

/** Show a version as it was, and what restoring it would put back. */
async function select(version: Version, row: HTMLElement): Promise<void> {
  const n = ++n_selected;
  selected = version;
  for (const other of list.children) {
    other.classList.toggle("selected", other === row);
  }
  restore.disabled = true;
  plan.replaceChildren();
  setStatus("");
  const showing = (async () => {
    if (key !== null) {
      shown.replaceChildren(make("div", "value", getValueText(version.value)));
      return;
    }
    if (!SHOWN_RE.test(path)) {
      shown.replaceChildren(make("div", "dim", "No preview"));
      return;
    }
    shown.classList.add("stale");
    try {
      const data = await readFileParts((offset) =>
        askLocal<FileChunk>({
          type: "project.versionChunk",
          project,
          path,
          rev: version.git_rev,
          offset,
        }),
      );
      if (n === n_selected) {
        await showFile(shown, path, data);
      }
    } catch (e) {
      if (n === n_selected) {
        shown.replaceChildren(
          make("div", "dim", e instanceof Error ? e.message : String(e)),
        );
      }
    } finally {
      if (n === n_selected) {
        shown.classList.remove("stale");
      }
    }
  })();
  try {
    const found = await askLocal<RestorePlan>({
      type: "project.version",
      project,
      path,
      key,
      rev: version.git_rev,
    });
    if (n !== n_selected) {
      return;
    }
    if (found.reason) {
      plan.append(make("div", "dim", found.reason));
    } else {
      const restores = make("div", "", "Restores ");
      for (const [i, source] of found.paths.entries()) {
        restores.append(i ? ", " : "", make("code", "", source));
      }
      plan.append(restores);
      if (found.command_changed) {
        plan.append(
          make(
            "div",
            "dim",
            `Stage ${found.stage} has changed since, and runs as it is now`,
          ),
        );
      }
      if (found.not_restorable.length) {
        plan.append(
          make(
            "div",
            "dim",
            `Left as is, since no version's kept: ${found.not_restorable.join(
              ", ",
            )}`,
          ),
        );
      }
      if (found.unsaved.length) {
        plan.append(
          make(
            "div",
            "error",
            `Unsaved changes: ${found.unsaved.join(", ")}. Save or discard ` +
              "them first",
          ),
        );
      }
      restore.disabled = readonly || found.unsaved.length > 0;
    }
  } catch (e) {
    if (n === n_selected) {
      plan.append(
        make("div", "error", e instanceof Error ? e.message : String(e)),
      );
    }
  }
  await showing;
}

async function start(): Promise<void> {
  list.replaceChildren(make("div", "dim", "Loading"));
  let versions: Version[];
  try {
    versions = await askLocal<Version[]>({
      type: "project.versions",
      project,
      path,
      key,
    });
  } catch (e) {
    list.replaceChildren(
      make("div", "dim", e instanceof Error ? e.message : String(e)),
    );
    return;
  }
  if (!versions.length) {
    list.replaceChildren(make("div", "dim", "No saved versions"));
    return;
  }
  list.replaceChildren();
  for (const [i, version] of versions.entries()) {
    const row = document.createElement("button");
    const when = new Date(version.date).toLocaleString(undefined, {
      dateStyle: "medium",
      timeStyle: "short",
    });
    const head = make("div", "head", "");
    head.append(make("span", "when", i ? when : `${when} (latest)`));
    if (key !== null) {
      head.append(make("span", "value", getValueText(version.value)));
    }
    row.append(
      head,
      make("div", "what", version.message),
      make("div", "who", version.author),
    );
    row.title = `${version.message}\n${version.git_rev.slice(0, 7)}`;
    row.addEventListener("click", () => void select(version, row));
    list.append(row);
  }
  void select(versions[0], list.firstElementChild as HTMLElement);
}

if (readonly) {
  restore.title = "You need write access to this project to restore it";
}
restore.addEventListener("click", () => {
  if (!selected) {
    return;
  }
  restore.disabled = true;
  setStatus("Restoring");
  window.parent.postMessage(
    {
      calkit: "history",
      type: "restore",
      git_rev: selected.git_rev,
    } satisfies FromHistory,
    parentOrigin,
  );
});
window.addEventListener("message", (event: MessageEvent<ToHistory>) => {
  if (
    event.source !== window.parent ||
    event.origin !== parentOrigin ||
    event.data?.calkit !== "history" ||
    event.data.type !== "failed"
  ) {
    return;
  }
  setStatus(event.data.error, true);
  restore.disabled = false;
});
void start();
