import { expect, test, vi } from "vitest";

import { type OverleafLinkPublic, type Provenance } from "../core/types";
import {
  canViewCode,
  getEditKind,
  getNewValueScript,
  openScriptEditor,
  renderProvenance,
} from "./origins";

// Modules it imports listen for changed settings as they load
vi.hoisted(() =>
  vi.stubGlobal("chrome", {
    storage: { onChanged: { addListener: () => undefined } },
    runtime: { getURL: (path: string) => `chrome-extension://calkit/${path}` },
  }),
);
vi.mock("./index", () => ({
  hubWebUrl: "https://calkit.io",
  getProjectUrl: (link: { project_owner_name: string; project_name: string }) =>
    `https://calkit.io/${link.project_owner_name}/${link.project_name}`,
  renderOpenLocally: () => document.createElement("span"),
  watching: new AbortController(),
}));
vi.mock("./citations", () => ({
  problemLine: (problem: { message: string }) =>
    Object.assign(document.createElement("div"), {
      textContent: problem.message,
    }),
}));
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

test("canViewCode", () => {
  const link = {
    local_path: "/home/me/proj",
    current_user_access: "read",
  } as OverleafLinkPublic;
  const notebook = {
    stage: "fit",
    stage_kind: "jupyter-notebook",
    source: "nbs/fit.ipynb",
  } as Provenance;
  // Reading changes nothing, so it takes no more than seeing the project
  expect(canViewCode(link, notebook)).toBe(true);
  expect(canViewCode({ ...link, current_user_access: "write" }, notebook)).toBe(
    true,
  );
  // Read from this machine, so not without the project here
  expect(canViewCode({ ...link, local_path: null }, notebook)).toBe(false);
  // A script is edited instead, and a notebook another kind of stage
  // renders, e.g., Quarto, isn't run cell by cell
  for (const other of [
    { ...notebook, stage_kind: "python-script", source: "scripts/fit.py" },
    { ...notebook, stage_kind: "quarto" },
    { ...notebook, stage: null },
    { ...notebook, source: null },
  ]) {
    expect(canViewCode(link, other)).toBe(false);
  }
});

test("renderProvenance", () => {
  const link = {
    project_owner_name: "me",
    project_name: "proj",
    local_path: "/home/me/proj",
    current_user_access: "write",
  } as OverleafLinkPublic;
  const provenance = {
    path: ".calkit/notebooks/outputs/fit.ipynb/values.json",
    key: "E_a",
    exists: true,
    value: 52.4,
    origin: "Created by me",
    inputs: [],
  } as Provenance;
  const getCardText = (
    options: string,
    was?: string,
    value: number | undefined = 52.4,
    value_error?: string,
  ) => {
    const card = document.createElement("div");
    renderProvenance(
      card,
      link,
      { kind: "value", path: "fit.ipynb", key: "E_a", options, was },
      { ...provenance, value, value_error },
    );
    return [...card.children].map((child) => child.textContent);
  };
  // A value linked from a typed number that read differently says so
  expect(getCardText(".0f", "50")).toContain("52Was 50");
  expect(getCardText(".1f", "50.0")).toContain("52.4Was 50.0");
  // Not one that was never typed, or that reads as typed again, whatever
  // its minus sign
  expect(getCardText(".0f")).toContain("52");
  expect(getCardText(".0f", "52")).toContain("52");
  expect(getCardText(".1f", "-52.4", -52.4)).toContain("\u221252.4");
  expect(getCardText(".1f", "-50.0", -52.4)).toContain("\u221252.4Was -50.0");
  // One not saved yet, e.g., until its notebook's stage runs, still does
  expect(getCardText(".1f", "50.1", undefined, "No E_a yet")).toEqual(
    expect.arrayContaining(["No E_a yet", "Was 50.1"]),
  );
  expect(getCardText(".1f", undefined, undefined, "No E_a yet")).not.toContain(
    "Was undefined",
  );
  // What makes it opens beside it: a notebook to read, by anyone who can
  // see the project, or a script to edit
  const getOpened = (text: string, made: Partial<Provenance>) => {
    const card = document.createElement("div");
    renderProvenance(
      card,
      { ...link, current_user_access: text === "View code" ? "read" : "write" },
      { kind: "value", path: "fit.ipynb", key: "E_a", options: "" },
      { ...provenance, origin: null, stage: "fit", ...made },
    );
    const buttons = [...card.querySelectorAll("button")];
    expect(buttons.map((button) => button.textContent)).toEqual([text]);
    buttons[0].click();
    const frame = document
      .getElementById("calkit-script-editor")
      ?.shadowRoot?.querySelector("iframe");
    return Object.fromEntries(new URL(frame?.src ?? "").searchParams);
  };
  const opened = {
    parent: window.location.origin,
    project: "me/proj",
    stage: "fit",
    path: "fit.ipynb",
    key: "E_a",
  };
  expect(
    getOpened("View code", {
      stage_kind: "jupyter-notebook",
      source: "fit.ipynb",
    }),
  ).toEqual({ ...opened, notebook: "1" });
  expect(
    getOpened("Edit here", { stage_kind: "python-script", source: "fit.py" }),
  ).toEqual(opened);
  // A notebook opens at a cell too, before anything's saved from it
  openScriptEditor(link, {
    stage: "fit",
    source: "fit.ipynb",
    path: "",
    cell: "c3",
    notebook: true,
  });
  const frame = document
    .getElementById("calkit-script-editor")
    ?.shadowRoot?.querySelector("iframe");
  expect(Object.fromEntries(new URL(frame?.src ?? "").searchParams)).toEqual({
    parent: window.location.origin,
    project: "me/proj",
    stage: "fit",
    path: "",
    cell: "c3",
    notebook: "1",
  });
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
