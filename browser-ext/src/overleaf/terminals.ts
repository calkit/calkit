/**
 * Terminals over Overleaf, each a window with a shell in the project's
 * folder on this machine, their list in the Calkit sidebar, and tabs at the
 * page's bottom for those minimized.
 */
import { send } from "../core/messages";
import { type OverleafLinkPublic } from "../core/types";
import { el, STYLES } from "../core/ui";

interface TerminalSession {
  n: number;
  /** Its shell's ID on this machine, once it's started. */
  shell: string | null;
  /** What it's been named, or empty to go by its number. */
  name: string;
  /** What's running in front, e.g., "claude" or "zsh". */
  program: string | null;
  host: HTMLElement;
  frame: HTMLIFrameElement;
  nameInput: HTMLInputElement;
  programLabel: HTMLElement;
  /** Its row in the sidebar's list, and its tab while minimized. */
  row: HTMLElement;
  tab: HTMLElement;
  /** Shown, minimized to a tab, or closed with its shell still running. */
  view: "open" | "minimized" | "hidden";
  busy: boolean;
  bell: boolean;
  exited: boolean;
  idleTimer?: number;
}

// About 80 by 24 characters, as a terminal usually opens
const WIDTH_PX = 660;
const HEIGHT_PX = 440;
// How far each new window sits from the last, so none hides another
const CASCADE_PX = 28;
// Long enough between bursts of output that a working agent reads as busy
const IDLE_MS = 2000;
// How long closing waits for the shell to end before taking the window away
const CLOSE_WAIT_MS = 3000;
// Above Overleaf's own layers, with room to raise one window over another
let topZ = 2147400000;
let nOpened = 0;
const sessions: TerminalSession[] = [];
// Kept, rather than redrawn, as terminals change, since a click whose
// button is replaced between press and release is lost
let list: { element: HTMLElement; rows: HTMLElement } | null = null;
let listLink: OverleafLinkPublic | null = null;
// The projects whose running shells have been shown again on this page
const restored = new Set<string>();
let tabBar: HTMLElement | null = null;

const WINDOW_STYLES = `
  .window {
    display: flex; flex-direction: column; height: 100%;
    background: var(--ck-bg); border-radius: 8px; overflow: hidden;
    box-shadow: 0 12px 40px rgba(0, 0, 0, 0.35);
    border: 1px solid var(--ck-border);
  }
  .header { cursor: move; padding: 4px 6px 4px 8px; }
  .header input {
    field-sizing: content; width: auto; min-width: 4em; max-width: 20em;
    padding: 1px 4px; border: 1px solid transparent;
    background: transparent; color: #ffffff; font-weight: 600;
    font-size: 13px;
  }
  .header input::placeholder { color: rgba(255, 255, 255, 0.9); }
  .header input:hover, .header input:focus {
    border-color: rgba(255, 255, 255, 0.5); outline: none;
  }
  .header .program { font-weight: 400; opacity: 0.85; font-size: 12px; }
  .frame { flex: 1; min-height: 0; border: 0; width: 100%; }
  .grip {
    position: absolute; right: 0; bottom: 0; width: 14px; height: 14px;
    cursor: nwse-resize;
  }
`;

/** Styles for the sidebar's list of terminals, with the rail's own. */
export const TERMINAL_LIST_STYLES = `
  .terminal .grow { flex: 1; }
  .terminal .close {
    flex: none; border: 0; background: none; color: var(--ck-dim);
    cursor: pointer; border-radius: 4px; padding: 0 4px; font-size: 14px;
  }
  .terminal .close:hover { color: var(--ck-fg); background: var(--ck-border); }
  .dot.busy { animation: ck-pulse 1s ease-in-out infinite; }
  .dot.bell { background: var(--ck-warning); }
  @keyframes ck-pulse { 50% { opacity: 0.3; } }
`;

const TAB_STYLES = `
  .tabs { display: flex; gap: 4px; }
  .tab {
    display: flex; align-items: center; gap: 6px; max-width: 14em;
    padding: 4px 10px; border: 0; border-radius: 6px 6px 0 0;
    background: var(--ck-main); color: #ffffff; font-weight: 600;
    cursor: pointer; box-shadow: 0 -2px 8px rgba(0, 0, 0, 0.15);
  }
  .tab:hover { background: var(--ck-main-hover); }
  .tab .label { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .tab .dot {
    width: 8px; height: 8px; border-radius: 50%; flex: none;
    background: rgba(255, 255, 255, 0.6);
  }
  .tab .dot.busy, .tab .dot.bell { background: #ffffff; }
  .tab .dot.bell { background: var(--ck-warning); }
`;

/** What a terminal goes by in its window and the sidebar. */
function getSessionName(session: TerminalSession): string {
  return session.name || `Terminal ${session.n}`;
}

/** Put a terminal's window above the others. */
function raise(session: TerminalSession): void {
  topZ += 1;
  session.host.style.zIndex = String(topZ);
}

/**
 * Follow the pointer from a press on a window's header or grip, with the
 * terminals' frames ignoring it meanwhile, since a frame would take the
 * moves it passes over.
 */
function track(
  event: PointerEvent,
  onMove: (dx: number, dy: number) => void,
): void {
  const startX = event.clientX;
  const startY = event.clientY;
  const setFramesIgnore = (ignore: boolean) => {
    for (const s of sessions) {
      s.frame.style.pointerEvents = ignore ? "none" : "";
    }
  };
  setFramesIgnore(true);
  const move = (e: PointerEvent) =>
    onMove(e.clientX - startX, e.clientY - startY);
  const up = () => {
    setFramesIgnore(false);
    document.removeEventListener("pointermove", move);
    document.removeEventListener("pointerup", up);
  };
  document.addEventListener("pointermove", move);
  document.addEventListener("pointerup", up);
  event.preventDefault();
}

/**
 * Open a terminal in the project's folder on this machine, as a window
 * over Overleaf that can be moved, resized, minimized to a tab, or closed
 * with its shell still running, with a command typed in, if given, for
 * Enter to run, e.g., an agent's prompt.
 *
 * A shell already running, e.g., from before the page reloaded, is shown
 * again instead, minimized, under the name it had.
 */
export function openTerminal(
  link: OverleafLinkPublic,
  command?: string,
  running?: { id: string; name: string },
): void {
  if (sessions.length === 0) {
    window.addEventListener("message", onTerminalMessage);
  }
  nOpened += 1;
  const offset = ((nOpened - 1) % 5) * CASCADE_PX;
  const host = el("div", { class: "calkit-terminal" });
  Object.assign(host.style, {
    position: "fixed",
    right: `${24 + offset}px`,
    bottom: `${40 + offset}px`,
    width: `${Math.min(WIDTH_PX, window.innerWidth - 48)}px`,
    height: `${Math.min(HEIGHT_PX, window.innerHeight - 64)}px`,
  });
  const query = new URLSearchParams({
    project: `${link.project_owner_name}/${link.project_name}`,
    parent: window.location.origin,
  });
  if (command) {
    query.set("command", command);
  }
  if (running) {
    query.set("shell", running.id);
  }
  const frame = el("iframe", { class: "frame" });
  frame.src = `${chrome.runtime.getURL("terminal.html")}?${query}`;
  const nameInput = el("input", { type: "text", title: "Rename" });
  const session: TerminalSession = {
    n: nOpened,
    shell: running?.id ?? null,
    name: running?.name ?? "",
    program: null,
    host,
    frame,
    nameInput,
    programLabel: el("span", { class: "program" }),
    row: el("div", { class: "item terminal" }),
    tab: el("button", { class: "tab", title: "Show" }),
    view: "open",
    busy: false,
    bell: false,
    exited: false,
  };
  nameInput.value = session.name;
  nameInput.placeholder = `Terminal ${session.n}`;
  nameInput.addEventListener("input", () => {
    session.name = nameInput.value.trim();
    updateSession(session);
  });
  // Kept with its shell, for when it's shown again
  nameInput.addEventListener(
    "change",
    () =>
      frame.contentWindow?.postMessage(
        { calkit: "terminal", do: "rename", name: session.name },
        chrome.runtime.getURL("").replace(/\/$/, ""),
      ),
  );
  nameInput.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === "Escape") {
      frame.focus();
    }
  });
  const header = el("div", { class: "header" }, [
    nameInput,
    session.programLabel,
    el("span", { class: "spacer" }),
    el("button", {
      text: "–",
      title: "Minimize",
      onClick: () => setView(session, "minimized"),
    }),
    el("button", {
      text: "×",
      title: "Close, keep running",
      onClick: () =>
        session.exited ? endTerminal(session) : setView(session, "hidden"),
    }),
  ]);
  header.addEventListener("pointerdown", (event) => {
    raise(session);
    if ((event.target as HTMLElement).closest("input, button")) {
      return;
    }
    // Placed by its corner from here on, wherever it was put to start
    const rect = host.getBoundingClientRect();
    Object.assign(host.style, { right: "auto", bottom: "auto" });
    track(event, (dx, dy) => {
      host.style.left = `${Math.max(0, rect.left + dx)}px`;
      host.style.top = `${Math.max(0, rect.top + dy)}px`;
    });
  });
  const grip = el("div", { class: "grip", title: "Resize" });
  grip.addEventListener("pointerdown", (event) => {
    raise(session);
    const rect = host.getBoundingClientRect();
    Object.assign(host.style, {
      left: `${rect.left}px`,
      top: `${rect.top}px`,
      right: "auto",
      bottom: "auto",
    });
    track(event, (dx, dy) => {
      host.style.width = `${Math.max(320, rect.width + dx)}px`;
      host.style.height = `${Math.max(160, rect.height + dy)}px`;
    });
  });
  frame.addEventListener("focus", () => raise(session));
  frame.addEventListener("load", () => frame.focus());
  const root = host.attachShadow({ mode: "open" });
  const style = document.createElement("style");
  style.textContent = STYLES + WINDOW_STYLES;
  root.append(style, el("div", { class: "window" }, [header, frame]), grip);
  // Its row and tab, made once and updated in place
  session.row.append(
    el("span", { class: "dot" }),
    el("button", {
      class: "link grow",
      onClick: () => setView(session, "open"),
    }),
    el("span", { class: "dim small" }),
    el("button", {
      class: "close",
      text: "×",
      title: "End",
      onClick: () => endTerminal(session),
    }),
  );
  session.tab.append(
    el("span", { class: "dot" }),
    el("span", { class: "label" }),
  );
  session.tab.addEventListener("click", () => setView(session, "open"));
  getTabBar().append(session.tab);
  list?.rows.append(session.row);
  raise(session);
  document.body.append(host);
  sessions.push(session);
  if (running) {
    setView(session, "minimized");
  } else {
    updateSession(session);
  }
}

/**
 * Open a terminal with an agent's prompt typed in, for Enter to run, so
 * it can be read, and changed, first.
 */
export function askAgent(link: OverleafLinkPublic, prompt: string): void {
  // Single quoted, so the shell leaves a TeX command or a $ in it alone
  openTerminal(link, `claude '${prompt.replace(/'/g, "'\\''")}'`);
}

/** Show a terminal, minimize it to a tab, or close it, keeping it running. */
function setView(
  session: TerminalSession,
  view: TerminalSession["view"],
): void {
  session.view = view;
  session.host.style.display = view === "open" ? "" : "none";
  if (view === "open") {
    session.bell = false;
    raise(session);
    session.frame.focus();
  }
  updateSession(session);
}

/** End a terminal's shell, then take its window away. */
function endTerminal(session: TerminalSession): void {
  const index = sessions.indexOf(session);
  if (index < 0) {
    return;
  }
  sessions.splice(index, 1);
  session.row.remove();
  session.tab.remove();
  session.host.style.display = "none";
  const remove = () => session.host.remove();
  const timer = window.setTimeout(remove, CLOSE_WAIT_MS);
  window.addEventListener("message", function onClosed(event) {
    if (
      event.source === session.frame.contentWindow &&
      event.data?.calkit === "terminal" &&
      event.data.state === "closed"
    ) {
      window.removeEventListener("message", onClosed);
      window.clearTimeout(timer);
      remove();
    }
  });
  session.frame.contentWindow?.postMessage(
    { calkit: "terminal", do: "close" },
    // The extension's own origin, which its pages are served from
    chrome.runtime.getURL("").replace(/\/$/, ""),
  );
}

/** Keep each terminal's state up to date with what its shell does. */
function onTerminalMessage(event: MessageEvent): void {
  const session = sessions.find((s) => s.frame.contentWindow === event.source);
  const state = event.data?.calkit === "terminal" ? event.data.state : null;
  if (!session || !state) {
    return;
  }
  if (state === "opened") {
    session.shell =
      typeof event.data.shell === "string" ? event.data.shell : null;
  } else if (state === "output") {
    session.busy = true;
    window.clearTimeout(session.idleTimer);
    session.idleTimer = window.setTimeout(() => {
      session.busy = false;
      updateSession(session);
    }, IDLE_MS);
  } else if (state === "bell") {
    session.bell = session.view !== "open";
  } else if (state === "program") {
    session.program =
      typeof event.data.program === "string" ? event.data.program : null;
  } else if (state === "exited") {
    session.exited = true;
    session.busy = false;
  }
  updateSession(session);
}

/** Show a terminal's name and state in its window, row, and tab. */
function updateSession(session: TerminalSession): void {
  const name = getSessionName(session);
  const running = session.exited ? "exited" : session.program ?? "";
  const dot = `dot ${
    session.exited
      ? "unknown"
      : session.bell
      ? "bell"
      : session.busy
      ? "busy"
      : ""
  }`;
  session.programLabel.textContent = running;
  const [rowDot, rowName, rowProgram, rowEnd] = session.row.children;
  rowDot.className = dot;
  rowName.textContent = name;
  (rowName as HTMLElement).title =
    session.view === "open" ? "Bring to front" : "Show";
  rowProgram.textContent = running;
  (rowEnd as HTMLElement).title = session.exited ? "Close" : "End";
  const [tabDot, tabLabel] = session.tab.children;
  tabDot.className = dot;
  tabLabel.textContent = running ? `${name} · ${running}` : name;
  session.tab.style.display = session.view === "minimized" ? "" : "none";
  if (session.view === "minimized" && tabBar) {
    // Past Overleaf's rail on the left, away from the Calkit badge at the
    // right, which may have moved since
    const rail = document.querySelector(".ide-rail-tab-link");
    tabBar.style.left = `${(rail?.getBoundingClientRect().right ?? 0) + 16}px`;
  }
}

/** The bar at the page's bottom left holding minimized terminals' tabs. */
function getTabBar(): HTMLElement {
  if (tabBar?.isConnected) {
    return tabBar.shadowRoot?.querySelector(".tabs") as HTMLElement;
  }
  tabBar = el("div", { class: "calkit-terminal-tabs" });
  Object.assign(tabBar.style, {
    position: "fixed",
    left: "16px",
    bottom: "0",
    zIndex: "2147399999",
  });
  const style = document.createElement("style");
  style.textContent = STYLES + TERMINAL_LIST_STYLES + TAB_STYLES;
  const tabs = el("div", { class: "tabs" });
  tabBar.attachShadow({ mode: "open" }).append(style, tabs);
  document.body.append(tabBar);
  return tabs;
}

/**
 * The sidebar's list of terminals, each shown again from its name, with
 * what's running in it, × to end it, and a way to open another.
 *
 * It's one element, kept across the sidebar's redraws, with a row for each
 * terminal updated in place.
 */
export function renderTerminalList(link: OverleafLinkPublic): HTMLElement {
  // Show the project's shells still running on this machine again, each
  // minimized, e.g., after the page reloaded, which ended their terminals
  // but not them
  const restoreTerminals = async (): Promise<void> => {
    const project = `${link.project_owner_name}/${link.project_name}`;
    if (restored.has(project)) {
      return;
    }
    restored.add(project);
    const asked = Date.now();
    const shells = await send({ type: "local.shells", project }).catch(
      () => [],
    );
    for (const { id, name, created } of shells) {
      // Not one opened here since, whose terminal hasn't said which it is
      const openedSince = created !== null && Date.parse(created) >= asked;
      if (!openedSince && !sessions.some((s) => s.shell === id)) {
        openTerminal(link, undefined, { id, name });
      }
    }
  };
  listLink = link;
  void restoreTerminals();
  if (!list) {
    const rows = el("div");
    for (const session of sessions) {
      rows.append(session.row);
    }
    const newButton = el("button", {
      class: "action secondary",
      text: "New terminal",
      onClick: () => listLink && openTerminal(listLink),
    });
    list = {
      element: el("div", {}, [
        el("h3", { text: "Terminals" }),
        rows,
        el("div", { class: "actions" }, [newButton]),
      ]),
      rows,
    };
  }
  const newButton = list.element.querySelector("button.action") as HTMLElement;
  newButton.title = `Shell in ${link.local_path ?? "project"}`;
  return list.element;
}
