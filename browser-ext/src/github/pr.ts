/** The Calkit card on a pull request, with its diffs. */
import { RequestFailed, send } from "../core/messages";
import { isDiffableDocument, latexDiffPath } from "../core/latex";
import { renderFailure } from "../core/pickers";
import {
  decodeFigure,
  getFigureChange,
  mayBeFigure,
  summarizeChanges,
  type FileVersion,
} from "../core/plotly";
import {
  type ContentsItemBase,
  type DvcOutput,
  type ProjectPublic,
  type PullRequestRefs,
} from "../core/types";
import { clear, el, STYLES, loading } from "../core/ui";
import {
  LATEX_DIFF_DIR,
  openOverlay,
  describeOutput,
  type Viewable,
} from "./index";

const PR_CARD_ID = "calkit-pr-card";
// Each figure committed to Git takes two requests to its hub
const N_FIGURES_AT_ONCE = 3;
/**
 * What a pull request does to the project's DVC-tracked outputs, and to
 * its Plotly figures committed to Git.
 *
 * A diff on GitHub shows the `.dvc` pointer changing, which says an
 * output changed but nothing about how, and shows a figure saved as JSON
 * as a line of JSON. Reading the project at both refs gives the actual
 * files, so a new or regenerated figure can be looked at next to the one
 * it replaces.
 */
interface PullRequestChanges {
  refs: PullRequestRefs;
  changed: {
    item: Viewable;
    before: Viewable | undefined;
    /** What the project's own latexdiff stage built, when it has one. */
    latexDiff: DvcOutput | undefined;
    /** What changed in a Plotly figure, or null if it isn't one. */
    readChanges?: () => Promise<string[] | null>;
  }[];
}

// The last pull request read, so opening the panel shows what the card in
// the conversation already fetched instead of asking again
let pullChanges: { key: string; promise: Promise<PullRequestChanges> } | null =
  null;

export function readPullRequest(
  project: ProjectPublic,
  hubUrl: string,
  number: number,
): Promise<PullRequestChanges> {
  const key = `${project.owner_account_name}/${project.name}#${number}`;
  if (pullChanges?.key !== key) {
    pullChanges = { key, promise: fetchPullRequest(project, hubUrl, number) };
  }
  return pullChanges.promise;
}

async function fetchPullRequest(
  project: ProjectPublic,
  hubUrl: string,
  number: number,
): Promise<PullRequestChanges> {
  const refs = await send({
    type: "github.pullRequest",
    owner: project.owner_account_name,
    project: project.name,
    number,
    hubUrl,
  });
  // Every output at a ref in one call, each carrying that version's own
  // presigned URL. Listing the tree a directory at a time would miss
  // anything nested, which is where outputs usually live, and would have
  // no URL to view the artifact with.
  const read = async (ref: string) => {
    const outputs = await send({
      type: "project.dvcOutputs",
      owner: project.owner_account_name,
      project: project.name,
      ref,
      hubUrl,
    });
    return new Map(outputs.map((item) => [item.path, item]));
  };
  const [head, base, figurePaths] = await Promise.all([
    read(refs.head_sha),
    read(refs.base_sha),
    // Without them, e.g., from an older hub, there are still DVC outputs
    send({
      type: "project.figurePaths",
      owner: project.owner_account_name,
      project: project.name,
      ref: refs.head_sha,
      searchFor: ".json",
      hubUrl,
    }).catch(() => [] as string[]),
  ]);
  // What changed in a figure saved as JSON, wherever it's kept, which
  // isn't read until someone opens it
  const getChangesReader =
    (after: FileVersion, before: FileVersion) => async () => {
      const readFigure = async (file: FileVersion) => {
        if (file.content != null) {
          return decodeFigure(file.content);
        }
        if (!file.url) {
          return null;
        }
        const dataUrl = await send({ type: "content.dataUrl", url: file.url });
        return decodeFigure(dataUrl.slice(dataUrl.indexOf(",") + 1));
      };
      const [old, current] = await Promise.all([
        readFigure(before),
        readFigure(after),
      ]);
      return old && current ? summarizeChanges(old, current) : null;
    };
  // Figures the project declares that are committed to Git, where no DVC
  // output stands for them. Git says only that a file exists at a ref, so
  // each is read at both, a few at a time.
  const readFile = (path: string, ref: string) =>
    send({
      type: "project.contents",
      owner: project.owner_account_name,
      project: project.name,
      path,
      ref,
      hubUrl,
    });
  const toViewable = (file: ContentsItemBase, ref: string): Viewable => ({
    path: file.path,
    name: file.name,
    size: file.size,
    storage: file.storage,
    url: file.url,
    ref,
  });
  const candidates = figurePaths.filter(
    (path) => mayBeFigure(path) && !head.has(path),
  );
  const figures: PullRequestChanges["changed"] = [];
  for (let i = 0; i < candidates.length; i += N_FIGURES_AT_ONCE) {
    await Promise.all(
      candidates.slice(i, i + N_FIGURES_AT_ONCE).map(async (path) => {
        try {
          const [after, before] = await Promise.all([
            readFile(path, refs.head_sha),
            readFile(path, refs.base_sha).catch((e: unknown) => {
              // Not at the base, so it's new
              if (e instanceof RequestFailed && e.status === 404) {
                return null;
              }
              throw e;
            }),
          ]);
          const change = getFigureChange(after, before);
          if (!change) {
            return;
          }
          figures.push({
            item: toViewable(after, refs.head_sha),
            before:
              change === "changed" && before
                ? toViewable(before, refs.base_sha)
                : undefined,
            latexDiff: undefined,
            readChanges:
              change === "changed" && before
                ? getChangesReader(after, before)
                : undefined,
          });
        } catch {
          // One figure that can't be read doesn't hide the rest
        }
      }),
    );
  }
  const latexDiffFor = (item: DvcOutput): DvcOutput | undefined => {
    if (!isDiffableDocument(item.path)) {
      return undefined;
    }
    // A `latex` stage with the base branch in its `diffs` builds this and
    // pushes it like any other output, so it's already in the list
    const diff = head.get(latexDiffPath(refs.base_ref, item.path));
    return diff?.url ? diff : undefined;
  };
  const changed = [...head.values()]
    .filter((item) => !item.path.startsWith(LATEX_DIFF_DIR))
    .filter((item) => {
      const before = base.get(item.path);
      if (!before) {
        return true;
      }
      // Equal content hashes mean the same file, whatever the pointer
      // commit says. Size only stands in where a hash is missing, and it
      // can't tell a same-size edit from no edit at all.
      return before.md5 && item.md5
        ? before.md5 !== item.md5
        : before.size !== item.size;
    })
    .map((item) => {
      const before = base.get(item.path);
      return {
        item,
        before,
        latexDiff: latexDiffFor(item),
        readChanges:
          before && mayBeFigure(item.path)
            ? getChangesReader(item, before)
            : undefined,
      };
    });
  return {
    refs,
    changed: [...changed, ...figures].sort((a, b) =>
      a.item.path < b.item.path ? -1 : 1,
    ),
  };
}

/**
 * What a pull request does to the project's DVC-tracked outputs.
 *
 * A diff on GitHub shows the `.dvc` pointer changing, which says an
 * output changed but nothing about how. Reading the project at both refs
 * gives the actual files, so a new or regenerated figure can be looked at
 * next to the one it replaces.
 */
export async function renderPullRequest(
  body: HTMLElement,
  project: ProjectPublic,
  hubUrl: string,
  number: number,
): Promise<void> {
  clear(body).append(loading("Comparing DVC outputs and figures"));
  let refs: PullRequestRefs;
  let changed: PullRequestChanges["changed"];
  try {
    ({ refs, changed } = await readPullRequest(project, hubUrl, number));
  } catch (e) {
    clear(body).append(renderFailure(e, { onSignedIn: () => undefined }));
    return;
  }
  clear(body).append(
    el("div", { class: "dim small" }, [
      document.createTextNode(
        `Comparing DVC outputs and figures in #${number}: ` +
          `${refs.head_ref} against ${refs.base_ref}.`,
      ),
    ]),
  );
  if (!changed.length) {
    body.append(
      el("div", {
        class: "dim small",
        style: { marginTop: "8px" },
        text: "No DVC-tracked outputs or figures changed on this branch.",
      }),
    );
    return;
  }
  // The card in the conversation is where these belong; the panel keeps
  // the same list so there's still a way in when GitHub's markup defeats
  // us
  if (document.getElementById(PR_CARD_ID)) {
    body.append(
      el("div", {
        class: "dim small",
        style: { marginTop: "4px" },
        text: "Also shown at the bottom of the conversation.",
      }),
    );
  }
  const diffRefs = { base: refs.base_sha, head: refs.head_sha };
  for (const { item, before, latexDiff, readChanges } of changed) {
    const versions = [
      { label: refs.head_ref, item },
      ...(before ? [{ label: refs.base_ref, item: before }] : []),
    ];
    // A file in Git is read through the hub, so only a DVC output can be
    // missing from storage
    const viewable = Boolean(item.url) || item.storage === "git";
    body.append(
      el("div", { class: "row" }, [
        el("div", { class: "grow" }, [
          el("div", { class: "name", text: item.path }),
          el("div", {
            class: "dim small",
            text:
              (before
                ? `changed \u00b7 ${describeOutput(item)}`
                : `new \u00b7 ${describeOutput(item)}`) +
              (latexDiff ? " \u00b7 LaTeX diff" : ""),
          }),
        ]),
        el("button", {
          class: "action secondary",
          text: diffButtonLabel(before, latexDiff),
          disabled: !viewable,
          title: viewable
            ? undefined
            : "This version hasn't been pushed to storage yet",
          onClick: () =>
            openOverlay(project, hubUrl, versions, {
              refs: diffRefs,
              latexDiff,
              readChanges,
            }),
        }),
      ]),
    );
  }
}

/**
 * What the one button on a row says, which is what the overlay will open
 * on: the project's own LaTeX diff if it built one, the two versions side
 * by side if there's something to compare against, else just the file.
 */
function diffButtonLabel(
  before: Viewable | undefined,
  latexDiff: DvcOutput | undefined,
): string {
  if (latexDiff) {
    return "View changes";
  }
  return before ? "Compare" : "View";
}

/**
 * Show an artifact over the page it was opened from.
 *
 * A pull request is read on GitHub, so the figure or paper it changes is
 * worth seeing without leaving it. The versions are the same artifact at
 * each ref, so switching between them is switching branches.
 */
/**
 * Put the changed outputs into the pull request itself.
 *
 * A pull request is read in the middle of the page, so a panel in the
 * corner is the wrong place for the one thing reviewers can't see from
 * the diff: the figures and papers a `.dvc` pointer, or a line of JSON,
 * stands in for. This card goes at the end of the conversation, where the
 * diff would have shown them.
 */
export function injectPullRequestCard(
  project: ProjectPublic,
  hubUrl: string,
  refs: PullRequestRefs,
  changed: PullRequestChanges["changed"],
): boolean {
  document.getElementById(PR_CARD_ID)?.remove();
  if (!changed.length) {
    return false;
  }
  // GitHub rewrites this page's markup often, so this tries the hooks that
  // have lasted longest and gives up rather than guessing. Losing the card
  // is no worse than not having one -- the panel still lists everything.
  const comments = document.querySelectorAll<HTMLElement>(
    '[id^="issuecomment-"]',
  );
  const anchor =
    document.querySelector<HTMLElement>(".js-discussion") ??
    document.querySelector<HTMLElement>("#discussion_bucket") ??
    comments[comments.length - 1]?.parentElement ??
    null;
  if (!anchor) {
    return false;
  }
  const diffRefs = { base: refs.base_sha, head: refs.head_sha };
  const host = el("div", { attrs: { id: PR_CARD_ID } });
  host.style.margin = "16px 0";
  const root = host.attachShadow({ mode: "open" });
  const style = document.createElement("style");
  style.textContent = STYLES;
  const body = el("div", { class: "body" });
  for (const { item, before, latexDiff, readChanges } of changed) {
    const versions = [
      { label: refs.head_ref, item },
      ...(before ? [{ label: refs.base_ref, item: before }] : []),
    ];
    const viewable = Boolean(item.url) || item.storage === "git";
    body.append(
      el("div", { class: "row" }, [
        el("div", { class: "grow" }, [
          el("div", { class: "name", text: item.path }),
          el("div", {
            class: "dim small",
            text:
              `${before ? "changed" : "new"} \u00b7 ${describeOutput(item)}` +
              (latexDiff ? " \u00b7 LaTeX diff" : ""),
          }),
        ]),
        el("button", {
          class: "action secondary",
          text: diffButtonLabel(before, latexDiff),
          disabled: !viewable,
          title: viewable
            ? undefined
            : "This version hasn't been pushed to storage yet",
          onClick: () =>
            openOverlay(project, hubUrl, versions, {
              refs: diffRefs,
              latexDiff,
              readChanges,
            }),
        }),
      ]),
    );
  }
  // Counted apart, since a figure in Git is no DVC output
  const nFigures = changed.filter(({ item }) => item.storage === "git").length;
  const nOutputs = changed.length - nFigures;
  const counts = [
    nOutputs
      ? `${nOutputs} DVC-tracked output${nOutputs === 1 ? "" : "s"}`
      : null,
    nFigures ? `${nFigures} figure${nFigures === 1 ? "" : "s"} in Git` : null,
  ].filter(Boolean);
  root.append(
    style,
    el("div", { class: "panel" }, [
      el("div", { class: "header" }, [
        el("span", {
          text: `Calkit \u00b7 ${counts.join(", ")} changed`,
        }),
      ]),
      body,
    ]),
  );
  anchor.append(host);
  return true;
}

/** Remove the PR card, and forget the PR's changes, e.g., once stale. */
export function removePullRequestCard(): void {
  document.getElementById(PR_CARD_ID)?.remove();
  pullChanges = null;
}
