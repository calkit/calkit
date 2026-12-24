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
import { type FileKinds, fetchOne } from "./latexProject"
import { mystEngine } from "./mystProject"

const MARKDOWN_KINDS: FileKinds = {
  text: new Set(["md", "markdown"]),
  binary: new Set(["png", "jpg", "jpeg", "gif", "svg", "webp"]),
}

// Images a document shows, by the path written in it, in Markdown, e.g.,
// ![](<a b.png>), or HTML, as READMEs often do
function findImages(text: string): ComponentRef[] {
  const refs: ComponentRef[] = []
  const pattern =
    /!\[[^\]]*\]\(\s*(?:<([^>\n]+)>|([^)\s]+))|<img\b[^>]*?\bsrc=["']([^"']+)["']/gi
  for (const m of text.matchAll(pattern)) {
    const path = m[1] ?? m[2] ?? m[3]
    if (/^(?:[a-z]+:|\/\/|#)/i.test(path)) continue
    refs.push({ kind: "figure", path, from: m.index ?? 0 })
  }
  return refs
}

// A path as written, which may be URL-encoded, e.g., "a%20b.png"
function decodePath(path: string): string {
  try {
    return decodeURI(path)
  } catch {
    return path
  }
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
    // As the project has it when there's no unsaved text, e.g., in a viewer
    const text =
      sources[docPath] ??
      (
        await fetchOne(
          ownerName,
          projectName,
          docPath,
          docPath,
          MARKDOWN_KINDS,
          ref,
        ).catch(() => null)
      )?.text ??
      ""
    const files = findImages(text).map((r) =>
      pathB.normalize(pathB.join(dir, decodePath(r.path))),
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
