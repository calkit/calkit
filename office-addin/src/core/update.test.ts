import { describe, expect, it } from "vitest";

import type { LinkedShape, PresentationHost } from "./host";
import { HubClient, type Provenance } from "./hub";
import { LocalLink } from "./local";
import { getHash, openProject, type ProjectSource } from "./source";
import {
  findStale,
  groupByProject,
  hasNewer,
  insertComponent,
  insertInlineValue,
  ProjectFiles,
  updateGroups,
} from "./update";
import {
  getComponent,
  getSourceKey,
  parseProjectUri,
  type FileSource,
} from "./tags";

const encode = (text: string) => new TextEncoder().encode(text);

function makeSource(
  name: string,
  contents: Record<string, string>,
  options: {
    commit?: string;
    dirty?: string[];
    provenance?: (path: string) => Provenance;
  } = {},
): ProjectSource {
  return {
    project: { owner: name.split("/")[0], name: name.split("/")[1] },
    local: true,
    getFile: async (path: string) => {
      if (!(path in contents)) {
        throw new Error(`${path} isn't there`);
      }
      return encode(contents[path]);
    },
    getFileSource: async (path: string, bytes: Uint8Array) => {
      if (!options.commit) {
        throw new Error("offline");
      }
      return {
        sha256: await getHash(bytes),
        commit: options.commit,
        dirty: options.dirty?.includes(path) ?? false,
      };
    },
    getProvenance: async (path: string) =>
      options.provenance?.(path) ?? { stale_stages: [] },
  } as unknown as ProjectSource;
}

function getShape(tag: string, options: Partial<LinkedShape> = {}) {
  return {
    id: tag,
    slideId: "1",
    slideNumber: 1,
    name: "Box",
    tag,
    component: getComponent(tag),
    ...options,
  } as LinkedShape;
}

function makeHost() {
  const shown: unknown[] = [];
  const recorded: Record<string, FileSource> = {};
  const host = {
    updateValue: async (_: LinkedShape, text: string) => shown.push(text) > 0,
    updateTable: async (_: LinkedShape, rows: string[][]) =>
      shown.push(rows) > 0,
    insertValue: async (tag: string, text: string) => {
      shown.push([tag, text]);
      return { id: "new", slideId: "1" };
    },
    insertInlineValue: async (tag: string, text: string) => {
      shown.push([tag, text]);
      return null;
    },
    insertTable: async (tag: string, rows: string[][]) => {
      shown.push([tag, rows]);
      return { id: "new", slideId: "1" };
    },
    recordSource: async (_: unknown, tag: string, source: FileSource) => {
      recorded[getSourceKey(tag)] = source;
    },
  } as unknown as PresentationHost;
  return { host, shown, recorded };
}

describe("projects", () => {
  const a = "calkit://calkit.io/alice/wake";
  const b = "calkit://calkit.io/bob/other";
  const n = "/r.json?kind=value&key=n";
  const m = "/r.json?kind=value&key=m";

  it("are each checked and updated on their own", async () => {
    const files = { "r.json": '{"n": 1, "m": 2}', "calkit.yaml": "{}" };
    const sources: Record<string, ProjectSource> = {
      [a]: makeSource("alice/wake", files, {
        commit: "abc",
        dirty: ["r.json"],
        provenance: () => ({ stage: "fit", stale_stages: ["prep", "fit"] }),
      }),
      [b]: makeSource("bob/other", files, { commit: "def" }),
    };
    const opened: string[] = [];
    const open = async (project: { owner: string; name: string }) => {
      const uri = `calkit://calkit.io/${project.owner}/${project.name}`;
      opened.push(uri);
      // One since renamed is in the same place
      const source = sources[uri.replace("/old", "/wake")];
      if (!source) {
        throw new Error("not on this machine");
      }
      return source;
    };
    const old = { sha256: "0", commit: "000", dirty: false };
    const linked = [
      getShape(a + n),
      getShape("calkit:r.json?kind=value&key=m", { source: old }),
      getShape(b + n, { source: old }),
      getShape(a.replace("wake", "old") + m),
      getShape("calkit://calkit.io/eve/gone" + n),
      getShape("calkit://calkit.io/eve/gone" + m),
      getShape(b + m + "&rev=v1"),
    ];
    const groups = await groupByProject(linked, parseProjectUri(a), open);
    expect(opened.length).toBe(4);
    expect(groups.map((g) => [g.label, g.shapes.length, g.error])).toEqual([
      ["alice/wake", 3, null],
      ["bob/other", 1, null],
      ["eve/gone", 2, "not on this machine"],
    ]);
    const { stale, errors } = await findStale(groups);
    expect(errors).toEqual([]);
    expect(stale).toMatchObject([
      { group: { label: "alice/wake" }, nStale: 3, stages: ["prep", "fit"] },
    ]);
    expect(await hasNewer(groups[0].files!, linked[0])).toBeNull();
    expect(await hasNewer(groups[1].files!, linked[2])).toBe(true);
    const { host, recorded } = makeHost();
    const report = await updateGroups(host, groups, [
      { slideNumber: 2, name: "Pic", error: "isn't a link" },
    ]);
    expect(report).toMatchObject({ nLinked: 6, nUpdated: 4 });
    expect(report.errors).toEqual([
      "slide 2's 'Pic': isn't a link",
      "eve/gone (2 left as is): not on this machine",
    ]);
    expect(report.uncommitted).toMatchObject([
      { group: { label: "alice/wake" }, paths: ["r.json"] },
    ]);
    const sha256 = await getHash(encode(files["r.json"]));
    expect(recorded).toEqual({
      [a + n]: { sha256, commit: "abc", dirty: true },
      ["calkit:r.json?kind=value&key=m"]: {
        sha256,
        commit: "abc",
        dirty: true,
      },
      [b + n]: { sha256, commit: "def", dirty: false },
      [a.replace("wake", "old") + m]: { sha256, commit: "abc", dirty: true },
    });
    expect(await hasNewer(groups[1].files!, linked[2])).toBe(false);
  });

  it("say why they can't be checked, and still update", async () => {
    const source = makeSource("alice/wake", { "r.json": '{"n": 1}' });
    source.getProvenance = async () => {
      throw new Error("offline");
    };
    const shape = getShape(a + n);
    const groups = await groupByProject([shape], null, async () => source);
    expect(await findStale(groups)).toEqual({
      stale: [],
      errors: ["Couldn't check alice/wake: offline"],
    });
    // Without a commit, its content is still recorded
    const { host, recorded } = makeHost();
    expect((await updateGroups(host, groups)).errors).toEqual([]);
    expect(recorded[a + n]).toEqual({
      sha256: await getHash(encode('{"n": 1}')),
      commit: null,
      dirty: null,
    });
    // An older Calkit says only whether the stage making it is out of date
    source.getProvenance = async () => ({
      stage: "each@a",
      stale_reason: "pipeline",
    });
    expect((await findStale(groups)).stale[0].stages).toEqual(["each"]);
    // One naming no project needs one
    const relative = [getShape("calkit:r.json?kind=value&key=n")];
    const none = await groupByProject(relative, null, async () => source);
    expect(none[0].error).toBe("select a project");
  });

  it("are read from where the deck is, this machine, or the hub", async () => {
    const wake = parseProjectUri(a)!;
    const checkouts = ["bob/other"];
    const renamed = ["calkit://calkit.io/alice/old"];
    const link = new LocalLink("https://localhost:1/", (async (
      _: string,
      init: RequestInit,
    ) => {
      const msg = JSON.parse(init.body as string);
      const result =
        msg.type === "checkouts.get"
          ? { path: checkouts.includes(msg.project) ? "/x" : null }
          : { from_project: renamed.includes(msg.linked) };
      return new Response(JSON.stringify({ ok: true, result }));
    }) as unknown as typeof fetch);
    const items = new Map<string, string>();
    const client = new HubClient(
      { webUrl: "https://calkit.io", apiUrl: "https://api.calkit.io" },
      {
        getItem: (k) => items.get(k) ?? null,
        setItem: (k, v) => void items.set(k, v),
        removeItem: (k) => void items.delete(k),
      },
    );
    const source = makeSource("alice/wake", {});
    const current = { project: wake, source };
    const open = (uri: string, origins = {}) =>
      openProject(
        { current, link, client, ...origins },
        parseProjectUri(uri)!,
        [],
      );
    expect(await open(a)).toBe(source);
    expect(await open("calkit://calkit.io/alice/old")).toBe(source);
    expect(await open(b)).toMatchObject({ local: true });
    const gone = "calkit://calkit.io/eve/gone";
    await expect(open(gone)).rejects.toThrow("sign in");
    client.setCredentials({
      accessToken: "t",
      refreshToken: null,
      expiresAt: Date.now() + 1e6,
    });
    expect(await open(gone)).toMatchObject({ local: false });
    expect(await open(b, { link: null })).toMatchObject({ local: false });
    await expect(open("calkit://other.edu/eve/gone")).rejects.toThrow(
      "another hub, other.edu",
    );
  });
});

describe("results", () => {
  const source = makeSource(
    "a/b",
    {
      "calkit.yaml": "results: [{path: fit.json, name: fit}]",
      "fit.json": '{"slope": 2.034, "n": 3}',
    },
    { commit: "abc" },
  );
  const files = new ProjectFiles((path) => source.getFile(path));
  const one = "calkit:?kind=result&name=fit&key=slope&format=.2f";
  const all = "calkit:?kind=result&name=fit";

  it("shows one value as text, and a set in a table", async () => {
    const { host, shown, recorded } = makeHost();
    const update = async (shapes: LinkedShape[]) =>
      updateGroups(
        host,
        await groupByProject(
          shapes,
          { hub: "calkit.io", owner: "a", name: "b" },
          async () => source,
        ),
      );
    const rows = [
      ["slope", "2.034"],
      ["n", "3"],
    ];
    const text = { name: "Box", isTable: false };
    const table = { name: "Table", isTable: true };
    const report = await update([getShape(one, text), getShape(all, table)]);
    expect(report).toEqual({
      nLinked: 2,
      nUpdated: 2,
      errors: [],
      uncommitted: [],
    });
    expect(shown.splice(0)).toEqual(["2.03", rows]);
    // One in the wrong kind of shape says so
    const wrong = await update([getShape(one, table), getShape(all, text)]);
    expect(wrong.errors).toEqual([
      "slide 1's 'Table': a format is only for a single value",
      expect.stringContaining("fit.json is a set of values"),
    ]);
    // What it is decides the shape it's inserted as, with its version
    for (const tag of [one, all]) {
      delete recorded[tag];
      await insertComponent(host, source, files, getComponent(tag));
      expect(recorded[tag]).toMatchObject({ commit: "abc", dirty: false });
    }
    expect(shown.splice(0)).toEqual([
      [one, "2.03"],
      [all, rows],
    ]);
    // A marker Calkit fills later has nothing to record yet
    delete recorded[one];
    const value = getComponent(one);
    expect(await insertInlineValue(host, source, files, value)).toBe(false);
    expect(recorded[one]).toBeUndefined();
  });
});
