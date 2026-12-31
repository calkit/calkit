/**
 * Tables from a project's CSV or TSV files, read as Python's `csv` module
 * reads them, so a table's cells match what the pipeline puts in a slide.
 */
import { getExtension, TABLE_EXTENSIONS } from "./tags";

/** Split delimited text into rows of cells, honoring quoted fields. */
export function parseDelimited(text: string, delimiter: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = "";
  let quoted = false;
  let started = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (quoted) {
      if (c === '"') {
        if (text[i + 1] === '"') {
          cell += '"';
          i++;
        } else {
          quoted = false;
        }
      } else {
        cell += c;
      }
      continue;
    }
    if (c === '"' && cell === "") {
      quoted = true;
      started = true;
    } else if (c === delimiter) {
      row.push(cell);
      cell = "";
      started = true;
    } else if (c === "\n" || c === "\r") {
      if (c === "\r" && text[i + 1] === "\n") {
        i++;
      }
      // A blank line is a row with no cells, which csv.reader gives too
      row.push(cell);
      rows.push(started || cell !== "" ? row : []);
      row = [];
      cell = "";
      started = false;
    } else {
      cell += c;
      started = true;
    }
  }
  if (started || cell !== "") {
    row.push(cell);
    rows.push(row);
  }
  return rows;
}

/** A table file's cells, header first, throwing for one that's empty. */
export function getTableRows(text: string, path: string): string[][] {
  const ext = getExtension(path);
  if (!TABLE_EXTENSIONS.includes(ext)) {
    throw new Error(
      `A table in a presentation comes from a CSV or TSV, not ${path}`,
    );
  }
  const rows = parseDelimited(text, ext === ".tsv" ? "\t" : ",");
  if (!rows.length) {
    throw new Error(`${path} is empty`);
  }
  return rows;
}

/** Rows padded with empty cells to the widest one, as a slide shows them. */
export function padRows(rows: string[][]): string[][] {
  const width = Math.max(1, ...rows.map((r) => r.length));
  return rows.map((r) => [...r, ...Array(width - r.length).fill("")]);
}
