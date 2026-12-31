/**
 * What a document's Calkit commands show, read from the
 * `_calkit/values.tex` Calkit writes beside it, as calkit.sty lays it out,
 * e.g., to show it in Overleaf's visual editor in place of the commands.
 */
import { getShownValue } from "./latex";

/** A cell of a table: a number, written in full, or text, as TeX. */
export interface TableCell {
  /** The column it's in, from 1, whose format it takes, if it's a number. */
  column?: number;
  text: string;
}

/** A CSV or TSV table's line in `_calkit/values.tex`. */
export interface TableData {
  /** A letter per column, e.g., `lr`. */
  colspec: string;
  headings: string[];
  /** The file's first row as a row, for one without headings. */
  first: TableCell[];
  rows: TableCell[][];
}

/** What `_calkit/values.tex` holds, by path, and by key for values. */
export interface ShownData {
  values: Map<string, { kind: string; text: string }>;
  tables: Map<string, TableData>;
}

/** A value's place in `ShownData.values`, as calkit.sty names it. */
export function getValueName(path: string, key: string): string {
  return `${path.trim()}@${key.trim()}`;
}

/** Read what Calkit wrote into a document's `_calkit/values.tex`. */
export function getShownData(text: string): ShownData {
  // The brace groups after a command, each without its braces
  const readGroups = (at: number, n: number): string[] | null => {
    const groups: string[] = [];
    let i = at;
    while (groups.length < n) {
      if (text[i] !== "{") {
        return null;
      }
      let depth = 0;
      const start = i + 1;
      for (; i < text.length; i++) {
        if (text[i] === "\\") {
          i++;
        } else if (text[i] === "{") {
          depth++;
        } else if (text[i] === "}" && --depth === 0) {
          break;
        }
      }
      if (i >= text.length) {
        return null;
      }
      groups.push(text.slice(start, i));
      i++;
    }
    return groups;
  };
  // Split where a separator is outside braces
  const split = (row: string, separator: string): string[] => {
    const parts: string[] = [];
    let depth = 0;
    let start = 0;
    for (let i = 0; i < row.length; i++) {
      if (depth === 0 && row.startsWith(separator, i)) {
        parts.push(row.slice(start, i));
        i += separator.length - 1;
        start = i + 1;
      } else if (row[i] === "\\") {
        i++;
      } else if (row[i] === "{") {
        depth++;
      } else if (row[i] === "}") {
        depth--;
      }
    }
    parts.push(row.slice(start));
    return parts;
  };
  // The brace groups a string is made of, each without its braces
  const splitGroups = (grouped: string): string[] => {
    const groups: string[] = [];
    let depth = 0;
    let start = 0;
    for (let i = 0; i < grouped.length; i++) {
      if (grouped[i] === "\\") {
        i++;
      } else if (grouped[i] === "{" && depth++ === 0) {
        start = i + 1;
      } else if (grouped[i] === "}" && --depth === 0) {
        groups.push(grouped.slice(start, i));
      }
    }
    return groups;
  };
  const getRows = (body: string): TableCell[][] =>
    split(body, "\\\\")
      .slice(0, -1)
      .map((row) =>
        split(row, "&").map((cell): TableCell => {
          const number = /^\\ck@cell\{(\d+)\}\{([^}]*)\}$/.exec(cell);
          return number
            ? { column: Number(number[1]), text: number[2] }
            : { text: cell };
        }),
      );
  const data: ShownData = { values: new Map(), tables: new Map() };
  for (const match of text.matchAll(/\\ckset(value|table)(?=\{)/g)) {
    const at = (match.index ?? 0) + match[0].length;
    if (match[1] === "value") {
      const groups = readGroups(at, 4);
      if (groups) {
        const [path, key, kind, value] = groups;
        data.values.set(getValueName(path, key), { kind, text: value });
      }
      continue;
    }
    const groups = readGroups(at, 5);
    if (groups) {
      const [path, colspec, headings, first, rows] = groups;
      data.tables.set(path.trim(), {
        colspec,
        headings: splitGroups(headings),
        first: getRows(first)[0] ?? [],
        rows: getRows(rows),
      });
    }
  }
  return data;
}

/**
 * TeX as plain text, near enough to read, e.g., a table's heading:
 * `Rate (min$^{-1}$)` is "Rate (min⁻¹)". Commands it doesn't know are left
 * out, with what they're given kept.
 */
export function getPlainTex(tex: string): string {
  const raised: Record<string, string> = {
    "0": "⁰",
    "1": "¹",
    "2": "²",
    "3": "³",
    "4": "⁴",
    "5": "⁵",
    "6": "⁶",
    "7": "⁷",
    "8": "⁸",
    "9": "⁹",
    "+": "⁺",
    "-": "⁻",
  };
  const symbols: Record<string, string> = {
    circ: "°",
    degree: "°",
    textdegree: "°",
    times: "×",
    pm: "±",
    cdot: "·",
    mu: "μ",
    textmu: "μ",
    Delta: "Δ",
    alpha: "α",
    beta: "β",
    sigma: "σ",
    lambda: "λ",
    textbackslash: "\\",
    textasciitilde: "~",
    textasciicircum: "^",
    ldots: "…",
    dots: "…",
  };
  // Escaped characters are kept aside, since some mean something bare
  const escaped = "%&_#${}";
  const aside = (c: string) => String.fromCharCode(0xe000 + escaped.indexOf(c));
  return (
    tex
      .replace(/\\([%&_#${}])/g, (_all, c) => aside(c))
      // A symbol raised on its own, e.g., ^\circ, is the symbol
      .replace(/\^\s*\{?\s*\\(circ|degree)\s*\}?/g, "°")
      .replace(/\^\s*(?:\{([^{}]*)\}|([0-9+-]))/g, (_all, group, one) => {
        const text: string = group ?? one;
        return [...text].every((c) => c in raised)
          ? [...text].map((c) => raised[c]).join("")
          : `^${text}`;
      })
      .replace(/\\([A-Za-z]+)\s*(?:\{\})?/g, (_all, name) =>
        name in symbols ? symbols[name] : "",
      )
      .replace(/\\[,;:! ]/g, " ")
      .replace(/\\[()[\]]/g, "")
      .replace(/[${}]/g, "")
      .replace(/~/g, " ")
      .replace(/[\ue000-\ue006]/g, (c) => escaped[c.charCodeAt(0) - 0xe000])
      .replace(/\s+/g, " ")
      .trim()
  );
}

/** A table as `\\cktable` lays it out with its options. */
export interface ShownTable {
  /** None if the file has none and the options give none. */
  headings: string[] | null;
  rows: string[][];
  /** How each column is aligned: `l`, `c`, or `r`. */
  align: string[];
}

/**
 * Lay out a table from `_calkit/values.tex` as `\\cktable` does with its
 * options: a `format` for every number, `formats` for each column, whether
 * the file's first row is headings (`header`), `headers` replacing the
 * file's, and a `colspec`.
 */
export function getShownTable(table: TableData, options: string): ShownTable {
  // Split at commas outside braces, as TeX's key-value lists are
  const splitList = (list: string): string[] => {
    const parts: string[] = [];
    let depth = 0;
    let start = 0;
    for (let i = 0; i <= list.length; i++) {
      if (i === list.length || (list[i] === "," && depth === 0)) {
        parts.push(list.slice(start, i).trim());
        start = i + 1;
      } else if (list[i] === "\\") {
        i++;
      } else if (list[i] === "{") {
        depth++;
      } else if (list[i] === "}") {
        depth--;
      }
    }
    return parts;
  };
  const unbrace = (value: string) =>
    /^\{[\s\S]*\}$/.test(value) ? value.slice(1, -1) : value;
  const given = new Map<string, string>();
  for (const part of splitList(options)) {
    const eq = part.indexOf("=");
    if (part) {
      given.set(
        (eq < 0 ? part : part.slice(0, eq)).trim(),
        eq < 0 ? "true" : unbrace(part.slice(eq + 1).trim()),
      );
    }
  }
  const format = given.get("format") ?? "";
  const formats = given.has("formats")
    ? splitList(given.get("formats") ?? "")
    : [];
  const headers = given.has("headers")
    ? splitList(given.get("headers") ?? "")
    : [];
  const header = given.get("header") !== "false";
  const colspec = (given.get("colspec") || table.colspec).replace(
    /[^lcr]/g,
    "",
  );
  const headings = table.headings.map(
    (heading, i) => headers[i] || (header ? heading : ""),
  );
  const show = (cell: TableCell): string => {
    if (cell.column === undefined) {
      return getPlainTex(cell.text);
    }
    const spec = formats[cell.column - 1] || format;
    return spec ? getShownValue(Number(cell.text), spec) : cell.text;
  };
  return {
    headings:
      header || headers.some(Boolean) ? headings.map(getPlainTex) : null,
    rows: [...(header ? [] : [table.first]), ...table.rows].map((row) =>
      row.map(show),
    ),
    align: table.headings.map((_, i) => colspec[i] ?? "l"),
  };
}

/**
 * A figure's width in Overleaf's visual editor, as CSS, from its graphics
 * options, as Overleaf sizes its own: a share of the text's width, if
 * that's how it's sized, and never wider than it.
 */
export function getFigureCssWidth(options: string): string {
  const relative =
    /(?:^|[,\s])width\s*=\s*([\d.]*)\s*\\(?:textwidth|linewidth|columnwidth|hsize)/.exec(
      options,
    );
  const share = relative ? (relative[1] ? Number(relative[1]) : 1) * 100 : NaN;
  return Number.isFinite(share) && share > 0
    ? `min(100%, ${Math.round(share * 100) / 100}%)`
    : "";
}
