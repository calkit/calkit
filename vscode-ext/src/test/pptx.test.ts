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
type Listener = (uri: Uri) => void;
let onChange: Listener;
let onCreate: Listener;
let onDelete: Listener;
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
        onDidChange: (listener: Listener) => {
          onChange = listener;
        },
        onDidCreate: (listener: Listener) => {
          onCreate = listener;
        },
        onDidDelete: (listener: Listener) => {
          onDelete = listener;
        },
        dispose: () => undefined,
      };
    },
  },
};
const originalRequire = (Module as any).prototype.require;
(Module as any).prototype.require = function (id: string) {
  return id === "vscode" ? vscodeStub : originalRequire.apply(this, arguments);
};

import JSZip from "jszip";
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
  onChange(makeUri(path.join(root, "other.pptx")));
  const second = await getNext(() => onChange(makeUri(deck)));
  assert.equal(Buffer.from(second.data ?? []).toString(), "two");
  // Its stage runs, which deletes it, then makes it again
  fs.rmSync(deck);
  const gone = await getNext(() => onDelete(makeUri(deck)));
  assert.deepEqual(gone, { type: "error", message: "deck.pptx not found" });
  fs.writeFileSync(deck, "three");
  const third = await getNext(() => onCreate(makeUri(deck)));
  assert.equal(Buffer.from(third.data ?? []).toString(), "three");
  assert.equal(sent.length, 4);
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

const extensionDir = path.join(__dirname, "..", "..");
const { JSDOM } = require("jsdom");

// The page with the libraries it loads in VS Code, and a way to send it a
// file and wait until it's dealt with
function openPage() {
  const html = buildPptxPreviewHtml("abc", "csp:", "s.css", [], true);
  const { window } = new JSDOM(html, { runScripts: "outside-only" });
  window.setImmediate = setImmediate;
  window.ResizeObserver = class {
    observe() {}
  };
  window.console.error = () => undefined;
  window.acquireVsCodeApi = () => ({
    getState: () => undefined,
    setState: () => undefined,
    postMessage: () => undefined,
  });
  for (const script of [
    "node_modules/jszip/dist/jszip.min.js",
    "node_modules/pptx-preview/dist/pptx-preview.umd.js",
    "media/pptx.js",
  ]) {
    window.eval(fs.readFileSync(path.join(extensionDir, script), "utf8"));
  }
  const { document } = window;
  const getText = (id: string) => document.getElementById(id).textContent;
  const getSlides = (): any[] => [
    ...document.querySelectorAll(".pptx-preview-slide-wrapper"),
  ];
  const post = (data: Uint8Array) =>
    window.dispatchEvent(
      new window.MessageEvent("message", {
        data: { type: "slides", data: new window.Uint8Array(data) },
      }),
    );
  return {
    window,
    post,
    send: async (data: Uint8Array) => {
      // Cleared so the same message twice is seen again
      document.getElementById("status").textContent = "Loading";
      post(data);
      for (let i = 0; getText("status") === "Loading"; i++) {
        assert.ok(i < 1000, "never finished loading");
        await new Promise((resolve) => setTimeout(resolve, 10));
      }
      return getText("status");
    },
    getPosition: () => getText("position"),
    getTexts: () => getSlides().map((slide) => slide.textContent.trim()),
    getImages: (): string[] =>
      [...document.querySelectorAll(".stage img")].map((img) => img.src),
  };
}

// A deck of three slides with a picture each, named in a field, changed by
// what's asked of its parts
async function makeDeck(
  edit: (zip: JSZip, change: typeof changePart) => Promise<void> = async () =>
    undefined,
): Promise<Uint8Array> {
  const deck = path.join(extensionDir, "..", "test", "figures.pptx");
  const zip = await JSZip.loadAsync(fs.readFileSync(deck));
  for (const i of [1, 2, 3]) {
    await changePart(zip, `ppt/slides/slide${i}.xml`, (xml) =>
      xml.replace(
        "</p:spTree>",
        `<p:sp><p:nvSpPr><p:cNvPr id="99" name="n"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>
<p:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="999999" cy="999999"/></a:xfrm></p:spPr>
<p:txBody><a:bodyPr/><a:p><a:fld id="{0}" type="calkit"><a:rPr/><a:t>Slide ${i}</a:t></a:fld></a:p></p:txBody>
</p:sp></p:spTree>`,
      ),
    );
  }
  await edit(zip, changePart);
  return zip.generateAsync({ type: "uint8array" });
}

async function changePart(
  zip: JSZip,
  name: string,
  change: (xml: string) => string,
): Promise<void> {
  const xml = await zip.file(name)!.async("string");
  const changed = change(xml);
  assert.notEqual(changed, xml, `${name} unchanged`);
  zip.file(name, changed);
}

test("the page shows the slides a deck lists, with their pictures", async () => {
  const page = openPage();
  assert.equal(await page.send(await makeDeck()), "");
  assert.equal(page.getPosition(), "1 / 3");
  assert.deepEqual(page.getTexts(), ["Slide 1", "Slide 2", "Slide 3"]);
  const nImages = page.getImages().length;
  assert.ok(nImages >= 3);
  // Moved and removed in the list, as a script does, keeping the files
  const edited = await makeDeck((zip, change) =>
    change(zip, "ppt/presentation.xml", (xml) =>
      xml.replace(
        /(<p:sldId [^>]*>)(<p:sldId [^>]*>)(<p:sldId [^>]*>)/,
        "$3$1",
      ),
    ),
  );
  assert.equal(await page.send(edited), "");
  assert.equal(page.getPosition(), "1 / 2");
  assert.deepEqual(page.getTexts(), ["Slide 3", "Slide 1"]);
  // Pictures with names of their own, as Calkit gives figures, and SVGs
  const renamed = await makeDeck(async (zip, change) => {
    const names = { "image1.png": "calkit-a.png", "image2.png": "image2.svg" };
    for (const [from, to] of Object.entries(names)) {
      const data = await zip.file(`ppt/media/${from}`)!.async("uint8array");
      zip.remove(`ppt/media/${from}`).file(`ppt/media/${to}`, data);
    }
    for (const i of [1, 2]) {
      await change(zip, `ppt/slides/_rels/slide${i}.xml.rels`, (xml) =>
        Object.entries(names).reduce(
          (out, [from, to]) => out.replace(from, to),
          xml,
        ),
      );
    }
  });
  assert.equal(await page.send(renamed), "");
  const images = page.getImages();
  assert.equal(images.length, nImages);
  assert.ok(images.every((src) => /^data:image\/(png|svg\+xml);/.test(src)));
  assert.ok(images.some((src) => src.startsWith("data:image/svg+xml;")));
  // One only linked to, so its place is blank
  const linked = await makeDeck((zip, change) =>
    change(zip, "ppt/slides/slide2.xml", (xml) =>
      xml.replace(/r:embed=/g, "r:link="),
    ),
  );
  assert.equal(await page.send(linked), "");
  assert.deepEqual(page.getTexts(), ["Slide 1", "Slide 2", "Slide 3"]);
  assert.ok(page.getImages().every((src) => src.startsWith("data:image/")));
});

test("the page says what of a deck it can't show", async () => {
  const page = openPage();
  // A picture with nothing in it, which the library stops at
  const cut = await makeDeck((zip, change) =>
    change(zip, "ppt/slides/slide2.xml", (xml) =>
      xml.replace(/<a:blip\b[^>]*\/>|<a:blip\b[\s\S]*?<\/a:blip>/g, ""),
    ),
  );
  assert.equal(await page.send(cut), "Only 1 of 3 slides could be shown");
  assert.deepEqual(page.getTexts(), ["Slide 1"]);
  // One that isn't there doesn't take the others with it
  const missing = await makeDeck(async (zip) => {
    zip.remove("ppt/slides/slide1.xml");
  });
  assert.equal(await page.send(missing), "Only 2 of 3 slides could be shown");
  assert.deepEqual(page.getTexts(), ["Slide 2", "Slide 3"]);
  // The last slides stay when there are none to show instead
  const none = await makeDeck(async (zip) => {
    [1, 2, 3].forEach((i) => zip.remove(`ppt/slides/slide${i}.xml`));
  });
  assert.equal(await page.send(none), "Couldn't show any slides");
  const strict = await makeDeck((zip, change) =>
    change(zip, "ppt/presentation.xml", (xml) =>
      xml.replace(
        "http://schemas.openxmlformats.org/presentationml/2006/main",
        "http://purl.oclc.org/ooxml/presentationml/main",
      ),
    ),
  );
  assert.equal(await page.send(strict), "Can't preview Strict Open XML files");
  assert.equal(await page.send(Buffer.from("partial")), "Couldn't show file");
  const huge = await makeDeck(async (zip) => {
    zip.file("ppt/big.xml", new Uint8Array(51e6));
  });
  assert.equal(await page.send(huge), "File too large to preview");
  assert.deepEqual(page.getTexts(), ["Slide 2", "Slide 3"]);
  assert.equal(page.getPosition(), "1 / 2");
  // A tag left open doesn't hang it
  const open = await makeDeck((zip, change) =>
    change(zip, "ppt/slides/slide1.xml", (xml) =>
      xml.replace("</p:spTree>", `${"<a:fld ".repeat(6000)}</p:spTree>`),
    ),
  );
  const start = Date.now();
  assert.equal(await page.send(open), "Only 2 of 3 slides could be shown");
  assert.ok(Date.now() - start < 5000);
});

test("the page draws only the latest file it's sent", async () => {
  const page = openPage();
  const { init } = page.window.pptxPreview;
  let nDrawn = 0;
  page.window.pptxPreview.init = (...args: unknown[]) => {
    nDrawn++;
    return init(...args);
  };
  const older = await makeDeck();
  const deck = await makeDeck((zip, change) =>
    change(zip, "ppt/presentation.xml", (xml) =>
      xml.replace(/<p:sldId [^>]*>/, ""),
    ),
  );
  page.post(older);
  assert.equal(await page.send(deck), "");
  await new Promise((resolve) => setTimeout(resolve, 200));
  assert.deepEqual(page.getTexts(), ["Slide 2", "Slide 3"]);
  assert.equal(nDrawn, 1);
});
