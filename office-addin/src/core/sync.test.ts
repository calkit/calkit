import { describe, expect, it } from "vitest";

import type { LinkedShape, PresentationHost } from "./host";
import { getSources, insertComponent, ProjectFiles, updateAll } from "./sync";
import { getComponent } from "./tags";

describe("getSources", () => {
  it("records files' hashes, keeping a record that already has them", () => {
    const written = getSources(null, { "b.json": "2", "a.png": "1" });
    expect(written).toBe(
      '{"commit":null,"dirty":null,"files":{"a.png":"1","b.json":"2"}}',
    );
    // As the CLI writes it, with the commit the add-in can't know
    const recorded = JSON.stringify({
      commit: "abc",
      dirty: false,
      files: { "a.png": "1", "b.json": "2" },
    });
    expect(getSources(recorded, { "b.json": "2", "a.png": "1" })).toBeNull();
    expect(getSources(recorded, { "a.png": "1", "b.json": "3" })).toBe(
      '{"commit":null,"dirty":null,"files":{"a.png":"1","b.json":"3"}}',
    );
    expect(getSources("not json", { "a.png": "1" })).toContain('"a.png"');
    // The repo is added without losing the commit, and kept when the source
    // can't say what it is
    const files = { "a.png": "1", "b.json": "2" };
    const repo = { git_repo_url: "https://github.com/a/w", path: "sub" };
    const withRepo = getSources(recorded, files, repo);
    expect(withRepo).toBe(
      JSON.stringify({ ...repo, commit: "abc", dirty: false, files }),
    );
    expect(getSources(withRepo, files, repo)).toBeNull();
    expect(getSources(withRepo, files)).toBeNull();
    expect(getSources(withRepo, { "a.png": "3" })).toBe(
      JSON.stringify({
        ...repo,
        commit: null,
        dirty: null,
        files: { "a.png": "3" },
      }),
    );
  });
});

describe("results", () => {
  const files = new ProjectFiles(async (path) => {
    const contents: Record<string, string> = {
      "calkit.yaml": "results: [{path: fit.json, name: fit}]",
      "fit.json": '{"slope": 2.034, "n": 3}',
    };
    return new TextEncoder().encode(contents[path]);
  });
  const one = "calkit:?kind=result&name=fit&key=slope&format=.2f";
  const all = "calkit:?kind=result&name=fit";

  it("shows one value as text, and a set in a table", async () => {
    const shown: unknown[] = [];
    const getShape = (tag: string, isTable: boolean): LinkedShape => ({
      id: tag,
      slideId: "1",
      slideNumber: 1,
      name: isTable ? "Table" : "Box",
      tag,
      component: getComponent(tag),
      isTable,
    });
    let linked = [getShape(one, false), getShape(all, true)];
    const host = {
      findLinkedShapes: async () => ({ linked, bad: [] }),
      updateValue: async (_: LinkedShape, text: string) => shown.push(text) > 0,
      updateTable: async (_: LinkedShape, rows: string[][]) =>
        shown.push(rows) > 0,
      insertValue: async (tag: string, text: string) => {
        shown.push([tag, text]);
      },
      insertTable: async (tag: string, rows: string[][]) => {
        shown.push([tag, rows]);
      },
      getSources: async () => null,
      setSources: async () => {},
    } as unknown as PresentationHost;
    const rows = [
      ["slope", "2.034"],
      ["n", "3"],
    ];
    const report = await updateAll(host, files, [], async () => {
      throw new Error("offline");
    });
    expect(report).toEqual({ nLinked: 2, nUpdated: 2, errors: [] });
    expect(shown.splice(0)).toEqual(["2.03", rows]);
    // One in the wrong kind of shape says so
    linked = [getShape(one, true), getShape(all, false)];
    expect((await updateAll(host, files, [])).errors).toEqual([
      "slide 1's 'Table': a format is only for a single value",
      expect.stringContaining("fit.json is a set of values"),
    ]);
    // What it is decides the shape it's inserted as
    for (const tag of [one, all]) {
      await insertComponent(host, files, getComponent(tag));
    }
    expect(shown).toEqual([
      [one, "2.03"],
      [all, rows],
    ]);
  });
});
