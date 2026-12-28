/**
 * The project's releases on Overleaf: the sidebar's list of them, creating
 * and deleting drafts on this machine, and what a \ckrelease cites.
 */
import {
  type ReleaseCitation,
  getCitedRelease,
  getReleaseText,
} from "../core/latex";
import { send } from "../core/messages";
import {
  type OverleafLinkPublic,
  type ProjectRelease,
  type ProjectReleases,
  type ReleaseAuthor,
} from "../core/types";
import { clear, el, errorMessage, loading, textInput } from "../core/ui";
import { checkCitations, insertCommand } from "./citations";
import {
  afterSync,
  canWrite,
  hubWebUrl,
  linkKey,
  recheckAfterEdit,
  syncOverleaf,
} from "./index";

// How often what a job creating or deleting a release is doing is asked
const PROGRESS_POLL_MS = 2000;
// Kept for a minute, as what else is read from the project is, since
// checking a document asks each time it changes
let known: {
  key: string;
  at: number;
  releases: Promise<ProjectReleases>;
} | null = null;
// The sidebar's section for the linked project, kept through the sidebar's
// redraws, which would otherwise clear a form being filled in
let section: {
  key: string;
  link: OverleafLinkPublic;
  element: HTMLElement;
  list: HTMLElement;
  // What a draft is created from, and where it says why one couldn't be
  form: HTMLElement;
  formMessage: HTMLElement;
  // How the last thing done went, e.g., a draft created, then synced
  message: HTMLElement;
  found?: ProjectReleases;
  error?: string;
  // The release whose card is open, and whether deleting it is being
  // confirmed there
  open: string | null;
  confirming: boolean;
  // The one being created or deleted on this machine, and the last thing
  // that said it's doing
  busy: { kind: "release" | "delete-release"; name: string } | null;
  progress: HTMLElement;
  // Why deleting one failed, shown on its card
  failed: { name: string; error: string } | null;
} | null = null;

/** A project's releases, read again if ``fresh``, e.g., once one's made. */
export function getProjectReleases(
  link: OverleafLinkPublic,
  fresh = false,
): Promise<ProjectReleases> {
  const key = linkKey(link);
  if (!fresh && known?.key === key && Date.now() - known.at < 60_000) {
    return known.releases;
  }
  const releases = send({
    type: "project.releases",
    owner: link.project_owner_name,
    project: link.project_name,
  });
  const reading = { key, at: Date.now(), releases };
  // A failure is worth asking again about next time
  releases.catch(() => {
    if (known === reading) {
      known = null;
    }
  });
  known = reading;
  return releases;
}

/** Where a release is, as its archival service is named, e.g., Zenodo. */
function getPlace(release: ProjectRelease, found: ProjectReleases): string {
  return (
    found.services.find((service) => service.id === release.publisher)?.name ??
    release.publisher ??
    (release.internal ? "Internal" : "")
  );
}

/** A release's place, date, and DOI, which a draft's is only reserved. */
function renderDetails(
  release: ProjectRelease,
  found: ProjectReleases,
): HTMLElement[] {
  const where = [getPlace(release, found), release.date?.slice(0, 10)].filter(
    (part) => part,
  );
  const details: (HTMLElement | null)[] = [
    where.length
      ? el("div", { class: "small", text: where.join(" \u00b7 ") })
      : null,
    release.doi
      ? el("div", { class: "small", style: { overflowWrap: "anywhere" } }, [
          el("span", { class: "dim", text: "DOI " }),
          // A draft's doesn't resolve until it's published
          release.draft
            ? document.createTextNode(release.doi)
            : el("a", {
                text: release.doi,
                href: release.url ?? `https://doi.org/${release.doi}`,
              }),
        ])
      : release.url && /^https?:\/\//.test(release.url)
      ? el("a", { class: "small", text: "Open", href: release.url })
      : null,
    release.draft
      ? el("div", { class: "dim small", text: "Draft: not published" })
      : null,
  ];
  return details.filter((part): part is HTMLElement => part !== null);
}

/**
 * Which release a \ckrelease cites, with where it is, its DOI, and whether
 * it's a draft, or that there's none to cite yet, as its hover card and
 * the sidebar show it.
 */
export function renderReleaseCitation(
  link: OverleafLinkPublic,
  citation: ReleaseCitation,
  found: ProjectReleases,
): HTMLElement {
  const release = getCitedRelease(citation.name, found.releases);
  if (!release) {
    return el("div", { class: "stack" }, [
      el("div", {
        class: "small",
        style: { color: "var(--ck-danger)", fontWeight: "600" },
        text: citation.name
          ? `Release ${citation.name} isn't in the project`
          : "No release to cite yet",
      }),
      canWrite(link) && link.local_path && !citation.name
        ? el("div", {
            class: "dim small",
            text: "Create one under Releases in Calkit's sidebar.",
          })
        : null,
    ]);
  }
  return el("div", { class: "stack" }, [
    el("div", {
      class: "small",
      style: { fontWeight: "600" },
      text: citation.name
        ? `Cites release ${release.name}`
        : `Cites latest release, ${release.name}`,
    }),
    ...renderDetails(release, found),
    release.doi
      ? null
      : el("div", {
          class: "small",
          style: { color: "var(--ck-danger)" },
          text: "No DOI to cite",
        }),
  ]);
}

/**
 * What went wrong creating or deleting a release, with where to connect
 * the archival service's account when a token for it is what's missing.
 */
function renderError(error: string): HTMLElement {
  return el("div", { class: "small" }, [
    errorMessage(error),
    /\btoken\b|authenticat|\b401\b/i.test(error)
      ? el("a", {
          text: "Connect account",
          href: `${hubWebUrl}/settings?tab=connected-accounts`,
          title: "Connect it on Calkit, then try again",
        })
      : null,
  ]);
}

/** Sync what a release changed in the project, e.g., its references. */
async function syncChange(link: OverleafLinkPublic, done: string) {
  const current = section;
  // What cites a release, e.g., \ckrelease, may cite another now
  void checkCitations();
  if (!current) {
    return;
  }
  clear(current.message).append(el("div", { class: "dim small", text: done }));
  try {
    await syncOverleaf(link.project_owner_name, link.project_name, link.path);
    afterSync();
  } catch (e) {
    current.message.append(
      errorMessage(
        `Not synced to Overleaf: ${e instanceof Error ? e.message : String(e)}`,
      ),
    );
    // So what's waiting to sync is offered where it always is
    recheckAfterEdit(0);
  }
}

/** Run something that creates or deletes a release, showing how it goes. */
async function follow(
  busy: { kind: "release" | "delete-release"; name: string },
  link: OverleafLinkPublic,
  work: () => Promise<unknown>,
): Promise<void> {
  const current = section;
  if (current) {
    current.busy = busy;
    current.failed = null;
    clear(current.progress);
    clear(current.message);
    drawReleases();
  }
  const timer = setInterval(() => {
    void send({
      type: "project.releaseProgress",
      owner: link.project_owner_name,
      project: link.project_name,
    })
      .then((progress) => {
        if (progress && current?.busy === busy) {
          current.progress.textContent = progress.text;
        }
      })
      .catch(() => undefined);
  }, PROGRESS_POLL_MS);
  try {
    await work();
  } finally {
    clearInterval(timer);
    if (current?.busy === busy) {
      current.busy = null;
      clear(current.progress);
    }
  }
}

/**
 * Create a draft release of the whole project on an archival service,
 * from this machine, then sync, so the paper has its references entry.
 * Only ever from a click on the form's button, since it makes a record on
 * the service. The form is kept to try again from if it fails, saying why.
 */
export async function createDraft(
  link: OverleafLinkPublic,
  draft: { name: string; service: string; authors?: ReleaseAuthor[] },
): Promise<void> {
  if (section) {
    clear(section.formMessage);
  }
  try {
    await follow({ kind: "release", name: draft.name }, link, () =>
      send({
        type: "project.newRelease",
        owner: link.project_owner_name,
        project: link.project_name,
        ...draft,
      }),
    );
  } catch (e) {
    section?.formMessage.append(
      renderError(e instanceof Error ? e.message : String(e)),
    );
    drawReleases();
    return;
  }
  if (section) {
    section.open = draft.name;
    section.confirming = false;
    clear(section.form);
  }
  await refreshReleases();
  await syncChange(link, `Created draft ${draft.name}.`);
}

/**
 * Delete a draft release from its archival service and the project, then
 * sync, so its references entry goes from the paper too. Only ever from a
 * click on Delete, once it's said what goes.
 */
export async function deleteDraft(
  link: OverleafLinkPublic,
  name: string,
): Promise<void> {
  try {
    await follow({ kind: "delete-release", name }, link, () =>
      send({
        type: "project.deleteRelease",
        owner: link.project_owner_name,
        project: link.project_name,
        name,
      }),
    );
  } catch (e) {
    if (section) {
      section.failed = {
        name,
        error: e instanceof Error ? e.message : String(e),
      };
      section.confirming = false;
    }
    drawReleases();
    return;
  }
  if (section) {
    section.open = null;
    section.confirming = false;
  }
  await refreshReleases();
  await syncChange(link, `Deleted draft ${name}.`);
}

/**
 * Read the linked project's releases again, and show them, e.g., on
 * opening the sidebar, since one may have been made from a terminal.
 */
export async function refreshReleases(): Promise<void> {
  const current = section;
  if (!current) {
    return;
  }
  try {
    current.found = await getProjectReleases(current.link, true);
    current.error = undefined;
  } catch (e) {
    current.error = e instanceof Error ? e.message : String(e);
  }
  if (section === current) {
    drawReleases();
  }
}

/** Show the section's releases, each with its card when open. */
function drawReleases(): void {
  // The form a draft is created from, which says what creating it does
  const openForm = (
    current: NonNullable<typeof section>,
    made: NonNullable<ProjectReleases["new"]>,
    services: ProjectReleases["services"],
  ) => {
    const service = el("select");
    for (const { id, name } of services) {
      service.append(el("option", { value: id, text: name }));
    }
    if (services.some(({ id }) => id === made.service)) {
      service.value = made.service;
    }
    const name = textInput({ value: made.name, placeholder: "e.g., v0.1.0" });
    // Asked for only when CITATION.cff has none, starting from the user
    const first = textInput({
      value: made.user_author?.first_name ?? "",
      placeholder: "First name",
    });
    const last = textInput({
      value: made.user_author?.last_name ?? "",
      placeholder: "Last name",
    });
    const needsAuthor = !made.authors.length;
    const summary = el("div", { class: "small" });
    const create = el("button", { class: "action", text: "Create draft" });
    const close = () => {
      clear(current.form);
      drawReleases();
    };
    const update = () => {
      const place = service.selectedOptions[0]?.textContent ?? "";
      summary.textContent =
        `Uploads project on this machine to ${place} as draft ` +
        `${name.value.trim() || "\u2026"} and reserves DOI. Nothing's ` +
        "published. Adds its citation to references, then syncs.";
      create.disabled =
        !name.value.trim() ||
        !service.value ||
        (needsAuthor && !(first.value.trim() && last.value.trim()));
    };
    for (const input of [service, name, first, last]) {
      input.addEventListener("input", update);
    }
    create.addEventListener("click", async (event) => {
      // A person's click, not one a script on the page made
      if (!event.isTrusted) {
        return;
      }
      create.disabled = true;
      const author: ReleaseAuthor = {
        first_name: first.value.trim(),
        last_name: last.value.trim(),
      };
      // The user's affiliation and ORCID only go with their own name
      const me = made.user_author;
      if (
        me?.first_name === author.first_name &&
        me?.last_name === author.last_name
      ) {
        author.affiliation = me.affiliation;
        author.orcid = me.orcid;
      }
      await createDraft(current.link, {
        name: name.value.trim(),
        service: service.value,
        authors: needsAuthor ? [author] : undefined,
      });
      create.disabled = false;
    });
    update();
    clear(current.form).append(
      el("div", { class: "card" }, [
        el("label", { text: "Release to" }),
        service,
        el("label", { text: "Name" }),
        name,
        ...(needsAuthor ? [el("label", { text: "Author" }), first, last] : []),
        summary,
        made.license_ids
          ? el("div", {
              class: "dim small",
              text:
                "No license file, so licensed " +
                `${made.license_ids
                  .map((id) => id.toUpperCase())
                  .join(" and ")}.`,
            })
          : null,
        el("div", { class: "actions" }, [
          create,
          el("button", {
            class: "action secondary",
            text: "Cancel",
            onClick: close,
          }),
        ]),
        clear(current.formMessage),
      ]),
    );
    name.focus();
  };
  const current = section;
  if (!current) {
    return;
  }
  const list = clear(current.list);
  const { link, found } = current;
  // Out of the way while what it asked for is done, and kept for its error
  current.form.style.display = current.busy ? "none" : "";
  if (current.error) {
    list.append(errorMessage(current.error));
    return;
  }
  if (!found) {
    list.append(loading());
    return;
  }
  // On this machine, where drafts are made and deleted
  const local = canWrite(link) && Boolean(link.local_path);
  const latest = getCitedRelease("", found.releases);
  // Newest first, as recorded among any made the same day
  const releases = [...found.releases]
    .reverse()
    .sort((a, b) => (b.date ?? "").localeCompare(a.date ?? ""));
  if (!releases.length) {
    list.append(el("div", { class: "dim small", text: "No releases yet." }));
  }
  for (const release of releases) {
    const open = current.open === release.name;
    list.append(
      el(
        "button",
        {
          class: "item",
          title: getPlace(release, found),
          attrs: { "aria-expanded": String(open) },
          onClick: () => {
            current.open = open ? null : release.name;
            current.confirming = false;
            drawReleases();
          },
        },
        [
          el("span", {
            class: `twistie ${release.draft ? "unknown" : ""}${
              open ? " open" : ""
            }`,
          }),
          el("span", { class: "grow small", text: release.name }),
          el("span", {
            class: "dim small",
            text: release.draft ? "Draft" : release.date?.slice(0, 10) ?? "",
          }),
        ],
      ),
    );
    if (!open) {
      continue;
    }
    const message = el("div");
    const deleting =
      current.busy?.kind === "delete-release" &&
      current.busy.name === release.name;
    const card = el("div", { class: "card" }, renderDetails(release, found));
    if (deleting) {
      card.append(loading(`Deleting draft ${release.name}`));
    } else if (current.confirming) {
      // Said here, in the panel, what goes and that it's for good
      const remove = el("button", {
        class: "action",
        text: "Delete",
        style: { background: "var(--ck-danger)" },
      });
      remove.addEventListener("click", (event) => {
        // A person's click, not one a script on the page made
        if (event.isTrusted) {
          void deleteDraft(link, release.name);
        }
      });
      card.append(
        el("div", {
          class: "small",
          text:
            `Delete draft ${release.name} from ` +
            `${getPlace(release, found)} and project? Can't be undone.`,
        }),
        el("div", { class: "actions" }, [
          remove,
          el("button", {
            class: "action secondary",
            text: "Cancel",
            onClick: () => {
              current.confirming = false;
              drawReleases();
            },
          }),
        ]),
      );
    } else {
      const actions = el("div", { class: "actions" }, [
        // What \ckrelease cites by itself is the project's latest
        canWrite(link) && release.kind === "project" && release.doi
          ? el("button", {
              class: "action secondary",
              text: "Insert statement",
              title: "Insert \\ckrelease at cursor, citing it",
              onClick: () =>
                void insertCommand(
                  link,
                  link.path,
                  getReleaseText({
                    name: release === latest ? "" : release.name,
                    only: false,
                  }),
                  message,
                  afterSync,
                ),
            })
          : null,
        local && release.draft && !current.busy
          ? el("button", {
              class: "action secondary",
              text: "Delete draft",
              onClick: () => {
                current.confirming = true;
                current.failed = null;
                drawReleases();
              },
            })
          : null,
      ]);
      // Nothing to do with it for someone who can only read
      if (actions.firstChild) {
        card.append(actions);
      }
    }
    if (current.failed?.name === release.name) {
      message.append(renderError(current.failed.error));
    }
    card.append(message);
    list.append(card);
  }
  if (current.busy?.kind === "release") {
    list.append(loading(`Creating draft ${current.busy.name}`));
    return;
  }
  const made = found.new;
  if (current.busy || current.form.firstChild) {
    return;
  }
  if (local && made && found.services.length) {
    list.append(
      el("div", { class: "actions" }, [
        el("button", {
          class: "action secondary",
          text: "New release",
          onClick: () => {
            openForm(current, made, found.services);
            drawReleases();
          },
        }),
      ]),
    );
  } else if (canWrite(link) && !link.local_path) {
    list.append(
      el("div", {
        class: "dim small",
        text: "New releases need project on this machine.",
      }),
    );
  }
}

/**
 * The sidebar's releases section for the linked project: its releases,
 * each with where it is, when it was made, and its DOI, or that it's a
 * draft, and, for a project on this machine someone can change, creating
 * a draft and deleting one. The same element each time, so a form in it
 * is kept through the sidebar's redraws.
 */
export function renderReleases(link: OverleafLinkPublic): HTMLElement {
  // One being made or deleted already, e.g., before the page was reloaded,
  // is shown until it's done
  const resume = async (current: NonNullable<typeof section>) => {
    const ask = () =>
      send({
        type: "project.releaseProgress",
        owner: link.project_owner_name,
        project: link.project_name,
      }).catch(() => null);
    const progress = await ask();
    if (!progress || current.busy || section !== current) {
      return;
    }
    const busy = { kind: progress.kind, name: progress.name };
    await follow(busy, link, async () => {
      while (await ask()) {
        await new Promise((resolve) => setTimeout(resolve, PROGRESS_POLL_MS));
      }
    });
    await refreshReleases();
    // Offers to sync what it changed, e.g., the references
    recheckAfterEdit(0);
  };
  const key = linkKey(link);
  if (section?.key === key) {
    // Who can do what may have changed, e.g., once it's cloned here
    const changed =
      canWrite(section.link) !== canWrite(link) ||
      section.link.local_path !== link.local_path;
    section.link = link;
    if (changed) {
      drawReleases();
    }
    return section.element;
  }
  const list = el("div");
  const progress = el("div", {
    class: "dim small",
    style: { overflowWrap: "anywhere" },
  });
  const form = el("div");
  const formMessage = el("div");
  const message = el("div");
  const current: NonNullable<typeof section> = {
    key,
    link,
    element: el("div", {}, [
      el("h3", { text: "Releases" }),
      list,
      progress,
      form,
      message,
    ]),
    list,
    form,
    formMessage,
    message,
    open: null,
    confirming: false,
    busy: null,
    progress,
    failed: null,
  };
  section = current;
  drawReleases();
  void refreshReleases().then(() => {
    if (canWrite(link) && link.local_path) {
      void resume(current);
    }
  });
  return current.element;
}
