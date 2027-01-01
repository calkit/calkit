/**
 * The options page: which hubs to use, signing in to them, and connecting to
 * this machine.
 */
import { onAuthChange, send } from "../core/messages";
import type { ProjectPublic } from "../core/types";
import { clear, el, errorMessage, loading, textInput } from "../core/ui";

const app = document.getElementById("app") as HTMLElement;

/**
 * The signed-in state of the selected hub, with the action that changes it.
 *
 * Credentials are per hub, so switching hubs generally means signing in
 * again. Showing that here means the switch doesn't silently leave every
 * surface signed out with no explanation.
 */
async function renderAuth(container: HTMLElement): Promise<void> {
  clear(container).append(loading("Checking sign-in"));
  let state: Awaited<ReturnType<typeof send<"auth.state">>>;
  try {
    state = await send({ type: "auth.state" });
  } catch (e) {
    clear(container).append(
      errorMessage(e instanceof Error ? e.message : String(e)),
    );
    return;
  }
  clear(container);
  if (state.signedIn && state.user) {
    container.append(
      el("div", { class: "row" }, [
        el("div", { class: "grow" }, [
          el("div", { text: `Signed in to ${state.hubLabel}` }),
          el("div", { class: "dim small", text: state.user.email }),
        ]),
        el("button", {
          class: "action secondary",
          text: "Sign out",
          onClick: async () => {
            await send({ type: "auth.signOut" });
            void render();
          },
        }),
      ]),
    );
    return;
  }
  const message = el("div", { class: "small" });
  const signIn = el("button", { class: "action", text: "Sign in" });
  signIn.addEventListener("click", async () => {
    signIn.disabled = true;
    clear(message).append(loading("Approve the request in the new tab"));
    try {
      await send({ type: "auth.signIn" });
      void render();
    } catch (e) {
      signIn.disabled = false;
      clear(message).append(
        errorMessage(e instanceof Error ? e.message : String(e)),
      );
    }
  });
  container.append(
    el("div", { class: "row" }, [
      el("div", { class: "grow" }, [
        el("div", { text: `Not signed in to ${state.hubLabel}` }),
        el("div", {
          class: "dim small",
          text: "Each hub has its own credentials.",
        }),
      ]),
      signIn,
    ]),
    message,
  );
}

async function renderHubSection(
  container: HTMLElement,
  hubName: string,
  hubs: { name: string; label: string; apiUrl: string }[],
): Promise<void> {
  clear(container);
  const hubSelect = el("select");
  // Nearly everyone belongs on calkit.io, so it leads and is named as the
  // default; the rest are development instances or self-hosting, which is
  // rare enough that presenting them as equal choices misleads
  const primary = hubs.find((hub) => hub.name === "production");
  if (primary) {
    hubSelect.append(
      el("option", {
        value: primary.name,
        text: `${primary.label} (default)`,
      }),
    );
  }
  const others = el("optgroup", { attrs: { label: "Other instances" } });
  for (const hub of hubs) {
    if (hub.name === "production") {
      continue;
    }
    others.append(
      el("option", { value: hub.name, text: `${hub.label} (${hub.apiUrl})` }),
    );
  }
  hubSelect.append(others);
  hubSelect.value = hubName;
  const message = el("div", { class: "small" });
  // Selecting a hub applies it straight away. A Save button below a long
  // project list is easy to miss, and a hub that looks switched but isn't
  // is worse than no setting at all.
  hubSelect.addEventListener("change", async () => {
    clear(message).append(loading("Switching hub"));
    try {
      await send({
        type: "settings.set",
        update: { hubName: hubSelect.value },
      });
      void render();
    } catch (e) {
      clear(message).append(
        errorMessage(e instanceof Error ? e.message : String(e)),
      );
    }
  });
  const authContainer = el("div");
  container.append(
    el("div", { class: "small", style: { fontWeight: "600" }, text: "Hub" }),
    el("div", {
      class: "dim small",
      text:
        "Every surface uses this hub, and calkit.io is where projects live " +
        "unless you've been told otherwise. Changing it takes effect right " +
        "away. A self-hosted instance is added to the extension's source " +
        "rather than configured here, so it ships with permission to reach " +
        "its host.",
    }),
    hubSelect,
    message,
    el("div", { class: "muted-box", style: { marginTop: "8px" } }, [
      authContainer,
    ]),
  );
  await renderAuth(authContainer);
}

async function renderActiveProjectSection(
  container: HTMLElement,
  selected: string | null,
): Promise<void> {
  clear(container).append(loading("Loading your projects"));
  let projects: ProjectPublic[];
  try {
    projects = (await send({ type: "projects.list", limit: 100 })).data;
  } catch (e) {
    clear(container).append(
      el("div", { class: "dim small" }, [
        document.createTextNode(
          "Sign in above to choose a project on this hub. ",
        ),
        el("span", { text: e instanceof Error ? e.message : "" }),
      ]),
    );
    return;
  }
  clear(container);
  const message = el("div", { class: "small" });
  const search = textInput({
    placeholder: "Search projects",
  });
  const list = el("div");
  const setActive = async (spec: string | null) => {
    clear(message).append(loading("Saving"));
    try {
      const updated = await send({
        type: "settings.set",
        update: { activeProject: spec },
      });
      selected = updated.activeProject;
      clear(message).append(
        el("span", {
          class: "dim",
          text: selected ? `Active project: ${selected}` : "No active project",
        }),
      );
    } catch (e) {
      clear(message).append(
        errorMessage(e instanceof Error ? e.message : String(e)),
      );
    }
    renderList();
  };
  const renderList = () => {
    const query = search.value.trim().toLowerCase();
    const matching = projects.filter((project) => {
      const spec = `${project.owner_account_name}/${project.name}`;
      return (
        !query ||
        spec.toLowerCase().includes(query) ||
        project.title.toLowerCase().includes(query)
      );
    });
    clear(list);
    if (!matching.length) {
      list.append(el("div", { class: "dim small", text: "No projects" }));
      return;
    }
    for (const project of matching) {
      const spec = `${project.owner_account_name}/${project.name}`;
      const radio = el("input", { type: "radio" });
      radio.name = "active-project";
      radio.checked = spec === selected;
      radio.style.width = "auto";
      radio.addEventListener("change", () => void setActive(spec));
      list.append(
        el("label", { class: "row", style: { fontWeight: "400" } }, [
          radio,
          el("div", { class: "grow" }, [
            el("div", { text: spec }),
            el("div", { class: "dim small", text: project.title }),
          ]),
        ]),
      );
    }
  };
  search.addEventListener("input", renderList);
  container.append(
    search,
    list,
    el("div", { class: "actions" }, [
      el("button", {
        class: "action secondary",
        text: "Clear",
        onClick: () => void setActive(null),
      }),
    ]),
    message,
  );
  renderList();
}

/**
 * Whether the extension can reach Calkit on this machine, which lets it
 * work with projects here, e.g., open a figure's script in an editor,
 * without going through a hub. On the page for only that, i.e., opened from
 * a panel's Connect, connecting ends with closing it rather than offering
 * to disconnect.
 */
async function renderLocalSection(
  container: HTMLElement,
  connectOnly = false,
): Promise<void> {
  clear(container).append(loading("Looking for Calkit on this machine"));
  const status = await send({ type: "local.status" });
  clear(container);
  if (status.permitted && status.version) {
    const action = connectOnly
      ? el("button", {
          class: "action",
          text: "Done",
          onClick: async () => {
            const tab = await chrome.tabs.getCurrent();
            if (tab?.id !== undefined) {
              await chrome.tabs.remove(tab.id);
            }
          },
        })
      : el("button", {
          class: "action secondary",
          text: "Disconnect",
          onClick: async () => {
            await chrome.permissions.remove({
              permissions: ["nativeMessaging"],
            });
            void renderLocalSection(container, connectOnly);
          },
        });
    container.append(
      el("div", { class: "row" }, [
        el("div", {
          class: "small grow",
          text: `Connected to Calkit ${status.version} on this machine.`,
        }),
        action,
      ]),
    );
    return;
  }
  if (status.needsReload) {
    // Chrome gives the background the API only once it restarts, which
    // closes this page, so it's opened again afterwards
    await chrome.storage.local.set({ reopenOptions: location.hash || true });
    chrome.runtime.reload();
    return;
  }
  const message = el("div", { class: "small" });
  if (status.error) {
    message.append(errorMessage(status.error));
  }
  const connect = el("button", {
    class: "action",
    text: status.permitted ? "Try again" : "Connect",
  });
  connect.addEventListener("click", async () => {
    // Asked for here, since only an extension page can, and only when
    // someone clicks
    const granted = await chrome.permissions.request({
      permissions: ["nativeMessaging"],
    });
    if (granted) {
      void renderLocalSection(container, connectOnly);
    }
  });
  container.append(
    el("div", {
      class: "dim small",
      text:
        "Lets the extension work with projects on this machine, e.g., " +
        "open the script that makes a figure in your editor. It talks to " +
        "Calkit here directly, not through a hub. Calkit needs to be " +
        "installed, which sets this up, or run 'calkit browser-link install'.",
    }),
    el("div", { class: "row" }, [connect]),
    message,
  );
}

/**
 * Whether the extension works on Google Docs, Slides, Sheets, and Drawings,
 * which it asks for here, since it's off until someone wants it.
 */
async function renderGoogleSection(container: HTMLElement): Promise<void> {
  const origins = ["https://docs.google.com/*"];
  const on = await chrome.permissions.contains({ origins });
  const button = el("button", {
    class: on ? "action secondary" : "action",
    text: on ? "Turn off" : "Turn on",
  });
  button.addEventListener("click", async () => {
    // Asked for here, since only an extension page can, and only when
    // someone clicks
    if (on) {
      await chrome.permissions.remove({ origins });
    } else if (!(await chrome.permissions.request({ origins }))) {
      return;
    }
    void renderGoogleSection(container);
  });
  clear(container).append(
    el("div", {
      class: "dim small",
      text:
        "Shows which projects a Google Docs, Slides, Sheets, or Drawings " +
        "file is in, and adds it to one. Only the file's address and title " +
        "are read.",
    }),
    el("div", { class: "row" }, [
      el("div", { class: "small grow", text: on ? "On" : "Off" }),
      button,
    ]),
  );
}

async function render(): Promise<void> {
  if (location.hash === "#connect") {
    const localContainer = el("div", { class: "stack" });
    clear(app).append(
      el("header", {}, [el("span", { text: "Connect this machine" })]),
      el("main", { class: "stack" }, [localContainer]),
    );
    await renderLocalSection(localContainer, true);
    return;
  }
  clear(app).append(
    el("header", {}, [el("span", { text: "Calkit options" })]),
    el("main", {}, [loading()]),
  );
  const settings = await send({ type: "settings.get" });
  const { hubs } = await send({ type: "hubs.get" });
  clear(app).append(el("header", {}, [el("span", { text: "Calkit options" })]));
  const main = el("main", { class: "stack" });
  app.append(main);
  const localContainer = el("div", { class: "stack" });
  const hubContainer = el("div", { class: "stack" });
  const projectContainer = el("div");
  const googleContainer = el("div", { class: "stack" });
  // This machine comes first, since working on projects here is the main
  // way to use the extension, and nothing waits on another section's hub
  // requests
  main.append(
    el("div", {
      class: "small",
      style: { fontWeight: "600" },
      text: "This machine",
    }),
    localContainer,
    el("div", { style: { marginTop: "12px" } }, [hubContainer]),
    el("div", {
      class: "small",
      style: { fontWeight: "600", marginTop: "12px" },
      text: "Active project",
    }),
    el("div", {
      class: "dim small",
      text:
        "The project you're working on now, remembered per hub. Reference " +
        "lookups check its collections, and importing a reference defaults " +
        "to it. One at a time on purpose: a thesis-scale project stays " +
        "easier to keep reproducible when everything lands in the same " +
        "place.",
    }),
    projectContainer,
    el("div", {
      class: "small",
      style: { fontWeight: "600", marginTop: "12px" },
      text: "Google Workspace",
    }),
    googleContainer,
  );
  await Promise.all([
    renderGoogleSection(googleContainer),
    renderLocalSection(localContainer),
    renderHubSection(hubContainer, settings.hubName, hubs),
    renderActiveProjectSection(projectContainer, settings.activeProject),
  ]);
}

void render();
onAuthChange(() => void render());
