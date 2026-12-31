/**
 * Placing comment threads kept in a document's source, as
 * `calkit list comments --json` reports them, in a text editor, and the
 * arguments that start one on a selection. No vscode imports, so it can be
 * tested on its own.
 */
import { findInSource, type TexThread } from "../latex/pdf";

export type CommentFormat = "latex" | "typst" | "markdown" | "quarto";

// A thread as listed. Quarto's are marks inside a line, from `column` up to
// `end_column`, rather than lines above a paragraph.
export interface SourceThread extends TexThread {
  column?: number;
  end_column?: number;
}

// Zero-based, as an editor's positions are
export interface TextRange {
  startLine: number;
  startChar: number;
  endLine: number;
  endChar: number;
}

// Characters that make a selection read differently rendered, so it can't
// be a thread's highlight, as the hub's editors decide
const MARKUP: Record<CommentFormat, RegExp> = {
  latex: /[\\{}$%~]/,
  typst: /[*_`$#\\[\]<>@=/]/,
  markdown: /[*_`[\]{}<>$\\]/,
  quarto: /[\n[\]]|\\$/,
};

// The comment schema a file's threads follow, by its extension, as the CLI
// picks it
export function getCommentFormat(file: string): CommentFormat | undefined {
  const ext = /\.[^./\\]+$/.exec(file.toLowerCase())?.[0];
  switch (ext) {
    case ".tex":
      return "latex";
    case ".typ":
      return "typst";
    case ".md":
    case ".markdown":
      return "markdown";
    case ".qmd":
      return "quarto";
    default:
      return undefined;
  }
}

// What identifies a thread between listings: its ID, or for one without,
// where it starts
export function getThreadKey(thread: SourceThread): string {
  return thread.id ?? `${thread.line}:${thread.column ?? 0}`;
}

// The CLI arguments that find a thread among those listed in its file, or
// undefined for one without an ID it can't tell apart, i.e., a Quarto one
// after another on its line
export function getThreadRefArgs(
  thread: SourceThread,
  listed: SourceThread[],
): string[] | undefined {
  if (thread.id) {
    return ["--id", thread.id];
  }
  const shadowed = listed.some(
    (t) =>
      t !== thread &&
      t.line === thread.line &&
      (t.column ?? 0) < (thread.column ?? 0),
  );
  return shadowed ? undefined : ["--line", String(thread.line)];
}

// A message's date as the CLI writes it, e.g., 2026-12-17 07:23, in local
// time
export function parseCommentDate(date: string | null): Date | undefined {
  const m = /^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2}))?/.exec(date ?? "");
  if (!m) {
    return undefined;
  }
  const [y, mo, d, h, mi] = m.slice(1).map((s) => Number(s ?? 0));
  return new Date(y, mo - 1, d, h, mi);
}

// The `occ`-th place some text is in a range of lines, else its first,
// with spacing ignored, counting as `calkit new comment --column` does
export function findHighlight(
  lines: string[],
  startLine: number,
  endLine: number,
  text: string,
  occ: number,
): TextRange | undefined {
  const needle = text.split(/\s+/).filter(Boolean).join(" ");
  if (!needle) {
    return undefined;
  }
  // The lines' text with each run of spacing as one space, and where each
  // character of it came from
  let hay = "";
  const at: { line: number; char: number }[] = [];
  let space = false;
  for (let l = startLine; l <= Math.min(endLine, lines.length); l++) {
    const src = lines[l - 1];
    for (let c = 0; c < src.length; c++) {
      if (/\s/.test(src[c])) {
        space = true;
        continue;
      }
      if (space && hay) {
        hay += " ";
        at.push({ line: l, char: c });
      }
      space = false;
      hay += src[c];
      at.push({ line: l, char: c });
    }
    space = true;
  }
  const found: number[] = [];
  for (
    let i = hay.indexOf(needle);
    i >= 0;
    i = hay.indexOf(needle, i + needle.length)
  ) {
    found.push(i);
  }
  const i = found[occ] ?? found[0];
  if (i === undefined) {
    return undefined;
  }
  const first = at[i];
  const last = at[i + needle.length - 1];
  return {
    startLine: first.line - 1,
    startChar: first.char,
    endLine: last.line - 1,
    endChar: last.char + 1,
  };
}

// Where to show a thread in its file's lines as they were listed: on its
// highlight if it can be found, else the paragraph it's about, or for
// Quarto, its marks
export function getThreadRange(
  thread: SourceThread,
  lines: string[],
): TextRange {
  const lineEnd = (line: number): number =>
    lines[Math.min(line, lines.length) - 1]?.length ?? 0;
  if (thread.column !== undefined) {
    return {
      startLine: thread.line - 1,
      startChar: thread.column,
      endLine: thread.line - 1,
      endChar: thread.end_column ?? lineEnd(thread.line),
    };
  }
  const anchor = thread.anchor;
  if (!anchor) {
    const last = thread.line + Math.max(thread.nlines, 1) - 1;
    return {
      startLine: thread.line - 1,
      startChar: 0,
      endLine: last - 1,
      endChar: lineEnd(last),
    };
  }
  if (thread.highlight && !thread.highlight.detached) {
    const { text, occ } = thread.highlight;
    const found =
      findHighlight(lines, anchor.line, anchor.end_line, text, occ) ??
      // Text rendered from markup, e.g., as selected in a PDF
      ((): TextRange | undefined => {
        const f = findInSource(lines, anchor.line, text);
        return (
          f && {
            startLine: f.line - 1,
            startChar: f.start,
            endLine: f.line - 1,
            endChar: f.end,
          }
        );
      })();
    if (found) {
      return found;
    }
  }
  return {
    startLine: anchor.line - 1,
    startChar: 0,
    endLine: anchor.end_line - 1,
    endChar: lineEnd(anchor.end_line),
  };
}

// The `calkit new comment` arguments for a thread on a selection, other
// than its text: its line, and its highlight when the selection is part
// of a line or lines that reads the same rendered. The column is always
// given, so a CLI too old to know a format's schema fails rather than
// writing another's.
export function getNewThreadArgs(
  format: CommentFormat,
  lines: string[],
  range: TextRange,
): string[] {
  const { startLine, startChar, endLine, endChar } = range;
  // Where the selection starts, past any spacing
  let line = startLine;
  let char = startChar;
  while (line < endLine || (line === endLine && char < endChar)) {
    const src = lines[line] ?? "";
    if (char >= src.length) {
      line++;
      char = 0;
    } else if (/\s/.test(src[char])) {
      char++;
    } else {
      break;
    }
  }
  const selected = lines
    .slice(startLine, endLine + 1)
    .map((src, i) => {
      const from = i === 0 ? startChar : 0;
      return i === endLine - startLine
        ? src.slice(from, endChar)
        : src.slice(from);
    })
    .join("\n");
  const wholeLines =
    startChar === 0 &&
    (endChar === 0 || endChar >= (lines[endLine]?.length ?? 0));
  const highlight =
    format === "quarto"
      ? selected.trim()
      : selected.split(/\s+/).filter(Boolean).join(" ");
  const args = ["--line", String(line + 1), "--column", String(char)];
  if (highlight && !wholeLines && !MARKUP[format].test(selected.trim())) {
    args.push("--highlight", highlight);
  }
  return args;
}
