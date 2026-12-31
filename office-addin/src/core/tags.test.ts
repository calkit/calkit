import { describe, expect, it } from "vitest";

import {
  getBackupName,
  getComponent,
  getShownName,
  getSourceKey,
  getUpdatedSource,
  readBackupName,
  readSources,
  resolveComponent,
  locateInlineValue,
  readInlineValues,
  shiftInlineValues,
  writeInlineValues,
  getFigureTag,
  getMarker,
  getTag,
  getProjectUri,
  getValueTag,
  normPath,
  parseProjectUri,
  readTag,
} from "./tags";

describe("tags", () => {
  it("are URIs naming a kind, a path, and for a value, its key and format", () => {
    expect(getFigureTag("figures/./a.png")).toBe(
      "calkit:figures/a.png?kind=figure",
    );
    expect(getFigureTag("figures/a b.png")).toBe(
      "calkit:figures/a%20b.png?kind=figure",
    );
    expect(getFigureTag("r/t.csv")).toBe("calkit:r/t.csv?kind=table");
    const tag = getValueTag("results/wake.json", "mean_deficit", ".2f");
    expect(tag).toBe(
      "calkit:results/wake.json?kind=value&key=mean_deficit&format=.2f",
    );
    // Encoded as Python's urlencode does, so both write the same link
    expect(getValueTag("r.json", "x", "+.2f")).toBe(
      "calkit:r.json?kind=value&key=x&format=%2B.2f",
    );
    expect(getValueTag("r.json", "x", "{value:.1f} m/s")).toBe(
      "calkit:r.json?kind=value&key=x&format=%7Bvalue%3A.1f%7D+m%2Fs",
    );
    expect(getMarker(tag)).toBe("{{" + tag + "}}");
  });

  it("say what kind they are, and stay in the project", () => {
    const tag =
      "calkit:results/wake.json?kind=value&key=mean_deficit&format=.2f";
    expect(getComponent(tag)).toEqual({
      kind: "value",
      path: "results/wake.json",
      key: "mean_deficit",
      format: ".2f",
      name: null,
      options: [],
      project: null,
      rev: null,
    });
    expect(getTag(getComponent(tag))).toBe(tag);
    expect(getComponent("calkit:./t.TSV?kind=table")).toMatchObject({
      kind: "table",
      path: "t.TSV",
    });
    expect(getComponent("calkit:a/../b.png?kind=figure").path).toBe("b.png");
    expect(getComponent("calkit:figures/a%20b.png?kind=figure").path).toBe(
      "figures/a b.png",
    );
    // Unknown settings are kept, in a fixed order after the known ones
    const reordered = getComponent(
      "calkit:r.json?rows=3&format=.1f&key=x&kind=value",
    );
    expect(reordered.options).toEqual([["rows", "3"]]);
    expect(getTag(reordered)).toBe(
      "calkit:r.json?kind=value&key=x&format=.1f&rows=3",
    );
    // A named component is linked by its name rather than its path, and a
    // named value needs no key
    const names = {
      result: {
        wake: ["results/wake.json", null] as [string, string | null],
        best: ["sweep.json", "runs.best"] as [string, string | null],
      },
      value: { u: ["results/wake.json", "case.u"] as [string, string] },
    };
    const named = getComponent("calkit:?kind=result&name=wake");
    expect(named).toMatchObject({ kind: "result", path: "", name: "wake" });
    expect(resolveComponent(named, names)).toMatchObject({
      path: "results/wake.json",
      key: null,
    });
    expect(getTag(resolveComponent(named, names))).toBe(
      "calkit:?kind=result&name=wake",
    );
    expect(() => resolveComponent(named, {})).toThrow("no result is named");
    // Names are unique within a kind, so a result's isn't values'
    expect(() =>
      resolveComponent(getComponent("calkit:?kind=values&name=wake"), names),
    ).toThrow("no values is named 'wake', but a result is");
    const value = resolveComponent(
      getComponent("calkit:?kind=value&name=u&format=.1f"),
      names,
    );
    expect(value).toMatchObject({ path: "results/wake.json", key: "case.u" });
    expect(getTag(value)).toBe("calkit:?kind=value&name=u&format=.1f");
    // A key picks what's in a named result, which can itself be part of a
    // file, and only the link's part of the key is written back
    for (const [tag, path, key] of [
      [
        "calkit:?kind=result&name=wake&key=case.u&format=.1f",
        "results/wake.json",
        "case.u",
      ],
      ["calkit:?kind=result&name=best", "sweep.json", "runs.best"],
      ["calkit:?kind=result&name=best&key=x", "sweep.json", "runs.best.x"],
    ]) {
      const result = resolveComponent(getComponent(tag), names);
      expect(result).toMatchObject({ path, key });
      expect(getTag(result)).toBe(tag);
    }
    // Values are also linked by their file's path, with a key picking those
    // nested in it
    expect(
      getComponent("calkit:results/wake.json?kind=values&key=case"),
    ).toMatchObject({ kind: "values", path: "results/wake.json", key: "case" });
    // A link names its project, whichever that is
    const here = { hub: "calkit.io", owner: "alice", name: "wake" };
    const absolute = getFigureTag("figures/a.png", here);
    expect(absolute).toBe(
      "calkit://calkit.io/alice/wake/figures/a.png?kind=figure",
    );
    expect(getComponent(absolute)).toMatchObject({
      kind: "figure",
      path: "figures/a.png",
      project: here,
    });
    expect(getTag(getComponent(absolute))).toBe(absolute);
    expect(
      getComponent("calkit://Calkit.IO/alice/wake/figures/a.png?kind=figure")
        .path,
    ).toBe("figures/a.png");
    // One locked to a version says so last, before settings not known here
    const locked = getComponent(absolute + "&x=1&rev=v1");
    expect(locked).toMatchObject({ rev: "v1", options: [["x", "1"]] });
    expect(getTag(locked)).toBe(absolute + "&rev=v1&x=1");
    expect(getSourceKey("calkit:./a.png?name=&kind=figure")).toBe(
      "calkit:a.png?kind=figure",
    );
    expect(getSourceKey("not a link")).toBe("not a link");
    expect(() =>
      resolveComponent(getComponent("calkit:?kind=figure&name=a"), {
        figure: { a: ["../a.png", null] },
      }),
    ).toThrow("outside the project");
    const namedHere = "calkit://calkit.io/alice/wake?kind=result&name=w";
    expect(getTag(getComponent(namedHere))).toBe(namedHere);
    expect(parseProjectUri(getProjectUri(here))).toEqual(here);
    for (const uri of [null, "", "calkit://calkit.io/alice", "calkit:a/w"]) {
      expect(parseProjectUri(uri)).toBeNull();
    }
    for (const bad of [
      "Photo of the tank",
      "calkit:",
      "calkit:figures/a.png",
      "calkit:figures/a.png?kind=plot",
      "calkit:r.json?kind=figure&key=x",
      "calkit:r.json?kind=value",
      "calkit:../secret.csv?kind=table",
      "calkit:a/../../b.png?kind=figure",
      "calkit:/etc/passwd?kind=value&key=x",
      "calkit:C:/x.png?kind=figure",
      "calkit:..?kind=figure",
      "calkit:results/wake.json#mean_deficit:.2f",
      "calkit://calkit.io/alice?kind=figure",
      "calkit://calkit.io/alice/wake/../b.png?kind=figure",
      // Never both a name and a path
      "calkit:r.json?kind=values&name=wake",
      "calkit:a.png?kind=figure&name=a",
      // A named value has its own key
      "calkit:?kind=value&name=u&key=x",
      "calkit:?kind=values",
      "calkit:?kind=figure&key=x",
      "calkit:r.json?kind=values&format=.2f",
      "calkit:?kind=result",
      "calkit:r.json?kind=result&name=wake",
      "calkit:?kind=parameters",
    ]) {
      expect(() => getComponent(bad), bad).toThrow();
    }
    expect(normPath("a/./b/../c")).toBe("a/c");
    expect(normPath("../a/../../b")).toBe("../../b");
  });

  it("record what a shape shows was, as Python does", () => {
    const committed = { sha256: "1", commit: "abc", dirty: false };
    const dirty = { ...committed, dirty: true };
    const later = { ...committed, commit: "def" };
    expect(getUpdatedSource(null, dirty)).toEqual(dirty);
    expect(getUpdatedSource(committed, later)).toBeNull();
    expect(getUpdatedSource(committed, { ...later, dirty: true })).toBeNull();
    expect(getUpdatedSource(dirty, { ...dirty, commit: "def" })).toBeNull();
    expect(getUpdatedSource(dirty, later)).toEqual(later);
    const changed = { ...dirty, sha256: "2" };
    expect(getUpdatedSource(committed, changed)).toEqual(changed);
    const repo = { git_repo_url: "https://github.com/a/b", project_path: "s" };
    expect(getUpdatedSource(committed, { ...later, ...repo })).toEqual({
      ...committed,
      ...repo,
    });
    expect(getUpdatedSource({ ...committed, ...repo }, later)).toBeNull();
    const text = JSON.stringify({ "calkit:a.png?kind=figure": committed });
    expect(readSources(text)).toEqual(JSON.parse(text));
    for (const bad of [null, "", "[]", "{", '{"a":1,"b":{"commit":"c"}}']) {
      expect(readSources(bad)).toEqual({});
    }
  });

  it("are read from the alt text title only", () => {
    expect(readTag(" calkit:a.png?kind=figure ")).toBe(
      "calkit:a.png?kind=figure",
    );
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

  it("are backed up in names nobody chose, as Python does", () => {
    const base = "calkit://calkit.io/alice/wake";
    const cases = [
      [
        "Picture 2",
        `${base}/figures/a%20(1).png?kind=figure`,
        "figures/a (1).png",
      ],
      ["Google Shape;55;p13", "calkit:r.csv?kind=table", "r.csv"],
      ["Content Placeholder 5", `${base}?kind=result&name=fit`, "fit"],
      ["TextBox 3", "calkit:r.json?kind=value&key=n", "r.json, n"],
      [
        "old.png (calkit:old.png?kind=figure)",
        "calkit:r.csv?kind=table",
        "r.csv",
      ],
    ];
    for (const [name, link, label] of cases) {
      const backup = getBackupName(name, link);
      expect(backup).toBe(`${label} (${link})`);
      expect(readBackupName(backup)).toBe(link);
      expect(getShownName(backup)).toBe(label);
      expect(getBackupName(backup, link)).toBe(backup);
    }
    for (const name of ["!!curve", "Power curve", "Picture 2 (final)"]) {
      expect(getBackupName(name, "calkit:r.csv?kind=table")).toBe(name);
      expect(readBackupName(name)).toBeNull();
      expect(getShownName(name)).toBe(name);
    }
    expect(getBackupName("Picture 2", "calkit:r.csv?kind=nope")).toBe(
      "Picture 2",
    );
  });
});
