/**
 * Which hub a project belongs to, from its calkit.yaml, and which projects
 * an Overleaf project is in, from what a sync writes there.
 */
import { HUBS, normalizeHubUrl } from "./hubs";

/**
 * The hub a calkit.yaml says its project belongs to.
 *
 * A project only names its hub when that hub isn't calkit.io, so an
 * absent key means calkit.io rather than "whichever hub the reader
 * happens to be using". This matches `ProjectInfo.hub` in the Python
 * package, where the field is likewise absent for calkit.io.
 *
 * Only that one top-level scalar is read, rather than pulling in a YAML
 * parser for a file nothing else here looks at.
 */
export function hubUrlFromCalkitYaml(text: string): string {
  // Quoted either way, or bare and running up to a trailing comment
  const match = text.match(
    /^hub:[ \t]*(?:"([^"]*)"|'([^']*)'|([^#\n]*?))[ \t]*(?:#.*)?$/m,
  );
  const declared = (match?.[1] ?? match?.[2] ?? match?.[3])?.trim();
  if (!declared) {
    return HUBS.production.webUrl;
  }
  return normalizeHubUrl(declared);
}

/** What a sync records on Overleaf, e.g., which projects a paper is in. */
export const INFO_PATH = "_calkit/info.yaml";

/** A project an Overleaf project is in, by one URL or both. */
export interface OverleafHome {
  /** Its page on a hub, e.g., `https://calkit.io/alice/wake`. */
  projectUrl?: string;
  /** Its Git repo, e.g., `https://github.com/alice/wake`. */
  gitRepoUrl?: string;
}

/** The projects an Overleaf project's `_calkit/info.yaml` names. */
export function getHomes(text: string): OverleafHome[] {
  // Each list item, as Calkit writes it, starts with a dash
  const items = text.split(/^[ \t]*-[ \t]+/m).slice(1);
  const getUrl = (item: string, key: string): string | undefined => {
    const match = item.match(
      new RegExp(`^[ \\t]*${key}:[ \\t]*["']?([^"'\\s]+)["']?[ \\t]*$`, "m"),
    );
    try {
      const url = new URL(match?.[1] ?? "");
      return ["http:", "https:"].includes(url.protocol) ? url.href : undefined;
    } catch {
      return undefined;
    }
  };
  return items
    .map((item) => ({
      projectUrl: getUrl(item, "project_url"),
      gitRepoUrl: getUrl(item, "git_repo_url"),
    }))
    .filter((home) => home.projectUrl || home.gitRepoUrl);
}

/** The owner and name of a home that's a project on the given hub. */
export function getHubProject(
  home: OverleafHome,
  hubWebUrl: string,
): { owner: string; name: string } | null {
  if (!home.projectUrl) {
    return null;
  }
  const url = new URL(home.projectUrl);
  const [owner, name, ...rest] = url.pathname.split("/").filter(Boolean);
  if (url.origin !== new URL(hubWebUrl).origin || !name || rest.length) {
    return null;
  }
  try {
    return {
      owner: decodeURIComponent(owner),
      name: decodeURIComponent(name),
    };
  } catch {
    // A malformed escape, which URL accepts
    return null;
  }
}
