import { readFileSync, writeFileSync } from "node:fs";
import { pathToFileURL } from "node:url";

// Firefox runs the worker as a background script, since it doesn't run
// service workers in extensions, and Chrome warns about that key when it's
// loaded unpacked, so it's only added for Firefox and the stores' package,
// which each browser reads ignoring the other's key.
export function addFirefoxBackground(manifest) {
  const background = manifest.background;
  background.scripts = [background.service_worker];
  return manifest;
}

if (import.meta.url === pathToFileURL(process.argv[1]).href) {
  const path = process.argv[2];
  if (!path) {
    throw new Error("Usage: node scripts/firefox-manifest.mjs <manifest path>");
  }
  const manifest = addFirefoxBackground(JSON.parse(readFileSync(path, "utf8")));
  writeFileSync(path, JSON.stringify(manifest, null, 2) + "\n");
}
