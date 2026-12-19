/**
 * Plain Markdown in the document editor: a light preview, as the hub shows
 * Markdown files elsewhere, for documents no MyST stage builds, which need
 * none of MyST's directives or Calkit's components.
 */
import pathB from "path-browserify"

import {
  type ComponentRef,
  type DocumentEngine,
  collectComponents,
} from "./documentEngine"
import { DocumentPreview } from "./documentPreview"
import type { FileKinds } from "./latexProject"
import { mystEngine } from "./mystProject"

const MARKDOWN_KINDS: FileKinds = {
  text: new Set(["md", "markdown"]),
  binary: new Set(["png", "jpg", "jpeg", "gif", "svg", "webp"]),
}

// Images a document shows, by the path written in it
function findImages(text: string): ComponentRef[] {
  const refs: ComponentRef[] = []
  for (const m of text.matchAll(/!\[[^\]]*\]\(\s*<?([^)\s>]+)>?[^)]*\)/g)) {
    if (/^(?:[a-z]+:|\/\/|#)/i.test(m[1])) continue
    refs.push({ kind: "figure", path: m[1], from: m.index ?? 0 })
  }
  return refs
}

export const markdownEngine: DocumentEngine = {
  name: "Markdown",
  credit: { label: "Markdown preview", href: "https://commonmark.org" },
  kinds: MARKDOWN_KINDS,
  editable: new Set(["md", "markdown"]),
  isProse: (path) => /\.(md|markdown)$/i.test(path),
  getPreviewPath: (activePath, docPath) =>
    /\.(md|markdown)$/i.test(activePath) ? activePath : docPath,
  createPreview: () =>
    new DocumentPreview(
      () =>
        new Worker(new URL("./markdownPreview.worker.ts", import.meta.url), {
          type: "module",
        }),
    ),
  renderDelayMs: 150,
  // Only the images it shows, which the preview writes into the page
  async loadComponents(ownerName, projectName, docPath, sources, fetched, ref) {
    const dir = pathB.dirname(docPath)
    const files = findImages(sources[docPath] ?? "").map((r) =>
      pathB.normalize(pathB.join(dir, decodeURI(r.path))),
    )
    return collectComponents(
      ownerName,
      projectName,
      MARKDOWN_KINDS,
      { written: {}, files },
      fetched,
      ref,
    )
  },
  // Kept in the source as for MyST, which reads the same Markdown
  comments: mystEngine.comments,
  syntax: {
    find: findImages,
    labeled: false,
    figure: (path, _label, caption) => `![${caption}](${path})`,
    table: (path, _label, caption) => `[${caption}](${path})`,
    value: (path, key) => `[${key}](${path})`,
  },
}
