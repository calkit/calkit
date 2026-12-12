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
  getValueTag,
  normPath,
  readTag,
} from "./tags";

describe("tags", () => {
  it("are URIs naming a path, and for a value, its key and format", () => {
    expect(getFigureTag("figures/./a.png")).toBe("calkit:figures/a.png");
    expect(getFigureTag("figures/a b.png")).toBe("calkit:figures/a%20b.png");
    const tag = getValueTag("results/wake.json", "mean_deficit", ".2f");
    expect(tag).toBe("calkit:results/wake.json?key=mean_deficit&format=.2f");
    // Encoded as Python's urlencode does, so both write the same link
    expect(getValueTag("r.json", "x", "+.2f")).toBe(
      "calkit:r.json?key=x&format=%2B.2f",
    );
    expect(getValueTag("r.json", "x", "{value:.1f} m/s")).toBe(
      "calkit:r.json?key=x&format=%7Bvalue%3A.1f%7D+m%2Fs",
    );
    expect(getMarker(tag)).toBe("{{" + tag + "}}");
  });

  it("say what kind they are, and stay in the project", () => {
    const tag = "calkit:results/wake.json?key=mean_deficit&format=.2f";
    expect(getComponent(tag)).toEqual({
      kind: "value",
      path: "results/wake.json",
      key: "mean_deficit",
      format: ".2f",
      name: null,
      options: [],
    });
    expect(getTag(getComponent(tag))).toBe(tag);
    expect(getComponent("calkit:./t.TSV")).toMatchObject({
      kind: "table",
      path: "t.TSV",
    });
    expect(getComponent("calkit:figures/a.png").kind).toBe("figure");
    expect(getComponent("calkit:a/../b.png").path).toBe("b.png");
    expect(getComponent("calkit:figures/a%20b.png").path).toBe(
      "figures/a b.png",
    );
    // Unknown settings are kept, in a fixed order after the known ones
    const reordered = getComponent("calkit:r.json?rows=3&format=.1f&key=x");
    expect(reordered.options).toEqual([["rows", "3"]]);
    expect(getTag(reordered)).toBe("calkit:r.json?key=x&format=.1f&rows=3");
    // A declared result is named instead of a path
    const named = getComponent("calkit:?name=wake&key=n");
    expect(named).toMatchObject({ kind: "value", path: "", name: "wake" });
    expect(getTag(named)).toBe("calkit:?name=wake&key=n");
    for (const bad of [
      "Photo of the tank",
      "calkit:",
      "calkit:../secret.csv",
      "calkit:a/../../b.png",
      "calkit:/etc/passwd?key=x",
      "calkit:C:/x.png",
      "calkit:..",
      "calkit:results/wake.json#mean_deficit:.2f",
      "calkit://calkit/other/r.json?key=x",
      "calkit:?name=wake",
      "calkit:r.json?name=wake&key=x",
    ]) {
      expect(() => getComponent(bad), bad).toThrow();
    }
    expect(normPath("a/./b/../c")).toBe("a/c");
    expect(normPath("../a/../../b")).toBe("../../b");
  });

  it("are read from the alt text title only", () => {
    expect(readTag(" calkit:a.png ")).toBe("calkit:a.png");
    expect(readTag("A plot")).toBeNull();
    expect(readTag(null)).toBeNull();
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
