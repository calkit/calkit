/**
 * Values from a project's results files, looked up and formatted as
 * `calkit.presentations.get_value_text` does in Python, so a value reads
 * the same whether the add-in or the pipeline put it in a slide.
 */
import { load as loadYaml } from "js-yaml";
import { parse as parseToml } from "smol-toml";

import { getExtension } from "./tags";

/** Raised for a key a results file doesn't have, like Python's KeyError. */
export class MissingKeyError extends Error {
  constructor(key: string) {
    super(`No ${key}`);
    this.name = "MissingKeyError";
  }
}

/** Parse a results file's text by its extension: JSON, YAML, or TOML. */
export function parseResults(text: string, path: string): unknown {
  const ext = getExtension(path);
  if (ext === ".yaml" || ext === ".yml") {
    return loadYaml(text);
  }
  if (ext === ".json") {
    return JSON.parse(text);
  }
  if (ext === ".toml") {
    return parseToml(text);
  }
  throw new Error(
    `Cannot read a value from ${path}: only JSON, YAML, and TOML results ` +
      "files are supported",
  );
}

/**
 * Look up a key, split on dots, with integer parts indexing into lists,
 * where at each level the longest run of parts naming a key wins, so keys
 * containing dots work, as `calkit.questions.resolve_key` does.
 */
export function resolveKey(data: unknown, key: string): unknown {
  const walk = (node: unknown, parts: string[]): unknown => {
    if (!parts.length) {
      return node;
    }
    if (node !== null && typeof node === "object" && !Array.isArray(node)) {
      const obj = node as Record<string, unknown>;
      for (let end = parts.length; end > 0; end--) {
        const name = parts.slice(0, end).join(".");
        if (Object.prototype.hasOwnProperty.call(obj, name)) {
          try {
            return walk(obj[name], parts.slice(end));
          } catch (e) {
            if (e instanceof MissingKeyError) {
              continue;
            }
            throw e;
          }
        }
      }
      throw new MissingKeyError(key);
    }
    if (Array.isArray(node) && /^-?\d+$/.test(parts[0])) {
      let index = Number(parts[0]);
      if (index < 0) {
        index += node.length;
      }
      if (index < 0 || index >= node.length) {
        throw new MissingKeyError(key);
      }
      return walk(node[index], parts.slice(1));
    }
    throw new MissingKeyError(key);
  };
  return walk(data, key.split("."));
}

/** A value as Python's `str` would write it, for one with no format. */
export function pyStr(value: unknown): string {
  if (value === null || value === undefined) {
    return "None";
  }
  if (value === true) {
    return "True";
  }
  if (value === false) {
    return "False";
  }
  if (typeof value === "bigint") {
    return value.toString();
  }
  if (typeof value === "number") {
    return Number.isInteger(value) && !Object.is(value, -0)
      ? String(value)
      : pyFloatRepr(value);
  }
  if (typeof value === "string") {
    return value;
  }
  if (Array.isArray(value)) {
    return `[${value.map(pyRepr).join(", ")}]`;
  }
  if (value instanceof Date) {
    return value.toISOString();
  }
  if (typeof value === "object") {
    return `{${Object.entries(value as Record<string, unknown>)
      .map(([k, v]) => `${pyRepr(k)}: ${pyRepr(v)}`)
      .join(", ")}}`;
  }
  return String(value);
}

function pyRepr(value: unknown): string {
  if (typeof value === "string") {
    return value.includes("'") && !value.includes('"')
      ? `"${value}"`
      : `'${value.replace(/\\/g, "\\\\").replace(/'/g, "\\'")}'`;
  }
  return pyStr(value);
}

/** Python's `repr` of a float: the shortest digits, exponent past 1e16. */
export function pyFloatRepr(x: number): string {
  if (Number.isNaN(x)) {
    return "nan";
  }
  if (!Number.isFinite(x)) {
    return x > 0 ? "inf" : "-inf";
  }
  if (x === 0) {
    return Object.is(x, -0) ? "-0.0" : "0.0";
  }
  const [mantissa, expText] = x.toExponential().split("e");
  const exp = Number(expText);
  if (exp < -4 || exp >= 16) {
    const sign = exp < 0 ? "-" : "+";
    return `${mantissa}e${sign}${String(Math.abs(exp)).padStart(2, "0")}`;
  }
  const sign = mantissa.startsWith("-") ? "-" : "";
  const digits = mantissa.replace("-", "").replace(".", "");
  const point = exp + 1;
  let text: string;
  if (point <= 0) {
    text = "0." + "0".repeat(-point) + digits;
  } else if (point >= digits.length) {
    text = digits + "0".repeat(point - digits.length) + ".0";
  } else {
    text = digits.slice(0, point) + "." + digits.slice(point);
  }
  return sign + text;
}

/**
 * A number's exact decimal digits, without leading zeros, and how many come
 * before the decimal point, e.g., 12.5 is `{digits: "125", point: 2}` and
 * 0.05 is `{digits: "5", point: -1}`.
 */
interface Decimal {
  digits: string;
  point: number;
}

function getExactDecimal(x: number): Decimal {
  const abs = Math.abs(x);
  if (abs === 0) {
    return { digits: "", point: 1 };
  }
  // A double's exact expansion, which toFixed writes out for one below 1e21
  const text =
    abs >= 1e21 ? BigInt(abs).toString() : abs.toFixed(100).replace(/0+$/, "");
  const [whole, frac = ""] = text.split(".");
  let digits = whole + frac;
  let point = whole.length;
  const lead = digits.match(/^0*/)?.[0].length ?? 0;
  digits = digits.slice(lead);
  point -= lead;
  return { digits, point };
}

/** Round to `keep` leading digits, half to even, as Python does. */
function roundDecimal(d: Decimal, keep: number): Decimal {
  if (keep >= d.digits.length) {
    return d;
  }
  if (keep < 0) {
    return { digits: "", point: d.point };
  }
  const kept = d.digits.slice(0, keep);
  const next = d.digits[keep];
  const rest = d.digits.slice(keep + 1);
  const last = kept.length ? Number(kept[kept.length - 1]) : 0;
  const up =
    next > "5" || (next === "5" && (/[1-9]/.test(rest) || last % 2 === 1));
  if (!up) {
    return { digits: kept.replace(/0+$/, ""), point: d.point };
  }
  // Carry, which can add a digit in front, e.g., 9.99 to 10.0
  const chars = kept.split("");
  let i = chars.length - 1;
  while (i >= 0 && chars[i] === "9") {
    chars[i] = "0";
    i--;
  }
  if (i < 0) {
    return {
      digits: ("1" + chars.join("")).replace(/0+$/, ""),
      point: d.point + 1,
    };
  }
  chars[i] = String(Number(chars[i]) + 1);
  return { digits: chars.join("").replace(/0+$/, ""), point: d.point };
}

/** Digits with `places` after the point, e.g., for 'f'. */
function toFixedDigits(x: number, places: number): string {
  const d = roundDecimal(getExactDecimal(x), getExactDecimal(x).point + places);
  const digits = d.digits;
  const point = d.digits ? d.point : 1;
  let whole: string;
  let frac: string;
  if (point <= 0) {
    whole = "0";
    frac = "0".repeat(-point) + digits;
  } else {
    whole = (digits.slice(0, point) + "0".repeat(point)).slice(0, point);
    frac = digits.slice(point);
  }
  whole = whole.replace(/^0+(?=\d)/, "");
  frac = (frac + "0".repeat(places)).slice(0, places);
  return places > 0 ? `${whole}.${frac}` : whole;
}

/** Digits in scientific notation with `places` after the point. */
function toExponentDigits(
  x: number,
  places: number,
): { mantissa: string; exp: number } {
  let d = getExactDecimal(x);
  if (!d.digits) {
    const zeros = places > 0 ? "." + "0".repeat(places) : "";
    return { mantissa: "0" + zeros, exp: 0 };
  }
  d = roundDecimal(d, places + 1);
  const digits = (d.digits + "0".repeat(places + 1)).slice(0, places + 1);
  return {
    mantissa: places > 0 ? `${digits[0]}.${digits.slice(1)}` : digits[0],
    exp: d.point - 1,
  };
}

function writeExponent(exp: number, upper: boolean): string {
  const sign = exp < 0 ? "-" : "+";
  return `${upper ? "E" : "e"}${sign}${String(Math.abs(exp)).padStart(2, "0")}`;
}

/** Python's general format, 'g', at a precision. */
function toGeneral(
  x: number,
  precision: number,
  alternate: boolean,
  upper: boolean,
): string {
  const p = precision === 0 ? 1 : precision;
  if (x === 0) {
    return alternate ? "0." + "0".repeat(p - 1) : "0";
  }
  const rounded = roundDecimal(getExactDecimal(x), p);
  const exp = rounded.point - 1;
  let text: string;
  if (exp >= -4 && exp < p) {
    text = toFixedDigits(Math.abs(x), p - 1 - exp);
  } else {
    const { mantissa } = toExponentDigits(Math.abs(x), p - 1);
    text = mantissa;
  }
  if (!alternate && text.includes(".")) {
    text = text.replace(/0+$/, "").replace(/\.$/, "");
  }
  if (!(exp >= -4 && exp < p)) {
    text += writeExponent(exp, upper);
  }
  return text;
}

function group(whole: string, separator: string): string {
  return whole.replace(/\B(?=(\d{3})+(?!\d))/g, separator);
}

// Significant figures written in full, e.g., .2r, and scientific notation
// written as math, e.g., .2m, which takes what 'e' does but padding
const FIGURES_SPEC_RE = /^(.*?)(?:\.(\d+))?r$/su;
const MATH_SPEC_RE = /^[-+ ]?z?#?[,_]?(?:\.\d+)?m$/u;
const SUPERSCRIPTS: Record<string, string> = {
  "0": "⁰",
  "1": "¹",
  "2": "²",
  "3": "³",
  "4": "⁴",
  "5": "⁵",
  "6": "⁶",
  "7": "⁷",
  "8": "⁸",
  "9": "⁹",
  "-": "⁻",
};

/** A number's digits as Python's repr writes them, which 'r' rounds. */
function getReprDecimal(abs: number): Decimal {
  const [mantissa, exp] = abs.toExponential().split("e");
  return {
    digits: mantissa.replace(".", "").replace(/0+$/, ""),
    point: Number(exp) + 1,
  };
}

/**
 * Format with 'r', rounding half up to significant figures, as calkit.sty
 * does, and keeping the zeros that are significant, e.g., 1 as '1.0' with
 * '.2r'.
 */
function formatFigures(value: number, head: string, figures: number): string {
  if (!Number.isFinite(value)) {
    return formatNumber(value, head + "f");
  }
  const m = SPEC_RE.exec(head + ".0f");
  if (m === null) {
    throw new Error(`Invalid format specifier '${head}r'`);
  }
  const keep = Math.max(figures, 1);
  const abs = Math.abs(value);
  let body = "0";
  if (abs !== 0) {
    const d = getReprDecimal(abs);
    let digits = d.digits.slice(0, keep);
    let point = d.point;
    if (d.digits.length > keep && d.digits[keep] >= "5") {
      const chars = digits.split("");
      let i = chars.length - 1;
      while (i >= 0 && chars[i] === "9") {
        chars[i] = "0";
        i--;
      }
      if (i < 0) {
        // Rounding up to a power of 10, e.g., 9.96 to 10, drops a figure
        chars.unshift("1");
        chars.pop();
        point++;
      } else {
        chars[i] = String(Number(chars[i]) + 1);
      }
      digits = chars.join("");
    }
    digits = digits.padEnd(keep, "0");
    if (point >= keep) {
      body = digits + "0".repeat(point - keep);
    } else if (point > 0) {
      body = `${digits.slice(0, point)}.${digits.slice(point)}`;
    } else {
      body = `0.${"0".repeat(-point)}${digits}`;
    }
  }
  if (m[5] && !body.includes(".")) {
    body += ".";
  }
  return layout(m, body, value < 0 || Object.is(value, -0));
}

/** Format with 'm', scientific notation written as math, in Unicode. */
function formatMath(value: number, spec: string): string {
  if (!MATH_SPEC_RE.test(spec)) {
    throw new Error(
      `Can't pad math, as format '${spec}' would; 'm' takes a sign, a ',' ` +
        "or '_' separator, and a precision",
    );
  }
  const text = formatNumber(value, spec.slice(0, -1) + "e");
  const match = /^([-+ ]?)(\d+(?:\.\d*)?)e([-+]\d+)$/u.exec(text);
  // One that isn't finite is as 'e' writes it
  if (match === null) {
    return text;
  }
  const [, sign, mantissa, exp] = match;
  const exponent = String(Number(exp))
    .split("")
    .map((c) => SUPERSCRIPTS[c])
    .join("");
  // A space for a sign stays in front, and a minus is a minus sign
  const lead = sign === " " ? " " : sign === "-" ? "\u2212" : sign;
  return `${lead}${mantissa} × 10${exponent}`;
}

const SPEC_RE =
  /^(?:(.)?([<>=^]))?([-+ ])?(z)?(#)?(0)?(\d+)?([,_])?(?:\.(\d+))?([bcdeEfFgGnosxX%])?$/su;

/**
 * Format a number with a Python format spec, as `format(value, spec)`
 * does, for the fill, alignment, sign, grouping, width, precision, and the
 * 'd', 'n', 'e', 'E', 'f', 'F', 'g', 'G', and '%' types, and Calkit's 'r'
 * and 'm', as `calkit.results.format_with_spec` writes them for slides.
 *
 * JSON can't tell 1 from 1.0, so a whole number counts as an int for 'd'
 * and for no type, where Python would format a float 1.0 as '1.0'.
 */
export function formatNumber(value: number, spec: string): string {
  if (spec.endsWith("m")) {
    return formatMath(value, spec);
  }
  const figures = FIGURES_SPEC_RE.exec(spec);
  if (figures !== null) {
    return formatFigures(value, figures[1], Number(figures[2] ?? 6));
  }
  const m = SPEC_RE.exec(spec);
  if (m === null) {
    throw new Error(`Invalid format specifier '${spec}'`);
  }
  const alt = m[5];
  const precisionText = m[9];
  let type = m[10] ?? "";
  const precision = precisionText === undefined ? null : Number(precisionText);
  const isInt = Number.isInteger(value);
  if (["b", "c", "o", "x", "X", "s"].includes(type)) {
    throw new Error(`Format type '${type}' isn't supported`);
  }
  if (type === "n") {
    type = isInt ? "d" : "g";
  }
  if (type === "d" && !isInt) {
    throw new Error(`Unknown format code 'd' for a non-integer, ${value}`);
  }
  const negative = value < 0 || Object.is(value, -0);
  if (type === "d" && !Number.isFinite(value)) {
    throw new Error(`Unknown format code 'd' for ${value}`);
  }
  const abs = Math.abs(value);
  let body: string;
  let suffix = "";
  if (!Number.isFinite(abs)) {
    body = Number.isNaN(abs) ? "nan" : "inf";
    if (["F", "E", "G"].includes(type)) {
      body = body.toUpperCase();
    }
    suffix = type === "%" ? "%" : "";
  } else if (type === "d" || (type === "" && isInt && precision === null)) {
    body = BigInt(abs).toString();
  } else if (type === "f" || type === "F") {
    body = toFixedDigits(abs, precision ?? 6);
    if (alt && !body.includes(".")) {
      body += ".";
    }
    if (type === "F") {
      body = body.toUpperCase();
    }
  } else if (type === "%") {
    body = toFixedDigits(abs * 100, precision ?? 6);
    suffix = "%";
  } else if (type === "e" || type === "E") {
    const { mantissa, exp } = toExponentDigits(abs, precision ?? 6);
    body =
      (alt && !mantissa.includes(".") ? mantissa + "." : mantissa) +
      writeExponent(exp, type === "E");
  } else if (type === "g" || type === "G") {
    body = toGeneral(abs, precision ?? 6, Boolean(alt), type === "G");
  } else {
    // No type: repr, or 'g' at the precision but always with a point
    if (precision === null) {
      body = pyFloatRepr(abs);
    } else {
      // Like 'g', but fixed only while ".0" still fits in the precision
      const p = precision === 0 ? 1 : precision;
      const exp =
        abs === 0 ? 0 : roundDecimal(getExactDecimal(abs), p).point - 1;
      if (exp >= -4 && exp < p - 1) {
        body = toGeneral(abs, p, Boolean(alt), false);
        if (!body.includes(".")) {
          body += ".0";
        }
      } else {
        const { mantissa } = toExponentDigits(abs, p - 1);
        body =
          (alt ? mantissa : mantissa.replace(/\.?0+$/, "")) +
          writeExponent(exp, false);
      }
    }
  }
  return layout(m, body + suffix, negative);
}

/** Digits laid out as a format spec says: grouped, signed, and padded. */
function layout(m: RegExpExecArray, body: string, negative: boolean): string {
  const [, fillChar, alignChar, signChar, , , zero, widthText, sep] = m;
  const fill = zero && !alignChar ? "0" : fillChar ?? " ";
  const align = zero && !alignChar ? "=" : alignChar || ">";
  const width = widthText ? Number(widthText) : 0;
  if (sep) {
    const [whole, rest] = body.split(".");
    if (/^\d+$/.test(whole)) {
      body = group(whole, sep) + (rest !== undefined ? "." + rest : "");
    }
  }
  const sign = negative
    ? "-"
    : signChar === "+"
    ? "+"
    : signChar === " "
    ? " "
    : "";
  const length = sign.length + body.length;
  if (length >= width) {
    return sign + body;
  }
  const pad = fill.repeat(width - length);
  if (align === "<") {
    return sign + body + pad;
  }
  if (align === "^") {
    const left = Math.floor((width - length) / 2);
    return fill.repeat(left) + sign + body + fill.repeat(width - length - left);
  }
  if (align === "=") {
    return sign + pad + body;
  }
  return pad + sign + body;
}

/**
 * A value as text, formatted with a Python format spec if it's a number,
 * or a template, e.g., `{value:.1f} m/s`, and otherwise as Python's `str`
 * would write it.
 */
export function formatValue(value: unknown, format: string | null): string {
  if (format && format.includes("{")) {
    return format.replace(
      /\{(?:value)?(?::([^{}]*))?\}/g,
      (_, spec: string | undefined) => formatValue(value, spec || null),
    );
  }
  if (format && typeof value === "number") {
    return formatNumber(value, format);
  }
  if (format && typeof value === "bigint") {
    return formatNumber(Number(value), format);
  }
  return pyStr(value);
}

export function isMapping(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

/** A value as text, with a list's items separated by commas. */
export function getText(value: unknown, format: string | null): string {
  if (Array.isArray(value)) {
    return value.map((v) => getText(v, format)).join(", ");
  }
  return formatValue(value, format);
}

/**
 * A value from a results file's text, or the only one in it without a key,
 * as it shows in a slide.
 */
export function getValueText(
  text: string,
  path: string,
  key: string | null,
  format: string | null,
): string {
  const data = parseResults(text, path);
  const value = key === null ? data : resolveKey(data, key);
  if (isMapping(value)) {
    const where = key === null ? path : `${key} in ${path}`;
    throw new Error(
      `${where} is a set of values; link one of them by its key, or all of ` +
        "them in a table",
    );
  }
  return getText(value, format);
}

/**
 * A mapping's keys beside their values, with a nested one's keys joined to
 * its own with dots.
 */
export function getRows(
  values: Record<string, unknown>,
  prefix = "",
): string[][] {
  const rows: string[][] = [];
  for (const [k, v] of Object.entries(values)) {
    if (isMapping(v)) {
      rows.push(...getRows(v, `${prefix}${k}.`));
    } else {
      rows.push([`${prefix}${k}`, getText(v, null)]);
    }
  }
  return rows;
}

/**
 * Values' keys beside their values, from a file of them, e.g., results, or
 * from the values nested at `key` in it.
 */
export function getValuesRows(
  text: string,
  path: string,
  key: string | null,
): string[][] {
  const data = parseResults(text, path);
  const value = key === null ? data : resolveKey(data, key);
  if (!isMapping(value)) {
    const where = key === null ? path : `${key} in ${path}`;
    throw new Error(
      `${where} is a single value; link it in a text box instead of a table`,
    );
  }
  const rows = getRows(value);
  if (!rows.length) {
    throw new Error(`${key ?? path} has no values`);
  }
  return rows;
}
