import { describe, expect, it } from "vitest";

import { fitInBox } from "./figures";

describe("figures", () => {
  it("fill a box as big as fits, centered", () => {
    const box = { left: 10, top: 20, width: 400, height: 200 };
    expect(fitInBox(box, 800, 200)).toEqual({
      left: 10,
      top: 70,
      width: 400,
      height: 100,
    });
    expect(fitInBox(box, 100, 100)).toEqual({
      left: 110,
      top: 20,
      width: 200,
      height: 200,
    });
  });
});
