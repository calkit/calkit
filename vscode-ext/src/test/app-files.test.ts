import assert from "node:assert/strict";
import * as fs from "node:fs";
import * as Module from "node:module";
import * as os from "node:os";
import * as path from "node:path";
import test, { after, beforeEach } from "node:test";
import { pathToFileURL } from "node:url";

// What the extension asked of VS Code
let opened: string[] = [];
let errors: string[] = [];
let commands: unknown[][] = [];
const vscodeStub = {
  UIKind: { Desktop: 1, Web: 2 },
  env: {
    remoteName: undefined as string | undefined,
    uiKind: 1,
    openExternal: async (url: string) => {
      opened.push(url);
      return true;
    },
  },
  window: {
    showErrorMessage: async (message: string, ...choices: string[]) => {
      errors.push(message);
      return choices[0];
    },
    setStatusBarMessage: () => undefined,
  },
  commands: {
    executeCommand: async (...args: unknown[]) => {
      commands.push(args);
    },
  },
};
const originalRequire = (Module as any).prototype.require;
(Module as any).prototype.require = function (id: string) {
  return id === "vscode" ? vscodeStub : originalRequire.apply(this, arguments);
};

import {
  copyOutOfDvcCache,
  getMissingReason,
  getUnsafeReason,
  isAppFile,
} from "../app-files/core";
import { openInApp } from "../app-files/view";

const root = fs.mkdtempSync(path.join(os.tmpdir(), "calkit-app-files-"));
after(() => {
  (Module as any).prototype.require = originalRequire;
  fs.rmSync(root, { recursive: true, force: true });
});
beforeEach(() => {
  opened = [];
  errors = [];
  commands = [];
  vscodeStub.env.remoteName = undefined;
});

const HASH = "cdef0123456789abcdef0123456789";

// A project with a deck DVC keeps in its cache, linked as `cache.type` says
function makeProject(name: string, objectDir = "files/md5/ab") {
  const cacheDir = path.join(root, name, "drive", "dvc-cache");
  const object = path.join(cacheDir, objectDir, HASH);
  const deck = path.join(root, name, "project", "deck.pptx");
  fs.mkdirSync(path.dirname(object), { recursive: true });
  fs.mkdirSync(path.dirname(deck), { recursive: true });
  fs.writeFileSync(object, "slides");
  fs.chmodSync(object, 0o444);
  return { cacheDir, object, deck };
}

test("isAppFile", () => {
  for (const name of ["deck.pptx", "a/Notes.DOCX", "data.xlsx", "fig.pdf"]) {
    assert.equal(isAppFile(name), true, name);
  }
  // Opening a script or program can run it
  for (const name of ["run.sh", "run.command", "setup.exe", "a.py", "data"]) {
    assert.equal(isAppFile(name), false, name);
  }
});

test("getMissingReason", () => {
  const { cacheDir, object, deck } = makeProject("missing");
  assert.equal(getMissingReason(deck), "deck.pptx not found");
  fs.symlinkSync(object, deck);
  assert.equal(getMissingReason(deck), undefined);
  // The cache is there without the file, e.g., it was never pulled
  fs.rmSync(object, { force: true });
  assert.match(getMissingReason(deck) ?? "", /missing from DVC cache/);
  // The cache itself is gone, e.g., its drive is unplugged
  fs.rmSync(cacheDir, { recursive: true });
  const reason = getMissingReason(deck) ?? "";
  assert.ok(reason.includes(`DVC cache at ${cacheDir}, which`), reason);
  // A link of the user's own
  fs.unlinkSync(deck);
  fs.symlinkSync("../elsewhere/deck.pptx", deck);
  assert.match(getMissingReason(deck) ?? "", /links to missing file/);
});

test("copyOutOfDvcCache", async () => {
  const link = (name: string, objectDir?: string, hard = false) => {
    const made = makeProject(name, objectDir);
    (hard ? fs.linkSync : fs.symlinkSync)(made.object, made.deck);
    return made;
  };
  for (const { object, deck } of [
    link("symlink"),
    // How DVC 2 laid out its cache
    link("old-layout", "ab"),
    link("hardlink", undefined, true),
  ]) {
    assert.equal(await copyOutOfDvcCache(deck), true);
    assert.equal(fs.lstatSync(deck).isSymbolicLink(), false);
    fs.writeFileSync(deck, "edited");
    assert.equal(fs.readFileSync(object, "utf8"), "slides");
    assert.deepEqual(fs.readdirSync(path.dirname(deck)), ["deck.pptx"]);
    // Its own file now
    assert.equal(await copyOutOfDvcCache(deck), false);
    assert.equal(fs.readFileSync(deck, "utf8"), "edited");
  }
  // A link of the user's own stays one, unless it leads into the cache
  const { object, deck } = makeProject("own-link");
  const shared = path.join(root, "own-link", "shared.pptx");
  fs.writeFileSync(shared, "slides");
  fs.symlinkSync(shared, deck);
  assert.equal(await copyOutOfDvcCache(deck), false);
  assert.equal(fs.lstatSync(deck).isSymbolicLink(), true);
  fs.unlinkSync(shared);
  fs.symlinkSync(object, shared);
  assert.equal(await copyOutOfDvcCache(deck), true);
  assert.equal(fs.lstatSync(deck).isSymbolicLink(), false);
  assert.equal(fs.lstatSync(shared).isSymbolicLink(), true);
  // It's no more open to others than it was, and can be saved
  const secret = makeProject("private");
  fs.chmodSync(secret.object, 0o400);
  fs.symlinkSync(secret.object, secret.deck);
  await copyOutOfDvcCache(secret.deck);
  assert.equal(fs.statSync(secret.deck).mode & 0o777, 0o600);
  // Opening one twice copies it once
  const twice = link("twice");
  assert.deepEqual(
    await Promise.all([
      copyOutOfDvcCache(twice.deck),
      copyOutOfDvcCache(twice.deck),
    ]),
    [true, true],
  );
  assert.equal(fs.readFileSync(twice.deck, "utf8"), "slides");
});

test("copyOutOfDvcCache keeps what the pipeline writes meanwhile", async () => {
  const { object, deck } = makeProject("rewritten");
  const { copyFile } = fs.promises;
  after(() => {
    fs.promises.copyFile = copyFile;
  });
  const copyThen = (rewrite: () => void) => {
    fs.promises.copyFile = async (...args) => {
      fs.promises.copyFile = copyFile;
      await copyFile(...args);
      fs.unlinkSync(deck);
      rewrite();
    };
  };
  // As a file of its own
  fs.symlinkSync(object, deck);
  copyThen(() => fs.writeFileSync(deck, "rebuilt"));
  assert.equal(await copyOutOfDvcCache(deck), false);
  assert.equal(fs.readFileSync(deck, "utf8"), "rebuilt");
  // As a link to another object, which is copied instead
  const rebuilt = path.join(path.dirname(object), `a${HASH.slice(1)}`);
  fs.writeFileSync(rebuilt, "rebuilt again");
  fs.unlinkSync(deck);
  fs.symlinkSync(object, deck);
  copyThen(() => fs.symlinkSync(rebuilt, deck));
  assert.equal(await copyOutOfDvcCache(deck), true);
  assert.equal(fs.lstatSync(deck).isSymbolicLink(), false);
  assert.equal(fs.readFileSync(deck, "utf8"), "rebuilt again");
  assert.deepEqual(fs.readdirSync(path.dirname(deck)), ["deck.pptx"]);
});

test("getUnsafeReason", () => {
  const dir = path.join(root, "unsafe");
  fs.mkdirSync(path.join(dir, "Tool.app"), { recursive: true });
  fs.mkdirSync(path.join(dir, "talk.key"));
  for (const name of ["paper.pdf", "run.command", "program"]) {
    fs.writeFileSync(path.join(dir, name), "");
  }
  const getReason = (name: string, target?: string) => {
    if (target) {
      fs.symlinkSync(target, path.join(dir, name));
    }
    return getUnsafeReason(path.join(dir, name));
  };
  assert.equal(getReason("paper.pdf"), undefined);
  assert.equal(getReason("latest.pdf", "paper.pdf"), undefined);
  assert.match(getReason("a.pdf", "run.command") ?? "", /another kind of file/);
  assert.match(getReason("b.pdf", "program") ?? "", /another kind of file/);
  assert.match(getReason("c.pdf", "Tool.app") ?? "", /is a folder/);
  assert.match(getReason("talk.key") ?? "", /is a folder/);
  assert.match(getReason("run.command") ?? "", /Can't open this kind/);
});

test("openInApp", async () => {
  const { object, deck } = makeProject("open");
  const makeUri = (fsPath: string) =>
    ({
      scheme: "file",
      fsPath,
      toString: () => pathToFileURL(fsPath).href,
    }) as never;
  const uri = makeUri(deck);
  await openInApp(uri);
  assert.deepEqual([opened, errors], [[], ["deck.pptx not found"]]);
  fs.symlinkSync(object, deck);
  await openInApp(uri);
  assert.equal(fs.lstatSync(deck).isSymbolicLink(), false);
  // A string, since VS Code encodes the name in a Uri twice
  assert.deepEqual(opened, [pathToFileURL(deck).href]);
  // Windows needs its drive's colon as is
  await openInApp({
    scheme: "file",
    fsPath: deck,
    toString: () => "file:///c%3A/a%20b/%231.pptx",
  } as never);
  assert.equal(opened[1], "file:///c:/a%20b/%231.pptx");
  // Neither a script nor a document that leads to one runs
  opened = [];
  errors = [];
  const script = path.join(path.dirname(deck), "run.command");
  const paper = path.join(path.dirname(deck), "paper.pdf");
  fs.writeFileSync(script, "");
  fs.symlinkSync(script, paper);
  await openInApp(makeUri(script));
  await openInApp(makeUri(paper));
  assert.deepEqual(opened, []);
  assert.equal(errors.length, 2);
  // On a server, where this machine's apps can't reach it, what an editor
  // can show opens in one
  errors = [];
  vscodeStub.env.remoteName = "ssh-remote";
  const paperUri = makeUri(paper);
  await openInApp(uri);
  await openInApp(paperUri);
  assert.deepEqual(errors, []);
  assert.deepEqual(commands, [
    ["vscode.open", uri],
    ["vscode.openWith", paperUri, "calkit.pdfReview"],
  ]);
  commands = [];
  const notesUri = makeUri("/server/notes.docx");
  await openInApp(notesUri);
  assert.match(errors[0], /isn't on this machine/);
  assert.deepEqual(commands, [["revealInExplorer", notesUri]]);
  assert.deepEqual(opened, []);
});
