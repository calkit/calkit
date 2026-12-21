/**
 * What lets someone without an account, or not signed in, keep working on
 * a project: the access link they were sent, sent with every request about
 * its project, and the secret making the to-dos they made theirs, both kept
 * in this browser by project.
 */

const getLinkKey = (ownerName: string, projectName: string) =>
  `calkit:access-link:${ownerName}/${projectName}`.toLowerCase()

const getSecretKey = (ownerName: string, projectName: string) =>
  `calkit:todo-secret:${ownerName}/${projectName}`.toLowerCase()

// Kept here too, for a browser not allowing storage
const memory = new Map<string, string>()

const read = (key: string): string | null => {
  try {
    return localStorage.getItem(key) ?? memory.get(key) ?? null
  } catch {
    return memory.get(key) ?? null
  }
}

const write = (key: string, value: string | null) => {
  if (value === null) memory.delete(key)
  else memory.set(key, value)
  try {
    if (value === null) localStorage.removeItem(key)
    else localStorage.setItem(key, value)
  } catch {
    // Not allowed, so only till they leave
  }
}

export const getAccessLinkToken = (ownerName: string, projectName: string) =>
  read(getLinkKey(ownerName, projectName))

export const saveAccessLinkToken = (
  ownerName: string,
  projectName: string,
  token: string,
) => write(getLinkKey(ownerName, projectName), token)

/**
 * The link token for the project an API request is about, if any, from its
 * URL, which the client gives whole, e.g., with the API's own address and
 * path before "/projects".
 */
export const getAccessLinkTokenForUrl = (url: string | undefined) => {
  let path = url ?? ""
  try {
    path = new URL(path, "http://localhost").pathname
  } catch {
    // Not a URL, so taken as a path
  }
  const match = /(?:^|\/)projects\/([^/?#]+)\/([^/?#]+)/.exec(path)
  if (!match) return null
  try {
    return getAccessLinkToken(
      decodeURIComponent(match[1]),
      decodeURIComponent(match[2]),
    )
  } catch {
    return null
  }
}

export const getTodoSecret = (ownerName: string, projectName: string) =>
  read(getSecretKey(ownerName, projectName))

export const saveTodoSecret = (
  ownerName: string,
  projectName: string,
  secret: string | null,
) => write(getSecretKey(ownerName, projectName), secret)

/** Headers making a project's to-dos made without an account theirs. */
export const getTodoSecretHeaders = (
  ownerName: string,
  projectName: string,
): { "X-Todo-Secret"?: string } => {
  const secret = getTodoSecret(ownerName, projectName)
  return secret ? { "X-Todo-Secret": secret } : {}
}
