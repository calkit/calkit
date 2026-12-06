"""The ``calkit detect`` commands, which find what stages use."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated

import typer

from calkit.cli.core import raise_error

detect_app = typer.Typer(no_args_is_help=True)


@detect_app.command(name="stage-inputs")
def detect_stage_inputs(
    stage_name: Annotated[str, typer.Argument(help="Stage to detect.")],
    key: Annotated[
        str | None,
        typer.Option(
            "--key",
            help="What the stage runs, by content, which reruns detection "
            "when it changes.",
        ),
    ] = None,
) -> None:
    """Detect the files a stage reads.

    They're written where compiling the pipeline reads them, for a stage
    with 'detect_inputs'.
    """
    import json

    import calkit.detect
    import calkit.markdown

    ck_info = calkit.load_calkit_info()
    stages = (
        calkit.markdown.expand_ck_info(ck_info)
        .ck_info.get("pipeline", {})
        .get("stages", {})
    )
    stage = stages.get(stage_name)
    if not isinstance(stage, dict) or not stage.get("detect_inputs"):
        raise_error(f"No stage named '{stage_name}' detects its inputs")
    json_path = calkit.pipeline.get_detected_inputs_path(stage_name)
    # What it runs and makes are already accounted for
    skip = {json_path}
    for field in ("script_path", "notebook_path"):
        if stage.get(field):
            skip.add(Path(stage[field]).as_posix())
    for out in stage.get("outputs") or []:
        skip.add(Path(out if isinstance(out, str) else out["path"]).as_posix())
    found = calkit.detect.detect_io(stage)["inputs"]
    inputs = set()
    for path in found:
        rel = Path(os.path.relpath(path) if os.path.isabs(path) else path)
        posix = rel.as_posix()
        if posix.startswith("../") or posix in skip or not rel.exists():
            continue
        inputs.add(posix)
    os.makedirs(os.path.dirname(json_path), exist_ok=True)
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump({"inputs": sorted(inputs)}, f, indent=2)
        f.write("\n")
    typer.echo(f"Detected {len(inputs)} input(s) of stage '{stage_name}'")
