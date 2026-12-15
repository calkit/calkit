"""Run a Calkit project's pipeline, and sync it with Overleaf, from inside a
marimo notebook.

Calkit is called as the command installed on this machine, rather than
imported, so a notebook's environment needs only this and marimo. The
pipeline runs the notebook itself, in a process of its own, so what a
document shows always comes from a pipeline run, not the live session.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections import deque
from pathlib import Path
from typing import Any

__all__ = ["run_button", "run_pipeline"]

# How many lines of the pipeline's output to show while it runs
N_LOG_LINES = 12
INSTALL_URL = "https://docs.calkit.org/installation/"


def find_project_dir(start: str | Path) -> Path | None:
    """The nearest folder at or above ``start`` with a ``calkit.yaml``."""
    path = Path(start).resolve()
    for folder in [path, *path.parents]:
        if (folder / "calkit.yaml").is_file():
            return folder
    return None


def get_notebook_path() -> Path | None:
    """The file of the marimo notebook running, if marimo says."""
    try:
        from marimo._runtime.context import get_context

        filename = get_context().globals.get("__file__")
    except Exception:
        return None
    return Path(filename).resolve() if filename else None


def get_run_cmd(overleaf: bool = False) -> list[str] | None:
    """The command running the pipeline with the Calkit installed on this
    machine, or None if it isn't.
    """
    calkit_path = shutil.which("calkit")
    if calkit_path is None:
        return None
    cmd = [calkit_path, "run"]
    if overleaf:
        cmd.append("--overleaf")
    return cmd


def get_outputs(notebook_path: Path, project_dir: Path) -> list[dict]:
    """What a notebook saves for documents to cite, as
    ``calkit nb outputs --json`` lists them, or none if it can't say.
    """
    calkit_path = shutil.which("calkit")
    if calkit_path is None:
        return []
    rel = Path(os.path.relpath(notebook_path, project_dir)).as_posix()
    try:
        res = subprocess.run(
            [calkit_path, "nb", "outputs", "--json", rel],
            cwd=project_dir,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        described = json.loads(res.stdout) if res.returncode == 0 else []
    except (OSError, ValueError):
        return []
    return described if isinstance(described, list) else []


def run_button(overleaf: bool = False, label: str | None = None) -> Any:
    """A button for ``run_pipeline`` to run the pipeline when clicked, and
    sync with Overleaf too with ``overleaf``.
    """
    import marimo as mo

    if label is None:
        label = (
            "Run pipeline and sync Overleaf" if overleaf else "Run pipeline"
        )
    return mo.ui.run_button(label=label)


def run_pipeline(
    button: Any = None, overleaf: bool = False, wdir: str | None = None
) -> Any:
    """Run the project's pipeline once ``button``, from ``run_button``, is
    clicked, or at once without one, syncing with Overleaf before and after
    with ``overleaf``.

    Shows the pipeline's output as it runs, then what this notebook saves
    and how to cite each. The project is the one ``wdir``, or the notebook,
    is in.
    """
    import marimo as mo

    # Not until clicked, and never in the run the pipeline makes, which would
    # run it again
    if button is not None:
        mo.stop(not button.value)
    mo.stop(bool(os.environ.get("CALKIT_PIPELINE_RUNNING")))
    # Find the project from the notebook, since marimo may run elsewhere
    notebook_path = get_notebook_path()
    start = wdir or (notebook_path.parent if notebook_path else os.getcwd())
    project_dir = find_project_dir(start)
    if project_dir is None:
        return mo.callout(
            mo.md(f"No Calkit project at or above `{start}`"), kind="danger"
        )
    cmd = get_run_cmd(overleaf=overleaf)
    if cmd is None:
        return mo.callout(
            mo.md(
                f"Calkit isn't installed; see [installation]({INSTALL_URL})"
            ),
            kind="danger",
        )
    title = "Running pipeline"
    if overleaf:
        title += " and syncing Overleaf"
    mo.output.replace(mo.md(f"**{title}**"))
    lines: deque[str] = deque(maxlen=N_LOG_LINES)
    proc = subprocess.Popen(
        cmd,
        cwd=project_dir,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=os.environ | {"NO_COLOR": "1", "TERM": "dumb"},
    )
    assert proc.stdout is not None
    for line in proc.stdout:
        if not line.strip():
            continue
        lines.append(line.rstrip())
        mo.output.replace(
            mo.vstack([mo.md(f"**{title}**"), mo.plain_text("\n".join(lines))])
        )
    returncode = proc.wait()
    mo.output.clear()
    if returncode != 0:
        log = mo.plain_text("\n".join(lines))
        return mo.callout(
            mo.vstack([mo.md("**Pipeline failed**"), log]), kind="danger"
        )
    done = "Pipeline ran and Overleaf synced" if overleaf else "Pipeline ran"
    items: list[Any] = [mo.md(f"**{done}**")]
    # What this notebook saves, to cite from a document
    if notebook_path is not None:
        rows = [
            {
                "Output": d.get("output_path") or d.get("variable_name"),
                "Saved value": d.get("saved_value", ""),
                "Cite with": d.get("citation") or "",
            }
            for d in get_outputs(notebook_path, project_dir)
        ]
        if rows:
            items.append(mo.ui.table(rows, selection=None))
    return mo.callout(mo.vstack(items), kind="success")
