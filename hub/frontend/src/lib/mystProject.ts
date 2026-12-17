/**
 * The hub's document editor for MyST: a preview by MyST's own parser and
 * transforms, with Calkit's plugin, where its components came from, and
 * values, which the hub works out, and comment threads as the Markdown form
 * of Calkit's comment schema.
 */
import { ProjectsService, type Publication } from "../client"
import {
  type ComponentRef,
  type DocumentEngine,
  collectComponents,
  getValueArgs,
} from "./documentEngine"
import { DocumentPreview } from "./documentPreview"
import {
  type TexThread,
  addComment,
  editComment,
  markdownBlockStart,
  newCommentId,
  parseComments,
} from "./latexComments"
import type { FileKinds } from "./latexProject"

// Not a project's own plugins, which would run as the person viewing:
// Calkit's comes from the hub
const MYST_KINDS: FileKinds = {
  text: new Set([
    "md",
    "yml",
    "yaml",
    "bib",
    "json",
    "csv",
    "tsv",
    "toml",
    "css",
    "txt",
    "tex",
  ]),
  binary: new Set(["png", "jpg", "jpeg", "gif", "svg", "webp", "pdf"]),
}

/**
 * The MyST document a publication is built from, if it is one: a `myst`
 * stage's target when that's a document, or else its project's first
 * document among the stage's inputs, preferring `index.md`.
 */
export function getMystSourcePath(publication: Publication): string | null {
  const stage = publication.calkit_stage as
    | { kind?: string; target_path?: string; wdir?: string }
    | null
    | undefined
  if (stage?.kind !== "myst" || !stage.target_path) return null
  const wdir = stage.wdir?.replace(/\/+$/, "")
  const target =
    wdir && wdir !== "." ? `${wdir}/${stage.target_path}` : stage.target_path
  if (target.endsWith(".md")) return target
  const dir = target.replace(/\/?myst\.ya?ml$/, "").replace(/\/+$/, "")
  const prefix = dir && dir !== "." ? `${dir}/` : ""
  const docs = (publication.stage_info?.deps ?? []).filter(
    (p) => p.startsWith(prefix) && p.endsWith(".md"),
  )
  return docs.find((p) => p === `${prefix}index.md`) ?? docs[0] ?? null
}

const threadKey = (t: TexThread) => t.id ?? `line:${t.lineno}`

function changeThread(
  text: string,
  key: string,
  change: (t: TexThread) => TexThread,
): string {
  const lines = text.split("\n")
  const thread = parseComments(lines, ".md").find((t) => threadKey(t) === key)
  return thread ? editComment(lines, thread, change).join("\n") : text
}

// Calkit's directives and value roles, outside code blocks
export function findMystComponents(text: string): ComponentRef[] {
  const out: ComponentRef[] = []
  let fence: string | null = null
  let offset = 0
  for (const line of text.split("\n")) {
    const directive =
      /^\s*(?::{3,}|`{3,})\s*\{ck(figure|table|include)\}\s*(.*?)\s*$/.exec(
        line,
      )
    const f = /^\s*(`{3,}|~{3,})/.exec(line)
    if (directive && fence === null) {
      out.push({
        kind: directive[1] as ComponentRef["kind"],
        path: directive[2],
        from: offset,
      })
    } else if (f) {
      if (fence === null) fence = f[1]
      else if (line.trim().startsWith(fence)) fence = null
    } else if (fence === null) {
      for (const m of line.matchAll(/\{ckvalue\}`([^`]*)`/g)) {
        out.push({
          kind: "value",
          ...getValueArgs(m[1]),
          from: offset + (m.index ?? 0),
        })
      }
    }
    offset += line.length + 1
  }
  return out
}

export const mystEngine: DocumentEngine = {
  name: "MyST",
  credit: { label: "Preview by MyST", href: "https://mystmd.org" },
  kinds: MYST_KINDS,
  editable: new Set(["md", "yml", "yaml", "bib", "css"]),
  isProse: (path) => path.endsWith(".md"),
  // Each document is a page, so the one being edited is shown
  getPreviewPath: (activePath, docPath) =>
    activePath.endsWith(".md") ? activePath : docPath,
  createPreview: () =>
    new DocumentPreview(
      () =>
        new Worker(new URL("./mystPreview.worker.ts", import.meta.url), {
          type: "module",
        }),
    ),
  async loadComponents(ownerName, projectName, docPath, sources, fetched) {
    const body = await ProjectsService.postProjectMystComponents({
      owner_name: ownerName,
      project_name: projectName,
      mystComponentsRequest: { path: docPath, sources },
    }).then((response) => response.data)
    return collectComponents(
      ownerName,
      projectName,
      MYST_KINDS,
      { ...body, written: body.plugin ?? {} },
      fetched,
    )
  },
  comments: {
    list(text) {
      const lines = text.split("\n")
      const threads = parseComments(lines, ".md")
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
    // Above the block the cursor is in, on what's selected when it reads
    // the same rendered, i.e., has no Markdown in it
    add(text, from, to, entry) {
      const lines = text.split("\n")
      const line = text.slice(0, from).split("\n").length
      const selected = text.slice(from, to).replace(/\s+/g, " ").trim()
      const highlight =
        selected && !/[*_`[\]{}<>$\\]/.test(selected) ? selected : null
      // Which time the highlight appears in its block
      const start = markdownBlockStart(lines, line) ?? line
      const blockFrom = lines
        .slice(0, start - 1)
        .reduce((n, l) => n + l.length + 1, 0)
      const occ = highlight
        ? text.slice(blockFrom, from).replace(/\s+/g, " ").split(highlight)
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
        markdown: true,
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
    find: findMystComponents,
    figure: (path, label, caption) =>
      `:::{ckfigure} ${path}\n:label: ${label}\n${caption}\n:::`,
    table: (path, label, caption) =>
      `:::{cktable} ${path}\n:label: ${label}\n${caption}\n:::`,
    value: (path, key, format) =>
      `{ckvalue}\`${[path, key, format].filter(Boolean).join(" ")}\``,
  },
}
