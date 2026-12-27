// @vitest-environment jsdom
import { describe, expect, it } from "vitest"

import {
  hasRelativeAssets,
  inlineRelativeAssets,
  resolveAssetPath,
} from "./htmlAssets"

const b64 = (text: string) => Buffer.from(text).toString("base64")

describe("resolveAssetPath", () => {
  it("resolves only relative paths that stay in the project", () => {
    const page = "names/quarto/names.html"
    expect(resolveAssetPath("names_files/a.css", page)).toBe(
      "names/quarto/names_files/a.css",
    )
    expect(resolveAssetPath("../../figures/fit.png?v=1#x", page)).toBe(
      "figures/fit.png",
    )
    expect(resolveAssetPath("./my%20fig.png", page)).toBe(
      "names/quarto/my fig.png",
    )
    expect(resolveAssetPath("100%.png", page)).toBe("names/quarto/100%.png")
    for (const url of [
      "https://cdn.x/y.js",
      "data:image/png;base64,AA",
      "//cdn.x/y.js",
      "/abs.css",
      "#top",
      "../../../outside.css",
      "",
    ])
      expect(resolveAssetPath(url, page)).toBeNull()
  })
})

describe("inlineRelativeAssets", () => {
  it("embeds stylesheets, their fonts, scripts, and images", async () => {
    const page = "doc/page.html"
    const html = `<html><head>
<link href="page_files/style.css" rel="stylesheet" id="main">
<link href="https://cdn.x/remote.css" rel="stylesheet">
<script src="page_files/app.js" type="module"></script>
<script src="missing.js"></script>
</head><body><img src="../figures/fit.png"><img src="https://x/y.png"></body></html>`
    const files: Record<string, string> = {
      "doc/page_files/style.css":
        "@font-face{src:url(fonts/i.woff2)} body{color:red}",
      "doc/page_files/fonts/i.woff2": "FONT",
      "doc/page_files/app.js": "const s = '</script>'",
      "figures/fit.png": "PNG",
    }
    const read = async (path: string) =>
      path in files ? b64(files[path]) : null
    expect(hasRelativeAssets(html, page)).toBe(true)
    expect(hasRelativeAssets('<img src="https://x/y.png">', page)).toBe(false)
    const out = await inlineRelativeAssets(html, page, read)
    expect(out).toContain('<style id="main">')
    expect(out).toContain(`url("data:font/woff2;base64,${b64("FONT")}")`)
    expect(out).toContain("body{color:red}")
    expect(out).toContain('href="https://cdn.x/remote.css"')
    expect(out).toContain("const s = '<\\/script>'")
    expect(out).not.toContain('src="page_files/app.js"')
    // What can't be read stays as it was
    expect(out).toContain('src="missing.js"')
    expect(out).toContain(`src="data:image/png;base64,${b64("PNG")}"`)
    expect(out).toContain('src="https://x/y.png"')
  })
})
