import { describe, expect, it } from "vitest";

import cases from "./format-cases.json";
import {
  formatNumber,
  formatValue,
  getValuesRows,
  getValueText,
  MissingKeyError,
  parseResults,
  pyFloatRepr,
  resolveKey,
} from "./values";

describe("formatValue", () => {
  it("fills a template as Calkit does", () => {
    expect(formatValue(0.4537, "{value:.1f} m/s")).toBe("0.5 m/s");
    expect(formatValue(1234.5, "~{value:,.0f} MWh")).toBe("~1,234 MWh");
    expect(formatValue(0.12345, "{:.2r}%")).toBe("0.12%");
    expect(formatValue(3, "{value}")).toBe("3");
    expect(formatValue(0.000123, "{value:.1m} s")).toBe("1.2 × 10⁻⁴ s");
    expect(formatValue("A", "{value} case")).toBe("A case");
  });
});

describe("formatNumber", () => {
  it("formats as Python's format() does", () => {
    const failures: string[] = [];
    for (const [value, spec, expected] of cases as Array<
      [number, string, string | null]
    >) {
      // Python refuses a precision for an int with no type, which JSON
      // can't tell from a float, so the add-in formats it as one
      if (
        expected === null &&
        Number.isInteger(value) &&
        /^\.\d+$/.test(spec)
      ) {
        continue;
      }
      let got: string | null;
      try {
        got = formatNumber(value, spec);
      } catch {
        got = null;
      }
      if (got !== expected) {
        failures.push(`format(${value}, '${spec}'): ${got} != ${expected}`);
      }
    }
    expect(failures).toEqual([]);
  });

  it("writes floats as Python's repr does", () => {
    expect(
      [0.1, 1e-5, 1.5, 1e16, 1.5e300, -0.5, 123456.789, 1e-4].map(pyFloatRepr),
    ).toEqual([
      "0.1",
      "1e-05",
      "1.5",
      "1e+16",
      "1.5e+300",
      "-0.5",
      "123456.789",
      "0.0001",
    ]);
  });

  it("formats only numbers, and others as Python's str", () => {
    expect(formatValue(0.12345, ".2f")).toBe("0.12");
    expect(formatValue("A", ".2f")).toBe("A");
    expect(formatValue(true, ".2f")).toBe("True");
    expect(formatValue(null, null)).toBe("None");
    expect(formatValue(3, null)).toBe("3");
    expect(formatValue([1, "a"], null)).toBe("[1, 'a']");
    expect(() => formatNumber(1.5, "q")).toThrow();
  });
});

describe("resolveKey", () => {
  const data = {
    mean_deficit: 0.12345,
    case: { name: "A", n: 3 },
    "a.b": { c: 1 },
    a: { b: { d: 2 } },
    sweep: { "back_off_1.50_k": { failed: 4 } },
    list: [10, 20, { x: 30 }],
  };

  it("walks dots, the longest key first, and list indexes", () => {
    expect(resolveKey(data, "case.name")).toBe("A");
    expect(resolveKey(data, "a.b.c")).toBe(1);
    // The longest key fails further down, so the shorter one is tried
    expect(resolveKey(data, "a.b.d")).toBe(2);
    expect(resolveKey(data, "sweep.back_off_1.50_k.failed")).toBe(4);
    expect(resolveKey(data, "list.1")).toBe(20);
    expect(resolveKey(data, "list.-1.x")).toBe(30);
    for (const key of ["missing", "list.3", "case.name.x", "list.x"]) {
      expect(() => resolveKey(data, key)).toThrow(MissingKeyError);
    }
  });

  it("reads JSON, YAML, and TOML", () => {
    const json = JSON.stringify({
      mean_deficit: 0.12345,
      case: { name: "A", n: 3 },
    });
    expect(getValueText(json, "results/wake.json", "mean_deficit", ".2f")).toBe(
      "0.12",
    );
    expect(getValueText(json, "results/wake.json", "case.name", ".2f")).toBe(
      "A",
    );
    expect(getValueText(json, "results/wake.json", "case.n", null)).toBe("3");
    expect(getValueText("a:\n  b: 1.5\n", "r.yaml", "a.b", ".1f")).toBe("1.5");
    expect(getValueText("[a]\nb = 2.25\n", "r.toml", "a.b", ".1f")).toBe("2.2");
    expect(() => parseResults("x", "r.csv")).toThrow(
      "only JSON, YAML, and TOML",
    );
    // One that's all its file has needs no key
    expect(getValueText("0.123", "r.json", null, ".2f")).toBe("0.12");
    // A list's items are separated by commas, and a set isn't a value
    expect(getValueText('{"a": [1, 2.5]}', "r.json", "a", null)).toBe("1, 2.5");
    expect(() => getValueText(json, "results/wake.json", "case", null)).toThrow(
      "is a set of values",
    );
  });
});

describe("getValuesRows", () => {
  const json = JSON.stringify({
    mean_deficit: 0.12345,
    case: { name: "A", n: 3 },
  });

  it("shows each key beside its value, a nested one's joined to its own", () => {
    expect(getValuesRows(json, "results/wake.json", null)).toEqual([
      ["mean_deficit", "0.12345"],
      ["case.name", "A"],
      ["case.n", "3"],
    ]);
    expect(getValuesRows(json, "results/wake.json", "case")).toEqual([
      ["name", "A"],
      ["n", "3"],
    ]);
    expect(() => getValuesRows(json, "results/wake.json", "case.n")).toThrow(
      "is a single value",
    );
    expect(() => getValuesRows("{}", "r.json", null)).toThrow("has no values");
  });
});
