/**
 * The task pane: the deck's project, from where the deck is saved or as
 * chosen from this machine's or the hub's, its status and what to do with it, and its figures,
 * values, and tables to put in slides and bring up to date.
 */
import "./style.css";

import type { BadLink, LinkedShape, PresentationHost } from "../core/host";
import {
  getProjectRef,
  getServingHub,
  HubClient,
  NotSignedInError,
  type Figure,
  type ProjectRef,
  type Provenance,
} from "../core/hub";
import { listLeaves } from "../core/leaves";
import {
  getJobLine,
  getProjectName,
  LocalLink,
  parseProjectName,
  searchProjects,
  type CheckoutStatus,
  type DeckInfo,
  type Job,
  type JobKind,
  type LinkSuggestion,
  type LocalProject,
  type Pipeline,
} from "../core/local";
import {
  HubSource,
  LocalSource,
  openProject,
  type ProjectSource,
} from "../core/source";
import {
  findStale,
  getStaleStages,
  groupByProject,
  hasNewer,
  insertComponent,
  insertInlineValue,
  ProjectFiles,
  updateGroups,
  type ProjectGroup,
  type StaleGroup,
} from "../core/update";
import { isContentPath } from "../core/paths";
import {
  getExtension,
  getLabel,
  getProjectUri,
  getTag,
  TABLE_EXTENSIONS,
  type Component,
  type LinkProject,
} from "../core/tags";
import { formatValue, parseResults } from "../core/values";
import { PowerPointHost } from "../powerpoint/host";
import { button, debounce, el, errorMessage, isDarkColor } from "./ui";

const RESULT_EXTENSIONS = [".json", ".yaml", ".yml", ".toml"];
const FIGURE_EXTENSIONS = [".png", ".jpg", ".jpeg", ".gif", ".pdf"];

/** Shapes to update, by project, with those that can't be. */
interface OpenedShapes {
  groups: ProjectGroup[];
  bad: BadLink[];
  nLocked: number;
  /** Those asked for, or none for all of the deck's. */
  only?: LinkedShape[];
}

/** A project's stages to run before updating what it's shown in. */
interface ProjectRun {
  project: ProjectRef;
  stages: string[];
}

type Tab = "project" | "figures" | "values" | "tables";

interface State {
  client: HubClient;
  host: PresentationHost;
  link: LocalLink;
  /** Calkit's version on this machine, if the local link is running. */
  localVersion: string | null;
  /** Where the deck is saved, and the project it's in, if the link knows. */
  deck: DeckInfo | null;
  email: string | null;
  project: ProjectRef | null;
  /**
   * The project the deck says it was last updated in, if it says, which is
   * whose files links naming no project are to.
   */
  recorded: LinkProject | null;
  /** The project's checkout on this machine, if there is one. */
  checkout: string | null;
  /** The linked shapes selected in the deck. */
  selection: LinkedShape[];
  /** Whether the project picker shows, e.g., to change the deck's project. */
  picking: boolean;
  tab: Tab;
  status: string;
  errors: string[];
  /** What's out of date in its project, to ask whether to run it first. */
  stale: { groups: StaleGroup[]; opened: OpenedShapes } | null;
  /** Projects here with files the deck shows that aren't committed. */
  unsaved: Array<{ project: ProjectRef; paths: string[] }>;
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
  state.stale = null;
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
    renderStatus();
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
    ...(state.stale ? [renderStale(state.stale)] : []),
    ...state.errors.map((e) => el("div", { class: "notice error", text: e })),
    ...(state.unsaved.length && !state.busy ? [renderUnsaved()] : []),
  );
}

/** What's out of date in its own project, and what to do about it. */
function renderStale(stale: NonNullable<State["stale"]>): HTMLElement {
  const runs = stale.groups.flatMap(({ group, stages }) =>
    group.source?.local ? [{ project: group.source.project, stages }] : [],
  );
  return el("div", { class: "notice" }, [
    ...stale.groups.map(({ group, nStale, stages }) =>
      el("div", {
        text:
          `${nStale} of ${group.shapes.length} out of date in ${group.label}` +
          (group.source?.local ? "" : ", not on this machine"),
        title: `Stages to run: ${stages.join(", ")}`,
      }),
    ),
    el("div", { class: "row wrap" }, [
      ...(runs.length
        ? [
            button(
              "Run & update",
              () => runAndUpdate(runs, stale.opened.only),
              {
                class: "small primary",
                title: `Run ${runs
                  .flatMap((r) => r.stages)
                  .join(", ")}, then update`,
              },
            ),
          ]
        : []),
      button(
        "Update anyway",
        () => act("Updating", () => finishUpdate(stale.opened)),
        { class: "small", title: "Use the files as they are" },
      ),
      button(
        "Cancel",
        () => {
          state.stale = null;
          renderStatus();
        },
        { class: "link" },
      ),
    ]),
  ]);
}

function renderUnsaved(): HTMLElement {
  return el("div", { class: "notice" }, [
    ...state.unsaved.map(({ project, paths }) =>
      el("div", {
        text: `Unsaved in ${getProjectName(project)}: ${paths.join(", ")}`,
      }),
    ),
    el("div", { class: "row" }, [
      button("Save", () => saveProjects(state.unsaved.map((u) => u.project)), {
        class: "small primary",
        title:
          "Commit and push everything there, so the deck records which version it shows",
      }),
    ]),
  ]);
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
  // The hub's needed unless the project's here, or one here can be selected
  const selecting = !state.project || state.picking;
  if (!state.email && !(selecting ? state.localVersion : state.checkout)) {
    app.replaceChildren(renderSignIn());
    renderStatus();
    return;
  }
  const account = el("div", { class: "row top-row" }, [
    el("span", { class: "account muted", text: state.email ?? "" }),
    el("span", { class: "spacer" }),
    state.email
      ? button("Sign out", signOut, { class: "link" })
      : button("Sign in", () => signIn(), {
          class: "link",
          title: "Sign in to the hub, for projects not on this machine",
        }),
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
  // A deck saved in a project belongs to it, so it isn't changed here
  const inProject = Boolean(state.deck?.project);
  const projectRow = el("div", { class: "row top-row" }, [
    el("span", {
      class: "project-name",
      text: getProjectName(project),
      title: state.checkout ?? getProjectName(project),
    }),
    ...(inProject
      ? []
      : [
          button(
            "Change",
            () => {
              state.picking = true;
              render();
            },
            { class: "link" },
          ),
        ]),
    el("span", { class: "spacer" }),
    state.email
      ? button("Sign out", signOut, { class: "link", title: state.email })
      : button("Sign in", () => signIn(), {
          class: "link",
          title: "Sign in to the hub, e.g., for other projects",
        }),
  ]);
  const update = button("Update all", () => updateDeck(), {
    class: "primary",
    title: "Update linked figures, values, and tables in this deck",
  });
  const tabs = el(
    "div",
    { class: "tabs", role: "tablist" },
    (["project", "figures", "values", "tables"] as Tab[]).map((tab) =>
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
      el("div", { id: "selection" }),
      tabs,
    ]),
    panel,
  );
  renderStatus();
  renderSelection();
  const source = getSource(project);
  const files = getFiles(source);
  if (state.tab === "project") {
    renderProject(panel, project);
  } else if (state.tab === "figures") {
    renderFigures(panel, source, files);
  } else if (state.tab === "values") {
    renderValues(panel, source, files);
  } else {
    renderTables(panel, source, files);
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
    el("img", {
      src: `${import.meta.env.BASE_URL}icons/calkit-64.png`,
      alt: "",
    }),
    el("h1", { text: "Calkit" }),
    el("p", {
      text: "Put a project's figures, values, and tables in slides, and keep them up to date.",
    }),
    button(
      "Sign in",
      () =>
        signIn(
          () => cancelled,
          (signingIn) => {
            cancelled = false;
            cancel.hidden = !signingIn;
          },
        ),
      { class: "primary" },
    ),
    cancel,
    button(
      "Create account",
      () =>
        Office.context.ui.openBrowserWindow(
          `${state.client.hub.webUrl}/signup`,
        ),
      { class: "link" },
    ),
    el("p", {
      class: "muted",
      text:
        state.localVersion && state.project
          ? `${getProjectName(state.project)} isn't on this machine.`
          : "Or run 'calkit office link install' to use projects on this machine.",
    }),
    ...(state.localVersion
      ? [
          button(
            "Select another project",
            () => {
              state.picking = true;
              render();
            },
            { class: "link" },
          ),
        ]
      : []),
    el("div", { id: "status" }),
  ]);
}

function signIn(
  isCancelled: () => boolean = () => false,
  onSigningIn: (signingIn: boolean) => void = () => {},
): Promise<void> {
  return act("Approve sign-in in your browser", async () => {
    onSigningIn(true);
    try {
      const user = await state.client.signIn(
        (url) => Office.context.ui.openBrowserWindow(url),
        isCancelled,
      );
      state.email = user.email;
    } finally {
      onSigningIn(false);
    }
    render();
    return "";
  });
}

/** Projects to select from: this machine's, then, if signed in, the hub's. */
function renderProjectPicker(): HTMLElement {
  const search = el("input", {
    type: "search",
    placeholder: "Search projects",
  });
  const select = async (project: LinkProject) => {
    state.project = { owner: project.owner, name: project.name };
    state.picking = false;
    state.recorded = project;
    await state.host.setProject(project);
    await findCheckout();
    render();
  };
  const getItem = (project: LinkProject, title: string | null) =>
    listItem(
      title || project.name,
      getProjectName(project),
      () => void select(project),
    );
  let here: Promise<LocalProject[]> | null = null;
  const sections: HTMLElement[] = [];
  const loads: Array<() => Promise<void>> = [];
  const addSection = (
    label: string,
    getItems: () => Promise<HTMLElement[]>,
  ) => {
    const list = el("div", { class: "list" });
    const message = el("div", { class: "empty", text: "Loading" });
    let nLoads = 0;
    sections.push(
      el("div", { class: "section-label", text: label }),
      message,
      list,
    );
    loads.push(async () => {
      const load = ++nLoads;
      let items: HTMLElement[];
      let empty = "No projects";
      try {
        items = await getItems();
      } catch (e) {
        items = [];
        empty = errorMessage(e);
      }
      // Unless searched for something else since
      if (load === nLoads) {
        message.hidden = items.length > 0;
        message.textContent = empty;
        list.replaceChildren(...items);
      }
    });
  };
  if (state.localVersion) {
    addSection("On this machine", async () => {
      here ??= state.link.listProjects();
      return searchProjects(await here, search.value).map((p) =>
        getItem({ hub: p.hub, owner: p.owner, name: p.name }, p.title),
      );
    });
  }
  if (state.email) {
    const hub = new URL(state.client.hub.webUrl).host.toLowerCase();
    addSection(`On ${hub}`, async () => {
      const found = await state.client.listProjects(search.value.trim());
      const shown = new Set(
        (await (here ?? Promise.resolve([])).catch(() => []))
          .filter((p) => p.hub === hub)
          .map(getProjectName),
      );
      return found
        .map((p) => ({ project: { hub, ...getProjectRef(p) }, title: p.title }))
        .filter((p) => !shown.has(getProjectName(p.project)))
        .map((p) => getItem(p.project, p.title));
    });
  }
  const load = () => loads.forEach((run) => void run());
  search.addEventListener("input", debounce(load));
  load();
  return el("div", { class: "panel" }, [
    el("div", { class: "section-label", text: "Select project" }),
    search,
    ...sections,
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

function insert(
  source: ProjectSource,
  files: ProjectFiles,
  component: Component,
): Promise<void> {
  return act("Inserting", async () => {
    await insertComponent(
      state.host,
      source,
      files,
      withLinkProject(component),
    );
    return `Inserted ${component.path}`;
  });
}

function renderFigures(
  panel: HTMLElement,
  source: ProjectSource,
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
        : source.local && PREVIEW_EXTENSIONS.includes(ext)
        ? getLocalPreview(files, fig)
        : el("div", {
            class: "placeholder",
            text: ext.slice(1).toUpperCase(),
          }),
      el("div", { class: "card-body" }, [
        el("div", { class: "card-title", text: fig.title || fig.path }),
        usable
          ? button(
              "Insert",
              () =>
                insert(source, files, {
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
      const figures = await source.listFigures(search.value.trim());
      message.hidden = figures.length > 0;
      message.textContent = "No figures";
      grid.replaceChildren(...figures.map(card));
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
  source: ProjectSource,
  declared: FileItem[],
  extensions: string[],
): Promise<FileGroups> {
  const unique = [...new Map(declared.map((d) => [d.path, d])).values()];
  const seen = new Set(unique.map((d) => d.path));
  let others: string[] = [];
  try {
    others = (await source.listPaths()).filter(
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
    [
      groups.declared.length ? "Other files" : "Files",
      groups.others.filter(matches),
    ],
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
  source: ProjectSource,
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
      title:
        "Python format spec, e.g., .2f or ,.0f, or .2r for significant figures, or .2m for scientific notation",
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
              button("Insert", () => insert(source, files, component), {
                class: "small",
                title: "Insert as a text box",
                ...(bad ? { disabled: "" } : {}),
              }),
              button(
                "In text",
                () =>
                  act("Inserting", async () =>
                    (await insertInlineValue(
                      state.host,
                      source,
                      files,
                      withLinkProject(component),
                    ))
                      ? "Inserted"
                      : "Filled when Calkit updates or exports the deck",
                  ),
                {
                  class: "small",
                  title: "Insert at the cursor in selected text",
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
      const results = await source.listResults();
      const groups = await listFiles(
        source,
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
  source: ProjectSource,
  files: ProjectFiles,
): void {
  const search = el("input", { type: "search", placeholder: "Search tables" });
  const sections = el("div", { class: "panel-sections" }, [
    el("div", { class: "empty", text: "Loading" }),
  ]);
  panel.replaceChildren(search, sections);
  void (async () => {
    try {
      const tables = await source.listTables();
      const groups = await listFiles(
        source,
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
              insert(source, files, {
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

function getSource(project: ProjectRef): ProjectSource {
  return state.checkout
    ? new LocalSource(state.link, project)
    : new HubSource(state.client, project);
}

function getFiles(source: ProjectSource): ProjectFiles {
  return new ProjectFiles((path) => source.getFile(path));
}

/** Find the project's checkout on this machine, if the link is running. */
async function findCheckout(): Promise<void> {
  state.checkout = null;
  const project = state.project;
  if (!project || !state.localVersion) {
    return;
  }
  if (state.deck?.project === getProjectName(project) && state.deck.root) {
    state.checkout = state.deck.root;
    return;
  }
  try {
    state.checkout = await state.link.getCheckout(project);
  } catch {
    // The hub has it
  }
}

const PREVIEW_EXTENSIONS = [".png", ".jpg", ".jpeg", ".gif"];

/** A figure's preview, read from the checkout, since the hub's has none. */
function getLocalPreview(files: ProjectFiles, fig: Figure): HTMLElement {
  const img = el("img", { alt: fig.title });
  void files.getBytes(fig.path).then(
    (bytes) => {
      const type =
        getExtension(fig.path) === ".gif" ? "image/gif" : "image/png";
      img.src = URL.createObjectURL(new Blob([bytes as BlobPart], { type }));
    },
    () => {
      img.alt = "Not here";
    },
  );
  return img;
}

/**
 * A project as links name it, on the hub its page is on, or the one serving
 * the add-in.
 */
function getLinkProject(project: ProjectRef): LinkProject {
  // One on this machine may be on another hub than the one serving this
  const { recorded, checkout } = state;
  if (
    checkout &&
    recorded?.hub &&
    getProjectName(recorded) === getProjectName(project)
  ) {
    return recorded;
  }
  const page =
    state.deck?.project === getProjectName(project) && state.deck.hub_url
      ? state.deck.hub_url
      : state.client.hub.webUrl;
  return {
    hub: new URL(page).host.toLowerCase(),
    owner: project.owner,
    name: project.name,
  };
}

/** The project that links naming none are to. */
function getHomeProject(): LinkProject | null {
  const { project, recorded } = state;
  if (recorded) {
    // One saved before links named a hub was on the one serving the add-in
    return recorded.hub ? recorded : getLinkProject(recorded);
  }
  return project ? getLinkProject(project) : null;
}

/** Shapes in the deck, or those given, by the project each is from. */
async function openShapes(shapes?: LinkedShape[]): Promise<OpenedShapes> {
  const { linked, bad } = shapes
    ? { linked: shapes, bad: [] }
    : await state.host.findLinkedShapes();
  const project = state.project;
  const origins = {
    current: project
      ? { project: getLinkProject(project), source: getSource(project) }
      : null,
    link: state.localVersion ? state.link : null,
    client: state.client,
  };
  const groups = await groupByProject(
    linked,
    getHomeProject(),
    (linkProject, recorded) => openProject(origins, linkProject, recorded),
  );
  const nLocked = linked.filter((s) => s.component.rev).length;
  return { groups, bad, nLocked, only: shapes };
}

/** A component linked to the deck's project, so links lead back to it. */
function withLinkProject(component: Component): Component {
  return state.project
    ? { ...component, project: getLinkProject(state.project) }
    : component;
}

function getHubUrl(project: ProjectRef): string {
  return (
    state.deck?.hub_url ||
    `${state.client.hub.webUrl}/${encodeURIComponent(
      project.owner,
    )}/${encodeURIComponent(project.name)}`
  );
}

/** Run a job here, e.g., the pipeline, showing what it's doing. */
async function runJob(
  project: ProjectRef,
  kind: JobKind,
  running: string,
  params: Record<string, unknown> = {},
): Promise<Job> {
  const job = await state.link.startJob(project, kind, params);
  return state.link.waitForJob(job, (j) =>
    setStatus(getJobLine(j) ? `${running}: ${getJobLine(j)}` : running),
  );
}

/**
 * Bring what the deck shows, or only the shapes given, up to date, each from
 * its own project, asking first if any of it is out of date there.
 */
async function updateDeck(shapes?: LinkedShape[]): Promise<void> {
  await act("Checking for changes", async () => {
    const opened = await openShapes(shapes);
    const { stale, errors } = await findStale(opened.groups);
    if (stale.length) {
      state.stale = { groups: stale, opened };
      setStatus("", errors);
      return;
    }
    await finishUpdate(opened, errors);
  });
  refreshLocal();
}

async function finishUpdate(
  { groups, bad, nLocked }: OpenedShapes,
  errors: string[] = [],
): Promise<void> {
  setStatus("Updating");
  const report = await updateGroups(state.host, groups, bad);
  state.unsaved = report.uncommitted.flatMap(({ group, paths }) =>
    group.source?.local ? [{ project: group.source.project, paths }] : [],
  );
  setStatus(
    `Updated ${report.nUpdated} of ${report.nLinked}` +
      (nLocked ? `, and ${nLocked} locked` : ""),
    [...errors, ...report.errors],
  );
  shapeStatuses.clear();
  await refreshSelection();
}

/**
 * Run stages in each project here, then update the deck, or only the shapes
 * given, leaving what's from a project whose run failed as it is.
 */
async function runAndUpdate(
  runs: ProjectRun[],
  only?: LinkedShape[],
): Promise<void> {
  await act("Running", async () => {
    const errors: string[] = [];
    const failed = new Set<string>();
    for (const { project, stages } of runs) {
      const name = getProjectName(project);
      try {
        const running = runs.length > 1 ? `Running ${name}` : "Running";
        await runJob(project, "run", running, { sync: false, stages });
      } catch (e) {
        failed.add(name);
        errors.push(`${name} left as is: ${errorMessage(e)}`);
      }
    }
    // Read again, since running changed the files
    const opened = await openShapes(only);
    await finishUpdate(
      {
        ...opened,
        groups: opened.groups.filter((g) => !failed.has(g.label)),
      },
      errors,
    );
  });
  refreshLocal();
}

/** Save projects, then record the commits that have what the deck shows. */
async function saveProjects(projects: ProjectRef[]): Promise<void> {
  await act("Saving", async () => {
    const errors: string[] = [];
    for (const project of projects) {
      try {
        await runJob(project, "save", "Saving", {
          message: "Save from PowerPoint",
        });
      } catch (e) {
        errors.push(`${getProjectName(project)}: ${errorMessage(e)}`);
      }
    }
    // One that failed to push can still have been committed
    const names = projects.map(getProjectName);
    const opened = await openShapes();
    await finishUpdate(
      {
        ...opened,
        bad: [],
        groups: opened.groups.filter((g) => names.includes(g.label)),
      },
      errors,
    );
    setStatus(errors.length ? "" : "Saved", state.errors);
  });
  refreshLocal();
}

function section(label: string, children: Array<Node | string>): HTMLElement {
  return el("div", { class: "section" }, [
    el("div", { class: "section-label", text: label }),
    ...children,
  ]);
}

function renderProject(panel: HTMLElement, project: ProjectRef): void {
  const link = state.link;
  const actions = el("div", { class: "row wrap" }, [
    ...(state.checkout
      ? [
          button(
            "Open in VS Code",
            () =>
              act("Opening", async () => {
                await link.open(project);
                return "";
              }),
            { class: "small" },
          ),
        ]
      : []),
    button(
      "Open on Calkit",
      () => Office.context.ui.openBrowserWindow(getHubUrl(project)),
      { class: "small" },
    ),
  ]);
  const children: HTMLElement[] = [actions];
  if (!state.localVersion) {
    children.push(
      el("div", {
        class: "notice",
        text: "Run 'calkit office link install' to open, run, and save this project from here.",
      }),
    );
    panel.replaceChildren(...children);
    return;
  }
  if (!state.checkout) {
    children.push(
      el("div", {
        class: "notice",
        text: `Not on this machine; clone it with 'calkit clone ${getProjectName(
          project,
        )}'.`,
      }),
    );
    panel.replaceChildren(...children);
    return;
  }
  const pipeline = el("div", { class: "empty", text: "Loading" });
  const changes = el("div", { class: "empty", text: "Loading" });
  children.push(
    el("div", { class: "path mono", text: state.checkout }),
    section("Pipeline", [pipeline]),
    section("Changes", [changes]),
    section("This deck", [renderDeck(project)]),
    section("Components", [renderFindComponents(project)]),
  );
  panel.replaceChildren(...children);
  // Those behind what the deck shows, which are all that running from here
  // needs to run
  const behind = openShapes()
    .then(({ groups }) =>
      findStale(groups.filter((g) => g.label === getProjectName(project))),
    )
    .then(({ stale }) => stale.flatMap((s) => s.stages))
    .catch(() => []);
  void Promise.all([link.getPipeline(project), behind]).then(
    ([p, stages]) => pipeline.replaceWith(renderPipeline(project, p, stages)),
    (e) =>
      pipeline.replaceWith(
        el("div", { class: "error", text: errorMessage(e) }),
      ),
  );
  void link.getStatus(project).then(
    (s) => changes.replaceWith(renderChanges(project, s)),
    (e) =>
      changes.replaceWith(el("div", { class: "error", text: errorMessage(e) })),
  );
}

function renderPipeline(
  project: ProjectRef,
  pipeline: Pipeline,
  behind: string[],
): HTMLElement {
  if (pipeline.error) {
    return el("div", { class: "error", text: pipeline.error });
  }
  const stale = pipeline.ck_stages.filter((name) =>
    ["stale", "not-run"].includes(pipeline.stage_statuses[name]?.status),
  );
  if (!pipeline.ck_stages.length) {
    return el("div", { class: "empty", text: "No stages" });
  }
  if (!stale.length) {
    return el("div", { class: "row" }, [
      el("span", { class: "ok", text: "Up to date" }),
    ]);
  }
  return el("div", { class: "list" }, [
    el("div", { class: "list-item" }, [
      el("span", { class: "text" }, [
        el("span", {
          class: "title warn",
          text: `${stale.length} out of date`,
        }),
        el("span", { class: "path mono", text: stale.join(", ") }),
        ...(behind.length
          ? []
          : [el("span", { class: "path", text: "None behind this deck" })]),
      ]),
      ...(behind.length
        ? [
            button(
              "Run & update",
              () => runAndUpdate([{ project, stages: behind }]),
              {
                class: "small primary",
                title: `Run ${behind.join(", ")}, then update this deck`,
              },
            ),
          ]
        : []),
    ]),
  ]);
}

function renderChanges(
  project: ProjectRef,
  status: CheckoutStatus | null,
): HTMLElement {
  const files = status?.unsaved_files ?? [];
  const n = status?.n_unsaved_files ?? files.length;
  const ahead = status?.commits_ahead ?? 0;
  if (!n && !ahead) {
    return el("div", { class: "row" }, [
      el("span", { class: "ok", text: "Saved" }),
    ]);
  }
  const shown = files.slice(0, 6);
  const more = n - shown.length;
  return el("div", { class: "list" }, [
    el("div", { class: "list-item" }, [
      el("span", { class: "text" }, [
        el("span", {
          class: "title",
          text: n
            ? `${n} unsaved ${n === 1 ? "file" : "files"}`
            : `${ahead} ${ahead === 1 ? "commit" : "commits"} to push`,
        }),
        ...shown.map((f) => el("span", { class: "path mono", text: f })),
        ...(more > 0
          ? [el("span", { class: "path", text: `and ${more} more` })]
          : []),
      ]),
      button("Save", () => saveProjects([project]), {
        class: "small primary",
        title: "Commit and push everything; save the deck in PowerPoint first",
      }),
    ]),
  ]);
}

function renderDeck(project: ProjectRef): HTMLElement {
  const deck = state.deck;
  if (!deck?.local) {
    return el("div", {
      class: "empty",
      text: "Save this deck in the project's folder to export it with the pipeline.",
    });
  }
  if (deck.project !== getProjectName(project) || !deck.rel_path) {
    return el("div", {
      class: "empty",
      text: "This deck isn't in the project's folder.",
    });
  }
  const relPath = deck.rel_path;
  const stages = deck.export_stages ?? [];
  const output = relPath.replace(/\.[^./]+$/, ".pdf");
  return el("div", { class: "list" }, [
    el("div", { class: "list-item" }, [
      el("span", { class: "text" }, [
        el("span", { class: "title mono", text: relPath }),
        el("span", {
          class: "path",
          text: stages.length
            ? `Exported by ${stages.join(", ")}`
            : "Not exported by the pipeline",
        }),
      ]),
      stages.length
        ? button("Run & update", () => runAndUpdate([{ project, stages }]), {
            class: "small",
            title: "Update this deck, then export it",
          })
        : button(
            "Add to pipeline",
            () =>
              act("Adding", async () => {
                const added = await state.link.addExportStage(project, relPath);
                await refreshDeck();
                render();
                return `Added ${added.name}, exporting ${added.output}`;
              }),
            {
              class: "small primary",
              title: `Export ${output} as the pipeline runs`,
            },
          ),
    ]),
  ]);
}

/** What a component is, as the selection shows it. */
function describeComponent(component: Component): string {
  const label = getLabel(component);
  return component.key ? `${label} › ${component.key}` : label;
}

/**
 * Finding what the deck already shows from the project, e.g., a plot
 * pasted in, so it can be linked rather than put in again.
 */
function renderFindComponents(project: ProjectRef): HTMLElement {
  const found = el("div");
  const find = button(
    "Find components",
    () =>
      act("Finding", async () => {
        const content = await state.host.getContent();
        const suggestions = await state.link.findComponents(project, content);
        renderSuggestions(suggestions, found);
        return suggestions.length
          ? `Found ${suggestions.length}`
          : "Nothing else matches the project";
      }),
    {
      class: "small",
      title: "Find pictures, tables, and numbers matching the project's files",
    },
  );
  return el("div", {}, [el("div", { class: "row" }, [find]), found]);
}

/** Matches to pick from, each that matches only one file picked already. */
function renderSuggestions(
  suggestions: LinkSuggestion[],
  node: HTMLElement,
): void {
  if (!suggestions.length) {
    node.replaceChildren();
    return;
  }
  const rows = suggestions.map((s) => {
    const check = el("input", { type: "checkbox" });
    check.checked = s.candidates.length === 1;
    const where = `slide ${s.slide}, ${s.shape}`;
    const text = [
      el("span", {
        class: "title",
        text: s.text === null ? where : `'${s.text}' on ${where}`,
      }),
    ];
    let pick: HTMLSelectElement | null = null;
    if (s.candidates.length === 1) {
      text.push(
        el("span", {
          class: "path mono",
          text: describeComponent(s.candidates[0]),
        }),
      );
    } else {
      const select = el("select", {}, [
        el("option", { value: "", text: "Select one" }),
        ...s.candidates.map((c, i) =>
          el("option", { value: String(i), text: describeComponent(c) }),
        ),
      ]);
      select.addEventListener("change", () => {
        check.checked = select.value !== "";
      });
      text.push(select);
      pick = select;
    }
    const row = el("label", { class: "list-item" }, [
      check,
      el("span", { class: "text" }, text),
    ]);
    return { s, check, pick, row };
  });
  const link = button(
    "Connect",
    () =>
      act("Connecting", async () => {
        let n = 0;
        // Connecting a shape can rename it, so the last of those with one
        // name goes first, leaving the others' places among them as found
        const lastFirst = [...rows].sort((a, b) => b.s.index - a.s.index);
        for (const { s, check, pick } of lastFirst) {
          if (!check.checked || pick?.value === "") {
            continue;
          }
          const component = s.candidates[pick ? Number(pick.value) : 0];
          await state.host.linkShape(
            { slideNumber: s.slide, name: s.shape, index: s.index },
            getTag(withLinkProject(component)),
            s.start === null
              ? undefined
              : { text: s.text ?? "", start: s.start },
          );
          n += 1;
        }
        node.replaceChildren();
        await refreshSelection();
        return `Connected ${n}`;
      }),
    { class: "small primary", title: "Connect the ones checked" },
  );
  node.replaceChildren(
    el(
      "div",
      { class: "list" },
      rows.map((r) => r.row),
    ),
    el("div", { class: "row" }, [link]),
  );
}

/** What's known about what a shape shows, in its own project. */
interface ShapeStatus {
  group: ProjectGroup;
  provenance: Provenance;
  newer: boolean | null;
}

const shapeStatuses = new Map<string, Promise<ShapeStatus>>();

function getShapeStatus(shape: LinkedShape): Promise<ShapeStatus> {
  const key = `${shape.tag} ${shape.source?.sha256 ?? ""}`;
  let found = shapeStatuses.get(key);
  if (!found) {
    // The first since something could have changed
    const fresh = !shapeStatuses.size;
    found = (async () => {
      const [group] = (await openShapes([shape])).groups;
      const { source, files } = group;
      if (!source || !files) {
        throw new Error(`${group.label}: ${group.error}`);
      }
      // A named one's file is the one its name stands for
      const { path } = await files.resolve(shape.component);
      const provenance = await source.getProvenance(path, fresh);
      const newer =
        provenance.exists === false ? null : await hasNewer(files, shape);
      return { group, provenance, newer };
    })();
    shapeStatuses.set(key, found);
  }
  return found;
}

/** Which version of its file a shape shows. */
function describeVersion({ component, source }: LinkedShape): string {
  if (component.rev) {
    return `Locked to ${component.rev}`;
  }
  if (!source) {
    return "Version not recorded";
  }
  if (!source.commit) {
    return "Version not in Git";
  }
  return (
    `Version ${source.commit.slice(0, 7)}` +
    (source.dirty ? " with unsaved changes" : "")
  );
}

/** What's selected in the deck, where it's from, and what to do with it. */
function renderSelection(): void {
  const node = document.getElementById("selection");
  if (!node) {
    return;
  }
  const shape = state.selection[0];
  if (!shape) {
    node.replaceChildren();
    return;
  }
  const { component } = shape;
  const linked = component.project ?? getHomeProject();
  const here = state.project && getProjectName(state.project);
  const from = linked && getProjectName(linked) !== here ? linked : null;
  const version = el("span", { class: "path", text: describeVersion(shape) });
  const detail = el("span", { class: "path" });
  const edit = button("Edit source", () => {}, { class: "small", hidden: "" });
  const run = button("Run & update", () => {}, { class: "small", hidden: "" });
  const update = button("Update", () => updateDeck([shape]), {
    class: "small",
  });
  node.replaceChildren(
    el("div", { class: "selected" }, [
      el("span", { class: "text" }, [
        el("span", {
          class: "title mono",
          text: describeComponent(component),
        }),
        ...(from
          ? [
              el("span", {
                class: "path",
                text: `From ${getProjectName(from)}`,
              }),
            ]
          : []),
        version,
        detail,
      ]),
      ...(component.rev
        ? []
        : [el("div", { class: "actions" }, [edit, run, update])]),
    ]),
  );
  if (component.rev) {
    return;
  }
  void getShapeStatus(shape).then(
    ({ group, provenance, newer }) => {
      const { stage, source, exists } = provenance;
      const stages = getStaleStages(provenance);
      const project = group.source!.project;
      const isLocal = group.source!.local;
      if (newer) {
        version.textContent += " · newer version available";
        version.classList.add("warn");
        update.classList.toggle("primary", !stages.length);
      }
      if (exists === false) {
        detail.textContent = "Missing from the project";
      } else if (stage) {
        detail.textContent =
          `Made by ${stage}` + (stages.length ? " · out of date" : "");
        detail.classList.toggle("warn", stages.length > 0);
      } else {
        detail.textContent = "Not made by the pipeline";
      }
      if (source && isLocal) {
        edit.hidden = false;
        edit.title = `Open ${source}`;
        edit.onclick = () =>
          void act("Opening", async () => {
            if (provenance.stage_app) {
              await state.link.openInApp(project, source);
            } else {
              await state.link.open(project, source);
            }
            return `Opened ${source}; come back here to update`;
          });
      }
      if (stages.length && isLocal) {
        run.hidden = false;
        run.classList.add("primary");
        run.title = `Run ${stages.join(", ")}, then update`;
        run.onclick = () => void runAndUpdate([{ project, stages }], [shape]);
      }
    },
    (e) => {
      detail.textContent = errorMessage(e);
    },
  );
}

async function refreshSelection(): Promise<void> {
  try {
    state.selection = await state.host.getSelectedLinks();
  } catch {
    state.selection = [];
  }
  renderSelection();
}

async function refreshDeck(): Promise<void> {
  const url = state.host.getDocumentUrl();
  if (!state.localVersion || !url) {
    state.deck = null;
    return;
  }
  try {
    state.deck = await state.link.getDeck(url);
  } catch {
    state.deck = null;
  }
}

/** Whether the project a deck names is the one here, e.g., renamed since. */
async function isFromHere(
  here: ProjectRef,
  saved: LinkProject,
): Promise<boolean> {
  try {
    const { linked } = await state.host.findLinkedShapes();
    const sources = linked.flatMap(({ component, source }) =>
      source &&
      (!component.project ||
        getProjectUri(component.project) === getProjectUri(saved))
        ? [source]
        : [],
    );
    return await state.link.isFromProject(here, saved, sources);
  } catch {
    return false;
  }
}

/**
 * Look again at what's here, e.g., on coming back from editing a script or
 * another deck, so what's out of date shows.
 */
function refreshLocal(): void {
  shapeStatuses.clear();
  if (state.tab === "project" && !state.busy) {
    render();
  } else {
    renderSelection();
  }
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

Office.onReady(async (info) => {
  // PowerPoint on a Mac puts its add-in menu over the pane's top right
  document.body.classList.toggle(
    "mac",
    info.host !== null && info.platform === Office.PlatformType.Mac,
  );
  applyTheme();
  window
    .matchMedia("(prefers-color-scheme: dark)")
    .addEventListener("change", applyTheme);
  const client = new HubClient(
    getServingHub(
      window.location,
      import.meta.env.VITE_API_URL,
      import.meta.env.VITE_HUB_URL,
    ),
    window.localStorage,
  );
  const host = new PowerPointHost();
  state = {
    client,
    host,
    link: new LocalLink(),
    localVersion: null,
    deck: null,
    email: null,
    project: null,
    recorded: null,
    checkout: null,
    selection: [],
    picking: false,
    tab: "project",
    status: "",
    errors: [],
    stale: null,
    unsaved: [],
    busy: false,
  };
  if (host.getMissingSupport()) {
    render();
    return;
  }
  state.localVersion = await state.link.ping();
  await refreshDeck();
  const deckProject = parseProjectName(state.deck?.project);
  try {
    state.recorded = await host.getProject();
  } catch {
    // E.g., properties a version of PowerPoint can't read
  }
  const saved = state.recorded;
  state.project =
    deckProject ?? (saved ? { owner: saved.owner, name: saved.name } : null);
  // A deck saved in a project says so, for anyone reading it elsewhere,
  // unless it's from another, whose files links naming no project are to
  if (deckProject) {
    const here = getLinkProject(deckProject);
    const isHere =
      !saved?.hub ||
      getProjectUri(saved) === getProjectUri(here) ||
      (await isFromHere(deckProject, saved));
    if (isHere) {
      state.recorded = here;
      if (!saved || getProjectUri(saved) !== getProjectUri(here)) {
        void host.setProject(here).catch(() => {});
      }
    }
  }
  await findCheckout();
  if (client.signedIn) {
    try {
      state.email = (await client.getUser()).email;
    } catch (e) {
      if (!(e instanceof NotSignedInError)) {
        state.errors = [errorMessage(e)];
      }
    }
  }
  host.onSelectionChanged(debounce(() => void refreshSelection(), 150));
  window.addEventListener("focus", () => {
    void refreshDeck().then(refreshLocal);
  });
  render();
  void refreshSelection();
});
