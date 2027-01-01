import { describe, expect, test } from "vitest";

import {
  canBeCreatedByPerson,
  citationAt,
  citationProblems,
  citationsIn,
  citationText,
  citationCandidates,
  isDiffableDocument,
  notebookOfValuesPath,
  notebookValuesPath,
  printedNumberMatches,
  type PrintedNumbers,
  latexDiffPath,
  refDirName,
  getShownValue,
  resultValues,
  roundedLike,
  tableFile,
  typedNumberCitation,
  typedNumberMatches,
  getTypedNumberProblem,
  getCitedRelease,
  getClosePrintedMatches,
  getReleaseProblem,
  getReleaseText,
  releaseCitationsIn,
  getWasComment,
  typedTableMatches,
  getTypedTableProblem,
  typedNumbersIn,
  typedNumbersInDocument,
  isIgnored,
} from "./latex";
import type { ProjectRelease, StageStatus } from "./types";
// Cases the Python check's finder of typed numbers is tested against too
import typedNumberCases from "../../../test/typed-numbers.json";

describe("latexDiffPath", () => {
  test("mirrors the document's own path under the comparison", () => {
    // A `latex` stage with `diffs: [main]` writes this, so the extension
    // has to derive the same path the Python package does
    expect(latexDiffPath("main", "pubs/paper-1/main.pdf")).toBe(
      ".calkit/latex-diffs/main/pubs/paper-1/main.pdf",
    );
  });

  test("names a ref the way a directory can be named", () => {
    expect(refDirName("main")).toBe("main");
    // Slashes are path separators, so a branch that has one is flattened
    expect(refDirName("release/1.0")).toBe("release-1.0");
    expect(refDirName("feature/some_thing")).toBe("feature-some-thing");
    expect(latexDiffPath("release/1.0", "paper.pdf")).toBe(
      ".calkit/latex-diffs/release-1.0/paper.pdf",
    );
  });
});

describe("isDiffableDocument", () => {
  test("only a PDF has a marked-up counterpart", () => {
    expect(isDiffableDocument("pubs/paper-1/main.pdf")).toBe(true);
    expect(isDiffableDocument("MAIN.PDF")).toBe(true);
    expect(isDiffableDocument("figures/plot.png")).toBe(false);
    expect(isDiffableDocument("data/results.csv")).toBe(false);
  });
});

describe("citationAt", () => {
  const line =
    "Error \\ckvalue[.2f]{results/m.json}{fit.rmse} and \\ckfigure{figures/a.png} % \\cktable{tables/t.tex}";

  test("finds the command the cursor is in, whichever part", () => {
    const value = {
      kind: "value",
      path: "results/m.json",
      key: "fit.rmse",
      options: ".2f",
    };
    expect(citationAt(line, line.indexOf("\\ckvalue"))).toEqual(value);
    expect(citationAt(line, line.indexOf("fit.rmse"))).toEqual(value);
    expect(citationAt(line, line.indexOf("figures/a.png"))).toEqual({
      kind: "figure",
      path: "figures/a.png",
      key: undefined,
      options: "",
    });
    // Any other TeX a stage writes is a file, as a plain \input is
    expect(citationAt("\\ckinclude{results/n}", 3)).toEqual({
      kind: "file",
      path: "results/n",
      key: undefined,
      options: "",
    });
  });

  test("ignores text between commands and commands in comments", () => {
    expect(citationAt(line, line.indexOf("and"))).toBeNull();
    expect(citationAt(line, line.indexOf("tables/t.tex"))).toBeNull();
    // Only a value takes a second brace group, as in calkit/latex.py
    const after = "\\ckfigure{figures/a}{caption}";
    expect(citationAt(after, after.indexOf("caption"))).toBeNull();
    expect(citationAt("\\ckvalue{results/m.json}", 3)).toBeNull();
  });

  test("finds every command in a line, with where each is", () => {
    const found = citationsIn(line);
    expect(found.map((m) => line.slice(m.start, m.end))).toEqual([
      "\\ckvalue[.2f]{results/m.json}{fit.rmse}",
      "\\ckfigure{figures/a.png}",
    ]);
    expect(found[1].citation.path).toBe("figures/a.png");
    expect(citationsIn("% \\ckfigure{a}")).toEqual([]);
  });

  test("finds plain includes too, by the path as written", () => {
    const plain =
      "\\includegraphics[width=\\linewidth]{figs/fit} \\input{tables/t} % \\input{no}";
    expect(citationAt(plain, plain.indexOf("figs"))).toEqual({
      kind: "figure",
      path: "figs/fit",
      options: "width=\\linewidth",
      included: true,
    });
    expect(citationAt(plain, plain.indexOf("tables"))).toEqual({
      kind: "file",
      path: "tables/t",
      options: "",
      included: true,
    });
    expect(citationAt(plain, plain.indexOf("no}"))).toBeNull();
    // Not to be mistaken for an include
    const other = "\\inputencoding{utf8} \\includesvg{x}";
    expect(citationAt(other, other.indexOf("utf8"))).toBeNull();
    expect(citationAt(other, other.indexOf("x}"))).toBeNull();
  });

  test("builds what it parses", () => {
    for (const offset of [line.indexOf("fit"), line.indexOf("figures")]) {
      const citation = citationAt(line, offset);
      expect(citation).not.toBeNull();
      if (citation) {
        expect(line).toContain(citationText(citation));
      }
    }
    expect(
      citationText({ kind: "table", path: "tables/t.tex", options: "" }),
    ).toBe("\\cktable{tables/t.tex}");
    expect(
      citationText({ kind: "file", path: "results/n.tex", options: "" }),
    ).toBe("\\ckinclude{results/n.tex}");
  });
});

describe("citationCandidates", () => {
  test("tries the name as written, then what TeX would add", () => {
    const figure = { kind: "figure", options: "", included: true } as const;
    expect(
      citationCandidates("paper", { ...figure, path: "figs/fit" }),
    ).toEqual([
      "paper/figs/fit",
      "paper/figs/fit.pdf",
      "paper/figs/fit.png",
      "paper/figs/fit.jpg",
      "paper/figs/fit.jpeg",
      "paper/figs/fit.eps",
      "paper/figs/fit.ps",
      "paper/figs/fit.gif",
    ]);
    // An extension already written is the only place to look, and a path
    // can climb out of the paper's folder
    expect(
      citationCandidates("pubs/paper", {
        ...figure,
        path: "../../figures/a.PNG",
      }),
    ).toEqual(["figures/a.PNG"]);
    expect(
      citationCandidates(".", {
        kind: "file",
        path: "./t",
        options: "",
        included: true,
      }),
    ).toEqual(["t", "t.tex"]);
  });

  test("finds calkit.sty's components from the project root", () => {
    // Extensions first, as calkit.sty looks for them
    expect(
      citationCandidates("paper", {
        kind: "figure",
        path: "figures/fit_1.5",
        options: "",
      }),
    ).toEqual([
      "figures/fit_1.5.pdf",
      "figures/fit_1.5.png",
      "figures/fit_1.5.jpg",
      "figures/fit_1.5.jpeg",
      "figures/fit_1.5.eps",
      "figures/fit_1.5.ps",
      "figures/fit_1.5.gif",
      "figures/fit_1.5",
    ]);
    expect(
      citationCandidates("paper", {
        kind: "table",
        path: "tables/t.tex",
        options: "",
      }),
    ).toEqual(["tables/t.tex"]);
    // A value cited from a notebook is saved beside it by the pipeline
    expect(
      citationCandidates("paper", {
        kind: "value",
        path: "nbs/fit.ipynb",
        key: "k",
        options: "",
      }),
    ).toEqual([".calkit/notebooks/outputs/nbs/fit.ipynb/values.json"]);
    expect(notebookValuesPath("fit.IPYNB")).toBe(
      ".calkit/notebooks/outputs/fit.IPYNB/values.json",
    );
    expect(
      notebookOfValuesPath(
        ".calkit/notebooks/outputs/nbs/fit.ipynb/values.json",
      ),
    ).toBe("nbs/fit.ipynb");
    expect(notebookOfValuesPath("results/values.json")).toBeNull();
    // One with parameters isn't how a value is cited
    expect(
      notebookOfValuesPath(
        ".calkit/notebooks/outputs/fit.ipynb/t-25/values.json",
      ),
    ).toBeNull();
    expect(
      citationCandidates("paper", {
        kind: "value",
        path: "results/m.json",
        key: "x",
        options: "",
      }),
    ).toEqual(["results/m.json"]);
  });
});

describe("citationProblems", () => {
  const figure = {
    kind: "figure",
    path: "figures/a.png",
    options: "",
  } as const;
  const base = { path: "figures/a.png", exists: true, inputs: [] };
  const self = { path: "figures/a.png", steps: [{ path: "figures/a.png" }] };

  test("says what's wrong, worst first", () => {
    // Fine: the pipeline makes it and it's current
    expect(citationProblems(figure, { ...base, stage: "plot" })).toEqual([]);
    // Nothing defines where it came from
    expect(
      citationProblems(figure, { ...base, gaps: [self] }).map((p) => p.message),
    ).toEqual(["Origin not defined"]);
    // Something it's made from has no origin, and it's out of date
    const problems = citationProblems(figure, {
      ...base,
      stage: "plot",
      stale_reason: "pipeline",
      gaps: [
        {
          path: "data/raw.csv",
          steps: [
            { path: "figures/a.png", stage: "plot" },
            { path: "data/raw.csv" },
          ],
        },
      ],
    });
    expect(problems.map((p) => [p.severity, p.kind, p.path])).toEqual([
      ["error", "origin", "data/raw.csv"],
      ["warning", "stale", "figures/a.png"],
    ]);
    expect(problems[0].message).toBe(
      "Origin not defined for data/raw.csv, which it's made from (via plot)",
    );
    // Made manually, so it says what to do
    expect(
      citationProblems(figure, {
        ...base,
        stage: "export-a",
        stage_kind: "manual-step",
        message: "In Photoshop, export figures/a.png",
        stale_reason: "pipeline",
      }).map((p) => p.message),
    ).toEqual(["Needs a manual step: In Photoshop, export figures/a.png"]);
    // Out of date, saying what was modified when the stage's status does
    const stale = (stage_status?: StageStatus) =>
      citationProblems(figure, {
        ...base,
        stage: "plot",
        stale_reason: "pipeline",
        stage_status,
      }).map((p) => p.message);
    const status = {
      status: "stale" as const,
      modified_command: false,
      modified_inputs: [],
      modified_outputs: [],
      missing_outputs: [],
    };
    expect(stale()).toEqual(["Out of date"]);
    expect(stale({ ...status, modified_inputs: ["data/raw.csv"] })).toEqual([
      "Out of date: data/raw.csv modified",
    ]);
    expect(
      stale({
        ...status,
        modified_command: true,
        modified_inputs: ["data/raw.csv"],
      }),
    ).toEqual(["Out of date: command and data/raw.csv modified"]);
    expect(
      stale({
        ...status,
        modified_inputs: ["a.csv", "b.csv", "c.csv", "d.csv"],
      }),
    ).toEqual(["Out of date: a.csv, b.csv and 2 more modified"]);
    expect(stale({ ...status, status: "not-run" })).toEqual(["Not run yet"]);
    // Imported from somewhere only described, which is worth a warning
    expect(
      citationProblems(figure, {
        ...base,
        stage: "plot",
        gaps: [
          {
            path: "data/raw.csv",
            steps: [
              { path: "figures/a.png", stage: "plot" },
              { path: "data/raw.csv" },
            ],
            unchecked: true,
          },
        ],
      }).map((p) => [p.severity, p.message]),
    ).toEqual([
      [
        "warning",
        "data/raw.csv, which it's made from, is imported from somewhere " +
          "that can't be checked (via plot)",
      ],
    ]);
  });

  test("says when an import's source has something newer", () => {
    const imported = {
      ...base,
      origin: "Imported from o/src",
      updatable: true,
    };
    expect(citationProblems(figure, imported)).toEqual([]);
    expect(
      citationProblems(figure, { ...imported, update_available: true }).map(
        (p) => [p.severity, p.message],
      ),
    ).toEqual([["warning", "Its source has a newer version"]]);
  });

  test("names what isn't in the project, or a plain figure's missing origin", () => {
    const missing = { ...base, exists: false, gaps: [self] };
    expect(citationProblems(figure, missing).map((p) => p.message)).toEqual([
      "figures/a.png isn't in the project",
    ]);
    // A figure only Overleaf has yet has no origin, unless one's declared
    expect(
      citationProblems({ ...figure, included: true }, missing).map(
        (p) => p.message,
      ),
    ).toEqual(["Origin not defined"]);
    expect(
      citationProblems(
        { ...figure, included: true },
        { ...missing, origin: "Imported from https://example.com" },
      ),
    ).toEqual([]);
    expect(
      citationProblems({ ...figure, kind: "file", included: true }, missing),
    ).toEqual([]);
    // A value says what's wrong with reading it
    const value = {
      kind: "value",
      path: "r.json",
      key: "x",
      options: "",
    } as const;
    expect(
      citationProblems(value, {
        ...base,
        path: "r.json",
        value_error: "r.json has no key x",
      }).map((p) => p.message),
    ).toEqual(["r.json has no key x"]);
    // A results file nothing makes yet is missing, like a figure, so its
    // origin can be defined, but not a notebook's values
    const unread = {
      ...base,
      path: "r.json",
      exists: false,
      value_error: "r.json isn't in the project at this version",
    };
    expect(
      citationProblems(value, unread).map((p) => [p.kind, p.message]),
    ).toEqual([["missing", "r.json isn't in the project"]]);
    expect(
      citationProblems(value, { ...unread, stage: "compute" }).map(
        (p) => p.kind,
      ),
    ).toEqual(["value"]);
    expect(
      citationProblems({ ...value, path: "fit.ipynb" }, unread).map(
        (p) => p.kind,
      ),
    ).toEqual(["value"]);
  });
});

describe("canBeCreatedByPerson", () => {
  test("rules out formats something else exports", () => {
    expect(canBeCreatedByPerson("figures/photo.jpeg")).toBe(true);
    expect(canBeCreatedByPerson("figures/drawn.svg")).toBe(true);
    expect(canBeCreatedByPerson("data/raw.csv")).toBe(true);
    expect(canBeCreatedByPerson("figures/plot.png")).toBe(false);
    expect(canBeCreatedByPerson("figures/PLOT.PDF")).toBe(false);
  });
});

describe("getShownValue", () => {
  test("follows simple Python format specs", () => {
    expect(getShownValue(0.4075738095238095, ".2f")).toBe("0.41");
    expect(getShownValue(1234.5, ",.1f")).toBe("1,234.5");
    expect(getShownValue(0.123, ".1%")).toBe("12.3%");
    expect(getShownValue(12345.678, ".3g")).toBe("12300");
    expect(getShownValue(12345.678, ".2e")).toBe("1.23e+04");
    expect(getShownValue(41.6, "d")).toBe("42");
    expect(getShownValue(1234567, ",")).toBe("1,234,567");
    // Significant figures without exponents, padded where they're zeros
    expect(getShownValue(868.37, ".2r")).toBe("870");
    expect(getShownValue(0.0123, ".2r")).toBe("0.012");
    expect(getShownValue(9.96, ".2r")).toBe("10");
    expect(getShownValue(1, ".2r")).toBe("1.0");
    expect(getShownValue(1234567, ",.2r")).toBe("1,200,000");
    // Rounded half up from the digits Python's repr writes, as it does
    expect(getShownValue(1.005, ".3r")).toBe("1.01");
    expect(getShownValue(0.5, ".0r")).toBe("0.5");
    // Written in full however far it is from 1, and as Python writes
    // non-finite numbers and zeros
    expect(getShownValue(1.23e-120, ".2r")).toBe(`0.${"0".repeat(119)}12`);
    expect(getShownValue(Number.MAX_VALUE, ",.2r")).toBe(
      `180${",000".repeat(102)}`,
    );
    expect(getShownValue(-0, ".2r")).toBe("\u22120.0");
    expect(getShownValue(0, ".2r")).toBe("0");
    expect(getShownValue(Infinity, ".2r")).toBe("inf");
    expect(getShownValue(-Infinity, ".2r")).toBe("-inf");
    expect(getShownValue(NaN, ".2r")).toBe("nan");
    // Scientific notation as math, which LaTeX shows, in Unicode
    expect(getShownValue(12345.678, ".2m")).toBe("1.23 × 10⁴");
    expect(getShownValue(-0.000123456, ",.2m")).toBe("\u22121.23 × 10⁻⁴");
    expect(getShownValue(1, "m")).toBe("1.000000 × 10⁰");
    expect(getShownValue(1.5e17, ".1m")).toBe("1.5 × 10¹⁷");
    expect(getShownValue(-Infinity, ".2m")).toBe("-inf");
    // A percentage written as LaTeX needs it, and a sign for positive
    // numbers, as calkit.sty prints them
    expect(getShownValue(0.30868, ".0\\%")).toBe("31%");
    expect(getShownValue(0.30868, "+.0\\%")).toBe("+31%");
    expect(getShownValue(1234.5, ",.0\\%")).toBe("123,450%");
    expect(getShownValue(1234.5, "+,.0\\%")).toBe("+123,450%");
    expect(getShownValue(-0.141, "+.3f")).toBe("\u22120.141");
    expect(getShownValue(-0.141, ".1\\%")).toBe("\u221214.1%");
    expect(getShownValue(0.13, "+.3f")).toBe("+0.130");
    expect(getShownValue(868.37, "+.2m")).toBe("+8.68 × 10²");
    expect(getShownValue(1.5, "+")).toBe("+1.5");
    expect(getShownValue(0.13, "-.2f")).toBe("0.13");
    // A negative number that rounds to zero keeps its minus, as in Python
    expect(getShownValue(-0.0004, "+.2f")).toBe("\u22120.00");
    expect(getShownValue(-0.001, "+.0\\%")).toBe("\u22120%");
  });
  test("falls back to six significant figures", () => {
    expect(getShownValue(0.4075738095238095, "")).toBe("0.407574");
    expect(getShownValue(0.4075738095238095, "{:>10}")).toBe("0.407574");
    expect(getShownValue(1.5, "+.2q")).toBe("1.5");
    expect(getShownValue("text", ".2f")).toBe("text");
    expect(getShownValue([1, 2], "")).toBe("[1,2]");
  });
});

describe("typedNumbersIn", () => {
  const texts = (line: string) =>
    typedNumbersIn(line).map((m) => m.number.text);

  test("finds numbers that look like results", () => {
    expect(
      texts("The mean deficit was 0.47, and the largest was 0.50."),
    ).toEqual(["0.47", "0.50"]);
    // Table cells, math, percentages, and either side of a ±
    expect(texts("        0.6 & 0.48 \\\\")).toEqual(["0.6", "0.48"]);
    expect(texts("an RMSE of $-1.2e-3$")).toEqual(["-1.2e-3"]);
    expect(texts("drops by 12\\% and 3~\\%, with 5 \\pm 2 runs")).toEqual([
      "12",
      "3",
      "5",
      "2",
    ]);
    expect(texts("from 1,234 samples")).toEqual(["1,234"]);
    const [match] = typedNumbersIn("RMSE: 1,234.50");
    expect(match.number).toEqual({
      text: "1,234.50",
      value: 1234.5,
      decimals: 2,
      grouped: true,
      exponent: null,
    });
    expect(match.start).toBe(6);
    expect(match.end).toBe(14);
  });

  test("gives whole numbers that may repeat a setting when asked", () => {
    const line =
      "Absorbance at 620~nm in 5~mL, over 3 runs of 15 min, in Figure 2, " +
      "to 1e3 and 0.5";
    expect(texts(line)).toEqual(["0.5"]);
    const found = typedNumbersIn(line, true);
    expect(found.map((m) => m.number.text)).toEqual(["620", "5", "15", "0.5"]);
    expect(found.map((m) => m.number.whole ?? false)).toEqual([
      true,
      true,
      true,
      false,
    ]);
    // Not where a number isn't text
    expect(typedNumbersIn("\\vspace{12pt} \\ref{fig:20}", true)).toEqual([]);
  });

  test("skips numbers that aren't results", () => {
    // Whole numbers, versions, names, and lengths
    expect(texts("In 2024, Figure 3 shows 4 runs")).toEqual([]);
    expect(texts("with version 1.2.3 of H2O.5x")).toEqual([]);
    expect(texts("scaled to 0.7\\textwidth or 2.5em")).toEqual([]);
    // Options and arguments that aren't text
    expect(
      texts("\\includegraphics[width=0.7\\textwidth]{figs/v1.5.png}"),
    ).toEqual([]);
    expect(texts("\\vspace{0.5cm}\\hspace*{1.5em} \\ref{fig:1.2}")).toEqual([]);
    expect(texts("\\ckvalue[.2f]{results/fit.json}{k.0.5}")).toEqual([]);
    expect(texts("\\SI{0.48}{\\metre} and \\num{1.5}")).toEqual([]);
    expect(texts("0.25 % was 0.3 before")).toEqual(["0.25"]);
    // Text arguments still count
    expect(texts("\\textbf{0.48} \\caption{An error of 0.3}")).toEqual([
      "0.48",
      "0.3",
    ]);
    expect(texts("\\multicolumn{2}{c}{0.5} \\textcolor{red}{1.5}")).toEqual([
      "0.5",
      "1.5",
    ]);
  });
});

describe("releaseCitationsIn", () => {
  test("reads a release's citation, and what it cites", () => {
    // Every form calkit.sty takes, as calkit/latex.py reads them
    const line =
      "\\ckrelease. See \\ckrelease*, \\ckrelease[v0.1.0] and " +
      "\\ckrelease * [ v0.2.0 ] % \\ckrelease[old]";
    const found = releaseCitationsIn(line);
    expect(found.map(({ release }) => release)).toEqual([
      { name: "", only: false },
      { name: "", only: true },
      { name: "v0.1.0", only: false },
      { name: "v0.2.0", only: true },
    ]);
    expect(found.map(({ start, end }) => line.slice(start, end))).toEqual([
      "\\ckrelease",
      "\\ckrelease*",
      "\\ckrelease[v0.1.0]",
      "\\ckrelease * [ v0.2.0 ]",
    ]);
    expect(found.map(({ release }) => getReleaseText(release))).toEqual([
      "\\ckrelease",
      "\\ckrelease*",
      "\\ckrelease[v0.1.0]",
      "\\ckrelease*[v0.2.0]",
    ]);
    // Not another command, an escaped percent's comment, or a parameter
    expect(releaseCitationsIn("\\ckreleases \\ckrelease@x")).toEqual([]);
    expect(releaseCitationsIn("5\\% in \\ckrelease")).toHaveLength(1);
    expect(
      releaseCitationsIn("\\newcommand{\\rel}[1]{\\ckrelease[#1]}"),
    ).toEqual([]);
    // Neither content shown from the project nor a typed number
    expect(citationsIn(line)).toEqual([]);
    expect(
      typedNumbersIn("\\ckrelease[2025.1] and \\ckrelease* [0.2]"),
    ).toEqual([]);
    // What's cited: the one named, else the latest of the whole project
    // with a DOI, which a draft has, as recorded among those of a day
    const releases: ProjectRelease[] = [
      { name: "v0.1.0", kind: "project", doi: "10.5281/1", date: "2026-01-02" },
      { name: "data", kind: "dataset", doi: "10.5281/2", date: "2026-03-01" },
      { name: "v0.2.0", kind: "project", doi: "10.5281/3", date: "2026-02-01" },
      {
        name: "v0.3.0",
        kind: "project",
        doi: "10.5281/4",
        date: "2026-02-01",
        draft: true,
      },
      { name: "review", kind: "project", date: "2026-04-01", internal: true },
      { name: "tagged", kind: "project", date: "2026-05-01" },
    ];
    expect(getCitedRelease("", releases)?.name).toBe("v0.3.0");
    expect(getCitedRelease("v0.1.0", releases)?.name).toBe("v0.1.0");
    expect(getCitedRelease("v9", releases)).toBeNull();
    expect(getCitedRelease("", [])).toBeNull();
    // A citation with nothing to cite prints as ??
    const getMessage = (name: string, among = releases) =>
      getReleaseProblem({ name, only: false }, among)?.message;
    expect(getMessage("")).toBeUndefined();
    expect(getMessage("v0.1.0")).toBeUndefined();
    expect(getMessage("", [])).toBe("No release with a DOI to cite yet");
    expect(getMessage("v9")).toBe("Release v9 isn't in the project");
    expect(getMessage("tagged")).toBe("Release tagged has no DOI to cite");
    expect(getReleaseProblem({ name: "", only: true }, [])?.severity).toBe(
      "error",
    );
  });
});

describe("typedNumbersInDocument", () => {
  test("gives whole numbers outside tables", () => {
    const { numbers, tables } = typedNumbersInDocument([
      "Absorbance at 620~nm.",
      "\\begin{tabular}{cc}",
      "25 & 0.03 \\\\",
      "\\end{tabular}",
    ]);
    expect(numbers.map(({ line, match }) => [line, match.number.text])).toEqual(
      [[0, "620"]],
    );
    expect(tables[0].numbers.map((n) => n.text)).toEqual(["0.03"]);
  });

  test("only looks in the body, outside code and the bibliography", () => {
    const { numbers, tables } = typedNumbersInDocument([
      "\\documentclass{article}",
      "\\setlength{\\parskip}{0.5em} 1.5",
      "\\begin{document}",
      "The deficit was 0.47.",
      "\\begin{verbatim}",
      "x = 0.25",
      "\\end{verbatim}",
      "\\begin{lstlisting} y = 0.1 \\end{lstlisting}",
      "\\begin{thebibliography}{9}",
      "\\bibitem{a} Vol. 1.2",
      "\\end{thebibliography}",
      "and 0.50 at most.",
      "\\end{document}",
      "0.99",
    ]);
    expect(numbers.map(({ line, match }) => [line, match.number.text])).toEqual(
      [
        [3, "0.47"],
        [11, "0.50"],
      ],
    );
    expect(tables).toEqual([]);
    // A section file has no body of its own, so all of it counts
    expect(
      typedNumbersInDocument(["A 0.3 drop.", "% 0.4"]).numbers,
    ).toHaveLength(1);
  });

  test("finds what the Python check does, but for known differences", () => {
    for (const item of typedNumberCases.numbers) {
      const { numbers, tables } = typedNumbersInDocument(item.tex.split("\n"));
      // A whole number only counts where a notebook sets a variable to it
      const found = [
        ...numbers.map(({ match }) => match.number),
        ...tables.flatMap((table) => table.numbers),
      ]
        .filter((number) => !number.whole)
        .map((number) => number.text);
      expect(found, item.tex).toEqual(item.both ?? item.extension);
    }
  });

  test("keeps a table's numbers together", () => {
    const { numbers, tables } = typedNumbersInDocument([
      "\\begin{table}[h]",
      "  \\begin{tabular}{cc}",
      "    Tow speed (m/s) & Deficit \\\\",
      "    0.6 & 0.48 \\\\",
      "    0.8 & 0.45 % was 0.44",
      "  \\end{tabular} after 0.3",
      "  \\caption{Deficit, about 0.47 on average}",
      "\\end{table}",
      "\\begin{tabular}{c} 1.5 \\end{tabular} \\begin{tabular}{c} A \\end{tabular}",
    ]);
    expect(numbers.map(({ match }) => match.number.text)).toEqual([
      "0.3",
      "0.47",
    ]);
    expect(
      tables.map(({ start, end, env, numbers }) => ({
        start,
        end,
        env,
        numbers: numbers.map((n) => n.text),
      })),
    ).toEqual([
      {
        start: { line: 1, column: 2 },
        end: { line: 5, column: 15 },
        env: "tabular",
        numbers: ["0.6", "0.48", "0.8", "0.45"],
      },
      {
        start: { line: 8, column: 0 },
        end: { line: 8, column: 36 },
        env: "tabular",
        numbers: ["1.5"],
      },
    ]);
  });

  test("leaves out numbers quoted or marked as not results", () => {
    const { numbers, tables } = typedNumbersInDocument([
      "Smith~\\cite{smith} measured 0.42 in a flume. We measured",
      "0.47, about 12.5\\% more,",
      "which agrees with 0.45~\\citep[p.~3]{jones}.",
      "",
      "The pump runs at 1.5 kW. % calkit: ignore, from its datasheet",
      "The sensor reads to 0.01 V %calkit:ignore",
      "but 0.03 isn't. % calkit ignore",
      "\\begin{tabular}{c} % calkit: ignore",
      "  0.6 \\\\",
      "\\end{tabular}",
      "\\begin{tabular}{c}",
      "  0.7 \\\\ 0.8 % calkit: ignore",
      "  0.9 \\\\",
      "\\end{tabular}",
    ]);
    // Of a sentence's numbers, only the one next to its citation
    expect(numbers.map(({ match }) => match.number.text)).toEqual([
      "0.47",
      "12.5",
      "0.03",
    ]);
    expect(tables.map((t) => t.numbers.map((n) => n.text))).toEqual([["0.9"]]);
    expect(isIgnored("1.5 % calkit: ignore")).toBe(true);
    expect(isIgnored("1.5 \\% calkit: ignore")).toBe(false);
  });
});

describe("typedTableMatches", () => {
  const typed = typedNumbersInDocument([
    "\\begin{tabular}{cc}",
    "0.6 & 0.48 \\\\ 0.8 & 0.45 \\\\ 1.0 & 0.47 \\\\ 1.2 & 0.50 \\\\",
    "\\end{tabular}",
  ]).tables[0];
  const deficits = tableFile(
    "results/deficit_table.tex",
    [
      "\\begin{tabular}{cc}",
      "    Tow speed (m/s) & Deficit \\\\",
      "    \\hline",
      "    0.6 & 0.50 \\\\",
      "    0.8 & 0.44 \\\\",
      "    1.0 & 0.50 \\\\",
      "    1.2 & 0.44 \\\\",
      "\\end{tabular}",
    ].join("\n"),
  );

  test("reads the numbers of a table a stage writes", () => {
    expect(deficits?.numbers.map((n) => n.text)).toEqual([
      "0.6",
      "0.50",
      "0.8",
      "0.44",
      "1.0",
      "0.50",
      "1.2",
      "0.44",
    ]);
    // A CSV or TSV is read cell by cell
    expect(
      tableFile("t/rates.csv", 'T,"k"\n15,0.01512\n25,0.030712\n')?.numbers.map(
        (n) => n.value,
      ),
    ).toEqual([0.01512, 0.030712]);
    expect(tableFile("t/rates.tsv", "a\t0.5\n")?.numbers).toHaveLength(1);
    expect(tableFile("t/names.csv", "a,b\nc,d\n")).toBeNull();
    // \cktable can't stand in for a tabular with these
    expect(tableFile("a.tex", "No table here, 0.5")).toBeNull();
    expect(
      tableFile("b.tex", "\\begin{table}\\begin{tabular}{c}0.5\\end{tabular}"),
    ).toBeNull();
  });

  test("ranks table files by how many of its numbers they have", () => {
    const other = tableFile(
      "results/other.tex",
      "\\begin{tabular}{c} 0.6 & 9.9 \\end{tabular}",
    );
    const files = [other!, deficits!];
    // The speeds and one deficit agree, though the rest are outdated
    expect(typedTableMatches(typed, files)).toEqual([
      { path: "results/deficit_table.tex", matched: 5 },
    ]);
    // A link to offer, not a problem, and a gap where nothing matches
    expect(getTypedTableProblem(typed, files)).toEqual({
      severity: "link",
      kind: "typed",
      message: `Matches results/deficit_table.tex, 5 of ${typed.numbers.length} numbers`,
      path: "results/deficit_table.tex",
    });
    expect(getTypedTableProblem(typed, [other!])).toEqual({
      severity: "warning",
      kind: "typed",
      message: "Typed; not linked to what makes it",
      path: "",
    });
  });
});

describe("typedNumberMatches", () => {
  const values = resultValues("results/wake.json", {
    mean_deficit: 0.4687155036498191,
    max_deficit: 0.5030064751108918,
    n_runs: 4,
    ok: true,
    label: "0.47",
    deficit_by_speed: { "0.6": 0.503, "0.8": 0.4373 },
    runs: [{ rmse: 0.012 }],
  });
  const number = (line: string) => typedNumbersIn(line)[0].number;

  test("matches what the Python check does, but for known differences", () => {
    for (const item of typedNumberCases.matches) {
      const { exact } = typedNumberMatches(number(`It was ${item.typed}.`), [
        { path: "results.json", key: "value", value: item.value },
      ]);
      expect(exact.length > 0, `${item.typed} to ${item.value}`).toBe(
        item.both ?? item.extension,
      );
    }
  });

  test("reads every number in a results file by its dotted key", () => {
    expect(values.map((v) => v.key)).toEqual([
      "mean_deficit",
      "max_deficit",
      "n_runs",
      "deficit_by_speed.0.6",
      "deficit_by_speed.0.8",
      "runs.0.rmse",
    ]);
  });

  test("matches results that round to what was typed", () => {
    const { exact, close } = typedNumberMatches(number("was 0.47"), values);
    expect(exact.map((v) => v.key)).toEqual(["mean_deficit"]);
    expect(close).toEqual([]);
    // Rounding to fewer places matches more
    expect(
      typedNumberMatches(number("was 0.5"), values).exact.map((v) => v.key),
    ).toEqual(["mean_deficit", "max_deficit", "deficit_by_speed.0.6"]);
    expect(
      typedNumberMatches(number("of 1.2e-2"), values).exact.map((v) => v.key),
    ).toEqual(["runs.0.rmse"]);
  });

  test("offers the nearest results when none match", () => {
    const { exact, close } = typedNumberMatches(number("was 0.48"), values);
    expect(exact).toEqual([]);
    expect(close.map((v) => v.key)).toEqual([
      "mean_deficit",
      "deficit_by_speed.0.6",
      "max_deficit",
    ]);
    expect(typedNumberMatches(number("was 9.5"), values).close).toEqual([]);
  });

  test("cites a result the way the number was typed", () => {
    const [mean] = values;
    expect(typedNumberCitation(number("was 0.47"), mean)).toEqual({
      kind: "value",
      path: "results/wake.json",
      key: "mean_deficit",
      options: ".2f",
    });
    expect(typedNumberCitation(number("of 1,234.5"), mean).options).toBe(
      ",.1f",
    );
    expect(typedNumberCitation(number("of 4.7e-1"), mean).options).toBe(".1e");
    expect(getTypedNumberProblem(number("was 0.47"), values)).toEqual({
      severity: "link",
      kind: "typed",
      message: "Matches mean_deficit in results/wake.json",
      path: "results/wake.json",
    });
    expect(getTypedNumberProblem(number("was 0.48"), values)?.severity).toBe(
      "warning",
    );
    expect(roundedLike(number("was 0.48"), 0.5030064751108918)).toBe("0.50");
    expect(roundedLike(number("of 1,234.5"), 12345.67)).toBe("12,345.7");
    expect(roundedLike(number("of 4.7e-1"), 0.4687)).toBe("4.7e-1");
  });
});

describe("getWasComment", () => {
  test("keeps what a number read before linking changed it", () => {
    const number = (line: string) => typedNumbersIn(line, true)[0].number;
    const value = (n: number, key = "E_a") => ({
      path: "fit.ipynb",
      key,
      value: n,
    });
    // Only where the value reads differently, rounded as it was typed
    for (const [typed, n, comment] of [
      ["50~kJ/mol", 52.4, "% calkit: was 50 (E_a)"],
      ["50.0", 52.4, "% calkit: was 50.0 (E_a)"],
      ["1,250", 1246, "% calkit: was 1,250 (E_a)"],
      ["1.2e-2", 0.0131, "% calkit: was 1.2e-2 (E_a)"],
      ["-0.31", 0.3142, "% calkit: was -0.31 (E_a)"],
      ["52~kJ/mol", 52.4, null],
      ["52.4", 52.4, null],
      ["52.40", 52.4, null],
      ["1,246", 1246.2, null],
      ["1.2e-2", 0.01234, null],
    ] as const) {
      expect(getWasComment(number(`It was ${typed}.`), value(n)), typed).toBe(
        comment,
      );
    }
    // Its line's card reads it back, by the value's key, and only for a
    // value, the first if two say so, wherever in the comment it is
    const linked = (comment: string) =>
      citationsIn(
        `It is \\ckvalue[.0f]{fit.ipynb}{E_a}~kJ/mol by ` +
          `\\ckvalue{fit.ipynb}{fit.slope} in \\ckfigure{E_a}. ${comment}`,
      ).map((match) => match.citation.was);
    expect(linked("% calkit: was 50 (E_a)")).toEqual([
      "50",
      undefined,
      undefined,
    ]);
    expect(
      linked(
        "% see notes % calkit: was -1.5 (fit.slope) % calkit:was 50 (E_a)",
      ),
    ).toEqual(["50", "-1.5", undefined]);
    expect(
      linked("% calkit: was 50 (E_a) % calkit: was 51 (E_a), then checked"),
    ).toEqual(["50", undefined, undefined]);
    // Not from text that isn't a comment, another value's, or one cut off
    for (const comment of [
      "calkit: was 50 (E_a)",
      "\\% calkit: was 50 (E_a)",
      "% calkit: was 50 (E_b)",
      "% calkit: was 50 (E_a",
      "% calkit: was (E_a)",
      "% calkit: ignore",
    ]) {
      expect(linked(comment), comment).toEqual([
        undefined,
        undefined,
        undefined,
      ]);
    }
    // What's written is what's read, and leaves the citation as it was
    const comment = getWasComment(number("It was 50.0."), value(52.4, "a.b"));
    const [{ citation }] = citationsIn(
      `\\ckvalue[.1f]{fit.ipynb}{a.b} ${comment}`,
    );
    expect(citation.was).toBe("50.0");
    expect(citationText(citation)).toBe("\\ckvalue[.1f]{fit.ipynb}{a.b}");
    // A comment's number isn't typed into the document, nor is its line
    // marked as holding no results
    const line = `It fell 0.42 s. ${comment}`;
    expect(typedNumbersIn(line).map((m) => m.number.text)).toEqual(["0.42"]);
    expect(isIgnored(line)).toBe(false);
  });
});

describe("printedNumberMatches", () => {
  const number = (line: string) => typedNumbersIn(line)[0].number;
  const printed: PrintedNumbers[] = [
    {
      notebook: "fit.ipynb",
      stage: "fit",
      cell: "a",
      cell_index: 0,
      numbers: ["2", "0.0309", "0.031"],
      variables: ["k_25", "rates"],
    },
    {
      notebook: "other.ipynb",
      stage: "other",
      cell: "b",
      cell_index: 3,
      numbers: ["0.0616", "nan"],
      variables: [],
    },
  ];

  test("finds cells that printed what a typed number rounds from", () => {
    expect(
      printedNumberMatches(number("k was 0.031 per minute"), printed),
    ).toEqual([
      {
        notebook: "fit.ipynb",
        stage: "fit",
        cell: "a",
        cell_index: 0,
        printed: "0.0309",
        variables: ["k_25", "rates"],
      },
    ]);
    expect(
      printedNumberMatches(number("and 0.062 at 35"), printed).map(
        (m) => m.cell,
      ),
    ).toEqual(["b"]);
    expect(printedNumberMatches(number("or 0.5"), printed)).toEqual([]);
  });

  test("finds variables a notebook sets to a typed number", () => {
    const whole = (line: string) => typedNumbersIn(line, true)[0].number;
    const set: PrintedNumbers[] = [
      ...printed,
      {
        notebook: "fit.ipynb",
        stage: "fit",
        cell: "c",
        cell_index: 1,
        numbers: ["620"],
        variables: ["wavelength_nm"],
        assigned: true,
      },
      {
        notebook: "fit.ipynb",
        stage: "fit",
        cell: "c",
        cell_index: 1,
        numbers: ["0.031"],
        variables: ["k_guess"],
        assigned: true,
      },
    ];
    // A whole number is only one a variable is set to, exactly
    expect(
      printedNumberMatches(whole("at 620~nm"), set).map((m) => m.variables),
    ).toEqual([["wavelength_nm"]]);
    expect(printedNumberMatches(whole("at 62~nm"), set)).toEqual([]);
    expect(printedNumberMatches(whole("at 620~nm"), printed)).toEqual([]);
    // What sets a number comes before what printed one rounding to it
    expect(
      printedNumberMatches(number("k was 0.031"), set).map((m) => m.cell),
    ).toEqual(["c"]);
    const values = [
      { path: "fit.ipynb", key: "wavelength_nm", value: 620 },
      { path: "fit.ipynb", key: "n_points", value: 620 },
      { path: "results/other.json", key: "wavelength_nm", value: 620 },
    ];
    // Repeating a setting is a suggestion, and nothing where none is set
    expect(getTypedNumberProblem(whole("at 620~nm"), [], set)).toEqual({
      severity: "link",
      kind: "typed",
      message: "Also set in fit.ipynb",
      path: "fit.ipynb",
    });
    expect(getTypedNumberProblem(whole("at 620~nm"), values)).toBeNull();
    expect(getTypedNumberProblem(whole("at 62~nm"), values, set)).toBeNull();
    expect(getTypedNumberProblem(number("k was 0.031"), [], set)?.message).toBe(
      "Also set in fit.ipynb",
    );
    // Once the variable's saved, only its value is the whole number's
    expect(typedNumberMatches(whole("at 620~nm"), values, set).exact).toEqual([
      values[0],
    ]);
    expect(
      getTypedNumberProblem(whole("at 620~nm"), values, set)?.message,
    ).toBe("Matches wavelength_nm in fit.ipynb");
  });

  test("offers the nearest printed numbers when none match", () => {
    const cell = (
      id: string,
      numbers: string[],
      more: Partial<PrintedNumbers> = {},
    ): PrintedNumbers => ({
      notebook: "arrhenius.ipynb",
      stage: "arrhenius",
      cell: id,
      cell_index: Number(id),
      numbers,
      variables: ["Ea"],
      ...more,
    });
    const cells = [
      cell("1", ["8.314", "45", "nan"]),
      cell("2", ["52.4", "62.6", "0.9987"]),
      cell("3", ["5.24e1", "37.5", "62.7"], { notebook: "other.ipynb" }),
      cell("4", ["50.3"], { assigned: true }),
    ];
    const getClose = (
      line: string,
      printed = cells,
      saved: { path: string; key: string; value: number }[] = [],
    ) =>
      getClosePrintedMatches(
        typedNumbersIn(line, true)[0].number,
        printed,
        saved,
      ).map((m) => `${m.cell}: ${m.printed}`);
    // An outdated copy is offered what's within a quarter of it, nearest
    // first, a cell's numbers each on their own, and never more than three
    // or one a variable is only set to
    expect(getClose("It is 50.1~kJ/mol.")).toEqual([
      "2: 52.4",
      "3: 5.24e1",
      "1: 45",
    ]);
    expect(
      getClosePrintedMatches(typedNumbersIn("It is 50.1")[0].number, cells)[0],
    ).toEqual({
      notebook: "arrhenius.ipynb",
      stage: "arrhenius",
      cell: "2",
      cell_index: 2,
      printed: "52.4",
      variables: ["Ea"],
    });
    // As near as a saved result has to be: a quarter of it, or four times
    // what it's rounded to, whichever is more
    expect(getClose("It is 50.0", [cell("1", ["62.5", "37.5"])])).toEqual([
      "1: 62.5",
      "1: 37.5",
    ]);
    expect(getClose("It is 50.0", [cell("1", ["62.6", "37.4"])])).toEqual([]);
    expect(getClose("It is 0.1", [cell("1", ["0.3", "0.31"])])).toEqual([
      "1: 0.3",
    ]);
    expect(getClose("It is 1.2e-2", [cell("1", ["0.014", "0.02"])])).toEqual([
      "1: 0.014",
    ]);
    // Not when a cell printed what rounds to it, or set it, which is what
    // it's a copy of, and never for a whole number
    expect(getClose("It is 52.4")).toEqual([]);
    expect(printedNumberMatches(number("It is 52.4"), cells)).toHaveLength(2);
    expect(getClose("It is 50.3")).toEqual([]);
    expect(getClose("It is 50~kJ/mol.")).toEqual([]);
    expect(getClose("It is 50.1", [])).toEqual([]);
    // Nor a number its notebook already saves, which is offered as that
    const saved = [
      { path: "arrhenius.ipynb", key: "Ea", value: 52.3871 },
      { path: "results.json", key: "other", value: 45 },
    ];
    expect(getClose("It is 50.1", cells, saved)).toEqual([
      "3: 5.24e1",
      "1: 45",
      "2: 62.6",
    ]);
    // Exact matches are as they were, close ones or not
    expect(printedNumberMatches(number("It is 50.1"), cells)).toEqual([]);
    expect(
      getTypedNumberProblem(number("It is 50.1"), [], cells)?.message,
    ).toBe("Typed; not linked to what makes it");
  });
});
