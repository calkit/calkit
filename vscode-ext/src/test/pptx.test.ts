import assert from "node:assert/strict";
import * as fs from "node:fs";
import * as Module from "node:module";
import * as os from "node:os";
import * as path from "node:path";
import test, { after } from "node:test";

type Uri = { scheme: string; fsPath: string };
const makeUri = (fsPath: string, scheme = "file"): Uri => ({
  scheme,
  fsPath,
});
// What the provider listens for
let onFileChange: (uri: Uri) => void = () => undefined;
let nWatchers = 0;
const vscodeStub = {
  UIKind: { Desktop: 1, Web: 2 },
  env: { remoteName: undefined, uiKind: 1 },
  Uri: {
    joinPath: (uri: Uri, ...names: string[]) =>
      makeUri(path.join(uri.fsPath, ...names), uri.scheme),
  },
  RelativePattern: class {},
  workspace: {
    // A Buffer, as VS Code's own gives for a file on disk
    fs: { readFile: (uri: Uri) => fs.promises.readFile(uri.fsPath) },
    createFileSystemWatcher: () => {
      nWatchers++;
      return {
        onDidChange: (listener: typeof onFileChange) => {
          onFileChange = listener;
        },
        onDidCreate: () => undefined,
        onDidDelete: () => undefined,
        dispose: () => undefined,
      };
    },
  },
};
const originalRequire = (Module as any).prototype.require;
(Module as any).prototype.require = function (id: string) {
  return id === "vscode" ? vscodeStub : originalRequire.apply(this, arguments);
};

import { PptxPreviewProvider, buildPptxPreviewHtml } from "../pptx/view";

const root = fs.mkdtempSync(path.join(os.tmpdir(), "calkit-pptx-"));
after(() => {
  (Module as any).prototype.require = originalRequire;
  fs.rmSync(root, { recursive: true, force: true });
});

test("the preview sends its page the file, and again when it changes", async () => {
  const open = (uri: Uri) => {
    const sent: { type: string; data?: Uint8Array; message?: string }[] = [];
    let send: (msg: object) => void = () => undefined;
    let notify: () => void = () => undefined;
    new PptxPreviewProvider(makeUri("/ext") as never, () => "abc")
      // Only what the provider uses
      .resolveCustomEditor(
        { uri } as never,
        {
          onDidDispose: () => undefined,
          webview: {
            asWebviewUri: (u: Uri) => u.fsPath,
            onDidReceiveMessage: (listener: typeof send) => {
              send = listener;
            },
            postMessage: async (msg: (typeof sent)[0]) => {
              sent.push(msg);
              notify();
            },
          },
        } as never,
      );
    const getNext = (act: () => void) =>
      new Promise<(typeof sent)[0]>((resolve) => {
        notify = () => resolve(sent[sent.length - 1]);
        act();
      });
    return { sent, getNext, ready: () => send({ type: "ready" }) };
  };
  const deck = path.join(root, "deck.pptx");
  fs.writeFileSync(deck, "one");
  const { sent, getNext, ready } = open(makeUri(deck));
  const first = await getNext(ready);
  // A Buffer would reach the page as JSON
  assert.equal(first.data?.constructor, Uint8Array);
  assert.equal(Buffer.from(first.data ?? []).toString(), "one");
  // Another file beside it changes nothing
  fs.writeFileSync(deck, "two");
  onFileChange(makeUri(path.join(root, "other.pptx")));
  const second = await getNext(() => onFileChange(makeUri(deck)));
  assert.equal(Buffer.from(second.data ?? []).toString(), "two");
  // Gone, e.g., since its stage is making it again
  fs.rmSync(deck);
  const gone = await getNext(() => onFileChange(makeUri(deck)));
  assert.deepEqual(gone, { type: "error", message: "deck.pptx not found" });
  assert.equal(sent.length, 3);
  // A committed version never changes
  open(makeUri(deck, "git"));
  assert.equal(nWatchers, 1);
});

test("buildPptxPreviewHtml", () => {
  const html = buildPptxPreviewHtml("abc", "csp:", "s.css", ["a.js"], true);
  const policy = /Security-Policy" content="([^"]*)"/.exec(html)?.[1] ?? "";
  // Nothing from the network, nor scripts from slides
  assert.match(policy, /^default-src 'none'; script-src 'nonce-abc';/);
  assert.match(policy, /img-src data: blob:;/);
  assert.match(html, /<script nonce="abc" src="a.js"><\/script>/);
  assert.match(html, /Open in Default App/);
  // This machine's apps can't open what isn't on it
  assert.doesNotMatch(
    buildPptxPreviewHtml("abc", "csp:", "s.css", [], false),
    /Open in Default App/,
  );
});
