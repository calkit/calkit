import { expect, test } from "vitest";

import { type PdfBox, findPdfBoxAt, placePdfBoxes } from "./pdf-boxes";

test("components are boxed plainly and problems with a tag", () => {
  document.body.innerHTML =
    '<div class="pdfViewer"><div class="page" data-page-number="1"></div></div>';
  const page = document.querySelector<HTMLElement>(".page") as HTMLElement;
  page.style.setProperty("--scale-factor", "2");
  const box: PdfBox = {
    page: 1,
    h: 10,
    v: 50,
    width: 100,
    height: 20,
    message: "",
    line: 3,
    column: 0,
    component: true,
  };
  const clicked: PdfBox[] = [];
  placePdfBoxes([box], (b) => clicked.push(b));
  const [outline] = page.querySelectorAll<HTMLElement>(".calkit-pdf-box");
  expect(outline.classList.contains("calkit-pdf-component")).toBe(true);
  expect([outline.style.left, outline.style.top]).toEqual(["20px", "60px"]);
  expect(page.querySelector(".calkit-pdf-tag")).toBeNull();
  // Once something's wrong with it, it's redrawn as a problem
  const problem = { ...box, message: "Out of date", component: false };
  placePdfBoxes([problem], (b) => clicked.push(b));
  const outlines = page.querySelectorAll(".calkit-pdf-box");
  expect(outlines).toHaveLength(1);
  expect(outlines[0].classList.contains("calkit-pdf-component")).toBe(false);
  page.querySelector<HTMLElement>(".calkit-pdf-tag")?.click();
  expect(clicked).toEqual([problem]);
  // Something typed is boxed as a gap, plainly, and redrawn as one
  placePdfBoxes([{ ...box, typed: true }], (b) => clicked.push(b));
  const [typed] = page.querySelectorAll<HTMLElement>(".calkit-pdf-box");
  expect(typed.classList.contains("calkit-pdf-typed")).toBe(true);
  expect(page.querySelector(".calkit-pdf-tag")).toBeNull();
  placePdfBoxes([box], (b) => clicked.push(b));
  expect(page.querySelector(".calkit-pdf-typed")).toBeNull();
  // Out of date is amber, tag and all
  placePdfBoxes([{ ...problem, warning: true }], (b) => clicked.push(b));
  expect(
    page.querySelector(".calkit-pdf-box.calkit-pdf-warning"),
  ).not.toBeNull();
  expect(
    page.querySelector(".calkit-pdf-tag.calkit-pdf-warning"),
  ).not.toBeNull();
  // Off again, nothing's left
  placePdfBoxes([], () => undefined);
  expect(
    page.querySelectorAll(".calkit-pdf-box, .calkit-pdf-tag"),
  ).toHaveLength(0);
});

test("a point is in a box where it's drawn", () => {
  document.body.innerHTML =
    '<div class="pdfViewer"><div class="page" data-page-number="1">' +
    '<div class="textLayer"><span>the rate was 0.014 per minute</span></div>' +
    "</div></div>";
  const page = document.querySelector<HTMLElement>(".page") as HTMLElement;
  page.style.setProperty("--scale-factor", "2");
  // A 600 by 800 point page at the window's top left
  const rect = (left: number, top: number, width: number, height: number) =>
    ({
      left,
      top,
      width,
      height,
      right: left + width,
      bottom: top + height,
    }) as DOMRect;
  page.getBoundingClientRect = () => rect(0, 0, 1200, 1600);
  Object.defineProperty(page, "clientWidth", { value: 1200 });
  // Where the value's text is in its line
  Range.prototype.getBoundingClientRect = () => rect(400, 780, 40, 20);
  const base = { page: 1, message: "", line: 1, column: 0 };
  // SyncTeX gives a figure's unscaled size, and a value's whole line
  const figure: PdfBox = {
    ...base,
    item: 0,
    h: 100,
    v: 300,
    width: 400,
    height: 200,
    options: "width=0.5\\textwidth",
    textLeft: 50,
  };
  const value: PdfBox = {
    ...base,
    item: 1,
    h: 50,
    v: 400,
    width: 500,
    height: 12,
    text: "0.014",
  };
  const table: PdfBox = {
    ...base,
    item: 2,
    h: 50,
    v: 420,
    width: 500,
    height: 100,
    typed: true,
  };
  const at = (boxes: PdfBox[], h: number, v: number) =>
    findPdfBoxAt(boxes, h * 2, v * 2)?.item ?? null;
  // The figure is half the text's width, so the rest of its box isn't it
  expect(at([figure, value], 200, 250)).toBe(0);
  expect(at([figure, value], 400, 250)).toBeNull();
  // The value is its text, not the rest of its line
  expect(at([figure, value], 210, 395)).toBe(1);
  expect(at([figure, value], 100, 395)).toBeNull();
  // Inside a table, the value is still found, as the smaller
  expect(at([table, value], 210, 395)).toBe(1);
  expect(at([table, value], 100, 395)).toBe(2);
  // Off the page, nothing is
  expect(at([figure, value, table], 700, 395)).toBeNull();
  // Which is where each is drawn
  placePdfBoxes(
    [
      { ...figure, component: true },
      { ...value, component: true },
    ],
    () => undefined,
  );
  const [drawnFigure, drawnValue] =
    page.querySelectorAll<HTMLElement>(".calkit-pdf-box");
  expect([drawnFigure.style.left, drawnFigure.style.width]).toEqual([
    "200px",
    "500px",
  ]);
  expect([drawnValue.style.left, drawnValue.style.width]).toEqual([
    "396px",
    "48px",
  ]);
});
