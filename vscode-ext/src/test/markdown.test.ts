import assert from "node:assert/strict";
import test from "node:test";
import * as fs from "node:fs";
import * as path from "node:path";

import {
  findImageSources,
  findMarkdownStageBlocks,
  findProjectDir,
  markdownStageNameForFile,
  markdownStagePath,
  splitMarkdownStageName,
} from "../markdown/core";

test("findMarkdownStageBlocks finds annotated fences with their lines", () => {
  const text = [
    "# Title", // 0
    "", // 1
    "```python calkit stage name=analysis outputs=[fig.png]", // 2
    "import numpy", // 3
    "```", // 4
    "", // 5
    "```sh", // 6
    "uv sync", // 7
    "```", // 8
    "", // 9
    "```python calkit stage name=analysis", // 10
    "print(1)", // 11
    "```", // 12
  ].join("\n");
  assert.deepEqual(findMarkdownStageBlocks(text), [
    { name: "analysis", line: 2 },
    { name: "analysis", line: 10 },
  ]);
});

test("findMarkdownStageBlocks ignores blocks inside a longer fence", () => {
  // This is how a file documents the feature without the examples it shows
  // becoming stages, so they must not get a Run action either
  const text = [
    "````md",
    "```python calkit stage name=not-real",
    'print("documentation")',
    "```",
    "````",
  ].join("\n");
  assert.deepEqual(findMarkdownStageBlocks(text), []);
});

test("findMarkdownStageBlocks reads a directive comment above a block", () => {
  const text = [
    "<!-- calkit stage name=example environment=main", // 0
    "     inputs=[a.csv, b.csv] -->", // 1
    "", // 2
    "```python", // 3
    'print("hello")', // 4
    "```", // 5
  ].join("\n");
  // The lens belongs on the comment, which is where the declaration starts
  assert.deepEqual(findMarkdownStageBlocks(text), [
    { name: "example", line: 0 },
  ]);
});

test("findMarkdownStageBlocks ignores unannotated and non-stage blocks", () => {
  const text = [
    "```python",
    "print(1)",
    "```",
    "```text calkit output stage=analysis",
    "some output",
    "```",
    "<!-- an ordinary comment -->",
    "```python",
    "print(2)",
    "```",
  ].join("\n");
  assert.deepEqual(findMarkdownStageBlocks(text), []);
});

test("findMarkdownStageBlocks matches the Python parser's strictness", () => {
  // "calkit" and "stage" are whole tokens; the backend rejects these, so
  // offering to run them would be offering something that can't compile
  const text = [
    "```python calkit stages name=a",
    "print(1)",
    "```",
    "```python calkit stagecoach name=b",
    "print(2)",
    "```",
    "```python calkitx stage name=c",
    "print(3)",
    "```",
  ].join("\n");
  assert.deepEqual(findMarkdownStageBlocks(text), []);
  // A directive comment attaches only to the block directly below it:
  // prose in between makes the file invalid, so there is no stage to run
  const separated = [
    "<!-- calkit stage name=orphan -->",
    "",
    "Some prose.",
    "",
    "```python",
    "print(1)",
    "```",
    "<!-- calkit stage name=attached -->",
    "",
    "```python",
    "print(2)",
    "```",
  ].join("\n");
  assert.deepEqual(findMarkdownStageBlocks(separated), [
    { name: "attached", line: 7 },
  ]);
});

test("findMarkdownStageBlocks handles quoted names and tilde fences", () => {
  const text = [
    '~~~python calkit stage name="my stage" environment=main',
    "print(1)",
    "~~~",
  ].join("\n");
  assert.deepEqual(findMarkdownStageBlocks(text), [
    { name: "my stage", line: 0 },
  ]);
});

test("markdownStageNameForFile only matches declared markdown stages", () => {
  const config = {
    pipeline: {
      stages: {
        "README.md": { kind: "markdown", target_path: "README.md" },
        docs: { kind: "markdown", target_path: "docs/guide.md" },
        other: { kind: "python-script", script_path: "x.py" },
      },
    },
  } as never;
  assert.equal(markdownStageNameForFile(config, "README.md"), "README.md");
  assert.equal(markdownStageNameForFile(config, "docs/guide.md"), "docs");
  // A Markdown file the pipeline doesn't source is not a stage, however
  // many annotations someone put in it
  assert.equal(markdownStageNameForFile(config, "NOTES.md"), undefined);
  assert.equal(markdownStageNameForFile(undefined, "README.md"), undefined);
});

test("findMarkdownStageBlocks matches the example project's stages", () => {
  const readme = path.join(
    __dirname,
    "..",
    "..",
    "..",
    "examples",
    "markdown",
    "README.md",
  );
  if (!fs.existsSync(readme)) {
    return;
  }
  const names = findMarkdownStageBlocks(fs.readFileSync(readme, "utf8")).map(
    (b) => b.name,
  );
  // The documentation section shows 'example' inside a longer fence, so it
  // must not appear here
  assert.deepEqual([...new Set(names)].sort(), [
    "analysis",
    "figure",
    "julia",
    "r",
  ]);
});

test("findProjectDir finds a project in a subfolder", () => {
  // A repo can hold self-contained projects in subdirectories without
  // declaring them as subprojects, as this repo's examples do
  const present = new Set([
    "/repo/examples/markdown/calkit.yaml",
    "/repo/calkit.yaml",
  ]);
  const exists = (p: string): boolean => present.has(p);
  assert.equal(
    findProjectDir(
      "/repo/examples/markdown/README.md",
      "/repo",
      exists,
      path.posix,
    ),
    "/repo/examples/markdown",
  );
  // A file with no project of its own falls back to the enclosing one
  assert.equal(
    findProjectDir("/repo/docs/notes.md", "/repo", exists, path.posix),
    "/repo",
  );
});

test("findProjectDir stops at the workspace root", () => {
  // Walking above the root would reach projects the user hasn't opened
  const exists = (p: string): boolean => p === "/outside/calkit.yaml";
  assert.equal(
    findProjectDir(
      "/outside/repo/docs/notes.md",
      "/outside/repo",
      exists,
      path.posix,
    ),
    undefined,
  );
});

test("findProjectDir returns undefined when there is no project", () => {
  assert.equal(
    findProjectDir("/repo/a/b.md", "/repo", () => false, path.posix),
    undefined,
  );
});

test("splitMarkdownStageName maps a derived stage back to its file", () => {
  // These stages exist only in dvc.yaml, so anything looking one up in
  // calkit.yaml has to come back through the file that declares it
  const config = {
    pipeline: {
      stages: {
        "README.md": { kind: "markdown", target_path: "README.md" },
        docs: { kind: "markdown", target_path: "docs/guide.md" },
        plain: { kind: "python-script", script_path: "a.py" },
      },
    },
  } as never;
  assert.deepEqual(splitMarkdownStageName("README.md/r", config), {
    markdownStageName: "README.md",
    blockName: "r",
  });
  assert.deepEqual(splitMarkdownStageName("docs/intro", config), {
    markdownStageName: "docs",
    blockName: "intro",
  });
  // An ordinary stage is not one of these
  assert.equal(splitMarkdownStageName("plain", config), undefined);
  assert.equal(splitMarkdownStageName("unrelated/x", config), undefined);
});

test("markdownStagePath honors target_path", () => {
  const config = {
    pipeline: {
      stages: {
        "README.md": { kind: "markdown", target_path: "README.md" },
        docs: { kind: "markdown", target_path: "docs/guide.md" },
        plain: { kind: "python-script", script_path: "a.py" },
      },
    },
  } as never;
  assert.equal(markdownStagePath(config, "README.md"), "README.md");
  assert.equal(markdownStagePath(config, "docs"), "docs/guide.md");
  assert.equal(markdownStagePath(config, "plain"), undefined);
  // A markdown stage with no target_path is invalid, not one keyed by path
  const missing = {
    pipeline: { stages: { "NOTES.md": { kind: "markdown" } } },
  } as never;
  assert.equal(markdownStagePath(missing, "NOTES.md"), undefined);
  assert.equal(markdownStageNameForFile(missing, "NOTES.md"), undefined);
});

test("findImageSources finds images from Google files, named like their stages", () => {
  const drawing = "https://docs.google.com/drawings/d/abc123/edit";
  const deck = "https://docs.google.com/presentation/d/deck1/edit";
  const text = [
    `<!-- calkit google-drawings-export ${drawing} -->`, // 0
    "![Setup](img/setup.png)", // 1
    "", // 2
    `<!-- calkit google-drawings-export ${drawing} storage=dvc -->`, // 3
    "", // 4
    `[![Setup](img/setup.svg "Setup")](${drawing})`, // 5
    "", // 6
    `<!-- calkit google-slides-export url="${deck}#slide=id.g2c_0_12" name=rig -->`, // 7
    '<img src="img/My Rig.png" width="50%">', // 8
    "", // 9
    "```markdown", // 10
    `<!-- calkit google-drawings-export url=${drawing} -->`, // 11
    "![Example](example.png)", // 12
    "```", // 13
    "<!-- calkit google-drawings-export url=https://example.com/a.png -->", // 14
    "![Not Google](a.png)", // 15
    "<!-- calkit google-sheets-export", // 16
    `  url=https://docs.google.com/spreadsheets/d/s1/edit -->`, // 17
    "![Table](<../data/my table.pdf>)", // 18
    "<!-- just a comment -->", // 19
    "<!-- calkit google-drawings-export url=https://docs.google.com/drawings/d/e/2PACX/pub -->", // 20
    "![Published](pub.png)", // 21
    "<!-- calkit google-docs-export https://docs.google.com/document/u/1/d/doc1/edit?usp=sharing -->", // 22
    "![Doc](doc.pdf)", // 23
    "<!-- calkit google-docs-export https://docs.google.com/document/d/doc2/edit -->", // 24
    "![Doc](my%20doc%zz.pdf)", // 25
    `<!-- calkit google-slides-export ${deck} slide=id.g9 -->`, // 26
    "![Notes](img/notes.png)", // 27
    "<!-- calkit google-drawings-export docs.google.com/drawings/d/d3/edit -->", // 28
    "![Bare](bare.png)", // 29
    "<!-- calkit google-drawings-export https://docs.google.com/drawings/d/d4/edit -->", // 30
    "![Sketch](_sketch.png)", // 31
  ].join("\n");
  assert.deepEqual(findImageSources(text), [
    {
      url: drawing,
      app: "Google Drawings",
      image: "img/setup.png",
      name: "setup",
      line: 0,
    },
    {
      url: drawing,
      app: "Google Drawings",
      image: "img/setup.svg",
      name: "setup",
      line: 3,
    },
    {
      url: `${deck}#slide=id.g2c_0_12`,
      app: "Google Slides",
      image: "img/My Rig.png",
      name: "rig",
      line: 7,
    },
    {
      url: "https://docs.google.com/spreadsheets/d/s1/edit",
      app: "Google Sheets",
      image: "../data/my table.pdf",
      name: "my-table",
      line: 16,
    },
    {
      url: "https://docs.google.com/document/u/1/d/doc1/edit?usp=sharing",
      app: "Google Docs",
      image: "doc.pdf",
      name: "doc",
      line: 22,
    },
    {
      url: "https://docs.google.com/document/d/doc2/edit",
      app: "Google Docs",
      image: "my doc%zz.pdf",
      name: "my-doc-zz",
      line: 24,
    },
    {
      url: `${deck}#slide=id.g9`,
      app: "Google Slides",
      image: "img/notes.png",
      name: "rig",
      line: 26,
    },
    {
      url: "https://docs.google.com/drawings/d/d3/edit",
      app: "Google Drawings",
      image: "bare.png",
      name: "bare",
      line: 28,
    },
    {
      url: "https://docs.google.com/drawings/d/d4/edit",
      app: "Google Drawings",
      image: "_sketch.png",
      name: "sketch",
      line: 30,
    },
  ]);
});
