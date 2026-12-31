/**
 * Content script for Google Docs, Slides, Sheets, and Drawings, which says
 * which projects the file on screen is in, and adds it to one.
 */
import {
  getGoogleFileRef,
  suggestGoogleExportPath,
  type GoogleFileKind,
  type GoogleFileRef,
} from "../core/detect";
import { getHubWebUrl, projectUrl } from "../core/hub-url";
import { runContentScript } from "../core/lifecycle";
import { RequestFailed, send } from "../core/messages";
import {
  renderFailure,
  renderHubPicker,
  renderProjectPicker,
} from "../core/pickers";
import type { GoogleFileProject } from "../core/types";
import {
  clear,
  el,
  errorMessage,
  type Launcher,
  loading,
  mountLauncher,
  mountPanel,
  type Panel,
  textInput,
} from "../core/ui";

const PANEL_ID = "calkit-google-panel";
const LAUNCHER_ID = "calkit-google-launcher";
// What each kind of file can be exported to, as the hub accepts them
const EXPORT_EXTENSIONS: Record<GoogleFileKind, string[]> = {
  presentation: [".pdf", ".pptx"],
  drawing: [".png", ".pdf", ".svg", ".jpg"],
  document: [".pdf", ".docx", ".md", ".txt"],
  spreadsheet: [".csv", ".xlsx", ".tsv", ".pdf"],
};

let panel: Panel | null = null;
let launcher: Launcher | null = null;
let hubWebUrl = "https://calkit.io";
// The file the button is for, so that moving between slides, which changes
// the URL, doesn't look it up again
let shownFileId: string | null = null;

/** Say on the button which projects the file is in. */
function showProjects(projects: GoogleFileProject[]): void {
  if (!launcher) {
    return;
  }
  if (projects.length === 1) {
    launcher.setLabel(
      `${projects[0].owner_name}/${projects[0].project_name}`,
      "match",
    );
  } else if (projects.length) {
    launcher.setLabel(`In ${projects.length} projects`, "match");
  } else {
    launcher.setLabel("Add to Calkit", "none");
  }
}

function renderProject(
  file: GoogleFileRef,
  project: GoogleFileProject,
): HTMLElement {
  const status = el("div", { class: "small" });
  const box = el(
    "div",
    { class: "muted-box stack", style: { marginTop: "8px" } },
    [
      el("div", {}, [
        el("a", {
          text: `${project.owner_name}/${project.project_name}`,
          href: projectUrl(hubWebUrl, project.owner_name, project.project_name),
        }),
        el("div", { class: "dim small", text: project.title }),
      ]),
    ],
  );
  if (!project.stages.length) {
    box.append(
      el("div", {
        class: "dim small",
        text: "No stage on default branch exports it",
      }),
    );
  }
  for (const stage of project.stages) {
    box.append(
      el("div", {}, [
        el("div", { class: "small", text: "Exported to" }),
        ...stage.outputs.map((out) => el("div", { class: "name", text: out })),
        el("div", { class: "dim small" }, [
          document.createTextNode(`by stage ${stage.name} `),
          stage.frozen
            ? el("span", {
                class: "badge info",
                text: "Frozen",
                title: `Only exported by 'calkit run --force ${stage.name}'`,
              })
            : null,
        ]),
      ]),
    );
  }
  // One row per file, however many places show it
  const shown = [...new Set(project.components.map((c) => c.path))];
  if (shown.length) {
    box.append(
      el("div", {}, [
        el("div", { class: "small", text: "Shows from project" }),
        ...shown.map((path) => el("div", { class: "name", text: path })),
      ]),
    );
  }
  box.append(status);
  // Whether it's been edited since the project last looked, which only
  // the project's collaborators are told
  if (project.recorded_modified_time && project.stages.length) {
    void send({
      type: "google.projectFile",
      owner: project.owner_name,
      project: project.project_name,
      fileId: file.id,
    })
      .then((info) => {
        if (info.modified_time === project.recorded_modified_time) {
          status.append(
            el("span", { class: "badge ok", text: "No new edits" }),
          );
          return;
        }
        const frozen = project.stages.every((stage) => stage.frozen);
        status.append(
          el("span", { class: "badge warn", text: "Unexported edits" }),
          el("div", {
            class: "dim small",
            style: { marginTop: "4px" },
            text: frozen
              ? `Export with 'calkit run --force ${project.stages[0].name}'`
              : "Run pipeline to export",
          }),
        );
      })
      .catch(() => undefined);
  }
  return box;
}

function renderAddForm(
  file: GoogleFileRef,
  activeProject: string,
  onAdded: (notice: string) => void,
): HTMLElement {
  const getOutputs = (): string[] => {
    const path = input.value.trim();
    // A presentation's PowerPoint copy goes next to its PDF, as for one
    // made on the hub
    return file.kind === "presentation" && /\.pdf$/i.test(path)
      ? [path, path.replace(/\.pdf$/i, ".pptx")]
      : [path];
  };
  const showHint = (): void => {
    const outputs = getOutputs();
    hint.textContent =
      outputs.length > 1
        ? `Also exported to ${outputs[1]}`
        : `Can be ${EXPORT_EXTENSIONS[file.kind].join(", ")}`;
  };
  const [owner, project] = activeProject.split("/");
  const input = textInput({
    value: suggestGoogleExportPath(file.kind, document.title),
    placeholder: "Path in project",
  });
  const hint = el("div", { class: "dim small" });
  const message = el("div", { class: "small" });
  const button = el("button", { class: "action", text: "Add" });
  input.addEventListener("input", showHint);
  showHint();
  button.addEventListener("click", async () => {
    button.disabled = true;
    clear(message).append(loading("Adding"));
    try {
      const stage = await send({
        type: "google.addFile",
        owner,
        project,
        fileId: file.id,
        outputs: getOutputs(),
      });
      onAdded(`Added to ${activeProject} as stage ${stage.name}`);
    } catch (e) {
      button.disabled = false;
      clear(message);
      if (e instanceof RequestFailed && e.notSignedIn) {
        message.append(
          renderFailure(e, { hubUrl: hubWebUrl, onSignedIn: () => undefined }),
        );
        return;
      }
      // A route the hub doesn't have answers like a file it can't find
      if (e instanceof RequestFailed && e.message === "Not Found") {
        message.append(errorMessage("This hub can't add Google files yet"));
        return;
      }
      message.append(errorMessage(e instanceof Error ? e.message : String(e)));
      // The hub can only open a file made with Calkit or selected for it,
      // which its settings do, connecting Google Drive first if need be
      if (
        e instanceof RequestFailed &&
        (e.status === 403 || e.status === 404)
      ) {
        message.append(
          el("a", {
            text: "Select file for Calkit",
            href:
              `${hubWebUrl}/settings?tab=connected-accounts&select_google=` +
              encodeURIComponent(file.id),
          }),
        );
      }
    }
  });
  return el("div", { class: "stack" }, [
    el("label", { text: "Export to" }),
    input,
    hint,
    el("div", { class: "actions" }, [button]),
    message,
  ]);
}

async function openPanel(file: GoogleFileRef, notice?: string): Promise<void> {
  panel = mountPanel({ id: PANEL_ID, title: "Calkit" });
  const body = panel.body;
  const reload = (added?: string) => void openPanel(file, added);
  clear(body).append(loading());
  try {
    hubWebUrl = await getHubWebUrl();
    const settings = await send({ type: "settings.get" });
    let projects: GoogleFileProject[] = [];
    let lookupError: string | null = null;
    try {
      projects = await send({ type: "google.fileProjects", fileId: file.id });
      showProjects(projects);
    } catch (e) {
      // Signing in is the whole panel's problem, not this one lookup's
      if (e instanceof RequestFailed && e.notSignedIn) {
        throw e;
      }
      lookupError =
        e instanceof RequestFailed && e.message === "Not Found"
          ? "This hub can't look up Google files yet"
          : e instanceof Error
          ? e.message
          : String(e);
    }
    const [hubPicker, projectPicker] = await Promise.all([
      renderHubPicker(() => reload()),
      renderProjectPicker({
        activeProject: settings.activeProject,
        onChange: () => reload(),
      }),
    ]);
    clear(body);
    if (notice) {
      body.append(
        el("div", { class: "small" }, [
          el("span", { class: "badge ok", text: notice }),
        ]),
        el("div", {
          class: "dim small",
          style: { marginTop: "4px" },
          text: "Run pipeline to export",
        }),
      );
    }
    if (lookupError) {
      body.append(errorMessage(lookupError));
    } else if (projects.length) {
      body.append(...projects.map((project) => renderProject(file, project)));
    } else {
      body.append(el("div", { class: "dim small", text: "Not in a project" }));
    }
    body.append(
      el("div", {
        class: "small",
        style: { marginTop: "8px", fontWeight: "600" },
        text: "Add to project",
      }),
      el("div", { class: "muted-box stack", style: { marginTop: "4px" } }, [
        hubPicker,
        projectPicker,
      ]),
    );
    const exported = projects.some(
      (project) =>
        `${project.owner_name}/${project.project_name}` ===
          settings.activeProject && project.stages.length,
    );
    if (!settings.activeProject) {
      body.append(
        el("div", {
          class: "dim small",
          style: { marginTop: "8px" },
          text: "Select a project above",
        }),
      );
    } else if (exported) {
      body.append(
        el("div", {
          class: "dim small",
          style: { marginTop: "8px" },
          text: `Already in ${settings.activeProject}`,
        }),
      );
    } else if (!lookupError) {
      const form = renderAddForm(file, settings.activeProject, reload);
      form.style.marginTop = "8px";
      body.append(form);
    }
  } catch (e) {
    clear(body).append(
      renderFailure(e, { hubUrl: hubWebUrl, onSignedIn: () => reload() }),
    );
  }
}

function removeAll(): void {
  document.getElementById(LAUNCHER_ID)?.remove();
  panel?.remove();
  panel = null;
  launcher = null;
  shownFileId = null;
}

async function start(force = false): Promise<void> {
  const file = getGoogleFileRef(window.location.href);
  if (!file) {
    removeAll();
    return;
  }
  if (
    !force &&
    file.id === shownFileId &&
    document.getElementById(LAUNCHER_ID)
  ) {
    return;
  }
  shownFileId = file.id;
  launcher = mountLauncher(LAUNCHER_ID, () => void openPanel(file));
  // One lookup on load says which project the file is in without anything
  // being opened
  try {
    const projects = await send({
      type: "google.fileProjects",
      fileId: file.id,
    });
    if (shownFileId === file.id) {
      showProjects(projects);
    }
  } catch {
    // A failed lookup, e.g., nobody signed in, leaves the neutral label
  }
}

runContentScript({
  id: "google",
  sync: () => void start(),
  teardown: removeAll,
  authChanged: () => {
    const open = panel?.host.isConnected;
    void start(true);
    const file = getGoogleFileRef(window.location.href);
    if (file && open) {
      void openPanel(file);
    }
  },
});
