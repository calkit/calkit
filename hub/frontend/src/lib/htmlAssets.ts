/**
 * Inlines the files a project's HTML page loads by relative path, e.g., a
 * Quarto page's stylesheets, scripts, and figures, so the page shows in a
 * sandboxed frame, which has nowhere to load them from.
 */
import { decodeBase64Utf8 } from "./strings"

// A file's bytes as base64, or null if it can't be read
export type ReadAsset = (path: string) => Promise<string | null>

const MIME_TYPES: Record<string, string> = {
  png: "image/png",
  jpg: "image/jpeg",
  jpeg: "image/jpeg",
  gif: "image/gif",
  svg: "image/svg+xml",
  webp: "image/webp",
  avif: "image/avif",
  woff: "font/woff",
  woff2: "font/woff2",
  ttf: "font/ttf",
  otf: "font/otf",
  eot: "application/vnd.ms-fontobject",
  css: "text/css",
  js: "text/javascript",
  mjs: "text/javascript",
  json: "application/json",
}

// More than any page should load, so one can't make thousands of requests
const MAX_ASSETS = 200

/** Where a URL in a file points in the project, or null if it isn't a
 * relative path inside it, e.g., an https or data URL, an anchor, or one
 * reaching above the project.
 */
export function resolveAssetPath(url: string, fromPath: string): string | null {
  const trimmed = url.trim()
  if (
    !trimmed ||
    /^[a-z][a-z0-9+.-]*:/i.test(trimmed) ||
    trimmed.startsWith("//") ||
    trimmed.startsWith("/") ||
    trimmed.startsWith("#")
  )
    return null
  let target = trimmed.split(/[?#]/)[0]
  try {
    target = decodeURIComponent(target)
  } catch {
    // Left as written, e.g., a literal %
  }
  const parts = fromPath.split("/").slice(0, -1)
  for (const part of target.split("/")) {
    if (part === "..") {
      if (!parts.length) return null
      parts.pop()
    } else if (part && part !== ".") parts.push(part)
  }
  return parts.length ? parts.join("/") : null
}

/** Whether a page loads a stylesheet, script, or image by relative path. */
export function hasRelativeAssets(html: string, pagePath: string): boolean {
  const refs = html.matchAll(/<(?:link|script|img|source)\b[^>]*>/gi)
  for (const [tag] of refs) {
    const url = tag.match(/\b(?:href|src)\s*=\s*["']?([^"'\s>]+)/i)?.[1]
    if (url && resolveAssetPath(url, pagePath)) return true
  }
  return false
}

/** The page with what it loads by relative path embedded in it. Anything
 * that can't be read is left as it was.
 */
export async function inlineRelativeAssets(
  html: string,
  pagePath: string,
  read: ReadAsset,
): Promise<string> {
  const doc = new DOMParser().parseFromString(html, "text/html")
  const cache = new Map<string, Promise<string | null>>()
  const readOnce = (path: string) => {
    if (!cache.has(path)) {
      cache.set(
        path,
        cache.size < MAX_ASSETS
          ? read(path).catch(() => null)
          : Promise.resolve(null),
      )
    }
    return cache.get(path)!
  }
  const toDataUrl = async (path: string) => {
    const base64 = await readOnce(path)
    if (base64 == null) return null
    const ext = path.split(".").pop()?.toLowerCase() ?? ""
    return `data:${MIME_TYPES[ext] ?? "application/octet-stream"};base64,${base64}`
  }
  // A stylesheet's own url()s are from where it is, e.g., its fonts
  const inlineCss = async (css: string, cssPath: string) => {
    const urls = [...css.matchAll(/url\(\s*(["']?)([^"')]+)\1\s*\)/g)]
    const replacements = await Promise.all(
      urls.map(async ([, , url]) => {
        const path = resolveAssetPath(url, cssPath)
        return path ? toDataUrl(path) : null
      }),
    )
    let i = 0
    return css.replace(/url\(\s*(["']?)([^"')]+)\1\s*\)/g, (match) => {
      const dataUrl = replacements[i++]
      return dataUrl ? `url("${dataUrl}")` : match
    })
  }
  const jobs: Promise<void>[] = []
  for (const link of doc.querySelectorAll<HTMLLinkElement>(
    "link[rel~=stylesheet][href]",
  )) {
    const path = resolveAssetPath(link.getAttribute("href")!, pagePath)
    if (!path) continue
    jobs.push(
      readOnce(path).then(async (base64) => {
        if (base64 == null) return
        const style = doc.createElement("style")
        for (const name of ["id", "media", "data-mode"]) {
          const value = link.getAttribute(name)
          if (value != null) style.setAttribute(name, value)
        }
        style.textContent = await inlineCss(decodeBase64Utf8(base64), path)
        link.replaceWith(style)
      }),
    )
  }
  for (const script of doc.querySelectorAll<HTMLScriptElement>("script[src]")) {
    const path = resolveAssetPath(script.getAttribute("src")!, pagePath)
    if (!path) continue
    jobs.push(
      readOnce(path).then((base64) => {
        if (base64 == null) return
        script.removeAttribute("src")
        // So the script's own text can't end the element early
        script.textContent = decodeBase64Utf8(base64).replace(
          /<\/script/gi,
          "<\\/script",
        )
      }),
    )
  }
  for (const el of doc.querySelectorAll("img[src], source[src]")) {
    const path = resolveAssetPath(el.getAttribute("src")!, pagePath)
    if (!path) continue
    jobs.push(
      toDataUrl(path).then((dataUrl) => {
        if (dataUrl) el.setAttribute("src", dataUrl)
      }),
    )
  }
  for (const style of doc.querySelectorAll("style")) {
    if (!style.textContent?.includes("url(")) continue
    jobs.push(
      inlineCss(style.textContent, pagePath).then((css) => {
        style.textContent = css
      }),
    )
  }
  await Promise.all(jobs)
  return `<!DOCTYPE html>\n${doc.documentElement.outerHTML}`
}
