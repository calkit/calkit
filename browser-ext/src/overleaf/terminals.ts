/**
 * Terminals over Overleaf, each a window with a shell in the project's
 * folder on this machine, and their list in the Calkit sidebar.
 */
import { type OverleafLinkPublic } from "../core/types";
import { clear, el, STYLES } from "../core/ui";

interface TerminalSession {
  n: number;
  /** What it's been named, or empty to go by its number. */
  name: string;
  /** What's running in front, e.g., "claude" or "zsh". */
  program: string | null;
  host: HTMLElement;
  frame: HTMLIFrameElement;
  nameInput: HTMLInputElement;
  programLabel: HTMLElement;
  minimized: boolean;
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
let list: HTMLElement | null = null;
let listLink: OverleafLinkPublic | null = null;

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
 * over Overleaf that can be moved, resized, and minimized with its shell
 * still running, with a command typed in, if given, for Enter to run,
 * e.g., an agent's prompt.
 */
export function openTerminal(link: OverleafLinkPublic, command?: string): void {
  if (sessions.length === 0) {
    window.addEventListener("message", onTerminalMessage);
  }
  nOpened += 1;
  const offset = ((nOpened - 1) % 5) * CASCADE_PX;
  const host = el("div", { class: "calkit-terminal" });
  Object.assign(host.style, {
    position: "fixed",
    right: `${24 + offset}px`,
    bottom: `${24 + offset}px`,
    width: `${Math.min(WIDTH_PX, window.innerWidth - 48)}px`,
    height: `${Math.min(HEIGHT_PX, window.innerHeight - 48)}px`,
  });
  const query = new URLSearchParams({
    project: `${link.project_owner_name}/${link.project_name}`,
    parent: window.location.origin,
  });
  if (command) {
    query.set("command", command);
  }
  const frame = el("iframe", { class: "frame" });
  frame.src = `${chrome.runtime.getURL("terminal.html")}?${query}`;
  const nameInput = el("input", { type: "text", title: "Rename" });
  const programLabel = el("span", { class: "program" });
  const session: TerminalSession = {
    n: nOpened,
    name: "",
    program: null,
    host,
    frame,
    nameInput,
    programLabel,
    minimized: false,
    busy: false,
    bell: false,
    exited: false,
  };
  nameInput.placeholder = getSessionName(session);
  nameInput.addEventListener("input", () => {
    session.name = nameInput.value.trim();
    drawTerminalList();
  });
  nameInput.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === "Escape") {
      frame.focus();
    }
  });
  const header = el("div", { class: "header" }, [
    nameInput,
    programLabel,
    el("span", { class: "spacer" }),
    el("button", {
      text: "–",
      title: "Minimize",
      onClick: () => minimizeTerminal(session),
    }),
    el("button", {
      text: "×",
      title: "Close",
      onClick: () => closeTerminal(session),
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
  raise(session);
  document.body.append(host);
  sessions.push(session);
  drawTerminalList();
}

/** Show a terminal again, in front and ready to type into. */
function showTerminal(session: TerminalSession): void {
  session.minimized = false;
  session.bell = false;
  session.host.style.display = "";
  raise(session);
  session.frame.focus();
  drawTerminalList();
}

/** Hide a terminal's window, with its shell still running. */
function minimizeTerminal(session: TerminalSession): void {
  session.minimized = true;
  session.host.style.display = "none";
  drawTerminalList();
}

/** End a terminal's shell, then take its window away. */
function closeTerminal(session: TerminalSession): void {
  const index = sessions.indexOf(session);
  if (index < 0) {
    return;
  }
  sessions.splice(index, 1);
  drawTerminalList();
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
  if (state === "output") {
    session.busy = true;
    window.clearTimeout(session.idleTimer);
    session.idleTimer = window.setTimeout(() => {
      session.busy = false;
      drawTerminalList();
    }, IDLE_MS);
  } else if (state === "bell") {
    session.bell = session.minimized;
  } else if (state === "program") {
    session.program =
      typeof event.data.program === "string" ? event.data.program : null;
    session.programLabel.textContent = session.program ?? "";
  } else if (state === "exited") {
    session.exited = true;
    session.busy = false;
    session.programLabel.textContent = "exited";
  }
  drawTerminalList();
}

/**
 * The sidebar's list of terminals, each shown again from its name, with
 * what's running in it, and a way to open another.
 *
 * It's one element, redrawn in place as its terminals change, so the rest
 * of the sidebar isn't.
 */
export function renderTerminalList(link: OverleafLinkPublic): HTMLElement {
  list ??= el("div");
  listLink = link;
  drawTerminalList();
  return list;
}

function drawTerminalList(): void {
  const link = listLink;
  if (!list || !link) {
    return;
  }
  clear(list);
  list.append(el("h3", { text: "Terminals" }));
  for (const session of sessions) {
    const dot = session.exited
      ? "unknown"
      : session.bell
      ? "bell"
      : session.busy
      ? "busy"
      : "";
    list.append(
      el("div", { class: "item terminal" }, [
        el("span", { class: `dot ${dot}` }),
        el("button", {
          class: "link grow",
          text: getSessionName(session),
          title: session.minimized ? "Show" : "Bring to front",
          onClick: () => showTerminal(session),
        }),
        el("span", {
          class: "dim small",
          text: session.exited ? "exited" : session.program ?? "",
        }),
        el("button", {
          class: "close",
          text: "×",
          title: session.exited ? "Close" : "Close and end shell",
          onClick: () => closeTerminal(session),
        }),
      ]),
    );
  }
  list.append(
    el("div", { class: "actions" }, [
      el("button", {
        class: "action secondary",
        text: "New terminal",
        title: `Shell in ${link.local_path ?? "project"}`,
        onClick: () => openTerminal(link),
      }),
    ]),
  );
}
