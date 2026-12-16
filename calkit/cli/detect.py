"""The ``calkit detect`` commands, which find what stages use."""

from __future__ import annotations

import os
import posixpath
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
    item_name: Annotated[
        str | None,
        typer.Option(
            "--item",
            help="Iterated stage's item, to hash its found inputs that "
            "other stages make.",
        ),
    ] = None,
) -> None:
    """Find the files a stage reads.

    Those it detects, and those listed for it, are written where compiling
    the pipeline reads them, for a stage with 'detect_inputs', or an
    iterated one with a 'list-file' input.

    With an item, those already found for it that other stages make are
    hashed instead, by a stage that runs after them and before the item.
    """
    import hashlib
    import json

    import calkit.detect
    import calkit.markdown
    import calkit.matlab
    import calkit.pipeline

    def get_scripts(stage: dict) -> list[tuple[str, str]]:
        if not stage.get("detect_inputs"):
            return []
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

    def get_project_path(path: str) -> str:
        return posixpath.normpath(posixpath.join(stage_wdir, path))

    def find(
        stage: dict, json_path: str, matlab_deps: dict[str, list[str]]
    ) -> set[str]:
        # What it runs is already accounted for
        skip = {json_path}
        for field in ("script_path", "notebook_path"):
            if stage.get(field):
                skip.add(Path(stage[field]).as_posix())
        # What it makes, or reads back from a folder it makes, isn't an
        # input, listed or not
        own_outputs = calkit.pipeline.get_own_paths(stage, "outputs")
        for list_file in calkit.pipeline.get_list_files(stage, "outputs"):
            try:
                listed_outputs = calkit.pipeline.read_listed_paths(
                    list_file["path"], key=list_file.get("key")
                )
            except ValueError:
                listed_outputs = None
            own_outputs += [
                e if isinstance(e, str) else e["path"]
                for e in listed_outputs or []
            ]
        own_outputs = [posixpath.normpath(p) for p in own_outputs]
        inputs = set()
        found = []
        # What static analysis finds of MATLAB code is too little to count
        # as the stage's inputs, so MATLAB not running fails this, as it
        # would the stage
        try:
            if calkit.pipeline.get_detect_from_paths(stage):
                # Files named are inputs themselves
                for kind, path in get_scripts(stage):
                    inputs.add(Path(path).as_posix())
                    detected = calkit.detect.detect_io(
                        stage | {"kind": kind, "script_path": path},
                        matlab_deps=matlab_deps,
                        matlab_fallback=False,
                        follow_imports=True,
                        project_dir=project_dir,
                    )
                    found += detected["inputs"]
                    found += detected.get("external_inputs") or []
            elif stage.get("detect_inputs"):
                detected = calkit.detect.detect_io(
                    stage,
                    matlab_deps=matlab_deps,
                    matlab_fallback=False,
                    follow_imports=True,
                    project_dir=project_dir,
                )
                found += detected["inputs"]
                found += detected.get("external_inputs") or []
        except RuntimeError as e:
            raise_error(f"Can't find inputs of stage '{stage_name}': {e}")
        for path in found:
            rel = Path(os.path.relpath(path) if os.path.isabs(path) else path)
            posix = rel.as_posix()
            project_path = get_project_path(posix)
            # One that isn't there yet may be made by a stage that hasn't
            # run, which this then runs after
            if (
                project_path.startswith("../")
                or posix in skip
                or not (
                    rel.exists()
                    or calkit.pipeline.made_by_stage(project_path, made)
                )
            ):
                continue
            inputs.add(posix)
        # Those listed are inputs whatever was detected
        for list_file in calkit.pipeline.get_list_files(stage, "inputs"):
            list_path = list_file["path"]
            try:
                listed = calkit.pipeline.read_listed_paths(
                    list_path, key=list_file.get("key")
                )
            except ValueError as e:
                raise_error(str(e))
            if listed is None:
                raise_error(
                    f"Stage '{stage_name}' lists inputs in '{list_path}', "
                    "which doesn't exist"
                )
            for entry in listed or []:
                inputs.add(
                    Path(
                        entry if isinstance(entry, str) else entry["path"]
                    ).as_posix()
                )
        return {
            p
            for p in inputs - skip
            if not any(
                posixpath.normpath(p) == out
                or posixpath.normpath(p).startswith(out + "/")
                for out in own_outputs
            )
        }

    def get_md5(path: str) -> str | None:
        # One a stage hasn't made yet is found again once it has
        if not os.path.exists(path):
            return None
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

    project_dir = calkit.find_project_dir()
    ck_info = calkit.load_calkit_info(wdir=project_dir)
    expanded = calkit.markdown.expand_ck_info(
        ck_info, wdir=project_dir
    ).ck_info
    stage = expanded.get("pipeline", {}).get("stages", {}).get(stage_name)
    if not calkit.pipeline.stage_finds_inputs(stage):
        raise_error(f"No stage named '{stage_name}' finds its inputs")
    made = calkit.pipeline.get_made_paths(expanded, wdir=project_dir)
    # A stage's paths are relative to its folder, so they're found from it
    stage_wdir = Path(stage.get("wdir") or ".").as_posix()
    os.chdir(os.path.join(project_dir, stage_wdir))
    if item_name is not None:
        items = calkit.pipeline.get_iteration_items(
            stage, params=ck_info.get("parameters")
        )
        if item_name not in items:
            raise_error(f"Stage '{stage_name}' has no item '{item_name}'")
        item_path = calkit.pipeline.get_item_name_template(stage) + ".json"
        found_path, hash_path = (
            calkit.pipeline.fill_item_values(
                posixpath.join(folder, stage_name, item_path),
                items[item_name],
            )
            for folder in (
                calkit.pipeline.DETECTED_INPUTS_DIR,
                calkit.pipeline.INPUT_HASHES_DIR,
            )
        )
        try:
            with open(found_path, encoding="utf-8") as f:
                found_inputs = json.load(f)["inputs"]
        except (OSError, ValueError, KeyError) as e:
            raise_error(
                f"Can't read inputs found for item '{item_name}' of stage "
                f"'{stage_name}': {e}"
            )
        made_inputs = calkit.pipeline.get_made_inputs(
            found_inputs, made, stage_wdir
        )
        if missing := [p for p in made_inputs if not os.path.exists(p)]:
            raise_error(
                f"Item '{item_name}' of stage '{stage_name}' reads "
                f"{', '.join(missing)}, which no stage made"
            )
        os.makedirs(os.path.dirname(hash_path), exist_ok=True)
        # LF as Git checks it out, so a checkout doesn't change its hash
        with open(hash_path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(
                {"md5": {p: get_md5(p) for p in made_inputs}}, f, indent=2
            )
            f.write("\n")
        typer.echo(
            f"Hashed {len(made_inputs)} input(s) of item '{item_name}' of "
            f"stage '{stage_name}'"
        )
        return
    units = {
        json_path: {k: v for k, v in unit.items() if k != "wdir"}
        for json_path, unit in calkit.pipeline.get_detect_units(
            stage_name, stage, params=ck_info.get("parameters")
        ).items()
    }
    # MATLAB is started once for all the scripts it reads that run with the
    # same options, which for many items is most of the time it takes
    to_find: dict[tuple, list[str]] = {}
    for unit in units.values():
        options = calkit.detect.get_matlab_options(unit)
        for kind, path in get_scripts(unit):
            paths = to_find.setdefault(
                (options[0], tuple(options[1]), options[2]), []
            )
            if kind == "matlab-script" and path not in paths:
                paths.append(path)
    try:
        matlab_deps: dict[tuple, dict[str, list[str]]] = {
            options: calkit.matlab.get_deps_from_matlab_files(
                paths,
                options[0],
                list(options[1]),
                options[2],
                fallback=False,
            )
            for options, paths in to_find.items()
            if paths
        }
    except RuntimeError as e:
        raise_error(f"Can't find inputs of stage '{stage_name}': {e}")
    n_found = 0
    for json_path, unit in units.items():
        options = calkit.detect.get_matlab_options(unit)
        inputs = sorted(
            find(
                unit,
                json_path,
                matlab_deps.get(
                    (options[0], tuple(options[1]), options[2]), {}
                ),
            )
        )
        n_found += len(inputs)
        found: dict = {"inputs": inputs}
        # An item depends on this file for them, so it holds their hashes,
        # apart from those another stage makes, which this doesn't wait for
        if stage.get("iterate_over"):
            made_inputs = calkit.pipeline.get_made_inputs(
                inputs, made, stage_wdir
            )
            found["md5"] = {
                p: get_md5(p) for p in inputs if p not in made_inputs
            }
        os.makedirs(os.path.dirname(json_path), exist_ok=True)
        # LF as Git checks it out, so a checkout doesn't change its hash
        with open(json_path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(found, f, indent=2)
            f.write("\n")
    typer.echo(f"Found {n_found} input(s) of stage '{stage_name}'")


@detect_app.command(name="stage-outputs")
def detect_stage_outputs(
    stage_name: Annotated[str, typer.Argument(help="Iterated stage.")],
    item_name: Annotated[
        str, typer.Option("--item", help="Item whose outputs to find.")
    ],
) -> None:
    """Find the outputs listed for an iterated stage's item.

    The stage running this records them, since the item's own can't differ
    from the other items', so it fails if the item didn't make one.
    """
    import calkit.markdown
    import calkit.pipeline

    project_dir = calkit.find_project_dir()
    ck_info = calkit.load_calkit_info(wdir=project_dir)
    stage = (
        calkit.markdown.expand_ck_info(ck_info, wdir=project_dir)
        .ck_info.get("pipeline", {})
        .get("stages", {})
        .get(stage_name)
    )
    if not isinstance(stage, dict) or not calkit.pipeline.get_list_files(
        stage, "outputs"
    ):
        raise_error(f"No stage named '{stage_name}' lists outputs in a file")
    items = calkit.pipeline.get_iteration_items(
        stage, params=ck_info.get("parameters")
    )
    if item_name not in items:
        raise_error(f"Stage '{stage_name}' has no item '{item_name}'")
    # A stage's paths are relative to its folder
    os.chdir(os.path.join(project_dir, stage.get("wdir") or "."))
    n_found = 0
    missing = []
    for list_file in calkit.pipeline.fill_item_values(
        calkit.pipeline.get_list_files(stage, "outputs"), items[item_name]
    ):
        list_path = list_file["path"]
        try:
            listed = calkit.pipeline.read_listed_paths(
                list_path, key=list_file.get("key")
            )
        except ValueError as e:
            raise_error(str(e))
        if listed is None:
            raise_error(
                f"Stage '{stage_name}' lists outputs in '{list_path}', which "
                "doesn't exist"
            )
        for entry in listed or []:
            path = entry if isinstance(entry, str) else entry["path"]
            n_found += 1
            if not os.path.exists(path):
                missing.append(path)
    if missing:
        raise_error(
            f"Item '{item_name}' of stage '{stage_name}' didn't make "
            f"{', '.join(missing)}; if deleted since, run 'calkit run "
            f"--force {stage_name}@{item_name}' to make it again"
        )
    typer.echo(
        f"Found {n_found} output(s) of item '{item_name}' of stage "
        f"'{stage_name}'"
    )
