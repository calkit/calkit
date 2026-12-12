import { expect, test } from "vitest";

import {
  getFigureCssWidth,
  getPlainTex,
  getShownData,
  getShownTable,
  getValueName,
} from "./shown";

const VALUES_TEX = String.raw`%% Written by Calkit from what the documents here include.
\cklinkbase{https://calkit.io/someone/dye-fading}
\cksettable{tables/rates.csv}{rr}{{Temperature (C)}{Rate constant}}{Temperature (C)&Rate constant\\}{\ck@cell{1}{15}&\ck@cell{2}{0.015115560205832806}\\\ck@cell{1}{25}&\ck@cell{2}{0.0307462772995243}\\}
\cksettable{tables/dyes.csv}{lr}{{Dye}{Yield (\%)}}{Dye&Yield (\%)\\}{Blue \& green&\ck@cell{2}{12.5}\\Red \{old\}&\\}
\cksetvalue{fit_rates.ipynb}{rates.25}{n}{0.0307462772995243}
\cksetvalue{results.json}{method}{t}{least\_squares}
`;

test("what a document's values.tex gives its commands is read", () => {
  const data = getShownData(VALUES_TEX);
  expect(
    data.values.get(getValueName("fit_rates.ipynb", " rates.25 ")),
  ).toEqual({ kind: "n", text: "0.0307462772995243" });
  expect(data.values.get(getValueName("results.json", "method"))?.text).toBe(
    String.raw`least\_squares`,
  );
  const rates = data.tables.get("tables/rates.csv");
  expect(rates?.colspec).toBe("rr");
  expect(rates?.headings).toEqual(["Temperature (C)", "Rate constant"]);
  expect(rates?.first).toEqual([
    { text: "Temperature (C)" },
    { text: "Rate constant" },
  ]);
  expect(rates?.rows).toEqual([
    [
      { column: 1, text: "15" },
      { column: 2, text: "0.015115560205832806" },
    ],
    [
      { column: 1, text: "25" },
      { column: 2, text: "0.0307462772995243" },
    ],
  ]);
  // An escaped & or brace is text, not the end of a cell or group
  const dyes = data.tables.get("tables/dyes.csv");
  expect(dyes?.headings).toEqual(["Dye", String.raw`Yield (\%)`]);
  expect(dyes?.rows).toEqual([
    [{ text: String.raw`Blue \& green` }, { column: 2, text: "12.5" }],
    [{ text: String.raw`Red \{old\}` }, { text: "" }],
  ]);
  // Nothing written, or cut off, is nothing shown
  expect(getShownData("").values.size).toBe(0);
  expect(getShownData(String.raw`\cksetvalue{a}{b}{n`).values.size).toBe(0);
});

test("a table is laid out as \\cktable's options say", () => {
  const data = getShownData(VALUES_TEX);
  const rates = data.tables.get("tables/rates.csv");
  const dyes = data.tables.get("tables/dyes.csv");
  if (!rates || !dyes) {
    throw new Error("No tables");
  }
  // As the file has it: its headings, and numbers in full
  expect(getShownTable(rates, "")).toEqual({
    headings: ["Temperature (C)", "Rate constant"],
    rows: [
      ["15", "0.015115560205832806"],
      ["25", "0.0307462772995243"],
    ],
    align: ["r", "r"],
  });
  // Headings replacing the file's, and a format for each column
  const shown = getShownTable(
    rates,
    String.raw`headers={Temperature ($^\circ$C),Rate constant (min$^{-1}$)},formats={d,.3f}`,
  );
  expect(shown.headings).toEqual(["Temperature (°C)", "Rate constant (min⁻¹)"]);
  expect(shown.rows).toEqual([
    ["15", "0.015"],
    ["25", "0.031"],
  ]);
  // One format for every number, an empty heading keeping the file's, and
  // a column spec
  expect(getShownTable(rates, "format=.2f, headers={,k}, colspec=lc")).toEqual({
    headings: ["Temperature (C)", "k"],
    rows: [
      ["15.00", "0.02"],
      ["25.00", "0.03"],
    ],
    align: ["l", "c"],
  });
  // A file without headings: its first row is a row, with none above
  // unless they're given
  const bare = getShownTable(dyes, "header=false");
  expect(bare.headings).toBeNull();
  expect(bare.rows).toEqual([
    ["Dye", "Yield (%)"],
    ["Blue & green", "12.5"],
    ["Red {old}", ""],
  ]);
  expect(getShownTable(dyes, "header=false,headers={Name}").headings).toEqual([
    "Name",
    "",
  ]);
});

test("TeX is shown as plain text and a figure's width as CSS", () => {
  expect(getPlainTex(String.raw`Rate (min$^{-1}$)`)).toBe("Rate (min⁻¹)");
  expect(getPlainTex(String.raw`$T$ (\textdegree{}C)`)).toBe("T (°C)");
  expect(getPlainTex(String.raw`50\,\% of \textbf{all}`)).toBe("50 % of all");
  expect(getPlainTex(String.raw`x^{n}~\pm~2`)).toBe("x^n ± 2");
  expect(getFigureCssWidth(String.raw`width=0.6\textwidth`)).toBe(
    "min(100%, 60%)",
  );
  expect(getFigureCssWidth(String.raw`angle=90, width=\linewidth`)).toBe(
    "min(100%, 100%)",
  );
  expect(getFigureCssWidth("width=3in")).toBe("");
  expect(getFigureCssWidth(String.raw`totalwidth=2\textwidth`)).toBe("");
});
