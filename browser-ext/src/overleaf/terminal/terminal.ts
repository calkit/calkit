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
const params = new URLSearchParams(window.location.search);
const project = params.get("project") ?? "";
const command = params.get("command");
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

/** Decode what the shell printed, as the browser link sends it. */
function decode(data: string): Uint8Array {
  return Uint8Array.from(atob(data), (c) => c.charCodeAt(0));
}

/** Start the shell, then show what it prints and send what's typed. */
async function run(): Promise<void> {
  let id: string;
  try {
    ({ id } = await askLocal<{ id: string }>({
      type: "shell.open",
      project,
      cols: terminal.cols,
      rows: terminal.rows,
      ...(command ? { command } : {}),
    }));
  } catch (e) {
    terminal.write(`${e instanceof Error ? e.message : String(e)}\r\n`);
    return;
  }
  // Keys go in the order they're pressed, one message at a time
  let typing = Promise.resolve();
  terminal.onData((data) => {
    typing = typing
      .then(() => askLocal({ type: "shell.write", id, data }))
      .then(() => undefined)
      .catch(() => undefined);
  });
  new ResizeObserver(() => {
    fit.fit();
    void askLocal({
      type: "shell.resize",
      id,
      cols: terminal.cols,
      rows: terminal.rows,
    }).catch(() => undefined);
  }).observe(document.body);
  window.addEventListener("pagehide", () => {
    void askLocal({ type: "shell.close", id }).catch(() => undefined);
  });
  for (;;) {
    try {
      const read = await askLocal<{ data: string; exited: boolean }>(
        { type: "shell.read", id },
        READ_TIMEOUT_MS,
      );
      if (read.data) {
        terminal.write(decode(read.data));
      }
      if (read.exited) {
        terminal.write("\r\n[Exited]\r\n");
        return;
      }
    } catch (e) {
      terminal.write(`\r\n${e instanceof Error ? e.message : String(e)}\r\n`);
      return;
    }
  }
}

void run();
