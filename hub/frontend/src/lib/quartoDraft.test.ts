import { describe, expect, it } from "vitest"

import {
  UNREAD_NOTE,
  dropFrontMatterFiles,
  replaceInDraft,
  shieldBlocks,
  shieldLatex,
  toDraft,
  wrapMathEnvironments,
} from "./quartoDraft"

describe("replaceInDraft", () => {
  it("keeps where each line came from", () => {
    const draft = toDraft("a\nB1\nB2\nc\nD\ne")
    expect(draft.lines).toEqual([1, 2, 3, 4, 5, 6])
    // Two lines made one, and one made three
    const out = replaceInDraft(draft, /^B1\nB2$|^D$/gm, (match) =>
      match === "D" ? "x\ny\nz" : "b",
    )
    expect(out.text).toBe("a\nb\nc\nx\ny\nz\ne")
    expect(out.lines).toEqual([1, 3, 4, 5, 5, 5, 6])
    // Again, on what that gave, still by the first source's lines
    const again = replaceInDraft(out, /^c$/gm, () => "c1\nc2")
    expect(again.text.split("\n")).toHaveLength(again.lines.length)
    expect(again.lines).toEqual([1, 3, 4, 4, 5, 5, 5, 6])
    // Groups are passed as String.replace passes them, and no match
    // changes nothing
    const grouped = replaceInDraft(toDraft("k=v"), /(\w)=(\w)/g, (_, k, v) =>
      [v, k].join("="),
    )
    expect(grouped).toEqual({ text: "v=k", lines: [1] })
    expect(replaceInDraft(draft, /nope/g, () => "")).toEqual(draft)
  })
})

describe("wrapMathEnvironments", () => {
  it("writes LaTeX math environments as display math", () => {
    const text = [
      "Text.",
      "",
      "\\begin{align}",
      "a &= b \\label{eq:a} \\\\",
      "c &= d",
      "\\end{align}",
      "",
      "\\begin{equation*} E = mc^2 \\end{equation*}",
      "",
      "$$",
      "\\begin{aligned}",
      "x",
      "\\end{aligned}",
      "$$",
      "",
      "```",
      "\\begin{align}",
      "\\end{align}",
      "```",
      "",
      "\\begin{table}",
      "\\end{table}",
      "",
      "\\begin{gather}",
      "never closed",
    ].join("\n")
    const out = wrapMathEnvironments(text).split("\n")
    expect(out).toHaveLength(text.split("\n").length)
    expect(out.slice(2, 6)).toEqual([
      "$$\\begin{align}",
      "a &= b \\label{eq:a} \\\\",
      "c &= d",
      "\\end{align}$$",
    ])
    expect(out[7]).toBe("$$\\begin{equation*} E = mc^2 \\end{equation*}$$")
    // In display math or code already, not math, or not closed: as it was
    expect(out.slice(9)).toEqual(text.split("\n").slice(9))
  })
})

describe("shieldBlocks", () => {
  it("shows picked paragraphs as written", () => {
    const draft = toDraft("One.\n\n\\foo{a}\n``` b\n\nThree.\n")
    const { draft: out, shielded } = shieldBlocks(
      draft,
      (b) => b.first <= 4 && b.last >= 4,
    )
    expect(out.text).toBe(
      [
        "One.",
        "",
        UNREAD_NOTE,
        "",
        "````",
        "\\foo{a}",
        "``` b",
        "````",
        "",
        "Three.",
        "",
      ].join("\n"),
    )
    expect(out.lines).toEqual([1, 2, 3, 3, 3, 3, 4, 4, 5, 6, 7])
    expect(shielded).toEqual([{ line: 3, text: "\\foo{a}\n``` b" }])
    // Not again, even if picked, and nothing picked changes nothing
    const again = shieldBlocks(out, () => true)
    expect(again.shielded.map((s) => s.text)).toEqual(["One.", "Three."])
    expect(again.draft.text).toContain("````\n\\foo{a}\n``` b\n````")
    expect(shieldBlocks(draft, () => false)).toEqual({ draft, shielded: [] })
  })
})

describe("shieldLatex", () => {
  it("shows raw LaTeX as written", () => {
    const draft = toDraft(
      [
        "See \\ref{fig:a} and \\textbf{bold \\emph{it}}, not $\\frac{a}{b}$",
        "or `\\ref{x}`, {{< pagebreak >}}, [x]{.mark}, or \\newpage.",
        "",
        "\\begin{table}[h]",
        "",
        "\\caption{A}",
        "\\end{table}",
        "",
        "$$\\begin{align}",
        "\\frac{a}{b}",
        "\\end{align}$$",
        "",
        "```",
        "\\begin{frame}",
        "\\end{frame}",
        "```",
        "\\begin{frame}",
        "Text.",
        "\\begin{center}",
        "\\end{center}",
        "More.",
      ].join("\n"),
    )
    const out = shieldLatex(draft)
    const text = out.text.split("\n")
    expect(text.slice(0, 2)).toEqual([
      "See `\\ref{fig:a}` and `\\textbf{bold \\emph{it}}`, not $\\frac{a}{b}$",
      "or `\\ref{x}`, {{< pagebreak >}}, [x]{.mark}, or \\newpage.",
    ])
    // An environment, blank lines and all, in one block
    expect(text.slice(3, 11)).toEqual([
      UNREAD_NOTE,
      "",
      "````",
      "\\begin{table}[h]",
      "",
      "\\caption{A}",
      "\\end{table}",
      "````",
    ])
    expect(out.lines.slice(3, 11)).toEqual([4, 4, 4, 4, 5, 6, 7, 7])
    // Math and code as they were, and one never closed as inline code
    expect(text.slice(12, 19)).toEqual(draft.text.split("\n").slice(8, 15))
    expect(text[20]).toBe("`\\begin{frame}`")
    // Set apart from text right above or below it
    expect(text.slice(21)).toEqual([
      "Text.",
      "",
      UNREAD_NOTE,
      "",
      "````",
      "\\begin{center}",
      "\\end{center}",
      "````",
      "",
      "More.",
    ])
    expect(out.lines.slice(21)).toEqual([
      18, 19, 19, 19, 19, 19, 20, 20, 20, 21,
    ])
    expect(text).toHaveLength(out.lines.length)
    // Nothing to show that way changes nothing
    const plain = toDraft("# Title\n\nText with $x^{2}$.\n")
    expect(shieldLatex(plain)).toEqual(plain)
  })
})

describe("dropFrontMatterFiles", () => {
  it("leaves out front matter lines naming the files given", () => {
    const draft = toDraft(
      [
        "---",
        "title: A",
        "bibliography: ../refs.bib",
        'csl: "style.csl"',
        "format:",
        "  html:",
        "    css: a.css",
        "---",
        "",
        "bibliography: ../refs.bib",
      ].join("\n"),
    )
    const out = dropFrontMatterFiles(draft, (name) =>
      ["../refs.bib", "style.csl"].includes(name),
    )
    expect(out.dropped).toEqual([
      { line: 3, name: "../refs.bib" },
      { line: 4, name: "style.csl" },
    ])
    expect(out.draft.text.split("\n")).toEqual([
      "---",
      "title: A",
      "",
      "",
      "format:",
      "  html:",
      "    css: a.css",
      "---",
      "",
      "bibliography: ../refs.bib",
    ])
    expect(out.draft.lines).toEqual(draft.lines)
    // One of a list, then the last of it, which takes its key along
    const listed = toDraft("---\nbibliography:\n  - a.bib\n  - b.bib\n---\n")
    const one = dropFrontMatterFiles(listed, (name) => ["a.bib"].includes(name))
    expect(one.draft.text).toBe("---\nbibliography:\n\n  - b.bib\n---\n")
    const both = dropFrontMatterFiles(listed, (name) =>
      ["a.bib", "b.bib"].includes(name),
    )
    expect(both.draft.text).toBe("---\n\n\n\n---\n")
    expect(both.dropped.map((d) => d.line)).toEqual([3, 4])
    // One of a flow list, on one line or more, then all of it, and one
    // with a comment after it, quoted or not
    const flow = toDraft(
      [
        "---",
        "title: [Draft] A # 1",
        'bibliography: [a.bib, "b.bib"] # ours',
        "csl: [c.csl,",
        "  d.csl]",
        "nocite: e.bib # all",
        'other: "f.bib" # too',
        "---",
        "",
      ].join("\n"),
    )
    const some = dropFrontMatterFiles(flow, (name) =>
      ["b.bib", "c.csl", "e.bib", "f.bib"].includes(name),
    )
    expect(some.draft.text.split("\n")).toEqual([
      "---",
      "title: [Draft] A # 1",
      "bibliography: [a.bib]",
      "csl: [d.csl]",
      "",
      "",
      "",
      "---",
      "",
    ])
    expect(some.dropped).toEqual([
      { line: 3, name: "b.bib" },
      { line: 4, name: "c.csl" },
      { line: 6, name: "e.bib" },
      { line: 7, name: "f.bib" },
    ])
    const all = dropFrontMatterFiles(flow, (name) => /\.(bib|csl)$/.test(name))
    expect(all.draft.text.split("\n").slice(1, 7)).toEqual([
      "title: [Draft] A # 1",
      "",
      "",
      "",
      "",
      "",
    ])
    expect(all.draft.lines).toEqual(flow.lines)
    // All of a list that can't be written again exactly, e.g., with a comma
    // in a name, and none of one that never closes
    const odd = toDraft(
      '---\ncsl: ["my, style.csl", c.csl]\nbibliography: [c.csl,\ntitle: T\n---\n',
    )
    const rough = dropFrontMatterFiles(odd, (name) => name === "c.csl")
    expect(rough.draft.text).toBe(
      "---\n\nbibliography: [c.csl,\ntitle: T\n---\n",
    )
    expect(rough.dropped).toEqual([{ line: 2, name: "c.csl" }])
    // None named, or no front matter, changes nothing
    expect(
      dropFrontMatterFiles(draft, (name) => ["x.bib"].includes(name)).draft,
    ).toBe(draft)
    const bare = toDraft("bibliography: a.bib\n")
    expect(
      dropFrontMatterFiles(bare, (name) => ["a.bib"].includes(name)).draft,
    ).toBe(bare)
  })
})
