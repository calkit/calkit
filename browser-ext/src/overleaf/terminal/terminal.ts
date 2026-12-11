/**
 * A terminal over Overleaf, running a shell in the project's folder on this
 * machine through the browser link, e.g., to run Calkit or an agent there.
 */
import "@xterm/xterm/css/xterm.css";
import "./terminal.css";
import { FitAddon } from "@xterm/addon-fit";
import { Terminal } from "@xterm/xterm";
import { askLocal } from "../../core/local";

// Longer than a read waits for output, so a quiet shell isn't taken for a
// lost one
const READ_TIMEOUT_MS = 10_000;
// Often enough for the page to show a shell's busy while minimized
const OUTPUT_REPORT_MS = 500;
const params = new URLSearchParams(window.location.search);
const project = params.get("project") ?? "";
const command = params.get("command");
// Only the pages it's shown on hear what its shell is doing
const parentOrigin = params.get("parent") ?? "";
if (!/^https:\/\/(www\.)?overleaf\.com$/.test(parentOrigin)) {
  throw new Error(`Not shown on a page it works with: ${parentOrigin}`);
}
const dark = window.matchMedia("(prefers-color-scheme: dark)");
const terminal = new Terminal({
  cursorBlink: true,
  fontFamily: 'Menlo, Monaco, "Courier New", monospace',
  fontSize: 13,
  theme: dark.matches
    ? { background: "#1e1e1e" }
    : { background: "#ffffff", foreground: "#1f2328", cursor: "#1f2328" },
});
const fit = new FitAddon();
terminal.loadAddon(fit);
terminal.open(document.getElementById("terminal") as HTMLElement);
fit.fit();
terminal.focus();
window.addEventListener("focus", () => terminal.focus());
terminal.onBell(() => report("bell"));

/** Tell the page what the shell's doing, e.g., for its row in the sidebar. */
function report(
  state: "output" | "bell" | "exited" | "program" | "closed",
  details: Record<string, unknown> = {},
): void {
  window.parent.postMessage(
    { calkit: "terminal", state, ...details },
    parentOrigin,
  );
}

/** Decode what the shell printed, as the browser link sends it. */
function decode(data: string): Uint8Array {
  return Uint8Array.from(atob(data), (c) => c.charCodeAt(0));
}

// Sent as its own field, since askLocal numbers each request by its id
let shell: string | null = null;
const opening = askLocal<{ id: string }>({
  type: "shell.open",
  project,
  cols: terminal.cols,
  rows: terminal.rows,
  ...(command ? { command } : {}),
}).then(({ id }) => {
  shell = id;
});

// Closing its window ends the shell first, rather than leaving it to the
// browser link noticing the page is gone
window.addEventListener("message", (event) => {
  if (
    event.source !== window.parent ||
    event.origin !== parentOrigin ||
    event.data?.calkit !== "terminal" ||
    event.data.do !== "close"
  ) {
    return;
  }
  void opening
    .then(() =>
      shell ? askLocal({ type: "shell.close", shell }, 5_000) : undefined,
    )
    .catch(() => undefined)
    .finally(() => report("closed"));
});

/** Show what the shell prints and send what's typed. */
async function run(): Promise<void> {
  try {
    await opening;
  } catch (e) {
    terminal.write(`${e instanceof Error ? e.message : String(e)}\r\n`);
    return;
  }
  // Keys go in the order they're pressed, one message at a time
  let typing = Promise.resolve();
  terminal.onData((data) => {
    typing = typing
      .then(() => askLocal({ type: "shell.write", shell, data }))
      .then(() => undefined)
      .catch(() => undefined);
  });
  new ResizeObserver(() => {
    // Minimized, it has no size, and a shell that narrow would mangle what
    // it prints until shown again
    if (document.body.clientWidth === 0) {
      return;
    }
    fit.fit();
    void askLocal({
      type: "shell.resize",
      shell,
      cols: terminal.cols,
      rows: terminal.rows,
    }).catch(() => undefined);
  }).observe(document.body);
  window.addEventListener("pagehide", () => {
    void askLocal({ type: "shell.close", shell }).catch(() => undefined);
  });
  let reportedAt = 0;
  let program: string | null = null;
  for (;;) {
    try {
      const read = await askLocal<{
        data: string;
        exited: boolean;
        program?: string | null;
      }>({ type: "shell.read", shell }, READ_TIMEOUT_MS);
      if (read.data) {
        terminal.write(decode(read.data));
        if (Date.now() - reportedAt > OUTPUT_REPORT_MS) {
          reportedAt = Date.now();
          report("output");
        }
      }
      // Unknown for a moment between commands, so kept from the last read
      if (read.program && read.program !== program) {
        program = read.program;
        report("program", { program });
      }
      if (read.exited) {
        terminal.write("\r\n[Exited]\r\n");
        report("exited");
        return;
      }
    } catch (e) {
      terminal.write(`\r\n${e instanceof Error ? e.message : String(e)}\r\n`);
      return;
    }
  }
}

void run();
