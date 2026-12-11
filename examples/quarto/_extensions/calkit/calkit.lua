---@diagnostic disable: undefined-global
-- Written by Calkit; changes are overwritten when the pipeline compiles.
-- Shows values from pipeline results with
-- {{< ckvalue results/metrics.json key .2f >}}, read from the results file
-- each time the document renders.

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

local function inline(node)
  local kind = node.type
  if kind == "text" then
    return words(node.value or "")
  elseif kind == "strong" then
    return pandoc.Inlines({pandoc.Strong(inlines(node.children))})
  elseif kind == "emphasis" then
    return pandoc.Inlines({pandoc.Emph(inlines(node.children))})
  elseif kind == "inlineCode" then
    return pandoc.Inlines({pandoc.Code(node.value or "")})
  elseif kind == "link" then
    return pandoc.Inlines({
      pandoc.Link(inlines(node.children), node.url or ""),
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
  local head, body, columns = {}, {}, 0
  for index, row in ipairs(node.children or {}) do
    local cells, header = {}, false
    for _, item in ipairs(row.children or {}) do
      if item.header then
        header = true
      end
      table.insert(cells, {pandoc.Plain(inlines(item.children))})
    end
    if #cells > columns then
      columns = #cells
    end
    if index == 1 and header then
      head = cells
    else
      table.insert(body, cells)
    end
  end
  local aligns, widths = {}, {}
  for index = 1, columns do
    aligns[index] = pandoc.AlignDefault
    widths[index] = 0
  end
  return pandoc.utils.from_simple_table(
    pandoc.SimpleTable({}, aligns, widths, head, body)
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

local n_popovers = 0
local superscripts = {
  ["0"] = "⁰", ["1"] = "¹", ["2"] = "²", ["3"] = "³", ["4"] = "⁴",
  ["5"] = "⁵", ["6"] = "⁶", ["7"] = "⁷", ["8"] = "⁸", ["9"] = "⁹",
  ["-"] = "⁻",
}
-- A value's text as inlines, with the math a format like .2m writes, e.g.,
-- $1.23 \times 10^{4}$, as math
local function get_value_inlines(text, has_math)
  local out = pandoc.Inlines({})
  local pos = 1
  if has_math then
    for start, tex, stop in text:gmatch("()%$([^$]*)%$()") do
      if start > pos then
        out:insert(pandoc.Str(text:sub(pos, start - 1)))
      end
      out:insert(pandoc.Math("InlineMath", tex))
      pos = stop
    end
  end
  if pos <= #text then
    out:insert(pandoc.Str(text:sub(pos)))
  end
  return out
end
-- A value's text with its math as Unicode, e.g., 1.23 × 10⁴, for a label
local function get_plain_text(text, has_math)
  if not has_math then
    return text
  end
  return (text:gsub("%$([^$]*)%$", function(tex)
    return (tex:gsub("^%-", "\u{2212}"):gsub(
      " \\times 10%^{(%-?%d+)}",
      function(exp)
        return " × 10" .. exp:gsub(".", superscripts)
      end
    ))
  end))
end
local function with_provenance(text, key, path, kwargs, has_math)
  local out = get_value_inlines(text, has_math)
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
  local label = "Where " .. get_plain_text(text, has_math) .. " came from"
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
  local inner = get_value_inlines(text, has_math)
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
    return tonumber((text:gsub("_", "")))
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
    return tonumber(plain) or token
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

-- A finite number's sign, digits, and exponent, as Python's repr writes it
local function repr_digits(v)
  local s
  for p = 0, 16 do
    s = string.format("%." .. p .. "e", v)
    if tonumber(s) == v then
      break
    end
  end
  local sign, int, frac, exp_text = s:match("^(-?)(%d)%.?(%d*)e([-+]%d+)$")
  local digits = (int .. frac):gsub("0+$", "")
  if digits == "" then
    digits = "0"
  end
  return sign, digits, tonumber(exp_text) or 0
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

-- A value with one spec of Python's format mini-language, and whether
-- it's written as math, as with .2m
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
      text = string.format("%" .. sign .. "." .. prec .. "f", n * 100) .. "%"
    elseif kind == "r" then
      text = to_figures(n, math.max(tonumber(prec), 1))
      if sign == "+" and text:sub(1, 1) ~= "-" then
        text = "+" .. text
      end
    elseif kind == "m" then
      -- Scientific notation as e writes it, but as math, e.g.,
      -- $1.23 \times 10^{4}$, and one that isn't finite as Python writes it
      if n ~= n or n == math.huge or n == -math.huge then
        text = to_figures(n, 1)
        if sign == "+" and text:sub(1, 1) ~= "-" then
          text = "+" .. text
        end
      else
        local s, mantissa, exp = string.format(
          "%" .. sign .. "." .. prec .. "e", n
        ):match("^([+-]?)([%d.]+)e([-+]%d+)$")
        text = "$" .. s .. mantissa .. " \\times 10^{"
          .. math.tointeger(tonumber(exp)) .. "}$"
      end
    else
      text = string.format("%" .. sign .. "." .. prec .. kind, n)
    end
  end
  if sep ~= "" then
    text = group_digits(text, sep)
  end
  return text, kind == "m"
end

-- A value with a format as Calkit takes one: a bare spec, e.g., .2f, or a
-- template with fields, e.g., {value:.1f} m/s, and whether it has math
local function format_value(value, fmt)
  if fmt == "" then
    return to_text(value), false
  end
  if not fmt:find("{", 1, true) then
    return format_spec(value, fmt)
  end
  local ok = true
  local has_math = false
  local text = fmt:gsub("{([^{}]*)}", function(field)
    local spec = field:match("^[%w_]*:?(.*)$")
    local formatted, is_math = format_spec(value, spec or "")
    if formatted == nil then
      ok = false
      return ""
    end
    has_math = has_math or is_math
    return formatted
  end)
  if not ok then
    return nil
  end
  return text, has_math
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
    local text, has_math = nil, false
    if value ~= nil then
      text, has_math = format_value(value, fmt)
    end
    if text == nil then
      quarto.log.warning(
        "Can't show ckvalue " .. source .. " " .. key .. " " .. fmt
      )
      return pandoc.Str("??")
    end
    return with_provenance(text, path .. ":" .. key, path, kwargs, has_math)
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
    local text, has_math = format_value(value, fmt)
    if text == nil then
      quarto.log.warning(
        "Can't show ckrefval " .. key .. " " .. name .. " " .. fmt
      )
      return pandoc.Str("??")
    end
    return with_provenance(
      text, "ref:" .. key .. ":" .. name, values_path, kwargs, has_math
    )
  end,
}
