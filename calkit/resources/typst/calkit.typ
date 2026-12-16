// Written by Calkit; changes are overwritten when the pipeline compiles.
//
// Shows values, figures, tables, and files from the project's pipeline in a
// Typst document, by their paths relative to the project, read each time the
// document compiles:
//
//   #import "calkit.typ": ckvalue, ckrefval, ckfigure, cktable, ckinclude
//
//   The RMS is #ckvalue("results/metrics.json", "rms", format: ".3f").
//
//   #ckfigure("figures/fit.png", caption: [The fit.]) <fig-fit>
//
// or by the names calkit.yaml gives them, e.g., #ckvalue("fit-slope") and
// #ckfigure("fit").
//
// Paths start at the project's folder, which must be Typst's root, as
// Calkit's typst stage sets it, e.g., typst compile --root . paper/paper.typ

// Set by the hub's editor, so a component opens where it came from when
// clicked, and what the project doesn't have yet shows as missing rather
// than stopping the draft
#let _preview = sys.inputs.at("calkit-preview", default: none) != none
#let _missing = json(bytes(sys.inputs.at("calkit-missing", default: "[]")))

#let _placeholder(path) = rect(
  width: 100%,
  height: 3cm,
  fill: luma(240),
  stroke: luma(200),
  align(center + horizon, text(fill: luma(100))[Missing: #raw(path)]),
)

// A path relative to the project as Typst reads it, from its root
#let _path(path) = if path.starts-with("/") { path } else { "/" + path }

#let _mark(path, body) = if _preview {
  link("calkit:" + path, body)
} else {
  body
}

#let _extension(path) = lower(path.split(".").last())

#let _load(path) = {
  let ext = _extension(path)
  if ext == "json" {
    json(_path(path))
  } else if ext == "toml" {
    toml(_path(path))
  } else {
    yaml(_path(path))
  }
}

// What calkit.yaml names, by kind and name: a figure's, table's, or
// result's path, and a value's path and key, from its sections and its
// stages' outputs
#let _list(v) = if type(v) == array { v } else { () }
// A path with . and .. parts resolved, as Python's posixpath.normpath does
#let _norm(path) = {
  let parts = ()
  for part in path.split("/") {
    if part == "" or part == "." { continue }
    if part == ".." and parts.len() > 0 and parts.last() != ".." {
      let _ = parts.pop()
    } else {
      parts.push(part)
    }
  }
  parts.join("/", default: ".")
}
#let _names() = {
  let info = yaml("/calkit.yaml")
  let out = (figure: (:), table: (:), result: (:), value: (:))
  let add(out, kind, name, entry) = {
    let names = out.at(kind, default: (:))
    names.insert(name, entry)
    out.insert(kind, names)
    out
  }
  for (section, kind) in (figures: "figure", tables: "table") {
    for e in _list(info.at(section, default: none)) {
      if type(e) == dictionary and e.at("name", default: none) != none {
        out = add(out, kind, e.name, (path: _norm(e.path), key: none))
      }
    }
  }
  // A name results gives more than once, or that couldn't be one, is a
  // result's, as before names were checked
  let results = _list(info.at("results", default: none)).filter(e => type(e) == dictionary and e.at("name", default: none) != none and "path" in e)
  let counts = (:)
  for e in results {
    let name = str(e.name)
    counts.insert(name, counts.at(name, default: 0) + 1)
  }
  for e in results {
    let name = str(e.name)
    let key = e.at("key", default: none)
    let legacy = counts.at(name) > 1 or name.match(regex("^[A-Za-z0-9][A-Za-z0-9_-]*$")) == none
    let kind = if key == none or legacy { "result" } else { "value" }
    if kind == "result" and name in out.result { continue }
    out = add(out, kind, name, (path: _norm(e.path), key: if kind == "value" { key }))
  }
  let stages = info.at("pipeline", default: none)
  stages = if type(stages) == dictionary { stages.at("stages", default: none) }
  for (_, stage) in if type(stages) == dictionary { stages } else { (:) } {
    let wdir = if type(stage) == dictionary { stage.at("wdir", default: none) }
    let prefix = if wdir == none { "" } else { wdir.trim("/", at: end) + "/" }
    let outputs = if type(stage) == dictionary { stage.at("outputs", default: none) }
    for o in _list(outputs) {
      if type(o) != dictionary or "path" not in o { continue }
      let path = _norm(prefix + o.path)
      // One naming values is a result, which needn't say so
      let values = _list(o.at("values", default: none))
      let kind = o.at("kind", default: if values.len() > 0 { "result" } else { none })
      if o.at("name", default: none) != none and kind != none {
        out = add(out, kind, o.name, (path: path, key: none))
      }
      for v in _list(o.at("values", default: none)) {
        if type(v) == dictionary and "name" in v and "key" in v {
          out = add(out, "value", v.name, (path: path, key: v.key))
        }
      }
    }
  }
  out
}

// A figure's or table's path, by the name calkit.yaml declares, or as it
// is, since a name has no / or .
#let _src(kind, src) = if "." in src or "/" in src { src } else {
  _names().at(kind).at(src, default: (path: src)).path
}

// A results file by the name calkit.yaml declares, or else as a path, and a
// notebook as the values the pipeline saves from its cells
#let _results_path(source) = {
  let ext = _extension(source)
  let path = source
  if ext not in ("json", "yaml", "yml", "toml", "ipynb") {
    let names = _names()
    let named = names.result.at(source, default: names.value.at(source, default: none))
    if named != none { path = named.path }
  }
  if _extension(path) == "ipynb" {
    path = ".calkit/notebooks/outputs/" + path.trim("./", at: start) + "/values.json"
  }
  path
}

// A dotted key, e.g., fit.coeffs.0, with numbers indexing lists from 0
#let _lookup(data, key) = {
  let value = data
  for part in key.split(".") {
    if type(value) == dictionary and part in value {
      value = value.at(part)
    } else if type(value) == array and part.match(regex("^-?\d+$")) != none {
      let i = int(part)
      if i < 0 { i += value.len() }
      if i < 0 or i >= value.len() { return none }
      value = value.at(i)
    } else {
      return none
    }
  }
  value
}

#let _is_number(v) = type(v) == int or type(v) == float

#let _finite(v) = type(v) == int or not (float.is-nan(v) or float.is-infinite(v))

#let _negative(v) = if type(v) == int { v < 0 } else { repr(v).starts-with("-") }

// A finite float's magnitude exactly, as digits d and a scale s for
// d / 10^s, from its integer mantissa: times 2 for each power of 2 it's
// over, or times 5 for each it's under, as 1 / 2 = 5 / 10
#let _exact(a) = {
  let m = calc.abs(a)
  let up = 0
  while m >= 9007199254740992.0 {
    m = m / 2.0
    up += 1
  }
  let down = 0
  while calc.fract(m) != 0 {
    m = m * 2.0
    down += 1
  }
  let digits = str(int(m)).clusters().map(int)
  let (factor, times) = if up > 0 { (2, up) } else { (5, down) }
  for _ in range(times) {
    let carry = 0
    for i in range(digits.len() - 1, -1, step: -1) {
      let d = digits.at(i) * factor + carry
      digits.at(i) = calc.rem(d, 10)
      carry = calc.quo(d, 10)
    }
    while carry > 0 {
      digits.insert(0, calc.rem(carry, 10))
      carry = calc.quo(carry, 10)
    }
  }
  (digits.map(str).join(), down)
}

// Digits rounded half to even to n of them, where rest is what follows,
// and whether that carried into a new first digit
#let _round_off(digits, rest) = {
  let first = if rest == "" { 0 } else { int(rest.at(0)) }
  let after = rest.slice(calc.min(1, rest.len())).trim("0", at: end)
  let odd = digits != "" and calc.rem(int(digits.last()), 2) == 1
  if not (first > 5 or (first == 5 and (after != "" or odd))) {
    return (digits, false)
  }
  let i = digits.len() - 1
  while i >= 0 and digits.at(i) == "9" { i -= 1 }
  if i < 0 {
    return ("1" + "0" * digits.len(), true)
  }
  (digits.slice(0, i) + str(int(digits.at(i)) + 1) + "0" * (digits.len() - 1 - i), false)
}

// A finite number's significant digits exactly, without leading or trailing
// zeros, and the exponent of the first
#let _significant(v) = {
  let (digits, scale) = if type(v) == int { (str(calc.abs(v)), 0) } else { _exact(v) }
  let lead = digits.position(regex("[1-9]"))
  if lead == none { return ("0", 0) }
  (digits.slice(lead).trim("0", at: end), digits.len() - lead - 1 - scale)
}

// Digits rounded half to even to n significant figures, padded, and the
// exponent of the first
#let _round_digits(digits, exp, n) = {
  if digits.len() <= n { return (digits + "0" * (n - digits.len()), exp) }
  let (kept, carried) = _round_off(digits.slice(0, n), digits.slice(n))
  if carried { (kept.slice(0, n), exp + 1) } else { (kept, exp) }
}

// A finite number's digits, without leading or trailing zeros, and the
// exponent of the first: the fewest that read back as it, as Python's repr
// writes them
#let _digits(v) = {
  let (digits, exp) = _significant(v)
  if type(v) == int or v == 0 { return (digits, exp) }
  let a = calc.abs(v)
  for n in range(1, 18) {
    let (d, e) = _round_digits(digits, exp, n)
    if float(d + "e" + repr(e - n + 1)) == a {
      return (d.trim("0", at: end), e)
    }
  }
  (digits, exp)
}

// A finite number's magnitude as %.{prec}f writes it
#let _fixed(v, prec) = {
  let (digits, scale) = if type(v) == int { (str(calc.abs(v)), 0) } else { _exact(v) }
  let s = if scale <= prec {
    digits + "0" * (prec - scale)
  } else {
    let drop = scale - prec
    digits = "0" * calc.max(0, drop + 1 - digits.len()) + digits
    _round_off(digits.slice(0, digits.len() - drop), digits.slice(digits.len() - drop)).at(0)
  }
  s = s.trim("0", at: start)
  s = "0" * calc.max(0, prec + 1 - s.len()) + s
  if prec == 0 { return s }
  s.slice(0, s.len() - prec) + "." + s.slice(s.len() - prec)
}

// A finite number's magnitude's mantissa digits and exponent as %.{prec}e
// writes them
#let _scientific(v, prec) = {
  if v == 0 { return ("0" * (prec + 1), 0) }
  let (digits, exp) = _significant(v)
  _round_digits(digits, exp, prec + 1)
}

#let _exponent(exp) = (if exp < 0 { "-" } else { "+" }) + (if calc.abs(exp) < 10 { "0" } else { "" }) + str(calc.abs(exp))

#let _join_mantissa(digits) = if digits.len() > 1 { digits.at(0) + "." + digits.slice(1) } else { digits }

// A float as Python's repr writes it, which is how JSON does
#let _repr_float(v) = {
  if float.is-nan(v) { return "NaN" }
  if float.is-infinite(v) { return if v > 0 { "Infinity" } else { "-Infinity" } }
  let sign = if _negative(v) { "-" } else { "" }
  let (digits, exp) = _digits(v)
  if exp < -4 or exp >= 16 {
    sign + _join_mantissa(digits) + "e" + _exponent(exp)
  } else if exp < 0 {
    sign + "0." + "0" * (-exp - 1) + digits
  } else if digits.len() <= exp + 1 {
    sign + digits + "0" * (exp + 1 - digits.len()) + ".0"
  } else {
    sign + digits.slice(0, exp + 1) + "." + digits.slice(exp + 1)
  }
}

// A value as JSON writes it
#let _to_text(value) = {
  if type(value) == str { value }
  else if type(value) == bool { if value { "true" } else { "false" } }
  else if value == none { "null" }
  // Not str, which writes a minus sign
  else if type(value) == int { repr(value) }
  else if type(value) == float { _repr_float(value) }
  else { str(json.encode(value, pretty: false)) }
}

// A number to some significant figures, written in full, rounded half up
// from the digits its repr writes, as calkit.sty rounds them
#let _to_figures(v, figures) = {
  if type(v) == float and float.is-nan(v) { return "nan" }
  if type(v) == float and float.is-infinite(v) { return if v > 0 { "inf" } else { "-inf" } }
  if v == 0 { return _to_text(v) }
  let sign = if _negative(v) { "-" } else { "" }
  let (digits, exp) = _digits(v)
  if digits.len() > figures {
    let up = int(digits.at(figures)) >= 5
    digits = digits.slice(0, figures)
    if up {
      let i = digits.len() - 1
      while i >= 0 and digits.at(i) == "9" { i -= 1 }
      if i < 0 {
        digits = "1" + "0" * (figures - 1)
        exp += 1
      } else {
        digits = digits.slice(0, i) + str(int(digits.at(i)) + 1) + "0" * (figures - 1 - i)
      }
    }
  }
  digits = digits + "0" * (figures - digits.len())
  if exp >= figures - 1 {
    sign + digits + "0" * (exp - figures + 1)
  } else if exp >= 0 {
    sign + digits.slice(0, exp + 1) + "." + digits.slice(exp + 1)
  } else {
    sign + "0." + "0" * (-exp - 1) + digits
  }
}

#let _group(text, sep) = {
  let m = text.match(regex("^(\D*)(\d+)(.*)$"))
  if m == none { return text }
  let (pre, whole, post) = m.captures
  let groups = ()
  while whole.len() > 3 {
    groups.insert(0, whole.slice(whole.len() - 3))
    whole = whole.slice(0, whole.len() - 3)
  }
  groups.insert(0, whole)
  pre + groups.join(sep) + post
}

// A number as printf writes it with a sign flag, a precision, and one of
// fFeEgG
#let _format_float(flag, prec, kind, v) = {
  let lower-kind = lower(kind)
  let upper(text) = if kind == lower-kind { text } else { std.upper(text) }
  let sign = if _negative(v) { "-" } else if flag == "+" { "+" } else { "" }
  if type(v) == float and float.is-nan(v) { return upper(sign + "nan") }
  if type(v) == float and float.is-infinite(v) { return upper(sign + "inf") }
  let text = if lower-kind == "f" {
    _fixed(v, prec)
  } else if lower-kind == "e" {
    let (digits, exp) = _scientific(v, prec)
    _join_mantissa(digits) + "e" + _exponent(exp)
  } else {
    // g: e's exponent decides between e and f, then trailing zeros go
    let p = if prec == 0 { 1 } else { prec }
    let (digits, exp) = _scientific(v, p - 1)
    let text = if exp >= -4 and exp < p {
      _fixed(v, p - 1 - exp)
    } else {
      _join_mantissa(digits) + "e" + _exponent(exp)
    }
    let m = text.match(regex("^([^e]*)(e.*)?$"))
    let (body, tail) = m.captures
    if "." in body { body = body.trim("0", at: end).trim(".", at: end) }
    body + if tail == none { "" } else { tail }
  }
  upper(sign + text)
}

// A value with one spec of Python's format mini-language, or none if it
// can't be: text, or math content for m
#let _format_spec(value, spec) = {
  let m = spec.match(regex("^([+-]?)([,_]?)(?:\.(\d+))?([fFeEgGdmr%s]?)$"))
  if m == none { return none }
  let (sign, sep, prec, kind) = m.captures
  if sign == "-" { sign = "" }
  if kind == "s" or (kind == "" and not _is_number(value)) {
    if prec != none { return none }
    return _group(_to_text(value), sep)
  }
  if not _is_number(value) { return none }
  if kind == "" and prec != none { return none }
  let p = if prec == none { 6 } else { int(prec) }
  let text = if kind == "" {
    (if sign != "" and not _negative(value) { sign } else { "" }) + _to_text(value)
  } else if kind == "d" {
    if type(value) == float and (not _finite(value) or calc.fract(value) != 0) { return none }
    let n = int(value)
    (if n < 0 { "-" } else if sign == "+" { "+" } else { "" }) + str(calc.abs(n))
  } else if kind == "%" {
    _format_float(sign, p, "f", value * 100.0) + "%"
  } else if kind == "r" {
    let t = _to_figures(value, calc.max(p, 1))
    if sign == "+" and not t.starts-with("-") { "+" + t } else { t }
  } else if kind == "m" {
    if not _finite(value) {
      let t = _to_figures(value, 1)
      if sign == "+" and not t.starts-with("-") { "+" + t } else { t }
    } else {
      let (digits, exp) = _scientific(value, p)
      let s = if _negative(value) { "-" } else if sign == "+" { "+" } else { "" }
      return $#(s + _join_mantissa(digits)) times 10^#str(exp)$
    }
  } else {
    _format_float(sign, p, kind, value)
  }
  if sep != "" { _group(text, sep) } else { text }
}

// A value with a format as Calkit takes one: a bare spec, e.g., .2f, or a
// template with fields, e.g., {value:.1f} m/s
#let _format_value(value, format) = {
  if format == none or format == "" { return _to_text(value) }
  if "{" not in format { return _format_spec(value, format) }
  let failed = false
  let parts = ()
  let rest = format
  while rest != "" {
    let m = rest.match(regex("\{([^{}]*)\}"))
    if m == none {
      parts.push(rest)
      rest = ""
    } else {
      parts.push(rest.slice(0, m.start))
      let field = m.captures.at(0)
      let spec = field.match(regex("^[\w]*:?(.*)$")).captures.at(0)
      let formatted = _format_spec(value, spec)
      if formatted == none { return none }
      parts.push(formatted)
      rest = rest.slice(m.end)
    }
  }
  parts.join()
}

// A value from a results file, or the results file calkit.yaml declares by
// name, at a dotted key, with a Python format spec, e.g., .3f
// A value calkit.yaml names, e.g., ckvalue("fit-slope"), or else from a
// results file by its path, or a result's name, and key
#let ckvalue(source, key: none, format: none, ..args) = {
  let key = if args.pos().len() > 0 { args.pos().at(0) } else if key != none { key } else {
    _names().value.at(source, default: (key: none)).key
  }
  let path = _results_path(source)
  if path in _missing { return _mark(path, "??") }
  let value = _lookup(_load(path), key)
  let text = if value == none { none } else { _format_value(value, format) }
  _mark(path, if text == none { "??" } else { text })
}

// A value quoted from a reference, by its citation key and name, from what
// calkit.yaml records for it
#let ckrefval(key, name, format: none) = {
  // Named for its key percent-encoded, as Python's
  // urllib.parse.quote(key, safe="") writes it
  let file = key.clusters().map(c => {
    if c.match(regex("^[A-Za-z0-9_.~-]$")) != none { c } else {
      array(bytes(c)).map(b => "%" + (if b < 16 { "0" } else { "" }) + upper(str(b, base: 16))).join()
    }
  }).join()
  let path = ".calkit/local/file-parts/calkit.yaml/reference-values/" + file + ".json"
  if path in _missing { return _mark(path, "??") }
  let value = json(_path(path)).at(name, default: none)
  let text = if value == none { none } else { _format_value(value, format) }
  _mark(path, if text == none { "??" } else { text })
}

// An image from the project as a numbered figure
#let ckfigure(src, caption: none, width: auto, height: auto, ..args) = {
  let src = _src("figure", src)
  let body = if src in _missing {
    _placeholder(src)
  } else {
    image(_path(src), width: width, height: height)
  }
  figure(
    _mark(src, body),
    kind: image,
    caption: caption,
    ..args,
  )
}

// A CSV or TSV file from the project as a numbered table, up to rows rows
// after its header
#let cktable(src, caption: none, rows: 25, header: true, ..args) = {
  let src = _src("table", src)
  if src in _missing {
    return figure(_mark(src, _placeholder(src)), caption: caption, kind: table, ..args)
  }
  let delimiter = if _extension(src) == "tsv" { "\t" } else { "," }
  let data = csv(_path(src), delimiter: delimiter)
  let n = if data.len() == 0 { 1 } else { data.at(0).len() }
  let head = if header and data.len() > 0 { data.at(0) } else { none }
  let body = if head == none { data } else { data.slice(1) }
  figure(
    _mark(src, table(
      columns: n,
      ..if head != none { (table.header(..head.map(strong)),) },
      ..body.slice(0, calc.min(rows, body.len())).flatten(),
    )),
    caption: caption,
    kind: table,
    ..args,
  )
}

// A file from the project: Typst's content, or any other text as is
#let ckinclude(src) = {
  if src in _missing { return _mark(src, _placeholder(src)) }
  let ext = _extension(src)
  if ext == "typ" {
    _mark(src, include _path(src))
  } else if ext in ("png", "jpg", "jpeg", "gif", "svg", "webp", "pdf") {
    _mark(src, image(_path(src)))
  } else {
    _mark(src, raw(read(_path(src)), block: true, lang: ext))
  }
}
