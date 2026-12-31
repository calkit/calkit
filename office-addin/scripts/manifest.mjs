/**
 * Write the add-in's manifest for the hub serving it, at
 * `dist/manifest.xml`, or with `--dev`, `manifest-dev.xml` for the dev
 * server on https://localhost:3000.
 *
 * The hub is `HUB_URL`, e.g., https://calkit.io, which serves the add-in
 * under /office/. Its ID is derived from that URL, so add-ins from
 * different hubs, e.g., a self-hosted one, can be installed side by side.
 */
import { createHash } from "node:crypto";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const dev = process.argv.includes("--dev");
export const DEV_URL = "https://localhost:3000";

/** A name-based UUID (version 5), stable for the same name. */
function getUuid5(name) {
  // The URL namespace from RFC 4122
  const namespace = Buffer.from("6ba7b8119dad11d180b400c04fd430c8", "hex");
  const hash = createHash("sha1")
    .update(Buffer.concat([namespace, Buffer.from(name)]))
    .digest();
  hash[6] = (hash[6] & 0x0f) | 0x50;
  hash[8] = (hash[8] & 0x3f) | 0x80;
  const hex = hash.subarray(0, 16).toString("hex");
  return [
    hex.slice(0, 8),
    hex.slice(8, 12),
    hex.slice(12, 16),
    hex.slice(16, 20),
    hex.slice(20),
  ].join("-");
}

const hubUrl = (dev ? DEV_URL : process.env.HUB_URL ?? "").replace(/\/+$/, "");
if (!/^https:\/\//.test(hubUrl)) {
  console.error(
    "Set HUB_URL to the https URL of the hub serving the add-in, " +
      "e.g., HUB_URL=https://calkit.io",
  );
  process.exit(1);
}
const { version } = JSON.parse(
  readFileSync(join(root, "package.json"), "utf-8"),
);
const host = new URL(hubUrl).host;
const values = {
  ID: getUuid5(`${hubUrl}/office/`),
  // Office wants four numbers
  VERSION: `${version}.0`,
  NAME: dev
    ? "Calkit (dev)"
    : host === "calkit.io"
    ? "Calkit"
    : `Calkit (${host})`,
  BASE: dev ? `${hubUrl}/` : `${hubUrl}/office/`,
  ORIGIN: hubUrl,
};
const manifest = readFileSync(join(root, "manifest.template.xml"), "utf-8")
  .replace(/^<!--.*-->\n/m, "")
  .replace(/\{\{(\w+)\}\}/g, (_, name) => values[name]);
const out = dev
  ? join(root, "manifest-dev.xml")
  : join(root, "dist", "manifest.xml");
mkdirSync(dirname(out), { recursive: true });
writeFileSync(out, manifest);
console.log(`Wrote ${out}`);
