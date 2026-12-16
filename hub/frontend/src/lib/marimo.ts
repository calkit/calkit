/**
 * Opening a marimo notebook in the hub's in-browser marimo editor, and
 * reading back what it saves.
 */
import {
  compressToEncodedURIComponent,
  decompressFromEncodedURIComponent,
} from "lz-string"

/** What the editor page posts with the code marimo saves. */
export const MARIMO_CODE_MESSAGE_KIND = "calkit-marimo-code"

/** Whether a Python file is a marimo notebook, as Calkit decides it. */
export function isMarimoNotebook(source: string): boolean {
  return source.includes("marimo.App(")
}

/**
 * A notebook's code with a `# /// script` block naming what the browser
 * installs, so it runs with the packages of the environment its stage runs
 * in. One that declares its own is left as it is.
 *
 * Returns the block added, if any, so it can be taken off what's saved.
 */
export function withScriptBlock(
  source: string,
  packages: string[],
): { code: string; block: string } {
  if (/^# \/\/\/ script$/m.test(source) || !packages.length) {
    return { code: source, block: "" }
  }
  const deps = Array.from(new Set(["marimo", ...packages]))
  const block = [
    "# /// script",
    "# dependencies = [",
    ...deps.map((d) => `#     "${d}",`),
    "# ]",
    "# ///",
    "",
    "",
  ].join("\n")
  return { code: block + source, block }
}

/** The editor page's URL, carrying the notebook in its fragment. */
export function getEditorUrl(
  apiUrl: string,
  code: string,
  filename: string,
): string {
  const query = new URLSearchParams({ filename })
  return (
    `${apiUrl.replace(/\/$/, "")}/marimo/editor?${query}` +
    `#code/${compressToEncodedURIComponent(code)}`
  )
}

/**
 * The code in a message the editor page posted, without the block
 * `withScriptBlock` added, or null if it isn't one.
 */
export function getSavedCode(data: unknown, block: string): string | null {
  if (
    typeof data !== "object" ||
    data === null ||
    (data as { kind?: unknown }).kind !== MARIMO_CODE_MESSAGE_KIND ||
    typeof (data as { code?: unknown }).code !== "string"
  ) {
    return null
  }
  const code = decompressFromEncodedURIComponent(
    (data as { code: string }).code,
  )
  if (!code) return null
  return block && code.startsWith(block) ? code.slice(block.length) : code
}
