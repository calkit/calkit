import { describe, expect, it } from "vitest";

import { getSources } from "./sync";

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
  });
});
