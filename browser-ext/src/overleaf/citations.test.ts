import { expect, test, vi } from "vitest";

import {
  type PrintedNumbers,
  releaseCitationsIn,
  typedNumbersIn,
} from "../core/latex";
import { type OverleafLinkPublic } from "../core/types";
import { type ToEditor } from "./editor";
import { fillCard, renderInsert, watchEditor } from "./citations";
import { getProjectReleases } from "./releases";

const mocks = vi.hoisted(() => ({
  send: vi.fn(),
  showInPanel: vi.fn(),
  openScriptEditor: vi.fn(),
  syncOverleaf: vi.fn(),
  values: [] as { path: string; key: string; value: number }[],
  printed: [] as unknown[],
}));
vi.mock("../core/messages", () => ({
  send: mocks.send,
  isExtensionAlive: () => true,
}));
vi.mock("../core/pickers", () => ({}));
vi.mock("./index", () => ({
  projectValues: async () => mocks.values,
  projectPrintedNumbers: async () => mocks.printed,
  renderRunButtons: () =>
    Object.assign(document.createElement("button"), { textContent: "Run" }),
  showInPanel: mocks.showInPanel,
  watching: new AbortController(),
  canWrite: () => true,
  linkKey: (link: OverleafLinkPublic) =>
    `${link.project_owner_name}/${link.project_name}`,
  syncOverleaf: mocks.syncOverleaf,
}));
vi.mock("./origins", () => ({ openScriptEditor: mocks.openScriptEditor }));
vi.mock("./terminals", () => ({}));
vi.mock("./pdf-viewer", () => ({}));
vi.mock("./sidebar", () => ({}));
vi.mock("./visual", () => ({}));

test("fillCard for a typed number", async () => {
  const link = {
    project_owner_name: "me",
    project_name: "proj",
    path: "paper",
    local_path: "/home/me/proj",
    current_user_access: "write",
  } as OverleafLinkPublic;
  const printed: PrintedNumbers = {
    notebook: "arrhenius.ipynb",
    stage: "arrhenius",
    cell: "c3",
    cell_index: 2,
    numbers: ["52.4"],
    variables: ["Ea", "slope"],
  };
  // The card of a number typed into the document, at its place there
  const getCard = async (access = "write") => {
    const body = document.createElement("div");
    const [{ number, start, end }] = typedNumbersIn("It is 50.1~kJ/mol.");
    await fillCard(
      body,
      { ...link, current_user_access: access } as OverleafLinkPublic,
      { typed: number, from: start, to: end, line: 1, column: start },
      { version: 1, index: 0 },
    );
    return body;
  };
  const getTexts = (body: HTMLElement, selector: string) =>
    [...body.querySelectorAll(selector)].map((node) => node.textContent);
  const click = (body: HTMLElement, text: string, n = 0) =>
    [...body.querySelectorAll("button")]
      .filter((button) => button.textContent === text)
      [n].click();
  // The editor, which makes the edit a card asks for and says how it went
  const edits: (ToEditor & { type: "replaceItem" })[] = [];
  let editorError: string | undefined;
  window.addEventListener("message", (event) => {
    if (event.data?.calkit === "lint" && event.data.type === "replaceItem") {
      edits.push(event.data);
      window.dispatchEvent(
        new MessageEvent("message", {
          source: window,
          data: {
            calkit: "editor",
            type: "replacedItem",
            id: event.data.id,
            error: editorError,
          },
        }),
      );
    }
  });
  watchEditor();
  mocks.send.mockImplementation(async (message: { type: string }) =>
    message.type === "project.addCellOutput"
      ? { citations: ["\\ckvalue{arrhenius.ipynb}{Ea}"] }
      : {},
  );
  // What's shown once linking has closed the card
  const getPanelTexts = () => {
    const panel = document.createElement("div");
    mocks.showInPanel.mock.calls.at(-1)?.[0](panel);
    return [...panel.children].map((child) => child.textContent);
  };
  // A number a notebook printed that's near it is offered with the saved
  // results that are, since it may be an outdated copy of either
  mocks.values = [{ path: "results.json", key: "E_ref", value: 51.26 }];
  mocks.printed = [printed];
  let card = await getCard();
  expect(getTexts(card, ".name, .dim.small, .small:not(.dim)")).toEqual(
    expect.arrayContaining([
      "50.1",
      "Typed; not linked to what makes it",
      "The nearest results, if it's a mistyped or outdated copy:",
      "results.json: E_ref",
      "51.26, which would read 51.3",
      "arrhenius.ipynb, cell 3: 52.4",
      "Would read 52.4, not 50.1",
    ]),
  );
  expect(card.textContent).not.toContain("Printed by a notebook");
  expect(getTexts(card, "option")).toEqual(["Ea", "slope"]);
  // Its code is read first, at the cell, to check it's the right source
  click(card, "View code");
  expect(mocks.openScriptEditor.mock.calls).toEqual([
    [
      expect.objectContaining({ project_name: "proj" }),
      {
        stage: "arrhenius",
        source: "arrhenius.ipynb",
        path: "",
        cell: "c3",
        notebook: true,
      },
    ],
  ]);
  expect(mocks.send).not.toHaveBeenCalled();
  // Linking it saves the variable, and shows it in the number's place with
  // what was typed kept in a comment, as one edit
  click(card, "Link", 1);
  await vi.waitFor(() => expect(mocks.showInPanel).toHaveBeenCalled());
  expect(mocks.send.mock.calls[0][0]).toEqual({
    type: "project.addCellOutput",
    owner: "me",
    project: "proj",
    notebook: "arrhenius.ipynb",
    stage: "arrhenius",
    cell_id: "c3",
    variable_name: "Ea",
  });
  expect(edits).toHaveLength(1);
  expect(edits[0]).toMatchObject({
    version: 1,
    index: 0,
    text: "\\ckvalue[.1f]{arrhenius.ipynb}{Ea}",
    comment: " % calkit: was 50.1 (Ea)",
    usePackage: true,
    endOfLine: false,
  });
  expect(getPanelTexts()).toEqual([
    "arrhenius.ipynb: Ea",
    "52.4Was 50.1",
    "Saving Ea on each run",
    "Run",
  ]);
  // A saved result is linked the same way, with nothing more to save
  card = await getCard();
  click(card, "Link", 0);
  await vi.waitFor(() => expect(edits).toHaveLength(2));
  expect(edits[1]).toMatchObject({
    text: "\\ckvalue[.1f]{results.json}{E_ref}",
    comment: " % calkit: was 50.1 (E_ref)",
  });
  await vi.waitFor(() =>
    expect(getPanelTexts()).toEqual(["results.json: E_ref", "51.3Was 50.1"]),
  );
  expect(mocks.send).toHaveBeenCalledTimes(1);
  // An edit the editor couldn't make is said on the card, to try again
  editorError = "The document changed; hover over it again";
  mocks.showInPanel.mockClear();
  card = await getCard();
  click(card, "Link", 1);
  await vi.waitFor(() => expect(card.textContent).toContain(editorError));
  expect(mocks.showInPanel).not.toHaveBeenCalled();
  expect(
    [...card.querySelectorAll("button")].filter((b) => b.disabled),
  ).toEqual([]);
  // Someone who can only read is shown it, and its code, but can't link
  card = await getCard("read");
  expect(getTexts(card, "button")).toEqual(["View code"]);
  expect(card.textContent).toContain("arrhenius.ipynb, cell 3: 52.4");
  // What a cell printed that rounds to it is offered as before, and a
  // saved result that does leaves the notebook's out
  mocks.printed = [{ ...printed, numbers: ["50.13", "52.4"] }];
  card = await getCard();
  expect(card.textContent).toContain("Printed by a notebook");
  expect(getTexts(card, "button")).toEqual(
    expect.arrayContaining(["Link", "Use this"]),
  );
  expect(card.textContent).not.toContain("Would read");
  mocks.values = [{ path: "results.json", key: "E_ref", value: 50.11 }];
  mocks.printed = [printed];
  card = await getCard();
  expect(card.textContent).toContain("Matches E_ref in results.json");
  expect(card.textContent).not.toContain("arrhenius.ipynb");
});

test("a release's citation is inserted and says what it cites", async () => {
  const link = {
    project_owner_name: "me",
    project_name: "cited",
    path: "paper",
    local_path: "/home/me/cited",
    current_user_access: "write",
  } as OverleafLinkPublic;
  let releases: unknown[] = [];
  mocks.send.mockImplementation(async (message: { type: string }) =>
    message.type === "project.releases"
      ? { releases, services: [{ id: "zenodo", name: "Zenodo" }], new: null }
      : {},
  );
  // Its card, as hovering over it in the source shows
  const getCard = async (line: string) => {
    const body = document.createElement("div");
    const [{ release, start, end }] = releaseCitationsIn(line);
    await fillCard(
      body,
      link,
      { release, from: start, to: end, line: 1, column: start },
      { version: 1, index: 0 },
    );
    return [...body.querySelectorAll(".stack > *")].map((n) => n.textContent);
  };
  expect(await getCard("Code is at \\ckrelease.")).toEqual([
    "No release to cite yet",
    "Create one under Releases in Calkit's sidebar.",
  ]);
  // Inserted at the cursor from what the project can be cited by, then
  // synced, which loads calkit.sty
  vi.useFakeTimers();
  const editor = document.createElement("div");
  editor.className = "cm-content";
  document.body.append(editor);
  const typed: string[] = [];
  document.execCommand = (_command: string, _ui?: boolean, text?: string) => {
    typed.push(text ?? "");
    return true;
  };
  const reload = vi.fn();
  const insert = renderInsert(link, "paper", reload);
  const click = (text: string, n = 0) =>
    [...insert.querySelectorAll("button")]
      .filter((button) => button.textContent === text)
      [n].click();
  click("Release");
  await vi.advanceTimersByTimeAsync(0);
  expect(
    [...insert.querySelectorAll(".stack .row")].map((row) => row.textContent),
  ).toEqual([
    "Availability statement\\ckreleaseInsert",
    "Release citation only\\ckrelease*Insert",
  ]);
  expect(insert.textContent).toContain(
    "No release to cite yet; prints ?? until there is",
  );
  click("Insert", 1);
  await vi.advanceTimersByTimeAsync(3000);
  expect(typed).toEqual(["\\ckrelease*"]);
  expect(mocks.syncOverleaf).toHaveBeenCalledWith("me", "cited", "paper");
  expect(reload).toHaveBeenCalled();
  vi.useRealTimers();
  editor.remove();
  // With one, read again, e.g., once it's created, it says which
  releases = [
    {
      name: "v0.1.0",
      kind: "project",
      publisher: "zenodo",
      date: "2026-12-28",
      doi: "10.5281/zenodo.11",
      draft: true,
    },
  ];
  await getProjectReleases(link, true);
  expect(await getCard("\\ckrelease*[v0.1.0]")).toEqual([
    "Cites release v0.1.0",
    "Zenodo \u00b7 2026-12-28",
    "DOI 10.5281/zenodo.11",
    "Draft: not published",
  ]);
  click("Release");
  await new Promise((resolve) => setTimeout(resolve));
  expect(insert.textContent).toContain("Cites latest release, v0.1.0");
});
