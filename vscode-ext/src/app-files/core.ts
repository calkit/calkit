/**
 * Files edited or viewed in another app, e.g., slides in PowerPoint, and
 * getting one DVC links into its cache ready to open there.
 */
import { randomUUID } from "node:crypto";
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

// Copies being made, by path, so opening a file twice makes one
const copies = new Map<string, Promise<boolean>>();

// Put a copy of a file in place of its link into the DVC cache, as
// `dvc unprotect` does, returning whether it was one. An app would open the
// object the link leads to, which has no extension to say what it is, and
// could save over it, changing every version that shares it.
export function copyOutOfDvcCache(filePath: string): Promise<boolean> {
  const copy = async (): Promise<boolean> => {
    const link = await fs.promises.lstat(filePath);
    const target = getLinkTarget(filePath);
    const file = await fs.promises.stat(filePath);
    const linked =
      (target !== undefined &&
        // It may lead there through another link
        [target, await fs.promises.realpath(filePath)].some((p) =>
          CACHE_OBJECT.test(p),
        )) ||
      // DVC makes what it hard links read-only
      (file.nlink > 1 && (file.mode & 0o222) === 0);
    if (!linked || !file.isFile()) {
      return false;
    }
    const tmpPath = path.join(
      path.dirname(filePath),
      `.${path.basename(filePath)}.${randomUUID()}.tmp`,
    );
    try {
      await fs.promises.copyFile(
        filePath,
        tmpPath,
        fs.constants.COPYFILE_EXCL | fs.constants.COPYFILE_FICLONE,
      );
      await fs.promises.chmod(tmpPath, (file.mode & 0o777) | 0o200);
      // The pipeline may have rewritten it meanwhile
      const now = await fs.promises.lstat(filePath);
      if (
        now.dev !== link.dev ||
        now.ino !== link.ino ||
        now.mtimeMs !== link.mtimeMs ||
        getLinkTarget(filePath) !== target
      ) {
        return await copy();
      }
      await fs.promises.rename(tmpPath, filePath);
      return true;
    } finally {
      await fs.promises.rm(tmpPath, { force: true });
    }
  };
  let made = copies.get(filePath);
  if (!made) {
    made = copy().finally(() => copies.delete(filePath));
    copies.set(filePath, made);
  }
  return made;
}

// Why a file shouldn't be handed to its app, or undefined if it's fine. A
// link can be named as a document and lead to a program, which would run.
export function getUnsafeReason(filePath: string): string | undefined {
  const name = path.basename(filePath);
  const realPath = fs.realpathSync(filePath);
  if (!fs.statSync(realPath).isFile()) {
    return `${name} is a folder`;
  }
  if (!isAppFile(filePath)) {
    return `Can't open this kind of file in an app: ${name}`;
  }
  return isAppFile(realPath)
    ? undefined
    : `${name} links to another kind of file: ${realPath}`;
}
