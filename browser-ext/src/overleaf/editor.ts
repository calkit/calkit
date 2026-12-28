/**
 * Marks problems with what an Overleaf document shows from its Calkit
 * project in the editor, the way a linter would.
 *
 * Runs in the page's own world, since only there can it reach the editor,
 * through the hook Overleaf offers browser extensions for adding CodeMirror
 * extensions. Only the extension's world can reach the hub, so the two
 * talk with window messages: this side says what the document cites and
 * where, and the other says what's wrong and fills the hover tooltips.
 *
 * In Overleaf's visual editor, it also shows what the calkit.sty commands
 * show, in place of them, as Overleaf does for its own, e.g., a figure
 * rather than its \\ckfigure, which the other side fills in too, and puts
 * a button on each figure and table to edit it in the project.
 */
import calkitLogo from "../../public/icons/calkit.svg?raw";
import {
  type Citation,
  type ReleaseCitation,
  type TypedNumber,
  citationsIn,
  releaseCitationsIn,
  typedNumbersInDocument,
} from "../core/latex";
import { type EditContext, isEditCurrent } from "../core/review";

/**
 * A command showing project content or citing one of its releases, or a
 * number or table typed in that looks like a result, and where it is in
 * the document.
 */
export type EditorItem = {
  from: number;
  to: number;
  /** 1-based, as Overleaf numbers lines. */
  line: number;
  column: number;
} & (
  | {
      citation: Citation;
      typed?: undefined;
      table?: undefined;
      release?: undefined;
    }
  | {
      typed: TypedNumber;
      citation?: undefined;
      table?: undefined;
      release?: undefined;
    }
  | {
      release: ReleaseCitation;
      citation?: undefined;
      typed?: undefined;
      table?: undefined;
    }
  | {
      /** The table's numbers, and where its \\begin command ends, which
       * is all that's marked, though hovering anywhere in it shows why. */
      table: {
        numbers: TypedNumber[];
        markTo: number;
        /** The 1-based line it ends on. */
        endLine: number;
        /** Its float's label, e.g., `rates` for `tab:rates`. */
        label?: string;
      };
      citation?: undefined;
      typed?: undefined;
      release?: undefined;
    }
);

export type FromEditor =
  | {
      calkit: "editor";
      type: "citations";
      version: number;
      items: EditorItem[];
    }
  | { calkit: "editor"; type: "replacedItem"; id: string; error?: string }
  // An element put in place of a command, to fill with what it shows
  | { calkit: "editor"; type: "show"; id: string; citation: Citation }
  // A figure's or table's edit button clicked, to open its card beside it
  | { calkit: "editor"; type: "card"; id: string; citation: Citation }
  | {
      calkit: "editor";
      type: "tooltip";
      id: string;
      version: number;
      index: number;
    }
  // The open document's text, or whether lines were replaced in it
  | { calkit: "editor"; type: "text"; reqId: number; text: string | null }
  | { calkit: "editor"; type: "replaced"; reqId: number; error: string | null }
  // Overleaf's file tree: its documents' IDs and its other files' Git
  // hashes, by path, or null if it can't be found
  | {
      calkit: "editor";
      type: "tree";
      reqId: number;
      tree: {
        docs: { path: string; id: string }[];
        files: { path: string; hash: string }[];
        /** The document open in the editor, if one is. */
        openDocId: string | null;
      } | null;
    };

export type ToEditor =
  | {
      calkit: "lint";
      type: "problems";
      version: number;
      items: { index: number; severity: "error" | "warning" | "link" }[];
    }
  | { calkit: "lint"; type: "goto"; line: number; column: number }
  // Text selected, e.g., to comment on it, by line (from 1) and column
  | {
      calkit: "lint";
      type: "select";
      from: { line: number; column: number };
      to: { line: number; column: number };
    }
  // From a script put in after the extension reloaded, which missed the
  // last scan
  | { calkit: "lint"; type: "rescan" }
  // What commands show may have changed, e.g., with a sync
  | { calkit: "lint"; type: "redraw" }
  | { calkit: "lint"; type: "read"; reqId: number }
  | { calkit: "lint"; type: "tree"; reqId: number }
  // Lines from `line` (from 1) replaced, if they and those either side are
  // still as expected
  | ({
      calkit: "lint";
      type: "replace";
      reqId: number;
      line: number;
      insert: string[];
    } & EditContext)
  | {
      calkit: "lint";
      type: "replaceItem";
      /** Echoed in the reply. */
      id: string;
      version: number;
      index: number;
      text: string;
      /** Add \\usepackage{calkit} to the preamble if it isn't there. */
      usePackage: boolean;
      /** Add the text to the end of the item's line instead, e.g., a
       * comment saying its numbers aren't results. */
      endOfLine?: boolean;
      /** Other typed numbers reading the same, to replace along with it. */
      others?: number[];
      /** Added to the end of the item's line with the swap, e.g., to say
       * what a number was before it was linked. */
      comment?: string;
    };

// CodeMirror comes from Overleaf's bundle at runtime, so it's untyped here
type View = any;

let version = 0;
let citations: EditorItem[] = [];
let tooltips = 0;
// Whether the extension has checked the document, which it only does for
// one linked to a Calkit project, so a tooltip would have something in it
let checked = false;
// The items the extension last marked, by index
let marked = new Set<number>();
// How bad what's wrong with each of them is
let severities = new Map<number, string>();
// How many elements have been put in place of commands, for their IDs
let shownCount = 0;
// Goes up when what commands show may have changed, so they're filled again
let shownGeneration = 0;
// The editor last scanned, and how to mark problems in it
let active: {
  view: View;
  mark: (items: ToEditor & { type: "problems" }) => void;
  /** Put what commands show in place of them again. */
  redraw: () => void;
} | null = null;

/** Whether Overleaf's visual editor, rather than its code editor, is on. */
function isVisual(): boolean {
  try {
    const visual = (window as any).overleaf?.unstable?.store?.get(
      "editor.showVisual",
    );
    if (typeof visual === "boolean") {
      return visual;
    }
  } catch {
    // Not there, e.g., in another Overleaf, so its switch says
  }
  return (
    document.querySelector<HTMLInputElement>(
      'input[name="editor"][value="rich-text"]',
    )?.checked ?? false
  );
}

type Without<T> = T extends unknown ? Omit<T, "calkit"> : never;

function post(message: Without<FromEditor>): void {
  window.postMessage({ calkit: "editor", ...message }, window.location.origin);
}

/**
 * The label of the float a table ends in, within the few lines before the
 * float does, without its prefix, e.g., `rates` for `tab:rates`.
 */
function getTableLabel(lines: string[], end: number): string | undefined {
  for (const line of lines.slice(end, end + 8)) {
    const label = /\\label\s*\{(?:[a-z]+:)?([^}]+)\}/.exec(line);
    if (label) {
      return label[1].trim();
    }
    if (/\\end\s*\{table/.test(line)) {
      return undefined;
    }
  }
  return undefined;
}

function scan(view: View): void {
  const doc = view.state.doc;
  const items: EditorItem[] = [];
  const lines: string[] = [];
  for (let n = 1; n <= doc.lines; n++) {
    lines.push(doc.line(n).text);
  }
  const typed = typedNumbersInDocument(lines);
  for (const table of typed.tables) {
    const from = doc.line(table.start.line + 1).from + table.start.column;
    items.push({
      from,
      to: doc.line(table.end.line + 1).from + table.end.column,
      line: table.start.line + 1,
      column: table.start.column,
      table: {
        numbers: table.numbers,
        markTo: from + `\\begin{${table.env}}`.length,
        endLine: table.end.line + 1,
        label: getTableLabel(lines, table.end.line),
      },
    });
  }
  for (const { line: i, match } of typed.numbers) {
    const line = doc.line(i + 1);
    items.push({
      from: line.from + match.start,
      to: line.from + match.end,
      line: i + 1,
      column: match.start,
      typed: match.number,
    });
  }
  for (let n = 1; n <= doc.lines; n++) {
    const line = doc.line(n);
    if (!line.text.includes("\\")) {
      continue;
    }
    for (const match of citationsIn(line.text)) {
      items.push({
        from: line.from + match.start,
        to: line.from + match.end,
        line: n,
        column: match.start,
        citation: match.citation,
      });
    }
    for (const match of releaseCitationsIn(line.text)) {
      items.push({
        from: line.from + match.start,
        to: line.from + match.end,
        line: n,
        column: match.start,
        release: match.release,
      });
    }
  }
  version++;
  citations = items.sort((a, b) => a.from - b.from);
  post({ type: "citations", version, items });
  const editor = active;
  if (editor && editor.view === view) {
    editor.redraw();
  }
}

window.addEventListener("UNSTABLE_editor:extensions", (event) => {
  const { CodeMirror, extensions } = (event as CustomEvent).detail;
  const {
    Decoration,
    EditorView,
    StateEffect,
    StateField,
    ViewPlugin,
    WidgetType,
    hoverTooltip,
  } = CodeMirror;
  const setProblems = StateEffect.define();
  const problems = StateField.define({
    create: () => Decoration.none,
    update(value: any, tr: any) {
      let next = value.map(tr.changes);
      for (const effect of tr.effects) {
        if (effect.is(setProblems)) {
          next = effect.value;
        }
      }
      return next;
    },
    provide: (field: any) => EditorView.decorations.from(field),
  });
  const redrawn = StateEffect.define();
  const scanner = ViewPlugin.define((view: View) => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const mark = (message: ToEditor & { type: "problems" }) => {
      if (message.version !== version) {
        return;
      }
      marked = new Set(message.items.map(({ index }) => index));
      severities = new Map(
        message.items.map(({ index, severity }) => [index, severity]),
      );
      const length = view.state.doc.length;
      const ranges = message.items.flatMap(({ index, severity }) => {
        const item = citations[index];
        return item && item.to <= length
          ? [
              Decoration.mark({
                class: `calkit-problem calkit-problem-${severity}`,
              }).range(item.from, item.table?.markTo ?? item.to),
            ]
          : [];
      });
      view.dispatch({
        effects: [
          setProblems.of(Decoration.set(ranges, true)),
          redrawn.of(null),
        ],
      });
    };
    const redraw = () => view.dispatch({ effects: redrawn.of(null) });
    active = { view, mark, redraw };
    timer = setTimeout(() => scan(view), 500);
    return {
      update(update: any) {
        if (update.docChanged) {
          // Kept where they are until the next scan, so marks and hovers
          // in the meantime land on the right text
          citations = citations.map((item): EditorItem => {
            const from = update.changes.mapPos(item.from);
            const to = update.changes.mapPos(item.to, 1);
            return item.table
              ? {
                  ...item,
                  from,
                  to,
                  table: {
                    ...item.table,
                    markTo: update.changes.mapPos(item.table.markTo, 1),
                  },
                }
              : { ...item, from, to };
          });
          active = { view, mark, redraw };
          clearTimeout(timer);
          timer = setTimeout(() => scan(view), 500);
        }
      },
      destroy() {
        clearTimeout(timer);
        if (active?.view === view) {
          active = null;
        }
      },
    };
  });
  const tooltip = hoverTooltip(
    (_view: View, pos: number) => {
      // The innermost, e.g., a \\ckvalue in a typed table
      let index = -1;
      for (const [i, item] of citations.entries()) {
        const inner =
          index < 0 ||
          item.to - item.from < citations[index].to - citations[index].from;
        if (pos >= item.from && pos <= item.to && inner) {
          index = i;
        }
      }
      if (index < 0 || !checked) {
        return null;
      }
      const item = citations[index];
      // Something typed has nothing to say unless it could be linked
      if ((item.typed || item.table) && !marked.has(index)) {
        return null;
      }
      return {
        pos: item.from,
        end: item.to,
        above: true,
        create() {
          // Filled from the extension's world, which finds it by its id
          const dom = document.createElement("div");
          dom.id = `calkit-tooltip-${++tooltips}`;
          post({ type: "tooltip", id: dom.id, version, index });
          return { dom };
        },
      };
    },
    { hoverTime: 300 },
  );
  const theme = EditorView.baseTheme({
    ".calkit-problem-error": {
      textDecoration: "underline wavy #e5484d",
      textDecorationSkipInk: "none",
      textUnderlineOffset: "3px",
    },
    ".calkit-problem-warning": {
      textDecoration: "underline wavy #d69e2e",
      textDecorationSkipInk: "none",
      textUnderlineOffset: "3px",
    },
    // Something the project has that could be linked, not a problem
    ".calkit-problem-link": {
      textDecoration: "underline dotted #009688",
      textDecorationSkipInk: "none",
      textUnderlineOffset: "3px",
    },
  });
  extensions.push(problems, scanner, tooltip, theme);
  // An Overleaf whose CodeMirror has no widgets to offer shows the commands
  if (!WidgetType) {
    return;
  }
  // A button on a figure or table that opens its card, with what it's made
  // from and ways to edit that in the project, styled as Overleaf's own
  // edit button, whose form only changes how the figure's placed
  const getEditButton = (getCitation: () => Citation | null): HTMLElement => {
    const button = document.createElement("button");
    button.type = "button";
    button.id = `calkit-edit-${++shownCount}`;
    button.className =
      "btn btn-secondary icon-button d-inline-grid calkit-edit";
    button.title = "Edit in Calkit project";
    button.setAttribute("aria-label", button.title);
    button.append(
      new DOMParser().parseFromString(calkitLogo, "image/svg+xml")
        .documentElement,
    );
    // Kept from the editor, which would move the cursor into the command
    button.addEventListener("mousedown", (event) => {
      event.preventDefault();
      event.stopPropagation();
    });
    button.addEventListener("click", (event) => {
      event.preventDefault();
      event.stopPropagation();
      const citation = getCitation();
      if (citation) {
        post({ type: "card", id: button.id, citation });
      }
    });
    return button;
  };
  // What a command shows, in its place: the command itself until the
  // extension's world, which can read the project, fills it in, and if it
  // can't
  class ShownWidget extends WidgetType {
    constructor(
      readonly citation: Citation,
      readonly source: string,
      readonly severity: string,
      readonly generation: number,
      // Whether it's all its line has, so it's given the line's width
      readonly alone: boolean,
    ) {
      super();
    }
    get className(): string {
      return `calkit-shown calkit-shown-${this.citation.kind}${
        this.alone ? " calkit-shown-alone" : ""
      }${this.severity ? ` calkit-problem-${this.severity}` : ""}`;
    }
    // What tells it from another that would be filled differently
    get showsKey(): string {
      return JSON.stringify([
        this.source,
        this.generation,
        this.citation,
        this.alone,
      ]);
    }
    eq(other: ShownWidget): boolean {
      return (
        other.showsKey === this.showsKey && other.severity === this.severity
      );
    }
    toDOM(view: View): HTMLElement {
      const dom = document.createElement("span");
      dom.id = `calkit-shown-${++shownCount}`;
      dom.className = this.className;
      dom.dataset.shows = this.showsKey;
      dom.textContent = this.source;
      // The editor lays out again once it's filled, and a figure loads
      const measure = () => view.requestMeasure();
      new MutationObserver(() => {
        // A figure or table with its line to itself has room for a button
        if (
          this.alone &&
          dom.classList.contains("calkit-shown-filled") &&
          !dom.querySelector(".calkit-edit")
        ) {
          dom.append(getEditButton(() => this.citation));
        }
        measure();
      }).observe(dom, { childList: true });
      dom.addEventListener("load", measure, true);
      post({ type: "show", id: dom.id, citation: this.citation });
      return dom;
    }
    // Kept as it's filled when only how it's marked changes
    updateDOM(dom: HTMLElement): boolean {
      if (dom.dataset.shows !== this.showsKey) {
        return false;
      }
      const filled = dom.classList.contains("calkit-shown-filled");
      dom.className = `${this.className}${
        filled ? " calkit-shown-filled" : ""
      }`;
      return true;
    }
    ignoreEvent(): boolean {
      return false;
    }
  }
  type ShownItem = {
    from: number;
    to: number;
    citation: Citation;
    severity: string;
  };
  // The commands the last scan found, other than what's included plainly,
  // e.g., a figure, which Overleaf shows itself
  const getShownItems = (): ShownItem[] =>
    citations.flatMap(({ from, to, citation }, index) =>
      citation && !citation.included && citation.kind !== "file"
        ? [{ from, to, citation, severity: severities.get(index) ?? "" }]
        : [],
    );
  const getShown = (state: any, items: ShownItem[]) => {
    const ranges = [];
    for (const item of isVisual() ? items : []) {
      // Not one, e.g., in a document just opened, before it's scanned
      if (
        item.to > state.doc.length ||
        !state.sliceDoc(item.from, item.from + 3).startsWith("\\ck")
      ) {
        continue;
      }
      // A figure or table that's all its lines have takes their place,
      // indent included, as one Overleaf shows itself does
      const first = state.doc.lineAt(item.from);
      const last = state.doc.lineAt(item.to);
      const alone =
        item.citation.kind !== "value" &&
        !state.sliceDoc(first.from, item.from).trim() &&
        !state.sliceDoc(item.to, last.to).trim();
      const from = alone ? first.from : item.from;
      const to = alone ? last.to : item.to;
      // The command itself where the cursor is, to edit it, as Overleaf
      // shows its own
      if (
        state.selection.ranges.some(
          (range: any) => range.from <= to && range.to >= from,
        )
      ) {
        continue;
      }
      ranges.push(
        Decoration.replace({
          widget: new ShownWidget(
            item.citation,
            state.sliceDoc(item.from, item.to),
            item.severity,
            shownGeneration,
            alone,
          ),
        }).range(from, to),
      );
    }
    return { items, decorations: Decoration.set(ranges, true) };
  };
  // A field, since what a plugin puts in place of text can't span lines,
  // with its own note of where the commands are, kept with the document
  // through edits until the next scan
  const shown = StateField.define({
    create: (state: any) => getShown(state, getShownItems()),
    update(value: any, tr: any) {
      let items: ShownItem[] = value.items;
      if (tr.docChanged) {
        items = items.map((item) => ({
          ...item,
          from: tr.changes.mapPos(item.from),
          to: tr.changes.mapPos(item.to, 1),
        }));
      }
      if (tr.effects.some((effect: any) => effect.is(redrawn))) {
        items = getShownItems();
      }
      return getShown(tr.state, items);
    },
    provide: (field: any) =>
      EditorView.decorations.from(field, (value: any) => value.decorations),
  });
  const shownTheme = EditorView.baseTheme({
    // From the project, not typed, which a dotted line says could be
    ".calkit-shown-filled.calkit-shown-value": {
      borderBottom: "1px solid rgba(0, 150, 136, 0.6)",
    },
    ".calkit-shown-filled.calkit-shown-figure, .calkit-shown-filled.calkit-shown-table":
      {
        display: "inline-block",
        maxWidth: "100%",
        verticalAlign: "middle",
      },
    ".calkit-shown-filled.calkit-shown-alone": {
      position: "relative",
      width: "100%",
      textAlign: "center",
    },
    // Where and as big as Overleaf's own on a figure it shows, and under
    // that one where there's both
    ".calkit-edit": {
      position: "absolute",
      top: "0",
      right: "6px",
      width: "38px",
      height: "38px",
      padding: "8px",
      borderRadius: "9999px",
    },
    ".ol-cm-graphics-edit-button ~ .calkit-edit": {
      top: "62px",
      right: "18px",
    },
    ".calkit-edit svg": { width: "20px", height: "20px" },
    ".calkit-shown-figure img": {
      display: "block",
      margin: "0 auto",
      maxWidth: "100%",
      height: "auto",
    },
    ".calkit-shown-table table": {
      display: "inline-table",
      borderCollapse: "collapse",
      borderTop: "2px solid currentColor",
      borderBottom: "2px solid currentColor",
      fontSize: "0.9em",
      lineHeight: "1.4",
    },
    ".calkit-shown-table th": {
      borderBottom: "1px solid currentColor",
      fontWeight: "normal",
    },
    ".calkit-shown-table th, .calkit-shown-table td": { padding: "2px 10px" },
    // Underlining doesn't show on a figure or table
    ".calkit-shown-figure.calkit-problem-error img, .calkit-shown-table.calkit-problem-error table":
      { outline: "2px solid #e5484d", outlineOffset: "2px" },
    ".calkit-shown-figure.calkit-problem-warning img, .calkit-shown-table.calkit-problem-warning table":
      { outline: "2px solid #d69e2e", outlineOffset: "2px" },
  });
  // The same button on the figures Overleaf shows itself, i.e., those
  // included plainly, in a document linked to a project
  const editButtons = ViewPlugin.define((view: View) => {
    let frame = 0;
    const getIncluded = (root: Element): Citation | null => {
      let pos: number;
      try {
        pos = view.posAtDOM(root);
      } catch {
        return null;
      }
      const line = view.state.doc.lineAt(pos);
      return (
        citations.find(
          ({ citation, from }) =>
            citation?.included &&
            citation.kind === "figure" &&
            from >= line.from &&
            from <= line.to,
        )?.citation ?? null
      );
    };
    const place = () => {
      frame = 0;
      if (!checked) {
        return;
      }
      for (const theirs of view.contentDOM.querySelectorAll(
        ".ol-cm-graphics-edit-button",
      )) {
        const root = theirs.parentElement;
        if (root && !root.querySelector(".calkit-edit") && getIncluded(root)) {
          // Found again when it's clicked, since Overleaf keeps its
          // figure's element as the command changes
          root.append(getEditButton(() => getIncluded(root)));
        }
      }
    };
    // Once Overleaf has drawn its own
    const schedule = () => {
      frame ||= requestAnimationFrame(place);
    };
    schedule();
    return {
      update: schedule,
      destroy() {
        cancelAnimationFrame(frame);
      },
    };
  });
  extensions.push(shown, shownTheme, editButtons);
});

/**
 * Replace lines in the open document, as one change it can undo, unless
 * they've changed, e.g., by someone else editing them meanwhile. Says
 * what went wrong, if anything.
 */
function replaceLines(message: ToEditor & { type: "replace" }): string | null {
  if (!active) {
    return "The editor isn't open.";
  }
  const doc = active.view.state.doc;
  const { line, expected, insert } = message;
  const last = line + expected.length - 1;
  if (!isEditCurrent((n) => doc.line(n).text, doc.lines, message)) {
    return "The source changed. Try again.";
  }
  const text = insert.map((l) => `${l}\n`).join("");
  let from: number;
  let to: number;
  if (line > doc.lines) {
    // After the last line, which has no line break of its own
    from = to = doc.length;
    active.view.dispatch({
      changes: { from, to, insert: `\n${text.slice(0, -1)}` },
    });
    return null;
  }
  from = doc.line(line).from;
  to = expected.length ? Math.min(doc.line(last).to + 1, doc.length) : from;
  const atEnd = expected.length && doc.line(last).to === doc.length;
  active.view.dispatch({
    changes: { from, to, insert: atEnd ? text.slice(0, -1) : text },
    scrollIntoView: false,
  });
  return null;
}

/**
 * Overleaf's file tree, from the data its React components share, found by
 * walking up from one of them, since Overleaf doesn't expose it otherwise.
 */
function getFileTree(): Extract<FromEditor, { type: "tree" }>["tree"] {
  interface Folder {
    name: string;
    docs?: { _id: string; name: string }[];
    fileRefs?: { name: string; hash?: string }[];
    folders?: Folder[];
  }
  // Whichever React drew, which the page's root, first of these, isn't
  const start = [
    ...document.querySelectorAll("[data-file-id], .cm-content, #ide-root"),
  ].find((element) =>
    Object.keys(element).some((k) => k.startsWith("__reactFiber")),
  );
  const key =
    start && Object.keys(start).find((k) => k.startsWith("__reactFiber"));
  let fiber = key ? (start as any)[key] : null;
  let root: Folder | null = null;
  for (let i = 0; fiber && i < 1000 && !root; i++, fiber = fiber.return) {
    const data = fiber.memoizedProps?.value?.fileTreeData;
    if (data && Array.isArray(data.docs)) {
      root = data;
    }
  }
  if (!root) {
    return null;
  }
  const docs: { path: string; id: string }[] = [];
  const files: { path: string; hash: string }[] = [];
  const walk = (folder: Folder, prefix: string): boolean => {
    for (const doc of folder.docs ?? []) {
      docs.push({ path: prefix + doc.name, id: doc._id });
    }
    for (const file of folder.fileRefs ?? []) {
      if (!file.hash) {
        return false;
      }
      files.push({ path: prefix + file.name, hash: file.hash });
    }
    return (folder.folders ?? []).every((f) => walk(f, `${prefix}${f.name}/`));
  };
  let openDocId: string | null = null;
  try {
    openDocId =
      (window as any).overleaf?.unstable?.store?.get("editor.open_doc_id") ??
      null;
  } catch {
    // Not known yet, e.g., while the editor loads
  }
  return walk(root, "") ? { docs, files, openDocId } : null;
}

window.addEventListener("message", (event) => {
  if (event.source !== window || event.data?.calkit !== "lint") {
    return;
  }
  const message = event.data as ToEditor;
  if (message.type === "problems") {
    checked = true;
    active?.mark(message);
  } else if (message.type === "rescan") {
    if (active) {
      scan(active.view);
    }
  } else if (message.type === "redraw") {
    shownGeneration++;
    active?.redraw();
  } else if (message.type === "read") {
    post({
      type: "text",
      reqId: message.reqId,
      text: active ? active.view.state.doc.toString() : null,
    });
  } else if (message.type === "tree") {
    post({ type: "tree", reqId: message.reqId, tree: getFileTree() });
  } else if (message.type === "replace") {
    post({
      type: "replaced",
      reqId: message.reqId,
      error: replaceLines(message),
    });
  } else if (message.type === "select" && active) {
    const doc = active.view.state.doc;
    const at = ({ line, column }: { line: number; column: number }) => {
      const found = doc.line(Math.min(Math.max(line, 1), doc.lines));
      return Math.min(found.from + column, found.to);
    };
    active.view.dispatch({
      selection: { anchor: at(message.from), head: at(message.to) },
      effects: active.view.constructor.scrollIntoView(at(message.from), {
        y: "center",
      }),
    });
    active.view.focus();
  } else if (message.type === "replaceItem") {
    replaceItem(message);
  } else if (message.type === "goto" && active) {
    const doc = active.view.state.doc;
    if (message.line < 1 || message.line > doc.lines) {
      return;
    }
    const line = doc.line(message.line);
    const at = Math.min(line.from + message.column, line.to);
    // Halfway down the editor, as an editor's go to definition puts it,
    // with the class Overleaf's CodeMirror is
    active.view.dispatch({
      selection: { anchor: at },
      effects: active.view.constructor.scrollIntoView(at, { y: "center" }),
    });
    active.view.focus();
  }
});

/**
 * Swap a typed number or table for what the extension says shows it
 * instead, e.g., a \\ckvalue, or mark its line as not results, as one
 * edit, so it's one step in Overleaf's history.
 */
function replaceItem(message: ToEditor & { type: "replaceItem" }): void {
  const item = citations[message.index];
  const view = active?.view;
  const fail = (error: string) =>
    post({ type: "replacedItem", id: message.id, error });
  const changed = "The document changed; hover over it again";
  if (!view || message.version !== version || !(item?.typed || item?.table)) {
    return fail(changed);
  }
  const doc = view.state.doc;
  const now = doc.sliceString(item.from, item.to);
  if (item.typed ? now !== item.typed.text : !now.startsWith("\\begin")) {
    return fail(changed);
  }
  const end = doc.lineAt(item.from).to;
  const changes = message.endOfLine
    ? [{ from: end, to: end, insert: message.text }]
    : [{ from: item.from, to: item.to, insert: message.text }];
  for (const index of message.endOfLine ? [] : message.others ?? []) {
    const other = citations[index];
    if (
      !other?.typed ||
      index === message.index ||
      doc.sliceString(other.from, other.to) !== item.typed?.text
    ) {
      return fail(changed);
    }
    changes.push({ from: other.from, to: other.to, insert: message.text });
  }
  if (message.comment && !message.endOfLine) {
    changes.push({ from: end, to: end, insert: message.comment });
  }
  const text = doc.toString();
  const body = text.search(/^[^%\n]*\\begin\s*\{document\}/m);
  const loaded =
    /^[^%\n]*\\usepackage\s*(?:\[[^\]]*\])?\s*\{[^}]*\bcalkit\b[^}]*\}/m.test(
      text,
    );
  if (message.usePackage && body >= 0 && !loaded) {
    changes.push({ from: body, to: body, insert: "\\usepackage{calkit}\n" });
  }
  view.dispatch({ changes, userEvent: "input" });
  post({ type: "replacedItem", id: message.id });
}

// Asks an editor that's already open to take the extension above
window.dispatchEvent(new Event("editor:extension-loaded"));
