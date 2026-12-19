import { describe, expect, it } from "vitest";

import { isContentPath } from "./paths";

describe("paths", () => {
  it("leave out hidden, tool, and config files", () => {
    expect(isContentPath("results/stats.json")).toBe(true);
    expect(isContentPath("results.yaml")).toBe(true);
    expect(isContentPath(".calkit/local/pptx-links.json")).toBe(false);
    expect(isContentPath("paper/.vscode/settings.json")).toBe(false);
    expect(isContentPath("calkit.yaml")).toBe(false);
    expect(isContentPath("sub/dvc.lock")).toBe(false);
    expect(isContentPath("Project.toml")).toBe(false);
    expect(isContentPath("js/node_modules/a/data.json")).toBe(false);
    expect(isContentPath("")).toBe(false);
  });
});
