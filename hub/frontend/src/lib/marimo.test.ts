import { compressToEncodedURIComponent } from "lz-string"
import { describe, expect, it } from "vitest"

import {
  MARIMO_CODE_MESSAGE_KIND,
  getEditorUrl,
  getSavedCode,
  isMarimoNotebook,
  withScriptBlock,
} from "./marimo"

const source = "import marimo\n\napp = marimo.App()\n"

describe("marimo notebooks in the browser", () => {
  it("tells a notebook from another module", () => {
    expect(isMarimoNotebook(source)).toBe(true)
    expect(isMarimoNotebook("import marimo\nx = 1\n")).toBe(false)
  })

  it("names the environment's packages unless the notebook does", () => {
    const { code, block } = withScriptBlock(source, ["numpy", "marimo"])
    expect(block).toBe(
      '# /// script\n# dependencies = [\n#     "marimo",\n#     "numpy",\n' +
        "# ]\n# ///\n\n",
    )
    expect(code).toBe(block + source)
    // One that declares its own environment keeps it
    const own = `# /// script\n# dependencies = ["pandas"]\n# ///\n${source}`
    expect(withScriptBlock(own, ["numpy"])).toEqual({ code: own, block: "" })
    // With nothing to install, marimo installs what's imported
    expect(withScriptBlock(source, [])).toEqual({ code: source, block: "" })
  })

  it("puts the notebook in the editor URL's fragment", () => {
    const url = new URL(
      getEditorUrl("https://api.example.com/", source, "nb.py"),
    )
    expect(url.origin + url.pathname).toBe(
      "https://api.example.com/marimo/editor",
    )
    expect(url.searchParams.get("filename")).toBe("nb.py")
    expect(url.hash).toBe(`#code/${compressToEncodedURIComponent(source)}`)
  })

  it("reads back what the editor saves, without the added block", () => {
    const { code, block } = withScriptBlock(source, ["numpy"])
    const edited = `${code}\n# edited\n`
    const message = {
      kind: MARIMO_CODE_MESSAGE_KIND,
      code: compressToEncodedURIComponent(edited),
    }
    expect(getSavedCode(message, block)).toBe(`${source}\n# edited\n`)
    expect(getSavedCode(message, "")).toBe(edited)
    for (const other of [
      null,
      "text",
      { kind: "other", code: message.code },
      { kind: MARIMO_CODE_MESSAGE_KIND, code: 1 },
      { kind: MARIMO_CODE_MESSAGE_KIND, code: "" },
    ]) {
      expect(getSavedCode(other, block)).toBeNull()
    }
  })
})
