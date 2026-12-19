import { describe, expect, it } from "vitest";

import { getTableRows, padRows, parseDelimited } from "./tables";

describe("tables", () => {
  it("read CSV and TSV as Python's csv module does", () => {
    expect(getTableRows("a,b\n1,2\n3,4\n", "t.csv")).toEqual([
      ["a", "b"],
      ["1", "2"],
      ["3", "4"],
    ]);
    expect(getTableRows("a\tb\r\n1\t2", "t.tsv")).toEqual([
      ["a", "b"],
      ["1", "2"],
    ]);
    expect(parseDelimited('"x, y","say ""hi""",\n\nz', ",")).toEqual([
      ["x, y", 'say "hi"', ""],
      [],
      ["z"],
    ]);
    expect(parseDelimited('"a\nb",c\n', ",")).toEqual([["a\nb", "c"]]);
    expect(() => getTableRows("a,b", "t.xlsx")).toThrow("CSV or TSV");
    expect(() => getTableRows("", "t.csv")).toThrow("empty");
    expect(padRows([["Case", "Gain", "Note"], ["A", "1.33"], []])).toEqual([
      ["Case", "Gain", "Note"],
      ["A", "1.33", ""],
      ["", "", ""],
    ]);
  });
});
