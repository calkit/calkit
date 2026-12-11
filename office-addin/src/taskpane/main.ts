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
import { isContentPath } from "../core/paths";
import { getExtension, TABLE_EXTENSIONS, type Component } from "../core/tags";
import { formatValue, parseResults } from "../core/values";
import { PowerPointHost } from "../powerpoint/host";
import { button, debounce, el, errorMessage, isDarkColor } from "./ui";

const RESULT_EXTENSIONS = [".json", ".yaml", ".yml", ".toml"];
const FIGURE_EXTENSIONS = [".png", ".jpg", ".jpeg", ".gif", ".pdf"];

type Tab = "figures" | "values" | "tables";

interface State {
  client: HubClient;
  host: PresentationHost;
  email: string | null;
  project: ProjectRef | null;
  /** Whether the project picker shows, e.g., to change the deck's project. */
  picking: boolean;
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
    ...(state.status
      ? [el("div", { class: "notice", text: state.status })]
      : []),
    ...state.errors.map((e) => el("div", { class: "notice error", text: e })),
  );
}

function signOut(): void {
  state.client.signOut();
  state.email = null;
  render();
}

function render(): void {
  const missing = state.host.getMissingSupport();
  if (missing) {
    app.replaceChildren(
      el("div", { class: "welcome" }, [
        el("p", { class: "error", text: missing }),
      ]),
    );
    return;
  }
  if (!state.email) {
    app.replaceChildren(renderSignIn());
    renderStatus();
    return;
  }
  const account = el("div", { class: "row" }, [
    el("span", { class: "account muted", text: state.email }),
    el("span", { class: "spacer" }),
    button("Sign out", signOut, { class: "link" }),
  ]);
  if (!state.project || state.picking) {
    const current = state.project;
    const back = current
      ? [
          button(
            `‹ ${current.owner}/${current.name}`,
            () => {
              state.picking = false;
              render();
            },
            { class: "link", title: "Keep this project" },
          ),
        ]
      : [];
    app.replaceChildren(
      el("div", { class: "top" }, [
        ...back,
        account,
        el("div", { id: "status" }),
      ]),
      renderProjectPicker(),
    );
    renderStatus();
    return;
  }
  const project = state.project;
  const projectRow = el("div", { class: "row" }, [
    el("span", {
      class: "project-name",
      text: `${project.owner}/${project.name}`,
      title: `${project.owner}/${project.name}`,
    }),
    button(
      "Change",
      () => {
        state.picking = true;
        render();
      },
      { class: "link" },
    ),
    el("span", { class: "spacer" }),
    button("Sign out", signOut, { class: "link", title: state.email }),
  ]);
  const update = button(
    "Update all",
    () =>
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
    {
      class: "primary",
      title: "Update linked figures, values, and tables in this deck",
    },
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
        {
          class: tab === state.tab ? "tab active" : "tab",
          role: "tab",
          "aria-selected": String(tab === state.tab),
        },
      ),
    ),
  );
  const panel = el("div", { class: "panel" });
  app.replaceChildren(
    el("div", { class: "top" }, [
      projectRow,
      update,
      el("div", { id: "status" }),
      tabs,
    ]),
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
  const cancel = button(
    "Cancel",
    () => {
      cancelled = true;
    },
    { class: "link", hidden: "" },
  );
  return el("div", { class: "welcome" }, [
    el("img", { src: "/icons/calkit-64.png", alt: "" }),
    el("h1", { text: "Calkit" }),
    el("p", {
      text: "Put a project's figures, values, and tables in slides, and keep them up to date.",
    }),
    button(
      "Sign in",
      () =>
        act("Approve sign-in in your browser", async () => {
          cancelled = false;
          cancel.hidden = false;
          try {
            const user = await state.client.signIn(
              (url) => Office.context.ui.openBrowserWindow(url),
              () => cancelled,
            );
            state.email = user.email;
          } finally {
            cancel.hidden = true;
          }
          render();
          return "";
        }),
      { class: "primary" },
    ),
    cancel,
    el("div", { id: "status" }),
  ]);
}

function renderProjectPicker(): HTMLElement {
  const list = el("div", { class: "list" });
  const message = el("div", { class: "empty", text: "Loading" });
  const search = el("input", {
    type: "search",
    placeholder: "Search projects",
  });
  const load = async () => {
    message.textContent = "Loading";
    message.hidden = false;
    list.replaceChildren();
    try {
      const projects = await state.client.listProjects(search.value.trim());
      message.hidden = projects.length > 0;
      message.textContent = "No projects";
      list.replaceChildren(
        ...projects.map((p) =>
          listItem(
            p.title || p.name,
            `${p.owner_account_name}/${p.name}`,
            async () => {
              state.project = getProjectRef(p);
              state.picking = false;
              await state.host.setProject(state.project);
              render();
            },
          ),
        ),
      );
    } catch (e) {
      message.hidden = true;
      list.replaceChildren(
        el("div", { class: "error list-item", text: errorMessage(e) }),
      );
    }
  };
  search.addEventListener(
    "input",
    debounce(() => void load()),
  );
  void load();
  return el("div", { class: "panel" }, [
    el("div", { class: "section-label", text: "Select project" }),
    search,
    message,
    list,
  ]);
}

/** A list row that opens something, showing a title and a path under it. */
function listItem(
  title: string,
  path: string,
  onClick: () => void | Promise<void>,
): HTMLElement {
  const node = el("button", { type: "button", class: "list-item" }, [
    itemText(title, path),
    el("span", { class: "chevron", text: "›", "aria-hidden": "true" }),
  ]);
  node.addEventListener("click", () => void onClick());
  return node;
}

function itemText(title: string, path: string): HTMLElement {
  return el("span", { class: "text" }, [
    el("span", { class: "title", text: title }),
    ...(title === path ? [] : [el("span", { class: "path mono", text: path })]),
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
  const message = el("div", { class: "empty", text: "Loading" });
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
      el("div", { class: "card-body" }, [
        el("div", { class: "card-title", text: fig.title || fig.path }),
        usable
          ? button(
              "Insert",
              () =>
                insert(files, {
                  kind: "figure",
                  path: fig.path,
                  key: null,
                  format: null,
                }),
              { class: "small" },
            )
          : el("div", {
              class: "muted card-title",
              text: ext === ".svg" ? "SVG: export to PNG or PDF" : "Can't show",
            }),
      ]),
    ]);
  };
  const load = async () => {
    message.textContent = "Loading";
    message.hidden = false;
    grid.replaceChildren();
    try {
      const page = await state.client.listFigures(project, search.value.trim());
      message.hidden = page.items.length > 0;
      message.textContent = "No figures";
      grid.replaceChildren(...page.items.map(card));
    } catch (e) {
      message.hidden = true;
      grid.replaceChildren(
        el("div", { class: "error", text: errorMessage(e) }),
      );
    }
  };
  search.addEventListener(
    "input",
    debounce(() => void load()),
  );
  panel.replaceChildren(search, message, grid);
  void load();
}

interface FileItem {
  path: string;
  title: string;
}

interface FileGroups {
  declared: FileItem[];
  others: FileItem[];
}

/** Files of some kinds: those the project declares, and the rest worth showing. */
async function listFiles(
  project: ProjectRef,
  declared: FileItem[],
  extensions: string[],
): Promise<FileGroups> {
  const unique = [...new Map(declared.map((d) => [d.path, d])).values()];
  const seen = new Set(unique.map((d) => d.path));
  let others: string[] = [];
  try {
    others = (await state.client.listPaths(project)).filter(
      (p) =>
        extensions.includes(getExtension(p)) &&
        !seen.has(p) &&
        isContentPath(p),
    );
  } catch {
    // The declared ones are enough to work with
  }
  return {
    declared: unique.filter((d) => extensions.includes(getExtension(d.path))),
    others: others.sort().map((p) => ({ path: p, title: getFileName(p) })),
  };
}

function getFileName(path: string): string {
  return path.slice(path.lastIndexOf("/") + 1);
}

/** Show files matching a search, the declared ones first, under labels. */
function showFileGroups(
  container: HTMLElement,
  groups: FileGroups,
  search: string,
  declaredLabel: string,
  emptyText: string,
  row: (item: FileItem) => HTMLElement,
): void {
  const q = search.toLowerCase();
  const matches = (i: FileItem) =>
    i.path.toLowerCase().includes(q) || i.title.toLowerCase().includes(q);
  const sections: Array<[string, FileItem[]]> = [
    [declaredLabel, groups.declared.filter(matches)],
    ["Other files", groups.others.filter(matches)],
  ];
  const shown = sections.filter(([, items]) => items.length > 0);
  container.replaceChildren(
    ...(shown.length
      ? shown.flatMap(([label, items]) => [
          el("div", { class: "section-label", text: label }),
          el("div", { class: "list" }, items.map(row)),
        ])
      : [
          el("div", {
            class: "empty",
            text: search ? "No matches" : emptyText,
          }),
        ]),
  );
}

function renderValues(
  panel: HTMLElement,
  project: ProjectRef,
  files: ProjectFiles,
): void {
  const search = el("input", { type: "search", placeholder: "Search files" });
  const sections = el("div", { class: "panel-sections" }, [
    el("div", { class: "empty", text: "Loading" }),
  ]);
  const showList = () => panel.replaceChildren(search, sections);
  const showFile = async (item: FileItem) => {
    const back = button("‹ Files", showList, { class: "link" });
    const head = el("div", { class: "text" }, [
      el("span", { class: "title", text: item.title }),
      ...(item.title === item.path
        ? []
        : [el("span", { class: "path mono", text: item.path })]),
    ]);
    panel.replaceChildren(
      back,
      head,
      el("div", { class: "empty", text: "Loading" }),
    );
    let leaves: ReturnType<typeof listLeaves>;
    try {
      leaves = listLeaves(
        parseResults(await files.getText(item.path), item.path),
      );
    } catch (e) {
      panel.replaceChildren(
        back,
        head,
        el("div", { class: "notice error", text: errorMessage(e) }),
      );
      return;
    }
    const keySearch = el("input", {
      type: "search",
      placeholder: "Search keys",
    });
    const format = el("input", {
      type: "text",
      class: "mono",
      placeholder: "Format, e.g., .2f",
      title: "Python format spec, e.g., .2f, .1%, or ,.0f",
    });
    const rows = el("div", { class: "list" });
    const message = el("div", { class: "empty" });
    const draw = () => {
      const fmt = format.value.trim() || null;
      const q = keySearch.value.trim().toLowerCase();
      const shown = leaves.filter((l) => l.key.toLowerCase().includes(q));
      message.hidden = shown.length > 0;
      message.textContent = leaves.length ? "No matches" : "No values";
      rows.hidden = shown.length === 0;
      rows.replaceChildren(
        ...shown.map((leaf) => {
          let text: string;
          let bad = false;
          try {
            text = formatValue(leaf.value, fmt);
          } catch (e) {
            text = errorMessage(e);
            bad = true;
          }
          const component: Component = {
            kind: "value",
            path: item.path,
            key: leaf.key,
            format: fmt,
          };
          return el("div", { class: "list-item" }, [
            el("span", { class: "text" }, [
              el("span", { class: "value-key mono", text: leaf.key }),
              el("span", {
                class: bad ? "value-text error" : "value-text",
                text,
              }),
            ]),
            el("div", { class: "actions" }, [
              button("Insert", () => insert(files, component), {
                class: "small",
                title: "Insert as a text box",
                ...(bad ? { disabled: "" } : {}),
              }),
              button(
                "In text",
                () =>
                  act("Inserting", async () => {
                    await insertMarker(state.host, component);
                    return "Filled when Calkit updates or exports the deck";
                  }),
                {
                  class: "small",
                  title:
                    "Insert at the cursor in selected text, filled by 'calkit office update-pptx' or the pipeline",
                  ...(bad ? { disabled: "" } : {}),
                },
              ),
            ]),
          ]);
        }),
      );
    };
    keySearch.addEventListener("input", debounce(draw, 150));
    format.addEventListener("input", debounce(draw, 150));
    draw();
    panel.replaceChildren(
      back,
      head,
      el("div", { class: "row" }, [keySearch, format]),
      message,
      rows,
    );
  };
  showList();
  void (async () => {
    try {
      const results = await state.client.listResults(project);
      const groups = await listFiles(
        project,
        results.map((r) => ({
          path: r.path,
          title: r.title || getFileName(r.path),
        })),
        RESULT_EXTENSIONS,
      );
      const row = (item: FileItem) =>
        listItem(item.title, item.path, () => showFile(item));
      const draw = () =>
        showFileGroups(
          sections,
          groups,
          search.value.trim(),
          "Results",
          "No results files",
          row,
        );
      draw();
      search.addEventListener("input", debounce(draw, 150));
    } catch (e) {
      sections.replaceChildren(
        el("div", { class: "notice error", text: errorMessage(e) }),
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
  const sections = el("div", { class: "panel-sections" }, [
    el("div", { class: "empty", text: "Loading" }),
  ]);
  panel.replaceChildren(search, sections);
  void (async () => {
    try {
      const tables = await state.client.listTables(project);
      const groups = await listFiles(
        project,
        tables.map((t) => ({
          path: t.path,
          title: t.title || getFileName(t.path),
        })),
        TABLE_EXTENSIONS,
      );
      const row = (item: FileItem) =>
        el("div", { class: "list-item" }, [
          itemText(item.title, item.path),
          button(
            "Insert",
            () =>
              insert(files, {
                kind: "table",
                path: item.path,
                key: null,
                format: null,
              }),
            { class: "small" },
          ),
        ]);
      const draw = () =>
        showFileGroups(
          sections,
          groups,
          search.value.trim(),
          "Tables",
          "No CSV or TSV files",
          row,
        );
      draw();
      search.addEventListener("input", debounce(draw, 150));
    } catch (e) {
      sections.replaceChildren(
        el("div", { class: "notice error", text: errorMessage(e) }),
      );
    }
  })();
}

/** Match Office's theme, or else the system's, light or dark. */
function applyTheme(): void {
  const root = document.documentElement;
  const theme = Office.context.officeTheme;
  if (theme?.bodyBackgroundColor) {
    root.dataset.theme = isDarkColor(theme.bodyBackgroundColor)
      ? "dark"
      : "light";
    root.style.setProperty("--bg", theme.bodyBackgroundColor);
    if (theme.bodyForegroundColor) {
      root.style.setProperty("--fg", theme.bodyForegroundColor);
    }
    return;
  }
  const dark = window.matchMedia("(prefers-color-scheme: dark)");
  root.dataset.theme = dark.matches ? "dark" : "light";
}

Office.onReady(async () => {
  applyTheme();
  window
    .matchMedia("(prefers-color-scheme: dark)")
    .addEventListener("change", applyTheme);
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
    picking: false,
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
