// Generate THIRD-PARTY-NOTICES.txt with the licenses of what's built into the
// PowerPoint preview's libraries.
//
// Their browser builds have their dependencies in them, whose own folders, with
// their licenses, .vscodeignore leaves out. Run at package time, like the
// changelog, so the licenses are those of the packages installed.
const fs = require("node:fs");
const path = require("node:path");

const root = path.join(__dirname, "..");
const BUNDLES = ["jszip", "pptx-preview"];
const LICENSE_NAME = /^(licen[sc]e|notice|copying|copyright)/i;
// Packages that say their license in package.json without including its text
const NO_TEXT = new Set(["pptx-preview"]);

// Where a package that another depends on is installed: in it, or above it
function findPackage(name, from) {
  for (let dir = from; dir.startsWith(root); dir = path.dirname(dir)) {
    const found = path.join(dir, "node_modules", name);
    if (fs.existsSync(path.join(found, "package.json"))) {
      return found;
    }
  }
  throw new Error(`${name} isn't installed`);
}

function readLicense(dir, name) {
  // ECharts has a folder of them too, for code from other projects
  const files = [dir, path.join(dir, "licenses")]
    .filter((d) => fs.existsSync(d))
    .flatMap((d) => fs.readdirSync(d).map((file) => path.join(d, file)))
    .filter(
      (file) =>
        LICENSE_NAME.test(path.basename(file)) && fs.statSync(file).isFile(),
    );
  if (files.length) {
    return files.map((file) => fs.readFileSync(file, "utf8").trim());
  }
  // Some only have it in their README
  const readme = path.join(dir, "README.md");
  const section =
    fs.existsSync(readme) &&
    /^#+ *license\s*\n([\s\S]*?copyright[\s\S]*?)(?=^#|$(?![\s\S]))/im.exec(
      fs.readFileSync(readme, "utf8"),
    );
  if (section) {
    return [section[1].trim()];
  }
  if (NO_TEXT.has(name)) {
    return ["The package doesn't include the text of its license."];
  }
  throw new Error(`No license found for ${name}`);
}

const dirs = new Set();
function addPackage(name, from) {
  const dir = findPackage(name, from);
  if (!dirs.has(dir)) {
    dirs.add(dir);
    const { dependencies } = require(path.join(dir, "package.json"));
    Object.keys(dependencies ?? {}).forEach((dep) => addPackage(dep, dir));
  }
}
BUNDLES.forEach((name) => addPackage(name, root));

const sections = [...dirs]
  .map((dir) => ({ dir, ...require(path.join(dir, "package.json")) }))
  .sort((a, b) => a.name.localeCompare(b.name))
  .map(({ dir, name, version, license, author }) => {
    const by = typeof author === "string" ? author : author?.name;
    return [
      `${name} ${version}`,
      `License: ${license}${by ? `\nAuthor: ${by}` : ""}`,
      ...readLicense(dir, name),
    ].join("\n\n");
  });
const header =
  "This extension includes the following software, built into the libraries\n" +
  "its PowerPoint preview uses.";
fs.writeFileSync(
  path.join(root, "THIRD-PARTY-NOTICES.txt"),
  `${[header, ...sections].join(`\n\n${"-".repeat(72)}\n\n`)}\n`,
);
