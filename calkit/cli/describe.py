"""CLI for describing things."""

from __future__ import annotations

import os
from typing import Annotated

import typer

import calkit
from calkit.cli import AliasGroup, echo_json, raise_error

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


def get_final_outputs(ck_info: dict, wdir: str = ".") -> list[dict]:
    """What a project makes for the world: its publications and
    presentations, then the pipeline outputs no other stage uses.
    """
    import fnmatch
    import posixpath
    import re

    import calkit.dvc

    def overlaps(a: str, b: str) -> bool:
        """Whether two paths are the same, or one is in the other, where an
        iterated stage's has ``*`` in place of its items' values."""
        return all(
            fnmatch.fnmatchcase(x, y) or fnmatch.fnmatchcase(y, x)
            for x, y in zip(a.split("/"), b.split("/"))
        )

    def get_path(item: object) -> str | None:
        if isinstance(item, dict) and "path" not in item:
            # As in dvc.yaml, where a path with options is the only key
            item = next(iter(item), None)
        path = item.get("path") if isinstance(item, dict) else item
        return path if isinstance(path, str) else None

    # The compiled pipeline has what's generated, e.g., a LaTeX stage's PDF
    makers: dict[str, str] = {}
    used: set[str] = set()
    stages = calkit.dvc.read_pipeline(wdir).get("stages") or {}
    for name, stage in stages.items():
        stage = stage.get("do") or stage
        for key in ("deps", "outs"):
            for item in stage.get(key) or []:
                path = get_path(item)
                if path is None:
                    continue
                path = posixpath.normpath(
                    posixpath.join(stage.get("wdir") or "", path)
                )
                if key == "outs":
                    # As written in calkit.yaml, e.g., raw/{case}
                    path = re.sub(r"\$\{(?:\w+\.)*(\w+)\}", r"{\1}", path)
                    makers[path] = name
                else:
                    used.add(re.sub(r"\$\{[^}]*\}", "*", path))
    outputs: dict[str, dict] = {}
    for kind in ("publication", "presentation"):
        for item in ck_info.get(f"{kind}s") or []:
            path = get_path(item) if isinstance(item, dict) else None
            if path is not None:
                outputs[path] = {
                    "path": path,
                    "kind": kind,
                    "title": item.get("title"),
                    "stage": makers.get(path) or item.get("stage"),
                }
    for path, name in makers.items():
        # Including through a folder it's in, or one that it is
        pattern = re.sub(r"\{\w+\}", "*", path)
        is_used = any(overlaps(pattern, u) for u in used)
        if is_used or path in outputs or path.startswith(".calkit/"):
            continue
        ext = os.path.splitext(path)[1].lower()
        output_kind = (
            "figure"
            if ext in FIGURE_EXTS
            else "document"
            if ext in DOCUMENT_EXTS
            else None
        )
        outputs[path] = {
            "path": path,
            "kind": output_kind,
            "title": None,
            "stage": name,
        }
    return list(outputs.values())


def get_project_description(wdir: str = ".") -> dict:
    """What a project asks, what it answers and how current that is, and
    what its pipeline makes, in one pass over the pipeline's status.
    """
    import calkit.dvc
    from calkit.pipeline import (
        frozen_tainted_stage_names,
        get_downstream_stage_names,
        get_iteration_items,
        get_status,
    )
    from calkit.questions import check_questions, render_question

    ck_info = calkit.load_calkit_info(wdir=wdir)
    stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    # Ask DVC once, for both the stale stages and the questions' check
    out_of_date: dict[str, dict] = {}
    n_items: dict[str, int] = {}
    stale: set[str] = set()
    frozen: set[str] = set()
    if stages:
        try:
            status = get_status(
                ck_info=ck_info,
                wdir=wdir,
                check_environments=False,
                clean_notebooks=False,
                compile_to_dvc=False,
            )
            locked = calkit.dvc.read_lock_stages(wdir)
            for name, s in status.stale_stages.items():
                out_of_date[name] = {
                    "never_run": name not in locked,
                    "modified_inputs": s.modified_inputs,
                    "modified_command": s.modified_command,
                    "stale_outputs": s.stale_outputs,
                }
            stale = get_downstream_stage_names(
                {n.split("@")[0] for n in out_of_date}, wdir=wdir
            )
            frozen = frozen_tainted_stage_names(ck_info=ck_info, wdir=wdir)
        except Exception:
            pass
    for name, stage in stages.items():
        if isinstance(stage, dict) and stage.get("iterate_over"):
            n_items[name] = len(
                get_iteration_items(stage, params=ck_info.get("parameters"))
            )
    checked = check_questions(
        ck_info=ck_info,
        wdir=wdir,
        stale_stages=stale,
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
                "status": q.status,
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
    outputs: dict[str, list[dict]] = {"figures": [], "documents": []}
    for name, stage in stages.items():
        if not isinstance(stage, dict):
            continue
        for out in stage.get("outputs") or []:
            path = out.get("path") if isinstance(out, dict) else out
            if not isinstance(path, str):
                continue
            ext = os.path.splitext(path)[1].lower()
            kind = (
                "figures"
                if ext in FIGURE_EXTS
                else "documents"
                if ext in DOCUMENT_EXTS
                else None
            )
            if kind:
                outputs[kind].append({"path": path, "stage": name})
    return {
        "name": ck_info.get("name"),
        "title": ck_info.get("title"),
        "description": ck_info.get("description"),
        "n_questions": len(questions),
        "questions": questions,
        "final_outputs": get_final_outputs(ck_info, wdir=wdir),
        "n_stages": len(stages),
        "n_items": n_items,
        "out_of_date": out_of_date,
        "downstream_of_out_of_date": sorted(
            stale - {n.split("@")[0] for n in out_of_date}
        ),
        "environments": {
            name: env.get("kind")
            for name, env in (ck_info.get("environments") or {}).items()
            if isinstance(env, dict)
        },
        **outputs,
    }


def format_project_description(desc: dict) -> str:
    """A project description as a screen of text."""

    def get_shown_path(path: str) -> str:
        # What a person changed, rather than what Calkit made from it
        for prefix, label in [
            (".calkit/notebooks/cleaned/", ""),
            (".calkit/env-locks/", "environment "),
        ]:
            if path.startswith(prefix):
                path = path.removeprefix(prefix)
                return label + (path.split("/")[0] if label else path)
        return path

    def get_reason(s: dict) -> str:
        if s["never_run"]:
            return "never run"
        why = []
        if s["modified_inputs"]:
            paths = [get_shown_path(p) for p in s["modified_inputs"]]
            why.append("modified " + ", ".join(dict.fromkeys(paths)))
        if s["modified_command"]:
            why.append("command changed")
        if not why and s["stale_outputs"]:
            why.append("outputs " + ", ".join(s["stale_outputs"]))
        return "; ".join(why) or "out of date"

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
    lines += ["", f"Pipeline: {desc['n_stages']} stages"]
    if desc["out_of_date"]:
        lines.append("Out of date:")
        # An iterated stage's items that are for the same reason, together
        grouped: dict[tuple[str, str], list[str]] = {}
        for name, s in desc["out_of_date"].items():
            stage, _, item = name.partition("@")
            grouped.setdefault((stage, get_reason(s)), []).append(item)
        for (stage, reason), items in grouped.items():
            total = desc["n_items"].get(stage)
            if total and len(items) == total:
                stage += f" (all {total})"
            elif len(items) > 3:
                stage += f" ({len(items)} of {total})"
            elif items != [""]:
                stage += f" ({', '.join(items)})"
            lines.append(f"- {stage}: {reason}")
        if desc["downstream_of_out_of_date"]:
            lines.append(
                "Downstream of those, so also out of date: "
                + ", ".join(desc["downstream_of_out_of_date"])
            )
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
    desc = get_project_description(wdir=wdir)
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
) -> None:
    """Print the JSON schema for calkit.yaml.

    Editors can use this to validate and autocomplete the file. See
    https://docs.calkit.org/calkit-yaml for how to set that up.
    """
    txt = calkit.schema.generate_json()
    if output is None:
        typer.echo(txt, nl=False)
        return
    os.makedirs(os.path.dirname(output) or ".", exist_ok=True)
    with open(output, "w", encoding="utf-8", newline="\n") as f:
        f.write(txt)
    typer.echo(f"Wrote schema to {output}")
