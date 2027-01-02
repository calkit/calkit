// The PowerPoint preview's page: draws the file it's sent as messages, one
// slide at a time, scaled to fit, keeping its place when the file changes
(function () {
  // What slides are drawn at before they're scaled
  const SLIDE_WIDTH = 960;
  const IMAGE_TYPES = {
    bmp: "image/bmp",
    gif: "image/gif",
    jpeg: "image/jpeg",
    jpg: "image/jpeg",
    png: "image/png",
    svg: "image/svg+xml",
    webp: "image/webp",
  };
  // Most a file can unpack to before this page would run out of memory,
  // with less for its XML, which takes many times its size to read
  const MAX_SIZE = 1e9;
  const MAX_XML_SIZE = 50e6;
  const PARTS = "application/vnd.openxmlformats-officedocument";
  const NS = {
    content: "http://schemas.openxmlformats.org/package/2006/content-types",
    drawing: "http://schemas.openxmlformats.org/drawingml/2006/main",
    links: "http://schemas.openxmlformats.org/package/2006/relationships",
    office:
      "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    slides: "http://schemas.openxmlformats.org/presentationml/2006/main",
  };
  // What shows where a picture isn't in the file: nothing
  const BLANK_IMAGE =
    "data:image/gif;base64,R0lGODlhAQABAAAAACH5BAEKAAEALAAAAAABAAEAAAICTAEAOw==";
  const BLANK_IMAGE_ID = "calkit-blank";
  const vscode = acquireVsCodeApi();
  const viewport = document.getElementById("viewport");
  const status = document.getElementById("status");
  const position = document.getElementById("position");
  const previous = document.getElementById("previous");
  const next = document.getElementById("next");
  let current = (vscode.getState() || {}).current || 0;
  let slides = [];
  let nLoads = 0;

  function fit() {
    const slide = slides[current];
    const stage = viewport.firstElementChild;
    if (!slide || !stage || viewport.clientWidth === 0) {
      return;
    }
    const height = parseFloat(slide.style.height);
    stage.style.zoom = String(
      Math.min(
        viewport.clientWidth / SLIDE_WIDTH,
        viewport.clientHeight / height,
      ),
    );
  }

  function show(index) {
    current = Math.max(0, Math.min(index, slides.length - 1));
    slides.forEach((slide, i) => {
      slide.style.display = i === current ? "block" : "none";
    });
    position.textContent = slides.length
      ? `${current + 1} / ${slides.length}`
      : "";
    previous.disabled = current === 0;
    next.disabled = current >= slides.length - 1;
    vscode.setState({ current });
    fit();
  }

  // An error whose message is for the person looking at the preview
  function makeError(message) {
    return Object.assign(new Error(message), { isShown: true });
  }

  function parseXml(text) {
    const doc = new DOMParser().parseFromString(text, "application/xml");
    if (doc.getElementsByTagName("parsererror").length) {
      throw new Error("Invalid XML");
    }
    return doc;
  }

  function getRelsPath(path) {
    return path.replace(/([^/]+)$/, "_rels/$1.rels");
  }

  // Where a link in a part goes, from the top of the file
  function getTargetPath(path, target) {
    return decodeURI(new URL(target, `http://file/${path}`).pathname.slice(1));
  }

  // Make a slide, layout, or master's XML what the library can read
  function fixPart(doc, rels) {
    // It skips fields, e.g., the values Calkit puts in sentences, which are
    // text runs with an ID and a type
    for (const field of [...doc.getElementsByTagNameNS(NS.drawing, "fld")]) {
      const run = doc.createElementNS(NS.drawing, "a:r");
      run.append(...field.childNodes);
      field.replaceWith(run);
    }
    // It fails on a picture that isn't in the file, e.g., one only linked to
    const links = [...rels.getElementsByTagNameNS(NS.links, "Relationship")];
    const embedded = new Set(
      links
        .filter((link) => link.getAttribute("TargetMode") !== "External")
        .map((link) => link.getAttribute("Id")),
    );
    const missing = [...doc.getElementsByTagNameNS(NS.drawing, "blip")].filter(
      (blip) => !embedded.has(blip.getAttributeNS(NS.office, "embed")),
    );
    if (missing.length) {
      missing.forEach((blip) =>
        blip.setAttributeNS(NS.office, "r:embed", BLANK_IMAGE_ID),
      );
      const link = rels.createElementNS(NS.links, "Relationship");
      link.setAttribute("Id", BLANK_IMAGE_ID);
      link.setAttribute("Type", `${NS.office}/image`);
      link.setAttribute("Target", BLANK_IMAGE_ID);
      rels.documentElement.append(link);
    }
  }

  // A file made so the library shows all of it, in order, with the pictures
  // it wouldn't find and how many slides it should have
  async function prepare(bytes) {
    const zip = await JSZip.loadAsync(bytes);
    const serializer = new XMLSerializer();
    const read = async (path) => parseXml(await zip.file(path).async("string"));
    const write = (path, doc) =>
      zip.file(path, serializer.serializeToString(doc));
    // Nothing is unpacked until it's known to fit
    let size = 0;
    let xmlSize = 0;
    zip.forEach((path, file) => {
      const fileSize = file.dir ? 0 : file._data.uncompressedSize;
      size += fileSize;
      xmlSize += /\.(xml|rels)$/i.test(path) ? fileSize : 0;
    });
    // Written so a size that's missing counts as too large
    if (!(size <= MAX_SIZE && xmlSize <= MAX_XML_SIZE)) {
      throw makeError("File too large to preview");
    }
    // It only reads pictures named as PowerPoint names them, e.g., not the
    // figures Calkit puts in linked decks, and no SVGs, so it's given them all
    const images = { [BLANK_IMAGE_ID]: BLANK_IMAGE };
    for (const file of zip.file(/^ppt\/media\//)) {
      const type = IMAGE_TYPES[file.name.split(".").pop().toLowerCase()];
      if (type) {
        images[file.name] = `data:${type};base64,${await file.async("base64")}`;
        zip.remove(file.name);
      }
    }
    // It reads every slide in the file, by number, so the ones the deck
    // lists are numbered in its order and the rest left out
    const deckPath = "ppt/presentation.xml";
    const [deck, deckRels, types] = await Promise.all([
      read(deckPath),
      read(getRelsPath(deckPath)),
      read("[Content_Types].xml"),
    ]);
    // The library can't read one saved as Strict Open XML
    if (deck.documentElement.namespaceURI !== NS.slides) {
      throw makeError("Can't preview Strict Open XML files");
    }
    const slidePaths = new Map(
      [...deckRels.getElementsByTagNameNS(NS.links, "Relationship")].map(
        (link) => [
          link.getAttribute("Id"),
          getTargetPath(deckPath, link.getAttribute("Target")),
        ],
      ),
    );
    const listed = [...deck.getElementsByTagNameNS(NS.slides, "sldId")].map(
      (slide) => slidePaths.get(slide.getAttributeNS(NS.office, "id")),
    );
    const getParts = (kind) =>
      [...types.getElementsByTagNameNS(NS.content, "Override")].filter(
        (part) =>
          part.getAttribute("ContentType") ===
          `${PARTS}.presentationml.${kind}+xml`,
      );
    const slides = [];
    for (const path of listed) {
      try {
        const doc = await read(path);
        const rels = await read(getRelsPath(path));
        fixPart(doc, rels);
        // They may move, so what they link to is given from the top
        for (const link of rels.getElementsByTagNameNS(
          NS.links,
          "Relationship",
        )) {
          const target = link.getAttribute("Target");
          if (
            link.getAttribute("TargetMode") !== "External" &&
            target !== BLANK_IMAGE_ID
          ) {
            link.setAttribute("Target", `/${getTargetPath(path, target)}`);
          }
        }
        slides.push([doc, rels]);
      } catch (error) {
        // The others still show, and the count says it's missing
        console.error(path, error);
      }
    }
    for (const part of getParts("slide")) {
      zip.remove(part.getAttribute("PartName").slice(1));
      part.remove();
    }
    slides.forEach(([doc, rels], i) => {
      const path = `ppt/slides/slide${i + 1}.xml`;
      write(path, doc);
      write(getRelsPath(path), rels);
      const part = types.createElementNS(NS.content, "Override");
      part.setAttribute("PartName", `/${path}`);
      part.setAttribute("ContentType", `${PARTS}.presentationml.slide+xml`);
      types.documentElement.append(part);
    });
    for (const part of [
      ...getParts("slideLayout"),
      ...getParts("slideMaster"),
    ]) {
      const path = part.getAttribute("PartName").slice(1);
      try {
        const doc = await read(path);
        const rels = await read(getRelsPath(path));
        fixPart(doc, rels);
        write(path, doc);
        write(getRelsPath(path), rels);
      } catch (error) {
        // Left for the library, which slides may not need it from
        console.error(path, error);
      }
    }
    write("[Content_Types].xml", types);
    return {
      data: await zip.generateAsync({ type: "arraybuffer" }),
      images,
      nSlides: listed.length,
    };
  }

  // Draw a file out of sight, then put it in place of the last one, which
  // stays if it can't be, e.g., since it's only partly written
  async function load(bytes) {
    const id = ++nLoads;
    const stage = document.createElement("div");
    stage.className = "stage drawing";
    let message = "";
    try {
      const { data, images, nSlides } = await prepare(bytes);
      if (id !== nLoads) {
        return;
      }
      viewport.append(stage);
      // Starting to draw clears the charts already showing, so they're put
      // back as they look
      const charts = [...viewport.querySelectorAll(".chart-node")].map(
        (chart) => [chart, chart.innerHTML],
      );
      const previewer = pptxPreview.init(stage, { width: SLIDE_WIDTH });
      const drawing = previewer.preview(data);
      charts.forEach(([chart, html]) => {
        chart.innerHTML = html;
      });
      // It looks pictures up here as it reads each slide
      Object.assign(previewer.pptx.medias, images);
      await drawing;
      // It stops at a slide it can't read without saying so
      const nDrawn = stage.querySelectorAll(
        ".pptx-preview-slide-wrapper",
      ).length;
      if (nDrawn < nSlides) {
        message = `Only ${nDrawn} of ${nSlides} slides could be shown`;
        if (nDrawn === 0) {
          throw makeError("Couldn't show any slides");
        }
      } else if (nSlides === 0) {
        message = "No slides";
      }
    } catch (error) {
      console.error(error);
      stage.remove();
      if (id === nLoads) {
        status.textContent = error.isShown
          ? error.message
          : "Couldn't show file";
      }
      return;
    }
    if (id !== nLoads) {
      stage.remove();
      return;
    }
    viewport.replaceChildren(stage);
    stage.classList.remove("drawing");
    slides = [...stage.querySelectorAll(".pptx-preview-slide-wrapper")];
    status.textContent = message;
    show(current);
  }

  previous.addEventListener("click", () => show(current - 1));
  next.addEventListener("click", () => show(current + 1));
  const openInApp = document.getElementById("open-in-app");
  if (openInApp) {
    openInApp.addEventListener("click", () =>
      vscode.postMessage({ type: "openInApp" }),
    );
  }
  window.addEventListener("keydown", (event) => {
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) {
      return;
    }
    if (event.key === "ArrowLeft") {
      show(current - 1);
    } else if (event.key === "ArrowRight") {
      show(current + 1);
    }
  });
  window.addEventListener("message", ({ data: msg }) => {
    if (msg.type === "slides") {
      void load(msg.data);
    } else if (msg.type === "error") {
      // Slides already showing stay, e.g., while a stage is remaking them
      nLoads++;
      status.textContent = msg.message;
    }
  });
  new ResizeObserver(fit).observe(viewport);
  vscode.postMessage({ type: "ready" });
})();
