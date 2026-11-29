"""What the harness and graders know about each form of the project.

Reuses the agent reliability benchmark's archives, Calkit snapshots, trial
environments, and trial venvs, from ../agent-reliability/bench, so both
benchmarks run agents the same way.
"""

import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RELIABILITY = ROOT.parent / "agent-reliability"
# After this folder's own modules, some of which share names with those
sys.path.append(str(RELIABILITY / "bench"))
sys.path.append(str(ROOT / "build"))

import archive  # noqa: E402, F401
import arms  # noqa: E402, F401
import build_project  # noqa: E402

FORMS = build_project.FORMS
SIZES = [2, 8]
TASKS = ["understand", "extend", "glance"]
# Where each form keeps its manuscript
MANUSCRIPT = {
    "paper": "manuscript.md",
    "repo": "manuscript/manuscript.md",
    "make": "manuscript/manuscript.md",
    "calkit": "manuscript/manuscript.md",
}
# What a form's agent can't answer, since it has no code
NOT_GRADED = {
    "paper": {"pooled_code", "stale", "age_range_affects", "deviations"}
}
# Files a reasonable answer about code may add to the ones the pooled
# effect depends on: packaging, the files that run the code, and the
# script that writes the number into the manuscript
CODE_EXTRAS = {
    "lib/__init__.py",
    "scripts/write_manuscript.py",
    "Makefile",
    "calkit.yaml",
    "dvc.yaml",
    "dvc.lock",
    "pyproject.toml",
    "uv.lock",
}
# Never part of a project's content
SKIP_DIRS = {".git", ".venv", "__pycache__", ".dvc", ".ipynb_checkpoints"}


def get_template_name(form: str, size: int) -> str:
    return f"{form}-{size}"


def list_files(project: Path) -> list[str]:
    out = []
    for path in project.rglob("*"):
        rel = path.relative_to(project)
        if path.is_file() and not SKIP_DIRS & set(rel.parts):
            out.append(str(rel))
    return sorted(out)


def get_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def get_manifest(project: Path) -> dict[str, str]:
    return {f: get_sha256(project / f) for f in list_files(project)}
