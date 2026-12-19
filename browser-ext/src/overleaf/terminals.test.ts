import { beforeEach, expect, test, vi } from "vitest";

import { send } from "../core/messages";
import { type OverleafLinkPublic } from "../core/types";
import { askAgent, openTerminal, renderTerminalList } from "./terminals";

vi.mock("../core/messages", () => ({ send: vi.fn(async () => []) }));

const link = {
  project_owner_name: "me",
  project_name: "paper",
  local_path: "/Users/me/paper",
} as OverleafLinkPublic;

beforeEach(() => {
  vi.stubGlobal("chrome", {
    runtime: { getURL: (path: string) => `chrome-extension://ext/${path}` },
  });
});

/** Say something from a terminal's page, as its frame would. */
function sendFromFrame(frame: HTMLIFrameElement, data: unknown): void {
  window.dispatchEvent(
    new MessageEvent("message", { data, source: frame.contentWindow }),
  );
}

test("terminals open as windows listed in the sidebar", async () => {
  const list = renderTerminalList(link);
  const rows = () => [...list.querySelectorAll<HTMLElement>(".terminal")];
  const rowText = (i: number) =>
    rows()[i].querySelector("button.grow")?.textContent;
  // Each is its own window, of a terminal's usual size, with its own name
  (list.querySelector("button.action") as HTMLElement).click();
  openTerminal(link, 'claude "Make tables/rates.csv"');
  const hosts = [...document.querySelectorAll<HTMLElement>(".calkit-terminal")];
  expect(hosts).toHaveLength(2);
  expect(hosts[0].style.width).toBe("660px");
  expect(rows().map((_, i) => rowText(i))).toEqual([
    "Terminal 1",
    "Terminal 2",
  ]);
  const frames = hosts.map(
    (h) => h.shadowRoot?.querySelector("iframe") as HTMLIFrameElement,
  );
  expect(frames[1].src).toContain("command=claude");
  // jsdom gives a frame in a shadow root no window of its own
  for (const frame of frames) {
    const view = { postMessage: vi.fn() } as unknown as Window;
    Object.defineProperty(frame, "contentWindow", { get: () => view });
  }
  // Named, and told apart by what runs in front, with its row updated in
  // place, so a click on it isn't lost to a redraw
  const row = rows()[1];
  const input = hosts[1].shadowRoot?.querySelector("input") as HTMLInputElement;
  input.value = "Agent";
  input.dispatchEvent(new Event("input"));
  // Its name is kept with its shell, once it's done being typed
  input.dispatchEvent(new Event("change"));
  expect(frames[1].contentWindow?.postMessage).toHaveBeenCalledWith(
    { calkit: "terminal", do: "rename", name: "Agent" },
    "chrome-extension://ext",
  );
  sendFromFrame(frames[1], {
    calkit: "terminal",
    state: "program",
    program: "claude",
  });
  sendFromFrame(frames[1], { calkit: "terminal", state: "output" });
  expect(rows()[1]).toBe(row);
  expect(rowText(1)).toBe("Agent");
  expect(row.textContent).toContain("claude");
  expect(row.querySelector(".dot")?.className).toBe("dot busy");
  // Kept through the sidebar's redraws
  expect(renderTerminalList(link)).toBe(list);
  // Minimized, it's a tab at the bottom, which shows it again
  const button = (host: HTMLElement, title: string) =>
    host.shadowRoot?.querySelector(`button[title="${title}"]`) as HTMLElement;
  const tabBar = document.querySelector(".calkit-terminal-tabs") as HTMLElement;
  const tabs = () =>
    [
      ...(tabBar.shadowRoot?.querySelectorAll<HTMLElement>(".tab") ?? []),
    ].filter((t) => t.style.display !== "none");
  expect(tabs()).toHaveLength(0);
  button(hosts[0], "Minimize").click();
  expect(hosts[0].style.display).toBe("none");
  expect(tabs().map((t) => t.textContent)).toEqual(["Terminal 1"]);
  tabs()[0].click();
  expect(hosts[0].style.display).toBe("");
  expect(tabs()).toHaveLength(0);
  // Closed from its window, it keeps running, listed but with no tab
  button(hosts[1], "Close, keep running").click();
  expect(hosts[1].style.display).toBe("none");
  expect(tabs()).toHaveLength(0);
  expect(rows()).toHaveLength(2);
  (rows()[1].querySelector("button.grow") as HTMLElement).click();
  expect(hosts[1].style.display).toBe("");
  // Ending it from the list ends its shell, then takes its window away
  (rows()[0].querySelector("button.close") as HTMLElement).click();
  expect(frames[0].contentWindow?.postMessage).toHaveBeenCalledWith(
    { calkit: "terminal", do: "close" },
    "chrome-extension://ext",
  );
  expect(rows().map((_, i) => rowText(i))).toEqual(["Agent"]);
  expect(hosts[0].isConnected).toBe(true);
  sendFromFrame(frames[0], { calkit: "terminal", state: "closed" });
  expect(hosts[0].isConnected).toBe(false);
  // Shells still running from before the page reloaded are shown again,
  // minimized, under their names, but not one in a terminal here already
  sendFromFrame(frames[1], {
    calkit: "terminal",
    state: "opened",
    shell: "aaa",
  });
  const created = "2026-01-01T00:00:00+00:00";
  vi.mocked(send).mockResolvedValueOnce([
    { id: "aaa", name: "Agent", created },
    { id: "bbb", name: "Fit", created },
  ]);
  const other = { ...link, project_name: "other" };
  renderTerminalList(other);
  const shown = () => [
    ...document.querySelectorAll<HTMLElement>(".calkit-terminal"),
  ];
  await vi.waitFor(() => expect(shown()).toHaveLength(2));
  expect(send).toHaveBeenLastCalledWith({
    type: "local.shells",
    project: "me/other",
  });
  const restored = shown()[1];
  expect(restored.style.display).toBe("none");
  expect(restored.shadowRoot?.querySelector("iframe")?.src).toContain(
    "shell=bbb",
  );
  expect(tabs().map((t) => t.textContent)).toEqual(["Fit"]);
  expect(rows().map((_, i) => rowText(i))).toEqual(["Agent", "Fit"]);
  // Only once for a project on a page
  renderTerminalList(other);
  expect(vi.mocked(send).mock.calls.length).toBe(2);
});

test("askAgent", () => {
  askAgent(link, "Find what makes Ana's $k$, shown with \\ckvalue");
  const host = [
    ...document.querySelectorAll<HTMLElement>(".calkit-terminal"),
  ].at(-1);
  const frame = host?.shadowRoot?.querySelector("iframe") as HTMLIFrameElement;
  expect(new URL(frame.src).searchParams.get("command")).toBe(
    "claude 'Find what makes Ana'\\''s $k$, shown with \\ckvalue'",
  );
});
