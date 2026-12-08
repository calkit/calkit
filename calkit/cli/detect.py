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
    import hashlib
    import json

    import calkit.detect
    import calkit.markdown
    import calkit.pipeline

    def detect(stage: dict, json_path: str) -> set[str]:
        # What it runs and makes are already accounted for
        skip = {json_path}
        for field in ("script_path", "notebook_path"):
            if stage.get(field):
                skip.add(Path(stage[field]).as_posix())
        for out in stage.get("outputs") or []:
            skip.add(
                Path(out if isinstance(out, str) else out["path"]).as_posix()
            )
        # A file named is detected from in place of what the stage runs,
        # and is an input itself
        inputs = set()
        detect_from = stage["detect_inputs"]
        if isinstance(detect_from, str):
            ext = os.path.splitext(detect_from)[1].lower()
            kind = calkit.pipeline.DETECT_FROM_KINDS.get(ext)
            if kind is None or not os.path.isfile(detect_from):
                raise_error(
                    f"Stage '{stage_name}' detects its inputs from "
                    f"'{detect_from}', which isn't a script Calkit can read"
                )
            stage = stage | {"kind": kind, "script_path": detect_from}
            inputs.add(Path(detect_from).as_posix())
        found = calkit.detect.detect_io(stage)["inputs"]
        for path in found:
            rel = Path(os.path.relpath(path) if os.path.isabs(path) else path)
            posix = rel.as_posix()
            if posix.startswith("../") or posix in skip or not rel.exists():
                continue
            inputs.add(posix)
        return inputs

    def get_md5(path: str) -> str:
        md5 = hashlib.md5()
        paths = [path]
        if os.path.isdir(path):
            paths = sorted(
                os.path.join(root, name)
                for root, _, names in os.walk(path)
                for name in names
            )
        for p in paths:
            md5.update(Path(os.path.relpath(p, path)).as_posix().encode())
            with open(p, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    md5.update(chunk)
        return md5.hexdigest()

    ck_info = calkit.load_calkit_info()
    stages = (
        calkit.markdown.expand_ck_info(ck_info)
        .ck_info.get("pipeline", {})
        .get("stages", {})
    )
    stage = stages.get(stage_name)
    if not isinstance(stage, dict) or not stage.get("detect_inputs"):
        raise_error(f"No stage named '{stage_name}' detects its inputs")
    units = calkit.pipeline.get_detect_units(
        stage_name, stage, params=ck_info.get("parameters")
    )
    n_found = 0
    for json_path, unit in units.items():
        inputs = sorted(detect(unit, json_path))
        n_found += len(inputs)
        detected: dict = {"inputs": inputs}
        # An item depends on this file alone, so it holds their hashes
        if stage.get("iterate_over"):
            detected["md5"] = {p: get_md5(p) for p in inputs}
        os.makedirs(os.path.dirname(json_path), exist_ok=True)
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(detected, f, indent=2)
            f.write("\n")
    typer.echo(f"Detected {n_found} input(s) of stage '{stage_name}'")
