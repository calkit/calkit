/**
 * How a subproject's page URL, e.g., /owner/paper/subprojects/figs, maps
 * to the name the hub knows it by, e.g., paper~figs, which its routes and
 * the API address it with.
 */

// Joins a subproject's name to its superproject's; never in a project's
// own name, and left as is in URLs
export const SUBPROJECT_SEP = "~"

const SUBPROJECTS_SEGMENT = "subprojects"

/** Split a path into its pathname and the search and hash after it. */
function splitPath(path: string): [string, string] {
  const i = path.search(/[?#]/)
  return i === -1 ? [path, ""] : [path.slice(0, i), path.slice(i)]
}

/**
 * Return the path the router knows a browser path by, e.g.,
 * /owner/paper/subprojects/figs/files as /owner/paper~figs/files.
 */
export function toRoutePath(path: string): string {
  const [pathname, rest] = splitPath(path)
  const parts = pathname.split("/")
  const names = [parts[2]]
  let i = 3
  while (parts[i] === SUBPROJECTS_SEGMENT && parts[i + 1]) {
    names.push(parts[i + 1])
    i += 2
  }
  if (!parts[1] || !parts[2] || names.length === 1) {
    return path
  }
  return (
    ["", parts[1], names.join(SUBPROJECT_SEP), ...parts.slice(i)].join("/") +
    rest
  )
}

/**
 * Return the path shown in the browser for one the router knows, e.g.,
 * /owner/paper~figs/files as /owner/paper/subprojects/figs/files.
 */
export function toBrowserPath(path: string): string {
  const [pathname, rest] = splitPath(path)
  const parts = pathname.split("/")
  const name = (parts[2] ?? "").replace(/%7E/gi, SUBPROJECT_SEP)
  if (!parts[1] || !name.includes(SUBPROJECT_SEP)) {
    return path
  }
  const [first, ...subs] = name.split(SUBPROJECT_SEP)
  return (
    [
      "",
      parts[1],
      first,
      ...subs.flatMap((sub) => [SUBPROJECTS_SEGMENT, sub]),
      ...parts.slice(3),
    ].join("/") + rest
  )
}

/** Return a project's name as shown, e.g., paper~figs as "paper › figs". */
export function formatProjectName(name: string): string {
  return name.split(SUBPROJECT_SEP).join(" › ")
}
