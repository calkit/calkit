import { describe, expect, it } from "vitest"

import { removeLeadingHeading, safeHref, trimForSave } from "./strings"

describe("trimForSave", () => {
  it("strips trailing whitespace and ends with exactly one newline", () => {
    expect(trimForSave("a   \nb\t\n")).toBe("a\nb\n")
    // Missing, single, and repeated trailing newlines all normalize
    expect(trimForSave("a")).toBe("a\n")
    expect(trimForSave("a\n")).toBe("a\n")
    expect(trimForSave("a\n\n\n")).toBe("a\n")
    // Trailing whitespace on otherwise blank trailing lines goes too
    expect(trimForSave("a\n  \n \n")).toBe("a\n")
    // Interior blank lines and leading indentation are left alone
    expect(trimForSave("a\n\n    b\n")).toBe("a\n\n    b\n")
    // CRLF line endings lose the stray carriage return
    expect(trimForSave("a\r\nb\r\n")).toBe("a\nb\n")
    // An empty document stays empty rather than gaining a newline
    expect(trimForSave("")).toBe("")
    expect(trimForSave("\n\n")).toBe("")
  })

  it("leaves lines the user didn't touch alone", () => {
    // A Markdown hard line break survives an edit elsewhere in the file
    const original = "one  \ntwo  \nthree\n"
    expect(trimForSave("one  \ntwo  \nedited\n", original)).toBe(
      "one  \ntwo  \nedited\n",
    )
    // ...but a line the user typed still gets trimmed
    expect(trimForSave("one  \ntwo  \nfour   \n", original)).toBe(
      "one  \ntwo  \nfour\n",
    )
    // A line whose trailing whitespace the user deliberately removed stays
    // removed rather than being restored
    expect(trimForSave("one\ntwo  \nthree\n", original)).toBe(
      "one\ntwo  \nthree\n",
    )
    // With no original, everything is trimmed as before
    expect(trimForSave("one  \ntwo  \n")).toBe("one\ntwo\n")
    // Markdown keeps a new hard break, but not stray spaces or tabs
    const md = { markdown: true }
    expect(trimForSave("one  \ntwo \nthree\t\n  \n", "", md)).toBe(
      "one  \ntwo\nthree\n",
    )
  })
})

describe("safeHref", () => {
  it("keeps http(s), mailto, and same-origin relative URLs", () => {
    expect(safeHref("https://github.com/a/b")).toBe("https://github.com/a/b")
    expect(safeHref("http://example.com")).toBe("http://example.com")
    expect(safeHref("mailto:a@b.org")).toBe("mailto:a@b.org")
    expect(safeHref("/a/b?c=d")).toBe("/a/b?c=d")
    expect(safeHref("#section")).toBe("#section")
  })
  it("drops script, protocol-relative, and unparseable URLs", () => {
    expect(safeHref("javascript:alert(1)")).toBeUndefined()
    expect(safeHref(" JavaScript:alert(1)")).toBeUndefined()
    expect(safeHref("javascript://github.com/%0Aalert(1)")).toBeUndefined()
    expect(safeHref("data:text/html,<script>alert(1)</script>")).toBeUndefined()
    expect(safeHref("vbscript:x")).toBeUndefined()
    expect(safeHref("//evil.com")).toBeUndefined()
    expect(safeHref("/\\evil.com")).toBeUndefined()
    expect(safeHref("/\t/evil.com")).toBeUndefined()
    expect(safeHref("not a url")).toBeUndefined()
    expect(safeHref("")).toBeUndefined()
    expect(safeHref(null)).toBeUndefined()
    expect(safeHref(undefined)).toBeUndefined()
  })
})

describe("removeLeadingHeading", () => {
  it("drops only a leading Markdown H1", () => {
    expect(removeLeadingHeading("# Project\n\nBody")).toBe("\nBody")
    // A deeper heading is content, not a duplicate of the page title
    expect(removeLeadingHeading("## Section\nBody")).toBe("## Section\nBody")
    // The calkit README opens with a centered logo, so its first line is an
    // HTML block that must survive or the markup is orphaned
    const centered = '<p align="center">\n<img src="logo.png">\n</p>'
    expect(removeLeadingHeading(centered)).toBe(centered)
    expect(removeLeadingHeading("Body only")).toBe("Body only")
    expect(removeLeadingHeading("")).toBe("")
    // One under blank lines or HTML comments, which don't show, goes too
    expect(
      removeLeadingHeading("<!-- TODO: review -->\n\n# Project\n\nBody"),
    ).toBe("<!-- TODO: review -->\n\n\nBody")
    expect(removeLeadingHeading("\n<!--\nnote\n-->\nProject\n===\nBody")).toBe(
      "\n<!--\nnote\n-->\nBody",
    )
    // But not one after anything that shows
    const shown = "<!-- a --> Intro\n# Project"
    expect(removeLeadingHeading(shown)).toBe(shown)
  })

  it("recognizes every leading H1 form", () => {
    // Closing hashes and trailing space are optional
    expect(removeLeadingHeading("# Project #\nBody")).toBe("Body")
    // Up to three leading spaces still make a heading...
    expect(removeLeadingHeading("   # Project\nBody")).toBe("Body")
    // ...but four make an indented code block, whose `#` is content
    expect(removeLeadingHeading("    # not a heading\nBody")).toBe(
      "    # not a heading\nBody",
    )
    // Setext H1: a paragraph line underlined with `=`
    expect(removeLeadingHeading("Project\n=====\n\nBody")).toBe("\nBody")
    // A `-` underline is an H2, which is content
    expect(removeLeadingHeading("Project\n-----\nBody")).toBe(
      "Project\n-----\nBody",
    )
  })
})
