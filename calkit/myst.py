"""Functionality for using MyST in Calkit projects."""

from __future__ import annotations

import dataclasses
import os
import posixpath
import re
import shlex
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from calkit.quarto import Component, QuartoValue

# A MyST plugin, written beside myst.yml, which lists it under
# project.plugins, in the folder Calkit writes Quarto's extension to
PLUGIN_PATH = "_plugins/calkit.mjs"
# What myst.yml lists to load the plugin
PLUGIN_CONFIG = f"project:\n  plugins:\n    - {PLUGIN_PATH}\n"
# A role showing a value, e.g., {ckvalue}`results/fit.json slope .2f`
_ROLE_RE = re.compile(r"\{(?P<name>ckvalue|ckrefval)\}`(?P<args>[^`]*)`")
# Inline code, found with roles blanked out
_INLINE_CODE_RE = re.compile(r"(?<!`)(`+)(?!`).+?(?<!`)\1(?!`)")
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
# The files MyST builds a project from
DOCUMENT_EXTS = (".md", ".ipynb")
# A fence: backticks or tildes opening a code block, or with a {name}, a
# directive, as colons always do, or closing one when it's bare
_FENCE_RE = re.compile(
    r"^\s*(?P<fence>`{3,}|~{3,}|:{3,})\s*"
    r"(?:\{(?P<name>[^}\s]+)\}\s*(?P<arg>(?:.*\S)?)|(?P<info>(?:.*\S)?))"
    r"\s*$"
)
# Its value up to its last non-space, so a long run of spaces matches in
# linear time
_OPTION_RE = re.compile(r"^\s*:(?P<key>[\w-]+):\s*(?P<value>(?:.*\S)?)\s*$")
# Directives whose content is read as it's written, like a code block's
LITERAL_DIRECTIVES = {
    "code",
    "code-block",
    "code-cell",
    "sourcecode",
    "math",
    "mermaid",
    "raw",
    "csv-table",
}
# Turns what Calkit recorded before building into MyST's AST, deciding
# nothing about what it says, which is decided in Python, the same as for
# Quarto, and tested there
PLUGIN_JS = r"""// Written by Calkit; changes are overwritten by 'calkit myst build'.
// Shows a file from the project with {ckfigure}, {cktable} for a CSV or
// TSV file, or {ckinclude} for anything else, and values with {ckvalue}
// and {ckrefval}, with where each came from collapsed under it, or for a
// value, behind a mark linking to it. Calkit works out the values and
// what that says before building, and writes it to
// .calkit/local/provenance; this only turns it into MyST's AST.
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";

const MARKDOWN_EXTS = new Set([".md"]);
const TABLE_DELIMITERS = { ".csv": ",", ".tsv": "\t" };
// Marks every format can show, e.g., LaTeX, which has neither ⓘ nor ⚠
const MARK = "†";
const WARNING_MARK = "!";

// The Calkit project's folder, which paths are relative to
function findProjectDir(start) {
  let dir = start;
  while (true) {
    if (fs.existsSync(path.join(dir, "calkit.yaml"))) {
      return dir;
    }
    const parent = path.dirname(dir);
    if (parent === dir) {
      return start;
    }
    dir = parent;
  }
}

function getRel(projectDir, fpath) {
  return path.relative(projectDir, fpath).split(path.sep).join("/");
}

// What Calkit recorded for a document, read each time, since 'myst start'
// keeps this loaded across rebuilds
function loadRecords(docPath) {
  const projectDir = findProjectDir(path.dirname(docPath));
  const fpath = path.join(
    projectDir, ".calkit", "local", "provenance",
    getRel(projectDir, docPath) + ".json",
  );
  try {
    return JSON.parse(fs.readFileSync(fpath, "utf8"));
  } catch {
    return null;
  }
}

function getSha1(fpath) {
  try {
    return crypto.createHash("sha1").update(fs.readFileSync(fpath))
      .digest("hex");
  } catch {
    return null;
  }
}

// What changed since Calkit recorded it, e.g., a figure made again by
// hand, or the document, e.g., in 'myst start', or null if nothing did
function getChanged(records, docPath, relPath, sha1) {
  const projectDir = findProjectDir(path.dirname(docPath));
  if (sha1 && getSha1(path.join(projectDir, relPath)) !== sha1) {
    return relPath;
  }
  if (records && records.source_sha1
    && getSha1(docPath) !== records.source_sha1) {
    return "this document";
  }
  return null;
}

function isOff(value) {
  return value === false
    || ["false", "no", "0", "off"].includes(String(value).toLowerCase());
}

// Paragraphs, text, links, and Mermaid are MyST's own nodes already
function convert(node) {
  if (node.type === "table") {
    return [{
      type: "table",
      children: node.children.map((row) => ({
        type: "tableRow",
        children: row.children.map((cell) => ({
          type: "tableCell",
          ...(cell.header ? { header: true } : {}),
          children: cell.children,
        })),
      })),
    }];
  }
  return [node];
}

function convertAll(nodes) {
  return (nodes || []).flatMap((node) => convert(node));
}

function text(value) {
  return { type: "text", value };
}

function getSummary(provenance, changed) {
  if (changed && provenance.state === "ok") {
    return [text(`⚠️ Recorded before ${changed} changed`)];
  }
  const out = [...provenance.summary];
  if (changed) {
    out.push(text(` · recorded before ${changed} changed`));
  }
  return out;
}

function getView(provenance, changed) {
  const out = [];
  if (changed) {
    out.push({
      type: "paragraph",
      children: [text(
        `Recorded before ${changed} changed; build the project with Calkit `
          + "to update this.",
      )],
    });
  }
  return [...out, ...convertAll(provenance.view)];
}

// Whether Calkit is building only exports, e.g., a PDF, which show values
// without views, and components' views only as a line saying what's wrong,
// as Quarto's non-HTML formats do, since MyST doesn't tell plugins
const EXPORTS_ONLY = process.env.CALKIT_MYST_EXPORTS_ONLY === "1";

// Collapsed, saying what's wrong while it is
function getDetails(summary, view, ok = false) {
  return {
    type: "details",
    class: "ck-provenance" + (ok ? " ck-ok" : ""),
    children: [{ type: "summary", children: summary }, ...view],
  };
}

function getUnrecorded() {
  return getDetails(
    [text("⚠️ No provenance recorded")],
    [{
      type: "paragraph",
      children: [
        text("Build with "),
        { type: "inlineCode", value: "calkit myst build" },
        text(" or "),
        { type: "inlineCode", value: "calkit run" },
        text("."),
      ],
    }],
  );
}

// A CSV or TSV file's rows, quoted fields included
function parseDelimited(content, delimiter) {
  const rows = [];
  let row = [];
  let field = "";
  let quoted = false;
  for (let i = 0; i < content.length; i++) {
    const c = content[i];
    if (quoted) {
      if (c === '"' && content[i + 1] === '"') {
        field += '"';
        i++;
      } else if (c === '"') {
        quoted = false;
      } else {
        field += c;
      }
    } else if (c === '"' && field === "") {
      quoted = true;
    } else if (c === delimiter) {
      row.push(field);
      field = "";
    } else if (c === "\n" || c === "\r") {
      if (c === "\r" && content[i + 1] === "\n") {
        i++;
      }
      row.push(field);
      rows.push(row);
      row = [];
      field = "";
    } else {
      field += c;
    }
  }
  if (field !== "" || row.length > 0) {
    row.push(field);
    rows.push(row);
  }
  return rows;
}

// A table's rows, read from its file as the document builds, so they're
// what it has now, up to as many as it says
function getTable(projectDir, src, limit) {
  const delimiter = TABLE_DELIMITERS[path.extname(src).toLowerCase()] || ",";
  let rows;
  try {
    const content = fs.readFileSync(path.join(projectDir, src), "utf8")
      .replace(/^﻿/, "");
    rows = parseDelimited(content, delimiter);
  } catch {
    rows = null;
  }
  if (!rows || rows.length === 0) {
    return [{
      type: "paragraph",
      children: [{ type: "emphasis", children: [text(`Can't read ${src}`)] }],
    }];
  }
  const cell = (value, header) => ({
    type: "tableCell",
    ...(header ? { header: true } : {}),
    children: [text(value)],
  });
  const [head, ...body] = rows;
  const out = [{
    type: "table",
    children: [
      { type: "tableRow", children: head.map((v) => cell(v, true)) },
      ...body.slice(0, limit).map((r) => ({
        type: "tableRow", children: r.map((v) => cell(v, false)),
      })),
    ],
  }];
  if (body.length > limit) {
    out.push({
      type: "paragraph",
      children: [{
        type: "emphasis",
        children: [text(
          (limit === 1 ? "First row of " : `First ${limit} rows of `) + src,
        )],
      }],
    });
  }
  return out;
}

function walk(node, visit) {
  visit(node);
  for (const child of node.children || []) {
    walk(child, visit);
  }
}

const OPTIONS = {
  label: { type: String, alias: ["name"], doc: "Label to refer to it." },
  provenance: { type: Boolean, doc: "Show where it came from (true)." },
};

function makeComponent(name, kind, options) {
  return {
    name,
    doc: `Show a ${kind} from the project, with where it came from.`,
    arg: { type: String, required: true, doc: "Its path in the project." },
    options: { ...OPTIONS, ...options },
    body: { type: "myst", doc: "The caption." },
    run(data, vfile, ctx) {
      const src = (data.arg || "").trim();
      const opts = data.options || {};
      const caption = data.body || [];
      const docPath = vfile.path ? path.resolve(vfile.path) : null;
      const records = docPath ? loadRecords(docPath) : null;
      const record = records ? (records.components || {})[src] : null;
      // Records are by what's written, the file by a POSIX path, where
      // Calkit found one the document names
      const relPath = record && record.path ? record.path
        : path.posix.normalize(src.replace(/\\/g, "/").replace(/^\/+/, ""));
      const projectDir = docPath
        ? findProjectDir(path.dirname(docPath)) : process.cwd();
      const docDir = docPath ? path.dirname(docPath) : projectDir;
      const url = record ? record.url
        : getRel(docDir, path.join(projectDir, relPath));
      // Numbered and referred to by its label, with the body as caption
      const container = (children) => {
        const out = { type: "container", kind, children };
        if (opts.label) {
          out.label = opts.label;
          out.identifier = opts.label.toLowerCase();
        }
        if (caption.length > 0) {
          const node = { type: "caption", children: caption };
          if (kind === "table") {
            children.unshift(node);
          } else {
            children.push(node);
          }
        }
        return out;
      };
      const out = [];
      if (kind === "figure") {
        // Named, for a viewer that knows the project to open what made it
        const image = {
          type: "image", url, data: { hProperties: { "data-ck-path": relPath } },
        };
        for (const key of ["width", "align", "alt"]) {
          if (opts[key]) {
            image[key] = opts[key];
          }
        }
        out.push(container([image]));
      } else if (kind === "table") {
        const limit = String(opts.rows).toLowerCase() === "all"
          ? Infinity : Number(opts.rows) || 100;
        const content = getTable(projectDir, relPath, limit);
        out.push(container([content[0]]), ...content.slice(1));
      } else {
        let content = null;
        if (MARKDOWN_EXTS.has(path.extname(src).toLowerCase())
          && ctx && ctx.parseMyst) {
          try {
            const included = path.join(projectDir, relPath);
            content = ctx.parseMyst(fs.readFileSync(included, "utf8"))
              .children;
            // Its images, relative to it, as the document finds them
            for (const node of content) {
              walk(node, (child) => {
                if (child.type === "image" && child.url
                  && !/^([a-z]+:|\/)/i.test(child.url)) {
                  child.url = getRel(
                    docDir, path.join(path.dirname(included), child.url),
                  );
                }
              });
            }
          } catch {
            content = null;
          }
        }
        out.push(...(content || [{
          type: "paragraph",
          children: [{ type: "inlineCode", value: src }],
        }]), ...caption);
      }
      if (isOff(opts.provenance)) {
        return out;
      }
      if (EXPORTS_ONLY) {
        if (record && record.provenance) {
          const changed = getChanged(
            records, docPath, relPath, record.sha1,
          );
          if (record.provenance.state !== "ok" || changed) {
            out.push({
              type: "paragraph",
              children: [{
                type: "emphasis",
                children: getSummary(record.provenance, changed),
              }],
            });
          }
        }
        return out;
      }
      if (!record) {
        out.push(getUnrecorded());
      } else if (record.provenance) {
        const changed = getChanged(records, docPath, relPath, record.sha1);
        out.push(getDetails(
          getSummary(record.provenance, changed),
          getView(record.provenance, changed),
          record.provenance.state === "ok" && !changed,
        ));
      }
      return out;
    },
  };
}

// A value's text as nodes, with the math a format like .2m writes, e.g.,
// 1.23 \times 10^{4}, as math, from the parts Calkit recorded it in
function getValueNodes(role) {
  if (!role.parts) {
    return [text(role.text)];
  }
  return role.parts.map((part) => (part.math === undefined
    ? text(part.text)
    : { type: "inlineMath", value: part.math }));
}

// Where a value's view is, at the end of its document, unique to it
function getValueId(projectDir, docPath, key) {
  const digest = crypto.createHash("sha1")
    .update(getRel(projectDir, docPath) + "\0" + key).digest("hex");
  return "ck-value-" + digest.slice(0, 12);
}

function makeValueRole(name) {
  return {
    name,
    doc: "Show a value from the pipeline, or quoted from a reference, as "
      + "its Quarto shortcode does, with where it came from.",
    body: { type: String, doc: "As the shortcode's arguments." },
    run(data, vfile) {
      const body = (data.body || "").trim();
      const docPath = vfile.path ? path.resolve(vfile.path) : null;
      const records = docPath ? loadRecords(docPath) : null;
      const role = records ? ((records.roles || {})[name] || {})[body] : null;
      if (!role) {
        return [text("??")];
      }
      // As Calkit read and formatted it, since MyST doesn't read results
      // files, so a mark says when the file changed since
      const out = getValueNodes(role);
      const value = (records.values || {})[role.key];
      if (!role.provenance || !value || !value.provenance || EXPORTS_ONLY) {
        return out;
      }
      const projectDir = findProjectDir(path.dirname(docPath));
      const changed = getChanged(records, docPath, role.path, value.sha1);
      const warn = value.provenance.state !== "ok" || changed !== null;
      const summary = getSummary(value.provenance, changed)
        .map((n) => n.value || "").join("");
      // A mark linking to where it came from, which MyST previews when
      // it's hovered, named for what it is
      out.push({
        type: "crossReference",
        identifier: getValueId(projectDir, docPath, role.key),
        label: getValueId(projectDir, docPath, role.key),
        ckValue: role.key,
        children: [{
          type: "abbreviation",
          // And what's wrong, if anything
          title: `Where ${role.text} came from`
            + (warn ? `: ${summary}` : ""),
          children: [{
            type: "superscript",
            children: [text(warn ? WARNING_MARK : MARK)],
          }],
        }],
      });
      return out;
    },
  };
}

// The views of the values the document shows, each collapsed, at its end,
// where their marks link to
const valueViews = {
  name: "calkit-value-views",
  stage: "document",
  plugin: () => (tree, vfile) => {
    const keys = [];
    walk(tree, (node) => {
      if (node.type === "crossReference" && node.ckValue
        && !keys.includes(node.ckValue)) {
        keys.push(node.ckValue);
      }
    });
    if (keys.length === 0 || !vfile.path || EXPORTS_ONLY) {
      return;
    }
    const docPath = path.resolve(vfile.path);
    const projectDir = findProjectDir(path.dirname(docPath));
    const records = loadRecords(docPath) || {};
    // Each value's file, by what it's recorded under
    const paths = {};
    for (const roles of Object.values(records.roles || {})) {
      for (const role of Object.values(roles)) {
        paths[role.key] = role.path;
      }
    }
    // A value with no record, e.g., one deleted since, gets no view
    const recorded = records.values || {};
    const views = keys.filter((key) => recorded[key]).map((key) => {
      const value = recorded[key];
      const changed = getChanged(records, docPath, paths[key], value.sha1);
      const provenance = value.provenance;
      // Titled by what it is, e.g., its key in a file, which the recorded
      // view starts with
      const intro = provenance.view.find((n) => n.type === "paragraph");
      const view = getView(
        { ...provenance, view: provenance.view.filter((n) => n !== intro) },
        changed,
      );
      const ok = provenance.state === "ok" && !changed;
      const id = getValueId(projectDir, docPath, key);
      // Its mark links to its first paragraph, which every export labels,
      // e.g., Typst, which doesn't label an admonition, or else to it
      const first = view.findIndex((n) => n.type === "paragraph");
      const target = { identifier: id, label: id };
      if (first !== -1) {
        view[first] = { ...view[first], ...target };
      }
      return {
        type: "admonition",
        kind: ok ? "note" : "warning",
        class: "dropdown ck-provenance" + (ok ? " ck-ok" : ""),
        ...(first === -1 ? target : {}),
        children: [
          {
            type: "admonitionTitle",
            // What it is, and only what's wrong, if anything
            children: [
              ...(intro ? intro.children : []),
              ...(ok ? [] : [text(": "), ...getSummary(provenance, changed)]),
            ],
          },
          ...view,
        ],
      };
    });
    tree.children.push({ type: "block", children: views });
  },
};

export default {
  name: "Calkit",
  directives: [
    makeComponent("ckfigure", "figure", {
      width: { type: String, doc: "Width, as on a figure." },
      align: { type: String, doc: "left, center, or right." },
      alt: { type: String, doc: "Alt text." },
      // Where it's exported from, which Calkit reads
      "google-slides": { type: String, doc: "Google Slides URL." },
      "google-drawings": { type: String, doc: "Google Drawings URL." },
      "google-docs": { type: String, doc: "Google Docs URL." },
      "google-sheets": { type: String, doc: "Google Sheets URL." },
      slide: { type: String, doc: "Slide ID." },
      "stage-name": { type: String, doc: "Export stage name." },
    }),
    makeComponent("cktable", "table", {
      rows: { type: String, doc: "Rows to show (100), or all." },
    }),
    makeComponent("ckinclude", "include", {}),
  ],
  roles: [makeValueRole("ckvalue"), makeValueRole("ckrefval")],
  transforms: [valueViews],
};
"""


def extract_document(
    text: str,
    document_path: str,
    read_text: Callable[[str], str | None] | None = None,
    results: dict[str, str | tuple[str, str]] | None = None,
    entities: dict | None = None,
) -> tuple[list[Component], list[tuple[str, str, QuartoValue]], list[str]]:
    """Find the ``ckfigure``, ``cktable``, and ``ckinclude`` directives in a
    MyST document, and the values it shows with ``ckvalue`` and
    ``ckrefval`` roles, in order, skipping code blocks and directives whose
    content is literal, e.g., ``{code-cell}``.

    A directive names its file, relative to the project, as LaTeX's
    ``\\ckfigure`` and the roles do, with options as ``:key: value`` lines or
    a YAML block. A role's content reads as Quarto's shortcode's arguments
    do, e.g., ``{ckvalue}`results/fit.json slope .2f```, and each is
    returned with its role's name and content, as the plugin finds it,
    leaving out comments and inline code, and including a directive's
    argument, e.g., an admonition's title. With ``read_text``, which reads
    a project path, or None if it can't, the files the document
    ``{include}``s, unless it's literally, are read too, relative to the
    file including them, as MyST reads them, as is Markdown it shows with
    ``ckinclude``, and returned, too. ``results`` maps declared results'
    names to their paths.
    """
    import calkit
    from calkit.markdown import MarkdownParseError
    from calkit.quarto import extract_values, get_component

    def get_options(lines: list[str]) -> dict:
        options: dict = {}
        if lines and lines[0].strip() == "---":
            block = []
            for line in lines[1:]:
                if line.strip() == "---":
                    break
                block.append(line)
            try:
                loaded = calkit.core._load_yaml_readonly("\n".join(block))
            except Exception:
                loaded = None
            if isinstance(loaded, dict):
                options = {str(k): str(v) for k, v in loaded.items()}
            return options
        for line in lines:
            option = _OPTION_RE.match(line)
            if option is None:
                break
            options[option.group("key")] = option.group("value")
        return options

    def add_roles(text: str, i: int, chain: tuple[str, ...]) -> None:
        # Read as Quarto's shortcode, on its line, so a mistake names it,
        # except in inline code, e.g., ``{ckvalue}`x` ``
        # With roles blanked, so their backticks aren't taken for code's
        masked = _ROLE_RE.sub(lambda m: " " * len(m.group()), text)
        code = [m.span() for m in _INLINE_CODE_RE.finditer(masked)]
        for role in _ROLE_RE.finditer(text):
            if any(start <= role.start() < end for start, end in code):
                continue
            # On its own, with its line set after, since padding it to its
            # line would take time growing with the square of the lines
            try:
                found = extract_values(
                    "{{< "
                    + role.group("name")
                    + " "
                    + role.group("args")
                    + " >}}",
                    chain[-1],
                    results=results,
                )
            except MarkdownParseError as e:
                raise MarkdownParseError(
                    e.message, path=e.path, line=i + 1
                ) from None
            if not found:
                raise MarkdownParseError(
                    f"Can't read {role.group()}", path=chain[-1], line=i + 1
                )
            values.append(
                (
                    role.group("name"),
                    role.group("args"),
                    dataclasses.replace(found[0], line=i + 1),
                )
            )

    def include(path: str, chain: tuple[str, ...]) -> None:
        path = posixpath.normpath(path)
        if read_text is None or path in chain:
            return
        included_text = read_text(path)
        if included_text is not None:
            if path not in included:
                included.append(path)
            scan(included_text, chain + (path,))

    def scan(text: str, chain: tuple[str, ...]) -> None:
        # The files being read, so ones that include each other stop, and
        # without HTML comments, which MyST doesn't show
        # Only up to the last closing, since an unclosed comment would
        # rescan the rest of the text from each opening
        end = text.rfind("-->")
        end = end + 3 if end >= 0 else 0
        text = (
            _HTML_COMMENT_RE.sub(
                lambda m: "\n" * m.group().count("\n"), text[:end]
            )
            + text[end:]
        )
        lines = text.splitlines()
        # Each open fence's character and length, and whether its content
        # is literal
        stack: list[tuple[str, int, bool]] = []
        for i, line in enumerate(lines):
            m = _FENCE_RE.match(line)
            fence = m.group("fence") if m is not None else ""
            closes = (
                m is not None
                and not m.group("name")
                and not m.group("info")
                and bool(stack)
                and stack[-1][0] == fence[0]
                and len(fence) >= stack[-1][1]
            )
            if stack and stack[-1][2]:
                if closes:
                    stack.pop()
                continue
            if m is None:
                # A comment, which MyST doesn't show
                if not line.lstrip().startswith("%"):
                    add_roles(line, i, chain)
                continue
            if closes:
                stack.pop()
                continue
            name = m.group("name")
            if name is None:
                # A code block, since colons only make directives
                if not fence.startswith(":"):
                    stack.append((fence[0], len(fence), True))
                continue
            stack.append((fence[0], len(fence), name in LITERAL_DIRECTIVES))
            arg = m.group("arg") or ""
            options = get_options(lines[i + 1 :])
            # A file included as it's written, e.g., as code, shows nothing,
            # with a bare ':literal:' flag meaning it is
            literal = "literal" in options and options[
                "literal"
            ].strip().lower() not in ("false", "no", "off", "0")
            if name == "include" and arg and not literal:
                # Relative to the file including it, as MyST reads it
                include(
                    posixpath.join(
                        posixpath.dirname(chain[-1]), arg.replace("\\", "/")
                    ),
                    chain,
                )
                continue
            component = get_component(
                name, arg, options, line=i + 1, entities=entities
            )
            if component is not None:
                component = dataclasses.replace(component, document=chain[-1])
                components.append(component)
                # Markdown it includes is read as part of the document
                if (
                    component.kind == "include"
                    and component.path.lower().endswith(".md")
                ):
                    include(component.path, chain)
                continue
            # E.g., an admonition's title
            add_roles(arg, i, chain)

    document_path = posixpath.normpath(Path(document_path).as_posix())
    components: list[Component] = []
    values: list[tuple[str, str, QuartoValue]] = []
    included: list[str] = []
    scan(text, (document_path,))
    return components, values, included


def find_documents(myst_dir: str, wdir: str | None = None) -> list[str]:
    """The documents a MyST project builds, as POSIX paths relative to
    ``wdir``, like ``myst_dir``: those its ``myst.yml``'s ``toc`` lists,
    files or patterns, or else, as MyST does without one, every Markdown
    file and notebook in its folder, except in ``_build``, folders starting
    with a dot, and ``node_modules``, either way leaving out what its
    ``exclude`` patterns match.
    """
    import fnmatch
    import glob

    import calkit

    def get_rel(fpath: str) -> str:
        return Path(os.path.relpath(fpath, root)).as_posix()

    def is_excluded(rel: str) -> bool:
        return any(
            fnmatch.fnmatch(rel, pattern)
            or fnmatch.fnmatch(rel, pattern.rstrip("/") + "/*")
            for pattern in exclude
        )

    def add_entries(entries: list) -> None:
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            if isinstance(entry.get("file"), str):
                rel = posixpath.normpath(entry["file"].replace("\\", "/"))
                # Without an extension, the file MyST finds for it
                if not rel.lower().endswith(DOCUMENT_EXTS):
                    rel = next(
                        (
                            rel + ext
                            for ext in DOCUMENT_EXTS
                            if os.path.isfile(os.path.join(root, rel + ext))
                        ),
                        rel,
                    )
                found.append(rel)
            if isinstance(entry.get("pattern"), str):
                found.extend(
                    sorted(
                        get_rel(f)
                        for f in glob.glob(
                            os.path.join(root, entry["pattern"]),
                            recursive=True,
                        )
                        if os.path.isfile(f)
                    )
                )
            add_entries(entry.get("children") or [])

    root = os.path.join(wdir or "", myst_dir)
    try:
        with open(os.path.join(root, "myst.yml"), encoding="utf-8") as f:
            config = calkit.core._load_yaml_readonly(f) or {}
    # Including invalid YAML, e.g., while it's being edited
    except Exception:
        config = {}
    project = config.get("project") if isinstance(config, dict) else None
    project = project if isinstance(project, dict) else {}
    exclude = project.get("exclude") or []
    exclude = [exclude] if isinstance(exclude, str) else list(exclude)
    found: list[str] = []
    if isinstance(project.get("toc"), list):
        add_entries(project["toc"])
    else:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(
                d
                for d in dirnames
                if not d.startswith(".")
                and d not in ("_build", "node_modules")
            )
            for name in sorted(filenames):
                if name.lower().endswith(DOCUMENT_EXTS):
                    found.append(get_rel(os.path.join(dirpath, name)))
    return [
        posixpath.normpath(posixpath.join(myst_dir, rel))
        for rel in dict.fromkeys(found)
        if not is_excluded(rel)
        and rel.lower().endswith(DOCUMENT_EXTS)
        and os.path.isfile(os.path.join(root, rel))
    ]


def get_plugin_problem(myst_dir: str, wdir: str | None = None) -> str | None:
    """Why the plugin that shows ``ckfigure``, ``cktable``, ``ckinclude``,
    ``ckvalue``, and ``ckrefval`` won't load for
    a MyST project, or None if it will, from what its ``myst.yml`` lists
    under ``project.plugins``.
    """
    import calkit

    fpath = os.path.join(wdir or "", myst_dir, "myst.yml")
    try:
        with open(fpath, encoding="utf-8") as f:
            config = calkit.core._load_yaml_readonly(f)
    except Exception:
        config = None
    project = (
        (config or {}).get("project") if isinstance(config, dict) else None
    )
    plugins = (
        (project or {}).get("plugins") if isinstance(project, dict) else None
    )
    for plugin in plugins or []:
        path = plugin.get("path") if isinstance(plugin, dict) else plugin
        if (
            isinstance(path, str)
            and posixpath.normpath(path.replace("\\", "/")) == PLUGIN_PATH
        ):
            return None
    return (
        "The ckfigure, cktable, and ckinclude directives and ckvalue and "
        "ckrefval roles need Calkit's MyST plugin listed in "
        f"{posixpath.join(myst_dir, 'myst.yml')}; add:\n\n{PLUGIN_CONFIG}"
    )


def get_target_paths(
    target_path: str, wdir: str | None = None
) -> tuple[str | None, str | None]:
    """The folder of the MyST project a target is in, i.e., where its
    ``myst.yml`` is, and the document it names, if any, both as POSIX
    paths relative to ``wdir``, like ``target_path``.

    The target is the project's folder, its ``myst.yml``, or a document in
    it, whose project is the nearest folder above it with a ``myst.yml``,
    without leaving ``wdir``. The folder is None if there's no
    ``myst.yml`` there.
    """

    def has_config(folder: str) -> bool:
        return os.path.isfile(os.path.join(wdir or "", folder, "myst.yml"))

    target = posixpath.normpath(target_path.replace("\\", "/"))
    if os.path.isdir(os.path.join(wdir or "", target)):
        return (target if has_config(target) else None), None
    if posixpath.basename(target) == "myst.yml":
        folder = posixpath.dirname(target) or "."
        return (folder if has_config(folder) else None), None
    folder = posixpath.dirname(target) or "."
    while not has_config(folder):
        if folder in (".", "") or folder.startswith(".."):
            return None, target
        folder = posixpath.dirname(folder) or "."
    return folder, target


# The export formats each 'myst build' option builds, as mystmd 1.14's
# getAllowedExportFormats has them, and the one it builds a document in
# that declares none
EXPORT_FLAGS = {
    "--pdf": (("pdf", "pdf+tex", "typst"), "pdf"),
    "--tex": (("tex", "pdf+tex"), "tex"),
    "--typst": (("typst",), "typst"),
    "--word": (("docx",), "docx"),
    "--docx": (("docx",), "docx"),
    "--md": (("md",), "md"),
    "--jats": (("xml",), "xml"),
    "--xml": (("xml",), "xml"),
    "--meca": (("meca",), "meca"),
    "--cff": (("cff",), "cff"),
}

# What mystmd names an export file by default and accepts, by format
_EXPORT_EXTS = {
    "docx": (".doc", ".docx"),
    "md": (".md",),
    "meca": (".zip", ".meca"),
    "pdf": (".pdf",),
    "pdf+tex": (".pdf", ".tex", ".zip"),
    "tex": (".tex", ".zip"),
    "typst": (".pdf", ".typ", ".typst", ".zip"),
    "xml": (".xml", ".jats"),
    "cff": (".cff",),
}

_EXT_TO_FORMAT = {
    ".pdf": "pdf",
    ".tex": "tex",
    ".doc": "docx",
    ".docx": "docx",
    ".md": "md",
    ".zip": "meca",
    ".meca": "meca",
    ".xml": "xml",
    ".jats": "xml",
    ".typ": "typst",
    ".typst": "typst",
    ".cff": "cff",
}


def get_slug(path: str) -> str:
    """The name mystmd gives what it exports from a file by default, from
    its name, e.g., ``my-paper`` for ``01_My Paper.md``.
    """
    name = posixpath.basename(path.replace("\\", "/"))
    for ext in (".myst.json", ".md", ".ipynb", ".tex", ".yml"):
        if name.lower().endswith(ext):
            name = name[: -len(ext)]
            break
    # Leading numbering is dropped, but not a year or a long number
    if not re.match(r"^[12][0-9]{3}", name) and not re.match(
        r"^[0-9]{5}", name
    ):
        name = re.sub(r"^[0-9_.-]+", "", name) or name
    name = name.replace("&", "-and-").lower()
    name = re.sub(r"[^a-z0-9-]+", "-", name)
    return re.sub(r"-+", "-", name).strip("-")[:50]


def get_build_outputs(
    myst_dir: str,
    document: str | None,
    args: list[str],
    wdir: str | None = None,
    documents: list[str] | None = None,
) -> dict[str, str | None]:
    """What ``myst build`` writes, built from a MyST project's folder with
    these arguments, given a document or not, each POSIX path relative to
    ``wdir``, like ``myst_dir`` and ``document``, with the format it's
    exported in, or None for a site.

    This follows mystmd 1.14's ``build``: the site goes to ``_build/site``,
    or ``_build/html`` with ``--html``, when ``myst.yml`` defines one and no
    document is given, with ``--site``, ``--html``, ``--all``, or no format.
    A document given is exported as its front matter declares, in the
    formats given, or else in each format given, to ``_build/exports``.
    Otherwise, what the project's documents and ``myst.yml`` declare is
    exported, in the formats given, or all with ``--all``. ``documents`` is
    the project's, if already found.
    """
    import json

    import calkit

    def load_yaml(text: str) -> dict:
        try:
            loaded = calkit.core._load_yaml_readonly(text)
        except Exception:
            return {}
        return loaded if isinstance(loaded, dict) else {}

    def get_front_matter(path: str) -> dict:
        try:
            with open(
                os.path.join(wdir or "", path), encoding="utf-8-sig"
            ) as f:
                text = f.read()
        except OSError:
            return {}
        # A notebook's is in its first cell
        if path.lower().endswith(".ipynb"):
            try:
                cells = json.loads(text).get("cells") or []
                source = cells[0].get("source", "") if cells else ""
            except (ValueError, AttributeError):
                return {}
            text = "".join(source) if isinstance(source, list) else source
        if not text.startswith("---"):
            return {}
        end = text.find("\n---", 3)
        return load_yaml(text[3:end]) if end != -1 else {}

    def get_exports(info: dict) -> list[dict]:
        exports = info.get("exports", info.get("export")) or []
        if not isinstance(exports, list):
            exports = [exports]
        valid = []
        for export in exports:
            # A string is a format, an extension, or a file to write
            if isinstance(export, str):
                if export.startswith("."):
                    export = {"format": _EXT_TO_FORMAT.get(export)}
                elif "." in export:
                    export = {"output": export}
                else:
                    export = {"format": export}
            if isinstance(export, dict):
                valid.append(export)
        return valid

    def get_format(export: dict) -> str | None:
        fmt = export.get("format")
        if fmt is not None and not isinstance(fmt, str):
            return None
        if fmt is not None:
            fmt = {"tex+pdf": "pdf+tex", "jats": "xml"}.get(fmt, fmt)
        if fmt and fmt != "pdf":
            return fmt
        output = export.get("output")
        ext = posixpath.splitext(output)[1] if isinstance(output, str) else ""
        pdf_format = (
            "pdf+tex" if isinstance(output, str) and not ext else "pdf"
        )
        template = export.get("template")
        if isinstance(template, str):
            for suffix, template_format in [
                ("-tex", pdf_format),
                ("-typst", "typst"),
                ("-docx", "docx"),
            ]:
                if template.endswith(suffix):
                    return template_format
        if fmt:
            return pdf_format
        return _EXT_TO_FORMAT.get(ext.lower()) or pdf_format

    def get_output(
        fmt: str, output: object, source: str, article: str
    ) -> str | None:
        if isinstance(output, str) and output:
            path = posixpath.normpath(
                posixpath.join(
                    posixpath.dirname(source), output.replace("\\", "/")
                )
            )
        elif fmt == "cff":
            path = myst_dir
        else:
            path = f"{build_dir}/exports"
            if fmt in ("tex", "typst"):
                path += f"/{get_slug(article)}_{fmt}"
        if not posixpath.splitext(path)[1]:
            name = "CITATION" if fmt == "cff" else get_slug(article)
            path = posixpath.join(path, name + _EXPORT_EXTS[fmt][0])
        # mystmd skips one with an extension its format doesn't write
        if posixpath.splitext(path)[1] not in _EXPORT_EXTS[fmt]:
            return None
        return posixpath.normpath(path)

    def add_declared(source: str, article: str, info: dict) -> int:
        n_added = 0
        for export in get_exports(info):
            fmt = get_format(export)
            if fmt not in _EXPORT_EXTS or (
                allowed is not None and fmt not in allowed
            ):
                continue
            path = get_output(fmt, export.get("output"), source, article)
            if path is not None:
                outputs.setdefault(path, fmt)
                n_added += 1
        return n_added

    build_dir = posixpath.normpath(posixpath.join(myst_dir, "_build"))
    config_path = posixpath.normpath(posixpath.join(myst_dir, "myst.yml"))
    try:
        with open(
            os.path.join(wdir or "", config_path), encoding="utf-8"
        ) as f:
            config = load_yaml(f.read())
    except OSError:
        config = {}
    project = config.get("project")
    project = project if isinstance(project, dict) else {}
    # Options, a file, and what follows '-o', which names the export
    options = args[: args.index("--")] if "--" in args else list(args)
    output_arg = None
    files = []
    flags = set()
    i = 0
    while i < len(options):
        arg = options[i]
        if arg in ("-o", "--output") and i + 1 < len(options):
            output_arg = options[i + 1]
            i += 1
        elif arg.startswith("--output="):
            output_arg = arg.split("=", 1)[1]
        elif arg.startswith("-"):
            flags.add(arg)
        else:
            files.append(arg)
        i += 1
    if document is not None:
        files.append(posixpath.relpath(document, myst_dir))
    files = [
        posixpath.normpath(posixpath.join(myst_dir, f.replace("\\", "/")))
        for f in files
    ]
    requested = list(
        dict.fromkeys(EXPORT_FLAGS[f][1] for f in EXPORT_FLAGS if f in flags)
    )
    build_all = bool(flags & {"-a", "--all"})
    # Any format with --all, or for a document given without one
    allowed = (
        None
        if build_all or (files and not requested)
        else {
            fmt
            for f in EXPORT_FLAGS
            if f in flags
            for fmt in EXPORT_FLAGS[f][0]
        }
    )
    outputs: dict[str, str | None] = {}
    # One export, named
    if output_arg is not None and len(files) == 1:
        output_path = output_arg.replace("\\", "/")
        fmt = (
            requested[0]
            if requested
            else _EXT_TO_FORMAT.get(posixpath.splitext(output_path)[1])
        )
        if fmt is not None:
            path = get_output(
                fmt, output_path, f"{myst_dir}/myst.yml", files[0]
            )
            if path is not None:
                outputs[path] = fmt
    elif files:
        # Each file's own exports, or else each format given, by default
        for path in files:
            if not add_declared(path, path, get_front_matter(path)):
                for fmt in requested:
                    out = get_output(fmt, None, path, path)
                    if out is not None:
                        outputs.setdefault(out, fmt)
    elif requested or build_all:
        if documents is None:
            documents = find_documents(myst_dir, wdir=wdir)
        for path in documents:
            add_declared(path, path, get_front_matter(path))
        # myst.yml's are named for the project's first document
        article = documents[0] if documents else config_path
        add_declared(config_path, article, project)
    # The site
    has_formats = bool(requested)
    if "site" in config and (
        build_all
        or (
            not files
            and (
                bool(flags & {"--site", "--html"})
                or ("--force" not in flags and not has_formats)
            )
        )
    ):
        name = "html" if "--html" in flags else "site"
        outputs[f"{build_dir}/{name}"] = None
    return outputs


def get_build_stage(
    target_path: str, ck_info: dict, wdir: str | None = None
) -> str | None:
    """The pipeline stage that builds a MyST target, a folder, its
    ``myst.yml``, or a document, relative to ``wdir``: a ``myst`` stage
    building the same, or else its whole project, or else a stage whose
    command runs ``calkit myst build`` from the project's folder.
    """
    myst_dir, document = get_target_paths(target_path, wdir=wdir)
    if myst_dir is None:
        return None
    stages = {
        str(name): stage
        for name, stage in (
            (ck_info.get("pipeline") or {}).get("stages") or {}
        ).items()
        if isinstance(stage, dict)
    }
    builds = {}
    for name, stage in stages.items():
        if stage.get("kind") == "myst" and isinstance(
            stage.get("target_path"), str
        ):
            builds[name] = get_target_paths(
                posixpath.join(stage.get("wdir") or "", stage["target_path"]),
                wdir=wdir,
            )
    for wanted in [(myst_dir, document), (myst_dir, None)]:
        for name, paths in builds.items():
            if paths == wanted:
                return name
    # A command stage's target is what follows the command, after its
    # options, from its wdir
    for name, stage in stages.items():
        command = stage.get("command")
        if not isinstance(command, str):
            continue
        match = re.search(r"\bcalkit myst build\b(.*)", command)
        if match is None:
            continue
        try:
            tokens = shlex.split(match.group(1))
        except ValueError:
            continue
        target = "."
        i = 0
        while i < len(tokens) and tokens[i] != "--":
            if tokens[i] in ("-e", "--environment"):
                i += 1
            elif not tokens[i].startswith("-"):
                target = tokens[i]
                break
            i += 1
        stage_myst_dir, _ = get_target_paths(
            posixpath.join(stage.get("wdir") or "", target), wdir=wdir
        )
        if stage_myst_dir == myst_dir:
            return name
    return None


def get_unlisted_paths(
    paths: list[str], stage: str, wdir: str | None = None
) -> list[str]:
    """The project paths a stage's documents show that aren't among the
    inputs ``dvc.yaml`` lists for it, or in one, nor its outputs, in order.

    Nothing is, if ``dvc.yaml`` doesn't have the stage yet, and a path that
    doesn't exist, which no stage makes, can't be an input, so it's left
    for its panel to say it's missing.
    """
    import calkit

    def under(path: str, parent: str) -> bool:
        return path == parent or path.startswith(parent.rstrip("/") + "/")

    def get_paths(dvc_stage: dict, key: str) -> list[str]:
        base = dvc_stage.get("wdir") or ""
        found = []
        for item in dvc_stage.get(key) or []:
            if isinstance(item, dict):
                item = item.get("path") or next(iter(item), None)
            if isinstance(item, str):
                found.append(posixpath.normpath(posixpath.join(base, item)))
        return found

    try:
        with open(os.path.join(wdir or "", "dvc.yaml"), encoding="utf-8") as f:
            dvc_yaml = calkit.core._load_yaml_readonly(f) or {}
    except OSError:
        return []
    dvc_stages = {
        name: s
        for name, s in (dvc_yaml.get("stages") or {}).items()
        if isinstance(s, dict)
    }
    if stage not in dvc_stages:
        return []
    listed = get_paths(dvc_stages[stage], "deps") + get_paths(
        dvc_stages[stage], "outs"
    )
    made = [p for s in dvc_stages.values() for p in get_paths(s, "outs")]
    return [
        path
        for path in dict.fromkeys(paths)
        if not any(under(path, p) for p in listed)
        and (
            os.path.exists(os.path.join(wdir or "", path))
            or any(under(path, p) for p in made)
        )
    ]


def get_role_values(
    roles: list[tuple[str, str, QuartoValue]],
    texts: list[str],
) -> dict[str, dict]:
    """What each role shows, by its name and content, as the plugin finds
    it: the value's text, formatted as Quarto and LaTeX format it, with
    math, e.g., from ``.2m``, in Unicode, and also in parts of text and math
    if it has any, what its provenance is recorded under, and whether to
    show it, for a document's record's ``roles``.

    The texts are as ``calkit.quarto.check_values`` writes them with
    ``math_style="marked"``.
    """
    from calkit.quarto import get_value_key
    from calkit.results import get_unicode_math, split_math

    by_role: dict[str, dict] = {}
    for (name, args, value), text in zip(roles, texts):
        parts = split_math(text)
        entry: dict = {
            "text": "".join(
                get_unicode_math(part) if is_math else part
                for part, is_math in parts
            ),
            "key": get_value_key(value),
            "path": value.path,
            "provenance": value.provenance,
        }
        if any(is_math for _, is_math in parts):
            entry["parts"] = [
                {"math" if is_math else "text": part}
                for part, is_math in parts
            ]
        by_role.setdefault(name, {})[args.strip()] = entry
    return by_role


def add_role_values(
    record_path: str,
    roles: list[tuple[str, str, QuartoValue]],
    texts: list[str],
) -> None:
    """Add what each role shows to a document's record, as
    ``get_role_values`` says."""
    import json

    import calkit

    with open(record_path, encoding="utf-8") as f:
        record = json.load(f)
    record["roles"] = get_role_values(roles, texts)
    calkit.core.write_if_changed(
        record_path, json.dumps(record, indent=2, ensure_ascii=False) + "\n"
    )


# Quiets what the plugin shows, for book-theme, which loads it if
# myst.yml lists it under site.options.style
PLUGIN_CSS = """/* Written by Calkit; changes are overwritten by 'calkit myst build'. */
/* Where something came from, collapsed under it as a small, muted line,
   as in Quarto, saying what's wrong in a warning color while collapsed */
details.ck-provenance {
  border: none !important;
  box-shadow: none !important;
  background: none !important;
  margin: -0.25rem 0 1rem !important;
  border-radius: 0 !important;
}
details.ck-provenance > summary {
  display: inline-block !important;
  min-height: 0 !important;
  padding: 0 !important;
  background: none !important;
  box-shadow: none !important;
  list-style: none;
  font-size: 0.85rem !important;
  font-weight: normal !important;
  color: inherit;
  opacity: 0.7;
}
details.ck-provenance > summary::-webkit-details-marker {
  display: none;
}
details.ck-provenance > summary::before {
  content: "\\25B8\\00a0";
}
details.ck-provenance[open] > summary::before {
  content: "\\25BE\\00a0";
}
details.ck-provenance > summary > *,
details.ck-provenance > summary > * > * {
  display: inline !important;
  color: inherit !important;
}
details.ck-provenance > summary svg {
  display: none !important;
}
details.ck-provenance:not(.ck-ok) > summary {
  opacity: 1;
  color: #b35900;
  font-weight: 600 !important;
}
.dark details.ck-provenance:not(.ck-ok) > summary {
  color: #f0a04b;
}
details.ck-provenance[open] > .details-body {
  border-left: 2px solid rgba(128, 128, 128, 0.35);
  margin: 0.25rem 0 0 0.2rem;
  padding: 0 0 0 0.75rem !important;
  font-size: 0.9rem;
}
"""
PLUGIN_CSS_PATH = "_plugins/calkit.css"


def write_plugin(myst_dir: str, wdir: str | None = None) -> None:
    """Write the plugin and its stylesheet beside a MyST project's
    ``myst.yml``, leaving them alone if they're already right, so their
    timestamps don't change, as well as any a newer Calkit wrote, and never
    writing through a link.
    """
    from calkit.core import write_generated

    for path, content in [
        (PLUGIN_PATH, PLUGIN_JS),
        (PLUGIN_CSS_PATH, PLUGIN_CSS),
    ]:
        write_generated(
            os.path.join(wdir or "", myst_dir, *path.split("/")),
            content,
            project_dir=wdir or ".",
        )
