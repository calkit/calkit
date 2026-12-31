// @vitest-environment-options {"url": "https://docs.google.com/presentation/d/1M4p7fiZBQGfslUk3x5spbJWEMPuVyIWjkmtg_gNPRzQ/edit#slide=id.p"}
import { expect, test, vi } from "vitest";

const FILE_ID = "1M4p7fiZBQGfslUk3x5spbJWEMPuVyIWjkmtg_gNPRzQ";
const state = vi.hoisted(() => ({
  sent: [] as Record<string, unknown>[],
  handlers: {} as Record<string, (request: any) => unknown>,
  hooks: null as null | { sync: () => void; authChanged: () => void },
}));

vi.mock("../core/messages", () => {
  class RequestFailed extends Error {
    constructor(
      message: string,
      readonly notSignedIn: boolean,
      readonly status: number | null = null,
    ) {
      super(message);
    }
  }
  return {
    RequestFailed,
    send: vi.fn(async (request: { type: string }) => {
      state.sent.push(request);
      return state.handlers[request.type](request);
    }),
  };
});
vi.mock("../core/hub-url", () => ({
  getHubWebUrl: async () => "https://calkit.io",
  projectUrl: (hub: string, owner: string, project: string) =>
    `${hub}/${owner}/${project}`,
}));
vi.mock("../core/lifecycle", () => ({
  runContentScript: (options: typeof state.hooks) => {
    state.hooks = options;
    options!.sync();
  },
}));
vi.mock("../core/pickers", () => ({
  renderFailure: (e: Error) => document.createTextNode(e.message),
  renderHubPicker: async () => document.createElement("div"),
  renderProjectPicker: async () => document.createElement("div"),
}));

test("says which projects a file is in and adds it to one", async () => {
  const { RequestFailed } = await import("../core/messages");
  const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
  const launcher = () =>
    document
      .getElementById("calkit-google-launcher")!
      .shadowRoot!.querySelector("button")!;
  const panel = () =>
    document.getElementById("calkit-google-panel")!.shadowRoot!;
  const open = async () => {
    launcher().click();
    await settle();
    await settle();
    return panel().textContent!;
  };
  const project = {
    owner_name: "o",
    project_name: "p",
    title: "My project",
    stages: [
      {
        name: "export-talk",
        kind: "google-slides-export",
        outputs: ["slides/talk.pdf", "slides/talk.pptx"],
        frozen: true,
      },
    ],
    recorded_modified_time: "2026-11-09T00:00:00.000Z",
    components: [
      { kind: "figure", path: "figures/wake.png", slide_id: "p" },
      { kind: "figure", path: "figures/wake.png", slide_id: "q" },
    ],
  };
  let projects = [project];
  let activeProject: string | null = "o/p";
  let addError: Error | null = null;
  state.handlers = {
    "google.fileProjects": () => projects,
    "settings.get": () => ({ activeProject }),
    "google.projectFile": () => ({
      modified_time: "2026-11-10T00:00:00.000Z",
    }),
    "google.addFile": (request) => {
      if (addError) {
        throw addError;
      }
      projects = [
        {
          ...project,
          owner_name: "me",
          project_name: "other",
          stages: [{ ...project.stages[0], frozen: false }],
          components: [],
        },
      ];
      return { name: "export-my-talk", outputs: request.outputs };
    },
  };
  document.title = "My talk - Google Slides";
  await import("./index");
  await settle();
  // The button names the one project it's in before anything is opened
  expect(launcher().textContent).toBe("o/p");
  expect(launcher().className).toBe("match");
  expect(state.sent).toEqual([
    { type: "google.fileProjects", fileId: FILE_ID },
  ]);
  // Its panel says what exports it, what it shows, and that it's been
  // edited since, and offers nothing to add for the project it's in
  let text = await open();
  expect(panel().querySelector("a")!.href).toBe("https://calkit.io/o/p");
  for (const part of [
    "slides/talk.pdf",
    "slides/talk.pptx",
    "by stage export-talk",
    "Frozen",
    "Shows from project",
    "Unexported edits",
    "calkit run --force export-talk",
    "Already in o/p",
  ]) {
    expect(text).toContain(part);
  }
  expect(text.match(/figures\/wake\.png/g)).toHaveLength(1);
  expect(panel().querySelector("button.action")).toBeNull();
  // Moving between slides doesn't look it up again, but signing in does
  const lookups = () =>
    state.sent.filter((r) => r.type === "google.fileProjects").length;
  const before = lookups();
  state.hooks!.sync();
  await settle();
  expect(lookups()).toBe(before);
  // With another project active, it can be added there, at a path named
  // for its title, with a PowerPoint copy beside a presentation's PDF
  activeProject = "me/other";
  state.hooks!.authChanged();
  await settle();
  await settle();
  expect(lookups()).toBeGreaterThan(before);
  text = panel().textContent!;
  expect(text).not.toContain("Already in");
  const input = panel().querySelector<HTMLInputElement>("input")!;
  expect(input.value).toBe("slides/my-talk.pdf");
  expect(text).toContain("Also exported to slides/my-talk.pptx");
  input.value = "slides/my-talk.pptx";
  input.dispatchEvent(new Event("input"));
  expect(panel().textContent).toContain("Can be .pdf, .pptx");
  input.value = "slides/my-talk.pdf";
  // A file the hub can't open says how to select it for Calkit
  addError = new RequestFailed("Google couldn't find the file", false, 404);
  panel().querySelector<HTMLButtonElement>("button.action")!.click();
  await settle();
  expect(panel().textContent).toContain("Google couldn't find the file");
  const links = [...panel().querySelectorAll("a")].map((a) => a.href);
  expect(links).toContain(
    "https://calkit.io/settings?tab=connected-accounts&select_google=" +
      FILE_ID,
  );
  // A hub without the route isn't taken for a file to select
  addError = new RequestFailed("Not Found", false, 404);
  panel().querySelector<HTMLButtonElement>("button.action")!.click();
  await settle();
  expect(panel().textContent).toContain("This hub can't add Google files yet");
  expect(panel().textContent).not.toContain("Select file for Calkit");
  addError = null;
  panel().querySelector<HTMLButtonElement>("button.action")!.click();
  await settle();
  await settle();
  expect(state.sent.find((r) => r.type === "google.addFile")).toEqual({
    type: "google.addFile",
    owner: "me",
    project: "other",
    fileId: FILE_ID,
    outputs: ["slides/my-talk.pdf", "slides/my-talk.pptx"],
  });
  text = panel().textContent!;
  expect(text).toContain("Added to me/other as stage export-my-talk");
  expect(text).toContain("Run pipeline to export");
  expect(text).toContain("Already in me/other");
  expect(launcher().textContent).toBe("me/other");
  // A file in no project offers to add it
  projects = [];
  state.hooks!.authChanged();
  await settle();
  await settle();
  expect(launcher().textContent).toBe("Add to Calkit");
  expect(panel().textContent).toContain("Not in a project");
});
