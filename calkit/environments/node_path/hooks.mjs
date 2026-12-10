// Resolves a package an ES module imports from NODE_PATH when it isn't in a
// node_modules above the module
import { delimiter, join } from "node:path";
import { pathToFileURL } from "node:url";

const parentURLs = (process.env.NODE_PATH || "")
  .split(delimiter)
  .filter(Boolean)
  .map((dir) => pathToFileURL(join(dir, "..", "package.json")).href);

export async function resolve(specifier, context, nextResolve) {
  try {
    return await nextResolve(specifier, context);
  } catch (error) {
    // Only packages, not paths or URLs
    if (error?.code !== "ERR_MODULE_NOT_FOUND" || /^[./]|^\w+:/.test(specifier)) {
      throw error;
    }
    for (const parentURL of parentURLs) {
      try {
        return await nextResolve(specifier, { ...context, parentURL });
      } catch {}
    }
    throw error;
  }
}
