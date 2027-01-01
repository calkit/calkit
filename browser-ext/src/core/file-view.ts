/**
 * A project file shown as what it is, i.e., an image, a PDF's first page,
 * or a table's first rows, in the extension's own pages, since a content
 * script can't load pdf.js.
 */
import * as pdfjsLib from "pdfjs-dist/legacy/build/pdf.mjs";
import workerUrl from "pdfjs-dist/legacy/build/pdf.worker.min.mjs?url";

pdfjsLib.GlobalWorkerOptions.workerSrc = workerUrl;

// The most of a table's rows shown, which is plenty to check it by
const MAX_TABLE_ROWS = 200;

/** A part of a file read from this machine. */
export interface FileChunk {
  size: number;
  /** Base64. */
  data: string;
}

/**
 * A file read from this machine a part at a time, since a message from
 * Calkit here can't be over 1 MB.
 */
export async function readFileParts(
  getChunk: (offset: number) => Promise<FileChunk>,
): Promise<Uint8Array> {
  const parts: Uint8Array[] = [];
  let offset = 0;
  let size = Infinity;
  while (offset < size) {
    const chunk = await getChunk(offset);
    size = chunk.size;
    const bytes = Uint8Array.from(atob(chunk.data), (c) => c.charCodeAt(0));
    if (!bytes.length) {
      break;
    }
    parts.push(bytes);
    offset += bytes.length;
  }
  const all = new Uint8Array(offset);
  let at = 0;
  for (const part of parts) {
    all.set(part, at);
    at += part.length;
  }
  return all;
}

/** Show a file's content in place of what an element holds. */
export async function showFile(
  shown: HTMLElement,
  path: string,
  data: Uint8Array,
): Promise<void> {
  // A table's first rows, as \\cktable lays it out
  if (/\.(csv|tsv)$/i.test(path)) {
    const delimiter = /\.tsv$/i.test(path) ? "\t" : ",";
    const rows = new TextDecoder()
      .decode(data)
      .split(/\r?\n/)
      .filter((row) => row.trim())
      .slice(0, MAX_TABLE_ROWS + 1)
      .map((row) =>
        row.split(delimiter).map((cell) => cell.trim().replace(/^"|"$/g, "")),
      );
    const table = document.createElement("table");
    for (const [i, row] of rows.entries()) {
      const tr = table.insertRow();
      for (const cell of row) {
        tr.append(
          Object.assign(document.createElement(i ? "td" : "th"), {
            textContent: cell,
          }),
        );
      }
    }
    shown.replaceChildren(table);
    return;
  }
  if (/\.pdf$/i.test(path)) {
    const doc = await pdfjsLib.getDocument({ data }).promise;
    const page = await doc.getPage(1);
    const box = shown.getBoundingClientRect();
    const unscaled = page.getViewport({ scale: 1 });
    const scale =
      Math.min(box.width / unscaled.width, box.height / unscaled.height, 3) *
      window.devicePixelRatio;
    const viewport = page.getViewport({ scale });
    const canvas = document.createElement("canvas");
    canvas.width = viewport.width;
    canvas.height = viewport.height;
    await page.render({ canvas, viewport }).promise;
    shown.replaceChildren(canvas);
    void doc.loadingTask.destroy();
    return;
  }
  const type = /\.svg$/i.test(path) ? "image/svg+xml" : "";
  const url = URL.createObjectURL(new Blob([data as BlobPart], { type }));
  const image = document.createElement("img");
  image.alt = path;
  // Kept only until it's drawn
  image.addEventListener("load", () => URL.revokeObjectURL(url));
  image.addEventListener("error", () => URL.revokeObjectURL(url));
  image.src = url;
  shown.replaceChildren(image);
}
