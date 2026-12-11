/**
 * Which of a project's files are worth offering to put in slides, so lists
 * show results and data rather than configuration and tool state.
 */

const CONFIG_NAMES = new Set([
  "calkit.yaml",
  "dvc.yaml",
  "dvc.lock",
  "params.yaml",
  "pyproject.toml",
  "uv.lock",
  "pixi.toml",
  "pixi.lock",
  "environment.yml",
  "environment.yaml",
  "requirements.txt",
  "renv.lock",
  "project.toml",
  "manifest.toml",
  "package.json",
  "package-lock.json",
  "tsconfig.json",
  "mkdocs.yml",
  "mkdocs.yaml",
  "codemeta.json",
  "citation.cff",
  "latexmkrc",
  "devcontainer.json",
]);

const TOOL_DIRS = new Set(["node_modules", "__pycache__", "venv"]);

/** Whether a path is one someone would put in a slide, not config or tool state. */
export function isContentPath(path: string): boolean {
  const parts = path.split("/").filter((p) => p !== "");
  if (parts.length === 0) {
    return false;
  }
  if (parts.some((p) => p.startsWith(".") || TOOL_DIRS.has(p))) {
    return false;
  }
  const name = parts[parts.length - 1].toLowerCase();
  return !CONFIG_NAMES.has(name) && !name.endsWith(".lock");
}
