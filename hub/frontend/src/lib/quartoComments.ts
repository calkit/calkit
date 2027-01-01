/**
 * The Calkit Quarto comment schema, as in calkit/quarto.py: Quarto 2's
 * editorial marks, with a `[>> ...]` comment after the text it's about,
 * that text optionally highlighted by a `[!! ...]` mark just before it,
 * and its replies after it, all on one line. Comments made in the editor
 * are edits to the source, saved with it. Also puts attributes in the order
 * Quarto 2 requires, for the preview. It has no dependencies.
 */

export interface QmdEntry {
  author: string
  email: string | null
  date: string | null
  text: string
  // Attributes this doesn't know, as written, so they survive a rewrite
  attrs: [string, string][]
}

export interface QmdThread {
  entries: QmdEntry[]
  highlight: string | null
  resolved: boolean
  // Its Pandoc identifier, e.g., c-3f9a2c1b
  id: string | null
  attrs: [string, string][]
  // Its line, from 1, and where its marks start and end in it
  line: number
  start: number
  end: number
  // The line its marks end in, where replies are on lines of their own,
  // if not the one they start in
  endLine?: number
}

export const COMMENT_CLASS = "quarto-edit-comment"
export const HIGHLIGHT_CLASS = "quarto-highlight"
const CODE_FENCE = /^\s*(`{3,}|~{3,})/
// Lines that aren't paragraphs a comment can be put in, e.g., divs, math,
// shortcodes, HTML, rules, and tables
const NOT_PROSE = /^\s*(:::|\$\$|\{\{<|<|\||\+[-=]|(-{3,}|\*{3,}|_{3,})\s*$)/
// Lines that start a block of their own: headings and list items
const BLOCK_START = /^\s*(#{1,6}\s|[-*+]\s|\d+[.)]\s)/
// A paragraph that's only an image, which Quarto makes a figure, and a
// thread after it would make inline, as `_FIGURE_RE` in calkit/quarto.py
const FIGURE = /^\s*!\[[^\n]*\]\([^)\n]*\)(\{[^{}\n]*\})?\s*$/
// What comment text escapes, which Markdown would read as markup, e.g.,
// math, emphasis, attributes, quotes, citations, or HTML, as
// `_ESCAPED_RE` in calkit/quarto.py
const ESCAPED = /[\\[\]`*_$\{\}"<>~^@|]/g
// Where a highlight can't go on a line, as Markdown reads it: escapes,
// code, shortcodes, math, links' targets, autolinks, and attributes
const PROTECTED =
  /\\.|(`+)[\s\S]*?\1|\{\{<[\s\S]*?>\}\}|\$[^$]+\$|\]\([^)]*\)|<[^>\s]+>|\{[^{}]*\}/g

interface Mark {
  kind: "comment" | "highlight"
  text: string
  ident: string
  attrs: [string, string][]
  start: number
  end: number
}

// Lines of front matter and code blocks, from 1
export function codeLines(lines: string[]): Set<number> {
  const out = new Set<number>()
  if (lines.length && lines[0].trimEnd() === "---") {
    const end = lines.findIndex(
      (l, i) => i > 0 && (l.trimEnd() === "---" || l.trimEnd() === "..."),
    )
    if (end > 0) for (let i = 1; i <= end + 1; i++) out.add(i)
  }
  let fence: string | null = null
  let math = false
  lines.forEach((line, k) => {
    const i = k + 1
    if (out.has(i)) return
    // Display math, from $$ to $$
    if (fence === null && (math || line.trimStart().startsWith("$$"))) {
      out.add(i)
      if ((line.match(/\$\$/g) ?? []).length % 2) math = !math
      return
    }
    const m = CODE_FENCE.exec(line)
    if (m) {
      const s = line.trim()
      if (fence === null) fence = m[1]
      else if (s === fence[0].repeat(s.length) && s.length >= fence.length) {
        fence = null
        out.add(i)
      }
    }
    if (fence !== null) out.add(i)
  })
  return out
}

// Past a run of backticks at i and the code it opens, if it closes
function skipCode(line: string, i: number): number {
  let n = 0
  while (line[i + n] === "`") n++
  const k = line.indexOf("`".repeat(n), i + n)
  return k < 0 ? i + n : k + n
}

function findClose(line: string, i: number): number | null {
  let depth = 0
  let j = i
  while (j < line.length) {
    const c = line[j]
    if (c === "\\") {
      j += 2
      continue
    }
    if (c === "`") {
      j = skipCode(line, j)
      continue
    }
    if (c === "[") depth++
    else if (c === "]" && --depth === 0) return j
    j++
  }
  return null
}

// The identifier, classes, and attributes in braces at i, and where they
// end
function readAttrs(
  line: string,
  i: number,
): [string, string[], [string, string][], number] | null {
  let ident = ""
  const classes: string[] = []
  const attrs: [string, string][] = []
  let j = i + 1
  for (;;) {
    while (line[j] === " ") j++
    if (j >= line.length) return null
    if (line[j] === "}") return [ident, classes, attrs, j + 1]
    const name = /[#.]([^\s{}#.]+)/y
    name.lastIndex = j
    const n = name.exec(line)
    if (n) {
      if (line[j] === "#") ident = n[1]
      else classes.push(n[1])
      j = name.lastIndex
      continue
    }
    const key = /([A-Za-z_][\w.:-]*)=/y
    key.lastIndex = j
    const k = key.exec(line)
    if (!k) return null
    j = key.lastIndex
    if (line[j] === '"' || line[j] === "'") {
      const quote = line[j]
      let value = ""
      j++
      while (j < line.length && line[j] !== quote) {
        if (line[j] === "\\" && j + 1 < line.length) j++
        value += line[j]
        j++
      }
      if (j >= line.length) return null
      attrs.push([k[1], value])
      j++
    } else {
      const bare = /[^\s}]*/y
      bare.lastIndex = j
      attrs.push([k[1], bare.exec(line)?.[0] ?? ""])
      j = bare.lastIndex
    }
  }
}

// The editorial marks in a line, outside inline code
function findMarks(line: string): Mark[] {
  const marks: Mark[] = []
  let i = 0
  while (i < line.length) {
    const c = line[i]
    if (c === "\\") {
      i += 2
      continue
    }
    if (c === "`") {
      i = skipCode(line, i)
      continue
    }
    const close = c === "[" ? findClose(line, i) : null
    if (close === null) {
      i++
      continue
    }
    const marker = line.slice(i + 1, i + 4)
    const read = line[close + 1] === "{" ? readAttrs(line, close + 1) : null
    const [ident, classes, attrs, end] = read ?? ["", [], [], close + 1]
    let kind: Mark["kind"]
    let text: string
    if (marker === ">> " || marker === "!! ") {
      kind = marker === ">> " ? "comment" : "highlight"
      text = line.slice(i + 4, close)
    } else if (read && classes.includes(COMMENT_CLASS)) {
      kind = "comment"
      text = line.slice(i + 1, close)
    } else if (read && classes.includes(HIGHLIGHT_CLASS)) {
      kind = "highlight"
      text = line.slice(i + 1, close)
    } else {
      i++
      continue
    }
    if (kind === "comment") text = text.replace(/\\(.)/g, "$1")
    marks.push({ kind, text: text.trim(), ident, attrs, start: i, end })
    i = end
  }
  return marks
}

function get(attrs: [string, string][], key: string): string | null {
  return attrs.find(([k]) => k === key)?.[1] ?? null
}

function toEntry(mark: Mark, known: string[]): QmdEntry {
  return {
    author: get(mark.attrs, "author") ?? "",
    email: get(mark.attrs, "email") || null,
    date: get(mark.attrs, "date") || null,
    text: mark.text,
    attrs: mark.attrs.filter(([k]) => !known.includes(k)),
  }
}

export function parseComments(text: string): QmdThread[] {
  const lines = text.split("\n")
  const code = codeLines(lines)
  const out: QmdThread[] = []
  // Replies read with their thread, by line and where they start
  const taken = new Set<string>()
  lines.forEach((line, k) => {
    if (code.has(k + 1) || !line.includes("[")) return
    const marks = findMarks(line).filter(
      (m) => !taken.has(`${k + 1}:${m.start}`),
    )
    let i = 0
    while (i < marks.length) {
      let mark = marks[i]
      let highlight: Mark | null = null
      const next = marks[i + 1]
      if (
        mark.kind === "highlight" &&
        next?.kind === "comment" &&
        next.start === mark.end &&
        get(next.attrs, "reply-to") === null
      ) {
        highlight = mark
        mark = marks[++i]
      }
      if (mark.kind !== "comment") {
        i++
        continue
      }
      const root = toEntry(mark, ["author", "email", "date", "resolved"])
      const thread: QmdThread = {
        entries: [{ ...root, attrs: [] }],
        highlight: highlight?.text ?? null,
        resolved: get(mark.attrs, "resolved")?.toLowerCase() === "true",
        id: mark.ident || null,
        attrs: root.attrs,
        line: k + 1,
        start: (highlight ?? mark).start,
        end: mark.end,
      }
      i++
      while (
        thread.id &&
        marks[i]?.kind === "comment" &&
        marks[i].start === thread.end &&
        get(marks[i].attrs, "reply-to") === thread.id
      ) {
        thread.entries.push(
          toEntry(marks[i], ["author", "email", "date", "reply-to"]),
        )
        thread.end = marks[i].end
        i++
      }
      // Replies may each be on a line of their own after it, where it
      // ends its line, as calkit/quarto.py reads them
      let endLine = k + 1
      while (
        thread.id &&
        !lines[endLine - 1].slice(thread.end).trim() &&
        endLine < lines.length &&
        !code.has(endLine + 1)
      ) {
        const below = lines[endLine]
        let at = below.length - below.replace(/^[ \t>]+/, "").length
        const replies: Mark[] = []
        for (const m of findMarks(below)) {
          if (
            m.start !== at ||
            m.kind !== "comment" ||
            get(m.attrs, "reply-to") !== thread.id
          ) {
            break
          }
          replies.push(m)
          at = m.end
        }
        if (!replies.length) break
        endLine++
        for (const m of replies) {
          thread.entries.push(
            toEntry(m, ["author", "email", "date", "reply-to"]),
          )
          taken.add(`${endLine}:${m.start}`)
        }
        thread.end = at
      }
      if (endLine !== k + 1) thread.endLine = endLine
      out.push(thread)
    }
  })
  return out
}

// A thread's marks, with a separator before each reply, e.g., a line break
export function renderComment(t: QmdThread, sep = ""): string {
  // Without a backtick, between which knitr and Jupyter run inline code
  // even escaped, or a shortcode's braces, which Quarto runs
  const escapeText = (s: string) =>
    s
      .split(/\s+/)
      .filter(Boolean)
      .join(" ")
      .replace(/`/g, "\u02cb")
      .replace(/\{(?=\{)/g, "{\u200b")
      .replace(ESCAPED, "\\$&")
  const renderAttrs = (ident: string | null, attrs: [string, string][]) => {
    const parts = ident ? [`#${ident}`] : []
    for (const [k, v] of attrs) {
      // On one line, without a backtick or a shortcode's braces, as in text
      const value = v
        .split(/\s+/)
        .filter(Boolean)
        .join(" ")
        .replace(/`/g, "\u02cb")
        .replace(/\{(?=\{)/g, "{\u200b")
      parts.push(`${k}="${value.replace(/\\/g, "\\\\").replace(/"/g, '\\"')}"`)
    }
    return parts.length ? `{${parts.join(" ")}}` : ""
  }
  let out = t.highlight ? `[!! ${t.highlight}]` : ""
  t.entries.forEach((e, i) => {
    const attrs: [string, string][] = i && t.id ? [["reply-to", t.id]] : []
    for (const [k, v] of [
      ["author", e.author],
      ["email", e.email],
      ["date", e.date],
    ] as const) {
      if (v) attrs.push([k, v])
    }
    if (!i) {
      if (t.resolved) attrs.push(["resolved", "true"])
      attrs.push(...t.attrs)
    }
    attrs.push(...e.attrs)
    out += `${i ? sep : ""}[>> ${escapeText(e.text)}]${renderAttrs(i ? null : t.id, attrs)}`
  })
  return out
}

export function newCommentId(): string {
  const bytes = new Uint8Array(4)
  crypto.getRandomValues(bytes)
  return `c-${[...bytes].map((b) => b.toString(16).padStart(2, "0")).join("")}`
}

// Now as the schema writes it, in UTC
export function commentDate(now = new Date()): string {
  return now.toISOString().slice(0, 16).replace("T", " ")
}

// A thread by its ID, with or without its c-, or the first on a line
export function findComment(
  text: string,
  where: { id?: string; line?: number },
): QmdThread | null {
  return (
    parseComments(text).find(
      (t) =>
        (where.id !== undefined &&
          (t.id === where.id || t.id === `c-${where.id}`)) ||
        (where.line !== undefined && t.line === where.line),
    ) ?? null
  )
}

// What an insert or delete mark's text can't have, which Markdown would
// read as markup the mark would split, or as the mark's end
const UNMARKABLE = /[\\[\]`*_$\{\}"<>~^@|]/
// What starts a block on a line, e.g., a heading or list item, which stays
// outside a mark on the rest of it
const BLOCK_LEAD = /^\s*(#{1,6}\s+|[-*+]\s+|\d+[.)]\s+|>\s+)?/

// A file's text with suggested changes written as editorial marks, so it
// renders with them tracked: words put in as inserted, and words taken
// out as deleted, where a mark can go, i.e., on a prose line changed to
// another, or put in, outside code, math, and the like. Anywhere else,
// the text is as changed. Each change gives its lines in the text, from a
// line numbered from 1, and those it replaced.
export function markChanges(
  text: string,
  changes: { newStart: number; oldLines: string[]; newLines: string[] }[],
): string {
  // The longest run of tokens two lines share, in order, as pairs of
  // their places in each
  const getCommon = (a: string[], b: string[]): [number, number][] => {
    const n = Array.from({ length: a.length + 1 }, () =>
      new Array<number>(b.length + 1).fill(0),
    )
    for (let i = a.length - 1; i >= 0; i--) {
      for (let j = b.length - 1; j >= 0; j--) {
        n[i][j] =
          a[i] === b[j]
            ? n[i + 1][j + 1] + 1
            : Math.max(n[i + 1][j], n[i][j + 1])
      }
    }
    const pairs: [number, number][] = []
    for (let i = 0, j = 0; i < a.length && j < b.length; ) {
      if (a[i] === b[j]) pairs.push([i++, j++])
      else if (n[i + 1][j] >= n[i][j + 1]) i++
      else j++
    }
    return pairs
  }
  // With the space around what's marked left outside the mark
  const mark = (kind: "++" | "--", words: string) => {
    const m = /^(\s*)([\s\S]*?)(\s*)$/.exec(words)
    return m?.[2] ? `${m[1]}[${kind} ${m[2]}]${m[3]}` : words
  }
  const lines = text.split("\n")
  const code = codeLines(lines)
  for (const { newStart, oldLines, newLines } of changes) {
    // Only where each line has the one it replaced, or replaced none
    if (oldLines.length && oldLines.length !== newLines.length) continue
    newLines.forEach((line, k) => {
      const i = newStart + k
      if (
        lines[i - 1] !== line ||
        code.has(i) ||
        !line.trim() ||
        NOT_PROSE.test(line)
      ) {
        return
      }
      const lead = BLOCK_LEAD.exec(line)?.[0] ?? ""
      const body = line.slice(lead.length)
      if (!oldLines.length) {
        if (!UNMARKABLE.test(body)) lines[i - 1] = lead + mark("++", body)
        return
      }
      const old = oldLines[k]
      if ((BLOCK_LEAD.exec(old)?.[0] ?? "") !== lead) return
      // Where a mark can't go in the line, e.g., in code or another mark
      const taken: [number, number][] = findMarks(body).map((m) => [
        m.start,
        m.end,
      ])
      for (const m of body.matchAll(PROTECTED)) {
        taken.push([m.index, m.index + m[0].length])
      }
      const a = old.slice(lead.length).split(/(\s+)/)
      const b = body.split(/(\s+)/)
      let out = ""
      let [i0, j0, pos] = [0, 0, 0]
      for (const [ia, jb] of [...getCommon(a, b), [a.length, b.length]]) {
        const gone = a.slice(i0, ia).join("")
        const added = b.slice(j0, jb).join("")
        if (gone || added) {
          const end = pos + added.length
          if (
            UNMARKABLE.test(gone + added) ||
            taken.some(([s, e]) => s < end && pos < e) ||
            taken.some(([s, e]) => s < pos && pos < e)
          ) {
            return
          }
          out += mark("--", gone) + mark("++", added)
          pos = end
        }
        if (jb < b.length) {
          out += b[jb]
          pos += b[jb].length
        }
        ;[i0, j0] = [ia + 1, jb + 1]
      }
      lines[i - 1] = lead + out
    })
  }
  return lines.join("\n")
}

// Where a highlight's text is on a line, outside marks, code, and the
// like, as Markdown reads it, which is where a highlight can go
export function findHighlightable(src: string, text: string): number[] {
  const taken: [number, number][] = findMarks(src).map((m) => [m.start, m.end])
  for (const m of src.matchAll(PROTECTED)) {
    taken.push([m.index, m.index + m[0].length])
  }
  const out: number[] = []
  for (
    let pos = src.indexOf(text);
    pos >= 0;
    pos = src.indexOf(text, pos + 1)
  ) {
    const end = pos + text.length
    if (!taken.some(([s, e]) => s < end && pos < e)) out.push(pos)
  }
  return out
}

// A thread put in the paragraph at or after a line: after its highlight's
// occ-th occurrence there, which it highlights, or else at the paragraph's
// end, before a heading's attributes or a hard break, or on a line of its
// own after a figure
export function addComment(
  text: string,
  line: number,
  thread: Omit<QmdThread, "line" | "start" | "end">,
  occ = 0,
): { text: string; thread: QmdThread } {
  const lines = text.split("\n")
  const code = codeLines(lines)
  const isProse = (i: number) =>
    i >= 1 &&
    i <= lines.length &&
    !code.has(i) &&
    lines[i - 1].trim() !== "" &&
    !NOT_PROSE.test(lines[i - 1])
  // One on nothing goes at the top, in a paragraph of its own under any
  // front matter, as calkit/quarto.py puts it
  if (!line && !thread.highlight) {
    const fmEnd =
      lines[0]?.trimEnd() === "---"
        ? lines.findIndex(
            (l, i) => i > 0 && (l.trimEnd() === "---" || l.trimEnd() === "..."),
          )
        : -1
    const nFm = fmEnd > 0 ? fmEnd + 1 : 0
    const rendered = renderComment({ ...thread, line: 0, start: 0, end: 0 })
    const before = nFm ? [""] : []
    const after = lines[nFm]?.trim() ? [""] : []
    lines.splice(nFm, 0, ...before, rendered, ...after)
    return {
      text: lines.join("\n"),
      thread: {
        ...thread,
        line: nFm + before.length + 1,
        start: 0,
        end: rendered.length,
      },
    }
  }
  let first = Math.max(line, 1)
  while (first <= lines.length && !isProse(first)) first++
  if (first > lines.length) {
    throw new Error(`No paragraph at or after line ${line}`)
  }
  // To the block's end: a heading is one line, and a list item ends where
  // the next starts
  let last = first
  while (
    isProse(last + 1) &&
    !BLOCK_START.test(lines[last]) &&
    !/^\s*#/.test(lines[last - 1])
  ) {
    last++
  }
  const rendered = renderComment({ ...thread, line: 0, start: 0, end: 0 })
  const place = (i: number, pos: number, cut: number) => {
    const src = lines[i - 1]
    lines[i - 1] = src.slice(0, pos) + rendered + src.slice(cut)
    return {
      text: lines.join("\n"),
      thread: { ...thread, line: i, start: pos, end: pos + rendered.length },
    }
  }
  const hl = thread.highlight
  if (hl) {
    if (/[\n[\]]/.test(hl) || hl.endsWith("\\")) {
      throw new Error(
        "A highlight must be one line, without brackets or a final \\",
      )
    }
    let seen = 0
    for (let i = first; i <= last; i++) {
      for (const pos of findHighlightable(lines[i - 1], hl)) {
        if (seen === occ) return place(i, pos, pos + hl.length)
        seen++
      }
    }
    throw new Error(`'${hl}' isn't in the paragraph at line ${first}`)
  }
  if (first === last && FIGURE.test(lines[first - 1])) {
    const after = lines[last]?.trim() ? [""] : []
    lines.splice(last, 0, "", rendered, ...after)
    return {
      text: lines.join("\n"),
      thread: { ...thread, line: last + 2, start: 0, end: rendered.length },
    }
  }
  const src = lines[last - 1]
  const stripped = src.trimEnd()
  // Before a heading's attributes, or a line's hard break
  const m = /\s*(\{[^{}]*\}|\\)$/.exec(stripped)
  if (stripped.trimStart().startsWith("#") || m?.[1] === "\\") {
    const pos = m ? m.index : stripped.length
    return place(last, pos, pos)
  }
  // On a line of its own after the paragraph's, still in it, indented to
  // stay in a list item or quote, as calkit/quarto.py does
  const lead = /^(\s*>\s?)*\s*(([-*+]|\d+[.)])\s+)?/.exec(src)?.[0] ?? ""
  const prefix = lead.replace(/[^>\s]/g, " ")
  lines.splice(last, 0, prefix + rendered)
  return {
    text: lines.join("\n"),
    thread: {
      ...thread,
      line: last + 1,
      start: prefix.length,
      end: prefix.length + rendered.length,
    },
  }
}

// A thread changed, giving it an ID if it had none, with each reply on a
// line of its own where a line can end, i.e., not in a heading or table
// row, or before more of its line, or removed with no change, keeping the
// text it highlighted
export function editComment(
  text: string,
  thread: QmdThread,
  change: ((t: QmdThread) => QmdThread) | null,
): string {
  const lines = text.split("\n")
  const src = lines[thread.line - 1]
  const endLine = thread.endLine ?? thread.line
  const rest = lines[endLine - 1].slice(thread.end)
  let { start } = thread
  let replacement: string
  if (change === null) {
    replacement = thread.highlight ?? ""
    if (
      !replacement &&
      start > 0 &&
      src[start - 1] === " " &&
      (!rest || " .,;:!?)".includes(rest[0]))
    ) {
      start--
    }
  } else {
    const changed = change(thread)
    // Indented to stay in a list item or quote
    const lead = /^(\s*>\s?)*\s*(([-*+]|\d+[.)])\s+)?/.exec(src)?.[0] ?? ""
    // A line under it of only = or - makes it a heading, and a | may make
    // it a table's row
    const below = lines[endLine] ?? ""
    const sep =
      !rest.trim() &&
      !/^\s*#/.test(src) &&
      !NOT_PROSE.test(src) &&
      !src.includes("|") &&
      !/^\s*(=+|-+)\s*$/.test(below)
        ? `\n${lead.replace(/[^>\s]/g, " ")}`
        : ""
    replacement = renderComment(
      { ...changed, id: changed.id ?? newCommentId() },
      sep,
    )
  }
  lines.splice(
    thread.line - 1,
    endLine - thread.line + 1,
    src.slice(0, start) + replacement + rest,
  )
  return lines.join("\n")
}

// An attribute block whose every part is an identifier, class, or
// key-value pair, or a code span, which is left as it is
const ATTR_BLOCK =
  /(`+)[^`]*?\1|\{((?:\s*(?:#[\w:.-]+|\.[\w-]+|[\w:.-]+=(?:"[^"]*"|'[^']*'|[^\s"'{}]*)))+)\s*\}/g
const ATTR_PART = /#[\w:.-]+|\.[\w-]+|[\w:.-]+=(?:"[^"]*"|'[^']*'|[^\s"'{}]*)/g

// The source with each attribute block's identifier, then classes, then
// key-value pairs, which Quarto 2 requires but Pandoc doesn't, e.g.,
// {.ckfigure src="a.svg" #fig-a} becomes {#fig-a .ckfigure src="a.svg"}
export function orderAttributes(text: string): string {
  const lines = text.split("\n")
  const code = codeLines(lines)
  return lines
    .map((line, k) =>
      code.has(k + 1)
        ? line
        : line.replace(ATTR_BLOCK, (block, tick, inner) => {
            if (tick !== undefined) return block
            const parts: string[] = inner.match(ATTR_PART) ?? []
            const rank = (p: string) =>
              p[0] === "#" ? 0 : p[0] === "." ? 1 : 2
            const sorted = [...parts].sort((a, b) => rank(a) - rank(b))
            return sorted.every((p, i) => p === parts[i])
              ? block
              : `{${sorted.join(" ")}}`
          }),
    )
    .join("\n")
}
