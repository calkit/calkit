import { describe, expect, it } from "vitest";

import {
  decodeBase64,
  encodePath,
  getServingHub,
  getWebUrl,
  HubClient,
  NotSignedInError,
} from "./hub";
import { listLeaves } from "./leaves";
import { getHash, HubSource } from "./source";

function memoryStore() {
  const items = new Map<string, string>();
  return {
    getItem: (k: string) => items.get(k) ?? null,
    setItem: (k: string, v: string) => void items.set(k, v),
    removeItem: (k: string) => void items.delete(k),
  };
}

describe("hub", () => {
  it("is found from where the add-in is served", () => {
    const loc = {
      origin: "https://calkit.io",
      hostname: "calkit.io",
      protocol: "https:",
      port: "",
    };
    expect(getServingHub(loc)).toEqual({
      webUrl: "https://calkit.io",
      apiUrl: "https://api.calkit.io",
    });
    const dev = {
      origin: "https://localhost:3000",
      hostname: "localhost",
      protocol: "https:",
      port: "3000",
    };
    expect(getServingHub(dev, "/_api").apiUrl).toBe(
      "https://localhost:3000/_api",
    );
    expect(getServingHub(dev, "http://api.localhost/").apiUrl).toBe(
      "http://api.localhost",
    );
  });

  it("reads files, renewing an expired session", async () => {
    const calls: string[] = [];
    const fetchFn = (async (url: string, init?: RequestInit) => {
      calls.push(`${init?.method ?? "GET"} ${url}`);
      if (url.endsWith("/login/refresh")) {
        return new Response(
          JSON.stringify({ access_token: "new", expires_in: 60 }),
        );
      }
      const auth = (init?.headers as Record<string, string>)?.Authorization;
      expect(auth).toBe("Bearer new");
      return new Response(
        JSON.stringify({
          content: btoa("a,b\n"),
          type: "file",
          commit_sha: "abc",
          git_repo_url: "https://github.com/o/p.git",
          path: "sub",
        }),
      );
    }) as typeof fetch;
    const client = new HubClient(
      { webUrl: "w", apiUrl: "https://api.x" },
      memoryStore(),
      fetchFn,
    );
    await expect(
      client.getFile({ owner: "o", name: "p" }, "a.csv"),
    ).rejects.toThrow(NotSignedInError);
    client.setCredentials({
      accessToken: "old",
      refreshToken: "r",
      expiresAt: 0,
    });
    const bytes = await client.getFile(
      { owner: "o", name: "p" },
      "results/a b.csv",
    );
    expect(new TextDecoder().decode(bytes)).toBe("a,b\n");
    expect(calls).toEqual([
      "POST https://api.x/login/refresh",
      "GET https://api.x/projects/o/p/contents/results/a%20b.csv",
    ]);
    expect(client.getCredentials()?.accessToken).toBe("new");
    // What's recorded about it is the commit it was read at, and its repo
    const source = new HubSource(client, { owner: "o", name: "p" });
    const file = await source.getFile("results/a b.csv");
    expect(await source.getFileSource("results/a b.csv", file)).toEqual({
      sha256: await getHash(file),
      commit: "abc",
      dirty: false,
      git_repo_url: "https://github.com/o/p",
      project_path: "sub",
    });
  });

  it("encodes paths and content", () => {
    expect(encodePath("a b/c#d.png")).toBe("a%20b/c%23d.png");
    expect(Array.from(decodeBase64(btoa("\x00\xff")))).toEqual([0, 255]);
  });

  it("gives a repo's web URL without credentials", () => {
    for (const [url, webUrl] of [
      ["https://github.com/a/w.git", "https://github.com/a/w"],
      ["https://a:secret@git.x.edu:8443/a/w/", "https://git.x.edu:8443/a/w"],
      ["git@github.com:a/w.git", null],
      ["", null],
    ] as const) {
      expect(getWebUrl(url)).toBe(webUrl);
    }
  });

  it("lists the values in results", () => {
    expect(listLeaves({ a: { b: 1, c: [2, "x"] }, d: true })).toEqual([
      { key: "a.b", value: 1 },
      { key: "a.c.0", value: 2 },
      { key: "a.c.1", value: "x" },
      { key: "d", value: true },
    ]);
  });
});
