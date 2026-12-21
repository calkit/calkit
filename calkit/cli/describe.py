"""CLI for describing things."""

from __future__ import annotations

import os
import pathlib
from typing import TYPE_CHECKING, Annotated, Any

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


@describe_app.command(name="project|proj")
def describe_project(
    as_json: Annotated[
        bool, typer.Option("--json", help="Print as JSON.")
    ] = False,
) -> None:
    """Give an overview of the project: what it is, and how many of each
    kind of thing it has, e.g., figures, values, documents, and stages.

    Each kind is listed with 'calkit list <kind>'. Whether the pipeline is
    up to date is 'calkit status'.
    """
    import calkit.entities
    import calkit.pipeline
    import calkit.results
    import calkit.tables
    from calkit.questions import check_questions

    if not os.path.isfile("calkit.yaml"):
        raise_error("No calkit.yaml here")
    ck_info = calkit.load_calkit_info()
    try:
        entities = calkit.entities.get_entities(ck_info)
    except ValueError as e:
        warn(str(e), err=as_json)
        entities = {}

    def count_named(entries: list[dict]) -> dict:
        return {
            "count": len(entries),
            "named": sum(1 for e in entries if e.get("name")),
        }

    def declared(section: str) -> list:
        return [o for o in ck_info.get(section) or [] if o]

    figures = calkit.pipeline.list_artifacts("figures", ck_info=ck_info)
    results = calkit.pipeline.list_artifacts(
        "results",
        ck_info=ck_info,
        pending_extensions=calkit.results.EXTENSIONS,
    )
    datasets = calkit.pipeline.list_artifacts("datasets", ck_info=ck_info)
    tables = calkit.tables.list_tables(ck_info=ck_info)
    questions = check_questions(
        ck_info=ck_info,
        check_pipeline=False,
        check_history=False,
        check_changes=False,
    ).questions
    stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    desc: dict[str, Any] = {
        "name": ck_info.get("name") or os.path.basename(os.getcwd()),
        "title": ck_info.get("title"),
        "description": ck_info.get("description"),
        "figures": count_named(figures),
        "tables": count_named(tables),
        # Declared, rather than every results file found
        "results": count_named([r for r in results if not r["detected"]]),
        "values": len(entities.get("value", {})),
        "datasets": count_named(datasets),
        "documents": {
            "publications": len(declared("publications")),
            "presentations": len(declared("presentations")),
            "documents": len(declared("documents")),
        },
        "notebooks": len(declared("notebooks")),
        "stages": len(stages),
        "environments": len(ck_info.get("environments") or {}),
        "questions": {
            "count": len(questions),
            "answered": sum(1 for q in questions if q.answered),
        },
        "references": len(declared("references")),
        "subprojects": len(declared("subprojects")),
    }
    if as_json:
        echo_json(desc)
        return

    def plural(n: int, noun: str) -> str:
        return f"{n} {noun}" + ("s" if n != 1 else "")

    def with_named(counts: dict) -> str:
        named = f", {counts['named']} named" if counts["named"] else ""
        return f"{counts['count']}{named}"

    title = f": {desc['title']}" if desc["title"] else ""
    typer.echo(f"{desc['name']}{title}")
    if desc["description"]:
        typer.echo(desc["description"])
    typer.echo("")
    docs = desc["documents"]
    rows = {
        "Figures": with_named(desc["figures"]),
        "Tables": with_named(desc["tables"]),
        "Results": with_named(desc["results"]),
        "Named values": desc["values"],
        "Datasets": with_named(desc["datasets"]),
        "Documents": f"{sum(docs.values())} ("
        + ", ".join(
            plural(n, kind.removesuffix("s")) for kind, n in docs.items() if n
        )
        + ")"
        if sum(docs.values())
        else 0,
        "Notebooks": desc["notebooks"],
        "Pipeline stages": desc["stages"],
        "Environments": desc["environments"],
        "Questions": f"{desc['questions']['count']}, "
        f"{desc['questions']['answered']} answered"
        if desc["questions"]["count"]
        else 0,
        "References": desc["references"],
        "Subprojects": desc["subprojects"],
    }
    width = max(len(label) for label in rows)
    for label, val in rows.items():
        typer.echo(f"{label + ':':<{width + 1}} {val}")
    typer.echo("")
    typer.echo(
        "List each with 'calkit list <kind>', e.g., 'calkit list figures'; "
        "see what's out of date with 'calkit status'"
    )


def _describe_entity(kind: str, ref: str, as_json: bool) -> None:
    """Describe a figure, table, result, or value by its name, or by its
    path if it has none, then the file it's in, as 'describe file' does.
    """
    import calkit.entities
    import calkit.pipeline
    from calkit.questions import read_evidence_file, resolve_key

    ck_info = calkit.load_calkit_info()
    try:
        registry = calkit.entities.get_entities(ck_info)
    except ValueError as e:
        raise_error(str(e))
    entities = registry.get(kind, {})
    # A result with a key is a value too, shown by its name alone
    entity = (
        calkit.entities.get_value(registry, ref)
        if kind == "value"
        else entities.get(ref)
    )
    if entity is None and kind == "value":
        keyed = {n for n, e in registry.get("result", {}).items() if e.key}
        known = ", ".join(sorted({*entities, *keyed})) or "none"
        raise_error(f"No value named {ref} (named values: {known})")
    if entity is None:
        entity = next((e for e in entities.values() if e.path == ref), None)
    path = entity.path if entity is not None else ref
    desc: dict = {
        "kind": kind,
        "name": entity.name if entity else None,
        "path": path,
        "key": entity.key if entity else None,
        "title": entity.title if entity else None,
        "description": entity.description if entity else None,
        "declared_in": entity.declared_in if entity else None,
    }
    if kind == "value" and entity is not None:
        try:
            desc["value"] = resolve_key(
                read_evidence_file(path), entity.key or ""
            )
        except Exception as e:
            desc["value"] = None
            desc["problem"] = f"Can't read it yet: {e}"
    if as_json:
        try:
            (annotated,) = calkit.pipeline.annotate_artifacts(
                [dict(desc)], ck_info=ck_info, status=True
            )
        except RuntimeError as e:
            raise_error(f"Failed to determine status: {e}")
        echo_json(annotated)
        return
    _echo_description(desc)
    if os.path.isfile(path):
        typer.echo("")
        describe_file(path)
    elif entity is None:
        raise_error(
            f"No {kind} named {ref}, and {ref} doesn't exist; see "
            f"'calkit list {kind}s'"
        )


@describe_app.command(name="figure|fig")
def describe_figure(
    ref: Annotated[str, typer.Argument(help="Name or path of a figure.")],
    as_json: Annotated[
        bool, typer.Option("--json", help="Print as JSON.")
    ] = False,
) -> None:
    """Describe a figure, what made it, and whether it's reproducible."""
    _describe_entity("figure", ref, as_json)


@describe_app.command(name="table|tbl")
def describe_table(
    ref: Annotated[str, typer.Argument(help="Name or path of a table.")],
    as_json: Annotated[
        bool, typer.Option("--json", help="Print as JSON.")
    ] = False,
) -> None:
    """Describe a table, what made it, and whether it's reproducible."""
    _describe_entity("table", ref, as_json)


@describe_app.command(name="result|res")
def describe_result(
    ref: Annotated[str, typer.Argument(help="Name or path of a result.")],
    as_json: Annotated[
        bool, typer.Option("--json", help="Print as JSON.")
    ] = False,
) -> None:
    """Describe a result, what made it, and whether it's reproducible."""
    _describe_entity("result", ref, as_json)


@describe_app.command(name="value|val")
def describe_value(
    name: Annotated[str, typer.Argument(help="Name of a value.")],
    as_json: Annotated[
        bool, typer.Option("--json", help="Print as JSON.")
    ] = False,
) -> None:
    """Describe a value calkit.yaml names: what it is now, where it's
    read from, what made it, and whether it's reproducible.
    """
    _describe_entity("value", name, as_json)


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
        # Or named on a stage's output
        import calkit.entities

        entity = next(
            (
                e
                for kind_name in ("figure", "table", "result", "dataset")
                for e in [
                    calkit.entities.get_by_path(ck_info, kind_name).get(
                        rel_path
                    )
                ]
                if e is not None
            ),
            None,
        )
        if entity is not None:
            title = f" '{entity.title}'" if entity.title else ""
            typer.echo(f"{rel_path}: {entity.kind} {entity.name}{title}")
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
