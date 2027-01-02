import { expect, test, vi } from "vitest";

import { readFileParts, showFile } from "./file-view";

test("readFileParts", async () => {
  // Read a part at a time until it's all there
  const content = "figure bytes, in three parts";
  const offsets: number[] = [];
  const data = await readFileParts(async (offset) => {
    offsets.push(offset);
    return {
      size: content.length,
      data: btoa(content.slice(offset, offset + 12)),
    };
  });
  expect(new TextDecoder().decode(data)).toBe(content);
  expect(offsets).toEqual([0, 12, 24]);
  // One that's empty, or shorter than it said, ends rather than asking on
  expect(
    (await readFileParts(async () => ({ size: 0, data: "" }))).length,
  ).toBe(0);
  expect(
    (await readFileParts(async () => ({ size: 10, data: "" }))).length,
  ).toBe(0);
});

test("showFile", async () => {
  const shown = document.createElement("div");
  shown.append("what was there");
  // A table's rows, with its first as headings
  await showFile(
    shown,
    "tables/rates.csv",
    new TextEncoder().encode('temp,"rate"\n20,0.031\n\n30,0.04\n'),
  );
  expect(
    [...shown.querySelectorAll("tr")].map((row) =>
      [...row.children].map((cell) => `${cell.tagName}:${cell.textContent}`),
    ),
  ).toEqual([
    ["TH:temp", "TH:rate"],
    ["TD:20", "TD:0.031"],
    ["TD:30", "TD:0.04"],
  ]);
  expect(shown.textContent).not.toContain("what was there");
  // Anything else as an image, whose URL is let go once it's drawn
  const revoked: string[] = [];
  vi.stubGlobal(
    "URL",
    Object.assign(URL, {
      createObjectURL: (blob: Blob) => `blob:${blob.type}`,
      revokeObjectURL: (url: string) => revoked.push(url),
    }),
  );
  await showFile(
    shown,
    "figures/setup.svg",
    new TextEncoder().encode("<svg/>"),
  );
  const image = shown.querySelector("img");
  expect(shown.children).toHaveLength(1);
  expect(image?.alt).toBe("figures/setup.svg");
  expect(image?.src).toBe("blob:image/svg+xml");
  image?.dispatchEvent(new Event("load"));
  expect(revoked).toEqual(["blob:image/svg+xml"]);
  vi.unstubAllGlobals();
});
