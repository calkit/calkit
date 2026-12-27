// Functionality for string manipulation and formatting

// Decode a base64 string as UTF-8 text. Plain `atob` returns a binary string
// where each char is one byte, which mangles any non-ASCII content (e.g.
// box-drawing characters) into Latin-1 mojibake.
export const decodeBase64Utf8 = (b64: string): string => {
  const bin = atob(b64)
  const bytes = new Uint8Array(bin.length)
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i)
  return new TextDecoder("utf-8").decode(bytes)
}

// The inverse, for text fetched separately that a viewer expects as base64.
export const encodeBase64Utf8 = (text: string): string => {
  let bin = ""
  for (const byte of new TextEncoder().encode(text)) {
    bin += String.fromCharCode(byte)
  }
  return btoa(bin)
}

// Drop a leading Markdown H1, whose text the surrounding page already shows,
// including one under blank lines or HTML comments.
// Only a heading is removed: a README can just as well open with an HTML
// block, e.g., a logo centered with `<p align="center">`, and splicing out that
// line would orphan the markup and break the layout.
export const removeLeadingHeading = (text: string): string => {
  const lines = text.split("\n")
  // Past blank lines and HTML comments, which don't show, e.g., a note to
  // whoever edits the file
  let k = 0
  let inComment = false
  for (; k < lines.length; k++) {
    const line = lines[k].trim()
    if (inComment) {
      inComment = !line.includes("-->")
    } else if (line.startsWith("<!--")) {
      const end = line.indexOf("-->")
      if (end < 0) inComment = true
      else if (line.slice(end + 3).trim()) break
    } else if (line) {
      break
    }
  }
  // ATX, with up to three leading spaces (four or more is an indented code
  // block, whose `#` is content). The trailing `#`s and the space before
  // them are optional, so a bare `#` counts too.
  if (/^ {0,3}#(\s|$)/.test(lines[k] ?? "")) {
    return [...lines.slice(0, k), ...lines.slice(k + 1)].join("\n")
  }
  // Setext: a paragraph line underlined by a run of `=`
  if (lines[k]?.trim() && /^ {0,3}=+\s*$/.test(lines[k + 1] ?? "")) {
    return [...lines.slice(0, k), ...lines.slice(k + 2)].join("\n")
  }
  return lines.join("\n")
}

export const capitalizeFirstLetter = (val: string) => {
  return val.charAt(0).toUpperCase() + val.slice(1)
}

export const formatTimestamp = (isoString: string) => {
  const date = new Date(isoString)
  return (
    date
      .toLocaleString("en-CA", {
        year: "numeric",
        month: "numeric",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        hour12: false,
      })
      .replace(/,/g, "") + " (UTC)"
  )
}

export const emailPattern = {
  value: /^[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}$/i,
  message: "Invalid email address",
}

export const namePattern = {
  value: /^[A-Za-z\s\u00C0-\u017F]{1,30}$/,
  message: "Invalid name",
}

export const passwordRules = (isRequired = true) => {
  const rules: any = {
    minLength: {
      value: 8,
      message: "Password must be at least 8 characters",
    },
  }

  if (isRequired) {
    rules.required = "Password is required"
  }

  return rules
}

export const confirmPasswordRules = (
  getValues: () => any,
  isRequired = true,
) => {
  const rules: any = {
    validate: (value: string) => {
      const password = getValues().password || getValues().new_password
      return value === password ? true : "The passwords do not match"
    },
  }

  if (isRequired) {
    rules.required = "Password confirmation is required"
  }

  return rules
}

/**
 * Clean up a document the way the project's pre-commit hooks would: no
 * trailing whitespace on any line, and exactly one newline at the end.
 *
 * Doing it in the editor keeps a save from landing a diff that the hooks
 * immediately rewrite, which would otherwise show up as a spurious change
 * the next time anyone touches the file.
 *
 * Pass `original` (the content as loaded) to leave alone any line that was
 * already there. Trailing whitespace is load-bearing in more formats than it
 * looks -- a Markdown hard line break, a `verbatim` block, an empty trailing
 * CSV field -- so a one-word edit shouldn't quietly rewrite the rest of the
 * file. Omit it to trim everything. Pass `markdown` to keep a new line's
 * hard break too, i.e., two or more spaces after text, as pre-commit's
 * `--markdown-linebreak-ext` does.
 */
export const trimForSave = (
  text: string,
  original?: string,
  opts?: { markdown?: boolean },
): string => {
  const keep = new Set(
    original === undefined
      ? []
      : original.split("\n").filter((line) => /[ \t\r]$/.test(line)),
  )
  const trimmed = text
    .split("\n")
    .map((line) =>
      keep.has(line)
        ? line
        : opts?.markdown && /\S {2,}\r?$/.test(line)
          ? line.replace(/\r$/, "")
          : line.replace(/[ \t\r]+$/, ""),
    )
    .join("\n")
    .replace(/\n+$/, "")
  // An empty document stays empty rather than becoming a lone newline.
  return trimmed === "" ? "" : `${trimmed}\n`
}

// The URL if it's safe to put in an href, i.e., same-origin relative or
// http(s)/mailto, so project data can't smuggle in a javascript: link.
export const safeHref = (url?: string | null): string | undefined => {
  if (!url) return undefined
  if (/^[/#]/.test(url)) {
    const base = "https://base.invalid"
    try {
      return new URL(url, base).origin === base ? url : undefined
    } catch {
      return undefined
    }
  }
  try {
    const { protocol } = new URL(url)
    return ["http:", "https:", "mailto:"].includes(protocol) ? url : undefined
  } catch {
    return undefined
  }
}
