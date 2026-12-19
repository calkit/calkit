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
// A JSON list from the hub's editor, or from Calkit's typst stage, paths
// separated by colons, which Windows doesn't allow in names
#let _missing = {
  let raw = sys.inputs.at("calkit-missing", default: "")
  if raw.starts-with("[") { json(bytes(raw)) } else if raw == "" { () } else { raw.split(":") }
}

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
    // As YAML, which JSON is, since Typst's JSON reader gets the last digit
    // of some numbers wrong, unless it escapes UTF-16 surrogates, which
    // Typst's YAML reader can't read
    let raw = read(_path(path))
    if raw.contains(regex("\\\\u[dD][89abAB]")) { json(bytes(raw)) } else { yaml(bytes(raw)) }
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

// A dotted key's value, in an array so a null found isn't one not found,
// e.g., fit.coeffs.0, with numbers indexing lists from 0, and at each level
// the longest run of parts naming a key, so keys can have dots, as
// calkit.questions.resolve_key finds them
#let _lookup(data, parts) = {
  if parts.len() == 0 { return (data,) }
  if type(data) == dictionary {
    for end in range(parts.len(), 0, step: -1) {
      let name = parts.slice(0, end).join(".")
      if name in data {
        let found = _lookup(data.at(name), parts.slice(end))
        if found != none { return found }
      }
    }
  } else if type(data) == array and parts.first().match(regex("^-?\d+$")) != none {
    let i = int(parts.first())
    if i < 0 { i += data.len() }
    if i >= 0 and i < data.len() { return _lookup(data.at(i), parts.slice(1)) }
  }
  none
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
// A value as JSON writes it, with Python's separators, and a string in a
// list or dictionary quoted
#let _to_text(value) = {
  if type(value) == str { value }
  else if type(value) == bool { if value { "true" } else { "false" } }
  else if value == none { "null" }
  // Not str, which writes a minus sign
  else if type(value) == int { repr(value) }
  else if type(value) == float { _repr_float(value) }
  else if type(value) == array {
    "[" + value.map(v => if type(v) == str { str(json.encode(v)) } else { _to_text(v) }).join(", ") + "]"
  } else if type(value) == dictionary {
    "{" + value.pairs().map(((k, v)) => str(json.encode(k)) + ": " + if type(v) == str { str(json.encode(v)) } else { _to_text(v) }).join(", ") + "}"
  } else { str(json.encode(value, pretty: false)) }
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

// Digits in groups of size from the right, joined by sep
#let _group(digits, sep, size) = {
  if sep == "" { return digits }
  let groups = ()
  while digits.len() > size {
    groups.insert(0, digits.slice(digits.len() - size))
    digits = digits.slice(0, digits.len() - size)
  }
  groups.insert(0, digits)
  groups.join(sep)
}

#let _len(text) = text.clusters().len()

// Text padded with fill to a width, aligned as Python aligns it, where =
// pads after the sign and prefix, which head is
#let _pad(head, body, fill, align, width) = {
  let n = width - _len(head + body)
  if n <= 0 { return head + body }
  if align == "<" { head + body + fill * n }
  else if align == "^" { fill * calc.quo(n, 2) + head + body + fill * (n - calc.quo(n, 2)) }
  else if align == "=" { head + fill * n + body }
  else { fill * n + head + body }
}

// A number's g-style digits, as printf writes them, with trailing zeros
// dropped unless alt, and fixed-point notation for an exponent from -4 to
// below most
#let _general(v, p, most, alt) = {
  let (digits, exp) = _scientific(v, p - 1)
  let text = if exp >= -4 and exp < most {
    _fixed(v, p - 1 - exp)
  } else {
    _join_mantissa(digits) + "e" + _exponent(exp)
  }
  let (body, tail) = text.match(regex("^([^e]*)(e.*)?$")).captures
  if alt {
    if "." not in body { body += "." }
  } else if "." in body {
    body = body.trim("0", at: end).trim(".", at: end)
  }
  body + if tail == none { "" } else { tail }
}

// A value with one spec of Python's format mini-language, as
// calkit.results.format_with_spec takes it, or none where Python can't
// format it: text, or math content for m
#let _format_spec(value, spec) = {
  let m = spec.match(regex("^(?:(.)?([<>=^]))?([-+ ]?)(z?)(#?)(0?)(\d*)([,_]?)(?:\.(\d+))?([bdeEfFgGnosxX%rm]?)$"))
  if m == none { return none }
  let (fill, align, sign, z, alt, zero, width, sep, prec, kind) = m.captures
  let alt = alt == "#"
  let width = if width == "" { 0 } else { int(width) }
  // Python's bool is an int that writes itself as a word without a spec
  if type(value) == bool {
    if spec == "" { return if value { "True" } else { "False" } }
    value = if value { 1 } else { 0 }
  }
  if value == none { return if spec == "" { "None" } else { none } }
  if type(value) == str {
    if kind not in ("", "s") or sign != "" or z != "" or alt or sep != "" or align == "=" { return none }
    let text = if prec == none { value } else { value.clusters().slice(0, calc.min(int(prec), _len(value))).sum(default: "") }
    let fill = if fill != none { fill } else if zero != "" { "0" } else { " " }
    return _pad("", text, fill, if align == none { "<" } else { align }, width)
  }
  if not _is_number(value) or kind == "s" { return none }
  let float-kind = kind in ("e", "E", "f", "F", "g", "G", "%", "r", "m") or (kind in ("", "n") and type(value) == float)
  if type(value) == float and not float-kind { return none }
  let int-kind = type(value) == int and kind in ("", "d", "n", "b", "o", "x", "X")
  if int-kind and (prec != none or z != "") { return none }
  if (sep == "," and kind in ("b", "o", "x", "X")) or (sep != "" and kind == "n") { return none }
  // r formats a Decimal, which takes neither _ nor 0 with an alignment
  if kind == "r" and _finite(value) and (sep == "_" or (zero != "" and align != none)) { return none }
  if (sep != "" or zero != "" or fill != none or align != none or width > 0) and kind == "m" { return none }
  // Python formats an int as a float for these, and the values of %, m
  // as their values times 100 and as e does
  if type(value) == int and kind in ("e", "E", "f", "F", "g", "G", "%", "m") { value = float(value) }
  if kind == "%" { value = value * 100.0 }
  let finite = _finite(value)
  let nan = type(value) == float and float.is-nan(value)
  let negative = not nan and (if finite { _negative(value) } else { value < 0 })
  let p = if prec == none { 6 } else { int(prec) }
  let prefix = ""
  let body = if not finite {
    if nan { "nan" } else { "inf" }
  } else if kind in ("b", "o", "x", "X") {
    let base = if kind == "b" { 2 } else if kind == "o" { 8 } else { 16 }
    if alt { prefix = "0" + kind }
    str(calc.abs(value), base: base)
  } else if type(value) == int and kind in ("", "d", "n") {
    str(calc.abs(value))
  } else if kind in ("f", "F") {
    _fixed(value, p) + if alt and p == 0 { "." } else { "" }
  } else if kind == "%" {
    _fixed(value, p) + if alt and p == 0 { "." } else { "" }
  } else if kind in ("e", "E", "m") {
    let (digits, exp) = _scientific(value, p)
    let mantissa = _join_mantissa(digits) + if alt and p == 0 { "." } else { "" }
    if kind == "m" {
      let s = if negative and not (z != "" and digits.match(regex("[1-9]")) == none) { "-" } else if sign == "+" { "+" } else { "" }
      let math = $#(s + mantissa) times 10^#str(exp)$
      return if sign == " " and s == "" { " " + math } else { math }
    }
    mantissa + "e" + _exponent(exp)
  } else if kind in ("g", "G", "n") {
    _general(value, calc.max(p, 1), calc.max(p, 1), alt)
  } else if kind == "r" {
    let text = _to_figures(value, calc.max(p, 1)).trim("-", at: start)
    if alt and "." not in text { text + "." } else { text }
  } else if prec == none {
    // Bare, a float is as repr writes it
    let text = _repr_float(calc.abs(value))
    if alt and "." not in text { text.replace("e", ".e") } else { text }
  } else {
    // Bare with a precision, like g, but in exponent form an exponent
    // earlier, and with a digit after any point
    let text = _general(value, calc.max(p, 1), calc.max(p, 1) - 1, alt)
    if "e" in text or "." in text { text } else { text + ".0" }
  }
  if kind in ("F", "E", "G", "X") { body = upper(body) }
  if kind == "%" { body += "%" }
  // z makes a negative zero after rounding positive
  if z != "" and negative and finite and body.match(regex("[1-9]")) == none {
    negative = false
  }
  let sign-text = if negative { "-" } else if sign == "+" { "+" } else if sign == " " { " " } else { "" }
  let head = sign-text + prefix
  let fill = if fill != none { fill } else if zero != "" { "0" } else { " " }
  let align = if align != none { align } else if zero != "" { "=" } else { ">" }
  // Separators go into zero padding too
  let size = if kind in ("b", "o", "x", "X") { 4 } else { 3 }
  if sep != "" and finite {
    let digit = if size == 4 { "[0-9a-fA-F]" } else { "[0-9]" }
    let (whole, rest) = body.match(regex("^(" + digit + "*)(.*)$")).captures
    let grouped = _group(whole, sep, size)
    if fill == "0" and align == "=" {
      while _len(head + grouped + rest) < width {
        whole = "0" + whole
        grouped = _group(whole, sep, size)
      }
    }
    body = grouped + rest
  }
  _pad(head, body, fill, align, width)
}

// A value written as Python's str or repr writes it, for !s and !r
#let _convert(value, conversion) = {
  if type(value) == str { if conversion == "s" { value } else if "'" not in value { "'" + value + "'" } else { none } }
  else if type(value) == bool { if value { "True" } else { "False" } }
  else if value == none { "None" }
  else if type(value) == float and not _finite(value) { _format_spec(value, "") }
  else if _is_number(value) { _to_text(value) }
  else { none }
}

// A value with a format as Calkit takes one: a bare spec, e.g., .2f, or a
// template with fields, e.g., {value:.1f} m/s, as Python's str.format
// fills it with the value, given as {}, {0}, or {value}, and {{ and }} for
// braces, or none if it can't
#let _format_value(value, format) = {
  if format == none or format == "" { return _to_text(value) }
  if "{" not in format and "}" not in format { return _format_spec(value, format) }
  let parts = ()
  let last = 0
  let numbering = none
  for m in format.matches(regex("\{\{|\}\}|\{([^{}]*)\}|[{}]")) {
    parts.push(format.slice(last, m.start))
    last = m.end
    if m.text == "{{" or m.text == "}}" {
      parts.push(m.text.first())
      continue
    }
    if m.captures.at(0) == none { return none }
    let field = m.captures.at(0).match(regex("^(\w*)(?:!([rs]))?(?::(.*))?$"))
    if field == none { return none }
    let (name, conversion, spec) = field.captures
    // Python numbers {} fields automatically, and can't mix that with
    // naming them, and has one positional argument
    if name == "" {
      if numbering == false or numbering == 1 { return none }
      numbering = 1
    } else if name == "0" {
      if numbering != none and numbering != false { return none }
      numbering = false
    } else if name != "value" { return none }
    let target = value
    if conversion != none {
      target = _convert(value, conversion)
      if target == none { return none }
    }
    let formatted = _format_spec(target, if spec == none { "" } else { spec })
    if formatted == none { return none }
    parts.push(formatted)
  }
  parts.push(format.slice(last))
  parts.join()
}

// A value formatted, or a compile error saying why it can't be, as Calkit
// stops a Quarto document rendering, rather than showing ?? for a value
// that's there, e.g., for an unknown format code
#let _format_found(value, format, key, path) = {
  let text = _format_value(value, format)
  if text == none {
    panic("Can't format '" + str(key) + "' in '" + path + "' with '" + str(format) + "'")
  }
  text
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
  let found = _lookup(_load(path), str(key).split("."))
  if found == none { return _mark(path, "??") }
  _mark(path, _format_found(found.first(), format, key, path))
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
  let data = _load(path)
  if type(data) != dictionary or name not in data { return _mark(path, "??") }
  _mark(path, _format_found(data.at(name), format, name, path))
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

// Up to n records of a CSV or TSV file, each read on its own, so one with
// more or fewer fields than the others is kept, joining lines that end
// inside a quoted field
#let _read_rows(src, delimiter, n) = {
  let rows = ()
  let pending = none
  for line in read(_path(src)).trim("\u{feff}", at: start).split("\n") {
    if n != none and rows.len() >= n { break }
    let record = if pending == none { line } else { pending + "\n" + line }
    if calc.odd(record.matches("\"").len()) {
      pending = record
      continue
    }
    pending = none
    record = record.trim("\r", at: end)
    if record != "" {
      rows.push(csv(bytes(record), delimiter: delimiter).at(0, default: ()))
    }
  }
  rows
}

// A CSV or TSV file from the project as a numbered table, up to rows rows
// after its header, or all of them with none, with short rows filled out
// and a note when it's cut short
#let cktable(src, caption: none, rows: 100, header: true, ..args) = {
  let src = _src("table", src)
  if src in _missing {
    return figure(_mark(src, _placeholder(src)), caption: caption, kind: table, ..args)
  }
  let delimiter = if _extension(src) == "tsv" { "\t" } else { "," }
  let n_head = if header { 1 } else { 0 }
  // One more than it shows, to tell whether it's cut short
  let data = _read_rows(src, delimiter, if rows != none { rows + n_head + 1 })
  let cut = rows != none and data.len() > rows + n_head
  if cut { data = data.slice(0, rows + n_head) }
  let n = calc.max(1, ..data.map(r => r.len()))
  let data = data.map(r => r + ("",) * (n - r.len()))
  let head = if header and data.len() > 0 { data.at(0) } else { none }
  let body = if head == none { data } else { data.slice(1) }
  let shown = table(
    columns: n,
    ..if head != none { (table.header(..head.map(strong)),) },
    ..body.flatten(),
  )
  if cut {
    let first = if rows == 1 { "First row of " } else {
      "First " + str(rows) + " rows of "
    }
    shown = stack(spacing: 0.65em, shown, emph(first + src))
  }
  figure(
    _mark(src, shown),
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
