import { describe, expect, it } from "vitest"

import {
  addComment,
  commentDate,
  editComment,
  findComment,
  markChanges,
  newCommentId,
  orderAttributes,
  parseComments,
  renderComment,
} from "./quartoComments"

// Rendered by `QuartoComment.render` in calkit/quarto.py, so the two agree
const RENDERED =
  '[!! the wake recovers][>> Is \\[this\\] right?]{#c-0a1b2c3d author="A. Reviewer" email="a.reviewer@uni.edu" date="2026-09-06 08:44" resolved="true" issue="https://github.com/o/p/issues/7"}[>> Reply: \\"yes\\".]{reply-to="c-0a1b2c3d" author="Person, Other" extra="y"}'

describe("quarto comments", () => {
  it("parses and renders the schema as calkit does", () => {
    const text = `---\ntitle: "[>> not one]"\n---\n\nSo ${RENDERED} fast.\n`
    const [t] = parseComments(text)
    expect([t.line, t.id, t.highlight, t.resolved]).toEqual([
      5,
      "c-0a1b2c3d",
      "the wake recovers",
      true,
    ])
    expect(t.attrs).toEqual([["issue", "https://github.com/o/p/issues/7"]])
    expect(t.entries).toEqual([
      {
        author: "A. Reviewer",
        email: "a.reviewer@uni.edu",
        date: "2026-09-06 08:44",
        text: "Is [this] right?",
        attrs: [],
      },
      {
        author: "Person, Other",
        email: null,
        date: null,
        text: 'Reply: "yes".',
        attrs: [["extra", "y"]],
      },
    ])
    expect(text.split("\n")[4].slice(t.start, t.end)).toBe(RENDERED)
    expect(renderComment(t)).toBe(RENDERED)
  })

  it("finds every form, outside code", () => {
    const text = [
      "Bare [>> a note] and [>> done]{#c-00000001 resolved=true}.",
      '[x]{.quarto-edit-comment author="X"}, [kept]{.quarto-highlight},',
      "[a link](u), `[>> code]`, [!! lone], and [>> nested [b]].",
      "```",
      "[>> fenced]",
      "```",
      '[>> stray]{reply-to="c-gone"}',
    ].join("\n")
    const threads = parseComments(text)
    expect(
      threads.map((t) => [t.line, t.id, t.resolved, t.entries[0].text]),
    ).toEqual([
      [1, null, false, "a note"],
      [1, "c-00000001", true, "done"],
      [2, null, false, "x"],
      [3, null, false, "nested [b]"],
      [7, null, false, "stray"],
    ])
    expect(threads[2].entries[0].author).toBe("X")
    expect(threads[4].attrs).toEqual([["reply-to", "c-gone"]])
    expect(findComment(text, { id: "00000001" })?.entries[0].text).toBe("done")
    expect(findComment(text, { line: 2 })?.entries[0].text).toBe("x")
    expect(findComment(text, { id: "nope" })).toBe(null)
  })

  it("adds, edits, and deletes threads", () => {
    const doc =
      "# Intro {#sec-a}\n\n::: {.note}\nSome text here,\nand more text.\n"
    const entry = { author: "Me", email: null, date: null, attrs: [] }
    const base = { highlight: null, resolved: false, attrs: [] }
    const one = addComment(doc, 1, {
      ...base,
      id: "c-0000beef",
      entries: [{ ...entry, text: "Why?" }],
    })
    expect(one.text.split("\n")[0]).toBe(
      '# Intro[>> Why?]{#c-0000beef author="Me"} {#sec-a}',
    )
    expect([one.thread.line, one.thread.start]).toEqual([1, 7])
    const two = addComment(doc, 2, {
      ...base,
      id: null,
      entries: [{ ...entry, text: "Hm." }],
    })
    expect(two.text.split("\n").slice(4, 6)).toEqual([
      "and more text.",
      '[>> Hm.]{author="Me"}',
    ])
    const three = addComment(
      doc,
      3,
      {
        ...base,
        highlight: "text",
        id: null,
        entries: [{ ...entry, text: "Which?" }],
      },
      1,
    )
    expect(three.text.split("\n")[4]).toBe(
      'and more [!! text][>> Which?]{author="Me"}.',
    )
    expect(() =>
      addComment(doc, 99, {
        ...base,
        id: null,
        entries: [{ ...entry, text: "x" }],
      }),
    ).toThrow()
    expect(() =>
      addComment(doc, 3, {
        ...base,
        highlight: "absent",
        id: null,
        entries: [{ ...entry, text: "x" }],
      }),
    ).toThrow()
    // Never inside code, links' targets, shortcodes, tables, or math, a
    // list item being a paragraph, and text with a backtick kept whole, as
    // calkit does
    const cases: [string, number, string | null, string, string][] = [
      [
        "Use `alpha` and alpha.",
        1,
        "alpha",
        "x",
        'Use `alpha` and [!! alpha][>> x]{author="Me"}.',
      ],
      [
        "See [it](https://x.org/alpha) alpha.",
        1,
        "alpha",
        "x",
        'See [it](https://x.org/alpha) [!! alpha][>> x]{author="Me"}.',
      ],
      [
        "Got {{< ckvalue r/fit.json a >}} from the fit.",
        1,
        "fit",
        "x",
        'Got {{< ckvalue r/fit.json a >}} from the [!! fit][>> x]{author="Me"}.',
      ],
      [
        "| 1 | 2 |\n\nText.",
        1,
        null,
        "x",
        '| 1 | 2 |\n\nText.\n[>> x]{author="Me"}',
      ],
      [
        "$$\nE = mc^2\n$$\n\nText.",
        2,
        null,
        "x",
        '$$\nE = mc^2\n$$\n\nText.\n[>> x]{author="Me"}',
      ],
      ["- one\n- two", 1, null, "x", '- one\n  [>> x]{author="Me"}\n- two'],
      [
        "Run `ls` now.",
        1,
        null,
        "Not ` here",
        'Run `ls` now.\n[>> Not \u02cb here]{author="Me"}',
      ],
      // Markup in the text is escaped, so it can't break the document
      [
        "Text.",
        1,
        null,
        'Is $x$ {a} **b** "c" <i> @fig-a ~d~ ^e^ | f_g?',
        'Text.\n[>> Is \\$x\\$ \\{a\\} \\*\\*b\\*\\* \\"c\\" \\<i\\> \\@fig-a \\~d\\~ \\^e\\^ \\| f\\_g?]{author="Me"}',
      ],
      // A figure stays one, with the thread in a paragraph of its own
      [
        "![A fit.](fit.png){#fig-a}\n\nNext.",
        1,
        null,
        "x",
        '![A fit.](fit.png){#fig-a}\n\n[>> x]{author="Me"}\n\nNext.',
      ],
      [
        "Intro.\n\n![A fit.](fit.png)",
        3,
        null,
        "x",
        'Intro.\n\n![A fit.](fit.png)\n\n[>> x]{author="Me"}',
      ],
    ]
    for (const [d, line, highlight, msg, expected] of cases) {
      const out = addComment(d, line, {
        ...base,
        highlight,
        id: null,
        entries: [{ ...entry, text: msg }],
      }).text
      expect(out).toBe(expected)
      // As written, but for backticks
      expect(parseComments(out)[0].entries[0].text).toBe(
        msg.replace(/`/g, "\u02cb"),
      )
    }
    // A reply gives a thread without an ID one, and resolving keeps it
    const [t] = parseComments(three.text)
    const replied = editComment(three.text, t, (x) => ({
      ...x,
      resolved: true,
      entries: [...x.entries, { ...entry, author: "You", text: "That one." }],
    }))
    const [r] = parseComments(replied)
    expect(r.id).toMatch(/^c-[0-9a-f]{8}$/)
    expect([r.resolved, r.entries.map((e) => e.text)]).toEqual([
      true,
      ["Which?", "That one."],
    ])
    // Deleting keeps the highlighted text, without a doubled space
    expect(editComment(replied, r, null)).toBe(doc)
    const spaced = "Some [>> note]{#c-1} words and [>> end]{#c-2}."
    const [a, b] = parseComments(spaced)
    expect(editComment(spaced, a, null)).toBe("Some words and [>> end]{#c-2}.")
    expect(editComment(spaced, b, null)).toBe("Some [>> note]{#c-1} words and.")
  })

  it("makes IDs and dates as the schema writes them", () => {
    expect(newCommentId()).toMatch(/^c-[0-9a-f]{8}$/)
    expect(commentDate(new Date("2026-09-06T08:44:30Z"))).toBe(
      "2026-09-06 08:44",
    )
  })
  it("keeps names from running code and replies from breaking blocks", () => {
    // By a backtick or a shortcode, however many braces it's given
    const named = renderComment({
      id: "c-1",
      highlight: null,
      resolved: false,
      attrs: [],
      entries: [
        {
          author: "`r 1` {{{< env HOME >}} {{{{x",
          email: null,
          date: null,
          text: "x",
          attrs: [],
        },
      ],
      line: 1,
      start: 0,
      end: 0,
    })
    expect(named).not.toContain("`")
    expect(named).not.toContain("{{")
    // A table's row, or a heading that's underlined, keeps a reply on
    // its thread's line
    for (const doc of [
      'a | b [>> Why?]{#c-1 author="A"}\n--|--\n1 | 2\n',
      'Head [>> Why?]{#c-1 author="A"}\n====\n\nText.\n',
    ]) {
      const thread = findComment(doc, { id: "c-1" })
      expect(thread).not.toBeNull()
      const out = editComment(
        doc,
        thread as NonNullable<typeof thread>,
        (t) => ({
          ...t,
          entries: [
            ...t.entries,
            { author: "B", email: null, date: null, text: "Yes.", attrs: [] },
          ],
        }),
      )
      expect(out.split("\n")[0]).toMatch(
        /\[>> Why\?\]\{#c-1 author="A"\}\[>> Yes\.\]\{reply-to="c-1" author="B"\}$/,
      )
    }
  })

  it("orders attributes as Quarto 2 requires", () => {
    const cases: [string, string][] = [
      [
        '::: {.ckfigure src="figures/peaks.svg" #fig-peaks width="70%"}',
        '::: {#fig-peaks .ckfigure src="figures/peaks.svg" width="70%"}',
      ],
      ["## Methods {.unnumbered #sec-m}", "## Methods {#sec-m .unnumbered}"],
      ["[span]{x=1 .a}", "[span]{.a x=1}"],
      // Already in order, or not attributes, it's left as written
      [
        '::: {#fig-a .ckfigure src="a.svg"}',
        '::: {#fig-a .ckfigure src="a.svg"}',
      ],
      [
        "$\\frac{a}{b}$ and {{< ckvalue r x >}}",
        "$\\frac{a}{b}$ and {{< ckvalue r x >}}",
      ],
      ["See `{.a #b}` here.", "See `{.a #b}` here."],
      [
        "```{.python #lst-a}\n{x=1 .a}\n```",
        "```{.python #lst-a}\n{x=1 .a}\n```",
      ],
      [
        '---\ntitle: "{x=1 .a}"\n---\n{x=1 .a}',
        '---\ntitle: "{x=1 .a}"\n---\n{.a x=1}',
      ],
    ]
    for (const [src, expected] of cases) {
      expect(orderAttributes(src)).toBe(expected)
    }
  })
})

describe("markChanges", () => {
  it("writes changed words as insert and delete marks where they can go", () => {
    const text = [
      "---",
      "title: New title",
      "---",
      "",
      "# The new heading",
      "",
      "The wake recovers quickly, as `code now` shows.",
      "A whole new line.",
      "",
      "- An item, changed",
      "",
      "```python",
      "x = 2",
      "```",
      "",
      "See [the docs](https://new.example.com) here.",
    ].join("\n")
    const marked = markChanges(text, [
      // In front matter, so left as changed
      {
        newStart: 2,
        oldLines: ["title: Old title"],
        newLines: ["title: New title"],
      },
      {
        newStart: 5,
        oldLines: ["# The old heading"],
        newLines: ["# The new heading"],
      },
      {
        newStart: 7,
        oldLines: ["The wake recovers slowly, as `code now` shows."],
        newLines: ["The wake recovers quickly, as `code now` shows."],
      },
      { newStart: 8, oldLines: [], newLines: ["A whole new line."] },
      {
        newStart: 10,
        oldLines: ["- An item"],
        newLines: ["- An item, changed"],
      },
      // In code, and in a link's target
      { newStart: 13, oldLines: ["x = 1"], newLines: ["x = 2"] },
      {
        newStart: 16,
        oldLines: ["See [the docs](https://old.example.com) here."],
        newLines: ["See [the docs](https://new.example.com) here."],
      },
      // Not the line that's there, e.g., changed since
      { newStart: 9, oldLines: ["a"], newLines: ["b"] },
    ]).split("\n")
    expect(marked[1]).toBe("title: New title")
    expect(marked[4]).toBe("# The [-- old][++ new] heading")
    expect(marked[6]).toBe(
      "The wake recovers [-- slowly,][++ quickly,] as `code now` shows.",
    )
    expect(marked[7]).toBe("[++ A whole new line.]")
    expect(marked[9]).toBe("- An [-- item][++ item, changed]")
    expect(marked[12]).toBe("x = 2")
    expect(marked[15]).toBe("See [the docs](https://new.example.com) here.")
    expect(marked[8]).toBe("")
  })
})
