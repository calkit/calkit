"""The ``calkit detect`` commands, which find what stages use."""

from __future__ import annotations

import os
import posixpath
from pathlib import Path
from typing import Annotated

import typer

from calkit.cli.core import raise_error, warn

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
    """Detect the files a stage with 'detect_inputs' reads.

    They're written where compiling the pipeline reads them, in a file for
    the stage, or one for each item of an iterated one.
    """
    import json

    import calkit.detect
    import calkit.markdown
    import calkit.matlab
    import calkit.pipeline

    def get_scripts(stage: dict) -> list[tuple[str, str]]:
        # Files named are detected from in place of what the stage runs, by
        # the kind their extension says
        detect_from = calkit.pipeline.get_detect_from_paths(stage)
        if not detect_from:
            path = stage.get("script_path") or stage.get("notebook_path")
            return [(stage["kind"], path)] if path else []
        scripts = []
        for path in detect_from:
            ext = os.path.splitext(path)[1].lower()
            kind = calkit.pipeline.DETECT_FROM_KINDS.get(ext)
            if kind is None or not os.path.isfile(path):
                raise_error(
                    f"Stage '{stage_name}' detects its inputs from "
                    f"'{path}', which isn't a script Calkit can read"
                )
            scripts.append((kind, path))
        return scripts

    def find(
        stage: dict, json_path: str, matlab_deps: dict[str, list[str]]
    ) -> dict[str, list[str]]:
        # What it runs is already accounted for
        skip = {json_path}
        for field in ("script_path", "notebook_path"):
            if stage.get(field):
                skip.add(Path(stage[field]).as_posix())
        # What it makes, or reads back from a folder it makes, isn't an
        # input, listed or not, which would have it depend on itself
        own_outputs = calkit.pipeline.get_own_paths(stage, "outputs")
        for list_file in calkit.pipeline.get_list_files(stage, "outputs"):
            try:
                listed_outputs = calkit.pipeline.read_listed_paths(
                    list_file["path"]
                )
            except ValueError:
                listed_outputs = None
            own_outputs += [
                e if isinstance(e, str) else e["path"]
                for e in listed_outputs or []
            ]
        own_outputs = [posixpath.normpath(p) for p in own_outputs]
        # Files named are inputs themselves, and are detected from in place
        # of what the stage runs
        detect_from = calkit.pipeline.get_detect_from_paths(stage)
        inputs = {Path(p).as_posix() for p in detect_from}
        missing: set[str] = set()
        to_detect = [
            stage | {"kind": kind, "script_path": path}
            for kind, path in get_scripts(stage)
        ]
        found = []
        # What static analysis finds of MATLAB code is too little to count
        # as the stage's inputs, so MATLAB not running fails this, as it
        # would the stage
        try:
            for unit in to_detect if detect_from else [stage]:
                detected = calkit.detect.detect_io(
                    unit,
                    matlab_deps=matlab_deps,
                    matlab_fallback=False,
                    project_dir=project_dir,
                )
                found += detected["inputs"]
                found += detected.get("external_inputs") or []
                found += detected.get("missing_inputs") or []
        except RuntimeError as e:
            raise_error(f"Can't find inputs of stage '{stage_name}': {e}")
        for path in found:
            local = os.path.expanduser(path)
            rel = Path(
                os.path.relpath(local) if os.path.isabs(local) else local
            )
            posix = rel.as_posix()
            project_path = posixpath.normpath(
                posixpath.join(stage_wdir, posix)
            )
            if project_path.startswith("../"):
                if path not in outside:
                    outside.append(path)
                continue
            # One that isn't there yet may be made by a stage that hasn't
            # run, which this then runs after, or only need pulling. Any
            # other can't be an input, but is noted, so detection reruns if
            # it's added.
            there = (
                rel.exists()
                or calkit.pipeline.made_by_stage(project_path, made)
                or calkit.pipeline.path_not_pulled(
                    project_path, wdir=project_dir
                )
            )
            (inputs if there else missing).add(posix)
        detected_paths = {"inputs": inputs, "missing": missing}
        return {
            field: sorted(
                p
                for p in paths - skip
                if not any(
                    posixpath.normpath(p) == out
                    or posixpath.normpath(p).startswith(out + "/")
                    for out in own_outputs
                )
            )
            for field, paths in detected_paths.items()
        }

    project_dir = calkit.find_project_dir()
    ck_info = calkit.load_calkit_info(wdir=project_dir)
    expanded = calkit.markdown.expand_ck_info(
        ck_info, wdir=project_dir
    ).ck_info
    stage = expanded.get("pipeline", {}).get("stages", {}).get(stage_name)
    if not isinstance(stage, dict) or not stage.get("detect_inputs"):
        raise_error(f"No stage named '{stage_name}' detects its inputs")
    made = calkit.pipeline.get_made_paths(expanded, wdir=project_dir)
    # A stage's paths are relative to its folder, so they're found from it
    stage_wdir = Path(stage.get("wdir") or ".").as_posix()
    os.chdir(os.path.join(project_dir, stage_wdir))
    units = {
        json_path: {k: v for k, v in unit.items() if k != "wdir"}
        for json_path, unit in calkit.pipeline.get_detect_units(
            stage_name, stage, params=expanded.get("parameters")
        ).items()
    }
    # MATLAB is started once for all the scripts it reads that run with the
    # same options, which for many items is most of the time it takes
    to_find: dict[tuple, list[str]] = {}
    for unit in units.values():
        paths = to_find.setdefault(calkit.detect.get_matlab_options(unit), [])
        for kind, path in get_scripts(unit):
            if kind == "matlab-script" and path not in paths:
                paths.append(path)
    try:
        matlab_deps: dict[tuple, dict[str, list[str]]] = {
            options: calkit.matlab.get_deps_from_matlab_files(
                paths, options[0], list(options[1]), options[2], fallback=False
            )
            for options, paths in to_find.items()
            if paths
        }
    except RuntimeError as e:
        raise_error(f"Can't find inputs of stage '{stage_name}': {e}")
    n_found = 0
    outside: list[str] = []
    for json_path, unit in units.items():
        found_paths = find(
            unit,
            json_path,
            matlab_deps.get(calkit.detect.get_matlab_options(unit), {}),
        )
        n_found += len(found_paths["inputs"])
        os.makedirs(os.path.dirname(json_path), exist_ok=True)
        # LF as Git checks it out, so a checkout doesn't change its hash
        with open(json_path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(
                {k: v for k, v in found_paths.items() if v or k == "inputs"},
                f,
                indent=2,
            )
            f.write("\n")
    # DVC can't depend on these, so nothing else says the stage reads them
    for path in outside:
        warn(
            f"Stage '{stage_name}' reads {path}, which is outside the project, "
            "so it won't rerun when that changes, and will fail on other "
            "machines; move it into the project and read it from there"
        )
    typer.echo(
        f"Found {n_found} input(s) of stage '{stage_name}'"
        if n_found
        else f"Found no inputs of stage '{stage_name}' other than what it runs"
    )
