import { describe, expect, it } from "vitest";

import {
  getJobLine,
  LocalLink,
  LocalLinkError,
  parseProjectName,
  searchProjects,
  type Job,
} from "./local";

function reply(body: unknown, status = 200): typeof fetch {
  return (async () =>
    new Response(JSON.stringify(body), { status })) as unknown as typeof fetch;
}

describe("local", () => {
  it("send requests as the browser extension's host takes them", async () => {
    let sent: Record<string, unknown> = {};
    const fetchFn = (async (_url: string, init: RequestInit) => {
      sent = JSON.parse(String(init.body));
      return new Response(
        JSON.stringify({ id: sent.id, ok: true, result: { path: "/p" } }),
      );
    }) as unknown as typeof fetch;
    const link = new LocalLink("https://localhost:1/", fetchFn);
    const path = await link.getCheckout({ owner: "a", name: "b" });
    expect(path).toBe("/p");
    expect(sent.type).toBe("checkouts.get");
    expect(sent.project).toBe("a/b");
  });

  it("search projects here by title, owner, and name", () => {
    const projects = [
      { owner: "alice", name: "wake", title: "Turbine wakes", hub: "h" },
      { owner: "bob", name: "array", title: null, hub: "h" },
    ];
    const search = (text: string) =>
      searchProjects(projects, text).map((p) => p.name);
    expect(search("")).toEqual(["wake", "array"]);
    expect(search(" TURBINE alice/ ")).toEqual(["wake"]);
    expect(search("bob")).toEqual(["array"]);
    expect(search("bob wake")).toEqual([]);
  });

  it("say why a request failed", async () => {
    const failing = new LocalLink(
      "https://localhost:1/",
      reply({ id: 1, ok: false, error: "No such stage" }),
    );
    await expect(failing.request("x")).rejects.toThrow("No such stage");
    // One older than the add-in says to update it
    const old = new LocalLink(
      "https://localhost:1/",
      reply({ id: 1, ok: false, error: "Unknown request type 'office.new'" }),
    );
    await expect(old.request("office.new")).rejects.toThrow("Update Calkit");
    const refused = new LocalLink("https://localhost:1/", reply({}, 403));
    await expect(refused.request("x")).rejects.toBeInstanceOf(LocalLinkError);
    const down = new LocalLink("https://localhost:1/", (async () => {
      throw new TypeError("Failed to fetch");
    }) as unknown as typeof fetch);
    await expect(down.request("x")).rejects.toThrow("isn't running");
    expect(await down.ping()).toBeNull();
  });

  it("wait for a job and say how it ended", async () => {
    const states: Job["status"][] = ["running", "succeeded"];
    const fetchFn = (async () =>
      new Response(
        JSON.stringify({
          ok: true,
          result: { id: "j", kind: "run", status: states.shift() },
        }),
      )) as unknown as typeof fetch;
    const link = new LocalLink("https://localhost:1/", fetchFn);
    const seen: string[] = [];
    const done = await link.waitForJob(
      { id: "j", kind: "run", status: "queued" },
      (j) => seen.push(j.status),
      1,
    );
    expect(done.status).toBe("succeeded");
    expect(seen).toEqual(["queued", "running"]);
    const failed = new LocalLink(
      "https://localhost:1/",
      reply({ ok: true, result: { id: "j", status: "failed", error: "Boom" } }),
    );
    await expect(
      failed.waitForJob(
        { id: "j", kind: "run", status: "running" },
        () => {},
        1,
      ),
    ).rejects.toThrow("Boom");
  });

  it("read project names and job output", () => {
    expect(parseProjectName("a/b")).toEqual({ owner: "a", name: "b" });
    expect(parseProjectName("a")).toBeNull();
    expect(parseProjectName(null)).toBeNull();
    expect(
      getJobLine({
        id: "j",
        kind: "run",
        status: "running",
        output: "Running stage 'a'\n\n",
      }),
    ).toBe("Running stage 'a'");
  });
});
