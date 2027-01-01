"""Functionality for using Quarto in Calkit projects."""

from __future__ import annotations

import dataclasses
import json
import os
import posixpath
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    import calkit.latex

# A Quarto extension, so documents use the shortcode without listing it,
# written where Quarto looks for one: the Quarto project's folder, or the
# document's without one
EXTENSION_DIR = "_extensions/calkit"
EXTENSION_YML = """# Written by Calkit; changes are overwritten when the pipeline compiles
title: Calkit
author: Calkit
version: 1.0.0
quarto-required: ">=1.4.0"
contributes:
  shortcodes:
    - calkit.lua
  # Listed by a document as {at: pre-ast, path: calkit}, before Quarto's own
  # filters number figures and build callouts
  filters:
    - provenance.lua
"""
# The part of Python's format spec the shortcode formats the way Python
# does, e.g., "+,.2f", without a space for a sign, which Quarto trims
FORMAT_SPEC_RE = re.compile(r"^[+\-]?[,_]?(\.\d+[fFeEgGmr%]|[fFeEgGdmrs%]?)$")
# Text the shortcode would show changed, since Pandoc reads YAML strings as
# Markdown, e.g., *emphasis*, a backslash escape, HTML, or math
_YAML_MARKDOWN_RE = re.compile(r"[*\\<>`$^]|~~|\]\(|  |^\s|\s$")
# A field of a format written as a template, e.g., "{value:.1f} m/s"
_FORMAT_FIELD_RE = re.compile(r"\{([^{}]*)\}")
# A shortcode written {{</* ckvalue */>}} is Quarto's escaped form, shown
# literally, so it doesn't match. Its arguments stop at the next shortcode,
# so a long line, e.g., of spaces, matches in linear time
_SHORTCODE_ARGS = r"\s(?P<args>(?:(?!\{\{<|>\}\}).)*)>\}\}"
_SHORTCODE_RE = re.compile(r"\{\{<\s*ckvalue" + _SHORTCODE_ARGS)
# {{< ckrefval key name format >}}, a value quoted from a reference
_REFVAL_SHORTCODE_RE = re.compile(r"\{\{<\s*ckrefval" + _SHORTCODE_ARGS)
# Quarto's own shortcode for a cell's output from another document, e.g.,
# {{< embed analysis.ipynb#fig-decay >}}
_EMBED_RE = re.compile(r"\{\{<\s*embed\s+[\"']?(?P<path>[^\s#\"'>]+)")

# What the filter and the shortcodes share: reading what Calkit recorded
# for the document, and turning a provenance view into Pandoc's AST or
# HTML, deciding nothing about what it says, which is decided in Python
PROVENANCE_LUA_COMMON = r"""
local function read_file(fpath, mode)
  local f = io.open(fpath, mode or "r")
  if f == nil then
    return nil
  end
  local content = f:read("a")
  f:close()
  return content
end

-- A path as Python's posixpath.normpath writes it, so it's looked up as
-- Calkit recorded it, e.g., results/fit.json for ./results/fit.json
local function normpath(path)
  local parts = {}
  for part in (path:gsub("\\", "/")):gmatch("[^/]+") do
    if part == ".." and #parts > 0 and parts[#parts] ~= ".." then
      table.remove(parts)
    elseif part ~= "." then
      table.insert(parts, part)
    end
  end
  return #parts > 0 and table.concat(parts, "/") or "."
end

-- The Calkit project's folder, which paths are relative to
local function find_project_dir()
  local dir = pandoc.path.directory(quarto.doc.input_file)
  while true do
    if read_file(pandoc.path.join({dir, "calkit.yaml"})) ~= nil then
      return dir
    end
    local parent = pandoc.path.directory(dir)
    if parent == dir then
      return quarto.project.directory
        or pandoc.path.directory(quarto.doc.input_file)
    end
    dir = parent
  end
end

-- What Calkit recorded for this document, or false if nothing
local records = nil
local function load_records()
  if records ~= nil then
    return records
  end
  records = false
  local project_dir = find_project_dir()
  local rel = pandoc.path.make_relative(quarto.doc.input_file, project_dir)
  local content = read_file(pandoc.path.join({
    project_dir, ".calkit", "local", "provenance",
    (rel:gsub("\\", "/")) .. ".json",
  }))
  if content ~= nil then
    local ok, data = pcall(quarto.json.decode, content)
    if ok and type(data) == "table" then
      records = data
    end
  end
  return records
end

-- Whether the document changed since Calkit recorded it, e.g., in
-- 'quarto preview', which a notebook does by rendering with --execute
local outdated = nil
local function is_outdated(data)
  if outdated == nil then
    outdated = false
    local input = quarto.doc.input_file
    local notebook = input:lower():match("%.ipynb$")
    local content = read_file(input, "rb")
    if data and data.source_sha1 and content ~= nil and not notebook then
      outdated = pandoc.utils.sha1(content) ~= data.source_sha1
    end
  end
  return outdated
end

-- What changed since Calkit recorded it, e.g., a figure made again by
-- hand, or the document, which the view then says it's from before, or
-- nil if nothing did
local function get_changed(data, path, sha1)
  if sha1 then
    local content = read_file(
      pandoc.path.join({find_project_dir(), path}), "rb"
    )
    if content == nil or pandoc.utils.sha1(content) ~= sha1 then
      return path
    end
  end
  if is_outdated(data) then
    return "this document"
  end
  return nil
end

local inlines, blocks

-- Text as Str and Space inlines rather than one long Str
local function words(value)
  local out = pandoc.Inlines({})
  local first = true
  for piece in string.gmatch(tostring(value) .. " ", "([^ ]*) ") do
    if not first then
      out:insert(pandoc.Space())
    end
    if piece ~= "" then
      out:insert(pandoc.Str(piece))
    end
    first = false
  end
  return out
end

-- The project file or stage a node names, for a viewer that knows the
-- project, e.g., the hub's editor, to open
local function named(node)
  local attributes = {}
  if node.path then
    table.insert(attributes, {"data-ck-path", node.path})
  end
  if node.stage then
    table.insert(attributes, {"data-ck-stage", node.stage})
  end
  return pandoc.Attr("", {}, attributes)
end

local function inline(node)
  local kind = node.type
  if kind == "text" then
    return words(node.value or "")
  elseif kind == "strong" then
    return pandoc.Inlines({pandoc.Strong(inlines(node.children))})
  elseif kind == "emphasis" then
    return pandoc.Inlines({pandoc.Emph(inlines(node.children))})
  elseif kind == "inlineCode" then
    return pandoc.Inlines({pandoc.Code(node.value or "", named(node))})
  elseif kind == "link" then
    return pandoc.Inlines({
      pandoc.Link(inlines(node.children), node.url or "", "", named(node)),
    })
  end
  quarto.log.warning("Calkit provenance: unknown inline " .. tostring(kind))
  return pandoc.Inlines({})
end

inlines = function(nodes)
  local out = pandoc.Inlines({})
  for _, node in ipairs(nodes or {}) do
    out:extend(inline(node))
  end
  return out
end

local function data_table(node)
  local rows, columns = {}, 0
  local header = false
  for index, row in ipairs(node.children or {}) do
    local cells = {}
    for _, item in ipairs(row.children or {}) do
      if index == 1 and item.header then
        header = true
      end
      table.insert(cells, pandoc.Plain(inlines(item.children)))
    end
    columns = math.max(columns, #cells)
    table.insert(rows, cells)
  end
  -- Not pandoc.SimpleTable, which Quarto 2 doesn't implement
  local function to_row(cells)
    local out = {}
    for j = 1, columns do
      table.insert(out, pandoc.Cell({cells[j] or pandoc.Plain({})}))
    end
    return pandoc.Row(out)
  end
  local colspecs, head, body = {}, {}, {}
  for _ = 1, columns do
    table.insert(colspecs, {pandoc.AlignDefault, nil})
  end
  for index, cells in ipairs(rows) do
    table.insert(index == 1 and header and head or body, to_row(cells))
  end
  return pandoc.Table(
    pandoc.Caption(),
    colspecs,
    pandoc.TableHead(head),
    {{attr = pandoc.Attr(), body = body, head = {}, row_head_columns = 0}},
    pandoc.TableFoot()
  )
end

local function escape(value)
  return (value:gsub("&", "&amp;"):gsub("<", "&lt;"):gsub(">", "&gt;")
    :gsub('"', "&quot;"))
end

-- How a view looks; its graph is drawn by provenance.js when it's opened,
-- loading Mermaid then, since it can't measure text while it's hidden
local STYLE = [[
<style>
details.ck-provenance{margin:-.25rem 0 1rem;font-size:.85em;
  color:var(--bs-secondary-color,#6c757d)}
details.ck-provenance>summary{cursor:pointer;display:inline-block;
  list-style:none}
details.ck-provenance>summary::-webkit-details-marker{display:none}
details.ck-provenance>summary::before{content:"\25B8  "}
details.ck-provenance[open]>summary::before{content:"\25BE  "}
details.ck-provenance:not(.ck-ok)>summary,
details.ck-provenance.ck-outdated>summary{color:#b35900;font-weight:600}
details.ck-provenance[open]{
  border-left:2px solid var(--bs-border-color,#dee2e6);padding-left:.75rem}
.ck-value{cursor:pointer;border-bottom:1px dotted currentColor}
button.ck-value{all:unset;cursor:pointer;
  border-bottom:1px dotted currentColor}
button.ck-value:focus-visible{outline:2px solid #0d6efd;outline-offset:2px}
.ck-value:not(.ck-ok),.ck-value.ck-outdated{border-bottom-color:#b35900}
.ck-flagged::after{content:"⚠";color:#b35900;font-size:.7em;
  margin-left:.1em;vertical-align:super}
.ck-popover{max-width:min(48rem,92vw);max-height:80vh;overflow:auto;
  padding:1rem;border:1px solid var(--bs-border-color,#dee2e6);
  border-radius:.375rem;font-size:.9em;
  background:var(--bs-body-bg,Canvas);color:var(--bs-body-color,CanvasText)}
.ck-popover table{border-collapse:collapse;margin-bottom:1rem}
.ck-popover th,.ck-popover td{padding:.2rem .6rem;text-align:left;
  border-bottom:1px solid var(--bs-border-color,#dee2e6)}
.ck-provenance svg .nodeLabel,.ck-popover svg .nodeLabel{color:#1f1f1f}
.ck-provenance svg .flowchart-link,.ck-popover svg .flowchart-link{
  stroke:var(--bs-secondary-color,#6c757d)!important}
.ck-provenance svg marker path,.ck-popover svg marker path{
  fill:var(--bs-secondary-color,#6c757d)!important;
  stroke:var(--bs-secondary-color,#6c757d)!important}
</style>
]]
local assets_ready = false
local function add_assets()
  if assets_ready then
    return
  end
  local share = os.getenv("QUARTO_SHARE_PATH")
  local scripts, resources = {}, {}
  if share then
    local mermaid_path = pandoc.path.join({
      share, "formats", "html", "mermaid", "mermaid.min.js",
    })
    local data = load_records()
    if data and data.embeds_resources then
      -- Loaded with the page, which can't load anything later
      table.insert(scripts, mermaid_path)
    else
      -- Copied beside provenance.js, but only loaded when a view opens
      table.insert(resources, {name = "mermaid.min.js", path = mermaid_path})
    end
  end
  table.insert(scripts, quarto.utils.resolve_path("provenance.js"))
  quarto.doc.add_html_dependency({
    name = "calkit-provenance",
    scripts = scripts,
    resources = resources,
  })
  quarto.doc.include_text("in-header", STYLE)
  assets_ready = true
end

local function block(node)
  local kind = node.type
  if kind == "paragraph" then
    return pandoc.Blocks({pandoc.Para(inlines(node.children))})
  elseif kind == "table" then
    return pandoc.Blocks({data_table(node)})
  elseif kind == "mermaid" then
    if quarto.doc.is_format("html:js") then
      return pandoc.Blocks({
        pandoc.RawBlock(
          "html",
          '<pre class="ck-mermaid">' .. escape(node.value or "") .. "</pre>"
        ),
      })
    end
    return pandoc.Blocks({
      pandoc.CodeBlock(node.value or "", pandoc.Attr("", {"default"}, {})),
    })
  end
  quarto.log.warning("Calkit provenance: unknown block " .. tostring(kind))
  return pandoc.Blocks({})
end

blocks = function(nodes)
  local out = pandoc.Blocks({})
  for _, node in ipairs(nodes or {}) do
    out:extend(block(node))
  end
  return out
end

local function to_html(content)
  return (pandoc.write(pandoc.Pandoc(content), "html"):gsub("%s+$", ""))
end

local function get_classes(base, provenance, changed)
  return base .. " ck-" .. (provenance.state or "ok")
    .. (changed and " ck-outdated" or "")
end

-- The line shown while it's collapsed, which says what's wrong
local function get_summary(provenance, changed)
  if changed and (provenance.state or "ok") == "ok" then
    return words("⚠️ Recorded before " .. changed .. " changed")
  end
  local out = inlines(provenance.summary)
  if changed then
    out:extend(words(" · recorded before " .. changed .. " changed"))
  end
  return out
end

-- How it came to be, under a note if what it's about changed since
local function get_view(provenance, changed)
  local out = pandoc.Blocks({})
  if changed then
    out:insert(pandoc.Para(words(
      "Recorded before " .. changed .. " changed; render the document "
        .. "with Calkit to update this."
    )))
  end
  out:extend(blocks(provenance.view))
  return out
end
"""

# Shows where each file a page loads from came from, and makes values into
# buttons opening where they came from, except where a button can't go,
# e.g., in a heading or link
PROVENANCE_JS = r"""// Written by Calkit; changes are overwritten when the pipeline compiles.
(() => {
  const base = document.currentScript
    ? document.currentScript.src.replace(/[^/]*$/, "")
    : "";
  let loading = null;
  // Mermaid, loaded the first time a view with a graph opens, unless the
  // page already has it
  function loadMermaid() {
    if (window.mermaid) {
      return Promise.resolve(window.mermaid);
    }
    if (!loading) {
      loading = new Promise((resolve, reject) => {
        const script = document.createElement("script");
        script.src = base + "mermaid.min.js";
        script.onload = () => {
          window.mermaid.initialize({ startOnLoad: false });
          resolve(window.mermaid);
        };
        script.onerror = reject;
        document.head.appendChild(script);
      });
    }
    return loading;
  }
  async function draw(root) {
    const pres = root.querySelectorAll("pre.ck-mermaid:not([data-drawn])");
    if (pres.length === 0) {
      return;
    }
    let mermaid;
    try {
      mermaid = await loadMermaid();
    } catch {
      // Left as its source, e.g., in a page with everything embedded
      return;
    }
    for (const pre of pres) {
      pre.dataset.drawn = "true";
      const id = "ck-mermaid-" + Math.random().toString(36).slice(2);
      // One Mermaid can't draw stays as its source, not the rest
      try {
        const { svg } = await mermaid.render(id, pre.textContent);
        pre.innerHTML = svg;
      } catch {
        continue;
      }
    }
  }
  document.addEventListener("toggle", (event) => {
    const el = event.target;
    if (el.open || event.newState === "open") {
      draw(el);
    }
  }, true);
  function addButtons() {
    const spans = document.querySelectorAll("span.ck-value[data-ck-popover]");
    for (const span of spans) {
      if (span.closest("a, h1, h2, h3, h4, h5, h6, nav, .title, summary")) {
        continue;
      }
      const button = document.createElement("button");
      button.type = "button";
      button.className = span.className;
      button.title = span.title;
      button.setAttribute("popovertarget", span.dataset.ckPopover);
      button.setAttribute("aria-label", span.dataset.ckLabel);
      button.append(...span.childNodes);
      span.replaceWith(button);
    }
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", addButtons);
  } else {
    addButtons();
  }
})();
"""

# Leaves out comments in a document, which only Quarto 2 reads
STRIP_MARKS_LUA = r"""-- Comment marks, e.g., [>> Why?], removed, keeping text a [!! ...] mark
-- highlights, since only Quarto 2 reads them. Pandoc reads one with
-- attributes as a span starting with >>, and one without as text.
local QUARTO_2 = quarto.version ~= nil and quarto.version[1] >= 2

local function strip_marks(inlines)
  local out = pandoc.Inlines({})
  local mode, depth, skip_space = nil, 0, false
  local mark_i, mark_len = 0, 0
  local function add(el)
    if el.t == "Space" and (#out == 0 or out[#out].t == "Space") then
      return
    end
    out:insert(el)
  end
  for i, el in ipairs(inlines) do
    local start_len = #out
    local first = el.t == "Span" and el.content[1] or nil
    local marker = first and first.t == "Str" and first.text or nil
    if skip_space and el.t == "Space" then
      skip_space = false
    elseif mode == nil and el.t == "Span"
      and el.classes:includes("quarto-edit-comment") then
      skip_space = false
    elseif mode == nil and el.t == "Span"
      and el.classes:includes("quarto-highlight") then
      out:extend(el.content)
    elseif mode == nil and (marker == ">>" or marker == "!!")
      and (el.content[2] == nil or el.content[2].t == "Space") then
      if marker == "!!" then
        out:extend({table.unpack(el.content, 3)})
      end
    elseif el.t == "Str" then
      local s, p, kept = el.text, 1, {}
      while p <= #s do
        if mode == nil then
          local a = s:find("[", p, true)
          local next_el = inlines[i + 1]
          local m = a and s:sub(a + 1, a + 2)
          if a == nil then
            table.insert(kept, s:sub(p))
            break
          elseif (m == ">>" or m == "!!") and a + 2 == #s
            and next_el and next_el.t == "Space" then
            table.insert(kept, s:sub(p, a - 1))
            mode = m == ">>" and "comment" or "highlight"
            depth, skip_space = 1, true
            mark_i, mark_len = i, start_len
            p = a + 3
          else
            table.insert(kept, s:sub(p, a))
            p = a + 1
          end
        else
          local a = s:find("[%[%]]", p)
          if a == nil then
            if mode == "highlight" then
              table.insert(kept, s:sub(p))
            end
            break
          end
          depth = depth + (s:sub(a, a) == "[" and 1 or -1)
          if mode == "highlight" then
            table.insert(kept, s:sub(p, depth == 0 and a - 1 or a))
          end
          if depth == 0 then
            mode = nil
          end
          p = a + 1
        end
      end
      local text = table.concat(kept)
      if text ~= "" then
        add(pandoc.Str(text))
      end
    elseif mode ~= "comment" then
      add(el)
    end
  end
  -- A bracket that never closed wasn't a mark
  if mode ~= nil then
    local reverted = pandoc.Inlines({table.unpack(out, 1, mark_len)})
    reverted:extend({table.unpack(inlines, mark_i)})
    return reverted
  end
  return out
end

local function handle_inlines(inlines)
  if QUARTO_2 then
    return nil
  end
  return strip_marks(inlines)
end
"""

# Turns what Calkit recorded for each of a document's components into
# Pandoc's AST, deciding nothing about what it says
PROVENANCE_LUA = (
    r"""---@diagnostic disable: undefined-global
-- Written by Calkit; changes are overwritten when the pipeline compiles.
-- Shows a file from the project with ::: {.ckfigure src="figures/fit.png"},
-- .cktable for a CSV or TSV file, or .ckinclude for anything else, with
-- where it came from collapsed under it. Calkit decides what that says
-- before rendering, and writes it to .calkit/local/provenance; this only
-- turns it into Pandoc's AST. It has to run at pre-ast, so Quarto numbers
-- figures and tables after.
"""
    + PROVENANCE_LUA_COMMON
    + r"""
local KINDS = {ckfigure = "figure", cktable = "table", ckinclude = "include"}
local MARKDOWN_EXTS = {[".md"] = true, [".qmd"] = true}
local TABLE_READERS = {[".csv"] = "csv", [".tsv"] = "tsv"}
-- What a component takes for itself rather than passing to its figure
-- Calkit's, rather than the image's, including where a figure is exported
-- from, e.g., google-slides="<URL>", and its slide
local OWN_ATTRIBUTES = {
  src = true, rows = true, provenance = true, slide = true,
  ["stage-name"] = true,
  ["google-slides"] = true, ["google-drawings"] = true,
  ["google-docs"] = true, ["google-sheets"] = true,
}

local function is_off(value)
  value = (value or ""):lower()
  return value == "false" or value == "no" or value == "0" or value == "off"
end

-- The file's path relative to the document, as an image's is read, when
-- nothing's recorded to say it
local function get_url(path)
  return pandoc.path.make_relative(
    pandoc.path.join({find_project_dir(), path}),
    pandoc.path.directory(quarto.doc.input_file),
    true
  )
end

-- An image with the div's figure options and classes, e.g., fig-pos or
-- .lightbox, as Quarto reads them on one
local function get_image(el, url)
  local attributes = {}
  for key, value in pairs(el.attributes) do
    if not OWN_ATTRIBUTES[key] and key ~= "alt" then
      table.insert(attributes, {key, value})
    end
  end
  table.sort(attributes, function(a, b) return a[1] < b[1] end)
  local src = (el.attributes.src or ""):gsub("^/+", "")
  table.insert(attributes, {"data-ck-path", normpath(src)})
  local alt = el.attributes.alt and words(el.attributes.alt)
    or pandoc.Inlines({})
  return pandoc.Image(alt, url, "", pandoc.Attr("", el.classes, attributes))
end

-- A Quarto figure, numbered and cross-referenced by the div's id, with its
-- content as the caption, so citations and cross-references in it work
local function get_figure(el, content)
  if el.identifier == "" and #el.content == 0 then
    return content
  end
  return pandoc.Blocks({
    pandoc.Figure(
      content, {long = el.content}, pandoc.Attr(el.identifier, {}, {})
    ),
  })
end

-- Text with any byte that isn't part of UTF-8 replaced, which Pandoc
-- reads only
local function to_utf8(text)
  if utf8.len(text) then
    return text
  end
  local out, i = {}, 1
  while i <= #text do
    local byte = text:byte(i)
    local n = byte >= 0xF0 and 4 or byte >= 0xE0 and 3
      or byte >= 0xC0 and 2 or 1
    local piece = text:sub(i, i + n - 1)
    if utf8.len(piece) == 1 then
      table.insert(out, piece)
      i = i + n
    else
      table.insert(out, "\239\191\189")
      i = i + 1
    end
  end
  return table.concat(out)
end

-- A CSV or TSV file's rows, read when the document renders, so they're
-- what the file has now, up to as many as it says
local function get_table(path, rows)
  -- Rows of fields, quoted as RFC 4180 says, for where Pandoc has no CSV
  -- reader, e.g., Quarto 2
  local function read_delimited(text, sep)
    local out, row, field = {}, {}, {}
    local i, quoted = 1, false
    while i <= #text do
      local c = text:sub(i, i)
      if quoted then
        if c == '"' and text:sub(i + 1, i + 1) == '"' then
          table.insert(field, '"')
          i = i + 1
        elseif c == '"' then
          quoted = false
        else
          table.insert(field, c)
        end
      elseif c == '"' and #field == 0 then
        quoted = true
      elseif c == sep then
        table.insert(row, table.concat(field))
        field = {}
      elseif c == "\n" or c == "\r" then
        if c == "\r" and text:sub(i + 1, i + 1) == "\n" then
          i = i + 1
        end
        table.insert(row, table.concat(field))
        table.insert(out, row)
        row, field = {}, {}
      else
        table.insert(field, c)
      end
      i = i + 1
    end
    if #field > 0 or #row > 0 then
      table.insert(row, table.concat(field))
      table.insert(out, row)
    end
    return out
  end
  -- A table with the first row as its header, as Pandoc's reader makes
  local function to_table(fields)
    local width = 0
    for _, r in ipairs(fields) do
      width = math.max(width, #r)
    end
    local function to_row(r)
      local cells = {}
      for j = 1, width do
        table.insert(cells, pandoc.Cell({
          pandoc.Plain(pandoc.Inlines(r[j] or "")),
        }))
      end
      return pandoc.Row(cells)
    end
    local colspecs, body = {}, {}
    for _ = 1, width do
      table.insert(colspecs, {pandoc.AlignDefault, nil})
    end
    for k = 2, #fields do
      table.insert(body, to_row(fields[k]))
    end
    return pandoc.Table(
      pandoc.Caption(),
      colspecs,
      pandoc.TableHead({to_row(fields[1] or {})}),
      {{attr = pandoc.Attr(), body = body, head = {}, row_head_columns = 0}},
      pandoc.TableFoot()
    )
  end
  local _, ext = pandoc.path.split_extension(path)
  local reader = TABLE_READERS[ext:lower()] or "csv"
  local text = read_file(pandoc.path.join({find_project_dir(), path}), "rb")
  if text == nil then
    return pandoc.Blocks({pandoc.Para({
      pandoc.Emph(words("Can't read " .. path)),
    })})
  end
  -- Without a byte order mark, and with what isn't UTF-8 replaced
  text = to_utf8((text:gsub("^\239\187\191", "")))
  local ok, doc = pcall(pandoc.read, text, reader)
  if not ok then
    local fields = read_delimited(text, reader == "tsv" and "\t" or ",")
    if #fields > 0 then
      ok, doc = true, pandoc.Pandoc({to_table(fields)})
    end
  end
  if not ok or #doc.blocks == 0 or doc.blocks[1].t ~= "Table" then
    return pandoc.Blocks({pandoc.Para({
      pandoc.Emph(words("Can't read " .. path)),
    })})
  end
  local tbl = doc.blocks[1]
  local limit = rows == "all" and math.huge or tonumber(rows) or 100
  local bodies = tbl.bodies
  local body = bodies[1] and bodies[1].body or {}
  local n_rows = #body
  if n_rows > limit then
    -- Set back whole, since what's read from the table is a copy
    while #body > limit do
      table.remove(body)
    end
    bodies[1].body = body
    tbl.bodies = bodies
  end
  local out = pandoc.Blocks({tbl})
  if n_rows > limit then
    out:insert(pandoc.Para({pandoc.Emph(words(
      (limit == 1 and "First row of " or "First " .. limit .. " rows of ")
        .. path
    ))}))
  end
  return out
end

-- Collapsed under it in HTML, saying what's wrong while it is, and only
-- that, in a line, in other formats
local function get_provenance(provenance, changed, path)
  if quarto.doc.is_format("html:js") then
    add_assets()
    local summary = get_summary(provenance, changed)
    local classes = get_classes("ck-provenance", provenance, changed)
    local out = pandoc.Blocks({
      pandoc.RawBlock(
        "html",
        '<details class="' .. classes .. '" data-ck-path="' .. escape(path)
          .. '"><summary aria-label="'
          .. escape("Where " .. path .. " came from: "
            .. pandoc.utils.stringify(summary))
          .. '">' .. to_html({pandoc.Plain(summary)}) .. "</summary>"
      ),
    })
    out:extend(get_view(provenance, changed))
    out:insert(pandoc.RawBlock("html", "</details>"))
    return out
  end
  local line = provenance.line and inlines(provenance.line) or nil
  if changed then
    line = line or pandoc.Inlines({})
    if #line > 0 then
      line:insert(pandoc.Str(";"))
      line:insert(pandoc.Space())
    end
    line:extend(words("provenance recorded before " .. changed .. " changed"))
  end
  if line then
    return pandoc.Blocks({pandoc.Para({pandoc.Emph(line)})})
  end
  return pandoc.Blocks({})
end

local function unrecorded(path)
  if not quarto.doc.is_format("html:js") then
    return pandoc.Blocks({})
  end
  add_assets()
  return pandoc.Blocks({
    pandoc.RawBlock(
      "html",
      '<details class="ck-provenance ck-missing" data-ck-path="'
        .. escape(path) .. '"><summary>'
        .. "⚠️ No provenance recorded</summary>"
    ),
    pandoc.Para({
      pandoc.Str("Render"), pandoc.Space(), pandoc.Str("with"),
      pandoc.Space(), pandoc.Code("calkit quarto render"),
      pandoc.Space(), pandoc.Str("or"), pandoc.Space(),
      pandoc.Code("calkit run"), pandoc.Str("."),
    }),
    pandoc.RawBlock("html", "</details>"),
  })
end

local function component_div(el, kind)
  local src = el.attributes.src or ""
  local path = normpath(src:gsub("^/+", ""))
  local data = load_records()
  local record = data and (data.components or {})[src] or nil
  local url = record and record.url or get_url(path)
  local out = pandoc.Blocks({})
  if kind == "figure" then
    out:extend(get_figure(
      el, pandoc.Blocks({pandoc.Plain({get_image(el, url)})})
    ))
  elseif kind == "table" then
    local content = get_table(path, el.attributes.rows)
    if el.identifier ~= "" or #el.content > 0 then
      -- Quarto's own form of a table with a caption, which it numbers
      local caption = pandoc.utils.blocks_to_inlines(el.content)
      local float = pandoc.Blocks({content[1]})
      if #caption > 0 then
        float:insert(pandoc.Para(caption))
      end
      out:insert(pandoc.Div(float, pandoc.Attr(el.identifier, {}, {})))
      for index = 2, #content do
        out:insert(content[index])
      end
    else
      out:extend(content)
    end
  else
    local _, ext = pandoc.path.split_extension(path)
    local text = MARKDOWN_EXTS[ext:lower()]
      and read_file(pandoc.path.join({find_project_dir(), path})) or nil
    local content = text and pandoc.read(text, "markdown").blocks
      or pandoc.Blocks({pandoc.Para({pandoc.Code(src)})})
    content:extend(el.content)
    out:insert(pandoc.Div(content, pandoc.Attr(el.identifier, {}, {})))
  end
  if is_off(el.attributes.provenance) then
    return out
  end
  if record == nil then
    if data then
      quarto.log.warning(
        "Calkit recorded no provenance for " .. src .. "; is it in a "
          .. "place 'calkit quarto render' doesn't look, e.g., an include?"
      )
    end
    out:extend(unrecorded(path))
  elseif record.provenance then
    local changed = get_changed(data, path, record.sha1)
    out:extend(get_provenance(record.provenance, changed, path))
  end
  return out
end

"""
    + STRIP_MARKS_LUA
    + r"""
local function handle(el)
  for name, kind in pairs(KINDS) do
    if el.classes:includes(name) then
      el.classes = el.classes:filter(function(c) return c ~= name end)
      return component_div(el, kind)
    end
  end
  -- What these were called before, said rather than shown as a plain div
  if el.classes:includes("ckprovenance") then
    local body = pandoc.Blocks({
      pandoc.Para(words(
        "Use .ckfigure, .cktable, or .ckinclude rather than .ckprovenance."
      )),
    })
    body:extend(el.content)
    return pandoc.Div(
      body,
      pandoc.Attr("", {"callout-important"}, {{"title", "Not shown"}})
    )
  end
  return nil
end

return {{Inlines = handle_inlines}, {Div = handle}}
"""
)

# Shows a value with where it came from, marked as text a script makes a
# button opening a popover, except where a button can't go, saying what's
# wrong while it's closed, and shows only the value in other formats
VALUE_PROVENANCE_LUA = r"""
local n_popovers = 0
local superscripts = {
  ["0"] = "⁰", ["1"] = "¹", ["2"] = "²", ["3"] = "³", ["4"] = "⁴",
  ["5"] = "⁵", ["6"] = "⁶", ["7"] = "⁷", ["8"] = "⁸", ["9"] = "⁹",
  ["-"] = "⁻",
}
-- A value's text as inlines, with the math a format like .2m writes, e.g.,
-- 1.23 \times 10^{4}, which it puts between \2 and \3, which text in a
-- document or results file doesn't hold, as math
local function get_value_inlines(text)
  local out = pandoc.Inlines({})
  local pos = 1
  for start, tex, stop in text:gmatch("()\2([^\3]*)\3()") do
    if start > pos then
      out:insert(pandoc.Str(text:sub(pos, start - 1)))
    end
    out:insert(pandoc.Math("InlineMath", tex))
    pos = stop
  end
  if pos <= #text then
    out:insert(pandoc.Str(text:sub(pos)))
  end
  return out
end
-- A value's text with its math as Unicode, e.g., 1.23 × 10⁴, for a label
local function get_plain_text(text)
  return (text:gsub("\2([^\3]*)\3", function(tex)
    return (tex:gsub("^%-", "\u{2212}"):gsub(
      " \\times 10%^{(%-?%d+)}",
      function(exp)
        return " × 10" .. exp:gsub(".", superscripts)
      end
    ))
  end))
end
local function with_provenance(text, key, path, kwargs)
  local out = get_value_inlines(text)
  local flag = pandoc.utils.stringify(kwargs.provenance or ""):lower()
  if flag == "false" or flag == "no" or flag == "0" or flag == "off"
    or not quarto.doc.is_format("html:js") then
    return out
  end
  local data = load_records()
  local record = data and (data.values or {})[key] or nil
  if record == nil or not record.provenance then
    return out
  end
  add_assets()
  local provenance = record.provenance
  local changed = get_changed(data, path, record.sha1)
  n_popovers = n_popovers + 1
  local id = "ck-value-" .. n_popovers
  local summary = get_summary(provenance, changed)
  local warn = provenance.state ~= "ok" or changed ~= nil
  local label = "Where " .. get_plain_text(text) .. " came from"
  if warn then
    label = label .. ": " .. pandoc.utils.stringify(summary)
  end
  -- Headed by what it is, e.g., its key in a file, which names it
  local view = get_view(provenance, changed)
  local content = pandoc.Blocks({})
  if #view > 0 then
    content:insert(pandoc.Div({view[1]}, pandoc.Attr(id .. "-title", {}, {})))
  end
  content:insert(pandoc.Para(summary))
  for index = 2, #view do
    content:insert(view[index])
  end
  quarto.doc.include_text(
    "after-body",
    '<div id="' .. id .. '" popover class="ck-popover" role="dialog" '
      .. 'aria-labelledby="' .. id .. '-title">' .. to_html(content)
      .. "</div>"
  )
  -- Flagged with CSS, so a title, which Quarto makes text, gets only the
  -- value
  local inner = get_value_inlines(text)
  local classes = {"ck-value", "ck-" .. (provenance.state or "ok")}
  if changed then
    table.insert(classes, "ck-outdated")
  end
  if warn then
    table.insert(classes, "ck-flagged")
  end
  return pandoc.Inlines({pandoc.Span(inner, pandoc.Attr(
    "",
    classes,
    {
      {"data-ck-popover", id},
      {"data-ck-label", label},
      {"title", pandoc.utils.stringify(summary)},
    }
  ))})
end
"""

# Reads each value from its results file when the document renders, finding
# declared results' names in calkit.yaml, and formats it as Python would,
# which ``check_values`` makes sure of before the pipeline renders.
SHORTCODE_LUA = (
    r"""---@diagnostic disable: undefined-global
-- Written by Calkit; changes are overwritten when the pipeline compiles.
-- Shows values from pipeline results with
-- {{< ckvalue results/metrics.json key .2f >}}, read from the results file
-- each time the document renders.
"""
    + PROVENANCE_LUA_COMMON
    + VALUE_PROVENANCE_LUA
    + r"""
-- A decimal number's value, read as JSON where it can be, since Quarto 2's
-- WebAssembly build reads them in Lua inexactly
local function to_float(text)
  -- With what JSON leaves out, e.g., 1. and .5, filled in
  local json = text:gsub("^%+", ""):gsub("^(-?)%.", "%10.")
    :gsub("%.$", ".0"):gsub("%.([eE])", ".0%1")
  local ok, value = pcall(quarto.json.decode, json)
  if ok and type(value) == "number" then
    return value
  end
  return tonumber(text)
end

-- A number as YAML writes it, which Pandoc's metadata gives as text
local yaml_specials = {
  [".inf"] = math.huge, ["+.inf"] = math.huge, ["-.inf"] = -math.huge,
  [".nan"] = 0 / 0,
}
local function get_yaml_number(text)
  local special = yaml_specials[text:lower()]
  if special ~= nil then
    return special
  end
  if text:match("^[-+]?[%d_]+$") then
    return math.tointeger(tonumber((text:gsub("_", ""))))
  end
  if text:match("^[-+]?[%d_]*%.?[%d_]*[eE]?[-+]?%d*$") and text:match("%d") then
    return to_float((text:gsub("_", "")))
  end
  return nil
end

-- Plain Lua values from Pandoc's metadata, which reads YAML
local function from_meta(value)
  local kind = pandoc.utils.type(value)
  if kind == "boolean" or kind == "string" or kind == "number" then
    return value
  end
  if kind == "List" then
    local out = {}
    for i, item in ipairs(value) do
      out[i] = from_meta(item)
    end
    return out
  end
  if kind == "table" or kind == "Meta" then
    local out = {}
    for k, item in pairs(value) do
      out[k] = from_meta(item)
    end
    return out
  end
  local text = pandoc.utils.stringify(value)
  local n = get_yaml_number(text)
  if n ~= nil then
    return n
  end
  return text
end

local function load_yaml(content)
  -- Pandoc only reads metadata starting on the first line
  content = content:gsub("^%s*\n", ""):gsub("^%-%-%-[^\n]*\n", "")
  local ok, doc = pcall(
    pandoc.read, "---\n" .. content .. "\n---\n", "markdown-smart"
  )
  if not ok then
    return nil
  end
  return from_meta(doc.meta)
end

-- TOML, which Quarto's Lua has no reader for, with dates kept as text
local function load_toml(text)
  local pos, len = 1, #text
  local root = {}
  local current = root
  -- Written this way so Calkit's Python source can hold it
  local triple_double = string.rep('"', 3)
  local escapes = {
    b = "\b", t = "\t", n = "\n", f = "\f", r = "\r",
    ['"'] = '"', ["\\"] = "\\",
  }
  local function fail(msg)
    error("TOML: " .. msg .. " at character " .. pos)
  end
  local function skip_space()
    pos = text:find("[^ \t]", pos) or len + 1
  end
  local function skip_blank()
    while pos <= len do
      local c = text:sub(pos, pos)
      if c == "#" then
        pos = (text:find("\n", pos, true) or len) + 1
      elseif c:match("[ \t\r\n]") then
        pos = pos + 1
      else
        return
      end
    end
  end
  -- Up to two quotes before a closing triple are the string's
  local function close_multiline(quote, out)
    local run = text:match("^" .. quote .. "+", pos)
    out[#out + 1] = string.rep(quote, math.min(#run - 3, 2))
    pos = pos + math.min(#run, 5)
  end
  local function skip_first_newline()
    if text:sub(pos, pos) == "\n" then
      pos = pos + 1
    elseif text:sub(pos, pos + 1) == "\r\n" then
      pos = pos + 2
    end
  end
  local function parse_basic(multiline)
    local out = {}
    if multiline then
      skip_first_newline()
    end
    while true do
      if pos > len then
        fail("unterminated string")
      end
      local c = text:sub(pos, pos)
      if multiline and text:sub(pos, pos + 2) == triple_double then
        close_multiline('"', out)
        return table.concat(out)
      elseif c == '"' and not multiline then
        pos = pos + 1
        return table.concat(out)
      elseif c == "\\" then
        local e = text:sub(pos + 1, pos + 1)
        if multiline and e:match("[ \t\r\n]") then
          pos = text:find("[^ \t\r\n]", pos + 1) or len + 1
        elseif escapes[e] then
          out[#out + 1] = escapes[e]
          pos = pos + 2
        elseif e == "u" or e == "U" then
          local n = e == "u" and 4 or 8
          local code = tonumber(text:sub(pos + 2, pos + 1 + n), 16)
          out[#out + 1] = utf8.char(code)
          pos = pos + 2 + n
        else
          fail("bad escape")
        end
      else
        out[#out + 1] = c
        pos = pos + 1
      end
    end
  end
  local function parse_literal(multiline)
    local quote = multiline and "'''" or "'"
    if multiline then
      skip_first_newline()
    end
    local stop = assert(
      text:find(quote, pos, true),
      "TOML: unterminated string at character " .. pos
    )
    local out = {text:sub(pos, stop - 1)}
    pos = stop
    if multiline then
      close_multiline("'", out)
    else
      pos = pos + 1
    end
    return table.concat(out)
  end
  local function parse_key()
    local parts = {}
    while true do
      skip_space()
      local c = text:sub(pos, pos)
      if c == '"' then
        pos = pos + 1
        parts[#parts + 1] = parse_basic(false)
      elseif c == "'" then
        pos = pos + 1
        parts[#parts + 1] = parse_literal(false)
      else
        local s, e = text:find("^[%w_%-]+", pos)
        if s == nil then
          fail("expected a key")
        end
        parts[#parts + 1] = text:sub(s, e)
        pos = e + 1
      end
      skip_space()
      if text:sub(pos, pos) ~= "." then
        return parts
      end
      pos = pos + 1
    end
  end
  -- The table at the first n parts of a dotted key, made if it isn't there,
  -- going into the last of an array of tables
  local function get_table(tbl, keys, n)
    for i = 1, n do
      if tbl[keys[i]] == nil then
        tbl[keys[i]] = {}
      end
      tbl = tbl[keys[i]]
      if #tbl > 0 and type(tbl[#tbl]) == "table" then
        tbl = tbl[#tbl]
      end
    end
    return tbl
  end
  local function expect(token)
    skip_space()
    if text:sub(pos, pos + #token - 1) ~= token then
      fail("expected " .. token)
    end
    pos = pos + #token
  end
  local parse_value
  local function parse_array()
    local items = {}
    while true do
      skip_blank()
      if text:sub(pos, pos) == "]" then
        pos = pos + 1
        return items
      end
      items[#items + 1] = parse_value()
      skip_blank()
      local c = text:sub(pos, pos)
      pos = pos + 1
      if c == "]" then
        return items
      elseif c ~= "," then
        fail("expected , or ]")
      end
    end
  end
  local function parse_inline_table()
    local tbl = {}
    while true do
      skip_blank()
      if text:sub(pos, pos) == "}" then
        pos = pos + 1
        return tbl
      end
      local keys = parse_key()
      expect("=")
      get_table(tbl, keys, #keys - 1)[keys[#keys]] = parse_value()
      skip_blank()
      local c = text:sub(pos, pos)
      pos = pos + 1
      if c == "}" then
        return tbl
      elseif c ~= "," then
        fail("expected , or }")
      end
    end
  end
  local specials = {
    ["true"] = true, ["false"] = false,
    inf = math.huge, ["+inf"] = math.huge, ["-inf"] = -math.huge,
    nan = 0 / 0, ["+nan"] = 0 / 0, ["-nan"] = 0 / 0,
  }
  local bases = {x = 16, o = 8, b = 2}
  parse_value = function()
    skip_space()
    local c = text:sub(pos, pos)
    if text:sub(pos, pos + 2) == triple_double then
      pos = pos + 3
      return parse_basic(true)
    elseif c == '"' then
      pos = pos + 1
      return parse_basic(false)
    elseif text:sub(pos, pos + 2) == "'''" then
      pos = pos + 3
      return parse_literal(true)
    elseif c == "'" then
      pos = pos + 1
      return parse_literal(false)
    elseif c == "[" then
      pos = pos + 1
      return parse_array()
    elseif c == "{" then
      pos = pos + 1
      return parse_inline_table()
    end
    local s, e = text:find("^[^%s,%]}#]+", pos)
    if s == nil then
      fail("expected a value")
    end
    -- A date and time can be separated by a space
    if text:sub(s, e):match("^%d%d%d%d%-%d%d%-%d%d$")
      and text:sub(e + 1, e + 4):match("^ %d%d:") then
      e = select(2, text:find("^[^%s,%]}#]+", e + 2))
    end
    local token = text:sub(s, e)
    pos = e + 1
    if specials[token] ~= nil then
      return specials[token]
    end
    local plain = token:gsub("_", "")
    local base = bases[plain:match("^0([xob])") or ""]
    if base ~= nil then
      return math.tointeger(tonumber(plain:sub(3), base))
    end
    if plain:match("^[-+]?%d+$") then
      return tonumber(plain)
    end
    return to_float(plain) or token
  end
  while true do
    skip_blank()
    if pos > len then
      return root
    end
    if text:sub(pos, pos + 1) == "[[" then
      pos = pos + 2
      local keys = parse_key()
      expect("]]")
      local parent = get_table(root, keys, #keys - 1)
      local items = parent[keys[#keys]] or {}
      parent[keys[#keys]] = items
      current = {}
      items[#items + 1] = current
    elseif text:sub(pos, pos) == "[" then
      pos = pos + 1
      local keys = parse_key()
      expect("]")
      current = get_table(root, keys, #keys)
    else
      local keys = parse_key()
      expect("=")
      get_table(current, keys, #keys - 1)[keys[#keys]] = parse_value()
    end
  end
end

local project_dir = nil
local result_paths = nil
local data_by_path = {}

local function load_data(path)
  if data_by_path[path] == nil then
    local content = read_file(pandoc.path.join({project_dir, path}))
    if content == nil then
      return nil
    end
    local _, ext = pandoc.path.split_extension(path)
    ext = ext:lower()
    if ext == ".json" then
      data_by_path[path] = quarto.json.decode(content)
    elseif ext == ".toml" then
      local ok, data = pcall(load_toml, content)
      if not ok then
        quarto.log.warning("Can't read " .. path .. ": " .. data)
      end
      data_by_path[path] = ok and data or {}
    else
      data_by_path[path] = load_yaml(content) or {}
    end
  end
  return data_by_path[path]
end

-- A results file by declared name in calkit.yaml, or else as a path
local function get_results_path(source, kind)
  if result_paths == nil then
    result_paths = {}
    local content = read_file(pandoc.path.join({project_dir, "calkit.yaml"}))
    local info = content and load_yaml(content) or {}
    for _, result in ipairs(info.results or {}) do
      if type(result) == "table" and result.name and result.path then
        result_paths[result.name] = result.path
      end
    end
  end
  local path = source
  if kind ~= "path" and result_paths[source] ~= nil then
    path = result_paths[source]
  end
  -- A notebook stands for the values the pipeline saves from its cells
  if path:lower():match("%.ipynb$") then
    path = ".calkit/notebooks/outputs/" .. normpath(path) .. "/values.json"
  end
  -- As Calkit records it, e.g., without a leading ./, and an absolute
  -- path still absolute
  local absolute = path:match("^[/\\]") ~= nil
  path = normpath(path)
  return absolute and "/" .. path or path
end

-- A dotted key, e.g., fit.coeffs.0, with numbers indexing lists from 0
local function lookup(data, key)
  local value = data
  for part in string.gmatch(key, "[^.]+") do
    if type(value) ~= "table" then
      return nil
    end
    local index = tonumber(part)
    if value[part] ~= nil then
      value = value[part]
    elseif index ~= nil and math.type(index) == "integer" and #value > 0 then
      value = value[index < 0 and #value + index + 1 or index + 1]
    else
      return nil
    end
  end
  return value
end

-- A finite, nonnegative float's digits rounded to n significant figures,
-- without trailing zeros, and the exponent of the first. From %g, since
-- Quarto 2's WebAssembly build writes %e and %f as is.
local function round_digits(v, n)
  local s = string.format("%." .. n .. "g", v)
  local int, frac, exp = s:match("^(%d*)%.?(%d*)e?([-+]?%d*)$")
  local digits = int .. frac
  local lead = digits:find("[1-9]")
  if lead == nil then
    return "0", 0
  end
  return (digits:sub(lead):gsub("0+$", "")), (tonumber(exp) or 0) + #int - lead
end

local function sign_of(v)
  return (v < 0 or (v == 0 and 1 / v < 0)) and "-" or ""
end

-- A finite number's sign, digits, and exponent, as Python's repr writes it
local function repr_digits(v)
  local p = 1
  while p < 17 and to_float(string.format("%." .. p .. "g", v)) ~= v do
    p = p + 1
  end
  local digits, exp = round_digits(math.abs(v), p)
  return sign_of(v), digits, exp
end

-- Whether string.format writes %f and %e, which Quarto 2's WebAssembly
-- build doesn't
local native_fe = string.format("%.2f", 1.5) == "1.50"

-- A number as C's printf writes it with a flag, a precision, and one of
-- fFeEgG, with f and e built from g's digits where they aren't native
local function format_float(flag, prec, kind, v)
  local lower = kind:lower()
  -- Uppercased after, since Lua has no %F
  local function upper(text)
    return kind == lower and text or text:upper()
  end
  if native_fe or lower == "g" then
    return upper(string.format("%" .. flag .. "." .. prec .. lower, v))
  elseif v ~= v or v == math.huge or v == -math.huge then
    return upper(string.format("%" .. flag .. "." .. prec .. "g", v))
  end
  local a = math.abs(v)
  local digits, exp = "0", 0
  local text
  if lower == "e" then
    if a > 0 then
      digits, exp = round_digits(a, prec + 1)
    end
    digits = digits .. string.rep("0", prec + 1 - #digits)
    text = digits:sub(1, 1)
    if prec > 0 then
      text = text .. "." .. digits:sub(2, prec + 1)
    end
    text = text .. string.format("e%s%02d", exp < 0 and "-" or "+",
      math.abs(exp))
  else
    if a > 0 then
      local first_digits, first = round_digits(a, 17)
      local figures = first + 1 + prec
      if figures > 0 then
        -- Past what Lua formats, which only huge numbers need
        digits, exp = round_digits(a, math.min(figures, 99))
      elseif figures == 0 and tonumber(first_digits:sub(1, 1)) >= 5
        and not (prec == 0 and a == 0.5) then
        -- Rounds up to one in the last place shown
        digits, exp = "1", -prec
      end
    end
    if exp >= 0 then
      digits = digits .. string.rep("0", exp + 1 + prec - #digits)
      text = digits:sub(1, exp + 1)
      if prec > 0 then
        text = text .. "." .. digits:sub(exp + 2, exp + 1 + prec)
      end
    else
      text = "0"
      if prec > 0 then
        text = text .. "." .. (string.rep("0", -exp - 1) .. digits
          .. string.rep("0", prec)):sub(1, prec)
      end
    end
  end
  text = upper(text)
  local sign = sign_of(v)
  if sign == "" and flag == "+" then
    sign = "+"
  end
  return sign .. text
end

-- A float as Python's repr writes it, which is how JSON does
local function repr_float(v)
  if v ~= v then
    return "NaN"
  elseif v == math.huge then
    return "Infinity"
  elseif v == -math.huge then
    return "-Infinity"
  end
  local sign, digits, exp = repr_digits(v)
  if exp < -4 or exp >= 16 then
    local mantissa = digits:sub(1, 1)
    if #digits > 1 then
      mantissa = mantissa .. "." .. digits:sub(2)
    end
    return sign .. mantissa .. string.format(
      "e%s%02d", exp < 0 and "-" or "+", math.abs(exp)
    )
  elseif exp < 0 then
    return sign .. "0." .. string.rep("0", -exp - 1) .. digits
  elseif #digits <= exp + 1 then
    return sign .. digits .. string.rep("0", exp + 1 - #digits) .. ".0"
  end
  return sign .. digits:sub(1, exp + 1) .. "." .. digits:sub(exp + 2)
end

-- A value as JSON writes it
local function to_text(value)
  if type(value) == "string" then
    return value
  elseif type(value) == "boolean" then
    return tostring(value)
  elseif math.type(value) == "integer" then
    return tostring(value)
  elseif type(value) == "number" then
    return repr_float(value)
  end
  return quarto.json.encode(value)
end

-- A number to some significant figures, written in full, rounded half up
-- from the digits its repr writes, as calkit.sty rounds them
local function to_figures(v, figures)
  if v ~= v then
    return "nan"
  elseif v == math.huge then
    return "inf"
  elseif v == -math.huge then
    return "-inf"
  elseif v == 0 then
    return to_text(v)
  end
  local sign, digits, exp
  if math.type(v) == "integer" then
    -- From its own digits, which a float can't hold past 2^53
    sign, digits = tostring(v):match("^(-?)(%d+)$")
    exp = #digits - 1
    digits = digits:gsub("0+$", "")
  else
    sign, digits, exp = repr_digits(v)
  end
  if #digits > figures then
    local up = tonumber(digits:sub(figures + 1, figures + 1)) >= 5
    digits = digits:sub(1, figures)
    if up then
      local i = #digits
      while i > 0 and digits:sub(i, i) == "9" do
        i = i - 1
      end
      if i == 0 then
        digits = "1" .. string.rep("0", figures - 1)
        exp = exp + 1
      else
        digits = digits:sub(1, i - 1)
          .. tostring(tonumber(digits:sub(i, i)) + 1)
          .. string.rep("0", figures - i)
      end
    end
  end
  digits = digits .. string.rep("0", figures - #digits)
  if exp >= figures - 1 then
    return sign .. digits .. string.rep("0", exp - figures + 1)
  elseif exp >= 0 then
    return sign .. digits:sub(1, exp + 1) .. "." .. digits:sub(exp + 2)
  end
  return sign .. "0." .. string.rep("0", -exp - 1) .. digits
end

local function group_digits(text, sep)
  local pre, int, post = text:match("^(%D*)(%d+)(.*)$")
  if int == nil then
    return text
  end
  int = int:reverse():gsub("(%d%d%d)", "%1" .. sep):reverse()
  return pre .. int:gsub("^%" .. sep, "") .. post
end

-- A value with one spec of Python's format mini-language
local function format_spec(value, spec)
  local sign, sep, prec, kind = spec:match(
    "^([+%-]?)([,_]?)%.?(%d*)([fFeEgGdmr%%s]?)$"
  )
  if sign == nil then
    return nil
  end
  if sign == "-" then
    sign = ""
  end
  local text
  if kind == "s" or (kind == "" and type(value) ~= "number") then
    text = to_text(value)
  else
    local n = tonumber(value)
    if n == nil then
      return nil
    end
    if prec == "" then
      prec = "6"
    end
    if kind == "" then
      text = (sign ~= "" and n >= 0 and sign or "") .. to_text(n)
    elseif kind == "d" then
      text = string.format("%" .. sign .. "d", n)
    elseif kind == "%" then
      text = format_float(sign, tonumber(prec), "f", n * 100) .. "%"
    elseif kind == "r" then
      text = to_figures(n, math.max(tonumber(prec), 1))
      if sign == "+" and text:sub(1, 1) ~= "-" then
        text = "+" .. text
      end
    elseif kind == "m" then
      -- Scientific notation as e writes it, but as math, e.g.,
      -- 1.23 \times 10^{4}, between \2 and \3, and one that isn't finite
      -- as Python writes it
      if n ~= n or n == math.huge or n == -math.huge then
        text = to_figures(n, 1)
        if sign == "+" and text:sub(1, 1) ~= "-" then
          text = "+" .. text
        end
      else
        local s, mantissa, exp = format_float(
          sign, tonumber(prec), "e", n
        ):match("^([+-]?)([%d.]+)e([-+]%d+)$")
        text = "\2" .. s .. mantissa .. " \\times 10^{"
          .. math.tointeger(tonumber(exp)) .. "}\3"
      end
    else
      text = format_float(sign, tonumber(prec), kind, n)
    end
  end
  if sep ~= "" then
    text = group_digits(text, sep)
  end
  return text
end

-- A value with a format as Calkit takes one: a bare spec, e.g., .2f, or a
-- template with fields, e.g., {value:.1f} m/s
local function format_value(value, fmt)
  if fmt == "" then
    return to_text(value)
  end
  if not fmt:find("{", 1, true) then
    return format_spec(value, fmt)
  end
  local ok = true
  local text = fmt:gsub("{([^{}]*)}", function(field)
    local spec = field:match("^[%w_]*:?(.*)$")
    local formatted = format_spec(value, spec or "")
    if formatted == nil then
      ok = false
      return ""
    end
    return formatted
  end)
  return ok and text or nil
end

return {
  ["ckvalue"] = function(args, kwargs)
    if project_dir == nil then
      project_dir = find_project_dir()
    end
    local slots = {"", "", ""}
    for i = 1, math.min(#args, 3) do
      slots[i] = pandoc.utils.stringify(args[i])
    end
    local kind = ""
    for name, slot in pairs({name = 1, path = 1, key = 2, format = 3}) do
      local value = pandoc.utils.stringify(kwargs[name] or "")
      if value ~= "" then
        slots[slot] = value
        if slot == 1 then
          kind = name
        end
      end
    end
    local source, key, fmt = slots[1], slots[2], slots[3]
    local path = get_results_path(source, kind)
    local data = load_data(path)
    if data == nil then
      quarto.log.warning(
        "Results file " .. path .. " for ckvalue " .. key
          .. " doesn't exist; run the pipeline to make it"
      )
      return pandoc.Str("??")
    end
    local value = lookup(data, key)
    local text = value ~= nil and format_value(value, fmt) or nil
    if text == nil then
      quarto.log.warning(
        "Can't show ckvalue " .. source .. " " .. key .. " " .. fmt
      )
      return pandoc.Str("??")
    end
    return with_provenance(text, path .. ":" .. key, path, kwargs)
  end,
  -- A value quoted from a reference: its citation key, its name, and
  -- optionally a format, from the file Calkit writes them all to
  ["ckrefval"] = function(args, kwargs)
    if project_dir == nil then
      project_dir = find_project_dir()
    end
    local slots = {"", "", ""}
    for i = 1, math.min(#args, 3) do
      slots[i] = pandoc.utils.stringify(args[i])
    end
    -- The name and format can be given by name, as for ckvalue
    for name, slot in pairs({key = 2, format = 3}) do
      local value = pandoc.utils.stringify(kwargs[name] or "")
      if value ~= "" then
        slots[slot] = value
      end
    end
    local key, name, fmt = slots[1], slots[2], slots[3]
    -- One file per reference, named for its key percent-encoded, as
    -- Python's urllib.parse.quote(key, safe="") writes it
    local file = key:gsub("[^A-Za-z0-9_%.~%-]", function(c)
      return string.format("%%%02X", string.byte(c))
    end)
    local values_path = ".calkit/local/file-parts/calkit.yaml/reference-values/"
      .. file .. ".json"
    local data = load_data(values_path)
    local value = nil
    if type(data) == "table" then
      value = data[name]
    end
    if value == nil then
      quarto.log.warning(
        "calkit.yaml records no value " .. name .. " quoted from " .. key
      )
      return pandoc.Str("??")
    end
    local text = format_value(value, fmt)
    if text == nil then
      quarto.log.warning(
        "Can't show ckrefval " .. key .. " " .. name .. " " .. fmt
      )
      return pandoc.Str("??")
    end
    return with_provenance(
      text, "ref:" .. key .. ":" .. name, values_path, kwargs
    )
  end,
}
"""
)


# Where Calkit writes where each document's components and values came
# from, for what renders it to read, relative to the project
PROVENANCE_DIR = ".calkit/local/provenance"
# What a document lists to run the filter, before Quarto's own filters
FILTER_CONFIG = "filters:\n  - at: pre-ast\n    path: calkit\n"


@dataclass(frozen=True)
class QuartoValue:
    """One value a Quarto document shows with the ``ckvalue`` shortcode."""

    # A results file or a declared result's name, as written
    source: str
    key: str
    format: str | None
    # The results file it reads, relative to the project
    path: str
    # 1-indexed line of the document, or of the cell in a notebook
    line: int = 0
    # For a value quoted from a reference, its citation key and name
    ref: tuple[str, str] | None = None
    # Whether to show where it came from
    provenance: bool = True


def read_document_text(path: str) -> str | None:
    """A document's text that shortcodes can be in, or None if it's missing.

    For a notebook, that's its Markdown and raw cells, since a code cell's
    source isn't rendered as text.
    """
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as f:
        content = f.read()
    if not path.endswith(".ipynb"):
        return content
    try:
        nb = json.loads(content)
    except json.JSONDecodeError:
        return None
    texts = []
    for cell in nb.get("cells", []):
        if cell.get("cell_type") in ("markdown", "raw"):
            source = cell.get("source", "")
            texts.append(
                "".join(source) if isinstance(source, list) else str(source)
            )
    return "\n".join(texts)


def _split_provenance_arg(args: str) -> tuple[str, bool]:
    """A shortcode's arguments without ``provenance=false``, which turns
    off showing where its value came from, and whether it's shown."""
    m = re.search(r"(^|\s)provenance=(['\"]?)(\w+)\2(?=\s|$)", args)
    if m is None:
        return args, True
    rest = (args[: m.start()] + args[m.end() :]).strip()
    return rest, m.group(3).lower() not in ("false", "no", "0", "off")


def extract_values(
    text: str, document_path: str, results: dict[str, str] | None = None
) -> list[QuartoValue]:
    """Find the ``ckvalue`` shortcodes in a document, in order.

    Their arguments read the way the Markdown marker's do: a results file
    or a declared result's name, a key, and optionally a format, each
    positionally or by name. A malformed one raises
    ``calkit.markdown.MarkdownParseError`` naming its line.
    """
    from calkit.markdown import (
        MarkdownParseError,
        _ckvalue_args,
        _resolve_source,
    )
    from calkit.references.values import get_values_path

    path = Path(document_path).as_posix()
    values = []
    for i, line in enumerate(text.splitlines()):
        found = []
        for m in _SHORTCODE_RE.finditer(line):
            args, provenance = _split_provenance_arg(m.group("args").strip())
            got = _ckvalue_args(args, path, i + 1)
            found.append(
                (
                    m.start(),
                    QuartoValue(
                        source=got["source"],
                        key=got["key"],
                        format=got.get("format"),
                        # Normalized as the extension finds it
                        path=posixpath.normpath(
                            _resolve_source(
                                got["source"],
                                results,
                                path,
                                i + 1,
                                kind=got["kind"],
                            ).replace("\\", "/")
                        ),
                        line=i + 1,
                        provenance=provenance,
                    ),
                )
            )
        # A citation key, a name, and a format, read the same way
        for m in _REFVAL_SHORTCODE_RE.finditer(line):
            args, provenance = _split_provenance_arg(m.group("args").strip())
            got = _ckvalue_args(args, path, i + 1)
            if got["kind"]:
                raise MarkdownParseError(
                    f"'ckrefval' takes a citation key and a name, not "
                    f"{got['kind']}=",
                    path=path,
                    line=i + 1,
                )
            found.append(
                (
                    m.start(),
                    QuartoValue(
                        source=got["source"],
                        key=got["key"],
                        format=got.get("format"),
                        path=get_values_path(got["source"]),
                        line=i + 1,
                        ref=(got["source"], got["key"]),
                        provenance=provenance,
                    ),
                )
            )
        values += [value for _, value in sorted(found, key=lambda f: f[0])]
    return values


def extract_embedded_paths(
    text: str,
    document_path: str,
    wdir: str | None = None,
    quarto_dir: str | None = None,
) -> list[str]:
    """The documents a document embeds cells' outputs from, in order, as
    POSIX paths relative to ``wdir``, like ``document_path``.

    Quarto reads an embedded path relative to the document, or to the
    Quarto project if it starts with a ``/``, which is found from ``wdir``
    unless given as ``quarto_dir``, e.g., by a caller reading a Git tree.
    """
    document_path = posixpath.normpath(Path(document_path).as_posix())
    paths: dict[str, None] = {}
    for m in _EMBED_RE.finditer(text):
        path = m.group("path")
        if path.startswith("/"):
            if quarto_dir is None:
                quarto_dir = get_quarto_dir(document_path, wdir)
            base = quarto_dir
            path = path.lstrip("/")
        else:
            base = posixpath.dirname(document_path)
        paths[posixpath.normpath(posixpath.join(base, path))] = None
    return list(paths)


def check_values(
    values: list[QuartoValue],
    document_path: str,
    wdir: str | None = None,
    math_style: Literal["markdown", "unicode", "marked"] = "markdown",
    read_bytes: Callable[[str], bytes | None] | None = None,
) -> list[str]:
    """Each value's text, as the shortcode shows it when the document
    renders, checking it can, with math, e.g., from ``.2m``, written as
    ``math_style`` says, as for ``calkit.results.format_with_spec``.

    ``read_bytes`` reads a project path, or returns None if it's missing,
    instead of reading from ``wdir``, e.g., at a Git ref.

    A missing or unreadable results file, a missing key, or a format the
    shortcode can't apply the way Python does raises
    ``calkit.markdown.MarkdownParseError`` naming the shortcode's line.
    """
    from ruamel.yaml.error import YAMLError

    from calkit.markdown import (
        MarkdownParseError,
        _ck_format,
        format_value,
    )
    from calkit.notebooks import get_notebook_of_values_path
    from calkit.questions import resolve_key
    from calkit.results import load_result

    def check_format(value: QuartoValue) -> None:
        fmt = value.format or ""
        fields = _FORMAT_FIELD_RE.findall(fmt) if "{" in fmt else [":" + fmt]
        rest = _FORMAT_FIELD_RE.sub("", fmt)
        for field in fields:
            name, _, spec = field.partition(":")
            if (
                name not in ("", "0", "value")
                or not FORMAT_SPEC_RE.match(spec)
                or "{" in rest
                or "}" in rest
            ):
                raise MarkdownParseError(
                    f"'ckvalue' can't format with '{fmt}' in a Quarto "
                    "document; it takes a sign, a ',' or '_' separator, "
                    "and a precision and type, e.g., '.2f', ',d', '.1%', "
                    "or '{value:.1f} m/s'",
                    path=document_path,
                    line=value.line,
                )

    def read(path: str) -> bytes | None:
        if read_bytes is not None:
            return read_bytes(path)
        fpath = os.path.join(wdir, path) if wdir else path
        if not os.path.isfile(fpath):
            return None
        with open(fpath, "rb") as f:
            return f.read()

    data_by_path: dict[str, Any] = {}
    contents: dict[str, bytes | None] = {}
    texts = []
    for value in values:
        check_format(value)
        if value.path not in contents:
            contents[value.path] = read(value.path)
        content = contents[value.path]
        if value.ref is not None and content is None:
            raise MarkdownParseError(
                f"calkit.yaml records no value '{value.ref[1]}' quoted "
                f"from '{value.ref[0]}'",
                path=document_path,
                line=value.line,
            )
        if value.path not in data_by_path:
            if content is None:
                notebook_path = get_notebook_of_values_path(value.path)
                raise MarkdownParseError(
                    f"No values saved from {notebook_path} yet; add "
                    f"'{value.key}' as a cell output and run the pipeline"
                    if notebook_path
                    else f"Results file '{value.path}' for value "
                    f"'{value.key}' doesn't exist; is it an output of a "
                    "stage that has run?",
                    path=document_path,
                    line=value.line,
                )
            try:
                data_by_path[value.path] = load_result(
                    value.path, content=content
                )
            except (ValueError, YAMLError) as e:
                raise MarkdownParseError(
                    str(e), path=document_path, line=value.line
                )
        try:
            raw = resolve_key(data_by_path[value.path], value.key)
        except KeyError:
            raise MarkdownParseError(
                f"calkit.yaml records no value '{value.ref[1]}' quoted "
                f"from '{value.ref[0]}'"
                if value.ref is not None
                else f"'{value.path}' has no key '{value.key}'",
                path=document_path,
                line=value.line,
            )
        problem = None
        if isinstance(raw, (dict, list)):
            problem = "is a list or table, not one value; name a key in it"
        elif isinstance(raw, str) and value.path.lower().endswith(
            (".yaml", ".yml")
        ):
            if re.fullmatch(
                r"(?=\D*\d)[-+]?[\d_]*\.?[\d_]*([eE][-+]?\d+)?"
                r"|[-+]?\.(inf|nan)",
                raw,
                flags=re.IGNORECASE,
            ):
                problem = (
                    "is text that looks like a number, which reads as one "
                    "from YAML in a Quarto document"
                )
            elif _YAML_MARKDOWN_RE.search(raw):
                problem = (
                    "is text that reads as Markdown from YAML in a Quarto "
                    "document, so it wouldn't show as written"
                )
            if problem is not None:
                problem += "; keep it in a JSON or TOML results file"
        if problem is not None:
            raise MarkdownParseError(
                f"'{value.key}' in '{value.path}' {problem}",
                path=document_path,
                line=value.line,
            )
        try:
            texts.append(
                format_value(raw, _ck_format(value.format), math_style)
            )
        except (ValueError, TypeError) as e:
            raise MarkdownParseError(
                f"Can't format '{value.key}' in '{value.path}' with "
                f"'{value.format}': {e}",
                path=document_path,
                line=value.line,
            )
    return texts


def get_quarto_dir(document_path: str, wdir: str | None = None) -> str:
    """Where Quarto looks for the extension for a document: the nearest
    folder at or above it with a ``_quarto.yml``, i.e., its Quarto
    project, or else its own.

    ``document_path`` is relative to ``wdir``, which bounds the search, and
    so is the returned POSIX path, which is ``""`` for ``wdir`` itself.
    """
    folder = posixpath.dirname(
        posixpath.normpath(Path(document_path).as_posix())
    )
    candidate = folder
    while True:
        for fname in ("_quarto.yml", "_quarto.yaml"):
            if os.path.isfile(os.path.join(wdir or "", candidate, fname)):
                return candidate
        parent = posixpath.dirname(candidate)
        if candidate in ("", ".") or parent == candidate:
            return folder
        candidate = parent


def get_extension_dir(document_path: str, wdir: str | None = None) -> str:
    """Where the extension is written for a document, as a POSIX path
    relative to ``wdir``."""
    return posixpath.join(get_quarto_dir(document_path, wdir), EXTENSION_DIR)


def write_components(document_path: str, wdir: str | None = None) -> None:
    """Write the extension for a document, leaving files whose content is
    already right alone so their timestamps don't change, as well as any a
    newer Calkit wrote, and never writing through a link.

    It's the same for every document, so it's written whenever the pipeline
    is compiled and kept in Git.
    """
    from calkit.core import write_generated

    ext_dir = get_extension_dir(document_path, wdir)
    for name, content in [
        ("_extension.yml", EXTENSION_YML),
        ("calkit.lua", SHORTCODE_LUA),
        ("provenance.lua", PROVENANCE_LUA),
        ("provenance.js", PROVENANCE_JS),
    ]:
        write_generated(
            os.path.join(wdir or "", ext_dir, name),
            content,
            project_dir=wdir or ".",
        )


# What each component's class, or directive in MyST, shows its file as, as
# LaTeX's \ckfigure, \cktable, and \ckinclude do
COMPONENT_KINDS = {
    "ckfigure": "figure",
    "cktable": "table",
    "ckinclude": "include",
}
TABLE_DELIMITERS = {".csv": ",", ".tsv": "\t"}
# Rows of a table shown before it's cut short, unless it says otherwise with
# rows=, e.g., rows=all
TABLE_ROW_LIMIT = 100
# What a component is called where its provenance is described
_NOUNS = {"figure": "Figure", "table": "Table", "include": "File"}
# Files an included one is read as Markdown from
MARKDOWN_EXTS = (".md", ".qmd")
# A fenced div's opening line, e.g., ::: {.ckfigure src="a.png"}, or
# ::: name, which Pandoc reads as a class, optionally with colons after
_DIV_OPEN_RE = re.compile(
    r"^\s*(?:>\s*)*:{3,}\s*(?:\{(?P<attrs>[^}]*)\}|(?P<cls>[\w-]+))"
    r"(?:\s*:+)?\s*$"
)
# A key starts where a word does, which matches what it would otherwise,
# without rescanning a long word from each of its characters
_DIV_ATTR_RE = re.compile(
    r"\.(?P<cls>[\w-]+)|#(?P<id>[\w:.-]+)"
    r"|(?<![\w-])(?P<key>[\w-]+)="
    r"(?:\"(?P<dq>[^\"]*)\"|'(?P<sq>[^']*)'|(?P<bare>\S+))"
)
_CODE_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")


@dataclass(frozen=True)
class Component:
    """A figure, table, or other file from the project a document shows,
    with a ``ckfigure``, ``cktable``, or ``ckinclude`` div or directive.
    """

    # 'figure', 'table', or 'include'
    kind: str
    # The file as written, relative to the project
    src: str
    # That file, normalized
    path: str
    # What it's referred to by, e.g., fig-fit, if anything
    label: str = ""
    # 1-indexed line of the document
    line: int = 0
    # None for all of them
    rows: int | None = TABLE_ROW_LIMIT
    # Whether to show where it came from
    provenance: bool = True
    # As given, e.g., google-slides=<URL> for where a figure is exported from
    options: tuple[tuple[str, str], ...] = ()
    # The file it's written in, relative to the project, if not the
    # document, e.g., one MyST includes
    document: str = ""


def has_components(text: str) -> bool:
    """Whether a document's text might show any components, to skip the
    rest cheaply."""
    return any(name in text for name in COMPONENT_KINDS)


def get_component(
    name: str, src: str, options: dict[str, str], line: int = 0
) -> Component | None:
    """A component from its class or directive name, the file it names,
    relative to the project, and its options, or None for another name or
    no file.
    """
    kind = COMPONENT_KINDS.get(name)
    src = src.strip()
    if kind is None or not src:
        return None
    rows: int | None
    try:
        rows = int(options.get("rows", TABLE_ROW_LIMIT))
    except ValueError:
        all_rows = str(options.get("rows")).strip().lower() == "all"
        rows = None if all_rows else TABLE_ROW_LIMIT
    return Component(
        kind=kind,
        src=src,
        path=posixpath.normpath(src.replace("\\", "/").lstrip("/")),
        label=options.get("label") or options.get("name") or "",
        line=line,
        rows=rows,
        provenance=str(options.get("provenance", "true")).strip().lower()
        not in ("false", "no", "0", "off"),
        options=tuple((str(k), str(v)) for k, v in options.items()),
    )


def get_value_key(value: QuartoValue) -> str:
    """What a value's provenance is recorded under, as what shows it looks
    it up: its results file and key, or its reference's key and name."""
    if value.ref is not None:
        return f"ref:{value.ref[0]}:{value.ref[1]}"
    return f"{value.path}:{value.key}"


def extract_components(text: str) -> list[Component]:
    """Find the ``ckfigure``, ``cktable``, and ``ckinclude`` divs in a
    Quarto document, in order, skipping those in code blocks.

    Each names its file with ``src``, relative to the project, as
    ``ckvalue`` does, and its id is what it's referred to by.
    """
    divs = []
    fence = None
    for i, line in enumerate(text.splitlines()):
        m = _CODE_FENCE_RE.match(line)
        if m is not None:
            marker = m.group(1)
            if fence is None:
                fence = marker
            elif line.strip() == fence[0] * len(line.strip()) and len(
                line.strip()
            ) >= len(fence):
                fence = None
            continue
        if fence is not None:
            continue
        m = _DIV_OPEN_RE.match(line)
        if m is None:
            continue
        classes = [m.group("cls")] if m.group("cls") else []
        attrs: dict[str, str] = {}
        for a in _DIV_ATTR_RE.finditer(m.group("attrs") or ""):
            if a.group("cls"):
                classes.append(a.group("cls"))
            elif a.group("id"):
                attrs["label"] = a.group("id")
            elif a.group("key"):
                attrs[a.group("key")] = next(
                    v for v in a.group("dq", "sq", "bare") if v is not None
                )
        for name in classes:
            component = get_component(
                name, attrs.get("src", ""), attrs, line=i + 1
            )
            if component is not None:
                divs.append(component)
                break
    return divs


def get_stage_status(stage: Any) -> dict:
    """How a DVC stage stands against what ``dvc.lock`` recorded, as the
    hub gives a stage's status, from DVC's own checks, so what it reads or
    makes being added or removed, ``.dvcignore``, and an iterated stage's
    command count, and hashes DVC has already computed are reused.

    ``Stage.status`` asserts the repo lock is held, which ``dvc repro``
    holds while a stage runs, so the checks it makes are called directly;
    they only read. Paths are as DVC names them, i.e., relative to the
    working directory.
    """
    found: list = []
    if not stage.frozen:
        stage._status_deps(found)
    stage._status_outs(found, filter_info=None)
    stage._status_always_changed(found)
    stage._status_stage(found)
    modified_inputs = []
    modified_outputs = []
    missing_outputs = []
    for item in found:
        if not isinstance(item, dict):
            continue
        for path, change in (item.get("changed deps") or {}).items():
            modified_inputs.append(Path(path).as_posix())
        for path, change in (item.get("changed outs") or {}).items():
            path = Path(path).as_posix()
            if change == "deleted":
                missing_outputs.append(path)
            elif change != "not in cache":
                modified_outputs.append(path)
    modified_command = any(
        item in ("changed command", "changed checksum") for item in found
    )
    stale = (
        modified_inputs
        or modified_outputs
        or missing_outputs
        or modified_command
    )
    return {
        "status": (
            "stale"
            if stale
            else "always-run"
            if "always changed" in found
            else "up-to-date"
        ),
        "modified_command": modified_command,
        "modified_inputs": modified_inputs,
        "modified_outputs": modified_outputs,
        "missing_outputs": missing_outputs,
    }


def get_provenance_records(
    components: list[Component],
    document_path: str,
    ck_info: dict,
    dvc_yaml: dict,
    dvc_lock: dict,
    stage_runs: dict,
    get_stage_status: Callable[[str], dict],
    is_file: Callable[[str], bool],
    is_dir: Callable[[str], bool],
    listdir: Callable[[str], list[str]],
    read_bytes: Callable[[str], bytes],
    values: list[QuartoValue] | None = None,
    get_file_url: Callable[[str, str | None], str | None] = (
        lambda path, commit_sha: None
    ),
    check_reference_value: Callable[[str, str], tuple[bool, str | None]] = (
        lambda key, name: (False, None)
    ),
    document_stage: str | None = None,
) -> dict:
    """What a document shows for each of its components, keyed by the
    file as written, as nodes that what renders the document turns into
    its own, e.g., Pandoc's AST: what to show it as, e.g., a table's rows,
    and, unless it's turned off for it or the project, its provenance.

    Its provenance is a line saying whether it's up to date per
    ``dvc.lock``, or what's wrong if not, shown even while what's behind it
    is collapsed, a short line for formats that can't expand, and how it
    came to be: a graph of the stages it's made from, however far back,
    and each one's kind, environment, script or command, last run, every
    input, and the outputs on the way to it.

    The document's own outputs aren't checked, since it can't say whether
    what's being rendered is up to date, and neither is when its stage last
    ran. Stages are checked with ``get_stage_status``, which gives a stage
    in ``dvc.lock``'s status, as ``get_stage_status`` does, or a file's
    ``.dvc`` file's, named for it.
    Values, from ``ckvalue`` and ``ckrefval``, are keyed as
    ``get_value_key`` says, and a value quoted from a reference describes
    the reference rather than a pipeline, with whether it matched the
    reference's PDF, per ``check_reference_value``, which says whether it
    was checked and what's wrong if anything.
    ``get_file_url`` gives a link to a file in Git, at a commit, or the
    current one if None, if there's a host to link to, which is also taken
    to mean it's in Git. The other functions read the project, as for
    ``calkit.provenance.get_path_provenance``. Each file shown is recorded
    with its SHA-1, so what shows it can tell it changed since.
    ``document_stage`` names the stage that renders the document, which is
    otherwise its Quarto stage, if any.
    """
    import hashlib

    import calkit.dvc
    import calkit.pipeline
    from calkit.notebooks import get_notebook_of_values_path
    from calkit.provenance import (
        SOURCE_FIELDS,
        get_path_provenance,
        how_to_define_origin,
    )
    from calkit.references.values import iter_declared_values

    # The nodes what renders it reads, named as MyST's are
    def make_text(value: str) -> dict:
        return {"type": "text", "value": value}

    def make_strong(value: str) -> dict:
        return {"type": "strong", "children": [make_text(value)]}

    def make_emphasis(value: str) -> dict:
        return {"type": "emphasis", "children": [make_text(value)]}

    def mark(node: dict, path: str | None, stage: str | None) -> dict:
        # The project file or stage a node names, so a viewer that knows
        # the project, e.g., the hub's editor, can open it; ``data`` is how
        # MyST passes attributes through to HTML
        props = {}
        if path is not None:
            node["path"] = props["data-ck-path"] = path
        if stage is not None:
            node["stage"] = props["data-ck-stage"] = stage
        if props:
            node["data"] = {"hProperties": props}
        return node

    def make_code(
        value: str, path: str | None = None, stage: str | None = None
    ) -> dict:
        return mark({"type": "inlineCode", "value": value}, path, stage)

    def make_link(url: str, *children: dict, path: str | None = None) -> dict:
        return mark(
            {"type": "link", "url": url, "children": list(children)},
            path,
            None,
        )

    def make_paragraph(*children: dict) -> dict:
        return {"type": "paragraph", "children": list(children)}

    def make_row(*cells: list[dict], header: bool = False) -> dict:
        return {
            "type": "tableRow",
            "children": [
                {"type": "tableCell", "header": header, "children": cell}
                for cell in cells
            ],
        }

    def under(path: str, parent: str) -> bool:
        return path == parent or path.startswith(parent.rstrip("/") + "/")

    def get_paths(items: list | None, wdir: str) -> list[str]:
        out = []
        for item in items or []:
            if isinstance(item, dict):
                item = item.get("path") or next(iter(item), None)
            if isinstance(item, str) and "${" not in item:
                out.append(posixpath.normpath(posixpath.join(wdir, item)))
        return out

    def exists(path: str) -> bool:
        return is_file(path) or is_dir(path)

    def is_bookkeeping(path: str) -> bool:
        # E.g., environment locks, which a stage's environment names
        return path.startswith(".calkit/") or path == "calkit.yaml"

    def get_producer(path: str) -> str | None:
        exact = [n for n, (_, outs) in stages.items() if path in outs]
        inside = [
            n
            for n, (_, outs) in stages.items()
            if any(under(path, out) for out in outs)
        ]
        return (exact + inside)[0] if exact or inside else None

    def get_status(name: str) -> dict:
        if name not in statuses:
            if name in lock_stages:
                statuses[name] = get_stage_status(name)
            else:
                statuses[name] = {
                    "status": "not-run",
                    "modified_command": False,
                    "modified_inputs": [],
                    "modified_outputs": [],
                    "missing_outputs": [],
                }
        return statuses[name]

    def get_waiting(name: str) -> list[str]:
        # Inputs made by stages that aren't up to date, however far back
        if name not in waiting:
            # Guarding against a cycle
            waiting[name] = []
            found = []
            for dep in stages[name][0]:
                producer = get_producer(dep)
                if (
                    producer is not None
                    and producer != name
                    and not is_bookkeeping(dep)
                    and (
                        get_status(producer)["status"] in ("stale", "not-run")
                        or get_waiting(producer)
                    )
                ):
                    found.append(dep)
            waiting[name] = found
        return waiting[name]

    def get_output_state(path: str, stage: str) -> tuple[str, str]:
        # A state, i.e., 'ok', 'stale', 'waiting', 'missing', or 'not-run',
        # and how it reads
        status = get_status(stage)
        shown_name = calkit.pipeline.get_shown_stage_name(stage)
        if status["status"] == "not-run":
            return "not-run", f"stage {shown_name} not run"
        if not exists(path):
            return "missing", "missing"
        if status["status"] == "stale":
            if any(under(path, p) for p in status["modified_outputs"]):
                return "stale", "modified outside pipeline"
            if status["modified_inputs"]:
                return "stale", ", ".join(
                    p + (" modified" if exists(p) else " missing")
                    for p in status["modified_inputs"]
                )
            if status["modified_command"]:
                return "stale", f"stage {shown_name} command modified"
            return "stale", f"stage {shown_name} out of date"
        if get_waiting(stage):
            return "waiting", "waiting on " + ", ".join(get_waiting(stage))
        return "ok", "up to date"

    def get_closure(roots: list[str]) -> list[str]:
        # The stages that make the roots, however far back, upstream first
        order: list[str] = []

        def visit(name: str) -> None:
            if name in order or name in visiting:
                return
            visiting.add(name)
            for dep in stages[name][0]:
                producer = get_producer(dep)
                if producer is not None and not is_bookkeeping(dep):
                    visit(producer)
            order.append(name)

        visiting: set[str] = set()
        for root in roots:
            producer = get_producer(root)
            if producer is not None:
                visit(producer)
        return order

    def get_run(stage: str) -> dict | None:
        # The record of the run that made what dvc.lock says it made
        run = stage_runs.get(stage)
        lock_stage = lock_stages.get(stage)
        if (
            isinstance(run, dict)
            and lock_stage is not None
            and run.get("dvc_lock_hash")
            == calkit.dvc.stage_lock_hash(lock_stage)
        ):
            return run
        return None

    def get_path_nodes(path: str, commit_sha: str | None) -> list[dict]:
        # A file, linked to where it's shown in the document, or on the
        # repo's host if it's in Git, or with its hash if DVC stores it
        if path in labels:
            return [make_link("#" + labels[path], make_code(path))]
        url = get_file_url(path, commit_sha)
        if url:
            return [make_link(url, make_code(path), path=path)]
        if lock_md5s.get(path) and (
            path in dvc_cached or is_file(path + ".dvc")
        ):
            return [
                make_code(path, path=path),
                make_text(f" (DVC md5 {lock_md5s[path][:7]})"),
            ]
        return [make_code(path, path=path)]

    def get_environment_nodes(stage: str) -> list[dict]:
        ck_stage = (
            ck_stages.get(calkit.pipeline.get_calkit_stage_name(stage)) or {}
        )
        env_name = ck_stage.get("environment")
        if not isinstance(env_name, str) or not env_name:
            return []
        if env_name == "_system":
            return [make_code(env_name), make_text(", i.e., none")]
        kinds = [
            str((envs.get(name) or {}).get("kind") or "")
            for name in env_name.split(":")
        ]
        nodes = [make_code(env_name)]
        if any(kinds):
            nodes.append(make_text(f" ({', '.join(k for k in kinds if k)})"))
        return nodes

    def get_origin_nodes(path: str, gaps: list[dict]) -> list[dict]:
        # Where a file no stage makes came from, or that nothing says
        if any(under(path, g["path"]) or under(g["path"], path) for g in gaps):
            return [make_text("❔ origin not defined")]
        prov = get_path_provenance(
            path,
            ck_info=ck_info,
            dvc_yaml={"stages": yaml_stages},
            dvc_lock={"stages": lock_stages},
            stage_statuses={},
            is_file=is_file,
            is_dir=is_dir,
            listdir=listdir,
            read_bytes=read_bytes,
        )
        if not prov["origin"]:
            return []
        if prov["origin_url"]:
            return [make_link(prov["origin_url"], make_text(prov["origin"]))]
        return [make_text(prov["origin"])]

    def get_graph(order: list[str], target: str, on_path: set[str]) -> dict:
        # The stages it's made from, between what each reads and makes on
        # the way to it, colored by state
        lines = ["flowchart LR"]
        ids: dict[str, str] = {}

        def get_id(path: str) -> str:
            if path not in ids:
                ids[path] = f"f{len(ids)}"
                label = path.replace('"', "#quot;")
                producer = get_producer(path)
                style = ""
                if producer is not None:
                    state = get_output_state(path, producer)[0]
                    style = {"ok": "ok", "waiting": "waiting"}.get(
                        state, "stale"
                    )
                lines.append(
                    f'  {ids[path]}("{label}")'
                    + (f":::{style}" if style else "")
                )
                if path == target:
                    lines.append(f"  class {ids[path]} target")
            return ids[path]

        for i, name in enumerate(order):
            stage_id = f"s{i}"
            shown_name = calkit.pipeline.get_shown_stage_name(name)
            lines.append(f'  {stage_id}[["{shown_name}"]]')
            for dep in stages[name][0]:
                if not is_bookkeeping(dep):
                    lines.append(f"  {get_id(dep)} --> {stage_id}")
            for out in stages[name][1]:
                if out in on_path or any(under(p, out) for p in on_path):
                    lines.append(f"  {stage_id} --> {get_id(out)}")
        lines += [
            "  classDef ok fill:#e6f4ea,stroke:#1e8e3e,color:#1f1f1f",
            "  classDef stale fill:#fce8e6,stroke:#d93025,color:#1f1f1f",
            "  classDef waiting fill:#fef7e0,stroke:#f9ab00,color:#1f1f1f",
            "  classDef target stroke-width:3px",
        ]
        return {"type": "mermaid", "value": "\n".join(lines)}

    def get_stage_blocks(
        name: str, on_path: set[str], gaps: list[dict]
    ) -> list[dict]:
        # One stage on the way to it: what it is, what it runs, where, when
        # it last ran, everything it reads, and what it makes on the way
        ck_stage = (
            ck_stages.get(calkit.pipeline.get_calkit_stage_name(name)) or {}
        )
        run = get_run(name)
        commit_sha = (
            str(run["git_rev"]) if run and run.get("git_rev") else None
        )
        head = [
            make_strong("Stage"),
            make_text(" "),
            make_code(
                calkit.pipeline.get_shown_stage_name(name),
                stage=calkit.pipeline.get_calkit_stage_name(name),
            ),
        ]
        if ck_stage.get("kind"):
            head.append(make_text(f" ({ck_stage['kind']})"))
        env_nodes = get_environment_nodes(name)
        if env_nodes:
            head += [make_text(", environment "), *env_nodes]
        blocks = [make_paragraph(*head)]
        wdir = ck_stage.get("wdir") or ""
        field = next((f for f in SOURCE_FIELDS if ck_stage.get(f)), None)
        if field is not None:
            source = posixpath.normpath(posixpath.join(wdir, ck_stage[field]))
            blocks.append(
                make_paragraph(
                    make_text("Runs "), *get_path_nodes(source, commit_sha)
                )
            )
        elif isinstance(ck_stage.get("command"), str):
            blocks.append(
                make_paragraph(
                    make_text("Runs "), make_code(ck_stage["command"])
                )
            )
        attested = calkit.pipeline.describe_attestation(run or {})
        if attested is not None:
            blocks.append(make_paragraph(make_text(attested)))
        elif run is not None:
            system = run.get("system") or {}
            parts = [str(run.get("start_time") or "")[:10]] + [
                " ".join(
                    str(system[k]) for k in ("os", "machine") if system.get(k)
                )
            ]
            nodes = [make_text("Last run " + ", ".join(p for p in parts if p))]
            # Runs come before the commit that records them, so the commit
            # they ran after is said, whether or not the tree was clean
            if commit_sha:
                nodes += [
                    make_text(", after commit "),
                    make_code(commit_sha[:7]),
                ]
            blocks.append(make_paragraph(*nodes))
        elif name in lock_stages:
            blocks.append(
                make_paragraph(
                    make_text("Last run not recorded for its current outputs")
                )
            )
        status = get_status(name)
        rows = [
            make_row(
                [make_strong("Input")],
                [make_strong("From")],
                [make_strong("State")],
                header=True,
            )
        ]
        for dep in stages[name][0]:
            if is_bookkeeping(dep):
                continue
            producer = get_producer(dep)
            if any(under(dep, p) for p in status["modified_inputs"]):
                state = "⚠️ modified" if exists(dep) else "⛔ missing"
            elif (
                producer is not None
                and get_output_state(dep, producer)[0] != "ok"
            ):
                state = "⚠️ out of date"
            elif not exists(dep):
                state = "⛔ missing"
            else:
                state = "✅ unchanged"
            source_nodes = (
                [
                    make_text("stage "),
                    make_code(
                        calkit.pipeline.get_shown_stage_name(producer),
                        stage=calkit.pipeline.get_calkit_stage_name(producer),
                    ),
                ]
                if producer is not None
                else get_origin_nodes(dep, gaps)
                or [
                    make_text(
                        "in Git" if get_file_url(dep, commit_sha) else "—"
                    )
                ]
            )
            if get_dvc_file_status(dep) == "stale":
                state = "⚠️ modified since added to DVC"
            rows.append(
                make_row(
                    get_path_nodes(dep, commit_sha),
                    source_nodes,
                    [make_text(state)],
                )
            )
        if len(rows) > 1:
            blocks.append({"type": "table", "children": rows})
        made = [
            out
            for out in stages[name][1]
            if out in on_path or any(under(p, out) for p in on_path)
        ]
        if made:
            nodes = [make_text("Makes ")]
            for i, out in enumerate(made):
                if i:
                    nodes.append(make_text(", "))
                nodes += get_path_nodes(out, commit_sha)
            blocks.append(make_paragraph(*nodes))
        return blocks

    def get_sha1(path: str) -> str | None:
        if not is_file(path):
            return None
        try:
            return hashlib.sha1(read_bytes(path)).hexdigest()
        except Exception:
            return None

    def get_dvc_file_status(path: str) -> str | None:
        # Whether a file DVC tracks with a .dvc file changed since it was
        # added, from that file's own stage
        if not is_file(path + ".dvc"):
            return None
        try:
            return str(get_stage_status(path + ".dvc")["status"])
        except Exception:
            return None

    def get_provenance(path: str, noun: str, intro: list[dict]) -> dict:
        # Whether it's up to date, and how it came to be, after what
        # ``intro`` says it is, e.g., for a value, its key in a file
        prov = get_path_provenance(
            path,
            ck_info=ck_info,
            dvc_yaml={"stages": yaml_stages},
            dvc_lock={"stages": lock_stages},
            stage_statuses={name: get_status(name) for name in closure},
            is_file=is_file,
            is_dir=is_dir,
            listdir=listdir,
            read_bytes=read_bytes,
        )
        # Named as shown, e.g., 'fit@a' for the stage 'fit[a]' compiled to
        dvc_names = {
            calkit.pipeline.get_shown_stage_name(n): n for n in stages
        } | {n: n for n in stages}
        stage = dvc_names.get(prov["stage"])
        if stage is not None and stage == doc_stage:
            return {
                "state": "ok",
                "summary": [make_text("Provenance: made by this document")],
                "line": None,
                "view": intro
                + [
                    make_paragraph(
                        make_text("Made by this document's own stage, "),
                        make_code(stage),
                        make_text(", which is being run."),
                    )
                ],
            }
        gaps = prov["gaps"]
        if stage is None and not prov["origin"] and not gaps:
            gaps = [{"path": path, "unchecked": False}]
        # What's most wrong is said while it's collapsed
        state, words = "ok", "up to date"
        if not prov["exists"]:
            state, words = "missing", "missing"
            if stage is not None and get_status(stage)["status"] == "not-run":
                words += f": stage {prov['stage']} not run"
        elif stage is not None:
            state, words = get_output_state(path, stage)
        elif get_dvc_file_status(path) == "stale":
            state, words = "stale", "modified since added to DVC"
        if state == "ok" and gaps:
            state = "incomplete"
            gap = gaps[0]
            words = (
                f"{gap['path']} imported from somewhere that can't be checked"
                if gap["unchecked"]
                else f"origin not defined for {gap['path']}"
            )
            if len(gaps) > 1:
                words += f" and {len(gaps) - 1} more"
        if state == "ok":
            summary = "Provenance"
            line = None
        elif state == "missing":
            summary = "⛔ Missing" + words.removeprefix("missing")
            line = f"{noun} {words}"
        elif state == "incomplete":
            summary = "⚠️ Incomplete provenance: " + words
            line = f"{noun} has incomplete provenance: {words}"
        else:
            state = "stale"
            summary = "⚠️ Out of date: " + words
            line = f"{noun} out of date: {words}"
        # How it came to be, stage by stage, upstream first
        order = [n for n in get_closure([path]) if n != doc_stage]
        on_path = {path}
        for name in order:
            on_path.update(d for d in stages[name][0] if not is_bookkeeping(d))
        view: list[dict] = list(intro)
        if order:
            view.append(get_graph(order, path, on_path))
            for name in order:
                view += get_stage_blocks(name, on_path, gaps)
        else:
            nodes = get_origin_nodes(path, gaps)
            view.append(
                make_paragraph(
                    make_text("Not made by a stage. "),
                    *(
                        nodes
                        if nodes
                        and nodes[0].get("value") != "❔ origin not defined"
                        else [make_text("Nothing records where it came from.")]
                    ),
                )
            )
        if prov["copied_from"]:
            view.append(
                make_paragraph(
                    make_text("Copied from "),
                    *get_path_nodes(prov["copied_from"], None),
                )
            )
        if gaps:
            view.append(
                make_paragraph(
                    make_strong("To fix"),
                    make_text(" "),
                    make_code(gaps[0]["path"]),
                    make_text(": " + how_to_define_origin(gaps[0]["path"])),
                )
            )
        if state in ("stale", "missing"):
            view.append(
                make_paragraph(
                    make_strong("To update:"),
                    make_text(" "),
                    make_code("calkit run"),
                )
            )
        return {
            "state": state,
            "summary": [make_text(summary)],
            "line": [make_text(line)] if line else None,
            "view": view,
        }

    def get_reference_provenance(key: str, name: str) -> dict:
        # A value quoted from a reference comes from it, not a pipeline
        found = [
            (path, info)
            for path, k, n, info in iter_declared_values(ck_info)
            if k == key and n == name
        ]
        intro = [
            make_paragraph(
                make_code(name),
                make_text(", quoted from reference "),
                make_code(key),
                *(
                    [make_text(" in "), *get_path_nodes(found[0][0], None)]
                    if found
                    else []
                ),
            )
        ]
        if not found:
            return {
                "state": "missing",
                "summary": [make_text("⛔ Not recorded for its reference")],
                "line": [make_text(f"Value {name} not recorded for {key}")],
                "view": intro
                + [
                    make_paragraph(
                        make_text("calkit.yaml records no value "),
                        make_code(name),
                        make_text(" for "),
                        make_code(key),
                        make_text("; add it with "),
                        make_code("calkit new ref-value"),
                    )
                ],
            }
        info = found[0][1]
        view = list(intro)
        details = [make_text(f"Recorded as {info.get('value')}")]
        if info.get("page") is not None:
            details.append(make_text(f", on page {info['page']}"))
        view.append(make_paragraph(*details))
        if info.get("context"):
            view.append(
                make_paragraph(
                    make_text("Where it says: "),
                    make_emphasis(str(info["context"])),
                )
            )
        checked, problem = check_reference_value(key, name)
        if not checked:
            view.append(
                make_paragraph(
                    make_text(
                        "Not checked against its PDF, which isn't on the "
                        "machine that rendered this; "
                    ),
                    make_code("calkit check repro"),
                    make_text(" checks it"),
                )
            )
            state, summary, line = "ok", "Provenance", None
        elif problem:
            view.append(
                make_paragraph(make_text(f"Doesn't match its PDF: {problem}"))
            )
            state = "stale"
            summary = f"⚠️ Doesn't match its reference: {problem}"
            line = f"Value doesn't match its reference: {problem}"
        else:
            view.append(make_paragraph(make_text("Matches its PDF")))
            state, summary, line = "ok", "Provenance", None
        return {
            "state": state,
            "summary": [make_text(summary)],
            "line": [make_text(line)] if line else None,
            "view": view,
        }

    def get_value_provenance(value: QuartoValue) -> dict:
        if value.ref is not None:
            return get_reference_provenance(*value.ref)
        notebook_path = get_notebook_of_values_path(value.path)
        where = (
            [
                make_text(", saved from a cell of "),
                *get_path_nodes(notebook_path, None),
            ]
            if notebook_path
            else [make_text(" in "), *get_path_nodes(value.path, None)]
        )
        intro = [make_paragraph(make_code(value.key), *where)]
        return get_provenance(value.path, "Value", intro)

    document_path = posixpath.normpath(Path(document_path).as_posix())
    ck_stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    envs = ck_info.get("environments") or {}
    show = ck_info.get("show_provenance") is not False
    values = values or []
    yaml_stages = {
        name: stage
        for name, stage in (dvc_yaml.get("stages") or {}).items()
        if isinstance(stage, dict)
    }
    lock_stages = calkit.pipeline.get_live_lock_stages(
        dvc_lock.get("stages") or {}, yaml_stages
    )
    # Each stage's inputs and outputs relative to the project, as run if
    # it has, since an iterated stage's are only concrete in dvc.lock
    stages: dict[str, tuple[list[str], list[str]]] = {}
    lock_md5s: dict[str, str] = {}
    for name, stage in lock_stages.items():
        wdir = yaml_stages[name.split("@")[0]].get("wdir") or ""
        stages[name] = (
            get_paths((stage or {}).get("deps"), wdir),
            get_paths((stage or {}).get("outs"), wdir),
        )
        for entry in ((stage or {}).get("outs") or []) + (
            (stage or {}).get("deps") or []
        ):
            if isinstance(entry, dict) and isinstance(entry.get("path"), str):
                lock_md5s[
                    posixpath.normpath(posixpath.join(wdir, entry["path"]))
                ] = str(entry.get("md5") or "")
    # What DVC keeps in its cache rather than Git, to show by its hash
    dvc_cached = set()
    for name, stage in yaml_stages.items():
        for out in stage.get("outs") or []:
            if isinstance(out, str):
                dvc_cached.add(
                    posixpath.normpath(
                        posixpath.join(stage.get("wdir") or "", out)
                    )
                )
            elif isinstance(out, dict):
                out_path, opts = next(iter(out.items()))
                if (
                    not isinstance(opts, dict)
                    or opts.get("cache") is not False
                ):
                    dvc_cached.add(
                        posixpath.normpath(
                            posixpath.join(stage.get("wdir") or "", out_path)
                        )
                    )
    locked_bases = {name.split("@")[0] for name in lock_stages}
    for name, stage in yaml_stages.items():
        if (
            name.startswith("_")
            or name in locked_bases
            or "matrix" in stage
            or "foreach" in stage
        ):
            continue
        wdir = stage.get("wdir") or ""
        stages[name] = (
            get_paths(stage.get("deps"), wdir),
            get_paths(stage.get("outs"), wdir),
        )
    # The stage that renders it, named, or else its Quarto stage
    doc_stage = document_stage or next(
        (
            name
            for name, stage in ck_stages.items()
            if isinstance(stage, dict)
            and stage.get("kind") == "quarto"
            and posixpath.normpath(
                posixpath.join(
                    stage.get("wdir") or "", stage.get("target_path") or ""
                )
            )
            == document_path
        ),
        None,
    )
    # What's shown in the document under a label, to link to there
    labels = {c.path: c.label for c in reversed(components) if c.label}
    statuses: dict[str, dict] = {}
    waiting: dict[str, list[str]] = {}
    closure = get_closure(
        [c.path for c in components] + [v.path for v in values if not v.ref]
    )
    records: dict[str, dict] = {}
    for component in components:
        # Its provenance is worked out if any showing of it shows it
        wanted = [
            c
            for c in components
            if c.src == component.src and c.provenance and show
        ]
        if component.src in records:
            continue
        records[component.src] = {
            "kind": component.kind,
            # As the document refers to it, for an image
            "url": posixpath.relpath(
                component.path, posixpath.dirname(document_path) or "."
            ),
            # So what shows it can tell it changed since
            "sha1": get_sha1(component.path),
            "provenance": (
                get_provenance(component.path, _NOUNS[component.kind], [])
                if wanted
                else None
            ),
        }
    value_records: dict[str, dict] = {}
    for value in values:
        key = get_value_key(value)
        wanted_values = [
            v
            for v in values
            if get_value_key(v) == key and v.provenance and show
        ]
        if key not in value_records:
            value_records[key] = {
                "sha1": get_sha1(value.path),
                "provenance": (
                    get_value_provenance(value) if wanted_values else None
                ),
            }
    return {"components": records, "values": value_records}


def get_provenance_path(document_path: str) -> str:
    """Where what a document's components and values came from is written,
    relative to the project, as what renders it finds it."""
    document_path = posixpath.normpath(Path(document_path).as_posix())
    return posixpath.join(PROVENANCE_DIR, document_path + ".json")


def write_provenance(
    components: list[Component],
    document_path: str,
    ck_info: dict,
    wdir: str | None = None,
    document_stage: str | None = None,
    values: list[QuartoValue] | None = None,
) -> str:
    """Write where a document's components and values came from, from the
    project in ``wdir`` as it is, returning where, relative to it.

    Written before every render, so it says how the pipeline stood when the
    document was rendered, and kept out of Git, like the rest of
    ``.calkit/local``, with the document's SHA-1, so what shows it can
    tell the document changed since. Files in Git link to the repo's host,
    from ``git_repo_url`` in ``calkit.yaml``, or else the ``origin`` remote,
    and values quoted from references are checked against PDFs of them on
    this machine, without downloading any.
    """
    import hashlib

    import calkit
    import calkit.dvc
    import calkit.git

    def get_full_path(path: str) -> str:
        return os.path.join(wdir or "", *path.split("/"))

    def read_yaml(name: str) -> dict:
        try:
            with open(get_full_path(name), encoding="utf-8") as f:
                data = calkit.core._load_yaml_readonly(f)
        except OSError:
            return {}
        return data if isinstance(data, dict) else {}

    def get_status(name: str) -> dict:
        # From DVC, run from the project, so it names stages and paths as
        # dvc.lock does, e.g., 'clean' rather than '../dvc.yaml:clean'
        prev_wdir = os.getcwd()
        try:
            os.chdir(wdir or ".")
            if not dvc_stages:
                try:
                    repo = calkit.dvc.get_dvc_repo(wdir=".")
                    dvc_stages.update(
                        {s.addressing: s for s in repo.index.stages}
                    )
                except Exception as e:
                    raise ValueError(
                        f"Can't read the pipeline to check it: {e}"
                    )
            if name not in dvc_stages:
                return {
                    "status": "not-run",
                    "modified_command": False,
                    "modified_inputs": [],
                    "modified_outputs": [],
                    "missing_outputs": [],
                }
            return get_stage_status(dvc_stages[name])
        finally:
            os.chdir(prev_wdir)

    def get_file_url(path: str, commit_sha: str | None) -> str | None:
        # A file in Git on the repo's host, at a commit, or the current one
        if not git_info:
            git_info["remote"] = None
            try:
                repo = calkit.git.get_repo(os.path.abspath(wdir or "."))
                remotes = {r.name: r for r in repo.remotes}
                git_info["remote"] = ck_info.get("git_repo_url") or (
                    remotes["origin"].url if "origin" in remotes else None
                )
                prefix = os.path.relpath(
                    os.path.abspath(wdir or "."), repo.working_dir
                )
                git_info["prefix"] = Path(prefix).as_posix()
                # Unquoted, e.g., a path that isn't ASCII
                git_info["tracked"] = set(repo.git.ls_files("-z").split("\0"))
                git_info["repo"] = repo
                git_info["pushed"] = {}
            except Exception:
                git_info["remote"] = None
        if not git_info["remote"]:
            return None
        repo_path = posixpath.normpath(
            posixpath.join(git_info["prefix"], path)
        )
        if repo_path not in git_info["tracked"]:
            return None
        # At a commit the host has, as far as this clone knows, i.e., one
        # a remote-tracking branch has, or else none
        for sha in (commit_sha, "HEAD"):
            if sha is None:
                continue
            if sha not in git_info["pushed"]:
                try:
                    repo = git_info["repo"]
                    full_sha = repo.commit(sha).hexsha
                    on_remote = bool(
                        repo.git.branch("-r", "--contains", full_sha).strip()
                    )
                except Exception:
                    full_sha, on_remote = None, False
                git_info["pushed"][sha] = full_sha if on_remote else None
            if git_info["pushed"][sha]:
                return calkit.git.get_web_file_url(
                    git_info["remote"], git_info["pushed"][sha], repo_path
                )
        return None

    def check_reference_value(key: str, name: str) -> tuple[bool, str | None]:
        # Against a PDF of the reference already on this machine
        from calkit.references.check import load_collections
        from calkit.references.values import (
            check_value,
            get_entry_file,
            get_pdf,
            iter_declared_values,
            read_pdf_pages,
        )

        for collection_path, k, n, info in iter_declared_values(ck_info):
            if (k, n) != (key, name):
                continue
            try:
                collection = next(
                    c
                    for c in ck_info.get("references") or []
                    if isinstance(c, dict) and c.get("path") == collection_path
                )
                entries = load_collections(
                    wdir=wdir, paths=[collection_path]
                ).get(collection_path, {})
                pdf = get_pdf(
                    collection_path,
                    key,
                    entry=entries.get(key),
                    file=get_entry_file(collection, key),
                    wdir=wdir,
                    download=False,
                    zotero_desktop=False,
                )
                if pdf is None:
                    return False, None
                return True, check_value(
                    read_pdf_pages(pdf.path),
                    info.get("value"),
                    page=info.get("page"),
                    context=info.get("context"),
                )
            except Exception:
                return False, None
        return False, None

    def read_bytes(path: str) -> bytes:
        with open(get_full_path(path), "rb") as f:
            return f.read()

    def get_stage_runs() -> dict:
        # As recorded, and for stages run by a pipeline that's still going,
        # e.g., this document's, from its log, since runs are recorded when
        # it's done
        from calkit.cli.main.core import (
            RUN_INFO_ENV_VAR,
            _stage_run_info_from_log_content,
        )

        stage_runs = calkit.core.read_stage_runs(wdir=wdir)
        try:
            run_info = json.loads(os.environ.get(RUN_INFO_ENV_VAR) or "{}")
            # Only this project's run, not, e.g., a parent project's
            if run_info["project_dir"] != os.path.realpath(wdir or "."):
                return stage_runs
            with open(run_info["log_path"], encoding="utf-8") as f:
                log_content = f.read()
        except (OSError, KeyError, TypeError, ValueError):
            return stage_runs
        lock_stages = (read_yaml("dvc.lock").get("stages")) or {}
        system = calkit.core.get_machine_properties()
        for name, info in _stage_run_info_from_log_content(
            log_content
        ).items():
            # Only those that ran, not ones skipped or gated off here
            if (
                name not in lock_stages
                or not info.get("start_time")
                or info.get("status") != "completed"
            ):
                continue
            stage_runs[name] = {
                "start_time": info["start_time"],
                "git_rev": run_info.get("git_rev"),
                "git_dirty": run_info.get("git_dirty"),
                "system": {k: system.get(k) for k in ("os", "machine")},
                "dvc_lock_hash": calkit.dvc.stage_lock_hash(lock_stages[name]),
            }
        return stage_runs

    dvc_stages: dict[str, Any] = {}
    git_info: dict[str, Any] = {}
    records = get_provenance_records(
        components,
        document_path,
        values=values,
        get_file_url=get_file_url,
        check_reference_value=check_reference_value,
        document_stage=document_stage,
        ck_info=ck_info,
        dvc_yaml=read_yaml("dvc.yaml"),
        dvc_lock=read_yaml("dvc.lock"),
        stage_runs=get_stage_runs(),
        get_stage_status=get_status,
        is_file=lambda p: os.path.isfile(get_full_path(p)),
        is_dir=lambda p: os.path.isdir(get_full_path(p)),
        listdir=lambda p: (
            os.listdir(get_full_path(p))
            if os.path.isdir(get_full_path(p))
            else []
        ),
        read_bytes=read_bytes,
    )
    # So what shows it can tell the document changed since
    with open(get_full_path(document_path), "rb") as f:
        records["source_sha1"] = hashlib.sha1(f.read()).hexdigest()
    # So a graph can be drawn in a page that can't load anything later
    text = read_document_text(get_full_path(document_path)) or ""
    records["embeds_resources"] = embeds_resources(text, document_path, wdir)
    calkit.core.ensure_local_dir(wdir)
    rel_path = get_provenance_path(document_path)
    fpath = get_full_path(rel_path)
    os.makedirs(os.path.dirname(fpath), exist_ok=True)
    calkit.core.write_if_changed(
        fpath, json.dumps(records, indent=2, ensure_ascii=False) + "\n"
    )
    return rel_path


def get_metadata(
    text: str, document_path: str, wdir: str | None = None
) -> list[dict]:
    """The metadata Quarto reads for a document, as written, nearest last:
    its Quarto project's ``_quarto.yml``, its folders' ``_metadata.yml``,
    and its front matter.
    """
    import io

    import calkit

    def load(content: str) -> dict:
        try:
            data = calkit.core._load_yaml_readonly(io.StringIO(content))
        except Exception:
            return {}
        return data if isinstance(data, dict) else {}

    document_path = posixpath.normpath(Path(document_path).as_posix())
    found: list[dict] = []
    quarto_dir = get_quarto_dir(document_path, wdir)
    folder = posixpath.dirname(document_path)
    names = ["_metadata.yml", "_metadata.yaml"]
    while True:
        if folder == quarto_dir:
            names += ["_quarto.yml", "_quarto.yaml"]
        for name in names:
            fpath = os.path.join(wdir or "", folder, name)
            if os.path.isfile(fpath):
                with open(fpath, encoding="utf-8") as f:
                    found.insert(0, load(f.read()))
        if folder in ("", ".", quarto_dir):
            break
        folder = posixpath.dirname(folder)
    m = re.match(r"\s*---\s*\n(.*?)\n---\s*(\n|$)", text, flags=re.DOTALL)
    if m is not None:
        found.append(load(m.group(1)))
    return found


def get_format_options(meta: dict, to: str | None = None) -> list[dict]:
    """A document's metadata, and its options for the format ``to``, e.g.,
    ``html``, or for every format without one."""
    found = [meta]
    formats = meta.get("format")
    to_base = re.split(r"[+-]", to)[0] if to else None
    for name, fmt in (formats if isinstance(formats, dict) else {}).items():
        # E.g., html for an html+raw or an html with extensions
        base = re.split(r"[+-]", str(name))[0]
        if isinstance(fmt, dict) and (to_base is None or base == to_base):
            found.append(fmt)
    return found


def find_office_outputs(
    target_path: str,
    project_dir: str,
    args: list[str],
    since: float,
) -> tuple[str, list[str]]:
    """A document's path in its project, and the Word and PowerPoint files
    that rendering it has written since a time, relative to the project.

    ``target_path`` is relative to the current directory, where Quarto ran
    with ``args``.
    """
    root = os.path.realpath(project_dir)
    full = os.path.realpath(target_path)
    source = Path(os.path.relpath(full, root)).as_posix()
    text = read_document_text(full) or ""
    metas = get_metadata(text, source, root)
    stems = {Path(full).stem}
    quarto_dir = os.path.join(root, get_quarto_dir(source, root))
    # Beside the document, or the same place in its project's output folder
    out_dirs = {
        os.path.join(quarto_dir, name)
        for name in ("_site", "_book", "_manuscript")
    }
    for meta in metas:
        for options in get_format_options(meta):
            if options.get("output-file"):
                stems.add(Path(str(options["output-file"])).stem)
        project = meta.get("project")
        if isinstance(project, dict) and project.get("output-dir"):
            out_dirs.add(os.path.join(quarto_dir, str(project["output-dir"])))
    for i, arg in enumerate(args):
        name, eq, value = arg.partition("=")
        value = value if eq else "".join(args[i + 1 : i + 2])
        if name in ("--output", "-o"):
            stems.add(Path(value).stem)
        elif name == "--output-dir":
            out_dirs |= {
                os.path.abspath(value),
                os.path.join(quarto_dir, value),
            }
    folder = os.path.dirname(full)
    rel_dir = os.path.relpath(folder, quarto_dir)
    dirs = [folder] + [
        d
        for out_dir in sorted(out_dirs)
        for d in (os.path.join(out_dir, rel_dir), out_dir)
    ]
    found = []
    for d in dirs:
        for stem in sorted(stems):
            for ext in (".docx", ".pptx"):
                path = os.path.normpath(os.path.join(d, stem + ext))
                # File times can be a little coarse
                if (
                    os.path.isfile(path)
                    and os.path.getmtime(path) >= since - 2
                ):
                    found.append(Path(os.path.relpath(path, root)).as_posix())
    return source, list(dict.fromkeys(found))


def embeds_resources(
    text: str, document_path: str, wdir: str | None = None
) -> bool:
    """Whether a document's HTML has everything it loads embedded, e.g.,
    with ``embed-resources``, so nothing can be loaded later."""
    embeds = False
    for meta in get_metadata(text, document_path, wdir):
        for options in get_format_options(meta, "html"):
            for key in ("embed-resources", "self-contained"):
                if key in options:
                    embeds = options[key] is True
    return embeds


def get_filter_problem(
    text: str,
    document_path: str,
    wdir: str | None = None,
    to: str | None = None,
) -> str | None:
    """Why the filter that shows ``ckfigure``, ``cktable``, and
    ``ckinclude`` divs won't run for a
    document, or None if it will, from the ``filters`` its front matter,
    its folders' ``_metadata.yml``, and its Quarto project's
    ``_quarto.yml`` list, since Quarto only runs a filter that's listed,
    and this one has to run before Quarto numbers figures.

    Filters listed for a format count for that format, i.e., ``to``, e.g.,
    ``html``, or without one, for every format the document lists.
    """
    document_path = posixpath.normpath(Path(document_path).as_posix())
    metas = get_metadata(text, document_path, wdir)
    if to is not None:
        formats: list[str | None] = [to]
    else:
        formats = sorted(
            {
                str(name)
                for meta in metas
                if isinstance(meta.get("format"), dict)
                for name in meta["format"]
            }
        ) or [None]
    entries = []
    for fmt in formats:
        filters = []
        for meta in metas:
            # Without a format, only filters listed for all of them
            options = get_format_options(meta, fmt) if fmt else [meta]
            for option in options:
                filters += list(option.get("filters") or [])
        entries = [
            f
            for f in filters
            if f == "calkit"
            or (isinstance(f, dict) and f.get("path") == "calkit")
        ]
        if not any(
            isinstance(f, dict) and f.get("at") == "pre-ast" for f in entries
        ):
            break
    else:
        return None
    where = "listed" if not entries else "listed to run at pre-ast"
    return (
        f"The ckfigure, cktable, and ckinclude divs in {document_path} "
        f"need Calkit's filter {where}, before Quarto numbers figures; add "
        "this to its "
        f"front matter or _quarto.yml:\n\n{FILTER_CONFIG}"
    )


def lists_filter(
    text: str, document_path: str, wdir: str | None = None
) -> bool:
    """Whether a document's metadata lists Calkit's filter, so it can't
    render without the extension."""
    return any(
        f == "calkit" or (isinstance(f, dict) and f.get("path") == "calkit")
        for meta in get_metadata(text, document_path, wdir)
        for options in get_format_options(meta)
        if isinstance(options.get("filters"), list)
        for f in options["filters"]
    )


def add_filter(
    text: str, document_path: str, wdir: str | None = None
) -> tuple[str, str | None]:
    """A document's text with Calkit's filter listed in its front matter,
    as the hub's editor lists it, unless its metadata lists it already,
    and why it couldn't be, if it couldn't, e.g., a ``filters`` list
    written on one line.
    """
    if lists_filter(text, document_path, wdir):
        return text, None
    fm = re.match(r"---\n((?:.*?\n)?)---[ \t]*(?:\n|$)", text, re.DOTALL)
    if fm is None:
        return f"---\n{FILTER_CONFIG}---\n\n{text}", None
    body = fm.group(1)
    block = re.search(r"^filters:[ \t]*\n", body, re.MULTILINE)
    if block is not None:
        at = 4 + block.end()
        # Indented like the items already there, which may be at column 0
        indent = re.match(r"([ \t]*)-[ \t]", text[at:])
        item = "".join(
            (indent.group(1) if indent else "  ") + line[2:] + "\n"
            for line in FILTER_CONFIG.splitlines()[1:]
        )
        return text[:at] + item + text[at:], None
    if re.search(r"^filters:", body, re.MULTILINE):
        return text, (
            f"Comments in {document_path} show as text when Quarto 1 "
            "renders it, without Calkit's filter; add it to the filters "
            f"its front matter lists:\n\n{FILTER_CONFIG}"
        )
    return text[:4] + FILTER_CONFIG + text[4:], None


# Comment threads are Quarto 2's editorial marks: a [>> ...] comment after
# the text it's about, with that text optionally highlighted by a [!! ...]
# mark just before it, and its replies after it, on one line. Quarto 2
# writes the same marks as [...]{.quarto-edit-comment} when it rewrites
# them, so that's read too.
COMMENT_CLASS = "quarto-edit-comment"
HIGHLIGHT_CLASS = "quarto-highlight"
_ATTR_KEY_RE = re.compile(r"([A-Za-z_][\w.:-]*)=")
_ATTR_NAME_RE = re.compile(r"[#.]([^\s{}#.]+)")
_ATTR_BARE_RE = re.compile(r"[^\s}]*")
_INCLUDE_RE = re.compile(r"\{\{<\s*include\s+(\S+)\s*>\}\}")
# Lines that aren't paragraphs a comment can be put in, e.g., divs, math,
# shortcodes, HTML, rules, and tables
_NOT_PROSE_RE = re.compile(
    r"^\s*(:::|\$\$|\{\{<|<|\||\+[-=]|(-{3,}|\*{3,}|_{3,})\s*$)"
)
# A document's front matter, which ends with dashes or dots
FRONT_MATTER_RE = re.compile(
    r"---[ \t]*\r?\n(?:.*?\n)?(?:---|\.\.\.)[ \t]*\r?(?:\n|$)", re.DOTALL
)
# Lines that start a block of their own: headings and list items
_BLOCK_START_RE = re.compile(r"^\s*(#{1,6}\s|[-*+]\s|\d+[.)]\s)")
# A paragraph that's only an image, which Quarto makes a figure, and a
# thread after it would make inline
_FIGURE_RE = re.compile(r"^\s*!\[[^\n]*\]\([^)\n]*\)(\{[^{}\n]*\})?\s*$")
# What comment text escapes, which Markdown would read as markup, e.g.,
# math, emphasis, attributes, quotes, citations, or HTML
_ESCAPED_RE = re.compile(r'([\\\[\]`*_$\{\}"<>~^@|])')
# Where a highlight can't go on a line, as Markdown reads it: escapes,
# code, shortcodes, math, links' targets, autolinks, and attributes
_PROTECTED_RE = re.compile(
    r"\\.|(`+)[\s\S]*?\1|\{\{<[\s\S]*?>\}\}|\$[^$]+\$|\]\([^)]*\)"
    r"|<[^>\s]+>|\{[^{}]*\}"
)


@dataclass
class CommentEntry:
    """One message in a Quarto comment thread."""

    author: str
    text: str
    email: str | None = None
    date: str | None = None
    # Attributes this version doesn't know, kept so they survive a rewrite
    attrs: dict[str, str] = dataclasses.field(default_factory=dict)


@dataclass
class QuartoComment:
    """A comment thread in a Quarto document, whose first entry is the
    comment and the rest replies."""

    entries: list[CommentEntry]
    highlight: str | None = None
    resolved: bool = False
    # Its Pandoc identifier, e.g., c-3f9a2c1b, given the first time a tool
    # edits it
    id: str | None = None
    # Attributes this version doesn't know, kept so they survive a rewrite
    attrs: dict[str, str] = dataclasses.field(default_factory=dict)
    # 1-indexed line, and where the marks start and end in it
    line: int = 0
    start: int = 0
    end: int = 0
    # The line its marks end in, where replies are on lines of their own,
    # or 0 for the one they start in
    end_line: int = 0

    def render(self, sep: str = "") -> str:
        """Its marks, with ``sep`` before each reply, e.g., a line break."""

        def escape(text: str) -> str:
            # Without a backtick, between which knitr and Jupyter run inline
            # code even escaped, or a shortcode's braces, which Quarto runs
            text = " ".join(text.split()).replace("`", "\u02cb")
            return _ESCAPED_RE.sub(
                r"\\\1", re.sub(r"\{(?=\{)", "{\u200b", text)
            )

        def render_attrs(
            ident: str | None, attrs: list[tuple[str, str]]
        ) -> str:
            parts = [f"#{ident}"] if ident else []
            for key, value in attrs:
                # On one line, and without a shortcode, which Quarto runs
                # even in an attribute, e.g., {{< env HOME >}} in a name,
                # or a backtick, as in text
                value = " ".join(value.split()).replace("`", "\u02cb")
                value = re.sub(r"\{(?=\{)", "{\u200b", value)
                value = value.replace("\\", "\\\\").replace('"', '\\"')
                parts.append(f'{key}="{value}"')
            return "{" + " ".join(parts) + "}" if parts else ""

        out = f"[!! {self.highlight}]" if self.highlight else ""
        for i, e in enumerate(self.entries):
            attrs = [("reply-to", self.id)] if i and self.id else []
            attrs += [
                (k, v)
                for k, v in [
                    ("author", e.author),
                    ("email", e.email),
                    ("date", e.date),
                ]
                if v
            ]
            if not i:
                attrs += [("resolved", "true")] if self.resolved else []
                attrs += list(self.attrs.items())
            attrs += list(e.attrs.items())
            out += sep if i else ""
            out += f"[>> {escape(e.text)}]"
            out += render_attrs(None if i else self.id, attrs)
        return out


def new_comment_id() -> str:
    import secrets

    return "c-" + secrets.token_hex(4)


def _get_code_lines(text: str) -> set[int]:
    """The 1-indexed lines of a document's front matter and code blocks."""
    lines = text.split("\n")
    out: set[int] = set()
    if lines and lines[0].rstrip() == "---":
        end = next(
            (
                i
                for i in range(1, len(lines))
                if lines[i].rstrip() in ("---", "...")
            ),
            None,
        )
        if end is not None:
            out.update(range(1, end + 2))
    fence = None
    math = False
    for i, line in enumerate(lines, 1):
        if i in out:
            continue
        # Display math, from $$ to $$
        if fence is None and (math or line.lstrip().startswith("$$")):
            out.add(i)
            if line.count("$$") % 2:
                math = not math
            continue
        m = _CODE_FENCE_RE.match(line)
        if m is not None:
            stripped = line.strip()
            if fence is None:
                fence = m.group(1)
            elif stripped == fence[0] * len(stripped) and len(stripped) >= len(
                fence
            ):
                fence = None
                out.add(i)
        if fence is not None:
            out.add(i)
    return out


def _find_marks(line: str) -> list[dict]:
    """The editorial marks in a line, outside inline code, each with its
    kind, text, identifier, classes, attributes, and where it is."""

    # The index of the bracket closing the one at i, or None
    def find_close(i: int) -> int | None:
        depth = 0
        j = i
        while j < len(line):
            c = line[j]
            if c == "\\":
                j += 2
                continue
            if c == "`":
                n = len(line[j:]) - len(line[j:].lstrip("`"))
                k = line.find("`" * n, j + n)
                j = j + n if k < 0 else k + n
                continue
            if c == "[":
                depth += 1
            elif c == "]":
                depth -= 1
                if depth == 0:
                    return j
            j += 1
        return None

    # The identifier, classes, and attributes in braces at i, and where
    # they end, or None
    def read_attrs(
        i: int,
    ) -> tuple[str, list[str], dict[str, str], int] | None:
        ident = ""
        classes: list[str] = []
        attrs: dict[str, str] = {}
        j = i + 1
        while True:
            while j < len(line) and line[j] == " ":
                j += 1
            if j >= len(line):
                return None
            if line[j] == "}":
                return ident, classes, attrs, j + 1
            m = _ATTR_NAME_RE.match(line, j)
            if m is not None:
                if line[j] == "#":
                    ident = m.group(1)
                else:
                    classes.append(m.group(1))
                j = m.end()
                continue
            m = _ATTR_KEY_RE.match(line, j)
            if m is None:
                return None
            j = m.end()
            if j < len(line) and line[j] in "\"'":
                quote, value = line[j], []
                j += 1
                while j < len(line) and line[j] != quote:
                    if line[j] == "\\" and j + 1 < len(line):
                        j += 1
                    value.append(line[j])
                    j += 1
                if j >= len(line):
                    return None
                attrs[m.group(1)] = "".join(value)
                j += 1
            else:
                bare = _ATTR_BARE_RE.match(line, j)
                assert bare is not None
                attrs[m.group(1)] = bare.group(0)
                j = bare.end()

    marks = []
    i = 0
    while i < len(line):
        c = line[i]
        if c == "\\":
            i += 2
            continue
        if c == "`":
            n = len(line[i:]) - len(line[i:].lstrip("`"))
            k = line.find("`" * n, i + n)
            i = i + n if k < 0 else k + n
            continue
        if c != "[":
            i += 1
            continue
        close = find_close(i)
        if close is None:
            i += 1
            continue
        marker = line[i + 1 : i + 4]
        read = (
            read_attrs(close + 1)
            if line[close + 1 : close + 2] == "{"
            else None
        )
        ident, classes, attrs, end = read or ("", [], {}, close + 1)
        if marker in (">> ", "!! "):
            kind = "comment" if marker == ">> " else "highlight"
            text = line[i + 4 : close]
        elif read is not None and COMMENT_CLASS in classes:
            kind, text = "comment", line[i + 1 : close]
        elif read is not None and HIGHLIGHT_CLASS in classes:
            kind, text = "highlight", line[i + 1 : close]
        else:
            i += 1
            continue
        if kind == "comment":
            text = re.sub(r"\\(.)", r"\1", text)
        marks.append(
            {
                "kind": kind,
                "text": text.strip(),
                "ident": ident,
                "attrs": attrs,
                "start": i,
                "end": end,
            }
        )
        i = end
    return marks


def parse_comments(text: str) -> list[QuartoComment]:
    """A Quarto document's comment threads, in order, skipping marks in
    code and front matter."""

    def to_entry(mark: dict, known: tuple[str, ...]) -> CommentEntry:
        attrs = mark["attrs"]
        return CommentEntry(
            author=attrs.get("author", ""),
            text=mark["text"],
            email=attrs.get("email") or None,
            date=attrs.get("date") or None,
            attrs={k: v for k, v in attrs.items() if k not in known},
        )

    code_lines = _get_code_lines(text)
    out = []
    lines = text.split("\n")
    # Replies read with their thread, by line and where they start
    taken: set[tuple[int, int]] = set()
    for lineno, line in enumerate(lines, 1):
        if lineno in code_lines or "[" not in line:
            continue
        marks = [
            m for m in _find_marks(line) if (lineno, m["start"]) not in taken
        ]
        k = 0
        while k < len(marks):
            mark = marks[k]
            highlight = None
            if (
                mark["kind"] == "highlight"
                and k + 1 < len(marks)
                and marks[k + 1]["kind"] == "comment"
                and marks[k + 1]["start"] == mark["end"]
                and "reply-to" not in marks[k + 1]["attrs"]
            ):
                highlight = mark
                k += 1
                mark = marks[k]
            if mark["kind"] != "comment":
                k += 1
                continue
            attrs = mark["attrs"]
            thread = QuartoComment(
                entries=[
                    to_entry(mark, ("author", "email", "date", "resolved"))
                ],
                highlight=highlight["text"] if highlight else None,
                resolved=attrs.get("resolved", "").lower() == "true",
                id=mark["ident"] or None,
                line=lineno,
                start=(highlight or mark)["start"],
                end=mark["end"],
            )
            thread.attrs, thread.entries[0].attrs = thread.entries[0].attrs, {}
            k += 1
            while (
                thread.id
                and k < len(marks)
                and marks[k]["kind"] == "comment"
                and marks[k]["start"] == thread.end
                and marks[k]["attrs"].get("reply-to") == thread.id
            ):
                known = ("author", "email", "date", "reply-to")
                thread.entries.append(to_entry(marks[k], known))
                thread.end = marks[k]["end"]
                k += 1
            # Replies may each be on a line of their own after it, where
            # it ends its line
            thread.end_line = lineno
            while (
                thread.id
                and not lines[thread.end_line - 1][thread.end :].strip()
                and thread.end_line < len(lines)
                and thread.end_line + 1 not in code_lines
            ):
                below = lines[thread.end_line]
                at = len(below) - len(below.lstrip(" \t>"))
                replies = []
                for m in _find_marks(below):
                    if (
                        m["start"] != at
                        or m["kind"] != "comment"
                        or m["attrs"].get("reply-to") != thread.id
                    ):
                        break
                    replies.append(m)
                    at = m["end"]
                if not replies:
                    break
                known = ("author", "email", "date", "reply-to")
                thread.end_line += 1
                for m in replies:
                    thread.entries.append(to_entry(m, known))
                    taken.add((thread.end_line, m["start"]))
                thread.end = at
            out.append(thread)
    return out


def find_comment(
    text: str, id: str | None = None, line: int | None = None
) -> QuartoComment | None:
    """A thread by its ID, with or without its ``c-``, or the first on a
    line."""
    for c in parse_comments(text):
        if (id is not None and c.id in (id, f"c-{id}")) or (
            line is not None and c.line == line
        ):
            return c
    return None


def write_comment(text: str, comment: QuartoComment) -> str:
    """A document's text with a parsed thread's marks written over with
    what it is now, each reply on a line of its own where a line can end,
    i.e., not in a heading or table row, or before more of its line."""
    lines = text.split("\n")
    end_line = comment.end_line or comment.line
    line = lines[comment.line - 1]
    rest = lines[end_line - 1][comment.end :]
    sep = ""
    # A line under it of only = or - makes it a heading, and a | may make
    # it a table's row
    below = lines[end_line] if end_line < len(lines) else ""
    if (
        not rest.strip()
        and not line.lstrip().startswith("#")
        and _NOT_PROSE_RE.match(line) is None
        and "|" not in line
        and re.fullmatch(r"\s*(=+|-+)\s*", below) is None
    ):
        # Indented to stay in a list item or quote
        lead = re.match(r"(\s*>\s?)*\s*(([-*+]|\d+[.)])\s+)?", line)
        sep = "\n" + (re.sub(r"[^>\s]", " ", lead.group(0)) if lead else "")
    rendered = (line[: comment.start] + comment.render(sep)).split("\n")
    comment.end_line = comment.line + len(rendered) - 1
    comment.end = len(rendered[-1])
    rendered[-1] += rest
    lines[comment.line - 1 : end_line] = rendered
    return "\n".join(lines)


def delete_comment(text: str, comment: QuartoComment) -> str:
    """A document's text without a parsed thread, keeping the text it
    highlighted."""
    lines = text.split("\n")
    end_line = comment.end_line or comment.line
    line = lines[comment.line - 1]
    rest = lines[end_line - 1][comment.end :]
    start = comment.start
    kept = comment.highlight or ""
    # Without the space left before it, e.g., in "text [>> note] more"
    if (
        not kept
        and start > 0
        and line[start - 1] == " "
        and (not rest or rest[0] in " .,;:!?)")
    ):
        start -= 1
    lines[comment.line - 1 : end_line] = [line[:start] + kept + rest]
    return "\n".join(lines)


def find_highlightable(src: str, text: str) -> list[int]:
    """Where a highlight's text is on a line, outside marks, code, and the
    like, as Markdown reads it, which is where a highlight can go."""
    taken = [(m["start"], m["end"]) for m in _find_marks(src)]
    taken += [(m.start(), m.end()) for m in _PROTECTED_RE.finditer(src)]
    out = []
    pos = src.find(text)
    while pos >= 0:
        end = pos + len(text)
        if not any(s < end and pos < e for s, e in taken):
            out.append(pos)
        pos = src.find(text, pos + 1)
    return out


def get_highlight_occ(
    text: str, line: int, column: int, highlight: str
) -> int | None:
    """Which time a highlight starting at a column of a line appears where
    ``add_comment`` counts them, or None if one can't go there, e.g., in
    code or across marks."""
    lines = text.split("\n")
    if (
        not 1 <= line <= len(lines)
        or line in _get_code_lines(text)
        or _NOT_PROSE_RE.match(lines[line - 1]) is not None
        or "\n" in highlight
        or re.search(r"[\[\]]", highlight)
        or highlight.endswith("\\")
    ):
        return None
    places = find_highlightable(lines[line - 1], highlight)
    return places.index(column) if column in places else None


def add_comment(
    text: str, line: int, comment: QuartoComment, occ: int = 0
) -> tuple[str, QuartoComment]:
    """A document's text with a thread put in the paragraph at or after a
    line: after its highlight's ``occ``-th occurrence there, which the
    thread highlights, or else at the paragraph's end, or on a line of its
    own after a figure. One on nothing, i.e., at line 0 with no highlight,
    goes at the top, in a paragraph of its own under any front matter.
    Also returns the thread, saying where it is."""
    lines = text.split("\n")
    code_lines = _get_code_lines(text)
    # Front matter is YAML, which a mark would break
    fm = re.match(FRONT_MATTER_RE, text)
    n_fm_lines = fm.group().rstrip("\n").count("\n") + 1 if fm else 0
    comment.end_line = 0
    if not line and not comment.highlight:
        rendered = comment.render()
        before = [""] if n_fm_lines else []
        after = (
            [""]
            if n_fm_lines < len(lines) and lines[n_fm_lines].strip()
            else []
        )
        lines[n_fm_lines:n_fm_lines] = [*before, rendered, *after]
        comment.line = n_fm_lines + len(before) + 1
        comment.start, comment.end = 0, len(rendered)
        return "\n".join(lines), comment
    if line <= n_fm_lines:
        raise ValueError("Front matter can't hold a comment")

    def is_prose(i: int) -> bool:
        return (
            i not in code_lines
            and bool(lines[i - 1].strip())
            and _NOT_PROSE_RE.match(lines[i - 1]) is None
        )

    first = next(
        (i for i in range(max(line, 1), len(lines) + 1) if is_prose(i)), None
    )
    if first is None:
        raise ValueError(f"No paragraph at or after line {line}")
    # To the block's end: a heading is one line, and a list item ends where
    # the next starts
    last = first
    while (
        last < len(lines)
        and is_prose(last + 1)
        and _BLOCK_START_RE.match(lines[last]) is None
        and not lines[last - 1].lstrip().startswith("#")
    ):
        last += 1
    rendered = comment.render()
    if comment.highlight:
        if (
            "\n" in comment.highlight
            or re.search(r"[\[\]]", comment.highlight)
            or comment.highlight.endswith("\\")
        ):
            raise ValueError(
                "A highlight must be one line, without brackets or a final \\"
            )
        seen = 0
        for i in range(first, last + 1):
            src = lines[i - 1]
            for pos in find_highlightable(src, comment.highlight):
                if seen == occ:
                    end = pos + len(comment.highlight)
                    lines[i - 1] = src[:pos] + rendered + src[end:]
                    comment.line, comment.start = i, pos
                    comment.end = pos + len(rendered)
                    return "\n".join(lines), comment
                seen += 1
        raise ValueError(
            f"'{comment.highlight}' isn't in the paragraph at line {first}"
        )
    if first == last and _FIGURE_RE.match(lines[first - 1]):
        after = [""] if last < len(lines) and lines[last].strip() else []
        lines[last:last] = ["", rendered, *after]
        comment.line, comment.start, comment.end = last + 2, 0, len(rendered)
        return "\n".join(lines), comment
    src = lines[last - 1]
    stripped = src.rstrip()
    # Before a heading's attributes, or a line's hard break
    m = re.search(r"\s*(\{[^{}]*\}|\\)$", stripped)
    heading = stripped.lstrip().startswith("#")
    if heading or (m is not None and m.group(1) == "\\"):
        pos = m.start() if m is not None else len(stripped)
        lines[last - 1] = src[:pos] + rendered + src[pos:]
        comment.line, comment.start = last, pos
        comment.end = pos + len(rendered)
        return "\n".join(lines), comment
    # On a line of its own after the paragraph's, still in it, indented to
    # stay in a list item or quote
    lead = re.match(r"(\s*>\s?)*\s*(([-*+]|\d+[.)])\s+)?", src)
    prefix = re.sub(r"[^>\s]", " ", lead.group(0)) if lead else ""
    lines.insert(last, prefix + rendered)
    comment.line, comment.start = last + 1, len(prefix)
    comment.end = len(prefix) + len(rendered)
    return "\n".join(lines), comment


def comment_to_dict(path: str, comment: QuartoComment, text: str) -> dict:
    """A thread as ``calkit list comments --json`` reports it, with the
    line it's in, without marks, as what it's about."""
    line = text.split("\n")[comment.line - 1]
    anchor = line
    for c in reversed([c for c in parse_comments(line)]):
        anchor = anchor[: c.start] + (c.highlight or "") + anchor[c.end :]
    return {
        "id": comment.id,
        "path": path,
        "line": comment.line,
        "nlines": (comment.end_line or comment.line) - comment.line + 1,
        "column": comment.start,
        "end_column": comment.end,
        "resolved": comment.resolved,
        "issue": comment.attrs.get("issue"),
        "highlight": (
            {"text": comment.highlight, "occ": 0}
            if comment.highlight
            else None
        ),
        "anchor": {
            "line": comment.line,
            "end_line": comment.line,
            "text": " ".join(anchor.split()),
        },
        "messages": [
            {
                "author": e.author,
                "email": e.email,
                "date": e.date,
                "text": e.text,
            }
            for e in comment.entries
        ],
        "attrs": comment.attrs,
    }


def list_comments(
    path: str, read: Callable[[str], str | None] | None = None
) -> list[dict]:
    """Every thread in a document and the files it includes, in document
    order, so threads in an include come where it's included."""

    def read_file(p: str) -> str | None:
        if not os.path.isfile(p):
            return None
        with open(p, encoding="utf-8") as f:
            return f.read()

    read = read or read_file

    def walk(p: str, seen: tuple[str, ...]) -> list[dict]:
        text = read(p)
        if text is None:
            return []
        code_lines = _get_code_lines(text)
        threads = parse_comments(text)
        out = []
        for lineno, line in enumerate(text.split("\n"), 1):
            out += [
                comment_to_dict(p, c, text)
                for c in threads
                if c.line == lineno
            ]
            m = _INCLUDE_RE.search(line)
            if m is not None and lineno not in code_lines:
                inc = posixpath.normpath(
                    posixpath.join(posixpath.dirname(p), m.group(1))
                )
                if inc not in seen:
                    out += walk(inc, seen + (inc,))
        return out

    return walk(path, (path,))


def comment_documents(ck_info: dict) -> list[str]:
    """The ``.qmd`` documents whose threads, with those in the files they
    include, are the project's: those the pipeline renders, those in the
    usual folders of documents, e.g., ``docs``, and those declared as
    documents, publications, or presentations."""
    from calkit.models.core import DOCUMENT_FOLDER_NAMES, is_detected_document

    out = []
    stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    for stage in stages.values():
        if (
            isinstance(stage, dict)
            and stage.get("kind") == "quarto"
            and str(stage.get("target_path", "")).endswith(".qmd")
        ):
            out.append(
                posixpath.join(stage.get("wdir") or "", stage["target_path"])
            )
    for folder in DOCUMENT_FOLDER_NAMES:
        for root, dirs, files in os.walk(folder):
            dirs[:] = sorted(d for d in dirs if not d.startswith((".", "_")))
            for f in sorted(files):
                path = posixpath.join(Path(root).as_posix(), f)
                if f.lower().endswith(".qmd") and is_detected_document(path):
                    out.append(path)
    for section in ("documents", "publications", "presentations"):
        for item in ck_info.get(section) or []:
            path = item.get("path") if isinstance(item, dict) else None
            if isinstance(path, str) and path.lower().endswith(".qmd"):
                out.append(posixpath.normpath(path))
    return list(dict.fromkeys(out))


def find_comment_path(ck_info: dict, id: str) -> str | None:
    """The file with a thread, by its ID, among the project's Quarto
    documents and the files they include."""
    for doc in comment_documents(ck_info):
        for c in list_comments(doc):
            if c["id"] in (id, f"c-{id}"):
                return str(c["path"])
    return None


# What a review copy in Word is rendered with, so comments in the source
# aren't printed, whether or not the document lists Calkit's filter
REVIEW_FILTER_LUA = (
    STRIP_MARKS_LUA
    + r"""
local function drop_empty(el)
  if #el.content == 0 then return {} end
end
return {{Inlines = handle_inlines}, {Para = drop_empty, Plain = drop_empty}}
"""
)
# Inline math as Pandoc reads it: no space just inside the dollar signs,
# and no digit after, so "$5 and $10" isn't any
_INLINE_MATH_RE = re.compile(
    r"(?<![\\$])\$(?![\s$])((?:\\.|[^$\\])+?)(?<!\s)\$(?![\d$])", re.S
)
_IMAGE_RE = re.compile(
    r"!\[(?P<alt>[^\]]*)\]\((?P<path>[^)\s]+)[^)]*\)"
    r"(?:\{(?P<attrs>[^{}]*)\})?"
)
_COMPUTED_CODE_RE = re.compile(r"`(?:r\s|\{\w+\}\s*)[^`]*`")
_CITATION_RE = re.compile(
    r"\[[^\[\]]*(?<![\w\\])@[\w{][^\[\]]*\]"
    r"|(?<![\w\\])-?@(?:\{[^}]*\}|\w(?:[\w:.#$%&+?<>~/-]*\w)?)"
)
# What isn't typed as it reads: code, shortcodes, math, where links go,
# citations and references, footnotes, attributes, and HTML
_MARKUP_RE = re.compile(
    r"<!--.*?-->|(?P<tick>`+).+?(?P=tick)|\{\{<.*?>\}\}"
    r"|" + _INLINE_MATH_RE.pattern + r"|" + _CITATION_RE.pattern + r"|!\["
    r"|\]\([^)]*\)(?:\{[^{}]*\})?|\]\{[^{}]*\}|\[\^[^\]]*\]|\{[^{}]*\}"
    r"|</?[A-Za-z][^>]*>",
    re.S,
)
# Text that's in YAML: a code cell's caption and a document's title
_YAML_TEXT_RE = re.compile(
    r"^\s*(?:(?:#|//|%%|--)\|\s*[a-z]+-cap|title|subtitle|abstract):\s+"
)
_CELL_CAPTION_RE = re.compile(
    r"^\s*(?:#|//|%%|--)\|\s*[a-z]+-cap:\s+[^\s|>\[!]"
)
_CELL_LABEL_RE = re.compile(r"^\s*(?:#|//|%%|--)\|\s*label:\s*(\S+)")


def is_quarto(path: str) -> bool:
    return path.lower().endswith(".qmd")


def flatten(
    main_path: str, read: Callable[[str], str | None] | None = None
) -> list[calkit.latex.SourceLine]:
    """A document's lines with its includes inlined, keeping each line's
    file and number.

    Quarto finds an include from the main document's folder, even one in an
    included file, or from the project's for a path starting with ``/``.
    """
    import calkit.latex

    main = posixpath.normpath(Path(main_path).as_posix())
    read = read or calkit.latex.read_file
    out: list[calkit.latex.SourceLine] = []

    def visit(path: str, above: tuple[str, ...]) -> None:
        text = None if path in above else read(path)
        if text is None:
            return
        code_lines = _get_code_lines(text)
        for i, line in enumerate(text.split("\n"), 1):
            m = _INCLUDE_RE.fullmatch(line.strip())
            if m is None or i in code_lines:
                out.append(calkit.latex.SourceLine(path, i, line))
                continue
            name = m.group(1).strip("\"'")
            folder = (
                get_quarto_dir(main)
                if name.startswith("/")
                else posixpath.dirname(main)
            )
            visit(
                posixpath.normpath(posixpath.join(folder, name.lstrip("/"))),
                (*above, path),
            )
            # So what's around an include never joins it
            out.append(calkit.latex.SourceLine(path, i, ""))

    visit(main, ())
    return out


def blocks(
    lines: list[calkit.latex.SourceLine],
) -> list[calkit.latex.Block]:
    """Split flattened Quarto source into blocks that each render as a
    paragraph: paragraphs, headings, list items, tables, display math,
    captions, and the title and abstract. Code isn't one, since what it
    prints isn't typed there."""
    import itertools

    from calkit.latex import Block, SourceLine

    out: list[Block] = []
    cur: list[SourceLine] = []

    def end(floating: bool = False) -> None:
        nonlocal cur
        if cur:
            out.append(
                Block(cur, floating=floating, markdown=True, quarto=True)
            )
        cur = []

    def read_front_matter(fm: list[SourceLine]) -> None:
        nonlocal cur
        i = 0
        while i < len(fm):
            first = fm[i]
            i += 1
            under = []
            while i < len(fm) and re.match(r"\s|$", fm[i].text):
                under.append(fm[i])
                i += 1
            m = _YAML_TEXT_RE.match(first.text)
            if m is None:
                continue
            if re.match(r"[|>][-+\d]*\s*$", first.text[m.end() :]) is None:
                cur = [first, *(ln for ln in under if ln.text.strip())]
                end()
                continue
            for ln in under:
                if ln.text.strip():
                    cur.append(ln)
                else:
                    end()
            end()

    for _, group in itertools.groupby(lines, key=lambda ln: ln.path):
        file_lines = list(group)
        start = 0
        if file_lines[0].lineno == 1 and file_lines[0].text.rstrip() == "---":
            closing = next(
                (
                    i
                    for i, ln in enumerate(file_lines[1:], 1)
                    if ln.text.rstrip() in ("---", "...")
                ),
                None,
            )
            if closing is not None:
                read_front_matter(file_lines[1:closing])
                start = closing + 1
        fence: str | None = None
        math = html = table = False
        for ln in file_lines[start:]:
            text, stripped = ln.text, ln.text.strip()
            if fence is not None:
                if stripped and stripped == fence[0] * max(
                    len(stripped), len(fence)
                ):
                    fence = None
                elif _CELL_CAPTION_RE.match(text):
                    cur = [ln]
                    end()
                continue
            if html:
                html = "-->" not in text
                continue
            if math:
                cur.append(ln)
                if "$$" in text:
                    math = False
                    end()
                continue
            is_row = re.match(r"\s*(\||\+[-=])", text) is not None
            if table and not is_row:
                end(floating=True)
            table = is_row
            m = _CODE_FENCE_RE.match(text)
            if m is not None:
                end()
                fence = m.group(1)
            elif stripped.startswith("$$"):
                end()
                cur.append(ln)
                math = "$$" not in stripped[2:]
                if not math:
                    end()
            elif stripped.startswith("<!--") and (
                "-->" not in stripped or stripped.endswith("-->")
            ):
                # Inside a paragraph, it doesn't end it
                html = "-->" not in stripped
            elif not stripped or re.match(
                r"(:::|\{\{<.*>\}\}$|(-{3,}|\*{3,}|_{3,})$)",
                stripped,
            ):
                end()
            elif is_row:
                if cur and not cur[-1].text.lstrip().startswith(("|", "+")):
                    end()
                cur.append(ln)
            else:
                heading = re.match(r"#{1,6}\s", stripped) is not None
                if (
                    heading
                    or _BLOCK_START_RE.match(text)
                    or re.match(r"((:|Table:)\s|\[\^[^\]]*\]:)", stripped)
                ):
                    end()
                cur.append(ln)
                if heading:
                    end()
        end(floating=table)
    return [b for b in out if b.display or b.text]


def is_note(block: calkit.latex.Block) -> bool:
    """Whether a block is a footnote's text, e.g., ``[^1]: See above.``"""
    return (
        block.quarto
        and re.match(r"\s*\[\^[^\]]*\]:", block.lines[0].text) is not None
    )


def get_rendered_text(src: str) -> str:
    """Roughly what a block of Quarto source reads as in Word, without
    what's filled in when it renders, e.g., values and citations."""
    lines = []
    for line in src.split("\n"):
        for mark in reversed(_find_marks(line)):
            kept = mark["text"] if mark["kind"] == "highlight" else ""
            line = line[: mark["start"]] + kept + line[mark["end"] :]
        lines.append(line)
    text = "\n".join(lines)
    yaml = _YAML_TEXT_RE.match(text)
    if yaml is not None:
        text = re.sub(
            r"^([\"'])(.*)\1\s*$", r"\2", text[yaml.end() :], flags=re.S
        )
    text = re.sub(r"^\s*\[\^[^\]]*\]:\s*", "", text)
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    text = _IMAGE_RE.sub(lambda m: m.group("alt"), text)
    text = re.sub(r"\{\{<.*?>\}\}", " ", text, flags=re.S)
    text = _COMPUTED_CODE_RE.sub(" ", text)
    text = _INLINE_MATH_RE.sub(" ", text)
    text = _CITATION_RE.sub(" ", text)
    text = re.sub(r"\[\^[^\]]*\]", "", text)
    text = re.sub(r"\[([^\[\]]*)\](\([^)]*\)|\{[^{}]*\})+", r"\1", text)
    text = re.sub(r"\{[^{}]*\}[ \t]*$", "", text, flags=re.M)
    text = re.sub(r"</?[A-Za-z][^>]*>", "", text)
    # Tables' rules and bars
    text = re.sub(r"^\s*[|+][-=:|+ ]+$", "", text, flags=re.M)
    text = re.sub(r"(?<!\\)\|", " ", text)
    text = re.sub(
        r"^\s*(?:>\s*)*(#{1,6}|[-*+]|\d+[.)]|:|Table:)?(?<=\S)\s+",
        "",
        text,
        flags=re.M,
    )
    text = re.sub(r"(?<!\\)[*`]|(?<!\\)\b_|(?<![\\\w])_|(?<!\\)_\b", "", text)
    text = re.sub(r"\\([^\w\s])", r"\1", text)
    return " ".join(text.split())


def find_markup(src: str) -> list[tuple[int, int]]:
    """Where a block's source has what isn't typed as it reads, which an
    edit to its text can't be made in."""
    spans = []
    offset = 0
    for line in src.split("\n"):
        for mark in _find_marks(line):
            start, stop = mark["start"], mark["end"]
            if mark["kind"] == "highlight" and mark["text"]:
                at = line.index(mark["text"], start)
                spans.append((offset + start, offset + at))
                start = at + len(mark["text"])
            spans.append((offset + start, offset + stop))
        offset += len(line) + 1
    yaml = _YAML_TEXT_RE.match(src)
    if yaml is not None:
        spans.append((0, yaml.end()))
    for m in _MARKUP_RE.finditer(src):
        if not any(a < m.end() and m.start() < b for a, b in spans):
            spans.append(m.span())
    return sorted(spans)


def find_inline_math(src: str) -> list[tuple[int, int]]:
    """Where the LaTeX of each piece of a block's inline math is."""
    taken = [
        m.span() for m in re.finditer(r"<!--.*?-->|(`+).+?\1", src, flags=re.S)
    ]
    return [
        m.span(1)
        for m in _INLINE_MATH_RE.finditer(src)
        if not any(a < m.end() and m.start() < b for a, b in taken)
    ]


def from_word_text(text: str, src: str = "") -> str:
    """Text from Word as it's typed in Quarto, where quotes and dashes are
    made when it renders, except any the source has as they are."""
    typed = {
        "\u2019": "'",
        "\u2018": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "--",
        "\u2014": "---",
        "\u2026": "...",
        "\u00a0": " ",
    }
    return text.translate(
        {ord(k): v for k, v in typed.items() if k not in src}
    )


def escape_text(text: str) -> str:
    """Text typed in Word so Markdown reads it as text."""
    return re.sub(r"([\\\[\]`*_$\{\}<>~^@|])", r"\\\1", text)


def is_valid_text(src: str) -> bool:
    """Whether a block that's in YAML, e.g., a title, still reads as all of
    its text, e.g., without a colon that ends it. Other blocks always do."""
    import calkit

    if _YAML_TEXT_RE.match(src) is None:
        return True
    try:
        data = calkit.ryaml.load(
            re.sub(r"^\s*(?:#|//|%%|--)\|\s*", "", src, flags=re.M)
        )
    except Exception:
        return False
    if not isinstance(data, dict) or len(data) != 1:
        return False
    (value,) = data.values()

    def squash(text: str) -> str:
        return "".join(c for c in text if c.isalnum())

    return isinstance(value, str) and squash(value) == squash(
        src[src.index(":") + 1 :]
    )


def find_shown_figures(
    lines: list[calkit.latex.SourceLine],
    main_path: str,
    exists: Callable[[str], bool],
) -> list[calkit.latex.ShownFigure]:
    """Where flattened Quarto source shows figures, with ``exists`` saying
    whether a project path is there. One a code cell draws has no file."""
    from calkit.latex import ShownFigure

    root = posixpath.dirname(posixpath.normpath(Path(main_path).as_posix()))
    out: list[ShownFigure] = []
    # Each open div, with its figure if it's one
    divs: list[ShownFigure | None] = []
    fence: str | None = None
    cell: ShownFigure | None = None

    def new_figure(label: str | None) -> ShownFigure:
        fig = ShownFigure(
            [], {label} if label else set(), set(), caption_below=True
        )
        out.append(fig)
        return fig

    for ln in lines:
        text, stripped = ln.text, ln.text.strip()
        at = (ln.path, ln.lineno)
        for div in divs:
            if div is not None:
                div.lines.add(at)
        m = _CODE_FENCE_RE.match(text)
        if fence is not None:
            if cell is not None:
                cell.lines.add(at)
                label = _CELL_LABEL_RE.match(text)
                if label is not None:
                    cell.labels.add(label.group(1))
            if stripped and stripped == fence[0] * max(
                len(stripped), len(fence)
            ):
                # Only one that says it makes a figure
                if cell is not None and not any(
                    x.startswith("fig-") for x in cell.labels
                ):
                    out.remove(cell)
                fence = cell = None
            continue
        if m is not None:
            fence = m.group(1)
            if re.match(r"\s*[`~]{3,}\s*\{\w", text):
                cell = new_figure(None)
                cell.lines.add(at)
            continue
        if re.fullmatch(r"(?:>\s*)*:{3,}", stripped):
            if divs:
                divs.pop()
            continue
        if _DIV_OPEN_RE.match(text):
            attrs = extract_components(text)
            ident = re.search(r"#(fig-[\w:.-]+)", text)
            shows = bool(attrs) and attrs[0].kind == "figure"
            fig = None
            if (ident or shows) and not any(divs):
                fig = new_figure(ident.group(1) if ident else None)
                fig.lines.add(at)
            divs.append(fig)
            on = next((d for d in divs if d is not None), None)
            if shows and on is not None and exists(attrs[0].path):
                on.paths.append(attrs[0].path)
            continue
        for image in _IMAGE_RE.finditer(text):
            ident = re.search(r"#(fig-[\w:.-]+)", image.group("attrs") or "")
            fig = next((d for d in divs if d is not None), None)
            fig = fig or new_figure(ident.group(1) if ident else None)
            fig.lines.add(at)
            name = image.group("path")
            path = posixpath.normpath(
                name.lstrip("/")
                if name.startswith("/")
                else posixpath.join(root, name)
            )
            if not path.startswith("..") and exists(path):
                fig.paths.append(path)
    return out


def place_comment(
    text: str, line: int, comment: QuartoComment, occ: int = 0
) -> str:
    """A document's text with a thread on the block at a line: in it where
    it's prose, else, e.g., for a table or a figure code draws, on its own
    after it, or at the top for the title."""
    lines = text.split("\n")
    fm = re.match(FRONT_MATTER_RE, text)
    if fm and line <= fm.group().rstrip("\n").count("\n") + 1:
        comment.highlight = None
        return add_comment(text, 0, comment)[0]
    src = lines[line - 1]
    code_lines = _get_code_lines(text)
    if line in code_lines or _NOT_PROSE_RE.match(src):
        comment.highlight = None
        last = line
        while last < len(lines) and (
            last + 1 in code_lines
            if line in code_lines
            else lines[last].strip()
        ):
            last += 1
        # A table's caption is part of it
        under = next(
            (i for i in range(last, len(lines)) if lines[i].strip()), None
        )
        if under is not None and re.match(r"\s*(:|Table:)\s", lines[under]):
            last = under + 1
        after = [""] if last < len(lines) and lines[last].strip() else []
        lines[last:last] = ["", comment.render(), *after]
        return "\n".join(lines)
    if comment.highlight:
        try:
            return add_comment(text, line, comment, occ)[0]
        except ValueError:
            # Across lines or markup, so it's on the whole paragraph
            comment.highlight = None
    if re.match(r"\s*(:|Table:)\s", src):
        # Attributes have to end a caption for it to be referred to
        m = re.search(r"\s*\{[^{}]*\}\s*$", src)
        pos = m.start() if m is not None else len(src.rstrip())
        lines[line - 1] = src[:pos] + comment.render() + src[pos:]
        return "\n".join(lines)
    return add_comment(text, line, comment)[0]
