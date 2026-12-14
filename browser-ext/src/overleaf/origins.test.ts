import { expect, test, vi } from "vitest";

import { type OverleafLinkPublic, type Provenance } from "../core/types";
import { getEditKind, getNewValueScript } from "./origins";

// Modules it imports listen for changed settings as they load
vi.hoisted(() =>
  vi.stubGlobal("chrome", {
    storage: { onChanged: { addListener: () => undefined } },
  }),
);
vi.mock("./index", () => ({}));
vi.mock("./citations", () => ({}));
vi.mock("./sidebar", () => ({}));

test("getEditKind", () => {
  const link = {
    local_path: "/home/me/proj",
    current_user_access: "write",
  } as OverleafLinkPublic;
  const script = {
    stage: "plot",
    stage_kind: "python-script",
    source: "scripts/plot.py",
  } as Provenance;
  const deck = {
    stage: "export",
    stage_kind: "pptx-export",
    stage_app: "PowerPoint",
    source: "figures/setup.pptx",
  } as Provenance;
  expect(getEditKind(link, script)).toBe("script");
  expect(getEditKind(link, deck)).toBe("app");
  // A notebook isn't edited beside what it makes
  expect(getEditKind(link, { ...script, source: "nb.ipynb" })).toBeNull();
  // Nothing made it, or a person did, by hand
  expect(getEditKind(link, { ...script, stage: null })).toBeNull();
  expect(getEditKind(link, { ...script, source: null })).toBeNull();
  expect(
    getEditKind(link, {
      ...script,
      stage_kind: "manual-step",
      message: "Export from the app",
    }),
  ).toBeNull();
  // Only on this machine, by someone who can change the project
  for (const kind of [script, deck]) {
    expect(getEditKind({ ...link, local_path: null }, kind)).toBeNull();
    expect(
      getEditKind({ ...link, current_user_access: "read" }, kind),
    ).toBeNull();
  }
});

test("getNewValueScript", () => {
  const script = getNewValueScript("results/values.json", "k", 0.0123);
  expect(script).toContain('results = {"k": 0.0123}');
  expect(script).toContain('path = Path("results/values.json")');
  expect(script).toContain('json.dumps(results, indent=2) + "\\n"');
  // A dotted key is nested, and a value never typed starts at zero
  expect(getNewValueScript("r.json", "fit.slope")).toContain(
    'results = {"fit": {"slope": 0}}',
  );
});
