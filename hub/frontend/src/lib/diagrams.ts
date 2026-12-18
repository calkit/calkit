/**
 * Draws a page's Mermaid diagrams before it goes in a sandboxed frame,
 * which can't load Mermaid itself.
 */

// Mermaid diagrams drawn as SVG, by their source, since the page's sandbox
// can't load Mermaid itself
const diagrams = new Map<string, string>()
const MAX_DIAGRAMS = 100
let nDiagrams = 0

/** The page with its Mermaid diagrams drawn as SVG. */
export async function drawDiagrams(html: string): Promise<string> {
  // Calkit's provenance writes its own class, so Quarto doesn't draw them
  const re = /<pre class="(?:ck-)?mermaid">([\s\S]*?)<\/pre>/g
  const sources = [...html.matchAll(re)].map(
    (m) =>
      new DOMParser().parseFromString(m[1], "text/html").body.textContent ?? "",
  )
  const missing = sources.filter((src) => !diagrams.has(src))
  if (missing.length) {
    const { default: mermaid } = await import("mermaid")
    mermaid.initialize({ startOnLoad: false, securityLevel: "strict" })
    for (const src of missing) {
      const id = `ck-diagram-${nDiagrams++}`
      try {
        const { svg } = await mermaid.render(id, src)
        diagrams.set(src, svg)
      } catch {
        // Mermaid leaves its error drawing in the page when it fails
        document.getElementById(`d${id}`)?.remove()
        diagrams.set(src, "")
      }
      if (diagrams.size > MAX_DIAGRAMS) {
        diagrams.delete(diagrams.keys().next().value as string)
      }
    }
  }
  let i = 0
  return html.replace(re, (tag) => diagrams.get(sources[i++]) || tag)
}
