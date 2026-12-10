import { expect, test } from "vitest";

import { type PdfBox, placePdfBoxes } from "./pdf-boxes";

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
