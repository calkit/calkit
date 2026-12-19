/**
 * Draws a page's Mermaid diagrams before it goes in a sandboxed frame,
 * which can't load Mermaid itself.
 *
 * They're drawn in a hidden frame of their own, without the hub's origin,
 * since a diagram's source comes from any project and Mermaid draws into
 * the page it runs in before it sanitizes anything.
 */

// Mermaid diagrams drawn as SVG, by their source
const diagrams = new Map<string, string>()
const MAX_DIAGRAMS = 100
// How long to wait for the frame to draw, before leaving the sources
const TIMEOUT_MS = 20000

// Runs Mermaid when it's sent, then draws each set of sources it's sent,
// one set at a time, since a drawing measures what's in the page, and once
// the page is shown and its fonts are loaded, since Mermaid measures text
const FRAME_SCRIPT = `
const shown = () => new Promise((resolve) => {
  if (document.visibilityState === "visible") return resolve()
  document.addEventListener("visibilitychange", function on() {
    if (document.visibilityState !== "visible") return
    document.removeEventListener("visibilitychange", on)
    resolve()
  })
})
let queue = Promise.resolve()
addEventListener("message", (e) => {
  const { code, id, sources } = e.data || {}
  if (code && !window.mermaid) {
    (0, eval)(code)
    mermaid.initialize({ startOnLoad: false, securityLevel: "strict" })
  }
  if (!sources) return
  queue = queue.then(async () => {
    await shown()
    await document.fonts.ready
    const svgs = []
    for (const [i, src] of sources.entries()) {
      try {
        svgs.push((await mermaid.render("d" + id + "-" + i, src)).svg)
      } catch {
        svgs.push("")
      }
      document.body.replaceChildren()
    }
    parent.postMessage({ ckDiagrams: id, svgs }, "*")
  })
})
`

let frameReady: Promise<HTMLIFrameElement> | null = null
let nRequests = 0

function getFrame(): Promise<HTMLIFrameElement> {
  frameReady ??= (async () => {
    const { default: code } = await import("mermaid/dist/mermaid.min.js?raw")
    const frame = document.createElement("iframe")
    frame.sandbox.add("allow-scripts")
    frame.setAttribute("aria-hidden", "true")
    frame.tabIndex = -1
    // Laid out, since Mermaid measures text, but out of sight
    frame.style.cssText =
      "position:fixed;left:-10000px;top:0;width:1200px;height:800px;" +
      "border:0;visibility:hidden"
    frame.srcdoc = `<!DOCTYPE html><html><body><script>${FRAME_SCRIPT}</script></body></html>`
    await new Promise<void>((resolve) => {
      frame.addEventListener("load", () => resolve(), { once: true })
      document.body.appendChild(frame)
    })
    frame.contentWindow?.postMessage({ code }, "*")
    return frame
  })()
  return frameReady
}

// SVG for each source, or "" for one Mermaid can't draw, or null if the
// frame didn't answer in time
async function drawInFrame(sources: string[]): Promise<string[] | null> {
  const frame = await getFrame()
  const id = nRequests++
  return new Promise((resolve) => {
    const done = (svgs: string[] | null) => {
      window.removeEventListener("message", onMessage)
      clearTimeout(timer)
      resolve(svgs)
    }
    const onMessage = (event: MessageEvent) => {
      if (
        event.source === frame.contentWindow &&
        event.data?.ckDiagrams === id &&
        Array.isArray(event.data.svgs)
      ) {
        done(
          sources.map((_, i) =>
            typeof event.data.svgs[i] === "string" ? event.data.svgs[i] : "",
          ),
        )
      }
    }
    const timer = setTimeout(() => done(null), TIMEOUT_MS)
    window.addEventListener("message", onMessage)
    frame.contentWindow?.postMessage({ id, sources }, "*")
  })
}

/** The page with its Mermaid diagrams drawn as SVG. */
export async function drawDiagrams(html: string): Promise<string> {
  // Calkit's provenance writes its own class, so Quarto doesn't draw them
  const re = /<pre class="(?:ck-)?mermaid">([\s\S]*?)<\/pre>/g
  const sources = [...html.matchAll(re)].map(
    (m) =>
      new DOMParser().parseFromString(m[1], "text/html").body.textContent ?? "",
  )
  const missing = [...new Set(sources.filter((src) => !diagrams.has(src)))]
  if (missing.length) {
    const svgs = await drawInFrame(missing)
    // Left as their sources this time, but tried again next time
    missing.forEach((src, i) => {
      if (svgs === null) return
      diagrams.set(src, svgs[i])
      if (diagrams.size > MAX_DIAGRAMS) {
        diagrams.delete(diagrams.keys().next().value as string)
      }
    })
  }
  let i = 0
  return html.replace(re, (tag) => diagrams.get(sources[i++]) || tag)
}
