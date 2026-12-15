"""Running a project's pipeline, and syncing it with Overleaf, from inside a
marimo notebook.

The pipeline runs the notebook itself, in a process of its own, so what a
document shows always comes from a pipeline run, not the live session.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections import deque
from pathlib import Path
from typing import Any

# How many lines of the pipeline's output to show while it runs
N_LOG_LINES = 12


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

    import calkit.notebooks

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
    # Run with this environment's Calkit, which imported this module
    cmd = [sys.executable, "-m", "calkit", "run"]
    if overleaf:
        cmd.append("--overleaf")
    lines: deque[str] = deque(maxlen=N_LOG_LINES)
    title = "Running pipeline"
    if overleaf:
        title += " and syncing Overleaf"
    mo.output.replace(mo.md(f"**{title}**"))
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
    log = mo.plain_text("\n".join(lines))
    if returncode != 0:
        return mo.callout(
            mo.vstack([mo.md("**Pipeline failed**"), log]), kind="danger"
        )
    done = "Pipeline ran and Overleaf synced" if overleaf else "Pipeline ran"
    items: list[Any] = [mo.md(f"**{done}**")]
    # What this notebook saves, to cite from a document
    if notebook_path is not None:
        rel = Path(os.path.relpath(notebook_path, project_dir)).as_posix()
        try:
            described = calkit.notebooks.list_cell_outputs(
                rel, wdir=str(project_dir)
            )
        except Exception:
            described = []
        rows = [
            {
                "Output": d["output_path"] or d["variable_name"],
                "Saved value": d.get("saved_value", ""),
                "Cite with": d["citation"] or "",
            }
            for d in described
        ]
        if rows:
            items.append(mo.ui.table(rows, selection=None))
    return mo.callout(mo.vstack(items), kind="success")
