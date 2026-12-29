/**
 * A Quarto document as Quarto 2, which reads less than Quarto 1 does, can
 * render it for a draft: LaTeX math environments as display math, and parts
 * it can't read shown as written. Each line keeps where it came from, so a
 * problem is reported where it is in the source.
 */
import { codeLines } from "./quartoComments"

export interface Draft {
  text: string
  // The source line each of its lines came from, from 1
  lines: number[]
}

// A paragraph: lines with no blank one between, numbered from 1
export interface Block {
  text: string
  first: number
  last: number
}

// Shown in a draft above a part it can't render
export const UNREAD_NOTE = "*Not in draft: part Quarto 2 can't read*"

const MATH_ENVIRONMENT =
  /^(?:equation|align|alignat|flalign|gather|multline|eqnarray)\*?$/

const countBreaks = (text: string) => text.split("\n").length - 1

export function toDraft(text: string): Draft {
  return { text, lines: text.split("\n").map((_, i) => i + 1) }
}

/**
 * A draft with every match of a global pattern replaced, as
 * `String.replace` does with a function, each line of a replacement coming
 * from where what it replaces was.
 */
export function replaceInDraft(
  draft: Draft,
  pattern: RegExp,
  getReplacement: (...match: string[]) => string,
): Draft {
  const pieces: string[] = []
  const lines = [draft.lines[0]]
  // Where in the draft, and on which of its lines, has been copied to
  let at = 0
  let line = 0
  const add = (piece: string, span: number) => {
    const n = countBreaks(piece)
    for (let i = 1; i <= n; i++) {
      lines.push(draft.lines[Math.min(line + i, line + span)])
    }
    // Shorter than what it replaces, the line carries on from its end
    if (n < span) lines[lines.length - 1] = draft.lines[line + span]
    line += span
    pieces.push(piece)
  }
  for (const m of draft.text.matchAll(pattern)) {
    const before = draft.text.slice(at, m.index)
    add(before, countBreaks(before))
    add(getReplacement(...(m as string[])), countBreaks(m[0]))
    at = m.index + m[0].length
  }
  const rest = draft.text.slice(at)
  add(rest, countBreaks(rest))
  return { text: pieces.join(""), lines }
}

/**
 * A document with its LaTeX math environments, e.g., `align`, written as
 * display math, as Quarto 1 shows them. No line is added or removed.
 */
export function wrapMathEnvironments(text: string): string {
  const lines = text.split("\n")
  const code = codeLines(lines)
  for (let i = 0; i < lines.length; i++) {
    if (code.has(i + 1)) continue
    const name = /^[ \t]*\\begin\{([a-zA-Z]+\*?)\}/.exec(lines[i])?.[1]
    if (!name || !MATH_ENVIRONMENT.test(name)) continue
    const close = `\\end{${name}}`
    const end = lines.findIndex((l, j) => j >= i && l.includes(close))
    if (end < 0) continue
    // Left as it is with a blank line in it, which ends display math
    if (lines.slice(i, end + 1).some((l) => !l.trim() || l.includes("$$"))) {
      continue
    }
    lines[i] = lines[i].replace("\\begin", () => "$$\\begin")
    lines[end] = lines[end].replace(close, () => `${close}$$`)
    i = end
  }
  return lines.join("\n")
}

const LIST_ITEM = /^\s*-(\s|$)/

// Where a flow list, e.g., [a.bib, b.bib], ends, before any comment
const FLOW_END = /\]\s*(?:#.*)?$/

/**
 * A draft without the lines of its front matter that name the files
 * picked, e.g., a bibliography that isn't there, and where in the source
 * those were. One in a flow list is taken out of it, the list written on
 * its first line, or all of the list goes if that can't be done exactly.
 * No line is added or removed.
 */
export function dropFrontMatterFiles(
  draft: Draft,
  pick: (name: string) => boolean,
): { draft: Draft; dropped: { line: number; name: string }[] } {
  // A value as YAML reads it, without its quotes or a comment after it
  const readScalar = (written: string) => {
    const quoted = /^(["'])(.*?)\1\s*(?:#.*)?$/.exec(written.trim())
    return quoted ? quoted[2] : written.replace(/(^|\s)#.*$/, "").trim()
  }
  const lines = draft.text.split("\n")
  const dropped: { line: number; name: string }[] = []
  if (lines[0]?.trim() !== "---") return { draft, dropped }
  const end = lines.findIndex((l, i) => i > 0 && /^(---|\.\.\.)\s*$/.test(l))
  for (let i = 1; i < end; i++) {
    const entry = /^(\s*(?:-|[\w-]+:)\s*)(.*?)\s*$/.exec(lines[i])
    if (!entry?.[2]) continue
    if (entry[2].startsWith("[")) {
      // Through the line that closes it, of those indented under it, or
      // left alone if none does
      const indent = lines[i].search(/\S/)
      let last = i
      while (
        !FLOW_END.test(lines[last]) &&
        last + 1 < end &&
        lines[last + 1].search(/\S/) > indent
      ) {
        last++
      }
      if (!FLOW_END.test(lines[last])) continue
      const inner = [entry[2], ...lines.slice(i + 1, last + 1)]
        .join(" ")
        .replace(/^\[/, "")
        .replace(FLOW_END, "")
      const items = inner
        .split(",")
        .map((item) => item.trim())
        .filter(Boolean)
      const kept = items.filter((item) => !pick(readScalar(item)))
      if (kept.length < items.length) {
        for (const item of items) {
          const name = readScalar(item)
          if (pick(name)) dropped.push({ line: draft.lines[i], name })
        }
        for (let k = i; k <= last; k++) lines[k] = ""
        // All of it goes where the rest can't be told apart to write
        // again, e.g., with a comma in a quoted name
        const exact =
          !/[[\]{}#]/.test(inner) &&
          items.every((item) => /^(?:[^"'].*|(["']).*\1)$/.test(item))
        if (kept.length && exact) lines[i] = `${entry[1]}[${kept.join(", ")}]`
      }
      i = last
      continue
    }
    const value = readScalar(entry[2])
    if (!value || !pick(value)) continue
    dropped.push({ line: draft.lines[i], name: value })
    const item = LIST_ITEM.test(lines[i])
    lines[i] = ""
    // A list left with nothing in it goes too
    let above = i - 1
    while (above > 0 && !lines[above].trim()) above--
    let below = i + 1
    while (below < end && !lines[below].trim()) below++
    if (
      item &&
      /^\s*[\w-]+:\s*$/.test(lines[above]) &&
      (below >= end || !LIST_ITEM.test(lines[below]))
    ) {
      lines[above] = ""
    }
  }
  if (!dropped.length) return { draft, dropped }
  return { draft: { text: lines.join("\n"), lines: draft.lines }, dropped }
}

// A LaTeX command with arguments in braces, nested once at most
const LATEX_COMMAND =
  /\\[a-zA-Z]+\*?(?:\[[^\]\n]*\])*(?:\{(?:[^{}\n]|\{[^{}\n]*\})*\})+/g
// Inline code or math, which is left as it is
const INLINE_VERBATIM = /(`+[^`\n]*`+|\$[^$\n]+\$)/

// Lines shown as written, in a code block under the note, fenced with
// more backticks than any run in them, so they can't end the block
function getShield(lines: string[]): string[] {
  const longest = Math.max(
    0,
    ...(lines.join("\n").match(/`+/g) ?? []).map((t) => t.length),
  )
  const fence = "`".repeat(Math.max(4, longest + 1))
  return [UNREAD_NOTE, "", fence, ...lines, fence]
}

/**
 * A draft with its raw LaTeX, which Quarto 1 passes on and Quarto 2 can't
 * read, shown as written: environments, e.g., `table`, in a code block
 * under a note, and commands with arguments, e.g., `\ref{a}`, as inline
 * code. Math and code are left alone.
 */
export function shieldLatex(draft: Draft): Draft {
  const source = draft.text.split("\n")
  const code = codeLines(source)
  const text: string[] = []
  const lines: number[] = []
  for (let i = 0; i < source.length; i++) {
    const name =
      !code.has(i + 1) &&
      /^[ \t]*\\begin\{([a-zA-Z]+\*?)\}/.exec(source[i])?.[1]
    const end = name
      ? source.findIndex((l, j) => j >= i && l.includes(`\\end{${name}}`))
      : -1
    if (end >= 0) {
      // Set apart from the text around it, which it would else join
      const before = text.length && text[text.length - 1].trim() ? [""] : []
      const after = source[end + 1]?.trim() ? [""] : []
      text.push(...before, ...getShield(source.slice(i, end + 1)), ...after)
      lines.push(
        ...before.map(() => draft.lines[i]),
        draft.lines[i],
        draft.lines[i],
        draft.lines[i],
        ...draft.lines.slice(i, end + 1),
        draft.lines[end],
        ...after.map(() => draft.lines[end]),
      )
      i = end
      continue
    }
    text.push(
      code.has(i + 1)
        ? source[i]
        : source[i]
            .split(INLINE_VERBATIM)
            .map((part, k) =>
              k % 2 ? part : part.replace(LATEX_COMMAND, (c) => `\`${c}\``),
            )
            .join(""),
    )
    lines.push(draft.lines[i])
  }
  return { text: text.join("\n"), lines }
}

/**
 * A draft with the paragraphs picked shown as they're written, in a code
 * block under a note, so the rest renders, and where each was in the
 * source. One shown that way already is left alone.
 */
export function shieldBlocks(
  draft: Draft,
  pick: (block: Block) => boolean,
): { draft: Draft; shielded: { line: number; text: string }[] } {
  const source = draft.text.split("\n")
  const text: string[] = []
  const lines: number[] = []
  const shielded: { line: number; text: string }[] = []
  let i = 0
  while (i < source.length) {
    if (!source[i].trim()) {
      text.push(source[i])
      lines.push(draft.lines[i])
      i++
      continue
    }
    let end = i
    while (end + 1 < source.length && source[end + 1].trim()) end++
    const run = source.slice(i, end + 1)
    const block = { text: run.join("\n"), first: i + 1, last: end + 1 }
    const done =
      block.text === UNREAD_NOTE ||
      (/^`{4,}$/.test(run[0]) && source[i - 2] === UNREAD_NOTE)
    if (!done && pick(block)) {
      text.push(...getShield(run))
      lines.push(
        draft.lines[i],
        draft.lines[i],
        draft.lines[i],
        ...draft.lines.slice(i, end + 1),
        draft.lines[end],
      )
      shielded.push({ line: draft.lines[i], text: block.text })
    } else {
      text.push(...run)
      lines.push(...draft.lines.slice(i, end + 1))
    }
    i = end + 1
  }
  return { draft: { text: text.join("\n"), lines }, shielded }
}
