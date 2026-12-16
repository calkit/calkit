/**
 * The hub's document editor for Typst: a preview compiled in the browser by
 * Typst itself, incrementally, so it updates as fast as one types, Calkit's
 * library and where its components came from, which the hub works out, and
 * comment threads as Typst line comments in Calkit's comment schema.
 */
import { ProjectsService, type Publication } from "../client"
import {
  type ComponentRef,
  type DocumentEngine,
  collectComponents,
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

const threadKey = (t: TexThread) => t.id ?? `line:${t.lineno}`

function changeThread(
  text: string,
  key: string,
  change: (t: TexThread) => TexThread,
): string {
  const lines = text.split("\n")
  const thread = parseComments(lines).find((t) => threadKey(t) === key)
  return thread ? editComment(lines, thread, change).join("\n") : text
}

// A call to one of Calkit's functions with its file, and key, written out,
// as `extract_components` in calkit/typst.py finds them
const CALL_RE =
  /#?\bck(value|figure|table|include)\(\s*"((?:[^"\\\n]|\\.)*)"(?:\s*,\s*"((?:[^"\\\n]|\\.)*)")?/g
// Text as a Typst string
const quote = (s: string) => JSON.stringify(s)

export function findTypstComponents(text: string): ComponentRef[] {
  // Without comments, keeping offsets
  const code = text.replace(/\/\*[\s\S]*?\*\/|\/\/[^\n]*/g, (m) =>
    m.replace(/[^\n]/g, " "),
  )
  return [...code.matchAll(CALL_RE)].map((m) => ({
    kind: m[1] as ComponentRef["kind"],
    path: JSON.parse(`"${m[2]}"`),
    ...(m[1] === "value" && m[3] ? { key: JSON.parse(`"${m[3]}"`) } : {}),
    from: m.index ?? 0,
  }))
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
  async loadComponents(ownerName, projectName, docPath, sources, fetched) {
    const body = await ProjectsService.postProjectTypstComponents({
      owner_name: ownerName,
      project_name: projectName,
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
    )
  },
  comments: {
    list(text) {
      const lines = text.split("\n")
      const threads = parseComments(lines).filter((t) => t.typst)
      const lineStarts = [0]
      for (let i = 0; i < text.length; i++) {
        if (text[i] === "\n") lineStarts.push(i + 1)
      }
      return {
        comments: threads.flatMap((t) =>
          t.entries.map((e, i) => ({
            id: i ? `${threadKey(t)}#${i}` : threadKey(t),
            parentId: i ? threadKey(t) : null,
            authorName: e.author,
            comment: e.text,
            created: e.date,
            resolved: t.resolved ? "resolved" : null,
            externalUrl: null,
            hasHighlight: !i,
            highlightText: i ? null : t.highlight,
          })),
        ),
        open: threads.filter((t) => !t.resolved).length,
        // The paragraph each is about, below it
        positions: new Map(
          threads.map((t) => [
            threadKey(t),
            lineStarts[Math.min(t.lineno + t.nlines, lineStarts.length) - 1],
          ]),
        ),
      }
    },
    // Above the paragraph the cursor is in, on what's selected when it
    // reads the same compiled, i.e., has no markup in it
    add(text, from, to, entry) {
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
    figure: (path, label, caption) =>
      `#ckfigure(${quote(path)}, caption: [${caption}]) <${label}>`,
    table: (path, label, caption) =>
      `#cktable(${quote(path)}, caption: [${caption}]) <${label}>`,
    value: (path, key, format) =>
      `#ckvalue(${quote(path)}, ${quote(key)}${format ? `, format: ${quote(format)}` : ""})`,
  },
}
