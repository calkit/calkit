import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import test from "node:test";

import {
  findHighlight,
  getCommentFormat,
  getNewThreadArgs,
  getThreadKey,
  getThreadRange,
  getThreadRefArgs,
  parseCommentDate,
  type SourceThread,
  type TextRange,
} from "../comments/core";

function thread(fields: Partial<SourceThread>): SourceThread {
  return {
    id: null,
    path: "doc",
    line: 1,
    nlines: 1,
    resolved: false,
    issue: null,
    highlight: null,
    anchor: null,
    messages: [],
    ...fields,
  };
}

function textAt(lines: string[], r: TextRange): string {
  return lines
    .slice(r.startLine, r.endLine + 1)
    .map((l, i) =>
      l.slice(
        i === 0 ? r.startChar : 0,
        i === r.endLine - r.startLine ? r.endChar : undefined,
      ),
    )
    .join("\n");
}

test("getCommentFormat, keys, refs, and dates follow the CLI", () => {
  assert.deepEqual(
    ["a.tex", "b.TYP", "c.md", "d.markdown", "e.qmd", "f.py", "g"].map(
      getCommentFormat,
    ),
    ["latex", "typst", "markdown", "markdown", "quarto", undefined, undefined],
  );
  assert.equal(getThreadKey(thread({ id: "ab12" })), "ab12");
  assert.equal(getThreadKey(thread({ line: 4, column: 9 })), "4:9");
  assert.equal(getThreadKey(thread({ line: 4 })), "4:0");
  // By line, unless another on it comes first in Quarto
  const first = thread({ line: 7, column: 2 });
  const second = thread({ line: 7, column: 9 });
  const listed = [first, second, thread({ id: "c-1", line: 7, column: 0 })];
  assert.deepEqual(
    listed.map((t) => getThreadRefArgs(t, listed)),
    [undefined, undefined, ["--id", "c-1"]],
  );
  assert.deepEqual(getThreadRefArgs(first, [first, second]), ["--line", "7"]);
  assert.equal(getThreadRefArgs(second, [first, second]), undefined);
  assert.deepEqual(getThreadRefArgs(thread({ line: 3 }), []), ["--line", "3"]);
  assert.deepEqual(
    parseCommentDate("2026-12-17 07:23"),
    new Date(2026, 11, 17, 7, 23),
  );
  assert.deepEqual(parseCommentDate("2026-12-17"), new Date(2026, 11, 17));
  assert.equal(parseCommentDate(null), undefined);
  assert.equal(parseCommentDate("soon"), undefined);
});

test("findHighlight counts across lines with spacing ignored", () => {
  const lines = ["Intro.", "", "A wake and a", "wake,  then a wake."];
  // Each time, then the first for one past the last
  for (const [occ, expected] of [
    [0, { startLine: 2, startChar: 11, endLine: 3, endChar: 4 }],
    [1, { startLine: 3, startChar: 12, endLine: 3, endChar: 18 }],
    [5, { startLine: 2, startChar: 11, endLine: 3, endChar: 4 }],
  ] as const) {
    assert.deepEqual(findHighlight(lines, 3, 4, "a  wake", occ), expected);
  }
  assert.equal(findHighlight(lines, 3, 4, "absent", 0), undefined);
  assert.equal(findHighlight(lines, 3, 4, "  ", 0), undefined);
  // Not past the lines given
  assert.equal(findHighlight(lines, 1, 2, "wake", 0), undefined);
});

test("getThreadRange places each kind of thread", () => {
  const lines = [
    "% COMMENT id=a1",
    "%   A:",
    "%     Hm.",
    "Some \\emph{rendered} text here,",
    "and more text.",
  ];
  const anchor = { line: 4, end_line: 5, text: "" };
  // On its highlight, the occ-th time
  const hl = getThreadRange(
    thread({ line: 1, nlines: 3, anchor, highlight: { text: "text", occ: 1 } }),
    lines,
  );
  assert.deepEqual(hl, { startLine: 4, startChar: 9, endLine: 4, endChar: 13 });
  // Rendered text not in the source as is, by its first words
  const rendered = getThreadRange(
    thread({ anchor, highlight: { text: "Some rendered", occ: 0 } }),
    lines,
  );
  assert.equal(textAt(lines, rendered), "Some");
  // The thread itself when what it was on is gone, wherever else that is
  const gone = { text: "text", occ: 0, detached: true };
  for (const a of [anchor, null]) {
    assert.deepEqual(
      getThreadRange(
        thread({ line: 1, nlines: 3, anchor: a, highlight: gone }),
        lines,
      ),
      a
        ? { startLine: 3, startChar: 0, endLine: 4, endChar: 14 }
        : { startLine: 0, startChar: 0, endLine: 2, endChar: 9 },
    );
  }
  // Else the paragraph it's about, or with none below it, the thread
  assert.deepEqual(
    getThreadRange(
      thread({ anchor, highlight: { text: "nowhere", occ: 0 } }),
      lines,
    ),
    { startLine: 3, startChar: 0, endLine: 4, endChar: 14 },
  );
  assert.deepEqual(getThreadRange(thread({ line: 1, nlines: 3 }), lines), {
    startLine: 0,
    startChar: 0,
    endLine: 2,
    endChar: 9,
  });
  // Quarto's marks, on their line
  const qmd = ['Some [!! text][>> Hm.]{#c-1 author="A"} here.'];
  const q = getThreadRange(
    thread({
      line: 1,
      column: 5,
      end_column: 39,
      anchor: { line: 1, end_line: 1, text: "" },
    }),
    qmd,
  );
  assert.equal(textAt(qmd, q), '[!! text][>> Hm.]{#c-1 author="A"}');
});

test("getNewThreadArgs highlights selections that read the same", () => {
  const range = (
    startLine: number,
    startChar: number,
    endLine: number,
    endChar: number,
  ): TextRange => ({ startLine, startChar, endLine, endChar });
  const lines = ["Intro.", "", "A wake and a", "wake, then \\emph{a} wake."];
  for (const [format, r, expected] of [
    // Leading spacing skipped, and spacing across lines made one space
    [
      "latex",
      range(2, 10, 3, 4),
      ["--line", "3", "--column", "11", "--highlight", "a wake"],
    ],
    ["latex", range(3, 0, 4, 0), ["--line", "4", "--column", "0"]],
    // Markup isn't highlighted
    ["latex", range(3, 11, 3, 19), ["--line", "4", "--column", "11"]],
    ["typst", range(3, 11, 3, 19), ["--line", "4", "--column", "11"]],
    [
      "typst",
      range(3, 0, 3, 4),
      ["--line", "4", "--column", "0", "--highlight", "wake"],
    ],
    // Whole lines are the paragraph, not a highlight
    ["markdown", range(2, 0, 2, 12), ["--line", "3", "--column", "0"]],
    // Nothing selected
    ["markdown", range(2, 4, 2, 4), ["--line", "3", "--column", "4"]],
    // Quarto's are on one line
    ["quarto", range(2, 10, 3, 4), ["--line", "3", "--column", "11"]],
    [
      "quarto",
      range(2, 2, 2, 6),
      ["--line", "3", "--column", "2", "--highlight", "wake"],
    ],
  ] as const) {
    assert.deepEqual(
      getNewThreadArgs(format, lines, r),
      expected,
      `${format} ${JSON.stringify(r)}`,
    );
  }
});

// The CLI agrees on where a thread on a selection goes, if one new enough
// to take --column is on PATH
function calkitTakesColumn(): boolean {
  try {
    return execFileSync("calkit", ["new", "comment", "--help"], {
      encoding: "utf8",
      env: { ...process.env, COLUMNS: "200" },
    }).includes("--column");
  } catch {
    return false;
  }
}

test(
  "a thread started on a selection is shown on it",
  { skip: !calkitTakesColumn() && "needs calkit with --column" },
  () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "calkit-comments-"));
    const body = "Intro.\n\nA wake and a\nwake, then a wake.\n";
    // A selection of the second "a wake", in each format
    for (const [name, text, r] of [
      ["doc.tex", body, { startLine: 3, startChar: 11, endChar: 17 }],
      ["doc.typ", body, { startLine: 3, startChar: 11, endChar: 17 }],
      ["doc.md", body, { startLine: 3, startChar: 11, endChar: 17 }],
      [
        "doc.qmd",
        "Use `wake` and wake, or wake.\n",
        { startLine: 0, startChar: 24, endChar: 28 },
      ],
    ] as const) {
      const file = path.join(dir, name);
      fs.writeFileSync(file, text);
      const lines = text.split("\n");
      const selection = { ...r, endLine: r.startLine };
      const format = getCommentFormat(name);
      assert.ok(format);
      const args = getNewThreadArgs(format, lines, selection);
      assert.ok(args.includes("--highlight"), name);
      const ck = (...a: string[]): string =>
        execFileSync("calkit", a, { cwd: dir, encoding: "utf8" });
      ck("new", "comment", name, ...args, "-m", "Hm.", "--author", "A");
      const [listed]: SourceThread[] = JSON.parse(
        ck("list", "comments", name, "--json"),
      );
      const after = fs.readFileSync(file, "utf8").split("\n");
      const shown = textAt(after, getThreadRange(listed, after));
      if (format === "quarto") {
        assert.match(shown, /^\[!! wake\]\[>> Hm\.\]/);
        // Below the front matter Calkit adds to list its filter
        const marked = after.find((l) => l.includes("[!! wake]")) ?? "";
        assert.equal(
          marked.slice(0, listed.column),
          "Use `wake` and wake, or ",
        );
      } else {
        assert.equal(listed.highlight?.occ, 1, name);
        assert.equal(shown, "a wake", name);
        // The second time, not the first, across lines
        assert.equal(getThreadRange(listed, after).startChar, 11, name);
      }
    }
    fs.rmSync(dir, { recursive: true, force: true });
  },
);
