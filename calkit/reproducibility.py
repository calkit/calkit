"""Checking how reproducible a project is."""

import bisect
import json
import os
import posixpath
import re
from typing import Any, Callable

from pydantic import BaseModel, Field, computed_field

import calkit
from calkit.provenance import (
    PROVENANCE_ARTIFACT_TYPES,
    find_project_provenance_gaps,
    has_provenance,
)

INSTRUCTIONS_NOTE = (
    "Note that these could be as simple as telling the user to "
    "execute `calkit run`, so long as that will "
    "reproduce everything."
)

# File types that are hard to make by hand. A misc artifact of one of these
# with nothing saying where it came from most likely came out of a script,
# or was exported from an image editor's or office suite's project file,
# and either way there is a stage, an import, or a person to record.
# Plain text formats are left out, since a hand-written config or note is
# its own record.
MISC_EXTENSIONS_NEEDING_PROVENANCE = {
    # Rasters
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".tif",
    ".tiff",
    ".webp",
    ".bmp",
    # Vector and page formats, which are exported rather than typed
    ".svg",
    ".pdf",
    ".eps",
    # Office documents
    ".docx",
    ".pptx",
    ".xlsx",
    ".odt",
    ".odp",
    ".ods",
    # Binary data and archives
    ".h5",
    ".hdf5",
    ".nc",
    ".npy",
    ".npz",
    ".parquet",
    ".pkl",
    ".pickle",
    ".mat",
    ".zip",
    ".tar",
    ".gz",
}

# What counts as a script when looking for ones the pipeline never runs.
SCRIPT_EXTENSIONS = {
    ".py",
    ".sh",
    ".bash",
    ".zsh",
    ".r",
    ".jl",
    ".m",
    ".ipynb",
    ".ps1",
}

# Directories whose scripts belong to tooling rather than to the analysis,
# so their absence from the pipeline says nothing about reproducibility.
# Environment directories are usually gitignored, but not always, e.g.,
# renv keeps its activation script in the repo.
_SCRIPT_DIRS_IGNORED = {
    ".calkit",
    ".devcontainer",
    ".git",
    ".github",
    ".ipynb_checkpoints",
    ".pixi",
    ".venv",
    "node_modules",
    "renv",
    "venv",
}


#: Parts of the check that carry per-item detail, and the attribute
#: holding it. The summary counts them; asking for a category lists them,
#: since a wall of findings buries the one line that says what to do next.
DETAIL_CATEGORIES = {
    "retyped": "retyped_values",
    "numbers": "unattributed_numbers",
    "document-values": "typed_document_values",
    "scripts": "scripts_not_in_pipeline",
    "outside": "paths_outside_project",
    "environments": "stages_without_env",
    "provenance": "misc_needing_provenance",
    "gaps": "provenance_gaps",
    "imports": "unchecked_imports",
    "line-endings": "eol_unpinned",
    "refvals": "refval_problems",
    "unchecked-refvals": "refvals_unchecked",
}


class ReproCheck(BaseModel):
    has_pipeline: bool
    has_readme: bool
    instructions_in_readme: bool
    is_dvc_repo: bool
    is_git_repo: bool
    has_calkit_info: bool
    has_dev_container: bool
    n_environments: int
    n_stages: int
    stages_with_env: list[str]
    stages_without_env: list[str]
    n_datasets: int
    n_datasets_no_import_or_stage: int
    n_figures: int
    n_figures_no_import_or_stage: int
    n_publications: int
    n_publications_no_import_or_stage: int
    n_misc: int = 0
    n_misc_no_import_or_stage: int = 0
    # Defaults so a check written before these types were counted still
    # loads
    n_tables: int = 0
    n_tables_no_import_or_stage: int = 0
    n_presentations: int = 0
    n_presentations_no_import_or_stage: int = 0
    # Paths of misc artifacts with no provenance whose file type is one
    # nobody makes by hand, so something should be recorded for them
    misc_needing_provenance: list[str] = []
    # Where figures, tables, and results, declared or cited by a document,
    # lead back to something nothing records the origin of, e.g., a figure
    # made from a dataset with no source
    provenance_gaps: list[str] = []
    # Where they lead back to an import from somewhere only described, e.g.,
    # a folder on someone's computer. Advisory, since it is recorded, but
    # nobody else can check it.
    unchecked_imports: list[str] = []
    # Paths of Git-tracked scripts no pipeline stage refers to, which the
    # pipeline therefore can't be reproducing
    scripts_not_in_pipeline: list[str] = []
    # Files outside the project that pipeline scripts and notebooks read or
    # write, e.g., an absolute path to a synced drive, which only exist on
    # the machine they were written on
    paths_outside_project: list[str] = []
    # Git-tracked text files the pipeline hashes whose line endings Git
    # doesn't pin, so a Windows checkout hashes them differently from
    # everyone else's and its stages read as out of date there
    eol_unpinned: list[str] = []
    n_dvc_remotes: int
    # Values the project computes that a manuscript typed out instead,
    # which go stale the next time the stage behind them runs
    retyped_values: list[dict] = Field(default_factory=list)
    # Result-like numbers with nothing recorded behind them. Advisory:
    # most numbers in a paper are not results, so this is a prompt to look
    # rather than a list of defects, and it is not counted against the
    # project.
    unattributed_numbers: list[dict] = Field(default_factory=list)
    # Every value typed into a LaTeX document rather than read from its
    # origin or marked to ignore, as 'calkit check document values' finds
    # them. Advisory here, while that command fails for any.
    typed_document_values: list[dict] = Field(default_factory=list)
    #: How many values the project records as quoted from references
    n_refvals: int = 0
    #: What's wrong with values quoted from references: one that doesn't
    #: match its reference's PDF, one a document quotes that isn't
    #: recorded, or a reference quoted but never cited
    refval_problems: list[dict] = Field(default_factory=list)
    #: Values quoted from references with no PDF to check them against
    refvals_unchecked: list[dict] = Field(default_factory=list)
    # TODO: Check calkit remotes are authenticated

    @computed_field  # type: ignore[prop-decorator]
    @property
    def recommendation(self) -> str | None:
        """Formulate a recommendation for the project."""
        if not self.is_git_repo:
            return "Since this is not a Git repo, run `git init` next."
        if not self.has_readme:
            return (
                "There is no README.md file. "
                "Create one, and ensure it has basic instructions for "
                "reproducing this project's results. " + INSTRUCTIONS_NOTE
            )
        if not self.instructions_in_readme:
            return (
                "The README.md file doesn't contain "
                "basic instructions for reproducing results, "
                "so these should be added next. " + INSTRUCTIONS_NOTE
            )
        if not self.is_dvc_repo:
            return "DVC has not been initialized. Run `dvc init` next."
        if not self.n_dvc_remotes:
            return (
                "No DVC remotes have been defined. "
                "Run `calkit config remote` or `dvc remote add` next."
            )
        if not self.has_pipeline:
            return (
                "There is no DVC pipeline. "
                "Add some stages with `dvc stage add`."
            )
        if not self.has_calkit_info:
            return (
                "There is no `calkit.yaml` file. "
                "Add some artifacts with `calkit new`."
            )
        if self.n_environments == 0:
            return (
                "There are no computational environments defined. "
                "Add one with `calkit new environment`."
            )
        if self.n_stages_without_env > 0:
            return (
                f"There are {self.n_stages_without_env} stages "
                f"({', '.join(self.stages_without_env)}) "
                "with commands "
                "executed outside a defined environment. "
                "Define the environment for those next."
            )
        if self.paths_outside_project:
            return (
                f"There are {len(self.paths_outside_project)} files outside "
                "the project that pipeline scripts use, e.g., "
                f"{self.paths_outside_project[0]}. They only exist on one "
                "machine, so the pipeline can't run anywhere else. Move them "
                "into the project and use paths relative to it."
            )
        if self.n_scripts_not_in_pipeline > 0:
            return (
                f"There are {self.n_scripts_not_in_pipeline} scripts "
                f"({', '.join(self.scripts_not_in_pipeline)}) "
                "that no pipeline stage runs, so whatever they produce "
                "can't be reproduced with `calkit run`. Add stages for "
                "them, or remove them if they're no longer used."
            )
        # These are a subset of the misc artifacts flagged below, but the
        # more pointed finding comes first: a PNG with nothing recorded
        # almost certainly came out of a script or an editor's project file
        if self.n_misc_needing_provenance > 0:
            return (
                f"There are {self.n_misc_needing_provenance} misc "
                f"artifacts ({', '.join(self.misc_needing_provenance)}) "
                "of a kind that isn't made by hand, with no provenance "
                "recorded. Add the stage that produces them, the project "
                "file they were exported from, or who created them."
            )
        if self.provenance_gaps:
            return (
                f"There are {len(self.provenance_gaps)} figures, tables, or "
                "results whose origin isn't defined, e.g., "
                f"{self.provenance_gaps[0]}. Record where each came from "
                "in calkit.yaml with imported_from or created_by, or add "
                "the stage that makes it. A person can't create an "
                "exported format like PNG, so it needs a stage or an import."
            )
        for artifact_type in PROVENANCE_ARTIFACT_TYPES:
            n_bad = getattr(self, f"n_{artifact_type}_no_import_or_stage")
            if n_bad:
                return (
                    f"There are {n_bad} {artifact_type} with no provenance "
                    "recorded: neither produced by a pipeline stage, nor "
                    "imported, nor attributed to whoever collected or "
                    "created them. Define where they came from or create "
                    "stage(s) to produce them."
                )
        if self.eol_unpinned:
            return (
                f"There are {len(self.eol_unpinned)} files the pipeline "
                "hashes whose line endings Git doesn't pin, e.g., "
                f"{self.eol_unpinned[0]}. Git for Windows checks them out "
                "with CRLF, so they hash differently there and stages read "
                f"as out of date. To pin them, {calkit.EOL_FIX}."
            )
        if not self.has_dev_container:
            return (
                "No dev container spec is defined. "
                "Create one with `calkit update devcontainer`."
            )
        return None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def n_datasets_with_import_or_stage(self) -> int:
        return self.n_datasets - self.n_datasets_no_import_or_stage

    @computed_field  # type: ignore[prop-decorator]
    @property
    def n_figures_with_import_or_stage(self) -> int:
        return self.n_figures - self.n_figures_no_import_or_stage

    @computed_field  # type: ignore[prop-decorator]
    @property
    def n_publications_with_import_or_stage(self) -> int:
        return self.n_publications - self.n_publications_no_import_or_stage

    @computed_field  # type: ignore[prop-decorator]
    @property
    def n_misc_with_import_or_stage(self) -> int:
        return self.n_misc - self.n_misc_no_import_or_stage

    @computed_field  # type: ignore[prop-decorator]
    @property
    def n_tables_with_import_or_stage(self) -> int:
        return self.n_tables - self.n_tables_no_import_or_stage

    @computed_field  # type: ignore[prop-decorator]
    @property
    def n_presentations_with_import_or_stage(self) -> int:
        return self.n_presentations - self.n_presentations_no_import_or_stage

    @computed_field  # type: ignore[prop-decorator]
    @property
    def n_misc_needing_provenance(self) -> int:
        return len(self.misc_needing_provenance)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def n_scripts_not_in_pipeline(self) -> int:
        return len(self.scripts_not_in_pipeline)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def n_stages_without_env(self) -> int:
        return len(self.stages_without_env)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def n_stages_with_env(self) -> int:
        return len(self.stages_with_env)

    def _tag(self, category: str) -> str:
        """Where to look for the findings behind a line, if there are any."""
        return f" [-c {category}]" if self.details(category) else ""

    def to_pretty(self) -> str:
        """Format as a nice string to print."""
        txt = f"Is a Git repo: {calkit.check_or_x(self.is_git_repo)}\n"
        txt += f"Has README.md: {calkit.check_or_x(self.has_readme)}\n"
        txt += (
            f"Instructions in README.md: "
            f"{calkit.check_or_x(self.instructions_in_readme)}\n"
        )
        txt += f"DVC initialized: {calkit.check_or_x(self.is_dvc_repo)}\n"
        txt += f"DVC remote defined: {calkit.check_or_x(self.n_dvc_remotes)}\n"
        txt += f"Has pipeline: {calkit.check_or_x(self.has_pipeline)}\n"
        txt += f"Has Calkit info: {calkit.check_or_x(self.has_calkit_info)}\n"
        txt += (
            f"Has dev container spec: "
            f"{calkit.check_or_x(self.has_dev_container)}\n"
        )
        txt += (
            f"Environments defined: {self.n_environments} "
            f"{calkit.check_or_x(self.n_environments)}\n"
        )
        txt += (
            "Pipeline stages run in an environment: "
            f"{self.n_stages_with_env}/{self.n_stages} "
            f"{calkit.check_or_x(self.n_stages_without_env == 0)}"
            f"{self._tag('environments')}\n"
        )
        txt += (
            "Scripts not run by any pipeline stage: "
            f"{self.n_scripts_not_in_pipeline} "
            f"{calkit.check_or_x(self.n_scripts_not_in_pipeline == 0)}"
            f"{self._tag('scripts')}\n"
        )
        txt += (
            "Files outside the project used by pipeline scripts: "
            f"{len(self.paths_outside_project)} "
            f"{calkit.check_or_x(not self.paths_outside_project)}"
            f"{self._tag('outside')}\n"
        )
        txt += (
            "Pipeline files with line endings that differ on Windows: "
            f"{len(self.eol_unpinned)} "
            f"{calkit.check_or_x(not self.eol_unpinned)}"
            f"{self._tag('line-endings')}\n"
        )
        for artifact_type in PROVENANCE_ARTIFACT_TYPES:
            n = getattr(self, f"n_{artifact_type}")
            n_bad = getattr(self, f"n_{artifact_type}_no_import_or_stage")
            n_good = getattr(self, f"n_{artifact_type}_with_import_or_stage")
            txt += (
                f"{artifact_type.capitalize()} with provenance recorded "
                f"(stage, import, or attribution): {n_good}/{n} "
                f"{calkit.check_or_x(n_bad == 0)}\n"
            )
        txt += (
            "Misc artifacts not made by hand but lacking provenance: "
            f"{self.n_misc_needing_provenance} "
            f"{calkit.check_or_x(self.n_misc_needing_provenance == 0)}"
            f"{self._tag('provenance')}\n"
        )
        txt += (
            "Figures, tables, and results with origin not defined: "
            f"{len(self.provenance_gaps)} "
            f"{calkit.check_or_x(not self.provenance_gaps)}"
            f"{self._tag('gaps')}\n"
        )
        txt += (
            "Values typed out rather than read from the pipeline: "
            f"{len(self.retyped_values)} "
            f"{calkit.check_or_x(not self.retyped_values)}"
            f"{self._tag('retyped')}\n"
        )
        # No check mark either way: these are worth a look, not a verdict
        if self.unchecked_imports:
            txt += (
                "Imported from somewhere that can't be checked: "
                f"{len(self.unchecked_imports)} (worth a look)"
                f"{self._tag('imports')}\n"
            )
        if self.unattributed_numbers:
            txt += (
                "Numbers with nothing recorded behind them: "
                f"{len(self.unattributed_numbers)} (worth a look)"
                f"{self._tag('numbers')}\n"
            )
        if self.typed_document_values:
            txt += (
                "Values in LaTeX documents with no defined origin: "
                f"{len(self.typed_document_values)} (worth a look)"
                f"{self._tag('document-values')}\n"
            )
        if self.n_refvals or self.refval_problems:
            txt += (
                "Problems with values quoted from references: "
                f"{len(self.refval_problems)} "
                f"{calkit.check_or_x(not self.refval_problems)}"
                f"{self._tag('refvals')}\n"
            )
        if self.refvals_unchecked:
            txt += (
                "Values quoted from references with no PDF to check: "
                f"{len(self.refvals_unchecked)} (worth a look)"
                f"{self._tag('unchecked-refvals')}\n"
            )
        if self.recommendation:
            txt += f"\nRecommendation: {self.recommendation}\n"
        return txt

    def details(self, category: str) -> list:
        """The items behind one summary line."""
        return getattr(self, DETAIL_CATEGORIES[category], []) or []

    @property
    def categories_with_detail(self) -> list[str]:
        """Categories that have something to show, in reporting order."""
        return [c for c in DETAIL_CATEGORIES if self.details(c)]


def _strings_in(obj: object) -> list[str]:
    """Every string anywhere inside a nested dict/list structure."""
    if isinstance(obj, str):
        return [obj]
    if isinstance(obj, dict):
        return [s for v in obj.values() for s in _strings_in(v)]
    if isinstance(obj, list):
        return [s for v in obj for s in _strings_in(v)]
    return []


def find_scripts_not_in_pipeline(
    wdir: str = ".", ck_info: dict | None = None, pipeline: dict | None = None
) -> list[str]:
    """Return Git-tracked scripts that no pipeline stage refers to.

    A stage refers to a script by naming it anywhere in its definition:
    as its script or notebook, in its command, or among its inputs or
    dependencies. Both the DVC pipeline and the Calkit one are searched,
    since a stage declared in calkit.yaml may not have been compiled to
    dvc.yaml yet. Only tracked files are walked, which keeps this cheap and
    leaves out anything gitignored. Files under tooling and environment
    directories, and environment files themselves, are not scripts of the
    analysis and are skipped.
    """
    from git.exc import InvalidGitRepositoryError

    def get_stage_io_paths(pipeline: dict, ck_info: dict) -> list[str]:
        """The paths the pipeline's stages read and write, relative to the
        project."""
        paths = []
        for stage in (pipeline.get("stages") or {}).values():
            if not isinstance(stage, dict):
                continue
            wdir = stage.get("wdir") or ""
            for item in (stage.get("deps") or []) + (stage.get("outs") or []):
                for path in item if isinstance(item, dict) else [item]:
                    if isinstance(path, str):
                        paths.append(posixpath.join(wdir, path))
        stages = (ck_info.get("pipeline") or {}).get("stages") or {}
        for stage in stages.values():
            if not isinstance(stage, dict):
                continue
            wdir = stage.get("wdir") or ""
            for item in (stage.get("inputs") or []) + (
                stage.get("outputs") or []
            ):
                path = item.get("path") if isinstance(item, dict) else item
                if isinstance(path, str):
                    paths.append(posixpath.join(wdir, path))
        return [p for p in paths if p.strip()]

    try:
        repo = calkit.git.get_repo(wdir)
    except InvalidGitRepositoryError:
        return []
    if ck_info is None:
        ck_info = calkit.load_calkit_info(wdir=wdir, read_only=True)
    if pipeline is None:
        pipeline = calkit.dvc.read_pipeline(wdir=wdir)
    env_paths = {
        posixpath.normpath(env["path"])
        for env in ck_info.get("environments", {}).values()
        if isinstance(env, dict) and env.get("path")
    }
    env_prefixes = {
        posixpath.normpath(env["prefix"])
        for env in ck_info.get("environments", {}).values()
        if isinstance(env, dict) and env.get("prefix")
    }
    # One string to search rather than a set of paths, since a command
    # names its script somewhere inside it and a dependency may be written
    # with a leading ./
    strings = _strings_in(pipeline.get("stages", {})) + _strings_in(
        ck_info.get("pipeline", {})
    )
    referenced = "\n".join(strings)
    # A folder a stage reads or writes covers what's in it, e.g., a package's
    # modules under an input 'src', or generated data under an output, but
    # not one that's only named, e.g., by an environment
    referenced_dirs = tuple(
        posixpath.normpath(p) + "/"
        for p in get_stage_io_paths(pipeline, ck_info)
    )
    # Tracked paths are relative to the repo root, which may be above wdir
    # when checking a subproject, so make them relative to wdir
    root = os.path.abspath(repo.working_dir)
    wdir_abs = os.path.abspath(wdir)
    prefix = os.path.relpath(wdir_abs, root).replace(os.sep, "/")
    prefix = "" if prefix == "." else prefix + "/"
    scripts = []
    for path in calkit.git.ls_files(repo):
        if not path.startswith(prefix):
            continue
        path = path[len(prefix) :]
        if posixpath.splitext(path)[1].lower() not in SCRIPT_EXTENSIONS:
            continue
        parts = path.split("/")
        if any(p in _SCRIPT_DIRS_IGNORED for p in parts[:-1]):
            continue
        if path in env_paths or any(
            path == p or path.startswith(p + "/") for p in env_prefixes
        ):
            continue
        if path not in referenced and not path.startswith(referenced_dirs):
            scripts.append(path)
    return scripts


def _mask_match(match: re.Match) -> str:
    """Whitespace as long as what matched.

    Blanking rather than deleting, so every later match still reports the
    line and column it has in the real file.
    """
    return " " * len(match.group(0))


def _mask_exclusion_zones(tex_source: str) -> str:
    """Blank the places a number can appear without being a result."""
    masked = tex_source
    # Comments: % to end of line, but not an escaped \%
    masked = re.sub(r"(?<!\\)%.*$", _mask_match, masked, flags=re.MULTILINE)
    return _mask_latex_macros(masked)


def _mask_latex_macros(masked: str) -> str:
    """Blank LaTeX environments and macros whose contents aren't results,
    which Markdown's math can have too.
    """
    # Environments whose contents are never results
    for env in ["thebibliography"]:
        pattern = (
            r"\\begin\{"
            + re.escape(env)
            + r"\}.*?\\end\{"
            + re.escape(env)
            + r"\}"
        )
        masked = re.sub(pattern, _mask_match, masked, flags=re.DOTALL)
    # Macros whose arguments are references, layout, or links rather than
    # anything the project computed. Those starting with \ck are Calkit's
    # own, whose options carry widths, scales, and formats.
    macros_to_mask = [
        r"\\cite[a-zA-Z]*\*?\{[^}]*\}",
        r"\\bibitem\{[^}]*\}",
        r"\\href\{[^}]*\}\{[^}]*\}",
        r"\\url\{[^}]*\}",
        r"\\doi\{[^}]*\}",
        r"\\ref\{[^}]*\}",
        r"\\eqref\{[^}]*\}",
        r"\\pageref\{[^}]*\}",
        r"\\label\{[^}]*\}",
        r"\\input\{[^}]*\}",
        r"\\include\{[^}]*\}",
        r"\\includegraphics(?:\[[^\]]*\])?\{[^}]*\}",
        r"\\includesvg(?:\[[^\]]*\])?\{[^}]*\}",
        r"\\ckfigure\s*(?:\[[^\]]*\])?\s*\{[^}]*\}",
        r"\\ckvalue\s*(?:\[[^\]]*\])?\s*\{[^}]*\}\s*\{[^}]*\}",
        r"\\ckrefval\s*(?:\[[^\]]*\])?\s*\{[^}]*\}\s*\{[^}]*\}",
        r"\\cktable\s*\{[^}]*\}",
        r"\\ckinclude\s*\{[^}]*\}",
        r"\\usepackage(?:\[[^\]]*\])?\{[^}]*\}",
        r"\\documentclass(?:\[[^\]]*\])?\{[^}]*\}",
        r"\\setlength\{[^}]*\}\{[^}]*\}",
        r"\\vspace\*?\{[^}]*\}",
        r"\\hspace\*?\{[^}]*\}",
        r"\\geometry\{[^}]*\}",
        r"\\multicolumn\{[^}]*\}\{[^}]*\}\{[^}]*\}",
    ]
    for macro_pattern in macros_to_mask:
        masked = re.sub(macro_pattern, _mask_match, masked, flags=re.DOTALL)
    return masked


def _mask_markdown_zones(source: str) -> str:
    """Blank the places in Markdown, including Quarto's, where a number can
    appear without being a result.
    """
    masked = source
    # YAML front matter
    masked = re.sub(
        r"\A---\n.*?\n---[ \t]*$",
        _mask_match,
        masked,
        flags=re.DOTALL | re.MULTILINE,
    )
    # Code blocks, and inline code, which includes Quarto's inline
    # expressions, e.g., `{python} f"{r2:.2f}"`, whose numbers are computed
    masked = re.sub(
        r"^[ \t]*(`{3,}|~{3,}).*?^[ \t]*\1[^\n]*$",
        _mask_match,
        masked,
        flags=re.DOTALL | re.MULTILINE,
    )
    masked = re.sub(r"``[^\n]+?``|`[^`\n]+`", _mask_match, masked)
    # A Markdown stage writes each value between markers, so it's computed
    masked = re.sub(
        r"<!--\s*(ckvalue|ckrefval)\b.*?-->.*?<!--\s*/\1\s*-->",
        _mask_match,
        masked,
        flags=re.DOTALL,
    )
    masked = re.sub(r"<!--.*?-->", _mask_match, masked, flags=re.DOTALL)
    # Where links and images point, and bare URLs
    masked = re.sub(r"\]\([^)]*\)", _mask_match, masked)
    masked = re.sub(r"<[a-z]+://[^>]*>|https?://\S+", _mask_match, masked)
    # Citations and cross-references, e.g., [@liu2025, p. 3] and @fig-a1
    masked = re.sub(r"\[[^\]\n]*@[^\]\n]*\]", _mask_match, masked)
    masked = re.sub(r"(?<![\w.])@[\w:.-]*\w", _mask_match, masked)
    # Shortcodes, attributes, e.g., {#fig-a width=50%}, and HTML tags
    masked = re.sub(r"\{\{<.*?>\}\}", _mask_match, masked, flags=re.DOTALL)
    masked = re.sub(
        r"\{[#.][^}\n]*\}|\{[^}\n=]*=[^}\n]*\}", _mask_match, masked
    )
    masked = re.sub(r"</?[a-zA-Z][^>\n]*>", _mask_match, masked)
    return _mask_latex_macros(masked)


#: A value the project computes has to be this distinctive before its
#: appearance in prose means anything. "3" turns up in every paper; "0.42"
#: is one somebody copied.
MIN_SIGNIFICANT_DIGITS = 2
#: Small integers are counts, indices and quantities any sentence might
#: carry, so only larger ones are distinctive enough to mean something. A
#: bare "500" in prose is very likely the 500 the config names; a bare "8"
#: is not.
MIN_DISTINCTIVE_INTEGER = 100


def _is_distinctive(text: str) -> bool:
    """Whether seeing this number in prose says anything."""
    if re.fullmatch(r"-?\d+", text):
        return abs(int(text)) >= MIN_DISTINCTIVE_INTEGER
    if not re.fullmatch(r"-?\d*\.\d+(?:[eE][+-]?\d+)?", text):
        return False
    digits = re.sub(r"[^0-9]", "", text.split("e")[0].split("E")[0]).lstrip(
        "0"
    )
    return len(digits) >= MIN_SIGNIFICANT_DIGITS


def find_retyped_values(
    numbers: list[dict[str, Any]],
    project_values: dict[str, str] | None = None,
    json_to_latex_sources: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Values the project computes that a document typed out instead.

    This is the copy-paste that goes stale: a number the pipeline produces,
    typed into the prose, correct today and wrong the next time the stage
    runs. It is found by looking for the project's own values in the text,
    rather than by looking for numbers in general -- most numbers in a
    paper are not results, and a quantity quoted from a reference or chosen
    by the author has nothing to be traced to.

    Parameters
    ----------
    numbers : list[dict[str, Any]]
        The numbers typed into a document, as ``find_typed_numbers`` gives
        them.
    project_values : dict[str, str] | None
        Value as it is written in a results file, mapped to where it came
        from, e.g., ``{"0.42": "results/drag.json:DragCoefficient"}``.
    json_to_latex_sources : set[str] | None
        Those sources a document already reads through the commands a
        ``json-to-latex`` stage generates, which the fix references
        instead of ``\\ckvalue``.

    Returns
    -------
    list[dict[str, Any]]
        One finding per occurrence, each with keys:
        - value: the number as the document wrote it
        - source: the results file and key it duplicates
        - file: the filepath
        - line: 1-indexed line number
        - column: 1-indexed column number
        - context: the part of its line around it
        - reason: why it was flagged
        - suggestion: how to make it come from the pipeline
    """
    values = project_values or {}
    findings: list[dict[str, Any]] = []
    for number in numbers:
        # As a results file writes it, signed only if the value is
        signed = ("-" if number["negative"] else "") + number["text"]
        text = signed if signed in values else number["text"]
        source = values.get(text)
        if source is None or not _is_distinctive(text):
            continue
        if source in (json_to_latex_sources or set()):
            suggestion = (
                "Reference the generated command from the 'json-to-latex' "
                "stage over that file instead of typing the number, so the "
                "paper follows the analysis when it changes."
            )
        else:
            path, _, key = source.partition(":")
            suggestion = (
                f"Read it with \\ckvalue{{{path}}}{{{key}}}, from "
                "\\usepackage{calkit}, instead of typing the number, so the "
                "paper follows the analysis when it changes."
            )
        findings.append(
            {
                "value": text,
                "source": source,
                "file": number["file"],
                "line": number["line"],
                "column": number["column"] + (text != signed),
                "context": number["context"],
                "reason": f"the project computes this value in {source}",
                "suggestion": suggestion,
            }
        )
    return findings


#: What a result looks like when it is written out, most specific first,
#: so a value with uncertainty is read whole rather than as a bare decimal
_RESULT_LIKE_PATTERNS = [
    # Values with uncertainty, e.g., 0.42 \pm 0.03, or 0.42 ± 0.03
    r"(\b\d+(?:\.\d+)?\s*(?:\\pm|±)\s*\d+(?:\.\d+)?\b)",
    # Scientific notation, e.g., 1.2e-3 and 1.2\times10^{-3}
    r"(\b\d+(?:\.\d+)?"
    r"(?:[eE][+-]?\d+|\s*\\times\s*10\^\{?[+-]?\d+\}?)(?!\d))",
    # Percentages, e.g., 12.7\%, or 12.7% in Markdown
    r"(\b\d+(?:\.\d+)?\s*\\?%)",
    # Plain decimals, e.g., 0.42
    r"(\b\d+\.\d+\b)",
]
# A line saying its numbers aren't results, e.g., ones from a datasheet
_IGNORE_RE = re.compile(r"(?<!\\)%.*calkit:\s*ignore\b")
# The same in Markdown, and a citation there, which is a key after @, as
# opposed to a cross-reference, e.g., @fig-orbit; a number in a sentence
# that cites somebody is usually theirs, with nothing to trace it to
_MD_IGNORE_RE = re.compile(r"<!--.*calkit:\s*ignore\b")
_MD_CITE_RE = re.compile(
    r"(?<![\w.])@(?!(?:fig|tbl|sec|eq|lst|thm|lem|cor|prp|cnj|def|exm|exr|"
    r"sol|rem|alg)-)[A-Za-z_][\w:.-]*"
)
# A name and a number after it, e.g., Python 3.13, which is its version
_VERSION_RE = re.compile(r"(?:\b[A-Z][\w-]*|\bversion|\bv)\s*$")
#: Documents read as Markdown, a notebook's Markdown cells included
MARKDOWN_EXTENSIONS = (".md", ".qmd", ".rmd", ".ipynb")


#: How much of a line to show on either side of a number. A paragraph is
#: often one line, especially in Markdown.
CONTEXT_CHARS = 60


def _get_context(line: str, start: int, length: int) -> str:
    """The part of a line around a number, with ellipses where cut."""
    if len(line.strip()) <= 2 * CONTEXT_CHARS + length:
        return line.strip()
    begin = max(0, start - CONTEXT_CHARS)
    end = start + length + CONTEXT_CHARS
    text = line[begin:end].strip()
    return ("…" if begin > 0 else "") + text + ("…" if end < len(line) else "")


def find_unattributed_numbers(
    numbers: list[dict[str, Any]],
    project_values: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Result-like numbers in a LaTeX document with nothing recorded behind
    them.

    Weaker than :func:`find_retyped_values`, and offered as something to
    look over rather than something to fix: most numbers in a paper are
    not results. A quantity quoted from a reference, a threshold the
    author chose, a tolerance -- none of them have anything to be traced
    to, and writing them down as structured values would be a lot of work
    for no gain. What this is good for is the number that *is* a result
    and was never templated in.

    ``numbers`` are those typed into the document, as
    ``find_typed_numbers`` gives them, of which decimals, percentages,
    values with an uncertainty, and those in scientific notation look like
    results. ``project_values`` are values the project computes; anything
    matching one is left to :func:`find_retyped_values`, which has more to
    say about it.
    """
    known = set(project_values or {})
    findings: list[dict[str, Any]] = []
    for number in numbers:
        # An uncertainty is reported with its value
        if number.get("uncertainty") or number["follows_name"]:
            continue
        if number["integer"] and not (number["percent"] or number["pair"]):
            continue
        # A percentage or a value with its uncertainty is told apart from a
        # project value by more than its digits
        signed = ("-" if number["negative"] else "") + number["text"]
        if not (number["percent"] or number["pair"]) and (
            signed in known or number["text"] in known
        ):
            continue
        finding = {
            "value": number["pair"]
            or number["text"] + ("%" if number["percent"] else ""),
            "file": number["file"],
            "line": number["line"],
            "column": number["column"],
            "context": number["context"],
            "cited": number.get("cited", False),
        }
        if number.get("cited_keys"):
            finding["cited_keys"] = number["cited_keys"]
        findings.append(finding)
    return findings


def find_unattributed_markdown_numbers(
    source: str,
    filepath: str,
    project_values: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Result-like numbers in Markdown, e.g., Quarto's, with nothing
    recorded behind them, as :func:`find_unattributed_numbers` finds them
    in LaTeX.
    """
    known = set(project_values or {})
    masked_source = _mask_markdown_zones(source)
    lines = source.splitlines()
    findings: list[dict[str, Any]] = []
    matched: list[tuple[int, int]] = []
    for pattern in _RESULT_LIKE_PATTERNS:
        for match in re.finditer(pattern, masked_source):
            start, end = match.span(1)
            # An earlier, more specific pattern claims its span, so a later
            # one can't re-report part of the same literal
            if any(max(start, s) < min(end, e) for s, e in matched):
                continue
            matched.append((start, end))
            text = match.group(1).strip()
            if text.replace(" ", "") in {v.replace(" ", "") for v in known}:
                continue
            preceding = source[:start]
            if _VERSION_RE.search(preceding):
                continue
            line_idx = preceding.count("\n")
            line = lines[line_idx] if line_idx < len(lines) else ""
            if _MD_IGNORE_RE.search(line):
                continue
            column = len(preceding) - preceding.rfind("\n")
            findings.append(
                {
                    "value": text,
                    "file": filepath,
                    "line": line_idx + 1,
                    "column": column,
                    "context": _get_context(line, column - 1, end - start),
                    "cited": bool(_MD_CITE_RE.search(line)),
                }
            )
    findings.sort(key=lambda f: (f["line"], f["column"]))
    return findings


def _project_values(
    wdir: str, stages: dict, tex_paths: set[str]
) -> tuple[dict[str, str], set[str]]:
    """Every value the pipeline puts within a document's reach, and which
    of them a document reads through a ``json-to-latex`` stage's commands.

    A document reaches a results file two ways: with calkit.sty's
    ``\\ckvalue``, which can read any key in a file it reads from, found
    the way its LaTeX stage finds them, or through the commands a
    ``json-to-latex`` stage generates. Values are read from the results
    files rather than from any LaTeX written from them, since the results
    file is what the value actually is. Mapped back to where it came from,
    so a finding can name the key to reference.
    """
    import json

    from calkit.latex import component_path, read_ck_usage
    from calkit.notebooks import get_notebook_of_values_path
    from calkit.questions import read_evidence_file, resolve_key

    def add_numbers(node: Any, path: str, key: str = "") -> None:
        """Every number in a results file a key names, by that key, but
        not those in lists, e.g., a residual history or a table of runs,
        whose entries turn up in prose by chance.
        """
        if isinstance(node, bool):
            return
        if isinstance(node, (int, float)) and key:
            values.setdefault(str(node), f"{path}:{key}")
        elif isinstance(node, dict):
            for name, child in node.items():
                if isinstance(name, str):
                    add_numbers(child, path, f"{key}.{name}" if key else name)

    values: dict[str, str] = {}
    via_json_to_latex: set[str] = set()
    # What documents read with \ckvalue, which comes first, since that's
    # the way to read a value both reach
    read: set[str] = set()
    for tex_path in sorted(tex_paths):
        _, components = read_ck_usage(tex_path)
        for c in components:
            # A value quoted from a reference isn't one the pipeline computes
            if c.kind != "value" or c.ref is not None:
                continue
            rel, _ = component_path(
                c, lambda p: os.path.isfile(os.path.join(wdir, p))
            )
            if rel is None or rel in read:
                continue
            read.add(rel)
            try:
                data = read_evidence_file(os.path.join(wdir, rel))
            except Exception:
                continue
            # A value saved from a notebook's cells is cited by the notebook
            add_numbers(data, get_notebook_of_values_path(rel) or rel)
    for stage in stages.values():
        cmd = stage.get("cmd", "") or stage.get("do", {}).get("cmd", "")
        if "calkit latex from-json" not in cmd:
            continue
        # Whether a document inputs what the stage writes, so it already
        # uses the commands
        used = any(
            os.path.abspath(os.path.join(wdir, out)) in tex_paths
            for out in _get_stage_paths(stage, "outs")
        )
        for dep in _get_stage_paths(stage, "deps"):
            if not dep.endswith(".json"):
                continue
            try:
                with open(os.path.join(wdir, dep)) as f:
                    data = json.load(f)
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            # What the document can reach is what the stage exposes. Named
            # keys are exactly that list, and they may be nested, so a
            # value the stage went out of its way to expose counts while
            # everything around it does not: the fix for one of those is
            # to name it, not to reference a command that was never
            # generated. Without any names every top-level key is exposed.
            named = _named_keys(cmd)
            exposed: dict[str, Any] = {}
            if named:
                for key in named:
                    try:
                        exposed[key] = resolve_key(data, key)
                    except (KeyError, ValueError, IndexError, TypeError):
                        continue
            else:
                exposed = data
            for key, value in exposed.items():
                if not isinstance(value, (int, float)) or isinstance(
                    value, bool
                ):
                    continue
                if str(value) not in values and used:
                    via_json_to_latex.add(f"{dep}:{key}")
                values.setdefault(str(value), f"{dep}:{key}")
    return values, via_json_to_latex


def _get_stage_paths(stage: dict, field: str) -> list[str]:
    """A compiled stage's deps or outs, relative to the project."""
    base = stage.get("wdir") or ""
    return [
        posixpath.normpath(
            posixpath.join(
                base, str(item if isinstance(item, str) else next(iter(item)))
            )
        )
        for item in stage.get(field, []) or []
    ]


def _named_keys(cmd: str) -> list[str]:
    """The keys a ``json-to-latex`` stage names with ``--key``."""
    import shlex

    try:
        parts = shlex.split(cmd)
    except ValueError:
        return []
    return [
        parts[i + 1]
        for i, part in enumerate(parts)
        if part == "--key" and i + 1 < len(parts)
    ]


def _generated_paths(wdir: str, stages: dict) -> set[str]:
    """What the pipeline writes, which holds no manuscripts, e.g., a table
    or a folder of them, and the LaTeX Calkit writes for calkit.sty, which a
    LaTeX stage depends on.
    """
    from calkit.latex import COMPONENTS_DIR

    paths: set[str] = set()
    for stage in stages.values():
        ours = [
            dep
            for dep in _get_stage_paths(stage, "deps")
            if COMPONENTS_DIR in dep.split("/") and dep.endswith(".tex")
        ]
        for path in _get_stage_paths(stage, "outs") + ours:
            paths.add(os.path.abspath(os.path.join(wdir, path)))
    return paths


def _tex_sources(wdir: str, ck_info: dict, stages: dict) -> set[str]:
    """Every LaTeX file a manuscript is made of, following its inputs."""
    targets: set[str] = set()
    for pub in ck_info.get("publications", []) or []:
        path = pub.get("path", "") if isinstance(pub, dict) else ""
        if str(path).endswith(".tex"):
            targets.add(str(path))
    for stage in stages.values():
        cmd = stage.get("cmd", "") or stage.get("do", {}).get("cmd", "")
        if "calkit latex build" not in cmd:
            continue
        for dep in _get_stage_paths(stage, "deps"):
            if dep.endswith(".tex"):
                targets.add(dep)
    found: set[str] = set()

    def walk(rel: str) -> None:
        full = os.path.abspath(os.path.join(wdir, rel))
        if full in found or not os.path.isfile(full):
            return
        found.add(full)
        try:
            with open(full, encoding="utf-8", errors="replace") as f:
                content = f.read()
        except OSError:
            return
        for match in re.finditer(r"\\(?:input|include)\{([^}]+)\}", content):
            child = match.group(1)
            if not child.endswith(".tex"):
                child += ".tex"
            walk(
                os.path.relpath(
                    os.path.join(os.path.dirname(full), child), wdir
                )
            )

    for target in targets:
        walk(target)
    return found


def _markdown_sources(wdir: str, ck_info: dict) -> set[str]:
    """Documents written in Markdown, including Quarto's, and notebooks,
    that are publications or that a Quarto or Markdown stage renders.

    Notebooks a stage only executes are left out, since their prose is
    more like comments on the analysis than a document's.
    """
    targets: set[str] = set()
    for pub in ck_info.get("publications", []) or []:
        path = pub.get("path", "") if isinstance(pub, dict) else ""
        targets.add(str(path))
    stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    for stage in stages.values():
        if not isinstance(stage, dict):
            continue
        if stage.get("kind") in ("quarto", "markdown") and stage.get(
            "target_path"
        ):
            targets.add(
                os.path.join(stage.get("wdir") or "", stage["target_path"])
            )
    return {
        os.path.abspath(os.path.join(wdir, target))
        for target in targets
        if target.lower().endswith(MARKDOWN_EXTENSIONS)
        and os.path.isfile(os.path.join(wdir, target))
    }


def _markdown_parts(path: str) -> list[tuple[str, int | None]]:
    """A document's Markdown, as one part, or a notebook's, as one part per
    Markdown cell with its index.
    """
    with open(path, encoding="utf-8", errors="replace") as f:
        content = f.read()
    if not path.lower().endswith(".ipynb"):
        return [(content, None)]
    try:
        cells = json.loads(content).get("cells", [])
    except (ValueError, AttributeError):
        return []
    parts: list[tuple[str, int | None]] = []
    for n, cell in enumerate(cells):
        if not isinstance(cell, dict) or cell.get("cell_type") != "markdown":
            continue
        source = cell.get("source", "")
        parts.append(
            ("".join(source) if isinstance(source, list) else source, n)
        )
    return parts


def find_literals_in_project(
    wdir: str, ck_info: dict, stages: dict
) -> dict[str, list[dict]]:
    """Numbers in a project's documents, in two kinds.

    ``retyped`` are values the pipeline produces that a document typed out
    instead, which is the copy-paste that goes stale. ``unattributed`` are
    result-like numbers with nothing recorded behind them, which is a
    weaker signal offered as something to look over.

    LaTeX documents are read with :func:`find_document_numbers`, as
    :func:`check_document_values` reads them, so both agree on where a
    typed number is.
    """

    def is_generated(rel: str) -> bool:
        path = os.path.abspath(os.path.join(wdir, rel))
        return any(
            path == g or path.startswith(g.rstrip(os.sep) + os.sep)
            for g in generated
        )

    sources = _tex_sources(wdir, ck_info, stages)
    generated = _generated_paths(wdir, stages)
    values, via_json_to_latex = _project_values(wdir, stages, sources)
    numbers: list[dict[str, Any]] = []
    read: set[str] = set()
    for document in get_latex_documents(wdir, ck_info, stages):
        found, document_sources, _ = find_document_numbers(
            document, wdir, ck_info
        )
        numbers += [n for n in found if n["file"] not in read]
        read.update(document_sources)
    # What a LaTeX stage reads that its document doesn't input by name
    for path in sorted(sources):
        rel = os.path.relpath(path, wdir).replace(os.sep, "/")
        if rel in read:
            continue
        try:
            with open(
                path, encoding="utf-8", errors="replace", newline=""
            ) as f:
                content = f.read()
        except OSError:
            continue
        numbers += _with_cited_keys(
            find_typed_numbers(content, rel, main=False), content, False
        )
    numbers = [n for n in numbers if not is_generated(n["file"])]
    numbers.sort(key=lambda n: (n["file"], n["line"], n["column"]))
    out: dict[str, list[dict]] = {
        "retyped": find_retyped_values(numbers, values, via_json_to_latex),
        "unattributed": find_unattributed_numbers(numbers, values),
    }
    for path in sorted(_markdown_sources(wdir, ck_info)):
        rel = os.path.relpath(path, wdir).replace(os.sep, "/")
        try:
            parts = _markdown_parts(path)
        except OSError:
            continue
        for content, cell in parts:
            for finding in _with_cited_keys(
                find_unattributed_markdown_numbers(content, rel, values),
                content,
                True,
            ):
                if cell is not None:
                    finding["cell"] = cell
                out["unattributed"].append(finding)
    return out


# Words ending in a period that don't end a sentence, lowercased
_ABBREVIATIONS = {
    "al",
    "approx",
    "cf",
    "ch",
    "e.g",
    "ed",
    "eds",
    "eq",
    "eqs",
    "etc",
    "fig",
    "figs",
    "i.e",
    "no",
    "nos",
    "p",
    "pp",
    "ref",
    "refs",
    "resp",
    "sec",
    "secs",
    "tab",
    "vol",
    "vs",
}
# Where a sentence may end: a full stop, question, or exclamation mark,
# then space and something that starts a sentence
_SENTENCE_END_RE = re.compile(r"[.!?]['\")\]]*(?=\s+[^\sa-z])")


def get_sentence(text: str, offset: int) -> str:
    """The sentence of some text that an offset is in, across lines.

    An abbreviation, e.g., "et al." or "Fig.", or an initial, e.g., "A."
    in "A. Liu", doesn't end one.
    """
    ends = []
    for m in _SENTENCE_END_RE.finditer(text):
        word = re.search(r"([\w.]+)\.?['\")\]]*$", text[: m.end()])
        token = word.group(1).rstrip(".").lower() if word else ""
        if token in _ABBREVIATIONS or re.fullmatch(r"[a-z]", token):
            continue
        ends.append(m.end())
    start = max([e for e in ends if e <= offset], default=0)
    end = min([e for e in ends if e > offset], default=len(text))
    return text[start:end]


def _with_cited_keys(
    findings: list[dict], content: str, markdown: bool
) -> list[dict]:
    """Findings, each marked as cited when its sentence cites a reference,
    with the keys it cites, so the number can be looked for in them.

    A sentence is read across the lines of its paragraph, since one in a
    hard-wrapped document often cites on another line than its number.
    """
    from calkit.references.values import get_line_cited_keys

    lines = content.splitlines()
    for finding in findings:
        index = finding["line"] - 1
        if not 0 <= index < len(lines):
            continue
        first = index
        while first > 0 and lines[first - 1].strip():
            first -= 1
        last = index
        while last + 1 < len(lines) and lines[last + 1].strip():
            last += 1
        paragraph = "\n".join(lines[first : last + 1])
        offset = sum(len(line) + 1 for line in lines[first:index])
        offset += max(finding.get("column", 1) - 1, 0)
        keys = get_line_cited_keys(get_sentence(paragraph, offset), markdown)
        finding["cited"] = bool(keys)
        if keys:
            finding["cited_keys"] = keys
        else:
            finding.pop("cited_keys", None)
    return findings


def get_document_paths(wdir: str, ck_info: dict, stages: dict) -> list[str]:
    """The project-relative documents the checks read: LaTeX documents,
    not the files they input, and Markdown, Quarto, and notebook ones.
    """
    documents = []
    for path in sorted(_tex_sources(wdir, ck_info, stages)):
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                if "\\documentclass" not in f.read():
                    continue
        except OSError:
            continue
        documents.append(path)
    documents += sorted(_markdown_sources(wdir, ck_info))
    return [
        os.path.relpath(path, wdir).replace(os.sep, "/") for path in documents
    ]


def check_reproducibility(
    wdir: str = ".",
    log_func: Callable | None = None,
    offline: bool = False,
    zotero_desktop: bool = True,
) -> ReproCheck:
    """Check the reproducibility of a project.

    Values quoted from references are checked against the references' PDFs,
    and typed numbers in sentences citing a reference are looked for in
    them. Without ``offline``, open-access PDFs are downloaded into
    ``.calkit/local`` for that, but never stored in the project. With
    ``zotero_desktop``, Zotero desktop on this machine is asked for them
    too, which a server shouldn't do.
    """
    from git.exc import InvalidGitRepositoryError

    from calkit.detect import (
        detect_jupyter_notebook_io,
        detect_python_script_io,
    )

    res: dict = dict()
    if log_func is None:
        log_func = print
    try:
        calkit.git.get_repo(wdir)
        res["is_git_repo"] = True
    except InvalidGitRepositoryError:
        res["is_git_repo"] = False
    res["is_dvc_repo"] = os.path.isfile(os.path.join(wdir, ".dvc", "config"))
    res["has_pipeline"] = os.path.isfile(os.path.join(wdir, "dvc.yaml"))
    res["has_calkit_info"] = os.path.isfile(os.path.join(wdir, "calkit.yaml"))
    res["has_dev_container"] = os.path.isfile(
        os.path.join(wdir, ".devcontainer", "devcontainer.json")
    )
    # Check README for at least minimal instructions
    readme_path = os.path.join(wdir, "README.md")
    if os.path.isfile(readme_path):
        res["has_readme"] = True
        with open(readme_path, encoding="utf-8") as f:
            readme_txt = f.read().lower()
        res["instructions_in_readme"] = (
            ("getting started" in readme_txt)
            or ("instructions" in readme_txt)
            or ("how to run" in readme_txt)
            or ("how to reproduce" in readme_txt)
            or ("calkit" in readme_txt)
        )
    else:
        res["has_readme"] = False
        res["instructions_in_readme"] = False
    ck_info = calkit.load_calkit_info(wdir=wdir)
    pipeline = calkit.dvc.read_pipeline(wdir=wdir)
    # Check for artifacts with no provenance recorded
    for artifact_type in PROVENANCE_ARTIFACT_TYPES:
        artifacts = ck_info.get(artifact_type, [])
        res[f"n_{artifact_type}"] = len(artifacts)
        res[f"n_{artifact_type}_no_import_or_stage"] = len(
            [a for a in artifacts if not has_provenance(a, ck_info)]
        )
    res["misc_needing_provenance"] = [
        a["path"]
        for a in ck_info.get("misc", [])
        if a.get("path")
        and not has_provenance(a, ck_info)
        and posixpath.splitext(a["path"])[1].lower()
        in MISC_EXTENSIONS_NEEDING_PROVENANCE
    ]
    # Followed back from what a reader sees, declared or shown by a LaTeX
    # document the pipeline builds
    shown = [
        a["path"]
        for kind in ("figures", "tables", "results")
        for a in ck_info.get(kind, [])
        if isinstance(a, dict) and a.get("path")
    ]
    for stage in (
        (ck_info.get("pipeline", {}) or {}).get("stages", {}).values()
    ):
        if not isinstance(stage, dict) or stage.get("kind") != "latex":
            continue
        target = stage.get("target_path")
        if not target:
            continue
        # Relative to the stage's working directory, like its other paths
        target = posixpath.normpath(
            posixpath.join(stage.get("wdir") or "", target)
        )
        if os.path.isfile(os.path.join(wdir, target)):
            shown += calkit.latex.find_shown(target, wdir=wdir)
    gaps = find_project_provenance_gaps(
        list(dict.fromkeys(shown)), wdir=wdir, ck_info=ck_info
    )
    res["provenance_gaps"] = [str(gap) for gap in gaps if not gap.unchecked]
    res["unchecked_imports"] = [str(gap) for gap in gaps if gap.unchecked]
    res["scripts_not_in_pipeline"] = find_scripts_not_in_pipeline(
        wdir=wdir, ck_info=ck_info, pipeline=pipeline
    )
    # Read or written by the pipeline's Python scripts and notebooks, which
    # are the languages detection reports these for
    outside = []
    for stage in (
        (ck_info.get("pipeline", {}) or {}).get("stages", {}).values()
    ):
        if not isinstance(stage, dict):
            continue
        # Its paths are relative to its working directory
        stage_wdir = stage.get("wdir") or ""
        if stage.get("kind") == "python-script" and stage.get("script_path"):
            script = posixpath.join(stage_wdir, stage["script_path"])
            io = detect_python_script_io(
                script, wdir=stage_wdir or None, project_dir=wdir
            )
        elif stage.get("kind") == "jupyter-notebook" and stage.get(
            "notebook_path"
        ):
            script = posixpath.join(stage_wdir, stage["notebook_path"])
            io = detect_jupyter_notebook_io(
                script, wdir=stage_wdir or None, project_dir=wdir
            )
        else:
            continue
        outside += [
            f"{script} reads {p}" for p in io.get("external_inputs", [])
        ]
        outside += [
            f"{script} writes {p}" for p in io.get("external_outputs", [])
        ]
    res["paths_outside_project"] = list(dict.fromkeys(outside))
    res["eol_unpinned"] = (
        [f.path for f in calkit.check_pipeline_eol(wdir=wdir) if f.at_risk]
        if res["is_git_repo"]
        else []
    )
    res["n_environments"] = len(ck_info.get("environments", {}))
    # Check for stages not run with environments
    stages = pipeline.get("stages", {})
    res["n_stages"] = len(stages)
    stages_no_env = []
    stages_with_env = []
    for stage_name, stage in stages.items():
        if "foreach" in stage:
            cmd = stage.get("do", {}).get("cmd", "")
        else:
            cmd = stage.get("cmd", "")
        if (
            "calkit" not in cmd
            and "conda run" not in cmd
            and "mamba run" not in cmd
            and "docker run" not in cmd
            and "renv::restore()" not in cmd
        ):
            stages_no_env.append(stage_name)
        else:
            stages_with_env.append(stage_name)
    res["stages_without_env"] = stages_no_env
    res["stages_with_env"] = stages_with_env
    # DVC remotes
    dvc_remotes = calkit.dvc.get_remotes(wdir=wdir)
    res["n_dvc_remotes"] = len(dvc_remotes)
    literals = find_literals_in_project(
        wdir=wdir, ck_info=ck_info, stages=stages
    )
    res["retyped_values"] = literals["retyped"]
    res["unattributed_numbers"] = literals["unattributed"]
    res["typed_document_values"] = [
        number.model_dump(mode="json")
        for document in get_latex_documents(wdir, ck_info, stages)
        for number in check_document_values(
            document, wdir=wdir, ck_info=ck_info
        ).numbers
    ]
    # Values quoted from references, and numbers in sentences citing one
    from calkit.references import values as refvalues

    res["n_refvals"] = len(refvalues.iter_declared_values(ck_info))
    cited = [f for f in literals["unattributed"] if f.get("cited_keys")]
    if res["n_refvals"] or cited or ck_info.get("references"):
        from calkit.references import Lookup

        lookup = Lookup(wdir=wdir, offline=offline)
        # Shared, so each reference's PDF is found and read once
        finder = refvalues.PdfFinder(
            ck_info,
            wdir=wdir,
            download=not offline,
            lookup=lookup,
            zotero_desktop=zotero_desktop,
        )
        checked = refvalues.check_project(
            ck_info,
            get_document_paths(wdir, ck_info, stages),
            wdir=wdir,
            finder=finder,
        )
        res["refval_problems"] = checked["problems"]
        res["refvals_unchecked"] = checked["unchecked"]
        if cited:
            refvalues.search_cited(cited, ck_info, wdir=wdir, finder=finder)
        try:
            lookup.save()
        except OSError:
            pass
    return ReproCheck.model_validate(res)


class PipelineValue(BaseModel):
    """A number the pipeline writes where ``\\ckvalue`` can read it."""

    # As \ckvalue names it, e.g., a notebook for a value saved from its cells
    path: str
    key: str
    value: float
    # Whether the document already reads it with \ckvalue
    read: bool = False


class PrintedValue(BaseModel):
    """A number a notebook's cell printed but doesn't save, which a stage
    could save for ``\\ckvalue`` to read.
    """

    notebook: str
    stage: str
    cell_id: str
    cell_index: int
    value: float
    # Which it could be, likeliest first
    variables: list[str]


class TypedNumber(BaseModel):
    """A number typed into a document, and the pipeline values that could
    be what it shows.
    """

    file: str
    line: int
    column: int
    text: str
    # 'matches' when a pipeline value rounds to it, 'mismatch' when one
    # nearly does, which is likely a typo or a stale copy, and 'no-source'
    # when none comes close
    status: str
    context: str
    percent: bool = False
    suffix: str = ""
    constraint: str | None = None
    value: float = Field(default=0.0, exclude=True)
    # The value and uncertainty it's part of, e.g., '0.56 ± 0.05'
    pair: str | None = None
    # Whether its sentence cites a reference, so it's likely quoted
    cited: bool = False
    # Best first: values the document already reads, then the closest
    candidates: list[PipelineValue] = Field(default_factory=list)
    # The best candidate shown at the number's precision
    shown: str | None = None
    # The \ckvalue that would show each candidate, and the best one's
    suggestions: list[str] = Field(default_factory=list)
    suggestion: str | None = None
    # Where notebooks printed it, if no saved value matches
    printed: list[PrintedValue] = Field(default_factory=list)
    # The format that shows a value as it's typed
    format: str = Field(default="", exclude=True)
    # Where it is in its file, sign included, and the step of its last
    # digit, for replacing it
    start: int = Field(default=0, exclude=True)
    end: int = Field(default=0, exclude=True)
    # Where it ends with any letters or percent sign after it
    full_end: int = Field(default=0, exclude=True)
    unit: float = Field(default=1.0, exclude=True)
    uncertainty: bool = Field(default=False, exclude=True)


class DocumentValuesCheck(BaseModel):
    """Whether each value in a LaTeX document has a defined origin.

    One read with ``\\ckvalue`` or ``\\ckrefval`` does. The rest are typed,
    each with the pipeline values that could be what it shows.
    """

    document: str
    # The document and the files it inputs
    sources: list[str]
    n_values: int
    # How many times the document reads a value from its origin
    n_read: int = 0
    # Results files the pipeline writes that aren't there yet, whose
    # values couldn't be matched
    unbuilt: list[str] = Field(default_factory=list)
    numbers: list[TypedNumber] = Field(default_factory=list)


# A number as typed: grouped by commas or not, with an exponent or not.
# Not part of a word on its left, e.g., NO2, a version, or a key.
_NUMBER_RE = re.compile(
    r"(?<![\w.\\@])"
    r"(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+)"
    r"(?P<exp>[eE][+-]?\d+|\s*\^\s*\{[+-]?\d+\})?"
    r"(?![\d]|\.\d|,\d{3}|(?:pt|in|cm|mm|em|ex)\b)"
)
_CONSTRAINT_RE = re.compile(
    r"(?P<operator><=|>=|<|>|≤|≥|"
    r"\b(?:under|below|less than|at most|no more than|up to|"
    r"greater than|above|more than|at least|over)\b)\s*$",
    re.IGNORECASE,
)
_MATH_DELIMITER_RE = re.compile(
    r"(?<!\\)\${1,2}|\\[\(\[]|\\[\)\]]|"
    r"\\(?:begin|end)\{(?:math|displaymath|equation|align|gather)\*?\}"
)
# Between a value and its uncertainty, e.g., '0.56 $\pm$ 0.05'
_PM_RE = re.compile(r"(?:\s|~|\$)*(?:\\pm|\\mp|±)(?:\s|~|\$|\{\})*")
_PERCENT_RE = re.compile(r"(?:\s|~|\$|\\,)*\\(?:%|percent\b)")
_UNIT_SUFFIXES = {
    "a",
    "d",
    "g",
    "h",
    "hz",
    "j",
    "kg",
    "kj",
    "km",
    "kw",
    "kpa",
    "ma",
    "min",
    "mpa",
    "ms",
    "mw",
    "m",
    "mm",
    "pa",
    "s",
    "tw",
    "v",
    "w",
    "x",
    "yr",
    "yrs",
}
# A length, e.g., 0.5\linewidth, which is layout
_LENGTH_RE = re.compile(
    r"\\[a-z]*(?:width|height|skip|sep|length|size)\b|\\(?:em|ex)\b"
)
# What a number names rather than measures, e.g., Fig. 2 or refs. 2, 4, and 5
_LABEL_WORD_RE = re.compile(
    r"\b(?:figs?|figures?|tabs?|tables?|secs?|sections?|eqs?|equations?|"
    r"refs?|references?|chapters?|ch|appendix|appendices|pages?|pp?|nos?|"
    r"lines?|steps?|versions?|v|stages?|items?)\.?(?:\s|~|\\,)*"
    r"(?:\(?[A-Z]?\d+[a-z]?\)?(?:\s|~|,|and|&|-{1,3}|–)+)*$",
    re.IGNORECASE,
)
_MONTH_RE = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|"
    r"July?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|"
    r"Dec(?:ember)?)\.?"
)
_DAY_BEFORE_RE = re.compile(r"(?:\s|~)*" + _MONTH_RE + r"\b")
_DAY_AFTER_RE = re.compile(r"\b" + _MONTH_RE + r"(?:\s|~)*$")
# A number has to be shown at least this precisely, relative to its size,
# to be matched to a pipeline value: '19' is, at 2.6%, but '3' is not, and
# would match too much
MAX_MATCH_TOLERANCE = 0.05
# How far off, relative to its size, a number can be from a pipeline value
# that rounds to one step away to be reported as a likely mistake, and how
# precisely one has to be shown to be matched by rounding its zeros, or
# replaced by fix_document_values
MAX_MISMATCH_ERROR = 0.01


_TABLE_BEGIN_RE = re.compile(
    r"\\begin\s*\{(tabular\*?|tabularx|tabulary|longtable)\}"
)


def _mask_typed_number_zones(tex_source: str, main: bool) -> str:
    """Blank where a number in LaTeX isn't one a reader sees in the text,
    or is a value read with ``\\ckvalue``.

    A document's preamble is blanked, except its abstract, which some
    classes, e.g., PNAS's, put there.
    """
    masked = _mask_exclusion_zones(tex_source)
    # A table whose first line is marked to ignore is ignored whole, as the
    # browser extension does
    for begin_table in _TABLE_BEGIN_RE.finditer(masked):
        at = begin_table.start()
        line_end = tex_source.find("\n", at)
        first_line = tex_source[at : line_end if line_end >= 0 else None]
        end = masked.find(f"\\end{{{begin_table.group(1)}}}", at)
        if end >= 0 and _IGNORE_RE.search(first_line):
            blanked = re.sub(r"[^\r\n]", " ", masked[at:end])
            masked = masked[:at] + blanked + masked[end:]
    patterns = [
        # What's shown as code, drawn, or left out
        r"\\begin\{(verbatim\*?|Verbatim|lstlisting|minted|comment|"
        r"tikzpicture|axis)\}.*?\\end\{\1\}",
        r"\\iffalse\b.*?\\fi\b",
        # Citations and cross-references, with their options
        r"\\[a-zA-Z]*cite[a-zA-Z]*\*?\s*(?:\[[^\]]*\]\s*)*\{[^}]*\}",
        r"\\[a-zA-Z]*ref\*?\s*\{[^}]*\}",
        # A release's citation, whose name may follow a space
        r"\\ckrelease(?![A-Za-z@])\s*\*?\s*(?:\[[^\]]*\])?",
        # Layout and definitions
        r"\\(?:setcounter|addtocounter|setlength|addtolength|linespread|"
        r"fontsize|scalebox|resizebox|raisebox|rule|kern|hskip|vskip|"
        r"renewcommand|sisetup|"
        r"pdfmapline)\*?\s*(?:\{(?:[^{}]|\{[^{}]*\})*\}\s*)*",
        # A new command's name and arguments, but not its body, which may
        # be text
        r"\\(?:newcommand|providecommand)\*?\s*"
        r"(?:\{\s*\\[A-Za-z@]+\s*\}|\\[A-Za-z@]+)\s*(?:\[[^\]]*\]\s*)*",
        # A command's parameters, e.g., #1
        r"#+\d",
        r"\\def\b[^\n]*",
        r"\\def\s*\\?[A-Za-z@]+\s*(?:\{[^{}]*\})?",
        r"\\(?:addressline|orcid|postcode)\b\s*(?:\[[^\]]*\]\s*)?"
        r"\{(?:[^{}]|\{[^{}]*\})*\}",
        # An address, which has, e.g., a street number and a postcode
        r"\\(?:address|affiliation|affil|institute)\*?\s*"
        r"(?:\[[^\]]*\]\s*)*\{(?:[^{}]|\{[^{}]*\})*\}",
        # Which affiliations are whose, e.g., \affilnum{1,2}
        r"\\(?:affilnum|inst)\s*(?:\[[^\]]*\]\s*)?\{[\d,\s*]*\}",
        r"(?:\borcid\s*[:=]\s*|(?:\b\d{4}-){3})[^\s,\]}]*",
        r"\b(?:addressline|postcode|auid|bioid)\s*[:=]\s*[^\n,}\]]+",
        # The base of a power of ten, e.g., in 3.2 \times 10^{15}
        r"(?:\\times|\\cdot|×)\s*10(?=\s*\^)",
        # Superscripts and subscripts, e.g., km^2 or x_1
        r"(?:(?<!10)\^\s*(?:\{[^{}]*\}|\\?[A-Za-z]+|-?\d)|"
        r"_\s*(?:\{[^{}]*\}|\\?[A-Za-z]+|-?\d))",
    ]
    for pattern in patterns:
        masked = re.sub(pattern, _mask_match, masked, flags=re.DOTALL)
    # Options, e.g., \begin{figure}[t] or \includegraphics[width=0.5\textwidth]
    masked = re.sub(
        r"(\\[A-Za-z@]+\*?|\\begin\{[^}]*\})(\[[^\]]*\])",
        lambda m: m.group(1) + " " * len(m.group(2)),
        masked,
    )
    begin = re.search(r"\\begin\{document\}", masked)
    if main and begin is not None:
        preamble = masked[: begin.end()]
        kept = [
            m.span(1)
            for m in re.finditer(
                r"\\begin\{abstract\}(.*?)\\end\{abstract\}",
                preamble,
                flags=re.DOTALL,
            )
        ]
        blanked = re.sub(r"[^\n]", " ", preamble)
        for start, end in kept:
            blanked = blanked[:start] + preamble[start:end] + blanked[end:]
        masked = blanked + masked[begin.end() :]
    return masked


def find_typed_numbers(
    tex_source: str,
    filepath: str,
    main: bool = True,
    ignore_small_integers: bool = False,
    ignore_math_integers: bool = False,
) -> list[dict[str, Any]]:
    """Numbers typed into the text of a LaTeX file.

    Left out are where a number isn't something a reader sees as a
    quantity: comments, the preamble but for an abstract, citations,
    cross-references, labels, options and lengths, values read with
    ``\\ckvalue``, super- and subscripts, years, days of a month, numbers
    naming a figure, section, equation, reference, or the like, and
    integers under 10 when requested, unless part of a percentage,
    uncertainty, or threshold. So are lines with a
    ``% calkit: ignore`` comment.

    Parameters
    ----------
    tex_source : str
        The contents of the LaTeX file.
    filepath : str
        The path of the file, for reporting.
    main : bool
        Whether the file is the document itself, rather than one it
        inputs, so it has a preamble.
    ignore_small_integers : bool
        Whether to skip integers from 1 to 9.
    ignore_math_integers : bool
        Whether to skip integers inside math mode.

    Returns
    -------
    list[dict[str, Any]]
        One per number, in order, each with keys:
        - text: the number as typed, without its sign
        - value: what it is, signed
        - negative: whether it's typed with a minus sign
        - unit: the step of its last digit, e.g., 0.01 for 0.56
        - figures_unit: for an integer ending in zeros, e.g., 1,300, the
          step of its last nonzero digit, since it may be rounded to it
        - percent: whether it's a percentage
        - suffix: any letters directly after the number, e.g., ``s`` in
          ``200s``
        - constraint: an inequality or preposition, if one precedes it
        - follows_name: whether a name or 'version' precedes it, e.g.,
          Python 3.13
        - pair: the value and uncertainty it's part of, if any
        - uncertainty: whether it's the uncertainty in a pair
        - file, line, column: where it is, 1-indexed
        - start, end: its span in the file, its sign included
        - full_end: where it ends with its suffix or percent sign
        - context: the part of its line around it
    """
    masked = _mask_typed_number_zones(tex_source, main)
    lines = tex_source.splitlines()
    # Where math starts and ends, for whether a number is in it
    math_edges: list[int] = []
    math_states: list[bool] = []
    in_math = False
    for delimiter in _MATH_DELIMITER_RE.finditer(masked):
        token = delimiter.group()
        if token.startswith(("\\begin", "\\[", "\\(")):
            in_math = True
        elif token.startswith(("\\end", "\\]", "\\)")):
            in_math = False
        else:
            in_math = not in_math
        math_edges.append(delimiter.start())
        math_states.append(in_math)

    def is_in_math(offset: int) -> bool:
        i = bisect.bisect_right(math_edges, offset)
        return i > 0 and math_states[i - 1]

    found: list[dict[str, Any]] = []
    for match in _NUMBER_RE.finditer(masked):
        num, exp = match.group("num"), match.group("exp") or ""
        digits = num.replace(",", "")
        superscript = bool(exp and "^" in exp)
        exponent_match = re.search(r"[+-]?\d+", exp) if superscript else None
        exponent = (
            int(exponent_match.group())
            if exponent_match is not None
            else int(exp[1:])
            if exp
            else 0
        )
        decimals = len(digits.partition(".")[2])
        unit = 10.0 ** (exponent - decimals)
        figures_unit = unit
        if "." not in digits and not exp and digits != "0":
            n_zeros = len(digits) - len(digits.rstrip("0"))
            if len(digits) - n_zeros >= 2:
                figures_unit = 10.0**n_zeros
        start = match.start()
        before = masked[max(0, start - 2) : start]
        # Part of a name, e.g., GPT-4.1 or COVID-19, but not x-5 in math
        if re.fullmatch(r"[A-Za-z]-", before) and not is_in_math(start):
            continue
        negative = (
            before[-1:] in ("-", "−")
            and before[:1] != "-"
            and not (before[:1].isalnum() or before[:1] in ")}]")
        )
        preceding = masked[max(0, start - 32) : start]
        constraint_match = _CONSTRAINT_RE.search(preceding)
        constraint = (
            constraint_match.group("operator").lower()
            if constraint_match is not None
            else None
        )
        suffix_match = re.match(r"[A-Za-z]+", masked[match.end() :])
        suffix = suffix_match.group() if suffix_match else ""
        if suffix and suffix not in _UNIT_SUFFIXES:
            continue
        percent_match = _PERCENT_RE.match(masked, match.end())
        value = (
            10.0**exponent
            if superscript
            else float(digits + exp)
            if exp
            else float(digits)
        )
        found.append(
            {
                "text": num + exp.strip(),
                "value": (-1 if negative else 1) * value,
                "negative": negative,
                "unit": unit,
                "figures_unit": figures_unit,
                "integer": "." not in digits and not exp,
                "percent": percent_match is not None,
                "suffix": suffix_match.group() if suffix_match else "",
                "constraint": constraint,
                "superscript": superscript,
                "follows_name": bool(
                    _VERSION_RE.search(tex_source[max(0, start - 80) : start])
                ),
                "pair": None,
                "start": start - 1 if negative else start,
                "end": match.end(),
                "full_end": (
                    percent_match.end()
                    if percent_match is not None
                    else match.end() + len(suffix)
                ),
            }
        )
    # A value and its uncertainty are reported together
    for first, second in zip(found, found[1:]):
        between = masked[first["end"] : second["start"]]
        if _PM_RE.fullmatch(between):
            pair = f"{first['text']} ± {second['text']}"
            first["pair"] = second["pair"] = pair
            second["uncertainty"] = True
    numbers = []
    for number in found:
        start, end = number["start"], number["end"]
        preceding = tex_source[:start]
        line_idx = preceding.count("\n")
        line = lines[line_idx] if line_idx < len(lines) else ""
        if _IGNORE_RE.search(line):
            continue
        if number["integer"] and ignore_math_integers and is_in_math(start):
            continue
        text = number["text"].replace(",", "")
        exempt = number["percent"] or number["pair"] or number["constraint"]
        if number["integer"] and not exempt:
            if (
                number["value"] == 0
                or (abs(number["value"]) < 10 and ignore_small_integers)
                or text.startswith("0")
            ):
                continue
            # A year, or a day of a month
            if len(number["text"]) == 4 and 1800 <= int(text) <= 2100:
                continue
            if int(text) <= 31 and (
                _DAY_BEFORE_RE.match(masked, end)
                or _DAY_AFTER_RE.search(masked[max(0, start - 15) : start])
            ):
                continue
        if _LABEL_WORD_RE.search(masked[max(0, start - 40) : start]):
            continue
        if _LENGTH_RE.match(masked, end):
            continue
        column = len(preceding) - preceding.rfind("\n")
        number.update(
            {
                "file": filepath,
                "line": line_idx + 1,
                "column": column,
                "context": _get_context(line, column - 1, end - start),
            }
        )
        numbers.append(number)
    return numbers


def get_pipeline_values(
    wdir: str, ck_info: dict, document: str
) -> tuple[list[PipelineValue], list[str]]:
    """The numbers a document could read with ``\\ckvalue``: those in the
    JSON, YAML, and TOML files the pipeline writes, including the values
    notebook stages save from their cells, and in any other file the
    document already reads that way.

    Numbers in lists aren't included, e.g., a residual history, since their
    entries turn up in prose by chance, except in a list of objects, e.g.,
    one per case, or a list with one number, which ``\\ckvalue`` shows as
    that number.

    Parameters
    ----------
    wdir : str
        The project's working directory.
    ck_info : dict
        The project's calkit.yaml.
    document : str
        The LaTeX document, relative to ``wdir``.

    Returns
    -------
    tuple[list[PipelineValue], list[str]]
        The values, and the results files the pipeline writes that aren't
        there to read yet.
    """
    import glob
    import math

    import calkit.dvc
    from calkit.latex import component_path, read_ck_usage
    from calkit.notebooks import get_notebook_of_values_path
    from calkit.pipeline import stages_by_output
    from calkit.questions import read_evidence_file
    from calkit.results import EXTENSIONS

    def add(node: Any, path: str, key: str = "") -> None:
        # MATLAB and NumPy write a scalar as a one-element array
        if isinstance(node, list) and len(node) == 1:
            node = node[0]
        if isinstance(node, bool):
            return
        if isinstance(node, (int, float)) and key:
            if math.isfinite(node):
                values.append(PipelineValue(path=path, key=key, value=node))
        elif isinstance(node, dict):
            for name, child in node.items():
                add(child, path, f"{key}.{name}" if key else str(name))
        elif isinstance(node, list) and all(
            isinstance(item, dict) for item in node
        ):
            for i, child in enumerate(node):
                add(child, path, f"{key}.{i}" if key else str(i))

    outputs = list(stages_by_output(ck_info=ck_info, wdir=wdir))
    for stage in (
        (calkit.dvc.read_pipeline(wdir) or {}).get("stages", {}).values()
    ):
        if isinstance(stage, dict):
            outputs += _get_stage_paths(stage, "outs")
            outputs += _get_stage_paths(stage, "metrics")
    # Each file by where it is, mapped to how \ckvalue names it
    files: dict[str, str] = {}
    unbuilt = []
    for output in dict.fromkeys(outputs):
        if not output.lower().endswith(EXTENSIONS):
            continue
        if "{" in output:
            # What an iterated stage's runs wrote
            pattern = re.sub(r"\{[^}]*\}", "*", output)
            paths = sorted(
                os.path.relpath(p, wdir).replace(os.sep, "/")
                for p in glob.glob(os.path.join(wdir, pattern))
            )
        elif os.path.isfile(os.path.join(wdir, output)):
            paths = [output]
        else:
            unbuilt.append(output)
            continue
        for path in paths:
            files[path] = get_notebook_of_values_path(path) or path
    _, components = read_ck_usage(os.path.join(wdir, document))
    for c in components:
        if c.kind != "value" or c.ref is not None:
            continue
        rel, _ = component_path(
            c, lambda p: os.path.isfile(os.path.join(wdir, p))
        )
        if rel is not None:
            files.setdefault(rel, c.path)
    values: list[PipelineValue] = []
    for path, cited_as in files.items():
        try:
            data = read_evidence_file(os.path.join(wdir, path))
        except Exception:
            continue
        add(data, cited_as)
    return values, unbuilt


def get_latex_documents(
    wdir: str, ck_info: dict, stages: dict | None = None
) -> list[str]:
    """The LaTeX documents in a project, relative to ``wdir``: those its
    publications are built from, e.g., ``paper/main.tex`` for a publication
    at ``paper/main.pdf`` that a LaTeX stage builds from it, and those its
    other LaTeX stages build.

    With the compiled pipeline's ``stages``, those a stage builds with
    ``calkit latex build`` count too, for a pipeline written as DVC's.
    """
    from calkit.references.check import get_source_path

    documents = []
    for pub in ck_info.get("publications") or []:
        path = pub.get("path") if isinstance(pub, dict) else None
        if not isinstance(path, str):
            continue
        try:
            source = get_source_path(path, wdir=wdir)
        except FileNotFoundError:
            continue
        if source.lower().endswith(".tex") and os.path.isfile(
            os.path.join(wdir, source)
        ):
            documents.append(source)
    ck_stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    for stage in ck_stages.values():
        if not isinstance(stage, dict) or stage.get("kind") != "latex":
            continue
        target = posixpath.normpath(
            posixpath.join(
                stage.get("wdir") or "", str(stage.get("target_path") or "")
            )
        )
        if os.path.isfile(os.path.join(wdir, target)):
            documents.append(target)
    built = _tex_sources(wdir, ck_info, stages) if stages else set()
    for path in sorted(built):
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                if "\\documentclass" not in f.read():
                    continue
        except OSError:
            continue
        documents.append(os.path.relpath(path, wdir).replace(os.sep, "/"))
    return list(dict.fromkeys(documents))


def find_document_numbers(
    document: str,
    wdir: str,
    ck_info: dict,
    ignore_small_integers: bool = False,
    ignore_math_integers: bool = False,
) -> tuple[list[dict[str, Any]], list[str], int]:
    """The numbers typed into a LaTeX document and the files it inputs,
    includes, or imports, unless the pipeline writes them.

    Parameters
    ----------
    document : str
        The document, relative to ``wdir``, with forward slashes.
    wdir : str
        The project's working directory.
    ck_info : dict
        The project's calkit.yaml.
    ignore_small_integers : bool
        Whether to skip integers from 1 to 9.
    ignore_math_integers : bool
        Whether to skip integers inside math mode.

    Returns
    -------
    tuple[list[dict[str, Any]], list[str], int]
        The numbers, as ``find_typed_numbers`` gives them, each marked
        ``cited`` when its sentence cites a reference; the files read,
        the document first; and how many times they read a value with
        ``\\ckvalue`` or ``\\ckrefval``.
    """
    from calkit.latex import COMPONENTS_DIR
    from calkit.pipeline import stages_by_output

    # Files the pipeline writes, e.g., a table, are its values already
    generated = set(stages_by_output(ck_info=ck_info, wdir=wdir))
    # The document and what it inputs, relative to its folder, as TeX reads
    # them from there, except that \import and \subimport name a folder
    # their file, and what it inputs, is read from first
    doc_dir = posixpath.dirname(document)
    sources: list[str] = []
    n_read = 0
    pending = [(document, doc_dir)]
    while pending:
        path, folder = pending.pop(0)
        if path in sources or not os.path.isfile(os.path.join(wdir, path)):
            continue
        sources.append(path)
        with open(
            os.path.join(wdir, path), encoding="utf-8", errors="replace"
        ) as f:
            content = re.sub(r"(?<!\\)%.*$", "", f.read(), flags=re.M)
        n_read += len(re.findall(r"\\ck(?:value|refval)\b", content))
        children: list[tuple[str, list[str]]] = []
        for m in re.finditer(
            r"\\(?:input|include|subfile)\s*\{([^}]*)\}", content
        ):
            children.append((m.group(1), [folder, doc_dir]))
        for m in re.finditer(
            r"\\(sub)?(?:import|inputfrom|includefrom)\*?\s*"
            r"\{([^}]*)\}\s*\{([^}]*)\}",
            content,
        ):
            base = folder if m.group(1) else doc_dir
            children.append(
                (m.group(3), [posixpath.join(base, m.group(2).strip())])
            )
        for name, folders in children:
            name = name.strip()
            if not posixpath.splitext(name)[1]:
                name += ".tex"
            for child_folder in dict.fromkeys(folders):
                child = posixpath.normpath(posixpath.join(child_folder, name))
                if os.path.isfile(os.path.join(wdir, child)):
                    break
            else:
                continue
            if child in generated or COMPONENTS_DIR in child.split("/"):
                continue
            # What an imported file inputs is read from its folder too
            pending.append(
                (child, folder if len(folders) > 1 else child_folder)
            )
    numbers: list[dict[str, Any]] = []
    for path in sources:
        # Line endings as they are, so a number's span is where it is
        with open(
            os.path.join(wdir, path),
            encoding="utf-8",
            errors="replace",
            newline="",
        ) as f:
            content = f.read()
        found = find_typed_numbers(
            content,
            path,
            main=path == document,
            ignore_small_integers=ignore_small_integers,
            ignore_math_integers=ignore_math_integers,
        )
        numbers += _with_cited_keys(found, content, False)
    return numbers, sources, n_read


def check_document_values(
    document: str,
    wdir: str = ".",
    ck_info: dict | None = None,
    ignore_small_integers: bool = False,
    ignore_math_integers: bool = False,
) -> DocumentValuesCheck:
    """Check that each value in a LaTeX document has a defined origin.

    A value read with ``\\ckvalue`` or ``\\ckrefval`` does, and one on a
    line with a ``% calkit: ignore`` comment needn't. This finds the rest,
    i.e., those typed in, and matches each to the pipeline values that could
    be what it shows.

    A number matches a value that rounds to it at the precision it's shown
    with, e.g., 0.56 matches 0.5609, and 1,250 matches 1,246, since its
    last zero may be rounding. One that only rounds to a
    step away, e.g., 235 for 235.85, and is within 1% of it, is a likely
    mistake. A number shown too coarsely to say, e.g., 3, isn't matched,
    nor is a threshold, e.g., 'under 5', since a value near one says nothing
    about it.

    Parameters
    ----------
    document : str
        The document, relative to ``wdir``. The files it inputs, includes,
        or imports are read too, unless the pipeline writes them.
    wdir : str
        The project's working directory.
    ck_info : dict | None
        The project's calkit.yaml, read if not given.

    Returns
    -------
    DocumentValuesCheck
        The numbers, with what each matches.
    """
    import math

    from calkit.browser_link import get_printed_numbers
    from calkit.latex import read_ck_usage

    def get_format(number: dict, value: float, by_figures: bool) -> str:
        """The ``\\ckvalue`` format that shows a value as typed."""
        text = number["text"]
        group = "," if "," in text else ""
        if number.get("superscript"):
            return "round-mode=figures,round-precision=1"
        if by_figures:
            n_figures = len(text.replace(",", "").rstrip("0"))
            return f"round-mode=figures,round-precision={n_figures}"
        if "e" in text.lower():
            mantissa = text.lower().partition("e")[0]
            return f".{len(mantissa.partition('.')[2])}e"
        if "." in text:
            return f"{group}.{len(text.partition('.')[2])}f"
        return f"{group}d" if float(value).is_integer() else f"{group}.0f"

    def get_shown(number: dict, value: float) -> str:
        """A value rounded to the step a number is shown with, with its
        sign only if the number is typed with one.
        """
        if number.get("superscript"):
            return str(number["text"])
        decimals = max(0, -round(math.log10(number["unit"])))
        return f"{value if number['negative'] else abs(value):.{decimals}f}"

    def find_near(number: dict, tolerance: float) -> list[PipelineValue]:
        """Values within a tolerance of a number, closest first, which
        have its sign, if it's typed with one.
        """
        target = abs(number["value"])
        lo = bisect.bisect_left(magnitudes, target - tolerance)
        hi = bisect.bisect_right(magnitudes, target + tolerance)
        near = [
            v
            for v in ordered[lo:hi]
            if not (number["negative"] and v.value > 0)
        ]
        return sorted(
            near,
            key=lambda v: (
                not v.read,
                v.path not in read_paths,
                abs(abs(v.value) - target),
            ),
        )

    if ck_info is None:
        ck_info = calkit.load_calkit_info(wdir=wdir, read_only=True)
    document = posixpath.normpath(document.replace("\\", "/"))
    values, unbuilt = get_pipeline_values(wdir, ck_info, document)
    _, components = read_ck_usage(os.path.join(wdir, document))
    read = {(c.path, c.key) for c in components if c.kind == "value"}
    read_paths = {path for path, _ in read}
    for v in values:
        v.read = (v.path, v.key) in read
    printed = [
        PrintedValue(
            notebook=cell["notebook"],
            stage=cell["stage"],
            cell_id=cell["cell"],
            cell_index=cell["cell_index"],
            value=float(text),
            variables=cell["variables"],
        )
        for cell in get_printed_numbers(wdir)
        if cell["variables"]
        for text in cell["numbers"]
    ]
    ordered = sorted(values, key=lambda v: abs(v.value))
    magnitudes = [abs(v.value) for v in ordered]
    found, sources, n_read = find_document_numbers(
        document,
        wdir,
        ck_info,
        ignore_small_integers=ignore_small_integers,
        ignore_math_integers=ignore_math_integers,
    )
    numbers: list[TypedNumber] = []
    for number in found:
        target = abs(number["value"])
        status, shown = "no-source", None
        suggestions: list[str] = []
        candidates: list[PipelineValue] = []
        by_figures = False
        # An uncertainty is often shown to one or two figures, e.g., 0.05
        # or 220, which is too coarse to match on its own, but not
        # beside its value, from the same file
        partner = numbers[-1] if numbers else None
        if (
            number.get("uncertainty")
            and partner is not None
            and partner.status == "matches"
            and (partner.file, partner.pair)
            == (number["file"], number["pair"])
            and target > 0
        ):
            for unit in (number["unit"], number["figures_unit"]):
                candidates = [
                    v
                    for v in find_near(number, unit / 2 * (1 + 1e-9))
                    if v.path == partner.candidates[0].path
                ]
                if candidates:
                    status = "matches"
                    by_figures = unit != number["unit"]
                    break
        if target > 0 and not candidates and not number["constraint"]:
            if number["superscript"] or (number["integer"] and target < 10):
                candidates = find_near(number, max(target, 1) * 1e-12)
                if candidates:
                    status = "matches"
            tolerance = number["unit"] / 2 * (1 + 1e-9)
            if not candidates and tolerance / target <= MAX_MATCH_TOLERANCE:
                candidates = find_near(number, tolerance)
            # Zeros ending an integer may be rounding, which is more of
            # a guess, so it has to be shown more precisely
            figures_tolerance = number["figures_unit"] / 2 * (1 + 1e-9)
            if not candidates and (
                figures_tolerance / target <= MAX_MISMATCH_ERROR
                and figures_tolerance > tolerance
            ):
                candidates = find_near(number, figures_tolerance)
                by_figures = bool(candidates)
            if candidates:
                status = "matches"
            elif tolerance / target <= MAX_MATCH_TOLERANCE:
                candidates = [
                    v
                    for v in find_near(number, 3 * tolerance)
                    if abs(abs(v.value) - target) / target
                    <= MAX_MISMATCH_ERROR
                ]
                if candidates:
                    status = "mismatch"
        # Printed by a notebook, which is more of a guess, so it has to be
        # shown precisely
        shown_error = number["unit"] / 2 * (1 + 1e-9)
        in_notebooks = [
            v
            for v in printed
            if not candidates
            and not number["constraint"]
            and target > 0
            and shown_error / target <= MAX_MISMATCH_ERROR
            and abs(abs(v.value) - target) <= shown_error
            and not (number["negative"] and v.value > 0)
        ]
        if candidates:
            best = candidates[0]
            shown = (
                number["text"] if by_figures else get_shown(number, best.value)
            )
            suggestions = [
                f"\\ckvalue[{get_format(number, v.value, by_figures)}]"
                f"{{{v.path}}}{{{v.key}}}"
                for v in candidates
            ]
        numbers.append(
            TypedNumber(
                file=number["file"],
                line=number["line"],
                column=number["column"],
                text=("-" if number["negative"] else "") + number["text"],
                status=status,
                context=number["context"],
                percent=number["percent"],
                pair=number["pair"],
                cited=number.get("cited", False),
                suffix=number["suffix"],
                constraint=number["constraint"],
                value=number["value"],
                candidates=candidates,
                shown=shown,
                suggestions=suggestions,
                suggestion=suggestions[0] if suggestions else None,
                printed=in_notebooks,
                format=(
                    get_format(number, in_notebooks[0].value, False)
                    if in_notebooks
                    else ""
                ),
                start=number["start"],
                end=number["end"],
                full_end=number["full_end"],
                unit=number["unit"],
                uncertainty=number.get("uncertainty", False),
            )
        )
    return DocumentValuesCheck(
        document=document,
        sources=sources,
        n_values=len(values),
        n_read=n_read,
        unbuilt=unbuilt,
        numbers=numbers,
    )


def fix_document_values(
    check: DocumentValuesCheck, wdir: str = ".", interactive: bool = False
) -> tuple[list[str], list[str]]:
    """Give typed values an origin, i.e., replace them with ``\\ckvalue``,
    or mark them to ignore.

    Non-interactive fixing replaces only a number shown precisely enough
    that matching by chance is unlikely, i.e., to within 1%, e.g., 0.56 or
    868 but not 41. Interactive fixing goes through every typed number, for
    a person to choose any candidate, ignore it, or leave it unchanged. A
    number only a notebook printed can be read from it too, by adding the
    variable that holds it to what its stage saves, which the next run does.

    Parameters
    ----------
    check : DocumentValuesCheck
        A check of the document, as it is now.
    wdir : str
        The project's working directory.
    interactive : bool
        Whether to ask about each number.

    Returns
    -------
    tuple[list[str], list[str]]
        What was replaced and marked to ignore.
    """
    from calkit.latex import add_package_load
    from calkit.notebooks import add_cell_outputs

    replaced_numbers: list[TypedNumber] = []

    def is_clear(number: TypedNumber, previous: TypedNumber | None) -> bool:
        if number.status != "matches" or not number.suggestion:
            return False
        # A sign said in words, e.g., '248 lower', would get a minus
        if number.candidates[0].value < 0 and not number.text.startswith("-"):
            return False
        if not (
            len(number.candidates) == 1
            or (number.candidates[0].read and not number.candidates[1].read)
        ):
            return False
        if number.uncertainty:
            return (
                previous is not None
                and previous.pair == number.pair
                and any(previous is r for r in replaced_numbers)
            )
        target = abs(number.value)
        return target > 0 and number.unit / 2 / target <= MAX_MISMATCH_ERROR

    replaced: list[tuple[TypedNumber, str]] = []
    ignored: list[TypedNumber] = []
    if interactive:
        for i, number in enumerate(check.numbers, 1):
            print(
                f"\n({i}/{len(check.numbers)}) "
                f"{number.file}:{number.line}:{number.column}: "
                f"{number.context}"
            )
            percent = "%" if number.percent else ""
            print(f"Number: {number.text}{number.suffix}{percent}")
            if number.status == "mismatch":
                print("  Nearly matches, so check which is right:")
            for j, (candidate, suggestion) in enumerate(
                zip(number.candidates, number.suggestions), 1
            ):
                print(f"  {j}) {candidate.value:g} -> {suggestion}")
            n_saved = len(number.suggestions)
            for j, value in enumerate(number.printed, n_saved + 1):
                print(
                    f"  {j}) {value.value:g}, printed by {value.notebook} "
                    f"cell {value.cell_index + 1} -> save its variable, "
                    f"e.g., {value.variables[0]}"
                )
            print("  i) Ignore value  s) Leave unchanged  q) Stop asking")
            choice = input("Choice [s]: ").strip().lower()
            if choice in ("q", "quit"):
                break
            if choice.isdigit() and 1 <= int(choice) <= n_saved:
                replaced.append((number, number.suggestions[int(choice) - 1]))
            elif choice.isdigit() and n_saved < int(choice) <= n_saved + len(
                number.printed
            ):
                value = number.printed[int(choice) - n_saved - 1]
                name = input(
                    f"Variable holding it [{value.variables[0]}] "
                    f"(of {', '.join(value.variables)}): "
                ).strip()
                name = name or value.variables[0]
                try:
                    add_cell_outputs(
                        value.notebook,
                        [
                            {
                                "kind": "value",
                                "cell_id": value.cell_id,
                                "variable_name": name,
                            }
                        ],
                        stage=value.stage,
                        wdir=wdir,
                    )
                except ValueError as e:
                    print(f"Can't save it, so leaving it unchanged: {e}")
                    continue
                replaced.append(
                    (
                        number,
                        f"\\ckvalue[{number.format}]"
                        f"{{{value.notebook}}}{{{name}}}",
                    )
                )
            elif choice in ("i", "ignore"):
                ignored.append(number)
    else:
        for i, number in enumerate(check.numbers):
            if is_clear(number, check.numbers[i - 1] if i else None):
                replaced_numbers.append(number)
                replaced.append((number, str(number.suggestion)))
    done = {id(n) for n, _ in replaced}
    ignored_ids = {id(n) for n in ignored}
    for path in check.sources:
        in_file = [n for n in check.numbers if n.file == path]
        edits = [
            (n.start, n.end, suggestion)
            for n, suggestion in replaced
            if n.file == path
        ]
        if not edits and not any(id(n) in ignored_ids for n in in_file):
            continue
        full_path = os.path.join(wdir, path)
        with open(full_path, encoding="utf-8", newline="") as f:
            content = f.read()
        eol = "\r\n" if "\r\n" in content else "\n"
        # An ignore comment is for its whole line, so an ignored number gets
        # a line that has no other typed number. TeX skips a comment, the
        # line break after it, and spaces starting the next line, so
        # breaking a line this way changes nothing in the document.
        other_line = None
        for number in in_file:
            if id(number) in done:
                continue
            if id(number) not in ignored_ids:
                other_line = number.line
                continue
            if other_line == number.line:
                edits.append((number.start, number.start, "%" + eol))
            other_line = None
            rest = content[number.full_end :]
            spaces = rest[: len(rest) - len(rest.lstrip(" \t"))]
            at = number.full_end + len(spaces)
            following = rest[len(spaces) :]
            if not following or following.startswith(("\r", "\n")):
                # The line break it hides was a space
                comment = ("" if spaces else " ") + "% calkit: ignore"
            elif following.startswith("%"):
                comment = "% calkit: ignore "
            else:
                comment = "% calkit: ignore" + eol
            edits.append((at, at, comment))
        new = content
        for start, end, replacement in sorted(edits, reverse=True):
            new = new[:start] + replacement + new[end:]
        if new != content:
            with open(full_path, "w", encoding="utf-8", newline="") as f:
                f.write(new)
    if replaced:
        full_path = os.path.join(wdir, check.document)
        with open(full_path, encoding="utf-8", newline="") as f:
            content = f.read()
        new = add_package_load(content)
        if new != content:
            with open(full_path, "w", encoding="utf-8", newline="") as f:
                f.write(new)
    return (
        [
            f"{n.file}:{n.line}: {n.text} -> {suggestion}"
            for n, suggestion in replaced
        ],
        [f"{n.file}:{n.line}: {n.text}{n.suffix}" for n in ignored],
    )
