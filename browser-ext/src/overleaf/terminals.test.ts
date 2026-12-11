import { beforeEach, expect, test, vi } from "vitest";

import { type OverleafLinkPublic } from "../core/types";
import { openTerminal, renderTerminalList } from "./terminals";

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

test("terminals open as windows listed in the sidebar", () => {
  const list = renderTerminalList(link);
  const rows = () => [...list.querySelectorAll(".terminal")];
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
  // jsdom gives a frame in a shadow root no window of its own
  for (const frame of frames) {
    const view = { postMessage: vi.fn() } as unknown as Window;
    Object.defineProperty(frame, "contentWindow", { get: () => view });
  }
  expect(frames[1].src).toContain("command=claude");
  // Named, and told apart by what runs in front
  const input = hosts[1].shadowRoot?.querySelector("input") as HTMLInputElement;
  input.value = "Agent";
  input.dispatchEvent(new Event("input"));
  sendFromFrame(frames[1], {
    calkit: "terminal",
    state: "program",
    program: "claude",
  });
  expect(rowText(1)).toBe("Agent");
  expect(rows()[1].textContent).toContain("claude");
  // Minimized, it's hidden but listed, and shown again from the list
  (
    hosts[0].shadowRoot?.querySelector(
      'button[title="Minimize"]',
    ) as HTMLElement
  ).click();
  expect(hosts[0].style.display).toBe("none");
  expect(rows()).toHaveLength(2);
  (rows()[0].querySelector("button.grow") as HTMLElement).click();
  expect(hosts[0].style.display).toBe("");
  // Closing takes it off the list, and its window once its shell has ended
  (rows()[0].querySelector("button.close") as HTMLElement).click();
  expect(frames[0].contentWindow?.postMessage).toHaveBeenCalledWith(
    { calkit: "terminal", do: "close" },
    "chrome-extension://ext",
  );
  expect(rows().map((_, i) => rowText(i))).toEqual(["Agent"]);
  expect(hosts[0].isConnected).toBe(true);
  sendFromFrame(frames[0], { calkit: "terminal", state: "closed" });
  expect(hosts[0].isConnected).toBe(false);
});
