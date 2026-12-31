/**
 * What a URL or typed text names, e.g., a GitHub repo, an Overleaf project,
 * a reference's DOI, or where an imported file came from.
 */
/** Pull the ``owner/repo`` out of a GitHub URL, if it names a repository. */
export function getGithubRepo(url: string): string | null {
  const parsed = new URL(url);
  if (parsed.hostname !== "github.com") {
    return null;
  }
  const parts = parsed.pathname.split("/").filter(Boolean);
  if (parts.length < 2) {
    return null;
  }
  const [owner, repo] = parts;
  // Routes that look like a repo but aren't, e.g. /orgs/calkit/projects
  const reserved = new Set([
    "orgs",
    "settings",
    "notifications",
    "explore",
    "marketplace",
    "sponsors",
    "topics",
    "collections",
    "features",
    "pricing",
    "apps",
    "codespaces",
    "new",
  ]);
  if (reserved.has(owner)) {
    return null;
  }
  return `${owner}/${repo.replace(/\.git$/, "")}`;
}

/** The path being browsed inside a GitHub repo, e.g. from a /blob/ URL. */
export function getGithubPath(url: string): string | null {
  const parsed = new URL(url);
  const parts = parsed.pathname.split("/").filter(Boolean);
  // /owner/repo/(blob|tree)/ref/path...
  if (parts.length < 5 || !["blob", "tree"].includes(parts[2])) {
    return null;
  }
  // As the repo names it, e.g., with a space, not as the URL encodes it
  try {
    return parts.slice(4).map(decodeURIComponent).join("/");
  } catch {
    return parts.slice(4).join("/");
  }
}

/**
 * The project a path in a repo belongs to, of the projects in the repo: the
 * one in the deepest folder holding the path, or else the shallowest, e.g.,
 * the repo's own project on its home page.
 */
export function getRepoProject<T extends { path?: string | null }>(
  projects: T[],
  path: string | null,
): T | null {
  const depth = (p: T) => (p.path ? p.path.split("/").length : 0);
  const holding = projects.filter(
    (p) => !p.path || path === p.path || path?.startsWith(`${p.path}/`),
  );
  if (holding.length) {
    return holding.reduce((a, b) => (depth(b) > depth(a) ? b : a));
  }
  return projects.length
    ? projects.reduce((a, b) => (depth(b) < depth(a) ? b : a))
    : null;
}

/**
 * A path in a repo as its project names it, i.e., from the project's
 * folder: empty for that folder itself, and null for a path outside it.
 */
export function getPathInProject(
  project: { path?: string | null },
  path: string | null,
): string | null {
  if (!project.path) {
    return path ?? "";
  }
  if (path === project.path) {
    return "";
  }
  return path?.startsWith(`${project.path}/`)
    ? path.slice(project.path.length + 1)
    : null;
}

/** Pull the project ID out of an Overleaf URL. */
export function getOverleafProjectId(url: string): string | null {
  const parsed = new URL(url);
  if (!/(^|\.)overleaf\.com$/.test(parsed.hostname)) {
    return null;
  }
  const parts = parsed.pathname.split("/").filter(Boolean);
  if (parts[0] !== "project" || !parts[1]) {
    return null;
  }
  return parts[1];
}

export type GoogleFileKind =
  | "document"
  | "presentation"
  | "spreadsheet"
  | "drawing";

export interface GoogleFileRef {
  id: string;
  kind: GoogleFileKind;
  /** The slide a presentation's URL names, i.e., the one on screen. */
  slideId: string | null;
}

// Each kind of file by the part of its URL naming its app
const GOOGLE_FILE_KINDS: Record<string, GoogleFileKind> = {
  document: "document",
  presentation: "presentation",
  spreadsheets: "spreadsheet",
  drawings: "drawing",
};

/**
 * The Google Workspace file a docs.google.com URL opens in its editor, if
 * it's one Calkit can export.
 */
export function getGoogleFileRef(url: string): GoogleFileRef | null {
  let parsed: URL;
  try {
    parsed = new URL(url);
  } catch {
    return null;
  }
  if (parsed.hostname !== "docs.google.com") {
    return null;
  }
  // Which signed-in account it's opened with can sit before the ID, e.g.,
  // /u/1/, and a published copy's ID follows /d/e/, which the length rules
  // out. Other views of it, e.g., /present and /preview, aren't its editor.
  const match = parsed.pathname.match(
    /^\/(document|presentation|spreadsheets|drawings)(?:\/u\/\d+)?\/d\/([A-Za-z0-9_-]{20,})(?:\/(?:edit|view)?)?$/,
  );
  if (!match) {
    return null;
  }
  const slide = parsed.hash.match(/slide=id\.([A-Za-z0-9_-]+)/);
  return {
    id: match[2],
    kind: GOOGLE_FILE_KINDS[match[1]],
    slideId: slide ? slide[1] : null,
  };
}

/**
 * Where a Google Workspace file is exported to in a project unless someone
 * says otherwise, from its title, e.g., 'figures/setup-diagram.png' for a
 * drawing.
 */
export function suggestGoogleExportPath(
  kind: GoogleFileKind,
  title: string,
): string {
  const defaults: Record<GoogleFileKind, [string, string]> = {
    presentation: ["slides", ".pdf"],
    drawing: ["figures", ".png"],
    document: ["docs", ".pdf"],
    spreadsheet: ["data", ".csv"],
  };
  const slug = title
    // The tab's title ends with its app, e.g., ' - Google Slides'
    .replace(/ - Google (Docs|Slides|Sheets|Drawings)$/, "")
    .normalize("NFKD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "");
  const [folder, extension] = defaults[kind];
  return `${folder}/${slug || kind}${extension}`;
}

export interface DetectedReference {
  doi: string | null;
  arxivId: string | null;
  title: string | null;
  authors: string | null;
  year: string | null;
  journal: string | null;
  url: string;
}

function metaContent(names: string[]): string | null {
  for (const name of names) {
    const selectors = [
      `meta[name="${name}"]`,
      `meta[property="${name}"]`,
      `meta[name="${name}" i]`,
    ];
    for (const selector of selectors) {
      const el = document.querySelector<HTMLMetaElement>(selector);
      if (el?.content?.trim()) {
        return el.content.trim();
      }
    }
  }
  return null;
}

/**
 * Read a repeated meta tag, taking the first scheme that has any values.
 *
 * Publishers commonly emit the same authors under both the Highwire and
 * Dublin Core names, so reading across schemes and concatenating lists
 * every author twice. Case is also inconsistent between publishers, hence
 * matching the tag name case-insensitively rather than listing variants.
 */
function metaContents(names: string[]): string[] {
  for (const name of names) {
    const values: string[] = [];
    const seen = new Set<string>();
    for (const el of document.querySelectorAll<HTMLMetaElement>(
      `meta[name="${name}" i], meta[property="${name}" i]`,
    )) {
      const value = el.content?.trim();
      // One scheme can still repeat a value, e.g. a tag emitted once per
      // affiliation of the same author
      if (value && !seen.has(value.toLowerCase())) {
        seen.add(value.toLowerCase());
        values.push(value);
      }
    }
    if (values.length) {
      return values;
    }
  }
  return [];
}

export function normalizeDoi(value: string | null): string | null {
  if (!value) {
    return null;
  }
  let doi = value.trim().toLowerCase();
  for (const prefix of ["https://doi.org/", "http://doi.org/", "doi:"]) {
    if (doi.startsWith(prefix)) {
      doi = doi.slice(prefix.length);
    }
  }
  doi = doi.replace(/^\/+|[/\s]+$/g, "");
  return /^10\.\d{4,9}\//.test(doi) ? doi : null;
}

export function normalizeArxivId(value: string | null): string | null {
  if (!value) {
    return null;
  }
  let id = value.trim().toLowerCase();
  // arXiv serves the same paper under /abs/, /html/, and /pdf/, and the
  // rendered HTML version is increasingly what people land on
  const fromUrl = id.match(
    /^https?:\/\/arxiv\.org\/(?:abs|html|pdf)\/(.+?)(?:\.pdf)?$/,
  );
  if (fromUrl) {
    id = fromUrl[1];
  }
  if (id.startsWith("arxiv:")) {
    id = id.slice("arxiv:".length);
  }
  id = id.replace(/^\/+|\/+$/g, "").replace(/v\d+$/, "");
  return /^\d{4}\.\d{4,5}$/.test(id) || /^[a-z-]+(\.[a-z]{2})?\/\d{7}$/.test(id)
    ? id
    : null;
}

function cleanText(node: Element | null): string | null {
  const text = node?.textContent?.replace(/\s+/g, " ").trim();
  return text || null;
}

/**
 * Read what arXiv's rendered HTML carries in its own DOM.
 *
 * The /abs/ page publishes citation meta tags, but the LaTeXML-rendered
 * full text at /html/ publishes none, so the paper's title block is the
 * only place its metadata appears. Without this, landing on the HTML
 * version of a paper reads as an untitled reference with nothing but an ID.
 */
function arxivHtmlMetadata(): {
  title: string | null;
  authors: string | null;
  year: string | null;
} {
  const authors = [...document.querySelectorAll(".ltx_creator .ltx_personname")]
    .map((node) => cleanText(node))
    .filter((name): name is string => Boolean(name));
  // The submission line, e.g.
  // "arXiv:2608.06314v1 [physics.flu-dyn] 06 Aug 2026"
  const watermark = cleanText(document.querySelector("#watermark-tr")) ?? "";
  return {
    title:
      cleanText(document.querySelector("h1.ltx_title_document")) ??
      cleanText(document.querySelector("title")),
    authors: authors.join(" and ") || null,
    year: watermark.match(/\b(?:19|20)\d{2}\b/)?.[0] ?? null,
  };
}

function isArxiv(url: string): boolean {
  try {
    return /(^|\.)arxiv\.org$/.test(new URL(url).hostname);
  } catch {
    return false;
  }
}

/**
 * Read the reference described by the current page.
 *
 * Publishers overwhelmingly publish Highwire Press or Dublin Core citation
 * meta tags, which is what Zotero's own translators lean on, so reading those
 * covers most journals without a per-site scraper.
 */
export function detectReference(
  url: string = window.location.href,
): DetectedReference | null {
  const doi = normalizeDoi(
    metaContent([
      "citation_doi",
      "dc.identifier",
      "DC.identifier",
      "dc.Identifier",
      "prism.doi",
    ]),
  );
  const arxivId =
    normalizeArxivId(metaContent(["citation_arxiv_id"])) ??
    normalizeArxivId(url);
  // Only arXiv's own pages get read out of the DOM, and only where the
  // citation tags a publisher would have emitted are missing
  const fromDom = isArxiv(url)
    ? arxivHtmlMetadata()
    : { title: null, authors: null, year: null };
  const title =
    metaContent(["citation_title", "dc.title", "DC.title", "og:title"]) ??
    fromDom.title;
  if (!doi && !arxivId && !title) {
    return null;
  }
  const authors =
    metaContents(["citation_author", "dc.creator"]).join(" and ") ||
    (fromDom.authors ?? "");
  const dateString =
    metaContent([
      "citation_publication_date",
      "citation_date",
      "dc.date",
      "DC.date",
      "prism.publicationDate",
    ]) ?? "";
  const yearMatch = dateString.match(/\d{4}/);
  return {
    doi,
    arxivId,
    title,
    authors: authors || null,
    year: yearMatch ? yearMatch[0] : fromDom.year,
    journal: metaContent([
      "citation_journal_title",
      "citation_conference_title",
      "prism.publicationName",
    ]),
    url,
  };
}

/**
 * Build a citation key of the form ``lastname2024word``, matching the style
 * Zotero and Better BibTeX produce.
 */
export function suggestCitationKey(reference: DetectedReference): string {
  const firstAuthor = (reference.authors ?? "").split(" and ")[0] ?? "";
  // "Last, First" and "First Last" are both common in citation meta tags
  const lastName = firstAuthor.includes(",")
    ? firstAuthor.split(",")[0]
    : firstAuthor.split(/\s+/).slice(-1)[0];
  const titleWord =
    (reference.title ?? "")
      .split(/\s+/)
      .map((word) => word.replace(/[^A-Za-z0-9]/g, ""))
      .find((word) => word.length > 3) ?? "";
  const key = [
    lastName.replace(/[^A-Za-z0-9]/g, "").toLowerCase(),
    reference.year ?? "",
    titleWord.toLowerCase(),
  ]
    .filter(Boolean)
    .join("");
  return key || "reference";
}

/** The pull request number a GitHub URL names, if it names one. */
export function getGithubPullNumber(url: string): number | null {
  const parts = new URL(url).pathname.split("/").filter(Boolean);
  if (parts.length < 4 || parts[2] !== "pull") {
    return null;
  }
  const number = Number(parts[3]);
  return Number.isInteger(number) && number > 0 ? number : null;
}

/** Where an imported file came from, as calkit.yaml's `imported_from`. */
export type ImportSource =
  | { kind: "doi"; importedFrom: { doi: string } }
  | {
      kind: "git";
      importedFrom: { git_repo_url: string; path: string; git_ref: string };
    }
  | { kind: "project"; importedFrom: { project: string; path: string } }
  | { kind: "url"; importedFrom: { url: string } };

/**
 * Where a file came from, from one thing pasted: a DOI, a link to a file on
 * GitHub, `owner/project/path` for another Calkit project, or any URL.
 */
export function getImportSource(text: string): ImportSource | null {
  const value = text.trim();
  if (!value) {
    return null;
  }
  const doi = normalizeDoi(value);
  if (doi) {
    return { kind: "doi", importedFrom: { doi } };
  }
  if (!/^https?:\/\//i.test(value)) {
    const parts = value.split("/").filter(Boolean);
    return parts.length >= 3 && !value.includes(" ")
      ? {
          kind: "project",
          importedFrom: {
            project: parts.slice(0, 2).join("/"),
            path: parts.slice(2).join("/"),
          },
        }
      : null;
  }
  const url = new URL(value);
  const parts = url.pathname.split("/").filter(Boolean);
  // A file on GitHub, e.g., github.com/owner/repo/blob/main/data/x.csv
  if (
    url.hostname === "github.com" &&
    ["blob", "tree"].includes(parts[2]) &&
    parts.length >= 5
  ) {
    return {
      kind: "git",
      importedFrom: {
        git_repo_url: `https://github.com/${parts[0]}/${parts[1]}`,
        git_ref: decodeURIComponent(parts[3]),
        path: parts.slice(4).map(decodeURIComponent).join("/"),
      },
    };
  }
  return { kind: "url", importedFrom: { url: value } };
}
