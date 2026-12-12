import { describe, expect, it } from "vitest";

import {
  getComponent,
  locateInlineValue,
  readInlineValues,
  shiftInlineValues,
  writeInlineValues,
  getFigureTag,
  getMarker,
  getTag,
  getTagParts,
  getValueTag,
  normPath,
  readTag,
  setTagInDescription,
} from "./tags";

describe("tags", () => {
  it("name a path, and for a value, its key and format", () => {
    expect(getFigureTag("figures/./a.png")).toBe("calkit:figures/a.png");
    const tag = getValueTag("results/wake.json", "mean_deficit", ".2f");
    expect(tag).toBe("calkit:results/wake.json#mean_deficit:.2f");
    expect(getTagParts(tag)).toEqual([
      "results/wake.json",
      "mean_deficit",
      ".2f",
    ]);
    expect(getTagParts("calkit:results/wake.json#a.b")).toEqual([
      "results/wake.json",
      "a.b",
      null,
    ]);
    expect(getTagParts("calkit:t.csv")).toEqual(["t.csv", null, null]);
    expect(() => getTagParts("Photo of the tank")).toThrow();
    expect(getMarker(tag)).toBe(
      "{{calkit:results/wake.json#mean_deficit:.2f}}",
    );
  });

  it("say what kind they are, and stay in the project", () => {
    const tag = "calkit:results/wake.json#mean_deficit:.2f";
    expect(getComponent(tag)).toEqual({
      kind: "value",
      path: "results/wake.json",
      key: "mean_deficit",
      format: ".2f",
    });
    expect(getTag(getComponent(tag))).toBe(tag);
    expect(getComponent("calkit:./t.TSV")).toEqual({
      kind: "table",
      path: "t.TSV",
      key: null,
      format: null,
    });
    expect(getComponent("calkit:figures/a.png").kind).toBe("figure");
    expect(getComponent("calkit:a/../b.png").path).toBe("b.png");
    for (const bad of [
      "calkit:",
      "calkit:../secret.csv",
      "calkit:a/../../b.png",
      "calkit:/etc/passwd#x",
      "calkit:C:/x.png",
      "calkit:..",
    ]) {
      expect(() => getComponent(bad), bad).toThrow();
    }
    expect(normPath("a/./b/../c")).toBe("a/c");
    expect(normPath("../a/../../b")).toBe("../../b");
  });

  it("are read from alt text and written in the description", () => {
    expect(readTag("calkit:a.png", "calkit:b.png")).toBe("calkit:b.png");
    expect(readTag("calkit:a.png", "A plot")).toBe("calkit:a.png");
    expect(readTag("Title", " calkit:b.png\nA plot")).toBe("calkit:b.png");
    expect(readTag("", "A plot\ncalkit:b.png")).toBeNull();
    expect(readTag(null, null)).toBeNull();
    expect(setTagInDescription("", "calkit:a.png")).toBe("calkit:a.png");
    expect(setTagInDescription("A plot", "calkit:a.png")).toBe(
      "calkit:a.png\nA plot",
    );
    expect(setTagInDescription("calkit:old.png\nA plot", "calkit:a.png")).toBe(
      "calkit:a.png\nA plot",
    );
  });

  it("record values in sentences, found where they were", () => {
    const tag = getValueTag("a.json", "k");
    const value = { tag, text: "0.45", start: 9 };
    expect(readInlineValues(writeInlineValues([value]))).toEqual([value]);
    expect(readInlineValues('[{"tag": "x", "text": "1", "start": 0}]')).toEqual(
      [],
    );
    expect(readInlineValues("not json")).toEqual([]);
    expect(readInlineValues(null)).toEqual([]);
    expect(locateInlineValue("0.45 and 0.45", value)).toBe(9);
    expect(locateInlineValue("xx 0.45 and", value)).toBe(3);
    expect(locateInlineValue("0.46", value)).toBe(-1);
    expect(
      shiftInlineValues([value, { ...value, start: 2 }], 5, 3).map(
        (v) => v.start,
      ),
    ).toEqual([12, 2]);
  });
});
