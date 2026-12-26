"""CLI for describing things."""

from __future__ import annotations

import os
import pathlib
from typing import TYPE_CHECKING, Annotated

import typer

import calkit
from calkit.cli import AliasGroup, echo_json, raise_error, warn

if TYPE_CHECKING:
    import calkit.kits

describe_app = typer.Typer(cls=AliasGroup, no_args_is_help=True)


def _describe_env(env: dict, env_name: str) -> dict:
    """Build the description of a single environment.

    The keys here are a stable contract for tools consuming ``--json``, so
    they are always present, even if their value is null.
    """
    # Here rather than at the top, since every command imports this module;
    # what that saves is a question in decisions/calkit.yaml
    from calkit.environments import get_env_lock_fpath

    return {
        "kind": env.get("kind"),
        "spec_path": env.get("path"),
        "lock_path": get_env_lock_fpath(env=env, env_name=env_name),
        "prefix": env.get("prefix"),
        "python": env.get("python"),
    }


def _echo_description(desc: dict, indent: str = "") -> None:
    """Print a description as human-readable YAML-ish lines.

    Keys with null values are dropped since they typically don't apply to the
    kind of thing being described.
    """
    for key, val in desc.items():
        if val is None:
            continue
        typer.echo(f"{indent}{key}: {val}")


@describe_app.command(name="system")
def describe_system(
    json_output: Annotated[
        bool, typer.Option("--json", help="Output result as JSON.")
    ] = False,
    apps: Annotated[
        list[str],
        typer.Option(
            "--app",
            help="An app whose version to include, beyond the ones always "
            "reported. Repeat for more.",
        ),
    ] = [],
):
    """Describe the system."""
    system_info = calkit.get_system_info(apps=apps)
    if json_output:
        echo_json(system_info)
        return
    _echo_description(system_info)


@describe_app.command(name="environment|env")
def describe_env(
    name: Annotated[
        str,
        typer.Option("--name", "-n", help="Environment name."),
    ],
    json_output: Annotated[
        bool, typer.Option("--json", help="Output result as JSON.")
    ] = False,
):
    """Describe a single environment, including spec and lock file paths."""
    ck_info = calkit.load_calkit_info()
    envs: dict = ck_info.get("environments", {})
    if name not in envs:
        raise_error(f"Environment '{name}' not found.")
    result = _describe_env(env=envs[name], env_name=name)
    if json_output:
        echo_json(result)
        return
    _echo_description(result)


@describe_app.command(name="environments|envs")
def describe_envs(
    json_output: Annotated[
        bool, typer.Option("--json", help="Output result as JSON.")
    ] = False,
):
    """Describe all environments, including spec and lock file paths."""
    ck_info = calkit.load_calkit_info()
    envs: dict = ck_info.get("environments", {})
    result = {
        env_name: _describe_env(env=env, env_name=env_name)
        for env_name, env in envs.items()
    }
    if json_output:
        echo_json(result)
        return
    for env_name, desc in result.items():
        typer.echo(env_name + ":")
        _echo_description(desc, indent="    ")


@describe_app.command(name="subprojects")
def describe_subprojects(
    json_output: Annotated[
        bool, typer.Option("--json", help="Output result as JSON.")
    ] = False,
) -> None:
    """Describe subprojects, including nested ones.

    Stages and environments are named as in the subproject itself; from
    here, they're addressed as '<path>:<name>'.
    """
    subprojects = calkit.get_subprojects()
    result = {}
    for path, sp in subprojects.items():
        info = sp["ck_info"]
        result[path] = {
            "parent": sp["parent"],
            "description": sp["entry"].get("description"),
            "name": info.get("name"),
            "title": info.get("title"),
            # With its own DVC repo, a subproject runs as one parent stage
            "isolated": os.path.isdir(os.path.join(path, ".dvc")),
            "environments": list(info.get("environments") or {}),
            "stages": list((info.get("pipeline") or {}).get("stages") or {}),
            "subprojects": [
                p
                for p, child in subprojects.items()
                if child["parent"] == path
            ],
        }
    if json_output:
        echo_json(result)
        return
    for path, desc in result.items():
        typer.echo(path + ":")
        _echo_description(desc, indent="    ")


FIGURE_EXTS = {".png", ".jpg", ".jpeg", ".svg", ".pdf", ".eps", ".gif"}
DOCUMENT_EXTS = {".md", ".tex", ".docx", ".html", ".qmd", ".pptx"}


# Kinds of stages whose PDFs are documents rather than figures
DOCUMENT_STAGES = {
    "google-docs-export",
    "latex",
    "markdown-pdf",
    "myst",
    "quarto",
    "word-to-pdf",
}
# How many of a stage's changed files to name
MAX_PATHS_SHOWN = 4


def _get_stage_paths(
    stages: dict, items: dict[str, dict[str, dict]], folder: str = ""
) -> list[dict]:
    """What each stage of a compiled pipeline reads and makes, relative to
    the project: its path, as written in calkit.yaml, e.g., ``raw/{case}``,
    and the path for each of its items, by the item's name. ``folder`` is a
    subproject's, whose stages are named for it, e.g., ``sub:plot``."""
    import posixpath
    import re

    out = []
    for name, stage in stages.items():
        stage = stage.get("do") or stage
        for key in ("deps", "outs"):
            for path in stage.get(key) or []:
                if isinstance(path, dict):
                    # One with options is the only key
                    path = next(iter(path), None)
                if not isinstance(path, str):
                    continue
                path = posixpath.normpath(
                    posixpath.join(folder, stage.get("wdir") or "", path)
                )
                # Each of the two is split at its values, e.g.,
                # raw/${item._arg0.case}
                pieces = re.split(r"\$\{(?:\w+\.)*(\w+)\}", path)

                def fill(values: dict) -> str:
                    return "".join(
                        str(values.get(piece, f"{{{piece}}}"))
                        if n % 2
                        else piece
                        for n, piece in enumerate(pieces)
                    )

                out.append(
                    {
                        "stage": f"{folder}:{name}" if folder else name,
                        "is_output": key == "outs",
                        "path": fill({}),
                        "item_paths": {
                            item: posixpath.normpath(fill(values))
                            for item, values in (
                                items.get(name) or {"": {}}
                            ).items()
                        },
                    }
                )
    return out


def _get_folders(path: str) -> list[str]:
    pieces = path.split("/")
    return ["/".join(pieces[:n]) for n in range(1, len(pieces))]


def _get_downstream(
    names: set[str], stage_paths: list[dict], frozen: set[str]
) -> set[str]:
    """The stages and items, e.g., ``plot@a``, that read what those in
    ``names`` make, and so on, other than frozen ones, which won't rerun."""
    makes: dict[str, set[str]] = {}
    readers: dict[str, set[str]] = {}
    # Those reading something in a folder, for when a stage makes all of it
    folder_readers: dict[str, set[str]] = {}
    for p in stage_paths:
        for item, path in p["item_paths"].items():
            name = f"{p['stage']}@{item}" if item else p["stage"]
            if p["is_output"]:
                makes.setdefault(name, set()).add(path)
            elif p["stage"] not in frozen:
                readers.setdefault(path, set()).add(name)
                for folder in _get_folders(path):
                    folder_readers.setdefault(folder, set()).add(name)
    out: set[str] = set()
    pending = set(names)
    while pending:
        found = set()
        for path in makes.get(pending.pop(), ()):
            found |= readers.get(path, set()) | folder_readers.get(path, set())
            for folder in _get_folders(path):
                found |= readers.get(folder, set())
        pending |= found - out - names
        out |= found
    return out


def get_final_outputs(ck_info: dict, stage_paths: list[dict]) -> list[dict]:
    """What a project makes for the world: its publications and
    presentations, then the pipeline outputs no other stage uses.
    """
    import posixpath

    used: set[str] = set()
    makers: dict[str, str] = {}
    for p in stage_paths:
        if p["is_output"]:
            makers |= dict.fromkeys(p["item_paths"].values(), p["stage"])
        else:
            used.update(p["item_paths"].values())
    # A stage can use a folder an output is in, or something in one that is
    used_folders = {f for path in used for f in _get_folders(path)}
    outputs: dict[str, dict] = {}
    for kind in ("publication", "presentation"):
        for item in ck_info.get(f"{kind}s") or []:
            path = item.get("path") if isinstance(item, dict) else None
            if isinstance(path, str):
                path = posixpath.normpath(path)
                outputs[path] = {
                    "path": path,
                    "kind": kind,
                    "title": item.get("title"),
                    "stage": makers.get(path) or item.get("stage"),
                }
    for p in stage_paths:
        path = p["path"]
        if not p["is_output"] or path in outputs:
            continue
        if path.startswith(".calkit/") or any(
            made in used
            or made in used_folders
            or not used.isdisjoint(_get_folders(made))
            for made in p["item_paths"].values()
        ):
            continue
        outputs[path] = {
            "path": path,
            "kind": p["kind"],
            "title": None,
            "stage": p["stage"],
        }
    return list(outputs.values())


def _get_output_kind(path: str, stage_kind: str | None) -> str | None:
    ext = os.path.splitext(path)[1].lower()
    if ext in DOCUMENT_EXTS or ext == ".pdf" and stage_kind in DOCUMENT_STAGES:
        return "document"
    return "figure" if ext in FIGURE_EXTS else None


def get_project_description(wdir: str = ".") -> dict:
    """What a project asks, what it answers and how current that is, and
    what its pipeline makes, in one pass over the pipeline's status.

    Nothing is written, so the pipeline isn't compiled for DVC to check, and
    a stage that was edited since it last was is out of date for that.
    """
    import contextlib
    import io
    from pathlib import Path

    import calkit.dvc
    import calkit.markdown
    from calkit.pipeline import (
        frozen_tainted_stage_names,
        get_iteration_items,
        get_status,
        to_dvc,
    )
    from calkit.pipeline.core import _name_table_items
    from calkit.questions import check_questions, render_question

    ck_info = calkit.load_calkit_info(wdir=wdir)
    has_pipeline = bool(
        (ck_info.get("pipeline") or {}).get("stages")
        or ck_info.get("subprojects")
    )
    # Why what's out of date couldn't be worked out, if it couldn't
    errors: list[str] = []

    def add_error(error: Exception | str) -> None:
        if isinstance(error, Exception):
            error = f"{error.__class__.__name__}: {error}"
        # The same problem can stop more than one thing
        if not any(error in e or e in error for e in errors):
            errors.append(error)

    def get_definition(stage: dict | None) -> dict | None:
        """What makes a compiled stage rerun, however it was written."""
        if stage is None:
            return None
        written, _ = _name_table_items(stage)
        written = written | (written.get("do") or {})
        return {k: v for k, v in written.items() if k not in ("desc", "do")}

    try:
        checked_stages = calkit.dvc.read_pipeline(wdir).get("stages") or {}
    except Exception as e:
        add_error(e)
        checked_stages = {}
    stages = checked_stages
    definitions = (ck_info.get("pipeline") or {}).get("stages") or {}
    if has_pipeline:
        prev_cwd = os.getcwd()
        os.chdir(wdir)
        try:
            # Any warnings are for when it's compiled to be run
            with (
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                compiled = to_dvc(ck_info=ck_info, write=False) or {}
                expanded = calkit.markdown.expand_ck_info(ck_info).ck_info
            definitions = (expanded.get("pipeline") or {}).get("stages") or {}
            # Along with any written by hand
            stages = {
                name: stage
                for name, stage in checked_stages.items()
                if not str(
                    stage.get("desc") or stage.get("do", {}).get("desc")
                ).startswith("Automatically generated")
            } | compiled
        except Exception as e:
            add_error(e)
        finally:
            os.chdir(prev_cwd)
    items: dict[str, dict[str, dict]] = {}
    for name, stage in definitions.items():
        if isinstance(stage, dict) and stage.get("iterate_over"):
            try:
                items[name] = get_iteration_items(
                    stage, params=ck_info.get("parameters")
                )
            except Exception:
                # Compiling failed for the same reason, so it's shown
                pass
    always_run, frozen_stages = [
        {
            name
            for name, stage in definitions.items()
            if isinstance(stage, dict) and stage.get(key)
        }
        for key in ("always_run", "frozen")
    ]
    subprojects = [
        Path(sp["path"]).as_posix()
        for sp in ck_info.get("subprojects") or []
        if isinstance(sp, dict) and sp.get("path")
    ]
    stage_paths = _get_stage_paths(stages, items)
    for p in stage_paths:
        definition = definitions.get(p["stage"])
        p["kind"] = _get_output_kind(
            p["path"],
            definition.get("kind") if isinstance(definition, dict) else None,
        )
    project_paths = list(stage_paths)
    for folder in subprojects:
        try:
            stage_paths += _get_stage_paths(
                calkit.dvc.read_pipeline(os.path.join(wdir, folder)).get(
                    "stages"
                )
                or {},
                {},
                folder=folder,
            )
        except Exception as e:
            add_error(e)
    locks: dict[str, dict] = {}

    def has_run(name: str) -> bool:
        # A subproject's stages are in its own lock, e.g., sub:plot
        folder, _, stage = name.rpartition(":")
        if folder not in locks:
            locks[folder] = calkit.dvc.read_lock_stages(
                os.path.join(wdir, folder)
            )
        return stage in locks[folder]

    out_of_date: dict[str, dict] = {}
    frozen: set[str] = set()
    downstream: set[str] = set()
    if has_pipeline:
        try:
            # Ask DVC once, for both the stale stages and the questions' check
            status = get_status(
                ck_info=ck_info,
                wdir=wdir,
                check_environments=False,
                clean_notebooks=False,
                compile_to_dvc=False,
            )
            for error in status.errors:
                add_error(error)
            redefined = {
                name
                for name, stage in stages.items()
                if get_definition(stage)
                != get_definition(checked_stages.get(name))
            }
            run_stages = {
                n.split("@")[0] for n in calkit.dvc.read_lock_stages(wdir)
            }
            for name in redefined:
                out_of_date[name] = {
                    "never_run": name not in run_stages,
                    "redefined": True,
                    "has_no_inputs": False,
                    "modified_inputs": [],
                    "modified_command": False,
                    "modified_outputs": [],
                    "stale_outputs": [],
                }
            for name in status.stale_stage_names:
                s = status.stale_stages[name]
                base = name.split("@")[0]
                if base in redefined or (
                    not s.is_subproject and base not in stages
                ):
                    continue
                has_changes = bool(
                    s.modified_inputs
                    or s.modified_command
                    or s.modified_outputs
                    or s.stale_outputs
                )
                if base in always_run and not has_changes:
                    continue
                out_of_date[name] = {
                    # The stage that runs a subproject has none of its own
                    "never_run": not name.endswith(" (subproject)")
                    and not has_run(name),
                    "redefined": False,
                    # DVC runs these every time
                    "has_no_inputs": not has_changes
                    and not any(
                        p["stage"] == base and not p["is_output"]
                        for p in stage_paths
                    ),
                    "modified_inputs": s.modified_inputs,
                    "modified_command": s.modified_command,
                    "modified_outputs": s.modified_outputs,
                    "stale_outputs": s.stale_outputs,
                }
            # Every item of a stage that was edited is
            listed = {
                f"{name}@{item}" if item else name
                for name in out_of_date
                for item in (items.get(name) or [""])
            }
            downstream = (
                _get_downstream(listed, stage_paths, frozen_stages) - listed
            )
            frozen = frozen_tainted_stage_names(ck_info=ck_info, wdir=wdir)
        except Exception as e:
            add_error(e)
    checked = check_questions(
        ck_info=ck_info,
        wdir=wdir,
        stale_stages={n.split("@")[0] for n in [*out_of_date, *downstream]},
        frozen_stages=frozen,
        check_history=False,
    )
    raw_questions = ck_info.get("questions") or []
    questions = []
    for q in checked.questions:
        if q.project is not None:
            continue
        raw = raw_questions[q.index - 1]
        rendered = render_question(raw, ck_info=ck_info, wdir=wdir)
        answer = rendered.get("answer") if isinstance(rendered, dict) else None
        questions.append(
            {
                "index": q.index,
                "question": q.question,
                # Its evidence could be out of date
                "status": "unchecked"
                if errors and q.status == "ok"
                else q.status,
                "answer": answer,
                "verification": q.verification_status,
                "validation": q.validation_status,
                "evidence": [
                    {
                        "path": e.path,
                        "key": e.key,
                        "stage": e.stage,
                        "status": e.status,
                    }
                    for e in q.evidence
                ],
            }
        )
    outputs: dict[str, list[dict]] = {"figure": [], "document": []}
    for p in project_paths:
        if (
            p["is_output"]
            and p["kind"] is not None
            and not p["path"].startswith(".calkit/")
        ):
            outputs[p["kind"]].append({"path": p["path"], "stage": p["stage"]})
    # An item's paths as they're written for all of them, so ones out of date
    # for the same reason can be grouped
    for name, info in out_of_date.items():
        base, _, item = name.partition("@")
        shared = {
            p["item_paths"][item]: p["path"]
            for p in stage_paths
            if item and p["stage"] == base and item in p["item_paths"]
        }
        info["reason"] = _get_out_of_date_reason(info, shared)
    return {
        "name": ck_info.get("name"),
        "title": ck_info.get("title"),
        "description": ck_info.get("description"),
        "n_questions": len(questions),
        "questions": questions,
        "final_outputs": get_final_outputs(ck_info, project_paths),
        "n_stages": len(set(stages) - {Path(sp).name for sp in subprojects}),
        "n_items": {
            name: len(stage_items)
            for name, stage_items in items.items()
            if name in stages
        },
        "errors": errors,
        "out_of_date": out_of_date,
        "downstream_of_out_of_date": sorted(downstream),
        "always_run": sorted(always_run),
        "frozen": sorted(frozen_stages),
        "environments": {
            name: env.get("kind")
            for name, env in (ck_info.get("environments") or {}).items()
            if isinstance(env, dict)
        },
        "figures": outputs["figure"],
        "documents": outputs["document"],
    }


def _get_out_of_date_reason(s: dict, shared_paths: dict[str, str]) -> str:
    """Why a stage or an item is out of date, in a few words.
    ``shared_paths`` gives an item's paths as its stage writes them."""

    def get_shown_paths(paths: list[str]) -> str:
        shown = []
        for path in paths:
            path = shared_paths.get(path, path)
            # What a person changed, rather than what Calkit made from it
            if path.startswith(".calkit/notebooks/cleaned/"):
                path = path.removeprefix(".calkit/notebooks/cleaned/")
            elif path.startswith(".calkit/env-locks/"):
                path = path.removeprefix(".calkit/env-locks/").split("/")[0]
                path = "environment " + path.removesuffix(".json")
            shown.append(path)
        shown = list(dict.fromkeys(shown))
        if len(shown) > MAX_PATHS_SHOWN:
            n_shown = MAX_PATHS_SHOWN - 1
            shown[n_shown:] = [f"and {len(shown) - n_shown} more"]
        return ", ".join(shown)

    if s["never_run"]:
        return "never run"
    if s["has_no_inputs"]:
        return "runs every time, since it has no inputs"
    why = []
    if s["redefined"]:
        why.append("changed in calkit.yaml")
    if s["modified_inputs"]:
        why.append("modified " + get_shown_paths(s["modified_inputs"]))
    if s["modified_command"]:
        why.append("command changed")
    outputs = dict.fromkeys(s["modified_outputs"] + s["stale_outputs"])
    if not why and outputs:
        why.append("outputs " + get_shown_paths(list(outputs)))
    return "; ".join(why) or "out of date"


def format_project_description(desc: dict) -> str:
    """A project description as a screen of text."""

    def get_label(stage: str, items: list[str]) -> str:
        total = desc["n_items"].get(stage)
        if items == [""]:
            return stage
        if total and len(items) == total:
            return f"{stage} (all {total})"
        if len(items) > 3:
            of_total = f" of {total}" if total else ""
            return f"{stage} ({len(items)}{of_total})"
        return f"{stage} ({', '.join(items)})"

    lines = []
    title = desc["title"] or desc["name"]
    if title:
        lines.append(f"# {title}")
    if desc["description"]:
        lines.append(desc["description"].strip())
    if lines:
        lines.append("")
    questions = desc["questions"]
    lines.append(f"Questions ({len(questions)}):")
    for q in questions:
        signed = [
            k
            for k in ["verification", "validation"]
            if q[k] not in (None, "none")
        ]
        tags = [q["status"]] + [f"{k} {q[k]}" for k in signed]
        lines.append(f"{q['index']}. [{', '.join(tags)}] {q['question']}")
        if q["answer"]:
            lines.append(f"   {q['answer'].strip()}")
        backing = []
        for e in q["evidence"]:
            item = e["path"] + (f":{e['key']}" if e["key"] else "")
            if e["stage"]:
                item += f" ({e['stage']})"
            if e["status"] not in ("ok", "skipped"):
                item += f" [{e['status']}]"
            backing.append(item)
        if backing:
            lines.append(f"   Evidence: {'; '.join(backing)}")
    n_stages = desc["n_stages"]
    lines += ["", f"Pipeline: {n_stages} stage{'s' if n_stages != 1 else ''}"]
    if desc["errors"]:
        lines.append(
            "Couldn't tell what's out of date: "
            + " ".join("; ".join(desc["errors"]).split())
        )
    if desc["out_of_date"]:
        lines.append("Out of date:")
        # An iterated stage's items that are for the same reason, together
        grouped: dict[tuple[str, str], list[str]] = {}
        for name, s in desc["out_of_date"].items():
            stage, _, item = name.partition("@")
            grouped.setdefault((stage, s["reason"]), []).append(item)
        for (stage, reason), items in grouped.items():
            lines.append(f"- {get_label(stage, items)}: {reason}")
        if desc["downstream_of_out_of_date"]:
            downstream: dict[str, list[str]] = {}
            for name in desc["downstream_of_out_of_date"]:
                stage, _, item = name.partition("@")
                downstream.setdefault(stage, []).append(item)
            lines.append(
                "Downstream of those, so also out of date: "
                + ", ".join(get_label(*group) for group in downstream.items())
            )
    if desc["always_run"]:
        lines.append(f"Run every time: {', '.join(desc['always_run'])}")
    if desc["frozen"]:
        lines.append(f"Frozen, so not rerun: {', '.join(desc['frozen'])}")
    if desc["final_outputs"]:
        lines.append(f"Final outputs ({len(desc['final_outputs'])}):")
        for o in desc["final_outputs"]:
            about = [o[k] for k in ["kind", "stage"] if o[k]]
            item = f"- {o['path']}"
            if about:
                item += f" ({', '.join(about)})"
            lines.append(item + (f": {o['title']}" if o["title"] else ""))
    final = {o["path"] for o in desc["final_outputs"]}
    for kind in ["figures", "documents"]:
        items = [
            f"{o['path']} ({o['stage']})"
            for o in desc[kind]
            if o["path"] not in final
        ]
        if items:
            lines.append(f"Other {kind}: {', '.join(items)}")
    if desc["environments"]:
        envs = [f"{n} ({k})" for n, k in desc["environments"].items()]
        lines.append(f"Environments: {', '.join(envs)}")
    lines += [
        "",
        "More: 'calkit show question <n>' for one question in full,"
        " 'calkit status' for the pipeline.",
    ]
    return "\n".join(lines)


@describe_app.command(name="project")
def describe_project(
    wdir: Annotated[
        str, typer.Option("--wdir", help="Project working directory.")
    ] = ".",
    json_output: Annotated[
        bool, typer.Option("--json", help="Output result as JSON.")
    ] = False,
) -> None:
    """Describe the project: its questions and answers with what backs them
    and whether that's current, what's out of date and why, its final
    outputs, i.e., publications, presentations, and outputs no other stage
    uses, and its figures and documents.

    The quickest way into a project, before reading its code.
    """
    if not os.path.isfile(os.path.join(wdir, "calkit.yaml")):
        raise_error(
            f"There's no calkit.yaml in {os.path.abspath(wdir)}; run this "
            "from the project's main folder, or use --wdir"
        )
    from ruamel.yaml import YAMLError

    try:
        desc = get_project_description(wdir=wdir)
    except YAMLError as e:
        raise_error(f"Can't read calkit.yaml: {e}")
    if json_output:
        echo_json(desc)
        return
    typer.echo(format_project_description(desc))


@describe_app.command(name="storage")
def describe_storage(
    json_output: Annotated[
        bool, typer.Option("--json", help="Output result as JSON.")
    ] = False,
) -> None:
    """Describe project's Git and DVC storage.

    Git storage is the project's Git remote, e.g., on GitHub, and DVC storage
    is set in the project's settings on the hub.
    """

    def get_dvc_storage_name(resource: dict | None) -> str:
        if resource is None:
            return "Calkit Hub storage"
        if resource.get("kind") == "hf-bucket":
            return f"Hugging Face bucket {resource['bucket']}"
        if resource.get("kind") == "box-folder":
            return f"Box, connected by {resource['connected_by']}"
        if resource.get("kind") == "s3-bucket":
            read_only = " (read-only)" if resource.get("read_only") else ""
            return f"S3 bucket s3://{resource['bucket']}{read_only}"
        return str(resource["bucket"])

    def get_git_storage_name(url: str | None) -> str | None:
        if url is None:
            return None
        owner_and_name = calkit.get_owner_and_name_from_git_url(url)
        if "github.com" in url and owner_and_name is not None:
            return f"GitHub repo {'/'.join(owner_and_name)}"
        return url

    def format_gb(gb: float) -> str:
        return f"{gb * 1000:.1f} MB" if gb < 1 else f"{gb:.2f} GB"

    project = calkit.detect_project_name()
    try:
        git_url: str | None = calkit.git.get_repo().remote().url
    except Exception:
        git_url = None
    # A token in an HTTPS remote, e.g., ``https://user:token@host``, isn't
    # printed
    if git_url is not None and "://" in git_url:
        scheme, rest = git_url.split("://", 1)
        host_and_path = (
            rest.split("@", 1)[-1] if "@" in rest.split("/")[0] else rest
        )
        git_url = f"{scheme}://{host_and_path}"
    try:
        settings = calkit.hub.get(f"/projects/{project}/storage")
        usage = calkit.hub.get(f"/projects/{project}/storage/usage")
    except Exception as e:
        raise_error(f"Couldn't get storage for {project}: {e}")
    # Reads fall back through earlier storage, then the hub's own
    previous = [get_dvc_storage_name(r) for r in settings["previous"]]
    if settings["dvc"] is not None:
        previous.append(get_dvc_storage_name(None))
    account = usage.get("account")
    git_storage = get_git_storage_name(git_url)
    dvc_storage = get_dvc_storage_name(settings["dvc"])
    desc = {
        "project": project,
        "git": {"storage": git_storage, "url": git_url},
        "dvc": {
            "storage": dvc_storage,
            "previous_storage": previous,
            "hub_used_gb": usage["project_used_gb"],
            "account_hub_used_gb": account["used_gb"] if account else None,
            "account_hub_limit_gb": account["limit_gb"] if account else None,
        },
    }
    if json_output:
        echo_json(desc)
        return
    _echo_description(
        {
            "project": project,
            "git storage": git_storage,
            "dvc storage": dvc_storage,
            "dvc also read from": ", ".join(previous) or None,
            "hub storage used": format_gb(usage["project_used_gb"]),
            "account hub storage used": (
                f"{format_gb(account['used_gb'])} of "
                f"{account['limit_gb']:g} GB"
                if account
                else None
            ),
        }
    )


@describe_app.command(name="schema")
def describe_schema(
    output: Annotated[
        str | None,
        typer.Option(
            "--output",
            "-o",
            help="Path at which to write the schema instead of printing it.",
        ),
    ] = None,
    kit: Annotated[
        bool,
        typer.Option(
            "--kit", help="Print the schema for kit manifests instead."
        ),
    ] = False,
) -> None:
    """Print the JSON schema for calkit.yaml.

    Editors can use this to validate and autocomplete the file. See
    https://docs.calkit.org/calkit-yaml for how to set that up.
    """
    if kit:
        from calkit.kits import generate_schema_json

        txt = generate_schema_json()
    else:
        txt = calkit.schema.generate_json()
    if output is None:
        typer.echo(txt, nl=False)
        return
    os.makedirs(os.path.dirname(output) or ".", exist_ok=True)
    with open(output, "w", encoding="utf-8", newline="\n") as f:
        f.write(txt)
    typer.echo(f"Wrote schema to {output}")


def echo_source_changes(
    changes: calkit.kits.SourceChanges, artifact_path: str
) -> None:
    """Print what changed in a calkit's source project since it was made."""

    def echo_commits(commits: list[tuple[str, str]]) -> None:
        for short_sha, subject in commits[-10:]:
            typer.echo(f"  {short_sha} {subject}")
        if len(commits) > 10:
            typer.echo(f"  and {len(commits) - 10} earlier")

    if not changes.commit_found:
        typer.echo(
            typer.style(
                f"From this project, but commit {changes.commit_sha[:7]} "
                "isn't here; fetch it with 'git fetch --tags'",
                fg="yellow",
            )
        )
        return
    where = (
        f"{changes.n_commits_since} commit"
        + "s" * (changes.n_commits_since != 1)
        + " behind HEAD"
        if changes.in_history
        else "not in this branch's history"
    )
    if changes.in_history and changes.n_commits_since == 0:
        where = "at HEAD"
    typer.echo(
        f"From this project, {where}"
        + (f" (tag {changes.tag_name})" if changes.tag_name else "")
    )
    if changes.artifact_changed:
        typer.echo(
            typer.style(
                f"Newer {artifact_path} here"
                + (", from:" if changes.artifact_commits else ""),
                fg="yellow",
            )
        )
        echo_commits(changes.artifact_commits)
    elif changes.artifact_changed is False:
        typer.echo(f"No newer {artifact_path} here")
    if changes.pipeline_commits:
        n = len(changes.pipeline_commits)
        typer.echo(
            typer.style(
                f"Pipeline changed since, in {n} commit"
                + "s" * (n != 1)
                + ":",
                fg="yellow",
            )
        )
        echo_commits(changes.pipeline_commits)


@describe_app.command(name="connections")
def describe_connections(
    as_json: Annotated[
        bool, typer.Option("--json", help="Print as JSON.")
    ] = False,
) -> None:
    """Describe components and connections between them.

    Lists scripts, notebooks, and documents in pipeline, what each makes
    and uses, and what's shown with no origin defined.
    """
    import calkit.connections

    def describe(node: dict) -> str:
        text = f"{node['kind']} {node['label']}"
        if node.get("parent") in nodes and node["role"] == "output":
            text += f" from {nodes[node['parent']]['label']}"
        elif node.get("origin"):
            text += f" ({node['origin']})"
        return text

    graph = calkit.connections.get_project_graph()
    if as_json:
        echo_json(graph)
        return
    nodes = {node["id"]: node for node in graph["nodes"]}
    made_from: dict[str, list[str]] = {}
    for edge in graph["edges"]:
        made_from.setdefault(edge["target"], []).append(edge["source"])

    for node in graph["nodes"]:
        if node["role"] != "component":
            continue
        systems = [node["system"]] if node.get("system") else []
        systems += [
            s["kind"]
            for s in graph["systems"]
            if node["id"] in s.get("components", [])
        ]
        system = f" ({', '.join(systems)})" if systems else ""
        typer.echo(f"{node['kind']} {node['label']}{system}")
        for src in made_from.get(node["id"], []):
            typer.echo(f"  uses {describe(nodes[src])}")
        for part in graph["nodes"]:
            if part.get("parent") != node["id"]:
                continue
            if part["role"] == "output":
                typer.echo(f"  makes {part['kind']} {part['label']}")
            elif part.get("missing"):
                typer.echo(
                    typer.style(
                        f"  shows {describe(part)}: missing origin", fg="red"
                    )
                )
            elif part["kind"] != "typed-number":
                srcs = ", ".join(
                    describe(nodes[s]) for s in made_from.get(part["id"], [])
                )
                typer.echo(f"  shows {describe(part)} <- {srcs}")
    for node in graph["nodes"]:
        if node["role"] == "source" and node.get("missing"):
            typer.echo(
                typer.style(f"{describe(node)}: missing origin", fg="red")
            )


@describe_app.command(name="file")
def describe_file(
    path: Annotated[str, typer.Argument(help="Path of a file.")],
    as_json: Annotated[
        bool, typer.Option("--json", help="Print as JSON.")
    ] = False,
) -> None:
    """Describe a file, what made it, and whether it's reproducible.

    Says what kind of artifact it is, which stage makes it, whether that's
    up to date, and which inputs have no recorded origin. Reads the kit
    embedded in it, if it has one, so this works for a file shared from
    another project; otherwise, describes it as part of this project.
    """
    import dataclasses

    import calkit.kits
    import calkit.pipeline
    import calkit.provenance

    if os.path.isdir(path):
        raise_error(f"{path} is a folder")
    if not os.path.isfile(path):
        raise_error(f"{path} doesn't exist")
    try:
        kit = calkit.kits.read(path)
    except ValueError as e:
        raise_error(f"Can't read calkit: {e}")
    # A file with a kit is described by it, wherever it is
    if kit is not None:
        manifest = kit.manifest
        # In its source project, what's changed there since matters most,
        # e.g., whether something someone pointed out is already fixed
        try:
            changes = calkit.kits.get_source_changes(kit)
        except Exception as e:
            warn(f"Couldn't compare with this project: {e}", err=as_json)
            changes = None
        if as_json:
            echo_json(
                {
                    "path": path,
                    "calkit": manifest.model_dump(
                        exclude_none=True, by_alias=True
                    ),
                    "calkit_size": len(kit.kit),
                    "artifact_unchanged": kit.artifact_unchanged,
                    "matches_pipeline": kit.matches_pipeline,
                    "this_project": None
                    if changes is None
                    else dataclasses.asdict(changes),
                }
            )
            return
        source = manifest.source
        where = source.name or "project"
        if source.commit_sha:
            where += f" at {source.commit_sha[:7]}"
        remote = source.git_remotes.get("origin") or next(
            iter(source.git_remotes.values()), None
        )
        if remote:
            where += f" ({remote})"
        typer.echo(f"{manifest.artifact.path} from {where}")
        hub_url = calkit.kits.get_hub_file_url(manifest)
        if hub_url:
            typer.echo(f"On hub: {hub_url}")
        typer.echo(f"Made by stage: {manifest.artifact.stage}")
        if not kit.artifact_unchanged:
            typer.echo(typer.style("Modified since kit was created", fg="red"))
        elif kit.matches_pipeline is False:
            typer.echo(
                typer.style("Doesn't match pipeline's output", fg="red")
            )
        else:
            typer.echo("Unchanged since kit was created")
        if not source.up_to_date:
            typer.echo(typer.style("Pipeline was out of date", fg="yellow"))
        if source.uncommitted_paths:
            typer.echo(
                typer.style(
                    "Uncommitted changes: "
                    + ", ".join(source.uncommitted_paths),
                    fg="yellow",
                )
            )
        for gap in manifest.provenance_gaps:
            typer.echo(typer.style(gap.message, fg="yellow"))
        if not manifest.provenance_gaps:
            typer.echo("Provenance defined for all inputs")
        if changes is not None:
            echo_source_changes(changes, manifest.artifact.path)
        left_out = [f for f in manifest.files if not f.included]
        typer.echo(
            f"Calkit: {len(kit.kit) / 1e3:.0f} KB, "
            f"{len(manifest.files) - len(left_out)} file"
            + "s" * (len(manifest.files) - len(left_out) != 1)
            + (f", {len(left_out)} left out" if left_out else "")
        )
        for f in manifest.files:
            mark = " " if f.included else "-"
            typer.echo(f"  {mark} {f.path} ({f.size:,} bytes)")
        if left_out:
            typer.echo(
                "  (- left out; pull or remake after 'calkit open kit')"
            )
        return
    # Otherwise it has to be part of this project
    try:
        rel_path = pathlib.Path(os.path.relpath(path)).as_posix()
    except ValueError:
        rel_path = "../"
    if not os.path.isfile("calkit.yaml") or rel_path.startswith("../"):
        raise_error(f"{path} has no kit and isn't in a Calkit project here")
    ck_info = calkit.load_calkit_info()
    found = calkit.provenance.find_artifact(ck_info, rel_path)
    kind, artifact = found if found is not None else (None, {})
    stage = calkit.pipeline.get_stage_for_output(rel_path, ck_info)
    stale_stages = None
    if stage is not None:
        status = calkit.pipeline.get_status(ck_info=ck_info, targets=[stage])
        if status.errors:
            raise_error("Pipeline checks failed: " + "; ".join(status.errors))
        stale_stages = status.stale_stage_names
    gaps = calkit.provenance.find_project_provenance_gaps(
        [rel_path], ck_info=ck_info
    )
    if as_json:
        echo_json(
            {
                "path": rel_path,
                "calkit": None,
                "kind": kind,
                "title": artifact.get("title"),
                "stage": stage,
                "up_to_date": None
                if stale_stages is None
                else not stale_stages,
                "imported_from": artifact.get("imported_from"),
                "created_by": artifact.get("created_by"),
                "provenance_gaps": [
                    {
                        "path": g.path,
                        "unchecked": g.unchecked,
                        "message": str(g),
                    }
                    for g in gaps
                ],
            }
        )
        return
    title = artifact.get("title")
    if kind is not None:
        name = kind.removesuffix("s") if kind != "misc" else "file"
        typer.echo(f"{rel_path}: {name}" + (f" '{title}'" if title else ""))
    else:
        typer.echo(f"{rel_path}: not declared in calkit.yaml")
    if stage is not None:
        typer.echo(f"Made by stage: {stage}")
        if stale_stages:
            typer.echo(
                typer.style(
                    "Out of date: " + ", ".join(stale_stages), fg="yellow"
                )
            )
        else:
            typer.echo("Up to date")
    elif artifact.get("imported_from"):
        typer.echo(f"Imported from: {artifact['imported_from']}")
    elif artifact.get("created_by"):
        typer.echo(f"Created by: {artifact['created_by']}")
    for project_gap in gaps:
        typer.echo(typer.style(str(project_gap), fg="yellow"))
    if not gaps:
        typer.echo("Provenance defined for all inputs")
    if stage is not None:
        typer.echo(f"No kit; to share with one: calkit new kit {rel_path}")
