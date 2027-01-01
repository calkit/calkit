/**
 * The hub's document editor for Typst: a preview compiled in the browser by
 * Typst itself, incrementally, so it updates as fast as one types, Calkit's
 * library and where its components came from, which the hub works out, and
 * comment threads as Typst line comments in Calkit's comment schema.
 */
import { ProjectsService, type Publication } from "../client"
import {
  type CommentPlace,
  type ComponentRef,
  type DocumentEngine,
  type SetupChange,
  collectComponents,
  getThreadKeys,
} from "./documentEngine"
import { DocumentPreview, MISSING_PATH } from "./documentPreview"
import {
  type TexThread,
  addComment,
  editComment,
  newCommentId,
  paragraphStart,
  parseComments,
} from "./latexComments"
import { type FileKinds, ext } from "./latexProject"

const TYPST_KINDS: FileKinds = {
  text: new Set([
    "typ",
    "yml",
    "yaml",
    "bib",
    "json",
    "csv",
    "tsv",
    "toml",
    "txt",
    "xml",
    "csl",
  ]),
  binary: new Set(["png", "jpg", "jpeg", "gif", "svg", "webp", "pdf"]),
}

/**
 * The Typst document a publication is compiled from, if it is one: a
 * `typst` stage's target, relative to its wdir.
 */
export function getTypstSourcePath(publication: Publication): string | null {
  const stage = publication.calkit_stage as
    | { kind?: string; target_path?: string; wdir?: string }
    | null
    | undefined
  if (stage?.kind !== "typst" || !stage.target_path) return null
  if (ext(stage.target_path) !== "typ") return null
  const wdir = stage.wdir?.replace(/\/+$/, "")
  return wdir && wdir !== "."
    ? `${wdir}/${stage.target_path}`
    : stage.target_path
}

// On what's selected, if it can be highlighted, in the paragraph it's in
function placeComment(text: string, from: number, to: number): CommentPlace {
  const lines = text.split("\n")
  const line = text.slice(0, from).split("\n").length
  const selected = text.slice(from, to).replace(/\s+/g, " ").trim()
  const highlight =
    selected && !/[*_`$#\\[\]<>@=/]/.test(selected) ? selected : null
  // Which time the highlight appears in its paragraph
  const start = paragraphStart(lines, line, true) ?? line
  const paragraphFrom = lines
    .slice(0, start - 1)
    .reduce((n, l) => n + l.length + 1, 0)
  const occ = highlight
    ? text.slice(paragraphFrom, from).replace(/\s+/g, " ").split(highlight)
        .length - 1
    : 0
  return { line, highlight, occ }
}

const getKeys = (threads: TexThread[]) =>
  getThreadKeys(threads.map((t) => ({ id: t.id, entry: t.entries[0] })))

// Typst's threads, not LaTeX's, which a .typ file could hold as text
const parseTypst = (lines: string[]) => parseComments(lines, ".typ")

function changeThread(
  text: string,
  key: string,
  change: (t: TexThread) => TexThread,
): string {
  const lines = text.split("\n")
  const threads = parseTypst(lines)
  const thread = threads[getKeys(threads).indexOf(key)]
  if (!thread) throw new Error("Comment not found; it may have changed")
  return editComment(lines, thread, change).join("\n")
}

// A call to one of Calkit's functions with its file, and key, written out,
// as `extract_components` in calkit/typst.py finds them
const CALL_RE =
  /#?\bck(value|figure|table|include)\(\s*"((?:[^"\\\n]|\\.)*)"(?:\s*,\s*"((?:[^"\\\n]|\\.)*)")?/g

// A Typst string's body as text, as `_unescape` in calkit/typst.py reads
// it, and Unicode escapes, e.g., \u{e9}
export function unescapeTypst(body: string): string {
  const escapes: Record<string, string> = {
    n: "\n",
    t: "\t",
    r: "\r",
    '"': '"',
    "\\": "\\",
  }
  return body.replace(/\\u\{([0-9a-fA-F]{1,6})\}|\\(.)/g, (m, hex, c) => {
    if (hex === undefined) return escapes[c] ?? c
    const code = Number.parseInt(hex, 16)
    return code <= 0x10ffff ? String.fromCodePoint(code) : m
  })
}

// Text as a Typst string
export function quoteTypst(text: string): string {
  const escapes: Record<string, string> = {
    "\\": "\\\\",
    '"': '\\"',
    "\n": "\\n",
    "\t": "\\t",
    "\r": "\\r",
  }
  return `"${text.replace(/[\\"\n\t\r]/g, (c) => escapes[c])}"`
}

// Text as Typst markup, e.g., a caption in brackets, with what it would
// read as markup escaped
export function escapeTypstMarkup(text: string): string {
  return text
    .replace(/[\\#$*_`<>@[\]~]|\/(?=[/*])/g, "\\$&")
    .replace(/^(\s*)([=+-]|\d+\.)/, "$1\\$2")
}

// Text with comments blanked, keeping offsets, and strings, which can hold
// what looks like one, e.g., a URL's //
function stripComments(text: string): string {
  let out = ""
  let i = 0
  while (i < text.length) {
    const c = text[i]
    if (c === '"') {
      // A string ends on its line, or it's a quote in the text
      const m = /"(?:[^"\\\n]|\\.)*"/y
      m.lastIndex = i
      const s = m.exec(text)
      const end = s ? m.lastIndex : i + 1
      out += text.slice(i, end)
      i = end
    } else if (text.startsWith("//", i)) {
      const end = text.indexOf("\n", i)
      const stop = end < 0 ? text.length : end
      out += " ".repeat(stop - i)
      i = stop
    } else if (text.startsWith("/*", i)) {
      const end = text.indexOf("*/", i + 2)
      const stop = end < 0 ? text.length : end + 2
      out += text.slice(i, stop).replace(/[^\n]/g, " ")
      i = stop
    } else {
      out += c
      i++
    }
  }
  return out
}

export function findTypstComponents(text: string): ComponentRef[] {
  return [...stripComments(text).matchAll(CALL_RE)].map((m) => ({
    kind: m[1] as ComponentRef["kind"],
    path: unescapeTypst(m[2]),
    ...(m[1] === "value" && m[3] ? { key: unescapeTypst(m[3]) } : {}),
    from: m.index ?? 0,
  }))
}

// Calkit's library imported into the file a component goes in, since each
// Typst file imports what it uses, after any imports at its top; the hub
// writes the library beside it
export function getTypstSetupChange(
  activePath: string,
  _docPath: string,
  texts: Map<string, string>,
): SetupChange | null {
  const text = texts.get(activePath) ?? ""
  if (/#?\bimport\s+"(?:[^"\n]*\/)?calkit\.typ"/.test(stripComments(text))) {
    return null
  }
  let from = 0
  for (const m of text.matchAll(/^#import\b[^\n]*(\n|$)/gm)) {
    if (text.slice(from, m.index).trim()) break
    from = m.index + m[0].length
  }
  const line = '#import "calkit.typ": *\n'
  const insert =
    from && !text.slice(0, from).endsWith("\n") ? `\n${line}` : line
  return { path: activePath, from, insert }
}

export const typstEngine: DocumentEngine = {
  name: "Typst",
  credit: { label: "Preview by Typst", href: "https://typst.app" },
  kinds: TYPST_KINDS,
  editable: new Set(["typ", "yml", "yaml", "bib", "csv", "tsv", "json"]),
  isProse: (path) => path.endsWith(".typ"),
  // A document includes the rest, so it's always what's shown
  getPreviewPath: (_activePath, docPath) => docPath,
  // Typst compiles only what an edit changed, in milliseconds
  updatesInPlace: true,
  renderDelayMs: 30,
  createPreview: () =>
    new DocumentPreview(
      () =>
        new Worker(new URL("./typstPreview.worker.ts", import.meta.url), {
          type: "module",
        }),
    ),
  async loadComponents(ownerName, projectName, docPath, sources, fetched, ref) {
    const body = await ProjectsService.postProjectTypstComponents({
      owner_name: ownerName,
      project_name: projectName,
      ref,
      typstComponentsRequest: { path: docPath, sources },
    }).then((response) => response.data)
    return collectComponents(
      ownerName,
      projectName,
      TYPST_KINDS,
      {
        ...body,
        written: {
          ...(body.written ?? {}),
          [MISSING_PATH]: JSON.stringify(body.missing ?? []),
        },
      },
      fetched,
      ref,
    )
  },
  comments: {
    list(text) {
      const lines = text.split("\n")
      const threads = parseTypst(lines)
      const keys = getKeys(threads)
      const lineStarts = [0]
      for (let i = 0; i < text.length; i++) {
        if (text[i] === "\n") lineStarts.push(i + 1)
      }
      return {
        comments: threads.flatMap((t, k) =>
          t.entries.map((e, i) => ({
            id: i ? `${keys[k]}#${i}` : keys[k],
            parentId: i ? keys[k] : null,
            authorName: e.author,
            comment: e.text,
            created: e.date,
            resolved: t.resolved ? "resolved" : null,
            externalUrl: null,
            hasHighlight: !i && !t.detached,
            highlightText: i ? null : t.highlight,
            detached: t.detached,
          })),
        ),
        open: threads.filter((t) => !t.resolved).length,
        // The paragraph each is about, below it
        positions: new Map(
          threads.map((t, k) => [
            keys[k],
            lineStarts[Math.min(t.lineno + t.nlines, lineStarts.length) - 1],
          ]),
        ),
      }
    },
    // Above the paragraph the cursor is in, on what's selected when it
    // reads the same compiled, i.e., has no markup in it
    place: placeComment,
    add(text, from, to, entry) {
      const lines = text.split("\n")
      const { line, highlight, occ } = placeComment(text, from, to)
      return addComment(lines, line, {
        entries: [entry],
        highlight,
        occ,
        resolved: false,
        id: newCommentId(),
        issue: null,
        attrs: [],
        typst: true,
      }).join("\n")
    },
    reply: (text, key, entry) =>
      changeThread(text, key, (t) => ({
        ...t,
        entries: [...t.entries, entry],
      })),
    resolve: (text, key, resolved) =>
      changeThread(text, key, (t) => ({ ...t, resolved })),
  },
  syntax: {
    find: findTypstComponents,
    getSetupChange: getTypstSetupChange,
    figure: (path, label, caption) =>
      `#ckfigure(${quoteTypst(path)}, caption: [${escapeTypstMarkup(caption)}]) <${label}>`,
    table: (path, label, caption) =>
      `#cktable(${quoteTypst(path)}, caption: [${escapeTypstMarkup(caption)}]) <${label}>`,
    value: (path, key, format) =>
      `#ckvalue(${quoteTypst(path)}, ${quoteTypst(key)}${format ? `, format: ${quoteTypst(format)}` : ""})`,
  },
}
