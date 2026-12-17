import { describe, expect, it } from "vitest"

import {
  DOCUMENT_COMMENTS_HEADING,
  addComment,
  addDocumentComment,
  commentDate,
  editComment,
  getTypstRawFlags,
  markdownBlockStart,
  newCommentId,
  paragraphStart,
  parseComments,
  renderComment,
} from "./latexComments"

// Rendered by `TexComment.render` in calkit/latex.py, so the two agree
const RENDERED = [
  "% COMMENT id=0a1b2c3d resolved=true issue=https://github.com/o/p/issues/7",
  '%   highlight={text: "a \\"b\\", c", occ: 2} origin={tool: "x", v: 2}',
  "%   A. Reviewer <a.reviewer@uni.edu> (2026-09-06 08:44):",
  "%     This well-known result is quite reasonable, but the comparison with the",
  "%     state-of-the-art methods needs This well-known result is quite",
  "%     reasonable, but the comparison with the state-of-the-art methods needs",
  "%   Person, Other:",
  "%     Reply: yes.",
]

describe("latex comments", () => {
  it("parses and renders the schema as calkit does", () => {
    const [t] = parseComments(["Text before.", ...RENDERED, "A paragraph."])
    expect(t.lineno).toBe(2)
    expect(t.nlines).toBe(RENDERED.length)
    expect([t.id, t.issue, t.resolved, t.highlight, t.occ]).toEqual([
      "0a1b2c3d",
      "https://github.com/o/p/issues/7",
      true,
      'a "b", c',
      2,
    ])
    expect(t.attrs).toEqual([["origin", '{tool: "x", v: 2}']])
    expect(t.entries.map((e) => e.author)).toEqual([
      "A. Reviewer",
      "Person, Other",
    ])
    expect(t.entries[0].email).toBe("a.reviewer@uni.edu")
    expect(t.entries[0].date).toBe("2026-09-06 08:44")
    expect(t.entries[1].text).toBe("Reply: yes.")
    expect(renderComment(t)).toEqual(RENDERED)
    // Hyphens and long words wrap only at spaces, so they read back whole
    const long = `Rename it to ${"some-very-long-hyphenated-name-".repeat(4)}x.`
    const wrapped = { ...t, entries: [{ ...t.entries[0], text: long }] }
    expect(parseComments(renderComment(wrapped))[0].entries[0].text).toBe(long)
    // The plainest thread, a bare highlight, and a header on two lines
    const [plain, bare, split] = parseComments([
      "% COMMENT",
      "%   T. Author:",
      "%     Is this right?",
      "x",
      '% COMMENT highlight="something"',
      "%   A:",
      "%     Hi.",
      "y",
      "% COMMENT resolved=false",
      '%   highlight={text: "something", occ: 0}',
      "%   Someone <s@x.org>:",
      "%     A comment.",
    ])
    expect(renderComment(plain)).toEqual([
      "% COMMENT",
      "%   T. Author:",
      "%     Is this right?",
    ])
    expect([plain.id, plain.resolved, plain.highlight]).toEqual([
      null,
      false,
      null,
    ])
    expect(bare.highlight).toBe("something")
    expect([split.highlight, split.occ, split.resolved]).toEqual([
      "something",
      0,
      false,
    ])
    // A block with no messages isn't a thread
    expect(parseComments(["% COMMENT", "Text."])).toEqual([])
  })

  it("adds, edits, and removes threads above paragraphs", () => {
    const lines = [
      "\\section{Intro}",
      "",
      "% COMMENT id=11111111",
      "%   A:",
      "%     First.",
      "The first line",
      "and the second.",
      "",
      "Another paragraph.",
    ]
    // At or after a line, from where its paragraph starts
    expect(paragraphStart(lines, 7)).toBe(6)
    expect(paragraphStart(lines, 2)).toBe(6)
    expect(paragraphStart(lines, 8)).toBe(9)
    expect(paragraphStart(lines, 10)).toBeNull()
    const entry = { author: "B", email: "b@x.org", date: "2026-10-09 12:00" }
    const added = addComment(lines, 7, {
      entries: [{ ...entry, text: "Second." }],
      highlight: "second",
      occ: 0,
      resolved: false,
      id: "22222222",
      issue: null,
      attrs: [],
    })
    // Below the thread already there
    const threads = parseComments(added)
    expect(threads.map((t) => t.id)).toEqual(["11111111", "22222222"])
    expect(added[threads[1].lineno - 1 + threads[1].nlines]).toBe(
      "The first line",
    )
    // Replying and resolving rewrite the block in place
    const replied = editComment(added, threads[1], (t) => ({
      ...t,
      resolved: true,
      entries: [...t.entries, { ...entry, text: "Done." }],
    }))
    const [, second] = parseComments(replied)
    expect(second.resolved).toBe(true)
    expect(second.entries.map((e) => e.text)).toEqual(["Second.", "Done."])
    expect(replied.slice(-4)).toEqual(added.slice(-4))
    // A thread without an ID gets one when it's edited
    const [noId] = parseComments(["% COMMENT", "%   A:", "%     Hi.", "x"])
    const [given] = parseComments(
      editComment(["% COMMENT", "%   A:", "%     Hi.", "x"], noId, (t) => t),
    )
    expect(given.id).toMatch(/^[0-9a-f]{8}$/)
    // Removing takes out the block and nothing else
    expect(editComment(added, threads[1], null)).toEqual(lines)
    expect(() =>
      addComment(["% only a comment"], 1, {
        entries: [],
        highlight: null,
        occ: 0,
        resolved: false,
        id: null,
        issue: null,
        attrs: [],
      }),
    ).toThrow()
  })

  it("parses, renders, and adds Markdown threads as calkit does", () => {
    // Rendered by `TexComment.render(markdown=True)` in calkit/latex.py
    const rendered = [
      "<!-- COMMENT id=0a1b2c3d resolved=true issue=https://github.com/o/p/issues/7",
      '  highlight={text: "a \\"b\\", c", occ: 2} origin={tool: "x", v: 2}',
      "  A. Reviewer <a.reviewer@uni.edu> (2026-09-06 08:44):",
      "    This well-known result -- > is quite reasonable, but the comparison with",
      "    the state-of-the-art methods needs work.",
      "  Person, Other:",
      "    Reply: yes.",
      "-->",
    ]
    const [t] = parseComments(["Text before.", ...rendered, "A paragraph."])
    expect([t.lineno, t.nlines, t.markdown]).toEqual([2, rendered.length, true])
    expect([t.id, t.issue, t.resolved, t.highlight, t.occ]).toEqual([
      "0a1b2c3d",
      "https://github.com/o/p/issues/7",
      true,
      'a "b", c',
      2,
    ])
    expect(t.attrs).toEqual([["origin", '{tool: "x", v: 2}']])
    expect(t.entries.map((e) => [e.author, e.email, e.date])).toEqual([
      ["A. Reviewer", "a.reviewer@uni.edu", "2026-09-06 08:44"],
      ["Person, Other", null, null],
    ])
    expect(renderComment(t)).toEqual(rendered)
    // What would close the HTML comment early is broken up
    expect(
      renderComment({
        ...t,
        attrs: [],
        entries: [
          {
            author: "A. Reviewer",
            email: "a.reviewer@uni.edu",
            date: "2026-09-06 08:44",
            text: "This well-known result --> is quite reasonable, but the comparison with the state-of-the-art methods needs work.",
          },
          {
            author: "Person, Other",
            email: null,
            date: null,
            text: "Reply: yes.",
          },
        ],
      }).slice(2, 5),
    ).toEqual(rendered.slice(2, 5))
    // Ones in fenced code are only shown, and an unclosed one isn't a thread
    const doc = [
      "---",
      "title: T",
      "---",
      "",
      "# Exponential decay",
      "",
      "<!-- COMMENT id=11111111",
      "  A:",
      "    First.",
      "-->",
      "The measurements decay",
      "at a rate.",
      "",
      "```python",
      "<!-- COMMENT id=99999999",
      "  A:",
      "    Example.",
      "-->",
      "x = 1",
      "```",
      "",
      ":::{ckfigure} figures/fit.svg",
      ":label: fig-fit",
      "",
      "The caption.",
      ":::",
      "",
    ]
    expect(
      parseComments(doc).map((c) => [c.id, c.lineno, c.nlines, c.markdown]),
    ).toEqual([["11111111", 7, 4, true]])
    expect(parseComments(["<!-- COMMENT", "  A:", "    Hi."])).toEqual([])
    // Where calkit puts a new thread: above the block at or after a line,
    // a heading being its own, below threads already there; a MyST
    // directive is one block, and front matter is none
    expect(
      [1, 5, 6, 12, 13, 23, 25].map((n) => markdownBlockStart(doc, n)),
    ).toEqual([5, 5, 11, 11, 14, 22, 22])
    expect(markdownBlockStart(doc, 27)).toBeNull()
    const added = addComment(doc, 6, {
      entries: [
        {
          author: "B",
          email: "b@x.org",
          date: "2026-10-09 12:00",
          text: "Second.",
        },
      ],
      highlight: "decay",
      occ: 0,
      resolved: false,
      id: "22222222",
      issue: null,
      attrs: [],
      markdown: true,
    })
    expect(added.slice(9, 16)).toEqual([
      "-->",
      '<!-- COMMENT id=22222222 highlight={text: "decay"}',
      "  B <b@x.org> (2026-10-09 12:00):",
      "    Second.",
      "-->",
      "The measurements decay",
      "at a rate.",
    ])
    const threads = parseComments(added)
    expect(threads.map((c) => c.id)).toEqual(["11111111", "22222222"])
    // Edits keep it Markdown, and removing takes out only it
    const replied = editComment(added, threads[1], (c) => ({
      ...c,
      resolved: true,
    }))
    expect(replied[10]).toBe(
      '<!-- COMMENT id=22222222 resolved=true highlight={text: "decay"}',
    )
    expect(editComment(added, threads[1], null)).toEqual(doc)
    // Front matter is left whole, with threads only below it
    const fm = ["---", "title: T", "---", "", "Text."]
    const thread = {
      entries: [{ author: "A", email: null, date: null, text: "Hm." }],
      highlight: null,
      occ: 0,
      resolved: false,
      id: "33333333",
      issue: null,
      attrs: [],
      markdown: true,
    }
    expect(() => addComment(fm, 2, thread)).toThrow("Front matter")
    expect(addComment(["---", "title: T", "---", "Text."], 4, thread)[3]).toBe(
      "<!-- COMMENT id=33333333",
    )
    expect(addComment(fm, 5, thread).slice(0, 5)).toEqual([
      "---",
      "title: T",
      "---",
      "",
      "<!-- COMMENT id=33333333",
    ])
  })

  it("parses, renders, and adds Typst threads as calkit does", () => {
    // Rendered by `TexComment.render(typst=True)` in calkit/latex.py
    const rendered = RENDERED.map((l) =>
      l.replace(/^% COMMENT/, "// COMMENT").replace(/^%/, "//"),
    )
    const [t] = parseComments(["Text before.", "", ...rendered, "A line."])
    expect([t.lineno, t.nlines, t.typst]).toEqual([3, rendered.length, true])
    expect(renderComment(t)).toEqual(rendered)
    // Above the paragraph, not a heading right before it, nor setup
    const lines = ['#import "calkit.typ": *', "= Intro", "Some text", "here."]
    const thread = {
      entries: [{ author: "B", email: null, date: null, text: "Hm." }],
      highlight: null,
      occ: 0,
      resolved: false,
      id: "n1",
      issue: null,
      attrs: [],
      typst: true,
    }
    expect(paragraphStart(lines, 4, true)).toBe(3)
    expect(addComment(lines, 4, thread).slice(2, 6)).toEqual([
      "// COMMENT id=n1",
      "//   B:",
      "//     Hm.",
      "Some text",
    ])
  })

  it("skips Typst raw text and keeps each format's threads", () => {
    // The same lines as test_flatten in calkit/tests/test_latex.py
    const raw = [
      "Before:",
      "````md",
      "// COMMENT id=fake",
      "//   Ann:",
      "//     Shown, not a thread.",
      "",
      "= Not a heading ```",
      "````",
      "after.",
      "",
      "// COMMENT id=real",
      "//   Bob:",
      "//     A thread.",
      "Last `inline ``` and `` paragraph.",
      "",
    ]
    expect(getTypstRawFlags(raw).slice(0, 9)).toEqual([
      false,
      false,
      true,
      true,
      true,
      true,
      true,
      true,
      false,
    ])
    expect(parseComments(raw, "a.typ").map((t) => t.id)).toEqual(["real"])
    // A raw block is in the paragraph it starts in, even across a blank
    // line, from anywhere in it
    for (const line of [1, 4, 6, 9])
      expect(paragraphStart(raw, line, true)).toBe(1)
    expect(paragraphStart(raw, 10, true)).toBe(14)
    const mixed = [
      "% COMMENT id=tex",
      "%   Ann:",
      "%     LaTeX.",
      "// COMMENT id=typ",
      "//   Ann:",
      "//     Typst.",
      "<!-- COMMENT id=md",
      "  Ann:",
      "    Markdown.",
      "-->",
    ]
    const ids = (path?: string) => parseComments(mixed, path).map((t) => t.id)
    expect(ids("a.tex")).toEqual(["tex"])
    expect(ids("a.typ")).toEqual(["typ"])
    expect(ids("a.md")).toEqual(["md"])
    expect(ids("a.markdown")).toEqual(["md"])
    expect(ids()).toEqual(["tex", "typ", "md"])
  })

  it("adds whole-document threads to their block, wherever it is", () => {
    const thread = (text: string, flags: object) => ({
      entries: [{ author: "A", email: null, date: null, text }],
      highlight: null,
      occ: 0,
      resolved: false,
      id: newCommentId(),
      issue: null,
      attrs: [],
      ...flags,
    })
    for (const [ext, flags, body, start, prefix] of [
      [".tex", {}, ["\\section{A}", "Text."], 0, "% "],
      [
        ".tex",
        {},
        ["\\documentclass{article}", "\\begin{document}", "A."],
        2,
        "% ",
      ],
      [".typ", { typst: true }, ["= A", "Text."], 0, "// "],
      [
        ".md",
        { markdown: true },
        ["---", "title: A", "---", "Text."],
        3,
        "<!-- ",
      ],
    ] as const) {
      const lines = addDocumentComment([...body], thread("First", flags))
      const heading = lines[start]
      expect(heading.startsWith(prefix)).toBe(true)
      expect(heading).toContain(DOCUMENT_COMMENTS_HEADING)
      expect(lines.slice(0, start)).toEqual(body.slice(0, start))
      expect(lines.slice(-body.length + start)).toEqual(body.slice(start))
      // Moved to the end, the block still gets the next one
      const [first] = parseComments(lines, `a${ext}`)
      const block = lines.slice(
        first.lineno - 1,
        first.lineno - 1 + first.nlines,
      )
      const moved = [...body, "", heading, ...block]
      const after = addDocumentComment(moved, thread("Second", flags))
      const found = parseComments(after, `a${ext}`)
      expect(found.map((t) => t.entries[0].text)).toEqual(["First", "Second"])
      expect(after.filter((l) => l === heading)).toHaveLength(1)
      expect(found[1].lineno).toBe(found[0].lineno + found[0].nlines)
    }
  })

  it("makes IDs and dates as the schema writes them", () => {
    expect(newCommentId()).toMatch(/^[0-9a-f]{8}$/)
    expect(commentDate(new Date("2026-10-09T17:05:59Z"))).toBe(
      "2026-10-09 17:05",
    )
  })
})
