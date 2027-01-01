import { beforeEach, expect, test, vi } from "vitest";

import { type Request } from "../core/messages";
import {
  type OverleafLinkPublic,
  type ProjectRelease,
  type ProjectReleases,
} from "../core/types";
import {
  createDraft,
  deleteDraft,
  getProjectReleases,
  renderReleaseCitation,
  renderReleases,
} from "./releases";

const mocks = vi.hoisted(() => ({
  send: vi.fn(),
  syncOverleaf: vi.fn(),
  afterSync: vi.fn(),
  recheckAfterEdit: vi.fn(),
  checkCitations: vi.fn(),
  insertCommand: vi.fn(),
}));
vi.mock("../core/messages", () => ({ send: mocks.send }));
vi.mock("./citations", () => ({
  checkCitations: mocks.checkCitations,
  insertCommand: mocks.insertCommand,
}));
vi.mock("./index", () => ({
  afterSync: mocks.afterSync,
  canWrite: (link: OverleafLinkPublic) =>
    ["write", "admin", "owner"].includes(link.current_user_access ?? ""),
  hubWebUrl: "https://calkit.io",
  linkKey: (link: OverleafLinkPublic) =>
    `${link.project_owner_name}/${link.project_name}`,
  recheckAfterEdit: mocks.recheckAfterEdit,
  syncOverleaf: mocks.syncOverleaf,
}));

const services = [
  { id: "caltechdata", name: "CaltechDATA" },
  { id: "zenodo", name: "Zenodo" },
];
const draft: ProjectRelease = {
  name: "v0.1.0",
  kind: "project",
  publisher: "zenodo",
  date: "2026-12-28",
  doi: "10.5281/zenodo.11",
  url: "https://doi.org/10.5281/zenodo.11",
  draft: true,
};
const published: ProjectRelease = {
  name: "data-v1",
  kind: "dataset",
  publisher: "caltechdata",
  date: "2026-11-02",
  doi: "10.22002/abc",
  url: "https://doi.org/10.22002/abc",
  draft: false,
};
// What the project has, what's sent, and how creating or deleting goes
let found: ProjectReleases;
let sent: Request[];
let finishJob: (error?: Error) => void;

/** A link to a project of its own, so each scenario has its own section. */
function getLink(name: string, access = "write", local = true) {
  return {
    project_owner_name: "me",
    project_name: name,
    path: "paper",
    local_path: local ? `/home/me/${name}` : null,
    current_user_access: access,
  } as OverleafLinkPublic;
}

/** What a section says, one line per element with text of its own. */
function getTexts(section: HTMLElement, selector = "button"): string[] {
  return [...section.querySelectorAll(selector)].map(
    (node) => node.textContent ?? "",
  );
}

function click(section: HTMLElement, text: string): void {
  const button = [...section.querySelectorAll("button")].find(
    (b) => b.textContent?.startsWith(text),
  );
  expect(button, text).toBeTruthy();
  button?.click();
}

/** Let what's waiting on a reply go on. */
async function settle(): Promise<void> {
  for (let i = 0; i < 10; i++) {
    await Promise.resolve();
  }
}

beforeEach(() => {
  vi.useFakeTimers();
  for (const mock of Object.values(mocks)) {
    mock.mockReset();
  }
  found = {
    releases: [],
    services,
    new: {
      name: "v0.1.0",
      service: "zenodo",
      authors: [],
      user_author: {
        first_name: "Ada",
        last_name: "Lovelace",
        affiliation: "Caltech",
        orcid: null,
      },
      license_ids: ["mit", "cc-by-4.0"],
    },
  };
  sent = [];
  mocks.syncOverleaf.mockResolvedValue({});
  mocks.send.mockImplementation((message: Request) => {
    sent.push(message);
    if (message.type === "project.releases") {
      return Promise.resolve(structuredClone(found));
    }
    if (message.type === "project.releaseProgress") {
      return Promise.resolve(null);
    }
    return new Promise<null>((resolve, reject) => {
      finishJob = (error) => (error ? reject(error) : resolve(null));
    });
  });
});

test("releases are listed for anyone, with drafts told apart", async () => {
  // Someone who can only read sees them, and nothing to change them with
  found.releases = [published, draft];
  found.new = null;
  const reader = renderReleases(getLink("read", "read", false));
  expect(reader.querySelector("h3")?.textContent).toBe("Releases");
  await settle();
  expect(getTexts(reader)).toEqual(["v0.1.0Draft", "data-v12026-11-02"]);
  click(reader, "v0.1.0");
  expect(getTexts(reader, ".card > *")).toEqual([
    "Zenodo \u00b7 2026-12-28",
    "DOI 10.5281/zenodo.11",
    "Draft: not published",
    "",
  ]);
  // A draft's DOI doesn't resolve yet, so only a published one's is a link
  expect(reader.querySelector(".card a")).toBeNull();
  click(reader, "data-v1");
  expect(getTexts(reader, ".card > *").slice(0, 2)).toEqual([
    "CaltechDATA \u00b7 2026-11-02",
    "DOI 10.22002/abc",
  ]);
  expect(reader.querySelector(".card a")?.getAttribute("href")).toBe(
    "https://doi.org/10.22002/abc",
  );
  expect(sent.map((m) => m.type)).toEqual(["project.releases"]);
  // Kept through the sidebar's redraws, and read once for what cites one
  const link = getLink("read", "read", false);
  expect(renderReleases(link)).toBe(reader);
  await getProjectReleases(link);
  expect(sent).toHaveLength(1);
  // Someone who can change a project that isn't here can cite one, but
  // not make or delete one
  const remote = renderReleases(getLink("remote", "write", false));
  await settle();
  click(remote, "v0.1.0");
  expect(getTexts(remote)).toEqual([
    "v0.1.0Draft",
    "Insert statement",
    "data-v12026-11-02",
  ]);
  expect(remote.textContent).toContain(
    "New releases need project on this machine.",
  );
  // The latest is what \ckrelease cites by itself
  click(remote, "Insert statement");
  expect(mocks.insertCommand.mock.calls[0][2]).toBe("\\ckrelease");
  // What a \ckrelease's card says of the one it cites
  const getCard = (name: string, releases = found.releases) =>
    getTexts(
      renderReleaseCitation(
        getLink("card"),
        { name, only: false },
        { ...found, releases },
      ),
      "div.stack > *",
    );
  expect(getCard("")).toEqual([
    "Cites latest release, v0.1.0",
    "Zenodo \u00b7 2026-12-28",
    "DOI 10.5281/zenodo.11",
    "Draft: not published",
  ]);
  expect(getCard("data-v1")).toEqual([
    "Cites release data-v1",
    "CaltechDATA \u00b7 2026-11-02",
    "DOI 10.22002/abc",
  ]);
  expect(getCard("", [])).toEqual([
    "No release to cite yet",
    "Create one under Releases in Calkit's sidebar.",
  ]);
  expect(getCard("v9")).toEqual(["Release v9 isn't in the project"]);
});

test("a draft is created and deleted only once it's said what happens", async () => {
  const link = getLink("write");
  const section = renderReleases(link);
  await settle();
  expect(section.textContent).toContain("No releases yet.");
  expect(getTexts(section)).toEqual(["New release"]);
  // The form says what creating one does, before it's done
  click(section, "New release");
  const [first, last] = [
    ...section.querySelectorAll<HTMLInputElement>("input"),
  ].slice(1);
  const name = section.querySelector("input") as HTMLInputElement;
  const service = section.querySelector("select") as HTMLSelectElement;
  expect(getTexts(section, "option")).toEqual(["CaltechDATA", "Zenodo"]);
  expect([service.value, name.value]).toEqual(["zenodo", "v0.1.0"]);
  expect([first.value, last.value]).toEqual(["Ada", "Lovelace"]);
  const getSummary = () => section.querySelector(".card > .small")?.textContent;
  expect(getSummary()).toBe(
    "Uploads project on this machine to Zenodo as draft v0.1.0 and " +
      "reserves DOI. Nothing's published. Adds its citation to references, " +
      "then syncs.",
  );
  expect(section.textContent).toContain(
    "No license file, so licensed MIT and CC-BY-4.0.",
  );
  service.value = "caltechdata";
  name.value = "v1";
  name.dispatchEvent(new Event("input"));
  expect(getSummary()).toContain("to CaltechDATA as draft v1 and");
  // Nothing to create without a name, and a click a script makes isn't one
  const create = [...section.querySelectorAll("button")].find(
    (b) => b.textContent === "Create draft",
  ) as HTMLButtonElement;
  name.value = " ";
  name.dispatchEvent(new Event("input"));
  expect(create.disabled).toBe(true);
  name.value = "v1";
  name.dispatchEvent(new Event("input"));
  create.click();
  await settle();
  expect(sent.map((m) => m.type)).not.toContain("project.newRelease");
  // With no token, it says so, with where to connect the account, and
  // the form is kept to try again from
  const creating = createDraft(link, {
    name: "v1",
    service: "caltechdata",
    authors: [{ first_name: "Ada", last_name: "Lovelace" }],
  });
  await settle();
  expect(sent.at(-1)).toEqual({
    type: "project.newRelease",
    owner: "me",
    project: "write",
    name: "v1",
    service: "caltechdata",
    authors: [{ first_name: "Ada", last_name: "Lovelace" }],
  });
  expect(section.textContent).toContain("Creating draft v1");
  expect(getTexts(section)).not.toContain("New release");
  // What it's doing is shown as it goes
  mocks.send.mockImplementationOnce(async () => ({
    kind: "release",
    name: "v1",
    text: "Uploading files",
  }));
  await vi.advanceTimersByTimeAsync(2000);
  expect(section.textContent).toContain("Uploading files");
  finishJob(new Error("No token for caltechdata found"));
  await creating;
  expect(section.querySelector(".error")?.textContent).toBe(
    "No token for caltechdata found",
  );
  const connect = section.querySelector(".card a") as HTMLAnchorElement;
  expect([connect.textContent, connect.getAttribute("href")]).toEqual([
    "Connect account",
    "https://calkit.io/settings?tab=connected-accounts",
  ]);
  expect(section.querySelector("select")).toBe(service);
  expect(section.textContent).not.toContain("Uploading files");
  expect(mocks.syncOverleaf).not.toHaveBeenCalled();
  // Created, it's listed, open, and synced, so the paper has its
  // references entry
  const again = createDraft(link, { name: "v0.1.0", service: "zenodo" });
  await settle();
  found.releases = [published, draft];
  finishJob();
  await again;
  expect(section.querySelector("select")).toBeNull();
  expect(section.querySelector(".error")).toBeNull();
  expect(getTexts(section)).toEqual([
    "v0.1.0Draft",
    "Insert statement",
    "Delete draft",
    "data-v12026-11-02",
    "New release",
  ]);
  expect(section.textContent).toContain("Created draft v0.1.0.");
  expect(mocks.syncOverleaf).toHaveBeenCalledWith("me", "write", "paper");
  expect(mocks.afterSync).toHaveBeenCalledTimes(1);
  expect(mocks.checkCitations).toHaveBeenCalled();
  // Only a draft can be deleted, and one of the whole project cited
  click(section, "data-v1");
  expect(getTexts(section)).toEqual([
    "v0.1.0Draft",
    "data-v12026-11-02",
    "New release",
  ]);
  // Deleting says what goes, in the panel, and can be backed out of
  click(section, "v0.1.0");
  click(section, "Delete draft");
  expect(section.textContent).toContain(
    "Delete draft v0.1.0 from Zenodo and project? Can't be undone.",
  );
  click(section, "Cancel");
  expect(section.textContent).not.toContain("Can't be undone");
  click(section, "Delete draft");
  click(section, "Delete");
  await settle();
  expect(sent.map((m) => m.type)).not.toContain("project.deleteRelease");
  // A failure is shown on its card, and it's still there to try again
  const failing = deleteDraft(link, "v0.1.0");
  await settle();
  expect(sent.at(-1)).toEqual({
    type: "project.deleteRelease",
    owner: "me",
    project: "write",
    name: "v0.1.0",
  });
  expect(section.textContent).toContain("Deleting draft v0.1.0");
  expect(getTexts(section)).not.toContain("Delete");
  finishJob(new Error("401: User needs to authenticate with Zenodo"));
  await failing;
  expect(section.querySelector(".error")?.textContent).toBe(
    "401: User needs to authenticate with Zenodo",
  );
  expect(section.querySelector(".card a")?.textContent).toBe("Connect account");
  expect(getTexts(section)).toContain("Delete draft");
  // Deleted, it's gone from the list, and what it changed is synced; a
  // failed sync is said, and offered again where it always is
  mocks.syncOverleaf.mockRejectedValueOnce(new Error("Overleaf sign-in"));
  const deleting = deleteDraft(link, "v0.1.0");
  await settle();
  found.releases = [published];
  finishJob();
  await deleting;
  expect(getTexts(section)).toEqual(["data-v12026-11-02", "New release"]);
  expect(section.textContent).toContain("Deleted draft v0.1.0.");
  expect(section.textContent).toContain(
    "Not synced to Overleaf: Overleaf sign-in",
  );
  expect(mocks.recheckAfterEdit).toHaveBeenCalledWith(0);
  // One already being made, e.g., before a reload, is shown until done
  mocks.send.mockImplementation(async (message: Request) =>
    message.type === "project.releases"
      ? found
      : { kind: "release", name: "v0.2.0", text: "Zipping" },
  );
  const resumed = renderReleases(getLink("resumed"));
  await settle();
  expect(resumed.textContent).toContain("Creating draft v0.2.0");
  expect(getTexts(resumed)).not.toContain("New release");
});
