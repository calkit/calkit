/**
 * Reading a LaTeX document for what it shows from its project, e.g., \ckvalue
 * and numbers typed in, and where its marked-up diffs are kept.
 */
import type { ProjectRelease, Provenance } from "./types";

/**
 * Where a project keeps the marked-up version of a document.
 *
 * A `latex` stage can declare comparisons it wants built, and each lands
 * beside the project's other derived files under a directory named after
 * what it compares, with the document's own path inside it. A pull
 * request's base branch is the usual comparison, so the diff for
 * `pubs/paper-1/main.pdf` against `main` is
 * `.calkit/latex-diffs/main/pubs/paper-1/main.pdf`.
 *
 * Mirrors ``_ref_dirname`` and ``get_diff_path`` in the Python package;
 * the two have to agree, since this is how the extension finds a file it
 * didn't create.
 */
export function refDirName(ref: string): string {
  const name = ref.replace(/^_+/, "").replace(/[_/]/g, "-");
  return name.replace(/[^A-Za-z0-9.-]+/g, "-").replace(/^-+|-+$/g, "");
}

export function latexDiffPath(baseRef: string, outputPath: string): string {
  return `.calkit/latex-diffs/${refDirName(baseRef)}/${outputPath}`;
}

/** Whether an artifact is a document a marked-up diff could exist for. */
export function isDiffableDocument(path: string): boolean {
  return /\.pdf$/i.test(path);
}

/**
 * Project content a document shows, cited with one of calkit.sty's
 * commands or included plainly, e.g., with `\\includegraphics`.
 */
export interface Citation {
  kind: "value" | "figure" | "table" | "file";
  /**
   * Relative to the project root, wherever the document is, except for an
   * included file, which TeX finds relative to the document.
   */
  path: string;
  key?: string;
  /** A value's format spec, or a figure's graphics options. */
  options: string;
  /** Included plainly, so its path may also leave off the extension. */
  included?: boolean;
  /**
   * What a value read as typed in, before it was linked to one that read
   * differently, as its line's `% calkit: was` comment says.
   */
  was?: string;
}

// Mirror _CK_COMMAND_RE in calkit/latex.py, where only \ckvalue takes a
// second brace group
const CK_VALUE_RE =
  /\\ck(value)\s*(?:\[([^\]]*)\])?\s*\{([^}]*)\}\s*\{([^}]*)\}/g;
const CK_FILE_RE =
  /\\ck(figure|table|include)\s*(?:\[([^\]]*)\])?\s*\{([^}]*)\}/g;
// The plain commands among _INPUT_COMMANDS in calkit/latex.py that show
// something from the project
const INCLUDE_RE =
  /\\(includegraphics|input|include)\s*((?:\[[^\]]*\])*)\s*\{([^}]*)\}/g;
// What TeX tries after the name as written, as in _INPUT_COMMANDS
const GRAPHICS_EXTS = [".pdf", ".png", ".jpg", ".jpeg", ".eps", ".ps", ".gif"];
// What a comment says a value on its line was typed as, and the value's key
const WAS_COMMENT_RE = /calkit:\s*was\s+(\S+)\s+\((.*?)\)(?=\s|$)/g;

/** A command showing project content, and where it is in its line. */
export interface CitationMatch {
  citation: Citation;
  start: number;
  end: number;
}

/**
 * The commands showing project content in one line of source, in order.
 *
 * A command in a comment doesn't count, the same as when Calkit reads the
 * document to bring in what it cites.
 */
export function citationsIn(line: string): CitationMatch[] {
  const comment = line.search(/(?<!\\)%/);
  // What each linked value was typed as, by key, the first if said twice
  const was = new Map<string, string>();
  for (const [, text, key] of comment >= 0
    ? line.slice(comment).matchAll(WAS_COMMENT_RE)
    : []) {
    if (!was.has(key.trim())) {
      was.set(key.trim(), text);
    }
  }
  const matches = [
    ...line.matchAll(CK_VALUE_RE),
    ...line.matchAll(CK_FILE_RE),
    ...line.matchAll(INCLUDE_RE),
  ];
  const found: CitationMatch[] = [];
  for (const match of matches) {
    const start = match.index ?? 0;
    if (comment >= 0 && start >= comment) {
      continue;
    }
    const [command, kind, options, first, second] = match;
    const citation: Citation = command.startsWith("\\ck")
      ? {
          // \ckinclude inputs any TeX, like a plain \input
          kind: kind === "include" ? "file" : (kind as Citation["kind"]),
          path: first.trim(),
          key: kind === "value" ? second?.trim() : undefined,
          options: (options ?? "").trim(),
        }
      : {
          kind: kind === "includegraphics" ? "figure" : "file",
          path: first.trim(),
          options: (options ?? "").replace(/^\[|\]$/g, "").trim(),
          included: true,
        };
    if (citation.kind === "value" && was.has(citation.key ?? "")) {
      citation.was = was.get(citation.key ?? "");
    }
    found.push({ citation, start, end: start + command.length });
  }
  return found.sort((a, b) => a.start - b.start);
}

/**
 * A `\\ckrelease` command, which cites one of the project's releases by
 * its entry in the references.
 */
export interface ReleaseCitation {
  /** The release it names, or nothing for the project's latest. */
  name: string;
  /** Starred, i.e., the citation alone, without the sentence around it. */
  only: boolean;
}

// Mirrors _CK_RELEASE_RE in calkit/latex.py
const CK_RELEASE_RE =
  /\\ckrelease(?![A-Za-z@])(?:\s*(\*))?(?:\s*\[([^\]]*)\])?/g;

/**
 * The `\\ckrelease` commands in one line of source, in order, but for
 * those in a comment, or in a macro's definition, whose name is a
 * parameter, e.g., `#1`.
 */
export function releaseCitationsIn(
  line: string,
): { release: ReleaseCitation; start: number; end: number }[] {
  const comment = line.search(/(?<!\\)%/);
  return [...line.matchAll(CK_RELEASE_RE)].flatMap((match) => {
    const start = match.index ?? 0;
    if ((comment >= 0 && start >= comment) || match[2]?.includes("#")) {
      return [];
    }
    return [
      {
        release: { name: (match[2] ?? "").trim(), only: Boolean(match[1]) },
        start,
        end: start + match[0].length,
      },
    ];
  });
}

/** The command that cites a release, to insert into a document. */
export function getReleaseText(release: ReleaseCitation): string {
  return (
    `\\ckrelease${release.only ? "*" : ""}` +
    (release.name ? `[${release.name}]` : "")
  );
}

/**
 * The release a `\\ckrelease` cites: the one named, or with no name, the
 * project's latest, i.e., of those of the whole project with a DOI, which
 * a draft has too, the one with the latest date, or the one recorded last
 * among any made the same day. Null if there's none.
 *
 * Mirrors ``find_release_citation_key`` in calkit/latex.py.
 */
export function getCitedRelease(
  name: string,
  releases: ProjectRelease[],
): ProjectRelease | null {
  if (name) {
    return releases.find((release) => release.name === name) ?? null;
  }
  let latest: ProjectRelease | null = null;
  for (const release of releases) {
    if (
      release.kind === "project" &&
      release.doi &&
      !release.internal &&
      (!latest || (release.date ?? "") >= (latest.date ?? ""))
    ) {
      latest = release;
    }
  }
  return latest;
}

/**
 * What's wrong with what a `\\ckrelease` cites, if anything, i.e., that
 * there's no such release, or it has no DOI, so it prints as ??.
 */
export function getReleaseProblem(
  citation: ReleaseCitation,
  releases: ProjectRelease[],
): CitationProblem | null {
  const release = getCitedRelease(citation.name, releases);
  if (release?.doi) {
    return null;
  }
  return {
    severity: "error",
    kind: "missing",
    message: release
      ? `Release ${release.name} has no DOI to cite`
      : citation.name
      ? `Release ${citation.name} isn't in the project`
      : "No release with a DOI to cite yet",
    path: "",
  };
}

/** The command showing project content that a position in a line is in. */
export function citationAt(line: string, offset: number): Citation | null {
  return (
    citationsIn(line).find(
      (match) => offset >= match.start && offset <= match.end,
    )?.citation ?? null
  );
}

/**
 * Where in the project a cited or included file could be, in the order TeX
 * tries them, given the folder the Overleaf project syncs with.
 *
 * Mirrors ``component_candidates`` in calkit/latex.py for calkit.sty's
 * commands, and the lookup in ``detect_inputs`` for plain includes.
 */
export function citationCandidates(
  folder: string,
  citation: Citation,
): string[] {
  const exts = citation.kind === "figure" ? GRAPHICS_EXTS : [".tex"];
  if (!citation.included) {
    const path = citation.path.replace(/^\.\//, "");
    // A value cited from a notebook is one its cells make, which the
    // pipeline saves beside it, as get_notebook_values_path says
    if (citation.kind === "value" && path.toLowerCase().endsWith(".ipynb")) {
      return [notebookValuesPath(path)];
    }
    if (
      citation.kind === "value" ||
      exts.some((ext) => path.toLowerCase().endsWith(ext))
    ) {
      return [path];
    }
    return [...exts.map((ext) => path + ext), path];
  }
  const parts: string[] = [];
  for (const part of `${folder}/${citation.path}`.split("/")) {
    if (part === "..") {
      parts.pop();
    } else if (part && part !== ".") {
      parts.push(part);
    }
  }
  const path = parts.join("/");
  if (exts.some((ext) => path.toLowerCase().endsWith(ext))) {
    return [path];
  }
  return [path, ...exts.map((ext) => path + ext)];
}

/**
 * Where the values a notebook's cells make are saved, mirroring
 * ``get_notebook_values_path`` in calkit/notebooks.py for a notebook run
 * without parameters.
 */
export function notebookValuesPath(notebook: string): string {
  return `.calkit/notebooks/outputs/${notebook}/values.json`;
}

/**
 * The notebook a values file was saved from, which is how a value from it
 * is cited, or null for any other file, or one saved with parameters.
 */
export function notebookOfValuesPath(path: string): string | null {
  const m = /^\.calkit\/notebooks\/outputs\/(.+\.ipynb)\/values\.json$/i.exec(
    path,
  );
  return m ? m[1] : null;
}

/** The command that cites something, to insert into a document. */
export function citationText(citation: Citation): string {
  const options = citation.options ? `[${citation.options}]` : "";
  if (citation.kind === "value") {
    return `\\ckvalue${options}{${citation.path}}{${citation.key ?? ""}}`;
  }
  const command = citation.kind === "file" ? "include" : citation.kind;
  return `\\ck${command}${options}{${citation.path}}`;
}

// Mirrors EXPORTED_EXTENSIONS in calkit/provenance.py: something else
// writes these, e.g., a script or an image editor saving from its own file
const EXPORTED_EXTENSIONS = [".png", ".gif", ".webp", ".bmp", ".pdf", ".eps"];

/** Whether a person can be the origin of a file, as opposed to a tool. */
export function canBeCreatedByPerson(path: string): boolean {
  const lower = path.toLowerCase();
  return !EXPORTED_EXTENSIONS.some((ext) => lower.endsWith(ext));
}

/** Something wrong with what a command shows, as a lint message. */
export interface CitationProblem {
  /** ``link`` isn't a problem, but something the project has that could
   * be linked, e.g., a result a typed number matches. */
  severity: "error" | "warning" | "link";
  kind: "value" | "missing" | "origin" | "update" | "stale" | "typed";
  message: string;
  /** What it's about, e.g., data a figure is made from. */
  path: string;
}

/** Whether a problem is only that something's out of date. */
export function isOutdated(problem: CitationProblem): boolean {
  return problem.kind === "stale" || problem.kind === "update";
}

/**
 * What's wrong with what a command shows, worst first.
 *
 * Its origin has to be defined, whether by the pipeline, an import, or a
 * person, and so does the origin of everything it's made from. A plainly
 * included file may be a section only Overleaf has yet, so only a
 * calkit.sty command has to name something in the project. A plainly
 * included figure only Overleaf has yet has no origin, though.
 */
export function citationProblems(
  citation: Citation,
  provenance: Provenance,
): CitationProblem[] {
  const path = provenance.path;
  const problems: CitationProblem[] = [];
  const missing = !provenance.exists && !provenance.stage;
  // A results file nothing makes yet is missing, as a figure would be,
  // unless it's a notebook's values, which the notebook's stage saves
  const readable = !missing || /\.ipynb$/i.test(citation.path);
  if (citation.kind === "value" && provenance.value_error && readable) {
    problems.push({
      severity: "error",
      kind: "value",
      message: provenance.value_error,
      path,
    });
  } else if (missing && !citation.included) {
    problems.push({
      severity: "error",
      kind: "missing",
      message: `${path} isn't in the project`,
      path,
    });
  } else if (missing && citation.kind === "figure" && !provenance.origin) {
    problems.push({
      severity: "error",
      kind: "origin",
      message: "Origin not defined",
      path,
    });
  }
  for (const gap of provenance.gaps ?? []) {
    if (gap.path === path && missing) {
      continue;
    }
    const via = gap.steps.flatMap((step) => (step.stage ? [step.stage] : []));
    const through = via.length ? ` (via ${via.join(", ")})` : "";
    problems.push({
      severity: gap.unchecked ? "warning" : "error",
      kind: "origin",
      message: gap.unchecked
        ? gap.path === path
          ? "Imported from somewhere that can't be checked"
          : `${gap.path}, which it's made from, is imported from ` +
            `somewhere that can't be checked${through}`
        : gap.path === path
        ? "Origin not defined"
        : `Origin not defined for ${gap.path}, which it's made from${through}`,
      path: gap.path,
    });
  }
  if (provenance.update_available) {
    problems.push({
      severity: "warning",
      kind: "update",
      message: "Its source has a newer version",
      path,
    });
  }
  if (provenance.stale_reason) {
    // What was modified, as its stage's status says, when it does
    const status = provenance.stage_status;
    const changed = [
      ...(status?.modified_command ? ["command"] : []),
      ...(status?.modified_inputs ?? []),
    ];
    const shown =
      changed.length > 3
        ? [...changed.slice(0, 2), `${changed.length - 2} more`]
        : changed;
    const modified = shown.length
      ? `${
          shown.length > 1
            ? `${shown.slice(0, -1).join(", ")} and ${shown.at(-1)}`
            : shown[0]
        } modified`
      : "";
    problems.push({
      severity: "warning",
      kind: "stale",
      message:
        provenance.stale_reason === "frozen"
          ? "Out of date: its stage is frozen, and what it reads or " +
            "writes has moved since it ran"
          : // Made manually, so someone has to do it again
          provenance.stage_kind === "manual-step"
          ? "Needs a manual step" +
            (modified ? ` (${modified})` : "") +
            (provenance.message ? `: ${provenance.message}` : "")
          : // Its origin's defined, but nothing's made it from that yet
          status?.status === "not-run"
          ? "Not run yet"
          : "Out of date" + (modified ? `: ${modified}` : ""),
      path,
    });
  }
  return problems;
}

/**
 * A value as the document shows it, by its Python format spec, e.g.,
 * `.2f`, `.2r` for significant figures without exponents, or `.2m` for
 * scientific notation as math, e.g., 1.23 × 10⁴, as far as that's simple
 * to follow, else to 6 significant figures.
 *
 * A percentage may be written `\%`, as LaTeX needs, a leading `+` gives
 * positive numbers a sign too, as in Python, and finite negative numbers
 * use a minus sign (`−`) rather than a hyphen, as siunitx typesets them.
 */
export function getShownValue(value: unknown, format: string): string {
  function formatUnsigned(n: number, spec: RegExpExecArray | null): string {
    const grouped = Boolean(spec?.[2]);
    const digits = spec?.[3] === undefined ? undefined : Number(spec[3]);
    const kind = spec?.[4];
    if (spec && (kind || grouped)) {
      if (kind === "%") {
        return `${(n * 100).toLocaleString("en-US", {
          useGrouping: grouped,
          minimumFractionDigits: digits ?? 6,
          maximumFractionDigits: digits ?? 6,
        })}%`;
      }
      if (kind === "e" || kind === "E") {
        // Python writes at least two digits of exponent
        return n.toExponential(digits ?? 6).replace(/e([+-])(\d)$/, "e$10$2");
      }
      if (kind === "m") {
        // As Python writes non-finite numbers, else as math, in Unicode
        if (!Number.isFinite(n)) {
          return Number.isNaN(n) ? "nan" : n > 0 ? "inf" : "-inf";
        }
        const [mantissa, exponent] = n.toExponential(digits ?? 6).split("e");
        const superscripts = "⁰¹²³⁴⁵⁶⁷⁸⁹";
        return (
          (Object.is(n, -0) ? "\u2212" : "") +
          mantissa.replace(/^-/, "\u2212") +
          " × 10" +
          String(Number(exponent))
            .replace("-", "⁻")
            .replace(/\d/g, (d) => superscripts[Number(d)])
        );
      }
      if (kind === "g" || kind === "G") {
        return String(Number(n.toPrecision(digits || 6)));
      }
      if (kind === "r") {
        // Rounded half up from the shortest digits that read back as it, as
        // Python's repr writes them, then written in full, with the zeros
        // that are significant
        if (!Number.isFinite(n)) {
          return Number.isNaN(n) ? "nan" : n > 0 ? "inf" : "-inf";
        }
        if (n === 0) {
          // Only a float is negative zero
          return Object.is(n, -0) ? "-0.0" : "0";
        }
        const figures = digits === undefined ? 6 : Math.max(digits, 1);
        const minus = n < 0 ? "-" : "";
        const [mantissa, exponentText] = Math.abs(n).toExponential().split("e");
        let exponent = Number(exponentText);
        let figureText = mantissa.replace(".", "").replace(/0+$/, "");
        if (figureText.length > figures) {
          const up = Number(figureText[figures]) >= 5;
          figureText = figureText.slice(0, figures);
          if (up) {
            const kept = figureText.replace(/9+$/, "");
            if (kept) {
              figureText = (
                kept.slice(0, -1) + String(Number(kept.at(-1)) + 1)
              ).padEnd(figures, "0");
            } else {
              // Rounding up to a power of 10, e.g., 9.96 to 10
              figureText = "1".padEnd(figures, "0");
              exponent += 1;
            }
          }
        }
        figureText = figureText.padEnd(figures, "0");
        let whole: string;
        let fraction: string;
        if (exponent >= figures - 1) {
          whole = figureText.padEnd(exponent + 1, "0");
          fraction = "";
        } else if (exponent >= 0) {
          whole = figureText.slice(0, exponent + 1);
          fraction = figureText.slice(exponent + 1);
        } else {
          whole = "0";
          fraction = "0".repeat(-exponent - 1) + figureText;
        }
        if (grouped) {
          whole = whole.replace(/\B(?=(\d{3})+$)/g, ",");
        }
        return minus + whole + (fraction ? `.${fraction}` : "");
      }
      if (kind === "d") {
        return Math.round(n).toLocaleString("en-US", {
          useGrouping: grouped,
        });
      }
      return n.toLocaleString("en-US", {
        useGrouping: grouped,
        minimumFractionDigits: digits ?? (kind ? 6 : 0),
        maximumFractionDigits: digits ?? (kind ? 6 : 20),
      });
    }
    return String(Number(n.toPrecision(6)));
  }
  if (typeof value !== "number") {
    return typeof value === "string" ? value : JSON.stringify(value);
  }
  const spec = /^([+-]?)(,)?(?:\.(\d+))?([fFeEgGmr%d])?$/.exec(
    format.trim().replace(/\\%/g, "%"),
  );
  const shown = Number.isFinite(value)
    ? formatUnsigned(value, spec).replace(/^-/, "\u2212")
    : formatUnsigned(value, spec);
  // A negative number, or zero rounded from one, has its minus already
  return spec?.[1] === "+" && !/^[-\u2212]/.test(shown) ? `+${shown}` : shown;
}

/** A number typed into a document's text that looks like a result. */
export interface TypedNumber {
  /** As typed, e.g., `-1,234.50`. */
  text: string;
  value: number;
  /** Decimal places typed, which says how far it was rounded. */
  decimals: number;
  /** Typed with commas between thousands. */
  grouped: boolean;
  /** The power of ten typed with it, e.g., 3 for `1.2e3`. */
  exponent: number | null;
  /**
   * A plain whole number, which only counts where a notebook sets a
   * variable to it.
   */
  whole?: boolean;
}

export interface TypedNumberMatch {
  number: TypedNumber;
  start: number;
  end: number;
}

// Commands whose arguments aren't text, and how many of those arguments
// there are, e.g., \multicolumn's third is the cell's text
//
// siunitx's commands are left out for now, since a number in one can't
// simply be swapped for a \ckvalue
const NOT_TEXT: Record<string, number> = {
  addtocounter: 2,
  addtolength: 2,
  autoref: 1,
  begin: 2,
  bibliography: 1,
  bibliographystyle: 1,
  cite: 1,
  citealp: 1,
  citeauthor: 1,
  citep: 1,
  citet: 1,
  citeyear: 1,
  ckfigure: 1,
  ckinclude: 1,
  cknum: 1,
  cktable: 1,
  ckvalue: 2,
  cline: 1,
  cmidrule: 1,
  colorbox: 1,
  cref: 1,
  Cref: 1,
  definecolor: 3,
  documentclass: 1,
  end: 1,
  eqref: 1,
  graphicspath: 1,
  hspace: 1,
  href: 1,
  include: 1,
  includegraphics: 1,
  input: 1,
  label: 1,
  linespread: 1,
  multicolumn: 2,
  multirow: 2,
  num: 1,
  numrange: 2,
  newcommand: 2,
  nocite: 1,
  pageref: 1,
  qty: 2,
  qtyrange: 3,
  raisebox: 1,
  ref: 1,
  renewcommand: 2,
  RequirePackage: 1,
  resizebox: 2,
  rule: 2,
  scalebox: 1,
  setcounter: 2,
  setlength: 2,
  SI: 2,
  si: 1,
  SIrange: 3,
  textcolor: 1,
  unit: 1,
  url: 1,
  usepackage: 1,
  vspace: 1,
};
// A decimal, or a whole number with commas between thousands, and not part
// of a name, a version like 1.2.3, or a length like 0.5\textwidth
const NUMBER_RE =
  /(?<![\w.\\@])-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][-+]?\d+)?(?![\w]|\.\d|,\d{3}|\\(?:text|line|column|paper)(?:width|height)|\\baselineskip)/g;

/**
 * The numbers typed into one line of a document that look like results,
 * which a `\\ckvalue` could show instead, in order.
 *
 * Those are decimals, whole numbers grouped with commas, percentages, and
 * either side of a ±. Other whole numbers are too often counts, years,
 * or section numbers to be worth marking, so they're only given with
 * `whole`, marked as such, for those that may repeat a setting, i.e., of
 * two or more digits, or tied to a unit, e.g., `5~mL`. A number in a
 * comment, an option, or an argument that isn't text, e.g., a length,
 * doesn't count.
 */
export function typedNumbersIn(
  line: string,
  whole = false,
): TypedNumberMatch[] {
  const comment = line.search(/(?<!\\)%/);
  const text = comment >= 0 ? line.slice(0, comment) : line;
  // Where options and arguments that aren't text are
  const skipped: [number, number][] = [];
  for (const command of text.matchAll(/\\([A-Za-z@]+)\*?/g)) {
    let args = NOT_TEXT[command[1]] ?? 0;
    let at = (command.index ?? 0) + command[0].length;
    while (at < text.length) {
      const start = at + (text.slice(at).match(/^\s*/)?.[0].length ?? 0);
      const open = text[start];
      if (open !== "[" && !(open === "{" && args > 0)) {
        break;
      }
      // Options are never text; braces nest, but brackets don't
      let end = start + 1;
      if (open === "[") {
        while (end < text.length && text[end] !== "]") {
          end++;
        }
      } else {
        let depth = 1;
        while (end < text.length && depth) {
          depth += text[end] === "{" ? 1 : text[end] === "}" ? -1 : 0;
          end++;
        }
        args--;
      }
      skipped.push([start, end]);
      at = end + 1;
    }
  }
  const found: TypedNumberMatch[] = [];
  for (const match of text.matchAll(NUMBER_RE)) {
    const start = match.index ?? 0;
    const end = start + match[0].length;
    if (skipped.some(([from, to]) => start >= from && start < to)) {
      continue;
    }
    const raw = match[0];
    const [mantissa, power] = raw.split(/[eE]/);
    const decimals = mantissa.split(".")[1]?.length ?? 0;
    const grouped = mantissa.includes(",");
    const percent = /^(?:\s|~|\\,)*\\%/.test(text.slice(end));
    const plusMinus =
      /^\s*(?:\\pm|±|\\mp)/.test(text.slice(end)) ||
      /(?:\\pm|±|\\mp)\s*$/.test(text.slice(0, start));
    const plain = !decimals && !grouped && !percent && !plusMinus;
    const setting =
      power === undefined &&
      (raw.replace("-", "").length > 1 ||
        /^(?:~|\\[, ])\\?[A-Za-z]/.test(text.slice(end)));
    if (plain && !(whole && setting)) {
      continue;
    }
    found.push({
      number: {
        text: raw,
        value: Number(raw.replace(/,/g, "")),
        decimals,
        grouped,
        exponent: power === undefined ? null : Number(power),
        ...(plain ? { whole: true } : {}),
      },
      start,
      end,
    });
  }
  return found;
}

/** What a line ends with to say its numbers aren't results. */
export const IGNORE_COMMENT = "% calkit: ignore";

/**
 * Whether a line says its numbers aren't results, e.g., ones quoted from a
 * datasheet, with `% calkit: ignore` in its comment.
 */
export function isIgnored(line: string): boolean {
  const comment = line.search(/(?<!\\)%/);
  return comment >= 0 && /calkit:\s*ignore\b/.test(line.slice(comment));
}

/** A table typed into a document, with the numbers in it. */
export interface TypedTable {
  /** Where `\\begin{tabular}` starts, by 0-based line. */
  start: { line: number; column: number };
  /** Just past `\\end{tabular}`. */
  end: { line: number; column: number };
  /** The environment's name, e.g., `tabular`. */
  env: string;
  numbers: TypedNumber[];
}

const TABLE_RE = /\\begin\s*\{(tabular\*?|tabularx|tabulary|longtable)\}/;

/**
 * The typed numbers in a whole document, by 0-based line, and the tables
 * that hold some, whose numbers are kept together, since a table is better
 * shown from a file a stage writes than number by number.
 *
 * Only the body counts, where there is one, since the preamble sets up
 * the document rather than reporting anything, and neither does code in
 * a verbatim or listing environment, or the bibliography. Nor does a
 * number cited in its sentence with no other number in between, since
 * it's likely quoted from there, or one on a line marked with
 * `% calkit: ignore`, which on a table's `\\begin` line ignores the
 * whole table.
 */
export function typedNumbersInDocument(lines: string[]): {
  numbers: { line: number; match: TypedNumberMatch }[];
  tables: TypedTable[];
} {
  const body = lines.findIndex((line) =>
    /^[^%]*\\begin\s*\{document\}/.test(line),
  );
  const first = body < 0 ? 0 : body + 1;
  const code = (n: number) => {
    const comment = lines[n].search(/(?<!\\)%/);
    return comment >= 0 ? lines[n].slice(0, comment) : lines[n];
  };
  // Whether the sentence a number is in cites something, looking across
  // lines to where it starts and ends, or to a blank line
  const sentenceEnd = /[.!?](?=\s|$)/g;
  const cited = (n: number, match: TypedNumberMatch) => {
    let before = code(n).slice(0, match.start);
    for (let i = n; !before.match(sentenceEnd) && i > first; i--) {
      if (!code(i - 1).trim()) {
        break;
      }
      before = `${code(i - 1)} ${before}`;
    }
    const ends = [...before.matchAll(sentenceEnd)];
    before = before.slice((ends.at(-1)?.index ?? -1) + 1);
    let after = code(n).slice(match.end);
    for (let i = n; !after.match(sentenceEnd) && i + 1 < lines.length; i++) {
      if (!code(i + 1).trim()) {
        break;
      }
      after = `${after} ${code(i + 1)}`;
    }
    after = after.slice(0, after.search(sentenceEnd) + 1 || after.length);
    // Only up to the next number either way, since a citation next to
    // another number is that number's
    const cite = /\\[a-zA-Z]*cite[a-zA-Z]*\*?\s*(?:\[[^\]]*\]\s*)*\{/;
    const last = typedNumbersIn(before).at(-1)?.end ?? 0;
    const next = typedNumbersIn(after)[0]?.start ?? after.length;
    return cite.test(before.slice(last)) || cite.test(after.slice(0, next));
  };
  const numbers: { line: number; match: TypedNumberMatch }[] = [];
  const tables: TypedTable[] = [];
  let skipping: string | null = null;
  let table: (TypedTable & { ignored: boolean }) | null = null;
  for (let n = first; n < lines.length; n++) {
    const line = lines[n];
    if (/^[^%]*\\end\s*\{document\}/.test(line)) {
      break;
    }
    if (skipping) {
      if (line.includes(`\\end{${skipping}}`)) {
        skipping = null;
      }
      continue;
    }
    const begin = line.match(
      /\\begin\s*\{(verbatim\*?|Verbatim|lstlisting|minted|comment|thebibliography)\}/,
    );
    if (begin) {
      skipping = line.includes(`\\end{${begin[1]}}`) ? null : begin[1];
      continue;
    }
    const text = code(n);
    const ignored = isIgnored(line);
    let from = 0;
    if (!table) {
      const opened = text.match(TABLE_RE);
      if (opened) {
        from = opened.index ?? 0;
        table = {
          start: { line: n, column: from },
          end: { line: n, column: text.length },
          env: opened[1],
          numbers: [],
          ignored,
        };
      }
    }
    let to = line.length;
    let closed = false;
    if (table) {
      const end = `\\end{${table.env}}`;
      const at = text.indexOf(end, from);
      if (at >= 0) {
        to = at + end.length;
        table.end = { line: n, column: to };
        closed = true;
      }
    }
    for (const match of ignored ? [] : typedNumbersIn(line, true)) {
      if (table && match.start >= from && match.start < to) {
        if (!match.number.whole) {
          table.numbers.push(match.number);
        }
      } else if (!cited(n, match)) {
        numbers.push({ line: n, match });
      }
    }
    if (table && closed) {
      const { ignored, ...typed } = table;
      if (typed.numbers.length && !ignored) {
        tables.push(typed);
      }
      table = null;
    }
  }
  return { numbers, tables };
}

/** A number in a results file, by the key `\\ckvalue` takes for it. */
export interface ResultValue {
  path: string;
  key: string;
  value: number;
}

/** Every number in a results file, by its dotted key. */
export function resultValues(path: string, data: unknown): ResultValue[] {
  const found: ResultValue[] = [];
  const walk = (value: unknown, key: string) => {
    if (typeof value === "number" && Number.isFinite(value)) {
      found.push({ path, key, value });
    } else if (value !== null && typeof value === "object") {
      const entries = Array.isArray(value)
        ? value.map((item, i) => [String(i), item] as const)
        : Object.entries(value as Record<string, unknown>);
      for (const [name, item] of entries) {
        walk(item, key ? `${key}.${name}` : name);
      }
    }
  };
  walk(data, "");
  return found;
}

/** Whether a value rounds to a number the way it was typed. */
function roundsTo(number: TypedNumber, value: number): boolean {
  const half = (0.5 * 10 ** (number.exponent ?? 0)) / 10 ** number.decimals;
  return Math.abs(value - number.value) <= half * (1 + 1e-9) + 1e-12;
}

/**
 * How far from a typed number something is still near enough to be a
 * mistyped or outdated copy of it.
 */
function getCloseTolerance(number: TypedNumber): number {
  const half = (0.5 * 10 ** (number.exponent ?? 0)) / 10 ** number.decimals;
  return Math.max(Math.abs(number.value) * 0.25, half * 4);
}

/**
 * The results a typed number could be, i.e., those that round to it, or
 * failing that, the few nearest it, which may be what it should have said.
 * A whole number is only the value saved from a variable a notebook sets
 * to it, as `printed` says.
 */
export function typedNumberMatches(
  number: TypedNumber,
  values: ResultValue[],
  printed: PrintedNumbers[] = [],
): { exact: ResultValue[]; close: ResultValue[] } {
  if (number.whole) {
    const set = printedNumberMatches(number, printed);
    return {
      exact: values.filter(
        (v) =>
          v.value === number.value &&
          set.some((m) => m.notebook === v.path && m.variables[0] === v.key),
      ),
      close: [],
    };
  }
  const off = (v: ResultValue) => Math.abs(v.value - number.value);
  const exact = values.filter((v) => roundsTo(number, v.value));
  if (exact.length) {
    return { exact, close: [] };
  }
  const near = getCloseTolerance(number);
  const close = values
    .filter((v) => off(v) <= near)
    .sort((a, b) => off(a) - off(b))
    .slice(0, 3);
  return { exact, close };
}

/** Numbers a notebook's cell printed, as Calkit on this machine reads them. */
export interface PrintedNumbers {
  notebook: string;
  stage: string;
  cell: string;
  cell_index: number;
  /** As printed, e.g., `0.0309`. */
  numbers: string[];
  /** What the cell prints or assigns, likeliest first. */
  variables: string[];
  /** The one number the cell sets its one variable to, not printed. */
  assigned?: boolean;
}

/** A cell that printed a number a typed one rounds from, or set it. */
export interface PrintedMatch {
  notebook: string;
  stage: string;
  cell: string;
  cell_index: number;
  printed: string;
  variables: string[];
  assigned?: boolean;
}

/**
 * The cells that set a variable to a typed number, which it then repeats,
 * or failing that, those that printed what it could be a copy of, i.e.,
 * one that rounds to it, once per cell. A whole number is only one a
 * variable is set to.
 */
export function printedNumberMatches(
  number: TypedNumber,
  printed: PrintedNumbers[],
): PrintedMatch[] {
  const matches: PrintedMatch[] = [];
  for (const cell of printed) {
    const text = cell.numbers.find((n) => {
      const value = Number(n);
      return cell.assigned
        ? value === number.value
        : Number.isFinite(value) && roundsTo(number, value);
    });
    if (text !== undefined) {
      const { numbers: _, ...rest } = cell;
      matches.push({ ...rest, printed: text });
    }
  }
  const set = matches.filter((m) => m.assigned);
  return set.length || number.whole ? set : matches;
}

/**
 * The few numbers cells printed nearest a typed one, nearest first, which
 * it may be a mistyped or outdated copy of, as `typedNumberMatches` gives
 * the saved results close to it, when no cell printed what rounds to it
 * or set it. Never for a whole number, and not a number one of the `saved`
 * values from its notebook already offers, i.e., rounds to as printed.
 */
export function getClosePrintedMatches(
  number: TypedNumber,
  printed: PrintedNumbers[],
  saved: ResultValue[] = [],
): PrintedMatch[] {
  if (number.whole || printedNumberMatches(number, printed).length) {
    return [];
  }
  const near = getCloseTolerance(number);
  const off = (match: PrintedMatch) =>
    Math.abs(Number(match.printed) - number.value);
  const matches: PrintedMatch[] = [];
  for (const { numbers, ...cell } of printed) {
    for (const text of cell.assigned ? [] : numbers) {
      const [mantissa, power] = text.split(/[eE]/);
      const shown: TypedNumber = {
        text,
        value: Number(text),
        decimals: mantissa.split(".")[1]?.length ?? 0,
        grouped: false,
        exponent: power === undefined ? null : Number(power),
      };
      if (
        Number.isFinite(shown.value) &&
        !saved.some((v) => v.path === cell.notebook && roundsTo(shown, v.value))
      ) {
        matches.push({ ...cell, printed: text });
      }
    }
  }
  return matches
    .filter((match) => off(match) <= near)
    .sort((a, b) => off(a) - off(b))
    .slice(0, 3);
}

/** The `\\ckvalue` showing a result the way a typed number was written. */
export function typedNumberCitation(
  number: TypedNumber,
  value: ResultValue,
): Citation {
  const options =
    number.exponent !== null
      ? `.${number.decimals}e`
      : `${number.grouped ? "," : ""}.${number.decimals}f`;
  return { kind: "value", path: value.path, key: value.key, options };
}

/** How a result reads once rounded the way a typed number was. */
export function roundedLike(number: TypedNumber, value: number): string {
  if (number.exponent !== null) {
    return value.toExponential(number.decimals);
  }
  const fixed = value.toFixed(number.decimals);
  return number.grouped
    ? Number(fixed).toLocaleString("en-US", {
        minimumFractionDigits: number.decimals,
        maximumFractionDigits: number.decimals,
      })
    : fixed;
}

/**
 * The comment a line ends with to say what a number on it read as typed
 * in, before it was linked to a value that reads differently rounded the
 * same way, e.g., 50 for one that's now 52, so the change isn't lost with
 * the number, or null if linking changes nothing the document says.
 */
export function getWasComment(
  number: TypedNumber,
  value: ResultValue,
): string | null {
  return roundedLike(number, value.value) === number.text
    ? null
    : `% calkit: was ${number.text} (${value.key})`;
}

// A typed number or table nothing in the project shows yet, which is a gap
// until something makes it, or it's marked as not a result
const NOT_LINKED: CitationProblem = {
  severity: "warning",
  kind: "typed",
  message: "Typed; not linked to what makes it",
  path: "",
};

/**
 * The result a typed number could be linked to, so it stays current, or
 * that it's not linked to anything.
 */
export function getTypedNumberProblem(
  number: TypedNumber,
  values: ResultValue[],
  printed: PrintedNumbers[] = [],
): CitationProblem | null {
  const [first] = typedNumberMatches(number, values, printed).exact;
  if (first) {
    return {
      severity: "link",
      kind: "typed",
      message: `Matches ${first.key} in ${first.path}`,
      path: first.path,
    };
  }
  // Repeating a setting is fine, but linked, it follows the notebook
  const [set] = printedNumberMatches(number, printed);
  if (set?.assigned) {
    return {
      severity: "link",
      kind: "typed",
      message: `Also set in ${set.notebook}`,
      path: set.notebook,
    };
  }
  return number.whole ? null : NOT_LINKED;
}

/** A table a stage writes as TeX, which `\\cktable` can show. */
export interface TableFile {
  path: string;
  /** Its numbers, the same ones a typed table would have. */
  numbers: TypedNumber[];
}

/**
 * The numbers in a table file, or null if `\\cktable` can't replace a
 * typed table with it, i.e., it has no table, or wraps it in a float, or
 * it's a CSV or TSV without numbers.
 */
export function tableFile(path: string, text: string): TableFile | null {
  // \\cktable lays out a CSV or TSV itself, cell by cell
  const delimiter = /\.csv$/i.test(path)
    ? ","
    : /\.tsv$/i.test(path)
    ? "\t"
    : null;
  if (delimiter) {
    const numbers = text
      .split(/\r?\n/)
      .flatMap((row) => row.split(delimiter))
      .flatMap((cell) =>
        typedNumbersIn(cell.trim().replace(/^"|"$/g, "")).map((m) => m.number),
      );
    return numbers.length ? { path, numbers } : null;
  }
  if (!TABLE_RE.test(text) || /\\begin\s*\{table\*?\}/.test(text)) {
    return null;
  }
  const { numbers, tables } = typedNumbersInDocument(text.split("\n"));
  return {
    path,
    numbers: [
      ...numbers.map(({ match }) => match.number),
      ...tables.flatMap((table) => table.numbers),
    ],
  };
}

/**
 * The table files a typed table could be shown from, best first, with how
 * many of its numbers each has, rounded the way they were typed.
 *
 * A third is enough, since an outdated table may only agree on what it's
 * tabulated over, e.g., the speeds, and not the results.
 */
export function typedTableMatches(
  table: Pick<TypedTable, "numbers">,
  files: TableFile[],
): { path: string; matched: number }[] {
  return files
    .map((file) => ({
      path: file.path,
      matched: table.numbers.filter((number) =>
        file.numbers.some((other) => roundsTo(number, other.value)),
      ).length,
    }))
    .filter(({ matched }) => matched * 3 >= table.numbers.length)
    .sort((a, b) => b.matched - a.matched);
}

/**
 * The table file a typed table could be linked to, or that it's not linked
 * to anything, as for a typed number.
 */
export function getTypedTableProblem(
  table: Pick<TypedTable, "numbers">,
  files: TableFile[],
): CitationProblem {
  const [best] = typedTableMatches(table, files);
  if (!best) {
    return NOT_LINKED;
  }
  return {
    severity: "link",
    kind: "typed",
    message:
      `Matches ${best.path}` +
      (best.matched < table.numbers.length
        ? `, ${best.matched} of ${table.numbers.length} numbers`
        : ""),
    path: best.path,
  };
}
