/**
 * A page for looking at an artifact, e.g., a DVC-tracked PDF or a Plotly
 * figure, on its own or as one side of a pull request's diff.
 *
 * This exists because the panel can't do it. A panel lives in the host
 * page's DOM, so that page's content security policy decides what it may
 * embed, and GitHub's forbids the frames and objects a PDF or a notebook
 * needs. An extension page carries its own policy, so the artifact can
 * simply be rendered.
 */
import { send } from "../../core/messages";
import { parseFigure, type PlotlyFigure } from "../../core/plotly";
import { clear, el, errorMessage, loading } from "../../core/ui";

const app = document.getElementById("app") as HTMLElement;

type Kind = "image" | "pdf" | "html" | "text" | "json" | "other";

// What a file read through its hub is, which a URL's response says itself
const MEDIA_TYPES: Record<string, string> = {
  png: "image/png",
  jpg: "image/jpeg",
  jpeg: "image/jpeg",
  gif: "image/gif",
  webp: "image/webp",
  svg: "image/svg+xml",
  pdf: "application/pdf",
  html: "text/html",
  htm: "text/html",
};

function kindFor(path: string): Kind {
  if (/\.(png|jpe?g|gif|webp|svg)$/i.test(path)) {
    return "image";
  }
  if (/\.pdf$/i.test(path)) {
    return "pdf";
  }
  if (/\.html?$/i.test(path)) {
    return "html";
  }
  if (/\.json$/i.test(path)) {
    return "json";
  }
  if (/\.(txt|md|csv|tsv|ya?ml|log)$/i.test(path)) {
    return "text";
  }
  return "other";
}

async function render(): Promise<void> {
  const showFigure = async (figure: PlotlyFigure): Promise<void> => {
    // As tall as the figure says, or else in proportion to the pane's
    // width, and never taller than the pane
    const height =
      typeof figure.layout.height === "number"
        ? `${figure.layout.height}px`
        : "75vw";
    const plot = el("div", {
      style: {
        width: "100%",
        height: `min(${height}, calc(100vh - ${embedded ? 24 : 120}px))`,
      },
    });
    main.append(plot);
    // Loaded only once there's a figure to draw, since Plotly is larger
    // than the rest of the extension put together
    try {
      const { default: Plotly } = (await import(
        // @ts-expect-error The bundle has no types
        "plotly.js-strict-dist-min"
      )) as {
        default: {
          newPlot(root: HTMLElement, figure: object): Promise<unknown>;
        };
      };
      await Plotly.newPlot(plot, {
        data: figure.data,
        layout: {
          ...figure.layout,
          autosize: true,
          width: undefined,
          height: undefined,
        },
        frames: figure.frames,
        // Ours rather than the file's, which could turn on editing or
        // sending the figure elsewhere
        config: { responsive: true, displaylogo: false },
      });
    } catch (e) {
      plot.remove();
      throw e;
    }
  };
  const params = new URLSearchParams(window.location.search);
  const url = params.get("url");
  const path = params.get("path") ?? "artifact";
  const hubFileUrl = params.get("hubUrl");
  // A file in Git has no URL, so it's read through its project's hub
  const owner = params.get("owner");
  const project = params.get("project");
  // Embedded in an overlay on the page the artifact was opened from, the
  // surrounding frame already names the file and offers the same links
  const embedded = params.get("embedded") === "1";
  const name = path.split("/").pop() ?? path;
  document.title = `${name} · Calkit`;
  clear(app);
  if (!embedded) {
    app.append(
      el("header", {}, [
        el("span", { text: name }),
        el("span", { class: "spacer" }),
        hubFileUrl
          ? el("a", {
              class: "small",
              text: "Open in Calkit",
              href: hubFileUrl,
              style: { color: "#ffffff" },
            })
          : null,
      ]),
    );
  }
  const main = el("main", { class: "stack" });
  app.append(main);
  if (!embedded) {
    main.append(el("div", { class: "dim small", text: path }));
  }
  if (!url && !(owner && project)) {
    main.append(
      errorMessage("No artifact URL was given. Open this from the panel."),
    );
    return;
  }
  const kind = kindFor(path);
  const status = el("div", { class: "small" });
  main.append(status);
  clear(status).append(loading("Fetching the artifact"));
  let dataUrl: string;
  try {
    if (url) {
      // Fetched through the service worker, which holds the storage host
      // permission; this page has no business fetching object storage itself
      dataUrl = await send({ type: "content.dataUrl", url });
    } else {
      const item = await send({
        type: "project.contents",
        owner: owner ?? "",
        project: project ?? "",
        path,
        ref: params.get("ref") ?? undefined,
        hubUrl: params.get("hub") ?? undefined,
      });
      // A small file comes inline; a larger one as a link to a copy
      if (item.content != null) {
        const extension = name.split(".").pop()?.toLowerCase() ?? "";
        const mediaType = MEDIA_TYPES[extension] ?? "application/octet-stream";
        dataUrl = `data:${mediaType};base64,${item.content}`;
      } else if (item.url) {
        dataUrl = await send({ type: "content.dataUrl", url: item.url });
      } else {
        throw new Error("Nothing stored for this file");
      }
    }
  } catch (e) {
    clear(status).append(
      errorMessage(e instanceof Error ? e.message : String(e)),
    );
    if (url) {
      status.append(
        el("div", { class: "actions" }, [
          el("a", { class: "small", text: "Download instead", href: url }),
        ]),
      );
    }
    return;
  }
  status.remove();
  if (kind === "image") {
    const image = el("img", { style: { maxWidth: "100%" } });
    image.src = dataUrl;
    main.append(image);
    return;
  }
  if (kind === "text" || kind === "json") {
    const bytes = Uint8Array.from(
      atob(dataUrl.slice(dataUrl.indexOf(",") + 1)),
      (c) => c.charCodeAt(0),
    );
    const text = new TextDecoder().decode(bytes);
    // Results and settings are JSON too, so only what reads as a Plotly
    // figure is drawn as one
    const figure = kind === "json" ? parseFigure(text) : null;
    if (figure) {
      try {
        await showFigure(figure);
        return;
      } catch (e) {
        main.append(
          errorMessage(
            `Could not draw figure: ${
              e instanceof Error ? e.message : String(e)
            }`,
          ),
        );
      }
    }
    main.append(
      el("pre", {
        text,
        style: {
          whiteSpace: "pre-wrap",
          overflowX: "auto",
          fontSize: "12px",
        },
      }),
    );
    return;
  }
  // A PDF gets Chrome's own viewer; notebook HTML is sandboxed, so
  // whatever it contains can't reach this page or the extension
  const frame = el("iframe", {
    style: {
      width: "100%",
      // Filling the overlay rather than leaving room for a header it
      // doesn't draw
      height: embedded ? "calc(100vh - 24px)" : "80vh",
      border: "1px solid var(--ck-border)",
      borderRadius: "6px",
    },
  });
  if (kind === "html") {
    frame.setAttribute("sandbox", "");
  }
  frame.src = dataUrl;
  main.append(frame);
}

void render();
