"""CLI for describing things."""

from __future__ import annotations

import json
import os
import pathlib
import posixpath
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


def _describe_input(inp: dict) -> str:
    """An input of a stage, with where it came from and its state."""
    notes = []
    if inp["stage"] is not None:
        notes.append(f"from stage {inp['stage']}")
        if inp["copied_from"]:
            notes.append(
                f"copied from {inp['copied_from']} by stage "
                f"{inp['copy_stage']}"
            )
    elif inp["origin"]:
        url = inp["origin_url"]
        notes.append(
            inp["origin"]
            + (f" ({url})" if url and url not in inp["origin"] else "")
        )
    for gap in inp["gaps"]:
        what = (
            "imported from somewhere that can't be checked"
            if gap["unchecked"]
            else "origin not defined"
        )
        notes.append(
            what
            + (f" for {gap['path']}" if gap["path"] != inp["path"] else "")
        )
    if inp["removed"]:
        notes.append("no longer an input")
    elif inp["new"]:
        notes.append("new since last run")
    elif not inp["exists"]:
        notes.append("missing")
    elif not inp["on_disk"]:
        notes.append("not pulled")
    elif inp["modified"]:
        notes.append("modified")
    return str(inp["path"]) + (": " + "; ".join(notes) if notes else "")


def _get_stage_state(stage: dict) -> list[str]:
    """What's wrong with a stage, if anything, in its own words."""
    status = stage["status"]
    if status is None:
        return []
    name = stage["name"]
    lines = []
    if stage["frozen_changes"] is not None:
        changed = ", ".join(stage["frozen_changes"])
        lines.append(
            "Frozen: inputs changed since its outputs were made"
            + (f" ({changed})" if changed else "")
            + f"; only `calkit run {name.split('@')[0]} --force` "
            "remakes them"
        )
    if status.get("status") == "not-run":
        lines.append(f"Out of date: stage {name} not run")
    elif status.get("status") == "stale":
        new = {i["path"] for i in stage["inputs"] if i["new"]}
        reasons = [
            f"{p} new since last run" if p in new else f"{p} modified"
            for p in status.get("modified_inputs") or []
        ]
        if status.get("modified_command"):
            reasons.append("command modified")
        reasons += [
            f"{p} modified outside pipeline"
            for p in status.get("modified_outputs") or []
        ]
        if reasons:
            lines.append("Out of date: " + ", ".join(reasons))
        if stage["missing"]:
            lines.append(
                "Missing: "
                + ", ".join(stage["missing"])
                + ("" if reasons else "; `calkit pull` may be all it needs")
            )
        if not reasons and not stage["missing"]:
            lines.append("Out of date")
    elif stage["missing"]:
        lines.append(
            "Missing: "
            + ", ".join(stage["missing"])
            + "; `calkit pull` may be all it needs"
        )
    if stage["waiting_on"]:
        lines.append(
            "Out of date: waiting on " + ", ".join(stage["waiting_on"])
        )
    if stage["after_frozen"]:
        lines.append(
            "Out of date: made from outputs of frozen stage"
            + ("s " if len(stage["after_frozen"]) > 1 else " ")
            + ", ".join(stage["after_frozen"])
            + ", which `calkit run` won't remake without --force"
        )
    return lines


def _get_last_run_text(stage: dict) -> str | None:
    """When, where, and at which commit a stage last ran."""
    run = stage["last_run"]
    if run is None:
        if (stage["status"] or {}).get("status") == "not-run":
            return None
        if stage["frozen"]:
            return "not recorded; frozen, so `calkit run` skips it"
        return "not recorded"
    system = run.get("system") or {}
    agent = run.get("agent")
    if isinstance(agent, dict):
        agent = agent.get("name")
    start = str(run.get("start_time") or "")[:16].replace("T", " ")
    parts = [
        f"{start} UTC" if start else "",
        " ".join(str(system[k]) for k in ("os", "machine") if system.get(k)),
        f"after commit {run['git_rev'][:7]}" if run.get("git_rev") else "",
        f"by {agent}" if agent else "",
    ]
    return ", ".join(p for p in parts if p)


def _get_environment_text(env: dict) -> str:
    """A stage's environment, with its spec and lock."""
    if env["name"] == "_system":
        return "_system, i.e., this machine as is"
    details = ", ".join(e for e in (env["kind"], env["path"]) if e)
    text = str(env["name"]) + (f" ({details})" if details else "")
    if env["lock_path"]:
        text += f", locked in {env['lock_path']}"
    return text


def _echo_stages(stages: list[dict], show_all: bool = False) -> None:
    """The stages behind a file, nearest first: its own with its inputs, and
    the rest in a line each, unless ``show_all``.
    """
    for stage in stages if show_all else stages[:1]:
        lines = [
            typer.style(f"Stage {stage['name']}", bold=True)
            + (f" ({stage['kind']})" if stage["kind"] else "")
        ]
        lines.append("  Makes: " + ", ".join(stage["makes"]))
        if stage["source"]:
            lines.append(f"  Source: {stage['source']}")
        if stage["command"]:
            lines.append(f"  Command: {stage['command']}")
        if stage["message"]:
            lines.append(f"  Step: {stage['message']}")
        for env in stage["environments"]:
            lines.append("  Environment: " + _get_environment_text(env))
        last_run = _get_last_run_text(stage)
        if last_run:
            lines.append(f"  Last run: {last_run}")
        # The file's own stage's state is said first, with the file
        if stage["depth"]:
            lines += [f"  {line}" for line in _get_stage_state(stage)]
        lines.append("  Inputs:" if stage["inputs"] else "  Inputs: none")
        lines += [f"    {_describe_input(inp)}" for inp in stage["inputs"]]
        typer.echo("\n" + "\n".join(lines))
    if not show_all and len(stages) > 1:
        typer.echo("\nStages upstream (add --all to describe them):")
        for stage in stages[1:]:
            state = "; ".join(_get_stage_state(stage))
            typer.echo(f"  {stage['name']}" + (f": {state}" if state else ""))


@describe_app.command(name="file")
def describe_file(
    path: Annotated[str, typer.Argument(help="Path of a file.")],
    key: Annotated[
        str | None,
        typer.Option(
            "--key",
            "-k",
            help="Describe one value in a results file, dotted as a "
            "question's evidence writes it, e.g., `fit.rmse`, or one a "
            "notebook's cells save.",
        ),
    ] = None,
    show_all: Annotated[
        bool,
        typer.Option(
            "--all",
            "-a",
            help="Describe every stage behind it, not only the one making it.",
        ),
    ] = False,
    as_json: Annotated[
        bool, typer.Option("--json", help="Print as JSON.")
    ] = False,
) -> None:
    """Describe a file, or a value in it, how it was made, and whether it's
    reproducible.

    Says what kind of artifact it is, which stage makes it, whether that's
    up to date, and if not, why, and which inputs have no recorded origin.
    Then describes the stage that makes it: its source or command,
    environment, last run, and inputs. Stages upstream, nearest first, back
    to raw data and imports, are listed, or with --all, described too.

    Reads the kit embedded in it, if it has one, so this works for a file
    shared from another project; otherwise, describes it as part of this
    project.
    """
    import dataclasses

    import calkit.kits
    import calkit.pipeline
    import calkit.provenance
    import calkit.results

    # What isn't here can still be described if it's part of this project,
    # e.g., an output that isn't pulled
    try:
        kit = calkit.kits.read(path) if os.path.isfile(path) else None
    except ValueError as e:
        raise_error(f"Can't read calkit: {e}")
    if kit is not None and key is not None:
        raise_error(f"{path} has a kit, so it has no values to describe")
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
    # Otherwise it has to be part of this project, i.e., the nearest folder
    # up with a calkit.yaml, whose pipeline names paths relative to it
    missing = (
        f"{path} is a folder"
        if os.path.isdir(path)
        else f"{path} doesn't exist"
    )
    root = os.getcwd()
    while not os.path.isfile(os.path.join(root, "calkit.yaml")):
        if os.path.dirname(root) == root:
            raise_error(
                f"{path} has no kit and isn't in a Calkit project here"
                if os.path.isfile(path)
                else missing
            )
        root = os.path.dirname(root)

    def get_rel_path(full_path: str, folder: str) -> str:
        try:
            return pathlib.Path(os.path.relpath(full_path, folder)).as_posix()
        except ValueError:
            # E.g., on another drive
            return "../"

    rel_path = get_rel_path(os.path.abspath(path), root)
    if rel_path.startswith("../"):
        # Named through a link, e.g., /tmp on a Mac
        full_path = os.path.abspath(path)
        rel_path = get_rel_path(
            os.path.join(
                os.path.realpath(os.path.dirname(full_path)),
                os.path.basename(full_path),
            ),
            os.path.realpath(root),
        )
    if rel_path == ".." or rel_path.startswith("../"):
        raise_error(
            f"{path} has no kit and isn't in a Calkit project here"
            if os.path.isfile(path)
            else missing
        )
    ck_info = calkit.load_calkit_info(wdir=root)
    found = calkit.provenance.find_artifact(ck_info, rel_path)
    kind, artifact = found if found is not None else (None, {})
    try:
        stage_runs = calkit.read_stage_runs(root)
    except ValueError:
        warn(
            "Couldn't read .calkit/stage-runs.json, so last runs aren't "
            "shown; see 'calkit check stage-runs'",
            err=True,
        )
        stage_runs = {}
    stage = calkit.pipeline.get_stage_for_output(rel_path, ck_info)
    try:
        pipeline = calkit.pipeline.get_summary(
            root, env_targets=[stage] if stage is not None else None
        )
    except Exception as e:
        raise_error(f"Pipeline checks failed: {e}")
    args = calkit.provenance.get_checkout_args(root, pipeline)
    frozen_changes = pipeline["frozen_changes"]
    # Statuses read while that failed would all say up to date
    if pipeline["error"]:
        warn(
            f"Couldn't check whether it's up to date: {pipeline['error']}",
            err=True,
        )
        args |= {"stage_statuses": {}, "frozen": set()}
        frozen_changes = None
    chain = calkit.provenance.get_provenance_chain(
        rel_path,
        key=key,
        stage_runs=stage_runs,
        frozen_changes=frozen_changes,
        **args,
    )
    if chain["stage"] is None and stage is None and not chain["origin"]:
        if os.path.isdir(os.path.join(root, rel_path)) or not chain["exists"]:
            raise_error(missing)
    if key is not None and chain["value_error"] and chain["on_disk"]:
        # Saying which keys there are, as 'calkit show result' does
        try:
            calkit.results.read_result(
                os.path.relpath(os.path.join(root, chain["path"])),
                keys=[key],
            )
        except Exception as e:
            raise_error(str(e))
        raise_error(chain["value_error"])
    gaps = calkit.provenance.find_project_provenance_gaps(
        [rel_path], wdir=root, ck_info=ck_info
    )
    if as_json:
        echo_json(
            chain
            | {
                "path": rel_path,
                "value_path": chain["path"] if key is not None else None,
                "calkit": None,
                "kind": kind,
                "title": artifact.get("title"),
                "stage": stage or chain["stage"],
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
                "status_error": pipeline["error"],
            }
        )
        return
    title = artifact.get("title")
    if kind is not None:
        name = kind.removesuffix("s") if kind != "misc" else "file"
        typer.echo(f"{rel_path}: {name}" + (f" '{title}'" if title else ""))
    else:
        typer.echo(f"{rel_path}: not declared in calkit.yaml")
    if key is not None:
        saved_in = (
            f" (saved in {chain['path']})"
            if posixpath.normpath(chain["path"]) != rel_path
            else ""
        )
        typer.echo(
            f"{key}: {chain['value_error']}"
            if chain["value_error"]
            else f"{key} = {json.dumps(chain['value'])}{saved_in}"
        )
    if stage is not None or chain["stage"] is not None:
        typer.echo(f"Made by stage: {stage or chain['stage']}")
        if chain["copied_from"]:
            typer.echo(f"Copied from: {chain['copied_from']}")
        own = chain["stages"][0] if chain["stages"] else None
        if chain["up_to_date"]:
            typer.echo("Up to date")
            # Current, but not here, e.g., a frozen stage's that isn't pulled
            for line in _get_stage_state(own) if own is not None else []:
                typer.echo(typer.style(line, fg="yellow"))
        elif chain["up_to_date"] is None:
            typer.echo(typer.style("Status unknown", fg="yellow"))
        else:
            state = _get_stage_state(own) if own is not None else []
            if not state and chain["copy_stage"]:
                state = [f"Out of date: stage {chain['copy_stage']}"]
            for line in state or ["Out of date"]:
                typer.echo(typer.style(line, fg="yellow"))
    elif artifact.get("imported_from"):
        typer.echo(f"Imported from: {artifact['imported_from']}")
    elif artifact.get("created_by"):
        typer.echo(f"Created by: {artifact['created_by']}")
    elif chain["origin"]:
        url = chain["origin_url"]
        typer.echo(
            chain["origin"]
            + (f" ({url})" if url and url not in chain["origin"] else "")
        )
    if chain["source_of"]:
        typer.echo("Source of stage: " + ", ".join(chain["source_of"]))
    readers = [
        s for s in chain["input_to_stages"] if s not in chain["source_of"]
    ]
    if readers and not chain["stages"]:
        typer.echo("Read by stage: " + ", ".join(readers))
    for project_gap in gaps:
        typer.echo(typer.style(str(project_gap), fg="yellow"))
    if not gaps:
        typer.echo("Provenance defined for all inputs")
    if stage is not None and os.path.isfile(os.path.join(root, rel_path)):
        typer.echo(f"No kit; to share with one: calkit new kit {rel_path}")
    _echo_stages(chain["stages"], show_all=show_all)
