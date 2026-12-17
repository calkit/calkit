// The Calkit LaTeX comment schema, as in calkit/latex.py: a thread is a
// `% COMMENT` block, or in Markdown, a `<!-- COMMENT` one, or in Typst, a
// `// COMMENT` one, above the paragraph it's about, so comments made in the
// editor are edits to the source like any other, saved with it. It has no
// dependencies, so the browser extension can use it too.

export interface TexEntry {
  author: string
  email: string | null
  date: string | null
  text: string
}

export interface TexThread {
  entries: TexEntry[]
  highlight: string | null
  occ: number
  resolved: boolean
  id: string | null
  issue: string | null
  // Attributes this doesn't know, as written, so they survive a rewrite
  attrs: [string, string][]
  // Where the block is: its `% COMMENT` line, from 1, and its length
  lineno: number
  nlines: number
  // Whether it's in Markdown, as an HTML comment, rather than LaTeX
  markdown?: boolean
  // Whether it's in Typst, as line comments
  typst?: boolean
}

const AUTHOR_RE =
  /^(?<name>.*?)\s*(?:<(?<email>[^>]*)>)?\s*(?:\((?<date>[^)]*)\))?:$/
const BLOCK_START =
  /^\s*\\(begin|end|section|subsection|subsubsection|chapter|part|item|caption|maketitle|documentclass)\b/
// Structure, or a call, unless it's one that goes inside a paragraph, as
// `_TYPST_BLOCK_START_RE` in calkit/latex.py has it
const TYPST_BLOCK_START =
  /^\s*(=+\s|[-+]\s|\d+\.\s|#(?!(ckvalue|ckrefval|cite|ref|emph|strong|link|text|footnote|underline|smallcaps|sub|super|highlight|raw|box|h|sym|math)\b))/

// The key=value attributes on a COMMENT line, with each value as written: a
// bare word, a quoted string, or a flow mapping like {text: "x", occ: 0}
function parseHeader(text: string): [string, string][] {
  const out: [string, string][] = []
  const key = /\s*(\w+)=/y
  let i = 0
  for (;;) {
    key.lastIndex = i
    const m = key.exec(text)
    if (!m) return out
    i = key.lastIndex
    let j = i
    if (text[i] === "{") {
      let depth = 0
      let quoted = false
      for (; j < text.length; j++) {
        const c = text[j]
        if (c === '"' && text[j - 1] !== "\\") quoted = !quoted
        else if (!quoted && c === "{") depth++
        else if (!quoted && c === "}" && --depth === 0) break
      }
      j++
    } else if (text[i] === '"') {
      const q = /"(?:[^"\\]|\\.)*"/y
      q.lastIndex = i
      if (!q.exec(text)) return out
      j = q.lastIndex
    } else {
      while (j < text.length && !/\s/.test(text[j])) j++
    }
    out.push([m[1], text.slice(i, j)])
    i = j
  }
}

function unquote(raw: string): string {
  return raw.startsWith('"') ? JSON.parse(raw) : raw
}

// A flow mapping's entries, e.g., {text: "a, b", occ: 1}
function parseMapping(raw: string): Record<string, string | number> {
  const out: Record<string, string | number> = {}
  const inner = raw.slice(1, -1)
  const parts: string[] = []
  let quoted = false
  let start = 0
  for (let i = 0; i < inner.length; i++) {
    if (inner[i] === '"' && inner[i - 1] !== "\\") quoted = !quoted
    else if (!quoted && inner[i] === ",") {
      parts.push(inner.slice(start, i))
      start = i + 1
    }
  }
  parts.push(inner.slice(start))
  for (const part of parts) {
    const colon = part.indexOf(":")
    if (colon < 0) continue
    const value = part.slice(colon + 1).trim()
    out[part.slice(0, colon).trim()] = /^-?\d+$/.test(value)
      ? Number(value)
      : unquote(value)
  }
  return out
}

// Markdown's fenced code, where a thread is only shown, e.g., as an example
const MD_FENCE = /^[ ]{0,3}(`{3,}|~{3,})/
// What a new thread goes above: also MyST's directives, fenced with colons
const MD_BLOCK_FENCE = /^[ ]{0,3}(`{3,}|~{3,}|:{3,})/
const MD_HEADING = /^[ ]{0,3}#{1,6}(\s|$)/

function isFenceEnd(line: string, fence: string): boolean {
  return new RegExp(`^[ ]{0,3}${fence[0]}{${fence.length},}\\s*$`).test(line)
}

// Whether each of a Typst file's lines starts inside raw text, e.g., a code
// block fenced with three backticks, where nothing is markup, as
// `get_typst_raw_flags` in calkit/latex.py has it
export function getTypstRawFlags(lines: string[]): boolean[] {
  const out: boolean[] = []
  let fence = 0
  for (const line of lines) {
    out.push(fence > 0)
    if (!fence && line.trimStart().startsWith("//")) continue
    for (const m of line.matchAll(/`+/g)) {
      const n = m[0].length
      // Two backticks are empty raw text
      if (!fence && n !== 2) fence = n
      else if (fence && n >= fence) fence = 0
    }
  }
  return out
}

// Which formats' threads a file holds, by its path, or any without one
function getCommentKinds(path?: string): Set<string> {
  if (path === undefined) return new Set(["latex", "markdown", "typst"])
  if (/\.typ$/i.test(path)) return new Set(["typst"])
  if (/\.(md|markdown)$/i.test(path)) return new Set(["markdown"])
  return new Set(["latex"])
}

// Roughly what Pandoc would print for a bit of Markdown, as `demarkdown` in
// calkit/latex.py
function demarkdown(text: string): string {
  return text
    .replace(/<!--[\s\S]*?-->/g, "")
    .replace(/^[ ]{0,3}(`{3,}|~{3,}).*$/gm, " ")
    .replace(/!\[[^\]]*\]\([^)]*\)/g, " ")
    .replace(/\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/\$[^$]*\$/g, " ")
    .replace(/^\s*(#{1,6}|[-*+]|\d+[.)]|>)\s+/gm, "")
    .replace(/[*`]|\b_|_\b/g, "")
    .replace(/\s+/g, " ")
    .trim()
}

// Markdown's paragraph-sized blocks, by their first and last lines, from 1,
// as `markdown_blocks` in calkit/latex.py splits them, front matter not
// being one
function markdownBlocks(lines: string[]): { first: number; last: number }[] {
  const out: { first: number; last: number }[] = []
  let cur: number[] = []
  const fmEnd =
    lines[0]?.trimEnd() === "---"
      ? lines.findIndex(
          (l, i) => i > 0 && (l.trimEnd() === "---" || l.trimEnd() === "..."),
        )
      : -1
  // The fence that closes the code or directive being read, if any
  let fence: string | null = null
  // Whether the HTML comment being read, if any, is part of a block
  let keep: boolean | null = null
  const end = () => {
    if (cur.length && demarkdown(cur.map((n) => lines[n - 1]).join("\n"))) {
      out.push({ first: cur[0], last: cur[cur.length - 1] })
    }
    cur = []
  }
  lines.forEach((text, i) => {
    const n = i + 1
    if (i <= fmEnd) return
    if (fence !== null) {
      cur.push(n)
      if (isFenceEnd(text, fence)) {
        end()
        fence = null
      }
      return
    }
    if (keep !== null) {
      if (keep) cur.push(n)
      if (text.includes("-->")) keep = null
      return
    }
    if (!text.trim()) {
      end()
      return
    }
    // A comment taking whole lines, unless it's a Calkit directive, is
    // inside a paragraph without ending it
    if (/^[ ]{0,3}<!--/.test(text) && !/^\s*<!--.*?-->\s*\S/.test(text)) {
      const directive = /^\s*<!--\s*calkit\s/.test(text)
      if (cur.length || directive) cur.push(n)
      if (!text.includes("-->")) keep = cur.length > 0 || directive
      return
    }
    const m = MD_BLOCK_FENCE.exec(text)
    if (m) {
      fence = m[1]
      cur.push(n)
      return
    }
    if (MD_HEADING.test(text)) {
      end()
      cur.push(n)
      end()
      return
    }
    cur.push(n)
  })
  end()
  return out
}

// Where the Markdown block at or after a line starts, below any threads
// above it
export function markdownBlockStart(
  lines: string[],
  line: number,
): number | null {
  return markdownBlocks(lines).find((b) => b.last >= line)?.first ?? null
}

// Threads in LaTeX, as `% COMMENT` blocks, or in Markdown, as
// `<!-- COMMENT` ones with the lines LaTeX has after its `%`, or in Typst,
// as `// COMMENT` ones outside raw text; with the file's path, only its
// format's
export function parseComments(lines: string[], path?: string): TexThread[] {
  const out: TexThread[] = []
  const kinds = getCommentKinds(path)
  const raw =
    path !== undefined && /\.typ$/i.test(path)
      ? getTypstRawFlags(lines)
      : lines.map(() => false)
  // LaTeX's are found regardless of fences, so a stray line of backticks
  // can't hide them
  let fence: string | null = null
  let i = 0
  while (i < lines.length) {
    const opened: RegExpExecArray | null =
      fence === null ? MD_FENCE.exec(lines[i]) : null
    if (opened) {
      fence = opened[1]
    } else if (fence !== null && isFenceEnd(lines[i], fence)) {
      fence = null
    }
    const markdown =
      kinds.has("markdown") &&
      fence === null &&
      /^<!-- COMMENT( |$)/.test(lines[i])
    const typst =
      kinds.has("typst") &&
      !markdown &&
      !raw[i] &&
      /^\/\/ COMMENT( |$)/.test(lines[i])
    const latex = kinds.has("latex") && /^% COMMENT( |$)/.test(lines[i])
    if (!markdown && !typst && !latex) {
      i++
      continue
    }
    const start = i
    let header = lines[i].slice(lines[i].indexOf("COMMENT") + 7)
    const body: string[] = []
    i++
    if (markdown) {
      let last = i
      while (last < lines.length && !lines[last].includes("-->")) last++
      if (header.includes("-->") || last >= lines.length) continue
      body.push(
        ...lines.slice(i, last).map((ln) => ` ${ln}`),
        ` ${lines[last].split("-->")[0]}`,
      )
      i = last + 1
    } else {
      const prefix = typst ? "//" : "%"
      while (
        i < lines.length &&
        lines[i].startsWith(prefix) &&
        /^( {3}|$)/.test(lines[i].slice(prefix.length))
      ) {
        body.push(lines[i].slice(prefix.length))
        i++
      }
    }
    const entries: TexEntry[] = []
    for (const b of body) {
      const indent = b.length - b.trimStart().length
      const author = indent === 3 ? AUTHOR_RE.exec(b.trim()) : null
      if (!entries.length && indent === 3 && /^\s*\w+=/.test(b)) {
        header += ` ${b.trim()}`
      } else if (author?.groups) {
        entries.push({
          author: author.groups.name.trim(),
          email: author.groups.email || null,
          date: author.groups.date || null,
          text: "",
        })
      } else if (indent > 3 && entries.length) {
        const e = entries[entries.length - 1]
        e.text = `${e.text} ${b.trim()}`.trim()
      }
    }
    if (!entries.length) continue
    const thread: TexThread = {
      entries,
      highlight: null,
      occ: 0,
      resolved: false,
      id: null,
      issue: null,
      attrs: [],
      lineno: start + 1,
      nlines: i - start,
      markdown,
      typst,
    }
    for (const [key, raw] of parseHeader(header)) {
      if (key === "highlight") {
        if (raw.startsWith("{")) {
          const m = parseMapping(raw)
          thread.highlight = m.text ? String(m.text) : null
          thread.occ = Number(m.occ ?? 0)
        } else {
          thread.highlight = unquote(raw) || null
        }
      } else if (key === "resolved") {
        thread.resolved = unquote(raw).toLowerCase() === "true"
      } else if (key === "id") {
        thread.id = unquote(raw) || null
      } else if (key === "issue") {
        thread.issue = unquote(raw) || null
      } else {
        thread.attrs.push([key, raw])
      }
    }
    out.push(thread)
  }
  return out
}

// Fill lines up to a width, breaking only at spaces, since lines are
// joined back with one, as calkit/latex.py wraps them
function wrap(text: string, width: number, indent: string): string[] {
  const lines: string[] = []
  let line = ""
  for (const word of text.split(/\s+/).filter(Boolean)) {
    if (line && indent.length + line.length + 1 + word.length > width) {
      lines.push(indent + line)
      line = word
    } else {
      line += (line ? " " : "") + word
    }
  }
  if (line) lines.push(indent + line)
  return lines
}

export function renderComment(t: TexThread): string[] {
  // Text that would end a Markdown thread's HTML comment early
  const safe = (v: string) => (t.markdown ? v.split("-->").join("-- >") : v)
  const fmt = (v: string) => (/^[^\s"{}]+$/.test(v) ? v : JSON.stringify(v))
  const attrs: string[] = []
  if (t.id) attrs.push(`id=${fmt(t.id)}`)
  if (t.resolved) attrs.push("resolved=true")
  if (t.issue) attrs.push(`issue=${fmt(t.issue)}`)
  if (t.highlight) {
    const occ = t.occ ? `, occ: ${t.occ}` : ""
    attrs.push(`highlight={text: ${JSON.stringify(t.highlight)}${occ}}`)
  }
  attrs.push(...t.attrs.map(([k, v]) => `${k}=${v}`))
  const [first, indent] = t.markdown
    ? ["<!-- COMMENT", "  "]
    : t.typst
      ? ["// COMMENT", "//   "]
      : ["% COMMENT", "%   "]
  const out = [first]
  // Attributes continue onto their own lines when they don't fit
  for (const attr of attrs.map(safe)) {
    const last = out[out.length - 1]
    if (last === first || last.length + 1 + attr.length <= 79) {
      out[out.length - 1] = `${last} ${attr}`
    } else {
      out.push(indent + attr)
    }
  }
  for (const e of t.entries) {
    const email = e.email ? ` <${e.email}>` : ""
    const date = e.date ? ` (${e.date})` : ""
    out.push(indent + safe(`${e.author}${email}${date}:`))
    out.push(...wrap(safe(e.text), 79, `${indent}  `))
  }
  if (t.markdown) out.push("-->")
  return out
}

export function newCommentId(): string {
  const bytes = new Uint8Array(4)
  crypto.getRandomValues(bytes)
  return [...bytes].map((b) => b.toString(16).padStart(2, "0")).join("")
}

// Now as the schema writes it, in UTC
export function commentDate(now = new Date()): string {
  return now.toISOString().slice(0, 16).replace("T", " ")
}

// Where the paragraph at or after a line starts, mirroring `blocks` in
// calkit/latex.py closely enough to find it: blank lines and structure
// commands start one, and a comment line before one isn't part of it.
// Typst's are found the same way, with its comments and structure, and
// raw text in the paragraph it starts in, as `typst_blocks` has it.
export function paragraphStart(
  lines: string[],
  line: number,
  typst = false,
): number | null {
  const comment = typst ? "//" : "%"
  const blockStart = typst ? TYPST_BLOCK_START : BLOCK_START
  const raw = typst ? getTypstRawFlags(lines) : lines.map(() => false)
  let i = Math.max(line, 1)
  const skip = (n: number) =>
    !raw[n - 1] &&
    (!lines[n - 1].trim() || lines[n - 1].trim().startsWith(comment))
  while (i <= lines.length && skip(i)) i++
  if (i > lines.length) return null
  while (
    i > 1 &&
    (raw[i - 1] ||
      (!blockStart.test(lines[i - 1]) &&
        lines[i - 2].trim() &&
        !lines[i - 2].trim().startsWith(comment) &&
        // A Typst heading is one line
        !(typst && /^\s*=+\s/.test(lines[i - 2]))))
  ) {
    i--
  }
  return i
}

// A new thread above the paragraph at or after a line, below any threads
// already there
export function addComment(
  lines: string[],
  line: number,
  thread: Omit<TexThread, "lineno" | "nlines">,
): string[] {
  // Front matter is YAML, which a thread would break, and has to start the
  // file, so one can't go above it either
  if (thread.markdown && lines[0]?.trimEnd() === "---") {
    const end = lines.findIndex((l, i) => i > 0 && l.trimEnd() === "---")
    if (end > 0 && line <= end + 1) {
      throw new Error("Front matter can't hold a comment")
    }
  }
  const start = thread.markdown
    ? markdownBlockStart(lines, line)
    : paragraphStart(lines, line, thread.typst)
  if (start === null) {
    throw new Error(`No paragraph at or after line ${line}`)
  }
  const rendered = renderComment({ ...thread, lineno: 0, nlines: 0 })
  return [...lines.slice(0, start - 1), ...rendered, ...lines.slice(start - 1)]
}

// Heads the comments on a whole document rather than a place in it, as
// DOCUMENT_COMMENTS_HEADING in calkit/latex.py, which can be moved anywhere
export const DOCUMENT_COMMENTS_HEADING = "Comments on the whole document"

// A thread on the whole document, below the others in its block, wherever
// that's been moved, or in a new block at the top, below any front matter
// or, in LaTeX, at the start of the body
export function addDocumentComment(
  lines: string[],
  thread: Omit<TexThread, "lineno" | "nlines">,
): string[] {
  const heading = thread.markdown
    ? `<!-- ${DOCUMENT_COMMENTS_HEADING} -->`
    : `${thread.typst ? "//" : "%"} ${DOCUMENT_COMMENTS_HEADING}`
  const rendered = renderComment({ ...thread, lineno: 0, nlines: 0 })
  const at = lines.findIndex((l) => l.trim() === heading)
  if (at >= 0) {
    // Below the threads already under the heading
    const ext = thread.markdown ? ".md" : thread.typst ? ".typ" : ".tex"
    const starts = new Map(
      parseComments(lines, ext).map((t) => [t.lineno - 1, t.nlines]),
    )
    let pos = at + 1
    while (starts.has(pos)) pos += starts.get(pos)!
    return [...lines.slice(0, pos), ...rendered, ...lines.slice(pos)]
  }
  let pos = 0
  if (thread.markdown && lines[0]?.trimEnd() === "---") {
    const end = lines.findIndex((l, i) => i > 0 && l.trimEnd() === "---")
    if (end > 0) pos = end + 1
  } else if (!thread.markdown && !thread.typst) {
    pos = lines.findIndex((l) => l.trim().startsWith("\\begin{document}")) + 1
  }
  return [...lines.slice(0, pos), heading, ...rendered, "", ...lines.slice(pos)]
}

// A thread changed, or removed with no change, giving it an ID if it had
// none
export function editComment(
  lines: string[],
  thread: TexThread,
  change: ((t: TexThread) => TexThread) | null,
): string[] {
  const before = lines.slice(0, thread.lineno - 1)
  const after = lines.slice(thread.lineno - 1 + thread.nlines)
  if (change === null) return [...before, ...after]
  const changed = change(thread)
  const rendered = renderComment({
    ...changed,
    id: changed.id ?? newCommentId(),
  })
  return [...before, ...rendered, ...after]
}
