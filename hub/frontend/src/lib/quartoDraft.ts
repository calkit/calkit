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
 * display math, as Quarto 1 shows them, without their labels, which only
 * LaTeX reads. No line is added or removed.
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
    for (let j = i; j <= end; j++) {
      lines[j] = lines[j].replace(/\\label\{[^}]*\}/g, "")
    }
    lines[i] = lines[i].replace("\\begin", () => "$$\\begin")
    lines[end] = lines[end].replace(close, () => `${close}$$`)
    i = end
  }
  return lines.join("\n")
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
      // Longer than any run of backticks in it, so it can't end the block
      const longest = Math.max(
        0,
        ...(block.text.match(/`+/g) ?? []).map((t) => t.length),
      )
      const fence = "`".repeat(Math.max(4, longest + 1))
      text.push(UNREAD_NOTE, "", fence, ...run, fence)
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
