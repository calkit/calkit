/**
 * Figures as pictures a slide can show: PNG, JPEG, and GIF as they are, and
 * a PDF's first page drawn as a PNG, as `calkit/pptx.py` puts them in.
 */
import { getExtension } from "./tags";

export const IMAGE_TYPES: Record<string, string> = {
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg",
  ".gif": "image/gif",
};
// What a PDF figure is drawn at, as the CLI's default
export const PDF_DPI = 300;

/** A picture ready to put in a slide. */
export interface Picture {
  base64: string;
  width: number;
  height: number;
}

/** Throw for a figure a slide can't show, saying what it can. */
export function checkFigurePath(path: string): void {
  const ext = getExtension(path);
  if (ext === ".svg") {
    throw new Error(
      `Can't show ${path} yet; export it to PNG or PDF to show it in a slide`,
    );
  }
  if (!(ext in IMAGE_TYPES) && ext !== ".pdf") {
    throw new Error(
      `A figure in a slide can be a PNG, JPEG, GIF, or PDF, not '${path}'`,
    );
  }
}

export function encodeBase64(bytes: Uint8Array): string {
  let binary = "";
  // In chunks, since spreading a big array overflows the call stack
  for (let i = 0; i < bytes.length; i += 0x8000) {
    binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  }
  return btoa(binary);
}

async function getImageSize(
  bytes: Uint8Array,
  type: string,
): Promise<{ width: number; height: number }> {
  const bitmap = await createImageBitmap(
    new Blob([bytes as Uint8Array<ArrayBuffer>], { type }),
  );
  const size = { width: bitmap.width, height: bitmap.height };
  bitmap.close();
  return size;
}

async function renderPdf(bytes: Uint8Array): Promise<Picture> {
  const pdfjs = await import("pdfjs-dist/legacy/build/pdf.mjs");
  const { default: workerUrl } = await import(
    "pdfjs-dist/legacy/build/pdf.worker.min.mjs?url"
  );
  pdfjs.GlobalWorkerOptions.workerSrc = workerUrl;
  // A copy, since pdf.js takes the buffer it's given, and files are cached
  const task = pdfjs.getDocument({ data: bytes.slice() });
  const pdf = await task.promise;
  try {
    const page = await pdf.getPage(1);
    const viewport = page.getViewport({ scale: PDF_DPI / 72 });
    const canvas = document.createElement("canvas");
    canvas.width = Math.ceil(viewport.width);
    canvas.height = Math.ceil(viewport.height);
    await page.render({ canvas, viewport }).promise;
    const url = canvas.toDataURL("image/png");
    return {
      base64: url.slice(url.indexOf(",") + 1),
      width: canvas.width,
      height: canvas.height,
    };
  } finally {
    await task.destroy();
  }
}

/** A figure file's bytes as a picture. */
export async function getPicture(
  bytes: Uint8Array,
  path: string,
): Promise<Picture> {
  checkFigurePath(path);
  const ext = getExtension(path);
  if (ext === ".pdf") {
    return renderPdf(bytes);
  }
  const size = await getImageSize(bytes, IMAGE_TYPES[ext]);
  return { base64: encodeBase64(bytes), ...size };
}

/** A box on a slide, in points. */
export interface Box {
  left: number;
  top: number;
  width: number;
  height: number;
}

/**
 * Where a picture goes to fill a box, e.g., a placeholder, keeping its
 * shape: as big as fits, centered.
 */
export function fitInBox(box: Box, width: number, height: number): Box {
  const scale = Math.min(box.width / width, box.height / height);
  const fitted = { width: width * scale, height: height * scale };
  return {
    left: box.left + (box.width - fitted.width) / 2,
    top: box.top + (box.height - fitted.height) / 2,
    ...fitted,
  };
}
