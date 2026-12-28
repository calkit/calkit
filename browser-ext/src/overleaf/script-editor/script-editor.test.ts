import { expect, test, vi } from "vitest";

const askLocal = vi.hoisted(() => vi.fn());
vi.mock("../../core/local", () => ({ askLocal }));
vi.mock("pdfjs-dist/legacy/build/pdf.mjs", () => ({
  GlobalWorkerOptions: {},
}));
vi.mock("pdfjs-dist/legacy/build/pdf.worker.min.mjs?url", () => ({
  default: "",
}));

test("script editor page", async () => {
  // Opened on what the content script asks for, as its page lays it out
  const open = async (query: Record<string, string>) => {
    vi.resetModules();
    askLocal.mockClear();
    window.history.replaceState(
      {},
      "",
      `?${new URLSearchParams({
        parent: "https://www.overleaf.com",
        project: "me/proj",
        ...query,
      })}`,
    );
    document.body.innerHTML =
      '<div id="main"><div id="editor"></div><div id="shown"></div></div>' +
      '<pre id="log"></pre>' +
      '<button id="undo"></button><button id="redo"></button>' +
      '<span id="status"></span><button id="stop"></button>' +
      '<button id="discard"></button><button id="save"></button>';
    await import("./script-editor");
    await vi.waitFor(() =>
      expect(document.getElementById("status")?.textContent).not.toBe(
        "Opening",
      ),
    );
  };
  const get = (id: string) => document.getElementById(id) as HTMLElement;
  const scrolled: Element[] = [];
  vi.stubGlobal("matchMedia", () => ({
    matches: false,
    addEventListener: () => undefined,
  }));
  Element.prototype.scrollIntoView = function () {
    scrolled.push(this);
  };
  // What the editor measures text with, which jsdom leaves out
  Range.prototype.getClientRects = () => [] as unknown as DOMRectList;
  Range.prototype.getBoundingClientRect = () => new DOMRect();
  // A notebook's cells are read, with the one saving the value marked
  askLocal.mockImplementation(async (request: { type: string }) =>
    request.type === "project.notebookCode"
      ? {
          notebook_path: "nbs/fit.ipynb",
          language: "python",
          cells: [
            { kind: "markdown", source: "# Fit\nRates.", saves: [] },
            { kind: "code", source: "import numpy as np", saves: [] },
            { kind: "raw", source: "---", saves: [] },
            { kind: "code", source: "  \n", saves: [] },
            {
              kind: "code",
              source: "rate = 0.31\nk = 2",
              saves: ["rate", "k"],
            },
          ],
          cell_index: 4,
        }
      : { value: 0.31 },
  );
  await open({
    stage: "fit",
    path: "nbs/fit.ipynb",
    key: "rate",
    notebook: "1",
  });
  expect(askLocal.mock.calls[0][0]).toEqual({
    type: "project.notebookCode",
    project: "me/proj",
    stage: "fit",
    path: "nbs/fit.ipynb",
    key: "rate",
  });
  const cells = [...get("editor").querySelectorAll(".cell")];
  expect(cells.map((cell) => cell.className)).toEqual([
    "cell markdown",
    "cell code",
    "cell code marked",
  ]);
  expect(cells[0].textContent).toBe("# Fit\nRates.");
  expect(
    cells.slice(1).map((cell) => cell.querySelector(".cell-name")?.textContent),
  ).toEqual(["Cell 2", "Cell 5, saves rate, k"]);
  expect(cells[2].querySelector(".cm-content")?.textContent).toContain(
    "rate = 0.31",
  );
  expect(
    cells[2].querySelector(".cm-content")?.getAttribute("contenteditable"),
  ).toBe("false");
  await vi.waitFor(() => expect(scrolled).toEqual([cells[2]]));
  expect(document.title).toBe("nbs/fit.ipynb");
  expect(get("status").textContent).toBe("Read-only");
  for (const id of ["undo", "redo", "discard", "save"]) {
    expect(get(id).hidden).toBe(true);
  }
  await vi.waitFor(() => expect(get("shown").textContent).toBe("0.31"));
  // A figure has no key, and why it can't be read is said
  askLocal.mockRejectedValue(new Error("nbs/fit.ipynb isn't on this machine"));
  await open({ stage: "fit", path: "figures/fit.png", notebook: "1" });
  expect(askLocal.mock.calls[0][0]).toEqual({
    type: "project.notebookCode",
    project: "me/proj",
    stage: "fit",
    path: "figures/fit.png",
  });
  expect(get("status").textContent).toBe("nbs/fit.ipynb isn't on this machine");
  expect(get("status").className).toBe("error");
  expect(get("editor").querySelector(".cell")).toBeNull();
  // A cell that saves nothing yet is marked by its ID, with only the code
  // shown, since there's nothing made to show beside it
  askLocal.mockResolvedValue({
    notebook_path: "nbs/fit.ipynb",
    language: "python",
    cells: [
      { kind: "code", source: "a = 1", saves: [] },
      { kind: "code", source: "print(a)", saves: [] },
    ],
    cell_index: 1,
  });
  await open({ stage: "fit", path: "", cell: "c3", notebook: "1" });
  expect(askLocal.mock.calls).toEqual([
    [
      {
        type: "project.notebookCode",
        project: "me/proj",
        stage: "fit",
        cell_id: "c3",
      },
    ],
  ]);
  expect(
    [...get("editor").querySelectorAll(".cell")].map((c) => c.className),
  ).toEqual(["cell code", "cell code marked"]);
  expect(get("main").className).toBe("code-only");
  expect(get("shown").textContent).toBe("");
  // A script is still edited as a draft
  askLocal.mockImplementation(async (request: { type: string }) =>
    request.type === "draft.open"
      ? {
          script_path: "scripts/fit.py",
          language: "python",
          outputs: [],
          text: "rate = 0.31\n",
          resumed: true,
        }
      : { value: 0.31 },
  );
  await open({ stage: "fit", path: "results.json", key: "rate" });
  expect(askLocal.mock.calls[0][0]).toEqual({
    type: "draft.open",
    project: "me/proj",
    stage: "fit",
  });
  expect(get("status").textContent).toBe("Unsaved changes");
  expect(get("editor").classList.contains("cells")).toBe(false);
  expect(
    get("editor").querySelector(".cm-content")?.getAttribute("contenteditable"),
  ).toBe("true");
  for (const id of ["undo", "redo", "discard", "save"]) {
    expect(get(id).hidden).toBe(false);
  }
  expect((get("save") as HTMLButtonElement).disabled).toBe(false);
});
