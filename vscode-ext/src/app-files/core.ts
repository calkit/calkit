/**
 * Files edited or viewed in another app, e.g., slides in PowerPoint, and
 * getting one DVC links into its cache ready to open there.
 */
import * as fs from "node:fs";
import * as path from "node:path";

// Kinds of files people open in another app. Scripts and programs are left
// out, since opening one can run it.
export const APP_FILE_EXTENSIONS = [
  ...[".doc", ".docx", ".docm", ".xls", ".xlsx", ".xlsm"],
  ...[".ppt", ".pptx", ".pptm", ".odt", ".ods", ".odp"],
  ...[".pages", ".numbers", ".key", ".csv", ".pdf", ".html", ".htm"],
  ...[".png", ".jpg", ".jpeg", ".gif", ".tif", ".tiff", ".svg", ".xcf"],
];

export function isAppFile(filePath: string): boolean {
  return APP_FILE_EXTENSIONS.includes(path.extname(filePath).toLowerCase());
}

// Where the cache keeps an object, named by its hash and with no extension
const CACHE_OBJECT =
  /^(.*?)(?:[\\/]files[\\/]md5)?[\\/][0-9a-f]{2}[\\/][0-9a-f]{30}$/;

// Where a symlink points, or undefined if it isn't one or isn't there
function getLinkTarget(filePath: string): string | undefined {
  try {
    return path.resolve(path.dirname(filePath), fs.readlinkSync(filePath));
  } catch {
    return undefined;
  }
}

// Why a file can't be read, or undefined if it's there. One linked into a
// DVC cache can be missing since the cache is, e.g., on an unplugged drive.
export function getMissingReason(filePath: string): string | undefined {
  if (fs.existsSync(filePath)) {
    return undefined;
  }
  const name = path.basename(filePath);
  const target = getLinkTarget(filePath);
  if (!target) {
    return `${name} not found`;
  }
  const cacheDir = CACHE_OBJECT.exec(target)?.[1];
  if (!cacheDir) {
    return `${name} links to missing file ${target}`;
  }
  return fs.existsSync(cacheDir)
    ? `${name} missing from DVC cache. Pull to get it.`
    : `${name} is in DVC cache at ${cacheDir}, which isn't available. ` +
        "Check its drive is connected.";
}

// Put a copy of a file in place of its link into the DVC cache, as
// `dvc unprotect` does, returning whether it was one. An app would open the
// object the link leads to, which has no extension to say what it is, and
// could save over it, changing every version that shares it.
export async function copyOutOfDvcCache(filePath: string): Promise<boolean> {
  const stat = await fs.promises.lstat(filePath);
  const target = getLinkTarget(filePath);
  const linked = target
    ? CACHE_OBJECT.test(target)
    : // DVC makes what it hard links read-only
      stat.nlink > 1 && (stat.mode & 0o222) === 0;
  if (!linked) {
    return false;
  }
  const tmpPath = path.join(
    path.dirname(filePath),
    `.${path.basename(filePath)}.${process.pid}.tmp`,
  );
  try {
    await fs.promises.copyFile(filePath, tmpPath);
    await fs.promises.chmod(tmpPath, 0o644);
    await fs.promises.rename(tmpPath, filePath);
  } catch (error) {
    await fs.promises.rm(tmpPath, { force: true });
    throw error;
  }
  return true;
}
