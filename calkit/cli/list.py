"""CLI for listing objects."""

from __future__ import annotations

from typing import Annotated, Literal

import typer

import calkit
from calkit.cli import AliasGroup, echo_json, raise_error, warn

list_app = typer.Typer(cls=AliasGroup, no_args_is_help=True)


def _echo_object(obj: dict) -> None:
    """Print a single object in the human-readable YAML-ish listing format."""
    # Copy so popping 'path' doesn't mutate the caller's dict.
    obj = dict(obj)
    path = obj.pop("path", None)
    typer.echo(f"- path: {path}")
    for k, v in obj.items():
        if isinstance(v, dict):
            typer.echo(f"    {k}:")
            for k1, v1 in v.items():
                typer.echo(f"      {k1}: {v1}")
        elif isinstance(v, list):
            typer.echo(f"    {k}:")
            for item in v:
                if isinstance(item, dict):
                    for n, (k1, v1) in enumerate(item.items()):
                        if n == 0:
                            typer.echo(f"      - {k1}: {v1}")
                        else:
                            typer.echo(f"        {k1}: {v1}")
                else:
                    typer.echo(f"        - {item}")
        else:
            typer.echo(f"  {k}: {v}")


def _list_objects(
    kind: Literal[
        "notebooks",
        "datasets",
        "figures",
        "references",
        "publications",
        "misc",
    ],
    json_output: bool = False,
):
    """List objects."""
    ck_info = calkit.load_calkit_info()
    objs = ck_info.get(kind, []) or []
    if json_output:
        echo_json(objs)
        return
    for obj in objs:
        _echo_object(obj)


def _list_artifacts(
    kind: Literal["figures", "datasets", "results", "presentations"],
    json_output: bool,
    declared_only: bool,
    status: bool = False,
):
    """List figures or datasets, optionally including auto-detected ones.

    By default, artifacts declared in ``calkit.yaml`` are merged with any
    auto-detected from the project's files; ``--declared-only`` returns just the
    declared ones. Each entry carries a ``detected`` flag so callers can tell
    declared and auto-detected artifacts apart, and with ``status``, the
    stage that writes it and whether that stage is up to date.
    """
    import calkit.pipeline
    import calkit.results

    # Which stage writes each one is read from calkit.yaml and costs
    # nothing; whether it's current needs DVC, so it's asked for
    try:
        result = calkit.pipeline.list_artifacts(
            kind,
            declared_only=declared_only,
            status=status,
            pending_extensions=(
                calkit.results.EXTENSIONS if kind == "results" else None
            ),
        )
    except RuntimeError as e:
        raise_error(f"Failed to determine status: {e}")
    if json_output:
        echo_json(result)
        return
    for obj in result:
        _echo_object(obj)


@list_app.command(name="notebooks|nb")
def list_notebooks(
    json_output: Annotated[
        bool, typer.Option("--json", help="Output result as JSON.")
    ] = False,
):
    """List notebooks in the project."""
    _list_objects("notebooks", json_output)


@list_app.command(name="figures|figs")
def list_figures(
    json_output: Annotated[
        bool, typer.Option("--json", help="Output result as JSON.")
    ] = False,
    declared_only: Annotated[
        bool,
        typer.Option(
            "--declared-only",
            help=(
                "Only list figures declared in calkit.yaml; "
                "skip auto-detection."
            ),
        ),
    ] = False,
):
    """List figures in the project."""
    _list_artifacts("figures", json_output, declared_only)


@list_app.command(name="datasets")
def list_datasets(
    json_output: Annotated[
        bool, typer.Option("--json", help="Output result as JSON.")
    ] = False,
    declared_only: Annotated[
        bool,
        typer.Option(
            "--declared-only",
            help=(
                "Only list datasets declared in calkit.yaml; "
                "skip auto-detection."
            ),
        ),
    ] = False,
):
    """List datasets in the project."""
    _list_artifacts("datasets", json_output, declared_only)


@list_app.command(name="results")
def list_results(
    json_output: Annotated[
        bool, typer.Option("--json", help="Output result as JSON.")
    ] = False,
    declared_only: Annotated[
        bool,
        typer.Option(
            "--declared-only",
            help=(
                "Only list results declared in calkit.yaml; "
                "skip auto-detection."
            ),
        ),
    ] = False,
    status: Annotated[
        bool,
        typer.Option(
            "--status",
            "-s",
            help="Also say whether each result's stage is up to date.",
        ),
    ] = False,
):
    """List results in the project.

    A declared result, in calkit.yaml's results or as a stage output of
    'kind: result', is shown with its values: those calkit.yaml names in
    it, or else its keys. Each is shown with the stage that writes it,
    which is what 'calkit run' would use to bring it up to date. Result
    files found but not declared are listed after them.
    """
    import calkit.pipeline
    import calkit.results

    ck_info = calkit.load_calkit_info()
    try:
        results = calkit.pipeline.list_artifacts(
            "results",
            ck_info=ck_info,
            declared_only=declared_only,
            status=status,
            pending_extensions=calkit.results.EXTENSIONS,
        )
    except RuntimeError as e:
        raise_error(f"Failed to determine status: {e}")
    limit = 20
    for result in results:
        path = result.get("path") or ""
        if result.get("detected") or not result.get("exists"):
            continue
        if not path.lower().endswith(calkit.results.EXTENSIONS):
            continue
        try:
            values = calkit.results.get_result_values(
                path, result.get("key"), ck_info=ck_info, limit=limit
            )
        except Exception as e:
            result["problem"] = f"Can't read values: {e}"
            continue
        result["values"] = values["items"]
        result["n_values"] = values["n_values"]
    if json_output:
        echo_json(results)
        return
    from rich.console import Console
    from rich.markup import escape
    from rich.padding import Padding
    from rich.table import Table

    console = Console(highlight=False)
    declared = [r for r in results if not r.get("detected")]
    detected = [r for r in results if r.get("detected")]
    for n, result in enumerate(declared):
        if n:
            typer.echo("")
        ref = result.get("name") or result["path"]
        title = f": {result['title']}" if result.get("title") else ""
        typer.echo(f"{ref}{title}")
        where = result["path"] + (
            f" at {result['key']}" if result.get("key") else ""
        )
        if result.get("stages"):
            where += ", from " + ", ".join(result["stages"])
        if result.get("status"):
            where += f" ({result['status']})"
        typer.echo(f"  {where}")
        if result.get("description"):
            typer.echo(f"  {result['description']}")
        if not result.get("exists"):
            typer.echo("  Not made yet")
        elif result.get("problem"):
            typer.echo(f"  {result['problem']}")
        items = result.get("values") or []
        if items:
            named = any(item.get("name") for item in items)
            table = Table(box=None, show_header=False, pad_edge=False)
            if named:
                table.add_column("name")
            table.add_column("key", style="dim" if named else None)
            table.add_column("value")
            for item in items:
                row = [escape(item["key"]), escape(item["value"])]
                if named:
                    row.insert(0, escape(item.get("name") or ""))
                table.add_row(*row)
            console.print(Padding(table, (0, 0, 0, 2), expand=False))
        more = result.get("n_values", 0) - len(items)
        if more > 0:
            typer.echo(f"  and {more} more; see 'calkit show result {ref}'")
    if detected:
        if declared:
            typer.echo("")
        typer.echo(
            "Not declared (give its stage output 'kind: result', or add it "
            "to results):"
        )
        for result in detected:
            typer.echo(f"  {result['path']}")


@list_app.command(name="values|vals")
def list_values(
    status: Annotated[
        bool,
        typer.Option(
            "--status",
            "-s",
            help="Also say whether each value's stage is up to date.",
        ),
    ] = False,
    json_output: Annotated[
        bool, typer.Option("--json", help="Output result as JSON.")
    ] = False,
) -> None:
    """List the values calkit.yaml names, with what each is now.

    Documents show these by name, e.g., \\ckvalue{fit-slope}. Any other
    value is shown by its file and key.
    """
    import calkit.entities
    import calkit.pipeline
    from calkit.questions import read_evidence_file, resolve_key

    ck_info = calkit.load_calkit_info()
    try:
        named = calkit.entities.get_entities(ck_info).get("value", {})
    except ValueError as e:
        raise_error(str(e))
    values = []
    for name, entity in named.items():
        value: dict = {"path": entity.path, "name": name, "key": entity.key}
        for field in ("title", "description"):
            if getattr(entity, field):
                value[field] = getattr(entity, field)
        try:
            value["value"] = resolve_key(
                read_evidence_file(entity.path), entity.key or ""
            )
        except Exception:
            # Not made yet, or not a file values are read from directly
            pass
        values.append(value)
    try:
        calkit.pipeline.annotate_artifacts(
            values, ck_info=ck_info, status=status
        )
    except RuntimeError as e:
        raise_error(f"Failed to determine status: {e}")
    if json_output:
        echo_json(values)
        return
    for value in values:
        _echo_object(value)


@list_app.command(name="documents|docs")
def list_documents(
    status: Annotated[
        bool,
        typer.Option(
            "--status",
            "-s",
            help="Also say whether each document's stage is up to date.",
        ),
    ] = False,
    json_output: Annotated[
        bool, typer.Option("--json", help="Output result as JSON.")
    ] = False,
) -> None:
    """List documents in the project, including publications and
    presentations, each with which it is.
    """
    import calkit.pipeline

    ck_info = calkit.load_calkit_info()
    documents = [
        {**obj, "type": doc_type}
        for section, doc_type in (
            ("publications", "publication"),
            ("presentations", "presentation"),
            ("documents", "document"),
        )
        for obj in ck_info.get(section) or []
        if isinstance(obj, dict)
    ]
    try:
        calkit.pipeline.annotate_artifacts(
            documents, ck_info=ck_info, status=status
        )
    except RuntimeError as e:
        raise_error(f"Failed to determine status: {e}")
    if json_output:
        echo_json(documents)
        return
    for document in documents:
        _echo_object(document)


@list_app.command(name="presentations|pres")
def list_presentations(
    json_output: Annotated[
        bool, typer.Option("--json", help="Output result as JSON.")
    ] = False,
    declared_only: Annotated[
        bool,
        typer.Option(
            "--declared-only",
            help=(
                "Only list presentations declared in calkit.yaml; "
                "skip auto-detection."
            ),
        ),
    ] = False,
):
    """List presentations in the project."""
    _list_artifacts("presentations", json_output, declared_only)


@list_app.command(name="tables|tbls")
def list_tables(
    columns: Annotated[
        bool,
        typer.Option(
            "--columns",
            help="Also read each table's column names from its header.",
        ),
    ] = False,
    status: Annotated[
        bool,
        typer.Option(
            "--status",
            "-s",
            help="Also say whether each table's stage is up to date.",
        ),
    ] = False,
    json_output: Annotated[
        bool, typer.Option("--json", help="Output result as JSON.")
    ] = False,
    declared_only: Annotated[
        bool,
        typer.Option(
            "--declared-only",
            help=(
                "Only list tables declared in calkit.yaml; "
                "skip auto-detection."
            ),
        ),
    ] = False,
) -> None:
    """List tables in the project.

    Tabular files are detected wherever they're kept, so a table that is
    also a dataset or a result is listed here too. Each is shown with the
    stage that writes it, if any, which is the one 'calkit run' would use
    to bring it up to date.
    """
    import calkit.tables

    try:
        tables = calkit.tables.list_tables(
            declared_only=declared_only, status=status
        )
    except RuntimeError as e:
        raise_error(f"Failed to determine table status: {e}")
    if columns:
        for table in tables:
            try:
                table["columns"] = calkit.tables.read_columns(table["path"])
            except Exception as e:
                # A table that can't be read is still a table; say why
                # here rather than failing the listing
                table["columns_error"] = str(e)
    if json_output:
        echo_json(tables)
        return
    for table in tables:
        _echo_object(table)


@list_app.command(name="questions|q")
def list_questions(
    json_output: Annotated[
        bool, typer.Option("--json", help="Output result as JSON.")
    ] = False,
) -> None:
    """List the project's questions (1-indexed).

    Each has a row of letters: H if it has a hypothesis, A if it's answered,
    then V if it's verified and V if it's validated, colored as in the hub,
    with a dash for each it doesn't have yet. Evidence isn't checked against
    the pipeline here; 'calkit check questions' does that. Subprojects'
    questions are listed too, numbered within each. Use 'calkit show
    question' to see one in full.
    """
    from calkit.questions import check_questions, format_letters

    # Sign-offs are checked for their letters, but evidence isn't compared
    # with its history, which nothing here shows
    status = check_questions(check_pipeline=False, check_changes=False)
    if json_output:
        echo_json(
            [
                {
                    "project": q.project,
                    "index": q.index,
                    "question": q.question,
                    "hypothesis": q.hypothesis,
                    "answered": q.answered,
                    "status": q.status,
                    "verification_status": q.verification_status,
                    "validation_status": q.validation_status,
                }
                for q in status.questions
            ]
        )
        return
    for q in status.questions:
        where = f"{q.project}: " if q.project else ""
        typer.echo(f"{where}{q.index}. {format_letters(q)}  {q.question}")


@list_app.command(name="comments")
def list_comments(
    path: Annotated[
        str | None,
        typer.Argument(
            help="Document to list threads from, including files it inputs, "
            "or a PDF, to list its review file's comments. Defaults to every "
            "document the pipeline builds or calkit.yaml declares."
        ),
    ] = None,
    unresolved: Annotated[
        bool,
        typer.Option("--unresolved", "-u", help="Only list open threads."),
    ] = False,
    as_json: Annotated[
        bool, typer.Option("--json", help="Output result as JSON.")
    ] = False,
) -> None:
    """List review comment threads in LaTeX, Typst, Markdown, and Quarto
    documents."""
    import os

    import calkit.latex

    if path is not None and not os.path.isfile(path):
        raise_error(f"{path} does not exist")
    # A PDF's comments are in its review file, if it has one
    if path is not None and path.lower().endswith(".pdf"):
        import calkit.reviews

        review = calkit.reviews.review_path(path, calkit.load_calkit_info())
        comments = []
        if review is not None and os.path.isfile(review):
            with open(review, encoding="utf-8") as f:
                parsed = calkit.reviews.parse(f.read().split("\n"))
            comments = [
                calkit.reviews.to_dict(review, i, c)
                for i, c in enumerate(parsed, 1)
            ]
        if as_json:
            echo_json(comments)
            return
        for c in comments:
            typer.echo(f"{c['path']}:{c['line']} [{c['id']}]")
            if c["highlight"]:
                typer.echo(f'  On "{c["highlight"]["text"]}"')
            typer.echo(f"  {c['messages'][0]['text']}")
        return
    if path is not None:
        docs = [path]
    else:
        import calkit.quarto

        ck_info = calkit.load_calkit_info()
        docs = calkit.latex.comment_documents(ck_info)
        docs += calkit.quarto.comment_documents(ck_info)
    # Documents can input the same files
    out = []
    seen = set()
    for doc in docs:
        if not os.path.isfile(doc):
            continue
        if doc.lower().endswith(".qmd"):
            import calkit.quarto

            threads = calkit.quarto.list_comments(doc)
        else:
            threads = calkit.latex.list_comments(doc)
        for c in threads:
            key = (c["path"], c["line"])
            if key not in seen and not (unresolved and c["resolved"]):
                seen.add(key)
                out.append(c)
    if as_json:
        echo_json(out)
        return
    for c in out:
        status = " (resolved)" if c["resolved"] else ""
        typer.echo(f"{c['path']}:{c['line']} [{c['id'] or '-'}]{status}")
        if c["highlight"]:
            typer.echo(f'  On "{c["highlight"]["text"]}"')
        for m in c["messages"]:
            typer.echo(f"  {m['author']}: {m['text']}")


@list_app.command(name="publications|pubs")
def list_publications(
    json_output: Annotated[
        bool, typer.Option("--json", help="Output result as JSON.")
    ] = False,
):
    """List publications in the project."""
    _list_objects("publications", json_output)


@list_app.command(name="misc")
def list_misc(
    json_output: Annotated[
        bool, typer.Option("--json", help="Output result as JSON.")
    ] = False,
):
    """List misc artifacts in the project, i.e., attributed paths that
    aren't one of the typed kinds.
    """
    _list_objects("misc", json_output)


@list_app.command(name="references|refs")
def list_references(
    json_output: Annotated[
        bool, typer.Option("--json", help="Output result as JSON.")
    ] = False,
):
    """List reference collections in the project."""
    _list_objects("references", json_output)


@list_app.command(name="environments|envs")
def list_environments(
    json_output: Annotated[
        bool, typer.Option("--json", help="Output result as JSON.")
    ] = False,
):
    """List environments in the project."""
    envs = calkit.load_calkit_info().get("environments", {})
    if json_output:
        echo_json(envs)
        return
    for name, env in envs.items():
        typer.echo(name + ":")
        for k, v in env.items():
            typer.echo(f"    {k}: {v}")


@list_app.command(name="requirements|reqs")
def list_requirements(
    json_output: Annotated[
        bool, typer.Option("--json", help="Output result as JSON.")
    ] = False,
) -> None:
    """List what a machine needs to run the project.

    That's the project's requirements, then those of each environment and
    stage, each with where it was declared. Nothing is checked; use
    'calkit check reqs' for that.
    """
    from calkit.core import _normalize_requirement

    ck_info = calkit.load_calkit_info()
    sources: list[tuple[str, list]] = [
        ("project", calkit.get_requirements(ck_info))
    ]
    for name, env in (ck_info.get("environments") or {}).items():
        if not isinstance(env, dict):
            continue
        if env.get("requirements"):
            sources.append((f"environment '{name}'", env["requirements"]))
        # An option a switch defines in place is named after its position
        for n, option in enumerate(env.get("switch") or [], start=1):
            use = option.get("use") if isinstance(option, dict) else None
            if isinstance(use, dict) and use.get("requirements"):
                sources.append(
                    (f"environment '{name}.{n}'", use["requirements"])
                )
    stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    for name, stage in stages.items():
        if isinstance(stage, dict) and stage.get("requirements"):
            sources.append((f"stage '{name}'", stage["requirements"]))
    result = []
    for source, reqs in sources:
        for raw in reqs:
            try:
                req = _normalize_requirement(raw)
            except ValueError as e:
                raise_error(f"In {source}: {e}")
            result.append({"source": source, **req})
    if json_output:
        echo_json(result)
        return
    property_kinds = calkit.system_property_requirement_kinds()
    last_source = None
    for req in result:
        req = dict(req)
        source = req.pop("source")
        if source != last_source:
            if last_source is not None:
                typer.echo()
            typer.echo(source[0].upper() + source[1:] + ":")
            last_source = source
        name = req.pop("name")
        kind = req.pop("kind")
        # A property requirement's name is its kind
        typer.echo(
            f"  - {name}" if kind in property_kinds else f"  - {name} ({kind})"
        )
        for k, v in req.items():
            if isinstance(v, str):
                v = " ".join(v.split())
            typer.echo(f"      {k}: {v}")


@list_app.command(name="templates")
def list_templates(
    kind: Annotated[
        str | None,
        typer.Option("--kind", "-k", help="Only show templates of one kind."),
    ] = None,
    json_output: Annotated[
        bool, typer.Option("--json", help="Output result as JSON.")
    ] = False,
):
    """List all available Calkit templates, grouped by kind.

    A template is named by its kind and name, except a project template,
    which names a project on a hub and so is ``owner/project``.
    """
    try:
        templates = calkit.templates.get_templates(kind=kind)
    except ValueError as e:
        raise_error(str(e))
    groups: dict[str, list[dict]] = {}
    for template in templates:
        groups.setdefault(template.kind, []).append(
            {
                "name": template.ref,
                "title": template.title,
                "description": template.description,
            }
        )
    if json_output:
        echo_json(groups)
        return
    for i, (group, entries) in enumerate(groups.items()):
        if i:
            typer.echo()
        typer.echo(f"{group}:")
        for entry in entries:
            typer.echo(f"  {entry['name']}")
            for key in ("title", "description"):
                if entry[key]:
                    typer.echo(f"    {entry[key]}")


@list_app.command(name="installed")
def list_installed(
    show_all: Annotated[
        bool,
        typer.Option("--all", help="Include apps that aren't installed."),
    ] = False,
    json_output: Annotated[
        bool, typer.Option("--json", help="Output result as JSON.")
    ] = False,
) -> None:
    """List apps installed on this machine that Calkit can install.

    What's reported is whether the app is on this machine, not whether
    Calkit put it there, since an app installed another way satisfies a
    requirement just the same. ``installed_by_calkit`` says which ones
    Calkit installed, so this doubles as a record of what it changed here.
    The resolved path is reported rather than a yes, because which copy is
    found is usually the thing worth seeing, e.g., a system Julia ahead of
    the one a project's environment loads.
    """
    # Fonts are recorded as 'font:<name>', and aren't apps
    installed_at: dict[str, str] = {
        rec["app"]: rec["installed_at"]
        for rec in calkit.install.read_install_log()
        if not rec["app"].startswith("font:")
    }
    # The log can name an app the registry no longer carries, which is
    # still worth reporting, since Calkit installed it
    names = sorted(set(calkit.install.INSTALLERS) | set(installed_at))
    apps: list[tuple[str, str | None, str | None]] = []
    for name in names:
        path = calkit.install.find(name)
        if path is None and not show_all:
            continue
        apps.append((name, path, installed_at.get(name)))
    if json_output:
        echo_json(
            [
                {
                    "name": name,
                    "installed": path is not None,
                    "path": path,
                    "installed_by_calkit": at,
                }
                for name, path, at in apps
            ]
        )
        return
    if not apps:
        typer.echo("No apps installed")
        return
    width = max(len(name) for name, _, _ in apps)
    for name, path, at in apps:
        line = f"{name:<{width}}  " + (path or "not installed")
        if at:
            line += f"  [installed by Calkit {at}]"
        typer.echo(line)


@list_app.command(name="installers")
def list_installers(
    json_output: Annotated[
        bool, typer.Option("--json", help="Output result as JSON.")
    ] = False,
):
    """List apps with a registered native installer.

    These can be declared as ``kind: app`` dependencies in ``calkit.yaml``
    and Calkit will offer to install them via ``calkit install <name>`` or
    automatically during ``calkit run`` on an interactive TTY.
    """
    # Group entries that share the same underlying installer (e.g.,
    # ``cargo``/``rustup``, ``julia``/``juliaup``) so the listing reflects
    # the alias relationship rather than implying separate scripts.
    groups: dict[int, list[str]] = {}
    for name, entry in calkit.install.INSTALLERS.items():
        groups.setdefault(id(entry), []).append(name)
    # What Calkit has already installed here, so the listing doubles as a
    # record of changes it made to this machine
    installed = {
        rec["app"]: rec["installed_at"]
        for rec in calkit.install.read_install_log()
    }
    result: list[dict] = []
    for names in groups.values():
        names.sort()
        entry = calkit.install.INSTALLERS[names[0]]
        scripts = {}
        for platform in ("unix", "mac", "linux", "windows"):
            ins = entry.get(platform)  # type: ignore[call-overload]
            if ins is not None:
                scripts[platform] = ins["script"]
        result.append(
            {
                "name": names[0],
                "aliases": names[1:],
                "scripts": scripts,
                "installed_by_calkit": next(
                    (installed[n] for n in names if n in installed), None
                ),
            }
        )
    if json_output:
        echo_json(result)
        return
    for installer in result:
        aliases = ", ".join(installer["aliases"])
        header = installer["name"] + (
            f"  (aliases: {aliases})" if aliases else ""
        )
        if installer["installed_by_calkit"]:
            header += (
                f"  [installed by Calkit {installer['installed_by_calkit']}]"
            )
        typer.echo(header)
        for platform, script in installer["scripts"].items():
            typer.echo(f"  {platform}: {script}")


@list_app.command(name="procedures")
def list_procedures(
    json_output: Annotated[
        bool, typer.Option("--json", help="Output result as JSON.")
    ] = False,
):
    """List procedures in the current project."""
    ck_info = calkit.load_calkit_info()
    names = list(ck_info.get("procedures", {}))
    if json_output:
        echo_json(names)
        return
    for name in names:
        typer.echo(name)


@list_app.command(name="releases")
def list_releases(
    json_output: Annotated[
        bool, typer.Option("--json", help="Output result as JSON.")
    ] = False,
):
    """List releases."""
    objs = calkit.load_calkit_info().get("releases", {})
    result = {}
    for name, obj in objs.items():
        # Figure out if the release is published. Internal releases are never
        # uploaded to an archival service, so skip the lookup for them.
        published = None
        if not obj.get("internal"):
            try:
                published = calkit.invenio.get(
                    f"/records/{obj.get('record_id')}",
                    service=obj.get("publisher"),
                )["is_published"]
            except Exception:
                try:
                    published = calkit.invenio.get(
                        f"/records/{obj.get('record_id')}/draft",
                        service=obj.get("publisher"),
                    )["is_published"]
                except Exception as e:
                    warn(
                        f"Cannot tell if release {name} is published: {e}",
                        err=json_output,
                    )
        # The looked-up status wins over any stray 'published' key in
        # calkit.yaml, which isn't part of the release schema
        result[name] = {"published": published} | {
            k: v for k, v in obj.items() if k != "published"
        }
    if json_output:
        echo_json(result)
        return
    for name, obj in result.items():
        typer.echo(name + ":")
        for k, v in obj.items():
            # 'published' is only known when the lookup above succeeded
            if k == "published" and v is None:
                continue
            typer.echo(f"    {k}: {v}")


@list_app.command(name="stages")
def list_stages(
    kinds: Annotated[
        list[str] | None,
        typer.Option("--kind", "-k", help="Filter stages by kind."),
    ] = None,
    stale_only: Annotated[
        bool, typer.Option("--stale", help="Show only stale stages.")
    ] = False,
    json_output: Annotated[
        bool, typer.Option("--json", help="Output result as JSON.")
    ] = False,
):
    """List pipeline stages, including subprojects'."""
    ck_info = calkit.load_calkit_info()
    # Named as 'calkit status' names them and 'calkit run' accepts them
    stages = {
        calkit.qualify_with_project(wdir, name): stage
        for wdir, info in calkit.iter_projects(ck_info=ck_info)
        for name, stage in (
            (info.get("pipeline") or {}).get("stages") or {}
        ).items()
    }
    # If we only want stale stages, we need to get the status first.
    # This compiles the pipeline, cleans notebooks, and checks environments,
    # all of which can affect whether a stage is stale, so we don't skip them.
    if stale_only:
        status = calkit.pipeline.get_status(ck_info=ck_info)
        if status.errors:
            raise_error(
                "Failed to determine stale stages: " + "; ".join(status.errors)
            )
        stale_stage_names = status.stale_stage_names
    result = {}
    for name, stage in stages.items():
        if kinds is not None and stage.get("kind") not in kinds:
            continue
        if stale_only and name not in stale_stage_names:
            continue
        result[name] = stage
    if json_output:
        echo_json(result)
        return
    for name in result:
        typer.echo(name)


@list_app.command(name="subprojects")
def list_subprojects(
    json_output: Annotated[
        bool, typer.Option("--json", help="Output result as JSON.")
    ] = False,
) -> None:
    """List subprojects, including nested ones, by path."""
    subprojects = calkit.get_subprojects()
    if json_output:
        echo_json(
            {
                path: {
                    "parent": sp["parent"],
                    "description": sp["entry"].get("description"),
                }
                for path, sp in subprojects.items()
            }
        )
        return
    for path in subprojects:
        typer.echo(path)


@list_app.command(name="latex-diffs")
def list_latex_diffs(
    json_output: Annotated[
        bool, typer.Option("--json", help="Output result as JSON.")
    ] = False,
) -> None:
    """List the LaTeX diffs the pipeline keeps and whether each is current."""
    import calkit.latex

    ck_info = calkit.load_calkit_info()
    try:
        diffs = calkit.latex.get_pipeline_diffs(ck_info, status=True)
    except RuntimeError as e:
        raise_error(f"Failed to determine diff status: {e}")
    if json_output:
        echo_json(diffs)
        return
    for diff in diffs:
        _echo_object(
            {
                "path": diff["path"],
                "document": diff["document"],
                "from": diff["from_ref"],
                "to": diff["to_ref"] or "working tree",
                "stage": diff["stage"],
                "status": diff["status"],
            }
        )


@list_app.command(name="remotes")
def list_remotes(
    json_output: Annotated[
        bool, typer.Option("--json", help="Output result as JSON.")
    ] = False,
):
    """List Git and DVC remotes."""
    result: dict[str, dict] = {"git": {}, "dvc": {}}
    try:
        repo = calkit.git.get_repo()
        for remote in repo.remotes:
            result["git"][remote.name] = remote.url
    except Exception as e:
        warn(f"Could not list Git remotes: {e}", err=json_output)
    # Now DVC remotes
    try:
        result["dvc"] = calkit.dvc.get_remotes()
    except Exception as e:
        warn(f"Could not list DVC remotes: {e}", err=json_output)
    if json_output:
        echo_json(result)
        return
    for name, url in result["git"].items():
        typer.echo(f"(Git) {name}: {url}")
    for name, url in result["dvc"].items():
        typer.echo(f"(DVC) {name}: {url}")


@list_app.command(name="imports")
def list_imports(
    json_output: Annotated[
        bool, typer.Option("--json", help="Output result as JSON.")
    ] = False,
):
    """List everything in the project that was imported from elsewhere.

    Walks every artifact kind, so an import shows up here whichever list it
    was recorded in. Entries are annotated with the kind they came from and
    a one-line description of the source, since where a file came from is
    the question being asked and it's spelled differently for a Git repo, a
    project, a URL, and a DOI.

    What each import resolved to -- the commit, the checksum, when it was
    fetched -- is read from '.calkit/imports.json' and shown under
    'locked', so both halves of the record are in one listing.
    """
    from calkit.provenance import (
        describe_source,
        get_artifact_types_with_imports,
        read_import_locks,
    )

    ck_info = calkit.load_calkit_info()
    # calkit.yaml says what each import follows; the lock file says where
    # following it led. Joined here so a listing answers both without the
    # reader opening two files.
    locks = read_import_locks()
    imports = []
    for kind in get_artifact_types_with_imports():
        for obj in ck_info.get(kind, []) or []:
            if not isinstance(obj, dict) or not obj.get("imported_from"):
                continue
            entry = dict(obj, kind=kind)
            lock = locks.get(obj.get("path"))
            if lock:
                entry["locked"] = lock
            imports.append(entry)
    if json_output:
        echo_json(imports)
        return
    if not imports:
        typer.echo("No imported artifacts found")
        return
    for obj in imports:
        obj = dict(obj)
        source = describe_source(obj["imported_from"])
        # Rendered as a line of its own rather than left as the nested
        # mapping, so a listing can be skimmed for where things came from
        obj["source"] = source
        _echo_object(obj)


@list_app.command(name="kits")
def list_kits(
    as_json: Annotated[
        bool, typer.Option("--json", help="Print as JSON.")
    ] = False,
) -> None:
    """List the kits created from this project, newest first.

    Read from the tags 'calkit new kit' records, so fetch tags first,
    e.g., with 'git fetch --tags', to see those others created.
    """
    import calkit.kits

    records = calkit.kits.get_records()
    if as_json:
        echo_json(records)
        return
    if not records:
        typer.echo("No kits recorded")
        return
    for r in records:
        created = str(r.get("created", ""))[:10]
        commit_sha = str(r.get("commit_sha", ""))[:7]
        stale = "" if r.get("up_to_date", True) else " (out of date)"
        typer.echo(
            f"{created}  {r.get('artifact_path')} at {commit_sha}{stale}  "
            f"{r['name']}"
        )
