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

  // A file with what the library would leave out made so it shows, e.g.,
  // the values and figures Calkit puts in linked decks
  async function prepare(bytes) {
    const zip = await JSZip.loadAsync(bytes);
    const images = {};
    for (const [path, file] of Object.entries(zip.files)) {
      const type = IMAGE_TYPES[path.split(".").pop().toLowerCase()];
      if (type && /^ppt\/media\/(?!image)/.test(path)) {
        // It only reads pictures named as PowerPoint names them
        images[path] = `data:${type};base64,${await file.async("base64")}`;
      } else if (/^ppt\/slides\/[^/]+\.xml$/.test(path)) {
        // It skips fields, which are text runs with an ID and a type
        const xml = await file.async("string");
        zip.file(
          path,
          xml
            .replace(/<a:fld\b[^>]*?(\/?)>/g, "<a:r$1>")
            .replace(/<\/a:fld>/g, "</a:r>"),
        );
      }
    }
    return { data: await zip.generateAsync({ type: "arraybuffer" }), images };
  }

  // Draw a file out of sight, then put it in place of the last one, which
  // stays if it can't be, e.g., since it's only partly written
  async function load(bytes) {
    const id = ++nLoads;
    const stage = document.createElement("div");
    stage.className = "stage drawing";
    viewport.append(stage);
    try {
      const { data, images } = await prepare(bytes);
      const previewer = pptxPreview.init(stage, { width: SLIDE_WIDTH });
      const drawing = previewer.preview(data);
      // It looks pictures up here as it reads each slide
      Object.assign(previewer.pptx.medias, images);
      await drawing;
    } catch (error) {
      console.error(error);
      stage.remove();
      if (id === nLoads) {
        status.textContent = "Couldn't show file";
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
    status.textContent = "";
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
