import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { expect, test, vi } from "vitest";

const asked: Record<string, unknown>[] = [];
const plans: Record<string, object> = {
  bbb2222: {
    stage: "export-setup",
    reason: null,
    paths: ["figures/setup.pptx", "scripts/crop.py"],
    unsaved: [],
    not_restorable: ["data/raw.bin"],
    command_changed: true,
  },
  ccc3333: {
    stage: "export-setup",
    reason: null,
    paths: ["figures/setup.pptx"],
    unsaved: ["figures/setup.pptx"],
    not_restorable: [],
    command_changed: false,
  },
};
vi.mock("../../core/local", () => ({
  askLocal: async (request: Record<string, unknown>) => {
    asked.push(request);
    if (request.type === "project.versions") {
      return ["aaa1111", "bbb2222", "ccc3333"].map((git_rev, i) => ({
        git_rev,
        date: `2026-12-1${3 - i}T09:30:00-08:00`,
        author: "T",
        message: `Run pipeline ${3 - i}`,
      }));
    }
    if (request.type === "project.version") {
      return (
        plans[request.rev as string] ?? {
          stage: "export-setup",
          reason: "Nothing it was made from has changed since",
          paths: [],
          unsaved: [],
          not_restorable: [],
          command_changed: false,
        }
      );
    }
    if (request.rev === "ccc3333") {
      throw new Error("That version isn't on this machine");
    }
    return { size: 3, data: btoa(request.rev as string).slice(0, 4) };
  },
}));
vi.mock("../../core/file-view", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../core/file-view")>()),
  showFile: async (shown: HTMLElement, path: string, data: Uint8Array) => {
    shown.textContent = `${path} ${new TextDecoder().decode(data)}`;
  },
}));

test("history page", async () => {
  const html = readFileSync(resolve(__dirname, "../../../history.html"));
  document.body.innerHTML = /<body>([\s\S]*)<script/.exec(String(html))![1];
  window.history.replaceState(
    null,
    "",
    "?parent=https%3A%2F%2Fwww.overleaf.com&project=me%2Fproj" +
      "&path=paper%2Ffigures%2Fsetup.png",
  );
  const posted = vi.spyOn(window, "postMessage").mockReturnValue(undefined);
  const settle = () => new Promise((done) => setTimeout(done, 0));
  const get = (id: string) => document.getElementById(id) as HTMLElement;
  const restore = get("restore") as HTMLButtonElement;
  await import("./history");
  await settle();
  // Each version's listed, with the latest shown, which has nothing to
  // restore
  const rows = [...get("versions").children] as HTMLElement[];
  expect(rows.map((row) => row.querySelector(".what")?.textContent)).toEqual([
    "Run pipeline 3",
    "Run pipeline 2",
    "Run pipeline 1",
  ]);
  expect(rows[0].querySelector(".when")?.textContent).toContain("(latest)");
  expect(rows[0].classList.contains("selected")).toBe(true);
  expect(get("shown").textContent).toBe("paper/figures/setup.png aaa");
  expect(get("plan").textContent).toBe(
    "Nothing it was made from has changed since",
  );
  expect(restore.disabled).toBe(true);
  // An older one says what restoring it puts back, and what it can't
  rows[1].click();
  await settle();
  expect(rows[1].classList.contains("selected")).toBe(true);
  expect(rows[0].classList.contains("selected")).toBe(false);
  expect(get("shown").textContent).toBe("paper/figures/setup.png bbb");
  expect(get("plan").textContent).toBe(
    "Restores figures/setup.pptx, scripts/crop.py" +
      "Stage export-setup has changed since, and runs as it is now" +
      "Left as is, since no version's kept: data/raw.bin",
  );
  expect(restore.disabled).toBe(false);
  // One that can't be shown, or would overwrite unsaved changes
  rows[2].click();
  await settle();
  expect(get("shown").textContent).toBe("That version isn't on this machine");
  expect(get("plan").textContent).toContain(
    "Unsaved changes: figures/setup.pptx",
  );
  expect(restore.disabled).toBe(true);
  // Restoring is left to the page it's shown over, which says if it fails
  rows[1].click();
  await settle();
  restore.click();
  expect(posted).toHaveBeenCalledWith(
    { calkit: "history", type: "restore", git_rev: "bbb2222" },
    "https://www.overleaf.com",
  );
  expect(restore.disabled).toBe(true);
  expect(get("status").textContent).toBe("Restoring");
  const failed = {
    calkit: "history",
    type: "failed",
    error: "Already running",
  };
  window.dispatchEvent(
    new MessageEvent("message", { data: failed, origin: "https://evil.test" }),
  );
  expect(restore.disabled).toBe(true);
  window.dispatchEvent(
    new MessageEvent("message", {
      data: failed,
      origin: "https://www.overleaf.com",
      source: window,
    }),
  );
  expect(get("status").textContent).toBe("Already running");
  expect(restore.disabled).toBe(false);
  expect(asked[0]).toEqual({
    type: "project.versions",
    project: "me/proj",
    path: "paper/figures/setup.png",
    key: null,
  });
});
