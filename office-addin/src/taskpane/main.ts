/**
 * The task pane: sign in to the hub, select the deck's project, put its
 * figures, values, and tables in slides, and bring linked ones up to date.
 */
import "./style.css";

import type { PresentationHost } from "../core/host";
import {
  getProjectRef,
  getServingHub,
  HubClient,
  NotSignedInError,
  type Figure,
  type ProjectRef,
} from "../core/hub";
import { listLeaves } from "../core/leaves";
import {
  insertComponent,
  insertMarker,
  ProjectFiles,
  updateAll,
} from "../core/sync";
import { getExtension, TABLE_EXTENSIONS, type Component } from "../core/tags";
import { formatValue, parseResults } from "../core/values";
import { PowerPointHost } from "../powerpoint/host";
import { button, debounce, el, errorMessage } from "./ui";

const RESULT_EXTENSIONS = [".json", ".yaml", ".yml", ".toml"];
const FIGURE_EXTENSIONS = [".png", ".jpg", ".jpeg", ".gif", ".pdf"];

type Tab = "figures" | "values" | "tables";

interface State {
  client: HubClient;
  host: PresentationHost;
  email: string | null;
  project: ProjectRef | null;
  tab: Tab;
  status: string;
  errors: string[];
  busy: boolean;
}

let state: State;
const app = document.getElementById("app") as HTMLElement;

function setStatus(status: string, errors: string[] = []): void {
  state.status = status;
  state.errors = errors;
  renderStatus();
}

/** Run an action, showing that it's running and how it ended. */
async function act(
  running: string,
  action: () => Promise<string | void>,
): Promise<void> {
  if (state.busy) {
    return;
  }
  state.busy = true;
  setStatus(running);
  try {
    // An action that reports more than a line, e.g., errors, sets it itself
    const status = await action();
    if (status !== undefined) {
      setStatus(status);
    }
  } catch (e) {
    if (e instanceof NotSignedInError) {
      state.email = null;
      render();
    }
    setStatus("", [errorMessage(e)]);
  } finally {
    state.busy = false;
  }
}

function renderStatus(): void {
  const node = document.getElementById("status");
  if (!node) {
    return;
  }
  node.replaceChildren(
    ...(state.status ? [el("div", { text: state.status })] : []),
    ...state.errors.map((e) => el("div", { class: "error", text: e })),
  );
}

function render(): void {
  const missing = state.host.getMissingSupport();
  if (missing) {
    app.replaceChildren(el("p", { class: "error", text: missing }));
    return;
  }
  if (!state.email) {
    app.replaceChildren(renderSignIn(), el("div", { id: "status" }));
    renderStatus();
    return;
  }
  const header = el("div", { class: "row header" }, [
    el("span", { class: "muted", text: state.email }),
    button(
      "Sign out",
      () => {
        state.client.signOut();
        state.email = null;
        render();
      },
      { class: "link" },
    ),
  ]);
  if (!state.project) {
    app.replaceChildren(
      header,
      renderProjectPicker(),
      el("div", { id: "status" }),
    );
    renderStatus();
    return;
  }
  const project = state.project;
  const projectRow = el("div", { class: "row" }, [
    el("strong", { text: `${project.owner}/${project.name}` }),
    button(
      "Change",
      async () => {
        state.project = null;
        await state.host.setProject(null);
        render();
      },
      { class: "link" },
    ),
  ]);
  const update = button("Update all", () =>
    act("Updating", async () => {
      const report = await updateAll(
        state.host,
        new ProjectFiles(state.client, project),
      );
      setStatus(
        `Updated ${report.nUpdated} of ${report.nLinked}`,
        report.errors,
      );
    }),
  );
  const tabs = el(
    "div",
    { class: "tabs", role: "tablist" },
    (["figures", "values", "tables"] as Tab[]).map((tab) =>
      button(
        tab[0].toUpperCase() + tab.slice(1),
        () => {
          state.tab = tab;
          render();
        },
        { class: tab === state.tab ? "tab active" : "tab", role: "tab" },
      ),
    ),
  );
  const panel = el("div", { class: "panel" });
  app.replaceChildren(
    header,
    projectRow,
    update,
    el("div", { id: "status" }),
    tabs,
    panel,
  );
  renderStatus();
  const files = new ProjectFiles(state.client, project);
  if (state.tab === "figures") {
    renderFigures(panel, project, files);
  } else if (state.tab === "values") {
    renderValues(panel, project, files);
  } else {
    renderTables(panel, project, files);
  }
}

function renderSignIn(): HTMLElement {
  let cancelled = false;
  return el("div", { class: "stack" }, [
    el("p", {
      text: "Put a Calkit project's figures, values, and tables in slides, and keep them up to date.",
    }),
    button("Sign in", () =>
      act("Approve sign-in in your browser", async () => {
        cancelled = false;
        const user = await state.client.signIn(
          (url) => Office.context.ui.openBrowserWindow(url),
          () => cancelled,
        );
        state.email = user.email;
        render();
        return "";
      }),
    ),
    button(
      "Cancel",
      () => {
        cancelled = true;
      },
      { class: "link" },
    ),
  ]);
}

function renderProjectPicker(): HTMLElement {
  const list = el("div", { class: "list" });
  const search = el("input", {
    type: "search",
    placeholder: "Search projects",
  });
  const load = async () => {
    list.replaceChildren(el("div", { class: "muted", text: "Loading" }));
    try {
      const projects = await state.client.listProjects(search.value.trim());
      list.replaceChildren(
        ...(projects.length
          ? projects.map((p) =>
              button(
                `${p.owner_account_name}/${p.name}`,
                async () => {
                  state.project = getProjectRef(p);
                  await state.host.setProject(state.project);
                  render();
                },
                { class: "item", title: p.title },
              ),
            )
          : [el("div", { class: "muted", text: "No projects" })]),
      );
    } catch (e) {
      list.replaceChildren(
        el("div", { class: "error", text: errorMessage(e) }),
      );
    }
  };
  search.addEventListener(
    "input",
    debounce(() => void load()),
  );
  void load();
  return el("div", { class: "stack" }, [
    el("label", { text: "Select project" }),
    search,
    list,
  ]);
}

function insert(files: ProjectFiles, component: Component): Promise<void> {
  return act("Inserting", async () => {
    await insertComponent(state.host, files, component);
    return `Inserted ${component.path}`;
  });
}

function renderFigures(
  panel: HTMLElement,
  project: ProjectRef,
  files: ProjectFiles,
): void {
  const grid = el("div", { class: "grid" });
  const search = el("input", { type: "search", placeholder: "Search figures" });
  const card = (fig: Figure) => {
    const ext = getExtension(fig.path);
    const usable = FIGURE_EXTENSIONS.includes(ext);
    return el("div", { class: "card", title: fig.path }, [
      fig.thumbnail
        ? el("img", {
            src: `data:image/webp;base64,${fig.thumbnail}`,
            alt: fig.title,
          })
        : el("div", { class: "placeholder", text: ext.slice(1).toUpperCase() }),
      el("div", { class: "card-title", text: fig.title || fig.path }),
      usable
        ? button("Insert", () =>
            insert(files, {
              kind: "figure",
              path: fig.path,
              key: null,
              format: null,
            }),
          )
        : el("div", {
            class: "muted",
            text: ext === ".svg" ? "SVG: export to PNG or PDF" : "Can't show",
          }),
    ]);
  };
  const load = async () => {
    grid.replaceChildren(el("div", { class: "muted", text: "Loading" }));
    try {
      const page = await state.client.listFigures(project, search.value.trim());
      grid.replaceChildren(
        ...(page.items.length
          ? page.items.map(card)
          : [el("div", { class: "muted", text: "No figures" })]),
      );
    } catch (e) {
      grid.replaceChildren(
        el("div", { class: "error", text: errorMessage(e) }),
      );
    }
  };
  search.addEventListener(
    "input",
    debounce(() => void load()),
  );
  panel.replaceChildren(search, grid);
  void load();
}

/** Files of some kinds, those the project declares first, then the rest. */
async function listFiles(
  project: ProjectRef,
  declared: Array<{ path: string; title: string }>,
  extensions: string[],
): Promise<Array<{ path: string; title: string }>> {
  const seen = new Set(declared.map((d) => d.path));
  let others: string[] = [];
  try {
    others = (await state.client.listPaths(project)).filter(
      (p) => extensions.includes(getExtension(p)) && !seen.has(p),
    );
  } catch {
    // The declared ones are enough to work with
  }
  return [
    ...declared.filter((d) => extensions.includes(getExtension(d.path))),
    ...others.map((p) => ({ path: p, title: p })),
  ];
}

function filterList(
  list: HTMLElement,
  items: Array<{ path: string; title: string }>,
  search: string,
  row: (item: { path: string; title: string }) => HTMLElement,
): void {
  const q = search.toLowerCase();
  const shown = items.filter(
    (i) =>
      i.path.toLowerCase().includes(q) || i.title.toLowerCase().includes(q),
  );
  list.replaceChildren(
    ...(shown.length
      ? shown.map(row)
      : [el("div", { class: "muted", text: "None" })]),
  );
}

function renderValues(
  panel: HTMLElement,
  project: ProjectRef,
  files: ProjectFiles,
): void {
  const search = el("input", { type: "search", placeholder: "Search results" });
  const list = el("div", { class: "list" });
  const detail = el("div", { class: "stack" });
  const showFile = async (path: string) => {
    detail.replaceChildren(el("div", { class: "muted", text: "Loading" }));
    try {
      const leaves = listLeaves(parseResults(await files.getText(path), path));
      const format = el("input", {
        type: "text",
        placeholder: "Format, e.g., .2f",
      });
      const rows = el("div", { class: "list" });
      const draw = () => {
        const fmt = format.value.trim() || null;
        rows.replaceChildren(
          ...leaves.map((leaf) => {
            let shown: string;
            try {
              shown = formatValue(leaf.value, fmt);
            } catch (e) {
              shown = errorMessage(e);
            }
            const component: Component = {
              kind: "value",
              path,
              key: leaf.key,
              format: fmt,
            };
            return el("div", { class: "value-row" }, [
              el("div", { class: "value-key", text: leaf.key }),
              el("div", { class: "value-text", text: shown }),
              el("div", { class: "row" }, [
                button("Insert", () => insert(files, component)),
                button(
                  "In text",
                  () =>
                    act("Inserting", async () => {
                      await insertMarker(state.host, component);
                      return "Filled when Calkit updates or exports the deck";
                    }),
                  {
                    title:
                      "Insert in the selected text, filled in by 'calkit office update-pptx' or the pipeline",
                  },
                ),
              ]),
            ]);
          }),
        );
      };
      format.addEventListener("input", debounce(draw, 150));
      draw();
      detail.replaceChildren(el("strong", { text: path }), format, rows);
    } catch (e) {
      detail.replaceChildren(
        el("div", { class: "error", text: errorMessage(e) }),
      );
    }
  };
  panel.replaceChildren(search, list, detail);
  list.replaceChildren(el("div", { class: "muted", text: "Loading" }));
  void (async () => {
    try {
      const results = await state.client.listResults(project);
      const declared = [
        ...new Map(
          results.map((r) => [r.path, { path: r.path, title: r.title }]),
        ).values(),
      ];
      const items = await listFiles(project, declared, RESULT_EXTENSIONS);
      const row = (item: { path: string; title: string }) =>
        button(
          item.title === item.path ? item.path : `${item.title} (${item.path})`,
          () => showFile(item.path),
          { class: "item" },
        );
      filterList(list, items, "", row);
      search.addEventListener(
        "input",
        debounce(() => filterList(list, items, search.value, row)),
      );
    } catch (e) {
      list.replaceChildren(
        el("div", { class: "error", text: errorMessage(e) }),
      );
    }
  })();
}

function renderTables(
  panel: HTMLElement,
  project: ProjectRef,
  files: ProjectFiles,
): void {
  const search = el("input", { type: "search", placeholder: "Search tables" });
  const list = el("div", { class: "list" });
  panel.replaceChildren(search, list);
  list.replaceChildren(el("div", { class: "muted", text: "Loading" }));
  void (async () => {
    try {
      const tables = await state.client.listTables(project);
      const items = await listFiles(
        project,
        tables.map((t) => ({ path: t.path, title: t.title })),
        TABLE_EXTENSIONS,
      );
      const row = (item: { path: string; title: string }) =>
        el("div", { class: "row item-row" }, [
          el("span", {
            text:
              item.title === item.path
                ? item.path
                : `${item.title} (${item.path})`,
          }),
          button("Insert", () =>
            insert(files, {
              kind: "table",
              path: item.path,
              key: null,
              format: null,
            }),
          ),
        ]);
      filterList(list, items, "", row);
      search.addEventListener(
        "input",
        debounce(() => filterList(list, items, search.value, row)),
      );
    } catch (e) {
      list.replaceChildren(
        el("div", { class: "error", text: errorMessage(e) }),
      );
    }
  })();
}

Office.onReady(async () => {
  const client = new HubClient(
    getServingHub(window.location, import.meta.env.VITE_API_URL),
    window.localStorage,
  );
  const host = new PowerPointHost();
  state = {
    client,
    host,
    email: null,
    project: null,
    tab: "figures",
    status: "",
    errors: [],
    busy: false,
  };
  if (!host.getMissingSupport()) {
    state.project = host.getProject();
  }
  if (client.signedIn) {
    try {
      state.email = (await client.getUser()).email;
    } catch (e) {
      if (!(e instanceof NotSignedInError)) {
        state.errors = [errorMessage(e)];
      }
    }
  }
  render();
});
