"""CLI for checking things."""

from __future__ import annotations

import functools
import json
import os
import platform as _platform
import re
import shutil
import subprocess
import sys
from typing import Annotated, Callable

import dotenv
import typer

import calkit
from calkit.cli import AliasGroup, raise_error, warn, warn_app_control


def stage_calkit_files(*args: object, **kwargs: object) -> None:
    """Stage what a check wrote, which stages depend on."""
    calkit.environments.stage_calkit_files()


check_app = typer.Typer(
    cls=AliasGroup, no_args_is_help=True, result_callback=stage_calkit_files
)


def _juliaup_version_installed(julia_version: str) -> bool:
    """Return True if juliaup already has the given channel installed locally."""
    try:
        result = subprocess.run(
            ["juliaup", "status"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except FileNotFoundError:
        return False
    except subprocess.TimeoutExpired:
        warn("Timed out while running `juliaup status`.")
        return False
    if result.returncode != 0:
        err_output = (result.stderr or result.stdout or "").strip()
        if err_output:
            warn(f"`juliaup status` failed: {err_output}")
        else:
            warn(
                f"`juliaup status` failed with exit code {result.returncode}."
            )
        return False
    for line in result.stdout.splitlines():
        parts = line.split()
        if not parts:
            continue
        # Columns: [Default?] Channel Version [Update?]
        # Default column is either empty or "*", so channel is parts[0] or parts[1]
        for col in parts[:2]:
            if col == julia_version:
                return True
    return False


def _check_julia_env(
    env_path: str,
    julia_version: str | None = None,
    verbose: bool = False,
    cache_key: str | None = None,
    force: bool = False,
) -> str:
    """Check a Julia environment and instantiate only when needed."""
    abs_env_path = os.path.abspath(env_path)
    env_fname = os.path.basename(abs_env_path)
    if env_fname != "Project.toml":
        raise_error(
            "Julia environments require a path pointing to Project.toml"
        )
    env_dir = os.path.dirname(abs_env_path) or "."
    env_path_for_cache = os.path.basename(abs_env_path)
    env = {
        "kind": "julia",
        "path": env_path_for_cache,
        "julia": julia_version or "",
    }
    cache_env_name = cache_key or (
        f"julia::{abs_env_path}::{julia_version or ''}"
    )
    if not force and calkit.environments.check_cache(
        env_name=cache_env_name,
        env=env,
        wdir=env_dir,
        respect_ttl=False,
    ):
        if verbose:
            typer.echo(
                "Julia environment cache is valid; skipping Pkg.instantiate()"
            )
        lock_fpath = calkit.environments.get_env_lock_fpath(
            env=env,
            env_name=cache_env_name,
            wdir=env_dir,
            as_posix=False,
        )
        return lock_fpath or os.path.join(env_dir, "Manifest.toml")
    if julia_version:
        if shutil.which("juliaup") is not None:
            if _juliaup_version_installed(julia_version):
                if verbose:
                    typer.echo(
                        f"Julia {julia_version} is already installed; "
                        "skipping juliaup add"
                    )
            else:
                cmd = ["juliaup", "add", julia_version]
                if verbose:
                    typer.echo(f"Running command: {cmd}")
                try:
                    subprocess.run(cmd, check=True)
                except subprocess.CalledProcessError:
                    raise_error(
                        f"Failed to install Julia version {julia_version}"
                    )
        else:
            try:
                compatible = calkit.julia.current_version_is_compatible(
                    julia_version
                )
            except ValueError as e:
                raise_error(str(e))
            if not compatible:
                raise_error(
                    "Current Julia version is not compatible with required "
                    f"version ({julia_version}), and juliaup is not "
                    "available to install it"
                )
    deps_to_add: list[str] = []
    try:
        with open(abs_env_path, "r") as f:
            content = f.read()
        lines = [line.rstrip() for line in content.splitlines()]
        deps_section = False
        deps_found = False
        for line in lines:
            stripped = line.strip()
            if stripped == "[deps]":
                deps_section = True
                continue
            if deps_section:
                if stripped.startswith("[") and stripped.endswith("]"):
                    break
                if stripped and not stripped.startswith("#"):
                    if "=" in stripped:
                        deps_found = True
                        break
        if not deps_found:
            for idx, line in enumerate(lines):
                marker = "# Dependencies (add with Julia's Pkg.add):"
                if line.strip() == marker and idx + 1 < len(lines):
                    dep_line = lines[idx + 1].strip()
                    if dep_line.startswith("#"):
                        dep_line = dep_line.lstrip("#").strip()
                    deps_to_add = [
                        dep.strip()
                        for dep in dep_line.split(",")
                        if dep.strip()
                    ]
                    break
    except OSError:
        deps_to_add = []
    if deps_to_add:
        pkg_list = ", ".join(f'"{dep}"' for dep in deps_to_add)
        cmd = [calkit.julia.get_julia_exe()]
        if julia_version:
            cmd.append(f"+{julia_version}")
        cmd += [
            f"--project={env_dir}",
            "-e",
            f"using Pkg; Pkg.add([{pkg_list}]);",
        ]
        if julia_version:
            try:
                cmd = calkit.julia.check_version_in_command(cmd)
            except Exception as e:
                raise_error(f"Failed to check Julia version: {e}")
        cmd = calkit.julia.ensure_startup_file_disabled_in_command(cmd)
        try:
            subprocess.check_call(
                cmd,
                env=os.environ.copy()
                | {"JULIA_LOAD_PATH": calkit.julia.load_path()},
            )
        except subprocess.CalledProcessError:
            calkit.environments.save_cache(
                env_name=cache_env_name,
                env=env,
                wdir=env_dir,
                success=False,
            )
            raise_error("Failed to add Julia dependencies")
    cmd = [calkit.julia.get_julia_exe()]
    if julia_version:
        cmd.append(f"+{julia_version}")
    cmd += [
        f"--project={env_dir}",
        "-e",
        # Resolve only when the manifest no longer matches the project
        # (e.g. a dependency was added, or the manifest was written by a
        # different Julia version): plain instantiate would install it
        # as-is and fail later at precompile. A current manifest is
        # installed exactly as locked, with no registry involved---
        # resolving one unconditionally can fail spuriously (and would
        # rewrite the lock). Older Julias without the check keep the
        # plain instantiate they always had.
        "using Pkg; "
        "if hasmethod(Pkg.is_manifest_current, Tuple{String}) && "
        "Pkg.is_manifest_current(dirname(Base.active_project())) == false; "
        "Pkg.resolve(); end; "
        "Pkg.instantiate();",
    ]
    if julia_version:
        try:
            cmd = calkit.julia.check_version_in_command(cmd)
        except Exception as e:
            raise_error(f"Failed to check Julia version: {e}")
    cmd = calkit.julia.ensure_startup_file_disabled_in_command(cmd)
    try:
        subprocess.check_call(
            cmd,
            env=os.environ.copy()
            | {"JULIA_LOAD_PATH": calkit.julia.load_path()},
        )
    except subprocess.CalledProcessError:
        calkit.environments.save_cache(
            env_name=cache_env_name,
            env=env,
            wdir=env_dir,
            success=False,
        )
        raise_error("Failed to check julia environment")
    calkit.environments.save_cache(
        env_name=cache_env_name,
        env=env,
        wdir=env_dir,
        success=True,
    )
    lock_fpath = calkit.environments.get_env_lock_fpath(
        env=env,
        env_name=cache_env_name,
        wdir=env_dir,
        as_posix=False,
    )
    return lock_fpath or os.path.join(env_dir, "Manifest.toml")


def _require_nix_available() -> None:
    """Ensure the ``nix`` CLI is on PATH, with a friendly error otherwise.

    On Windows we steer users to WSL2 rather than attempting native Nix,
    which isn't officially supported.
    """
    if shutil.which("nix") is not None:
        return
    if _platform.system() == "Windows":
        raise_error(
            "Nix is not available natively on Windows. Run Calkit inside "
            "WSL2 (https://learn.microsoft.com/en-us/windows/wsl/install) "
            "and install Nix there."
        )
    raise_error(
        "The 'nix' command was not found. Install it with "
        "'calkit install nix' or from https://nixos.org/download."
    )


def check_nix_env(env: dict, verbose: bool = False) -> str:
    """Materialize / refresh ``flake.lock`` next to the flake.

    Running ``nix flake lock`` writes ``flake.lock`` if missing and is a
    no-op when the lock is already up-to-date. The lock file is what we
    track as a DVC dep, so an out-of-date lock invalidates dependent
    stages on the next ``calkit run``.
    """
    env_path = env.get("path")
    if env_path is None:
        raise_error("Nix environments require a path pointing to flake.nix")
    assert isinstance(env_path, str)
    if os.path.basename(env_path) != "flake.nix":
        raise_error("Nix environments require a path pointing to flake.nix")
    if not os.path.isfile(env_path):
        raise_error(f"Nix flake not found: {env_path}")
    _require_nix_available()
    env_dir = os.path.dirname(os.path.abspath(env_path)) or "."
    cmd = [
        "nix",
        "--extra-experimental-features",
        "nix-command flakes",
        "flake",
        "lock",
    ]
    if verbose:
        typer.echo(f"Running command: {cmd} (cwd={env_dir})")
    try:
        subprocess.check_call(cmd, cwd=env_dir)
    except subprocess.CalledProcessError:
        raise_error("Failed to lock Nix flake")
    lock_fpath = os.path.join(os.path.dirname(env_path), "flake.lock")
    return lock_fpath


@check_app.command(name="repro")
def check_repro(
    wdir: Annotated[
        str, typer.Option("--wdir", help="Project working directory.")
    ] = ".",
    categories: Annotated[
        list[str] | None,
        typer.Option(
            "--category",
            "-c",
            help=(
                "Show the findings behind one summary line instead of the "
                "summary. Can be specified multiple times."
            ),
        ),
    ] = None,
    as_json: Annotated[
        bool, typer.Option("--json", help="Output result as JSON.")
    ] = False,
    offline: Annotated[
        bool,
        typer.Option(
            "--offline",
            help="Don't download open-access copies of references to check "
            "values quoted from them, or the Calkit Cloud's Zotero PDFs.",
        ),
    ] = False,
) -> None:
    """Check the reproducibility of a project.

    Values quoted from references with \\ckrefval are checked against the
    references' PDFs, from a file the collection names, Zotero, or an
    open-access copy downloaded into .calkit/local, which isn't stored in
    the project. So are numbers typed into a sentence citing a reference.

    Reports one line per check. Where a line counts something, ask for
    that category to see what it counted, e.g., 'calkit check repro -c
    retyped' for values in a manuscript the pipeline already computes.

    Exits with an error when the project types out a value its own
    pipeline computes, which is a defect rather than a matter of taste.
    Everything else here is advice and does not affect the exit code.
    """
    from calkit.reproducibility import DETAIL_CATEGORIES, check_reproducibility

    valid = list(DETAIL_CATEGORIES)
    # Short for 'document-values'
    categories = [
        "document-values" if category == "doc-values" else category
        for category in categories or []
    ]
    for category in categories:
        if category not in valid:
            raise_error(
                f"Invalid category: {category}. Valid categories are: {valid}"
            )
    res = check_reproducibility(
        wdir=wdir, log_func=typer.echo, offline=offline
    )
    if as_json:
        calkit.echo(res.model_dump_json(indent=2))
        if res.retyped_values:
            raise typer.Exit(1)
        return
    if not categories:
        calkit.echo(res.to_pretty())
        # The findings themselves are a page of their own, and printing
        # them here buries the one line that says what to do next. Each
        # line that has any names its own category, so the reader goes
        # from the line that bothered them to the findings behind it.
        if res.categories_with_detail:
            calkit.echo(
                "Add the '-c' shown beside a line above to see what it "
                "counted, e.g., 'calkit check repro -c retyped'."
            )
        if res.retyped_values:
            raise typer.Exit(1)
        return
    for category in categories:
        items = res.details(category)
        if not items:
            calkit.echo(f"{category}: nothing to report")
            continue
        if category == "retyped":
            _echo_retyped(items)
        elif category == "numbers":
            _echo_unattributed(items)
        elif category == "document-values":
            _echo_document_values(
                items, f"Values with no defined origin ({len(items)})"
            )
            calkit.echo(
                "\nTo check one document, see 'calkit check document values'; "
                "to go through them, run 'calkit fix document values'."
            )
        elif category == "line-endings":
            _echo_line_endings(items)
        elif category == "refvals":
            _echo_refval_problems(items)
        elif category == "unchecked-refvals":
            _echo_unchecked_refvals(items)
        else:
            calkit.echo(f"{category} ({len(items)}):")
            for item in items:
                calkit.echo(f"  {item}")
    if res.retyped_values:
        raise typer.Exit(1)


def _echo_retyped(findings: list[dict]) -> None:
    """Values the pipeline produces that a document typed out instead."""
    from rich.console import Console
    from rich.markup import escape
    from rich.table import Table

    table = Table(
        title=f"Typed out rather than read from the pipeline ({len(findings)})",
        title_justify="left",
        show_header=True,
        header_style="bold",
    )
    # file:line:column in one column, which most terminals make clickable
    table.add_column("Where", style="cyan", no_wrap=True)
    table.add_column("Value", style="red", no_wrap=True)
    table.add_column("Computed in", style="green", no_wrap=True)
    table.add_column("Context")
    for finding in findings:
        table.add_row(
            f"{finding['file']}:{finding['line']}:{finding['column']}",
            finding["value"],
            finding["source"],
            escape(finding["context"]),
        )
    Console().print(table)
    calkit.echo(
        "\nEach of these is a number the project already computes, typed "
        "into the document. It is right today and wrong the next time that "
        "stage runs. Read it with \\ckvalue{<file>}{<key>} from the "
        "calkit LaTeX package instead, or, where the document already uses "
        "a 'json-to-latex' stage, with the command it generates."
        "\n\nWhat this does not catch: a value under two significant "
        "digits (0.5) or an integer under 100 (8), which would match too "
        "much ordinary prose to be worth reporting; a value the document "
        "rounds or reformats before typing, since it is compared as "
        "written; and anything in a results file the document doesn't "
        "read with \\ckvalue and no 'json-to-latex' stage reads, or a "
        "value a 'json-to-latex' stage leaves out of the 'keys' it names. "
        "'calkit check document values' matches those in a LaTeX document."
    )


def _echo_line_endings(paths: list[str]) -> None:
    """Files the pipeline hashes whose line endings Git doesn't pin."""

    calkit.echo(
        f"Pipeline files with line endings that differ on Windows "
        f"({len(paths)}):"
    )
    for path in paths:
        calkit.echo(f"  {path}")
    calkit.echo(
        "\nGit for Windows checks text files out with CRLF unless "
        ".gitattributes says otherwise, and DVC hashes them as they are on "
        "disk, so these hash differently there than wherever dvc.lock was "
        "written, and the stages that use or write them read as out of "
        f"date. To pin them to LF everywhere, {calkit.EOL_FIX}."
    )


def _echo_unattributed(findings: list[dict]) -> None:
    """Result-like numbers with nothing recorded behind them."""
    from rich.console import Console
    from rich.markup import escape
    from rich.table import Table

    table = Table(
        title=f"Numbers with nothing recorded behind them ({len(findings)})",
        title_justify="left",
        show_header=True,
        header_style="bold",
    )
    table.add_column("Where", style="cyan", no_wrap=True)
    table.add_column("Value", style="yellow", no_wrap=True)
    # A number in a sentence that cites somebody is usually theirs
    table.add_column("Note", style="dim", no_wrap=True)
    table.add_column("Context")
    for finding in findings:
        where = f"{finding['file']}:{finding['line']}:{finding['column']}"
        if finding.get("cell") is not None:
            # Lines count from the top of a notebook's cell
            where = (
                f"{finding['file']} cell {finding['cell'] + 1}, "
                f"{finding['line']}:{finding['column']}"
            )
        note = "quoted?" if finding.get("cited") else ""
        if finding.get("found"):
            match = finding["found"][0]
            note = f"p. {match['page']} of {match['key']}"
        elif finding.get("searched"):
            note = f"not in {', '.join(finding['searched'])}"
        table.add_row(
            where,
            finding["value"],
            note,
            escape(finding["context"]),
        )
    Console().print(table)
    calkit.echo(
        "\nMost numbers in a paper are not results, so this is a list to "
        "look over rather than one to fix. A quantity quoted from a "
        "reference (marked 'quoted?'), a threshold you chose, or a "
        "tolerance has nothing to be traced to, and writing it down as a "
        "structured value would be work for no gain. What this is good "
        "for is spotting the one that is a result and never got templated "
        "in."
        "\n\nWhat this does not catch: an integer, since counts and "
        "indices are indistinguishable from results in prose; a number "
        "inside a citation, a link, a label, or a figure macro's options, "
        "which are masked; and anything in a file the document does not "
        "read. It is tuned to under-report: a false alarm on a number "
        "that belongs in the text costs more than a missed one."
    )
    found = [f for f in findings if f.get("found")]
    if any(f.get("cited") for f in findings):
        calkit.echo(
            "\nA number in a sentence citing a reference is looked for in "
            "the reference's PDF. Where it's found, the page is shown; "
            "record it, and quote it with ckrefval, so it's checked against "
            "the reference from then on. 'not in' names a cited reference "
            "whose PDF doesn't have it, which may be a misquote."
        )
    import shlex

    for finding in found:
        match = finding["found"][0]
        # Quoted, since a context can hold anything, e.g., $ or a backtick
        command = shlex.join(
            [
                "calkit",
                "new",
                "ref-value",
                match["key"],
                "NAME",
                "--value",
                finding["value"].strip(),
                "--page",
                str(match["page"]),
                "--context",
                match["context"],
            ]
        )
        calkit.echo(
            f"\n{finding['file']}:{finding['line']}, {finding['value']}:\n"
            f"  {command}"
        )


def _echo_refval_problems(problems: list[dict]) -> None:
    """What's wrong with values quoted from references."""
    from rich.console import Console
    from rich.markup import escape
    from rich.table import Table

    table = Table(
        title=f"Problems with values quoted from references ({len(problems)})",
        title_justify="left",
        show_header=True,
        header_style="bold",
    )
    table.add_column("Where", style="cyan", no_wrap=True)
    table.add_column("Value", style="red", no_wrap=True)
    table.add_column("Problem")
    for problem in problems:
        where = problem["file"]
        if problem.get("line"):
            where += f":{problem['line']}"
        value = problem["key"]
        if problem.get("name"):
            value += f" {problem['name']}"
        table.add_row(escape(where), escape(value), escape(problem["problem"]))
    Console().print(table)
    calkit.echo(
        "\nA value quoted from a reference is recorded in calkit.yaml, under "
        "the reference collection it's from, with 'calkit new ref-value', "
        "and checked against the reference's PDF: its context has to be on "
        "the page given, with the value in it. A document quoting it with "
        "ckrefval should also cite the reference."
    )


def _echo_unchecked_refvals(unchecked: list[dict]) -> None:
    """Values quoted from references with no PDF to check them against."""
    calkit.echo(
        "Values quoted from references with no PDF to check them against "
        f"({len(unchecked)}):"
    )
    for item in unchecked:
        tried = "; tried " + ", ".join(item["tried"]) if item["tried"] else ""
        calkit.echo(f"  {item['key']} {item['name']}{tried}")
    calkit.echo(
        "\nA reference's PDF is found from the collection's 'files' in "
        "calkit.yaml, Zotero desktop or the Calkit Cloud for a collection "
        "linked to Zotero, or an open-access copy, which is downloaded into "
        ".calkit/local without --offline. None of these store it in the "
        "project."
    )


@check_app.command(
    name="env",
    help="Check that an environment is up-to-date (alias for 'environment').",
)
@check_app.command(name="environment")
def check_environment_command(
    env_name: Annotated[
        str,
        typer.Option("--name", "-n", help="Name of the environment to check."),
    ],
    verbose: Annotated[
        bool, typer.Option("--verbose", "-v", help="Print verbose output.")
    ] = False,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            "-f",
            help="Rebuild the environment from scratch, e.g., after "
            "something it was built from changed outside the project.",
        ),
    ] = False,
) -> None:
    """Check that an environment is up-to-date.

    An environment is also rebuilt when one of its 'inputs' changes.
    """
    import calkit.progress

    # On a terminal, what the tools print is only shown if it fails
    with calkit.progress.spinner(
        f"Checking environment '{env_name}'", label=env_name, show=not verbose
    ):
        check_environment(env_name=env_name, verbose=verbose, force=force)


def check_environment(
    env_name: str,
    verbose: bool = False,
    force: bool = False,
) -> str | None:
    """Check that an environment is up-to-date, rebuilding it with
    ``force``, and return its lock file's path.

    An environment is also rebuilt when one of its 'inputs' changes.
    """
    from calkit.environments import (
        get_all_conda_lock_fpaths,
        get_all_venv_lock_fpaths,
        get_default_venv_prefix,
        get_env_lock_fpath,
        write_scheduler_env_lock,
    )

    dotenv.load_dotenv(dotenv_path=".env", verbose=verbose)
    ck_info = calkit.load_calkit_info()
    envs = ck_info.get("environments", {})
    # A script that declares its own environment is named by its path
    if env_name not in (envs or {}) and env_name.endswith(".py"):
        from calkit.environments.inline import lock

        if os.path.isfile(env_name):
            try:
                return lock(env_name, force=force, verbose=verbose)
            except (ValueError, RuntimeError) as e:
                raise_error(str(e))
    if not envs:
        raise_error("No environments defined in calkit.yaml")
    if isinstance(envs, list):
        raise_error("Error: Environments should be a dict, not a list")
    assert isinstance(envs, dict)
    found = calkit.environments.get_env(env_name, envs)
    if found is None:
        raise_error(f"Environment '{env_name}' does not exist")
    env = found
    try:
        guests = calkit.environments.get_guest_envs(env_name, env, envs)
    except ValueError as e:
        raise_error(str(e))
    for guest_name, guest in guests:
        check_environment(env_name=guest_name, verbose=verbose)
        try:
            added = calkit.environments.add_host_tex_packages(
                env_name, env, guest_name, guest
            )
        except ValueError as e:
            raise_error(str(e))
        if added:
            check_environment(env_name=guest_name, verbose=verbose)
    # Docker records its inputs in its lock, which rebuilds it already
    try:
        rebuild = force or (
            env["kind"] != "docker"
            and calkit.environments.inputs_changed_since_build(env_name, env)
        )
    except ValueError as e:
        raise_error(f"Environment '{env_name}': {e}")
    if rebuild and env["kind"] not in (
        "docker",
        calkit.environments.SWITCH_KIND,
    ):
        try:
            removed = calkit.environments.remove_built_env(env_name, envs)
        except (ValueError, OSError, subprocess.CalledProcessError) as e:
            raise_error(f"Failed to remove environment '{env_name}': {e}")
        if removed and verbose:
            typer.echo(f"Removed {removed} to rebuild it")
    if env["kind"] == "docker":
        from calkit.environments import docker as env_docker

        env_docker.check(env_name, env, rebuild=rebuild, verbose=verbose)
    elif env["kind"] == "apptainer":
        from calkit.environments import apptainer

        try:
            apptainer.check(env_name, env, rebuild=rebuild, verbose=verbose)
        except (ValueError, RuntimeError, OSError) as e:
            raise_error(f"Environment '{env_name}': {e}")
    elif env["kind"] == "conda":
        lock_fpath = get_env_lock_fpath(
            env=env, env_name=env_name, as_posix=False
        )
        legacy_lock_fpath = get_env_lock_fpath(
            env=env, env_name=env_name, as_posix=False, legacy=True
        )
        alt_lock_fpaths = get_all_conda_lock_fpaths(
            env_name=env_name, as_posix=False
        )
        check_conda_env(
            env_fpath=env["path"],
            output_fpath=lock_fpath,
            alt_lock_fpaths_delete=[str(legacy_lock_fpath)],
            alt_lock_fpaths=alt_lock_fpaths,
            relaxed=True,  # TODO: Add option?
            quiet=not verbose,
            prefix=env.get("prefix"),
        )
    elif env["kind"] == "pixi":
        cmd = ["pixi", "install"]
        env_dir = os.path.dirname(env["path"])
        if env_dir:
            cmd += ["--manifest-path", env["path"]]
        # Without a name, pixi installs only the manifest's default env
        if pixi_env_name := env.get("name"):
            cmd += ["--environment", pixi_env_name]
        if verbose:
            typer.echo(f"Running command: {cmd}")
        try:
            subprocess.check_call(cmd)
        except subprocess.CalledProcessError:
            warn_app_control(maybe=True)
            raise_error("Failed to check pixi environment")
    elif env["kind"] == "uv":
        cmd = ["uv", "sync"]
        env_dir = os.path.dirname(env["path"])
        if env_dir:
            cmd += ["--directory", env_dir]
        try:
            extras = calkit.environments.get_uv_extras(env)
        except ValueError as e:
            raise_error(str(e))
        for extra in extras:
            cmd += ["--extra", extra]
        if verbose:
            typer.echo(f"Running command: {cmd}")
        try:
            subprocess.check_call(cmd)
        except subprocess.CalledProcessError:
            warn_app_control(maybe=True)
            raise_error("Failed to check uv environment")
    elif env["kind"] in ("npm", "bun"):
        from calkit.environments import javascript

        try:
            javascript.check(env_name, env, verbose=verbose)
        except RuntimeError as e:
            warn_app_control(maybe=True)
            raise_error(str(e))
    elif (kind := env["kind"]) in ["uv-venv", "venv"]:
        if "path" not in env:
            raise_error("venv environments require a path")
        path = os.path.expandvars(env["path"])
        # Resolve the prefix on the fly if it isn't pinned in calkit.yaml
        prefix = env.get("prefix")
        if prefix is None:
            prefix = get_default_venv_prefix(envs, path, env_name)
        prefix = os.path.expandvars(prefix)
        lock_fpath = get_env_lock_fpath(
            env=env, env_name=env_name, as_posix=False
        )
        legacy_lock_fpath = get_env_lock_fpath(
            env=env, env_name=env_name, as_posix=False, legacy=True
        )
        alt_lock_fpaths = get_all_venv_lock_fpaths(
            env_name=env_name, as_posix=False
        )
        check_venv(
            path=path,
            prefix=prefix,
            use_uv=kind == "uv-venv",
            python=env.get("python"),
            lock_fpath=lock_fpath,
            alt_lock_fpaths_delete=[str(legacy_lock_fpath)],
            alt_lock_fpaths=alt_lock_fpaths,
            verbose=verbose,
        )
    elif env["kind"] == "renv":
        env_path = env.get("path")
        if env_path is None:
            raise_error("renv environments require a path to DESCRIPTION")
        check_renv(env_path=env_path, verbose=verbose, r_version=env.get("r"))
    elif env["kind"] == "matlab":
        from calkit.environments import matlab as env_matlab

        try:
            env_matlab.check(
                env_name,
                env,
                rebuild=rebuild,
                verbose=verbose,
                interactive=calkit.core.is_tty(),
            )
        except (ValueError, RuntimeError, OSError) as e:
            raise_error(f"Environment '{env_name}': {e}")
    elif env["kind"] == "octave":
        from calkit.environments import octave as env_octave

        try:
            env_octave.check(
                env_name,
                env,
                rebuild=rebuild,
                verbose=verbose,
                interactive=calkit.core.is_tty(),
            )
        except (ValueError, RuntimeError, OSError) as e:
            raise_error(f"Environment '{env_name}': {e}")
    elif env["kind"] == "matlab-docker":
        check_matlab_docker_env(
            env_name=env_name,
            output_fpath=get_env_lock_fpath(
                env=env, env_name=env_name, as_posix=False
            ),  # type: ignore
            rebuild=rebuild,
        )
    elif env["kind"] == "julia":
        env_path = env.get("path")
        if env_path is None:
            raise_error(
                "Julia environments require a path pointing to Project.toml"
            )
        julia_version = env.get("julia")
        if julia_version is None:
            raise_error("Julia environments require a Julia version")
        _check_julia_env(
            env_path=env_path,
            julia_version=julia_version,
            verbose=verbose,
            cache_key=env_name,
            force=rebuild,
        )
    elif env["kind"] in calkit.environments.SCHEDULER_KINDS:
        # Job-scheduler envs have no external manifest to validate; the
        # "check" is just writing a deterministic JSON lock file from the
        # env config so DVC stages that depend on the env get invalidated
        # when the config changes.
        write_scheduler_env_lock(env_name=env_name, env=env)
    elif env["kind"] == calkit.environments.SWITCH_KIND:
        # Checking a switch means checking what it picks here. Until a stage
        # has run with it, i.e., none depends on its lock, options on other
        # machines are locked too, where they can be reached, and every
        # option's lock is part of the switch's.
        switch_lock = os.path.join(
            calkit.environments.get_env_lock_dir(), env_name, "switch.json"
        )
        try:
            with open("dvc.lock") as f:
                ran = switch_lock.replace(os.sep, "/") in f.read()
        except OSError:
            ran = False
        try:
            options = calkit.environments.get_switch_options(env_name, envs)
        except ValueError as e:
            raise_error(str(e))
        for option in [] if ran else options:
            option_env = calkit.environments.get_env(option, envs) or {}
            option_lock = get_env_lock_fpath(
                env=option_env, env_name=option, as_posix=False
            )
            if (
                option_env.get("kind") != "system"
                or not option_env.get("lock")
                or not option_env.get("host")
                or calkit.environments.env_is_local(option_env)
                or (option_lock is not None and os.path.isfile(option_lock))
            ):
                continue
            try:
                check_environment(env_name=option, verbose=verbose)
            except typer.Exit:
                warn(
                    f"Option '{option}' of '{env_name}' couldn't be locked "
                    "from here, so it will be on its first check there"
                )
        try:
            calkit.environments.write_switch_env_lock(
                env_name, envs, relocked=None if ran else options
            )
            picked = calkit.environments.resolve_switch(env_name, envs)
        except ValueError as e:
            raise_error(str(e))
        if picked is None:
            warn(calkit.environments.describe_switch_no_match(env_name, env))
            return None
        if verbose:
            typer.echo(f"Environment '{env_name}' picks '{picked}' here")
        if env.get("lock"):
            machine_env = calkit.environments.switch_machine_lock_env(env)
            try:
                mismatch = calkit.environments.gate_system_env_lock(
                    env_name,
                    machine_env,
                    system_info=calkit.environments.picked_machine_info(
                        picked,
                        (calkit.environments.get_env(picked, envs) or {}),
                        ck_info,
                        lock=env.get("lock"),
                    ),
                )
            except ValueError as e:
                raise_error(f"Environment '{env_name}': {e}")
            if mismatch:
                warn(
                    calkit.environments.describe_system_env_lock_mismatch(
                        env_name, mismatch
                    )
                )
        lock_fpath = check_environment(
            env_name=picked, verbose=verbose, force=rebuild
        )
        calkit.environments.record_build_inputs(env_name, env)
        return lock_fpath
    elif env["kind"] == "system":
        # Nothing is installed or built for a system env; checking it means
        # making sure the machine is as the project requires, then reading
        # the properties it declared it depends on and recording them, so
        # stages depending on the env see them change.
        if calkit.environments.env_is_local(env):
            try:
                calkit.check_requirements(
                    requirements=env.get("requirements", [])
                )
                # A mismatch warns, and stages that need to run are
                # skipped, or fail at the gate in 'xenv'
                mismatch = calkit.environments.gate_system_env_lock(
                    env_name, env
                )
                if mismatch:
                    warn(
                        calkit.environments.describe_system_env_lock_mismatch(
                            env_name, mismatch
                        )
                    )
            except ValueError as e:
                # A requirement that isn't met, or a property that can't be
                # locked -- a misspelled one, or a tool that isn't
                # installed. Both are the user's to fix. The remote branch
                # below already reports these; this one used to let them
                # out as a traceback.
                raise_error(f"Environment '{env_name}': {e}")
        else:
            # For a host that isn't this one, checking means getting to the
            # point where we can actually reach it -- better sorted out here
            # than partway through a pipeline -- and reading the properties
            # from that machine, since those are the ones the results
            # depend on.
            import calkit.workspace as workspace
            from calkit.core import is_tty

            interactive = is_tty()
            ck_info = calkit.load_calkit_info()
            try:
                # Anything written as ${CK_SSH_HOST} is the first thing to
                # be missing for anyone but the project's author, since a
                # project shares its calkit.yaml but not its .env
                env = dict(env)
                for key in workspace.CONNECTION_FIELDS:
                    if isinstance(env.get(key), str):
                        env[key] = workspace.expand_with_prompts(
                            env[key],
                            interactive=interactive,
                            described_as=(
                                f"environment '{env_name}' "
                                f"{key.replace('_', ' ')}"
                            ),
                        )
                ws = workspace.Workspace.from_env(
                    env=env,
                    env_name=env_name,
                    ck_info=ck_info,
                )
                # Reassigned: a key created during setup belongs to the
                # workspace we go on to use
                ws = workspace.ensure_reachable(
                    ws, interactive=interactive, verbose=verbose
                )
                # Calkit is needed there to read the machine's properties,
                # and to activate an inner env, but an environment that
                # only dispatches a command never calls it. A declared
                # machine ID needs it for the same reason a lock does: the
                # far end is what reports its own ID, so it has to be asked.
                # Requirements only need it when one of them asks about the
                # machine itself rather than about what's installed on it.
                locks = bool(env.get("lock"))
                requirements = env.get("requirements", []) or []
                needs_system_info = (
                    locks
                    or bool(ws.machine_id)
                    or workspace.requirements_need_system_info(requirements)
                )
                workspace.ensure_calkit_installed(
                    ws,
                    interactive=interactive,
                    required=needs_system_info,
                    verbose=verbose,
                )
                system_info = None
                if needs_system_info:
                    system_info = workspace.remote_system_info(
                        ws,
                        apps=calkit.environments.lock_app_names(
                            env.get("lock")
                        ),
                    )
                    # Before anything else is decided from it, so a
                    # mismatched machine is reported rather than measured
                    # and recorded as what results depend on
                    workspace.verify_machine_id(ws, system_info)
                # Before the lock: a machine that doesn't meet the project's
                # requirements shouldn't have its properties written down as
                # though stages had run there.
                workspace.check_requirements(
                    ws,
                    requirements,
                    system_info=system_info,
                    verbose=verbose,
                )
                mismatch = calkit.environments.gate_system_env_lock(
                    env_name, env, system_info=system_info
                )
                if mismatch:
                    warn(
                        calkit.environments.describe_system_env_lock_mismatch(
                            env_name, mismatch
                        )
                    )
            except ValueError as e:
                raise_error(f"Environment '{env_name}': {e}")
    elif env["kind"] == "nix":
        check_nix_env(env=env, verbose=verbose)
    elif env["kind"] == "texlive":
        from calkit.environments import texlive as env_texlive

        try:
            env_texlive.check(env_name, env, rebuild=rebuild, verbose=verbose)
        except (ValueError, RuntimeError, OSError) as e:
            raise_error(f"Environment '{env_name}': {e}")
    else:
        raise_error(f"Environment kind '{env['kind']}' not supported")
    calkit.environments.record_build_inputs(env_name, env)
    return get_env_lock_fpath(env=env, env_name=env_name, as_posix=False)


@check_app.command(
    name="julia-env",
    help=(
        "Check a Julia environment and instantiate only when project, "
        "manifest, and package cache state have changed."
    ),
)
def check_julia_env(
    env_path: Annotated[
        str,
        typer.Argument(help="Path to Julia Project.toml file."),
    ] = "Project.toml",
    julia_version: Annotated[
        str | None,
        typer.Option(
            "--julia",
            help="Julia version to enforce (e.g., 1.11).",
        ),
    ] = None,
    verbose: Annotated[
        bool, typer.Option("--verbose", help="Print verbose output.")
    ] = False,
) -> str:
    return _check_julia_env(
        env_path=env_path,
        julia_version=julia_version,
        verbose=verbose,
    )


@check_app.command(
    name="envs",
    help="Check that all environments are up-to-date.",
)
@check_app.command(name="environments")
def check_environments(
    verbose: Annotated[
        bool, typer.Option("--verbose", help="Print verbose output.")
    ] = False,
) -> None:
    """Check that the project's environments are up to date.

    Subprojects' environments are checked too, as 'calkit run' does, and so
    are those that stages' scripts declare.
    """

    def get_script_paths(info: dict) -> list[str]:
        # Each item's, for an iterated stage that runs one script per item
        from calkit.environments.inline import get_stage_script_path
        from calkit.pipeline import get_stage_items

        paths: list[str] = []
        stages = (info.get("pipeline") or {}).get("stages") or {}
        for name, stage in stages.items():
            if not isinstance(stage, dict) or stage.get("frozen"):
                continue
            items = get_stage_items(name, stage, params=info.get("parameters"))
            for item in items.values():
                path = get_stage_script_path(item)
                if path is not None and path not in paths:
                    paths.append(path)
        return paths

    ck_info = calkit.load_calkit_info()
    projects = list(calkit.iter_projects(ck_info=ck_info))
    script_paths = {wdir: get_script_paths(info) for wdir, info in projects}
    if not any(
        info.get("environments") or script_paths[wdir]
        for wdir, info in projects
    ):
        typer.echo("No environments defined in calkit.yaml")
        return
    # Set any project-level environmental variables before checking
    # environments
    dotenv.load_dotenv(dotenv_path=".env", verbose=verbose)
    failures = []
    for wdir, info in projects:
        # A parent's variables apply to its subprojects even if it has no
        # environments of its own, as in 'calkit run'
        calkit.set_env_vars(ck_info=info, cli=True)
        if not info.get("environments") and not script_paths[wdir]:
            continue
        # check_environment reads the project it's in, so go there
        with calkit.in_project(wdir):
            names = list(info.get("environments") or {})
            names += [p for p in script_paths[wdir] if os.path.isfile(p)]
            for env_name in names:
                env = (info.get("environments") or {}).get(env_name) or {}
                if env.get("kind") in calkit.environments.KINDS_NO_CHECK:
                    if verbose:
                        typer.echo(
                            f"Skipping check for {env['kind']} env "
                            f"'{env_name}'"
                        )
                    continue
                qualified = calkit.qualify_with_project(wdir, env_name)
                typer.echo(f"Checking environment: '{qualified}'")
                try:
                    check_environment(env_name=env_name, verbose=verbose)
                except typer.Exit:
                    # The check reported its own reason through raise_error,
                    # which has already printed it. Repeating it here would
                    # replace a real message ("Unknown system property to
                    # lock: ...") with the exit code, since that is all this
                    # exception carries.
                    failures.append(qualified)
                except Exception as e:
                    warn(f"Error checking environment '{qualified}': {e}")
                    failures.append(qualified)
    if failures:
        raise_error(
            f"Failed to check the following environments: {', '.join(failures)}"
        )


def _renv_snapshot_from_description(
    env_dir: str, verbose: bool, rscript: str
) -> None:
    """Install packages from DESCRIPTION and (re)write renv.lock.

    Used to create the initial lock, to add newly declared packages, and as a
    fallback when an existing lock can't be restored (e.g. its versions don't
    build against the installed R version).
    """
    hydrate_cmd = [
        rscript,
        "--vanilla",
        "-e",
        "renv::load(); renv::hydrate()",
    ]
    if verbose:
        typer.echo(f"Running: {' '.join(hydrate_cmd)}")
    try:
        subprocess.check_call(hydrate_cmd, cwd=env_dir)
    except subprocess.CalledProcessError:
        # Hydrate may fail if some packages aren't available; snapshot anyway
        if verbose:
            typer.echo("Warning: hydrate had issues, continuing to snapshot")
    snapshot_cmd = [
        rscript,
        "--vanilla",
        "-e",
        "renv::load(); renv::snapshot(type='explicit', prompt=FALSE)",
    ]
    if verbose:
        typer.echo(f"Running: {' '.join(snapshot_cmd)}")
    try:
        subprocess.check_call(snapshot_cmd, cwd=env_dir)
    except subprocess.CalledProcessError:
        raise_error(f"Failed to snapshot renv in {env_dir}")


@check_app.command(name="renv")
def check_renv(
    env_path: Annotated[
        str,
        typer.Argument(
            help="Path to DESCRIPTION file or renv environment directory."
        ),
    ],
    verbose: Annotated[
        bool, typer.Option("--verbose", help="Print verbose output.")
    ] = False,
    r_version: Annotated[
        str | None,
        typer.Option(
            "--r-version", help="R version; defaults to the lock file's."
        ),
    ] = None,
) -> None:
    """Check an renv R environment, initializing if needed."""
    from calkit.environments import renv

    # Get the directory containing the DESCRIPTION file
    if env_path.endswith("DESCRIPTION"):
        env_dir = os.path.dirname(env_path)
    else:
        # Assume it's already a directory
        env_dir = env_path
    if not env_dir:
        env_dir = "."
    if verbose:
        typer.echo(f"Checking renv environment in: {env_dir}")
    # Use the R the environment needs, installing it if possible
    rscript = renv.find_rscript(env_dir, r_version, install=True)
    if rscript is None:
        raise_error(renv.describe_missing_r(env_dir, r_version))
    used_version = renv.get_r_version(rscript)
    locked_version = renv.get_locked_r_version(env_dir)
    # First, ensure renv is installed in that R
    # Use --vanilla to avoid loading .Rprofile which would activate renv
    if verbose:
        typer.echo("Ensuring renv is installed")
    install_cmd = [
        rscript,
        "--vanilla",
        "-e",
        (
            "options(repos = c(CRAN = 'https://cloud.r-project.org')); "
            "if (!requireNamespace('renv', quietly=TRUE)) "
            "install.packages('renv')"
        ),
    ]
    try:
        subprocess.check_call(install_cmd)
    except subprocess.CalledProcessError:
        raise_error("Failed to install renv package")
    # Check if DESCRIPTION and renv.lock exist
    lock_path = os.path.join(env_dir, "renv.lock")
    description_path = os.path.join(env_dir, "DESCRIPTION")
    # Verify DESCRIPTION exists
    if not os.path.isfile(description_path):
        raise_error(
            f"DESCRIPTION file not found at {description_path}. "
            "Cannot initialize renv environment."
        )
    # If renv.lock doesn't exist, initialize renv and create lock from
    # DESCRIPTION
    if not os.path.isfile(lock_path):
        if verbose:
            typer.echo("Initializing renv environment")
        # Initialize renv with bare=TRUE to set up directory structure
        init_cmd = [rscript, "--vanilla", "-e", "renv::init(bare=TRUE)"]
        if verbose:
            typer.echo(f"Running: {' '.join(init_cmd)}")
        try:
            subprocess.check_call(init_cmd, cwd=env_dir)
        except subprocess.CalledProcessError:
            raise_error(f"Failed to initialize renv in {env_dir}")
        # Install packages from DESCRIPTION and write the lock file
        if verbose:
            typer.echo("Setting up environment from DESCRIPTION")
        _renv_snapshot_from_description(
            env_dir, verbose=verbose, rscript=rscript
        )
    else:
        # A lock file exists, so treat it as the source of truth: restore the
        # library to the exact recorded versions rather than re-resolving from
        # DESCRIPTION (which would bump packages and overwrite the lock).
        if verbose:
            typer.echo("Restoring library from lockfile")
        # Restoring rewrites this for whichever version of renv is installed
        activate_path = os.path.join(env_dir, "renv", "activate.R")
        activate_content = None
        if os.path.isfile(activate_path):
            with open(activate_path, "rb") as fb:
                activate_content = fb.read()
        restore_cmd = [
            rscript,
            "--vanilla",
            "-e",
            "renv::load(); renv::restore(prompt=FALSE)",
        ]
        if verbose:
            typer.echo(f"Running: {' '.join(restore_cmd)}")
        try:
            subprocess.check_call(restore_cmd, cwd=env_dir)
            restored = True
        except subprocess.CalledProcessError:
            restored = False
        # What's locked was for another version of R than the one declared
        new_r = (
            r_version is not None
            and locked_version is not None
            and not renv.satisfies(locked_version, r_version)
        )
        if restored and not new_r and activate_content is not None:
            with open(activate_path, "wb") as fb:
                fb.write(activate_content)
        if not restored:
            # The locked versions couldn't be installed (e.g. they don't build
            # against the installed R version). Fall back to re-resolving from
            # DESCRIPTION, which updates renv.lock to a working set.
            warn(
                f"Could not restore renv environment in {env_dir} from "
                "renv.lock; the locked versions may be incompatible with the "
                "installed R version. Re-resolving from DESCRIPTION and "
                "updating renv.lock."
            )
            _renv_snapshot_from_description(
                env_dir, verbose=verbose, rscript=rscript
            )
        else:
            # Only update the lock if DESCRIPTION declares dependencies the
            # lock doesn't cover (e.g. the user added a package). After the
            # restore the library matches the lock, so status is unsynchronized
            # only when DESCRIPTION and the lock genuinely disagree---not merely
            # because packages were missing on a fresh checkout.
            if verbose:
                typer.echo("Checking if DESCRIPTION matches lockfile")
            in_sync = not new_r and not renv.get_missing_packages(env_dir)
            status_cmd = [
                rscript,
                "--vanilla",
                "-e",
                "renv::load(); cat(renv::status()$synchronized)",
            ]
            # renv also calls a project out of sync if R's version differs, e.g.,
            # in its patch, which is no reason to lock it again
            if in_sync and used_version == locked_version:
                try:
                    result = subprocess.run(
                        status_cmd,
                        cwd=env_dir,
                        capture_output=True,
                        text=True,
                        check=True,
                    )
                    in_sync = "TRUE" in result.stdout
                except subprocess.CalledProcessError:
                    # Keep the lock rather than risk clobbering it
                    if verbose:
                        typer.echo(
                            "Warning: status check failed, keeping lock"
                        )
            if not in_sync:
                if verbose:
                    typer.echo("DESCRIPTION changed; updating lockfile")
                _renv_snapshot_from_description(
                    env_dir, verbose=verbose, rscript=rscript
                )
            elif verbose:
                typer.echo("Lockfile is already in sync with DESCRIPTION")


@check_app.command(name="docker-env")
def check_docker_env(
    tag: Annotated[str, typer.Argument(help="Image tag.")],
    fpath: Annotated[
        str | None,
        typer.Option(
            "-i", "--input", help="Path to input Dockerfile, if applicable."
        ),
    ] = None,
    lock_fpath: Annotated[
        str | None,
        typer.Option(
            "--output",
            "-o",
            help=(
                "Path to which existing environment should be exported. "
                "If not specified, will have the same filename with '-lock' "
                "appended to it, keeping the same extension."
            ),
        ),
    ] = None,
    alt_lock_fpaths: Annotated[
        list[str],
        typer.Option(
            "--input", help="Alternative lock file input paths to read."
        ),
    ] = [],
    alt_lock_fpaths_delete: Annotated[
        list[str],
        typer.Option(
            "--input-delete",
            help=(
                "Alternative lock input file paths to read and "
                "remove (i.e., legacy paths)."
            ),
        ),
    ] = [],
    platform: Annotated[
        str | None,
        typer.Option(
            "--platform",
            help=(
                "Platform to pull and run the image as, e.g., "
                "'linux/amd64'. Also used when building, unless "
                "--platform-build says otherwise."
            ),
        ),
    ] = None,
    user: Annotated[
        str | None,
        typer.Option("--user", help="Which user to run the container as."),
    ] = None,
    wdir: Annotated[
        str | None,
        typer.Option("--wdir", help="Working directory inside the container."),
    ] = None,
    deps: Annotated[
        list[str],
        typer.Option(
            "--dep",
            "-d",
            help="Declare an explicit dependency for this Docker image.",
        ),
    ] = [],
    env_vars: Annotated[
        list[str],
        typer.Option(
            "--env-var",
            "-e",
            help="Declare an explicit environment variable for the container.",
        ),
    ] = [],
    ports: Annotated[
        list[str],
        typer.Option(
            "--port",
            "-p",
            help="Declare an explicit port for the container.",
        ),
    ] = [],
    gpus: Annotated[
        str | None,
        typer.Option(
            "--gpus",
            "-g",
            help="Declare an explicit GPU requirement for the container.",
        ),
    ] = None,
    args: Annotated[
        list[str],
        typer.Option(
            "--arg",
            "-a",
            help="Declare an explicit run argument for the container.",
        ),
    ] = [],
    build_platforms: Annotated[
        list[str],
        typer.Option(
            "--platform-build",
            help=(
                "Platform to build the image for, as opposed to --platform, "
                "which is the one it's pulled and run as. Repeat for a "
                "multi-platform image, which requires a registry."
            ),
        ),
    ] = [],
    registry: Annotated[
        str | None,
        typer.Option(
            "--registry",
            help=(
                "Registry prefix to push built images to and pull them from, "
                "e.g., 'ghcr.io/someone/some-project', or 'none' to disable."
            ),
        ),
    ] = None,
    lock_archs: Annotated[
        list[str],
        typer.Option(
            "--lock-arch",
            help=(
                "Architecture to write an additional lock file for, "
                "alongside this machine's, or with --platform, the "
                "platform's, e.g., 'amd64'."
            ),
        ),
    ] = [],
    quiet: Annotated[
        bool, typer.Option("--quiet", "-q", help="Be quiet.")
    ] = False,
    rebuild: Annotated[
        bool,
        typer.Option(
            "--rebuild",
            help="Build the image from scratch, pulling its base image, "
            "rather than reusing a cached or locked one.",
        ),
    ] = False,
) -> None:
    """Check that Docker environment is up-to-date."""
    from calkit.environments import docker as env_docker

    env_docker.check_image(
        tag=tag,
        fpath=fpath,
        lock_fpath=lock_fpath,
        alt_lock_fpaths=alt_lock_fpaths,
        alt_lock_fpaths_delete=alt_lock_fpaths_delete,
        platform=platform,
        user=user,
        wdir=wdir,
        deps=deps,
        env_vars=env_vars,
        ports=ports,
        gpus=gpus,
        args=args,
        build_platforms=build_platforms,
        registry=registry,
        lock_archs=lock_archs,
        quiet=quiet,
        rebuild=rebuild,
    )


@check_app.command(
    name="conda-env",
    help="Check a conda environment and rebuild if necessary.",
)
def check_conda_env(
    env_fpath: Annotated[
        str,
        typer.Option(
            "--file", "-f", help="Path to conda environment YAML file."
        ),
    ] = "environment.yml",
    output_fpath: Annotated[
        str | None,
        typer.Option(
            "--output",
            "-o",
            help=(
                "Path to which existing environment should be exported. "
                "If not specified, will have the same filename with '-lock' "
                "appended to it, keeping the same extension."
            ),
        ),
    ] = None,
    alt_lock_fpaths: Annotated[
        list[str],
        typer.Option("--input", help="Alternative lock file input paths."),
    ] = [],
    alt_lock_fpaths_delete: Annotated[
        list[str],
        typer.Option(
            "--input-delete",
            help="Alternative lock file input paths to delete after use.",
        ),
    ] = [],
    relaxed: Annotated[
        bool,
        typer.Option(
            "--relaxed", help="Treat conda and pip dependencies as equivalent."
        ),
    ] = False,
    quiet: Annotated[
        bool, typer.Option("--quiet", "-q", help="Be quiet.")
    ] = False,
    prefix: Annotated[
        str | None,
        typer.Option(
            "--prefix",
            help="Where the environment is kept, overriding the spec's.",
        ),
    ] = None,
) -> None:
    log_func: Callable[..., None]
    if quiet:
        log_func = functools.partial(typer.echo, file=open(os.devnull, "w"))
    else:
        log_func = typer.echo
    try:
        calkit.conda.check_env(
            env_fpath=env_fpath,
            lock_fpath=output_fpath,
            alt_lock_fpaths=alt_lock_fpaths,
            alt_lock_fpaths_delete=alt_lock_fpaths_delete,
            log_func=log_func,
            relaxed=relaxed,
            verbose=not quiet,
            prefix=prefix,
        )
    except Exception as e:
        warn_app_control(output=str(e), maybe=True)
        raise_error(f"Failed to check conda environment: {e}")


@check_app.command(name="venv")
def check_venv(
    path: Annotated[
        str, typer.Argument(help="Path to requirements file.")
    ] = "requirements.txt",
    prefix: Annotated[str, typer.Option("--prefix", help="Prefix.")] = ".venv",
    lock_fpath: Annotated[
        str | None,
        typer.Option(
            "--output",
            "-o",
            help=(
                "Path to which existing environment should be exported. "
                "If not specified, will have the same filename with '-lock' "
                "appended to it, keeping the same extension."
            ),
        ),
    ] = None,
    alt_lock_fpaths: Annotated[
        list[str],
        typer.Option("--input", help="Alternative lock file input paths."),
    ] = [],
    alt_lock_fpaths_delete: Annotated[
        list[str],
        typer.Option(
            "--input-delete",
            help="Alternative lock file input paths to delete after use.",
        ),
    ] = [],
    wdir: Annotated[
        str | None,
        typer.Option(
            "--wdir",
            help="Working directory. Defaults to current working directory.",
        ),
    ] = None,
    use_uv: Annotated[bool, typer.Option("--uv", help="Use uv.")] = True,
    python: Annotated[
        str | None,
        typer.Option(
            "--python", help="Python version to specify if using uv."
        ),
    ] = None,
    quiet: Annotated[
        bool, typer.Option("--quiet", help="Do not print any output")
    ] = False,
    verbose: Annotated[
        bool, typer.Option("--verbose", help="Print verbose output.")
    ] = False,
) -> None:
    """Check a Python virtual environment (uv or virtualenv)."""
    kind = "uv-venv" if use_uv else "venv"
    create_cmd = (
        ["uv", "venv"] if kind == "uv-venv" else ["python", "-m", "venv"]
    )
    pip_cmd = "pip" if kind == "venv" else "uv pip"
    pip_freeze_cmd = f"{pip_cmd} freeze"
    if kind == "uv-venv":
        pip_freeze_cmd += " --color never"
    else:
        pip_freeze_cmd += " --no-color"
    pip_install_args = "-q" if quiet else ""
    if python is not None and not use_uv:
        raise_error("Python version cannot be specified if not using uv")
    if python is not None and use_uv:
        create_cmd += ["--python", python]
        pip_install_args += f" --python {python}"
    # Ensure prefix is natively formatted for the OS
    prefix = os.path.normpath(prefix)
    prefix_full_path = (
        prefix if os.path.isabs(prefix) else os.path.join(wdir or ".", prefix)
    )

    def create_venv() -> None:
        if verbose:
            typer.echo(f"Creating {kind} at {prefix}")
        try:
            subprocess.check_call(create_cmd + [prefix], cwd=wdir)
        except subprocess.CalledProcessError:
            warn_app_control(maybe=True)
            raise_error(f"Failed to create {kind} at {prefix}")
        # Put a gitignore file in the env dir if one doesn't exist
        gitignore_fpath = os.path.join(prefix_full_path, ".gitignore")
        if not os.path.isfile(gitignore_fpath):
            with open(gitignore_fpath, "w") as f:
                f.write("*\n")

    def venv_was_moved() -> bool:
        """Check if the venv's activate script points somewhere else.

        Renaming or moving a project leaves the absolute path baked into the
        activate script pointing at the old location, so activating prepends a
        nonexistent directory to PATH and commands silently resolve to whatever
        is outside the environment.
        """
        if _platform.system() == "Windows":
            activate_fpath = os.path.join(
                prefix_full_path, "Scripts", "activate.bat"
            )
        else:
            activate_fpath = os.path.join(prefix_full_path, "bin", "activate")
        if not os.path.isfile(activate_fpath):
            return True
        with open(activate_fpath) as f:
            content = f.read()
        this_prefix = os.path.abspath(prefix_full_path)
        return os.path.normcase(this_prefix) not in os.path.normcase(content)

    if not os.path.isdir(prefix_full_path):
        create_venv()
    elif venv_was_moved():
        if not quiet:
            typer.echo(f"Recreating {kind} at {prefix} since it was moved")
        # uv refuses to create over an existing env, and packages are
        # reinstalled from the lock file below
        try:
            shutil.rmtree(prefix_full_path)
            create_venv()
        except OSError as e:
            # Removal can fail if the environment is in use, e.g., on Windows,
            # where files can't be removed while open, in which case we keep
            # it and let the install below attempt a rebuild
            warn(f"Failed to remove {kind} at {prefix}: {e}")
    if lock_fpath is None:
        fname, ext = os.path.splitext(path)
        lock_fpath = fname + "-lock" + ext

    def full(fpath: str) -> str:
        return os.path.join(wdir or "", fpath)

    lock_fpath_full = full(lock_fpath)
    lock_dir = os.path.dirname(lock_fpath_full)
    if lock_dir:
        os.makedirs(lock_dir, exist_ok=True)
    # Use main lock file if exists, else try alternatives (including legacy)
    reqs_to_use = lock_fpath
    used_legacy_lock = None
    if not os.path.isfile(lock_fpath_full):
        for alt_fpath in alt_lock_fpaths:
            if os.path.isfile(full(alt_fpath)):
                reqs_to_use = alt_fpath
                if verbose:
                    typer.echo(f"Using alternative lock file: {alt_fpath}")
                break
        for legacy_fpath in alt_lock_fpaths_delete:
            if os.path.isfile(full(legacy_fpath)):
                reqs_to_use = legacy_fpath
                used_legacy_lock = legacy_fpath
                if verbose:
                    typer.echo(f"Using legacy lock file: {legacy_fpath}")
                break
    activate_cmd = calkit.environments.get_venv_activate_cmd(prefix)

    def venv_python_version() -> str | None:
        """The Python version a plain venv was created with."""
        if _platform.system() == "Windows":
            exe = os.path.join(prefix_full_path, "Scripts", "python.exe")
        else:
            exe = os.path.join(prefix_full_path, "bin", "python")
        try:
            return subprocess.check_output(
                [
                    exe,
                    "-c",
                    "import platform; print(platform.python_version())",
                ],
                text=True,
            ).strip()
        except (OSError, subprocess.CalledProcessError):
            return None

    def is_local(line: str) -> bool:
        """Whether a frozen requirement names a path on this machine."""
        line = line.strip()
        if line.startswith(("-e ", "--editable")):
            return re.match(r"^(-e|--editable)[\s=]+\w+\+", line) is None
        return re.search(r"@\s*file:", line) is not None

    recorded_hash = calkit.environments.read_env_spec_hash(lock_fpath, wdir)
    spec_hash = calkit.environments.env_spec_hash(full(path), python=python)
    # A lock resolved from the current spec is an input, not rewritten here
    lock_is_current = (
        os.path.isfile(lock_fpath_full) and recorded_hash == spec_hash
    )

    def pip_install_and_freeze(reqs_arg: str) -> None:
        check_cmd = (
            f"{activate_cmd} && {pip_cmd} install {pip_install_args} "
            f"{reqs_arg}"
        )
        if not lock_is_current:
            check_cmd += f" && {pip_freeze_cmd} > {lock_fpath}"
        check_cmd += " && deactivate"
        if verbose:
            typer.echo(f"Running command: {check_cmd}")
        try:
            with open(lock_fpath_full, encoding="utf-8") as f:
                lock_before = f.read()
        except OSError:
            lock_before = None
        subprocess.run(check_cmd, shell=True, cwd=wdir, check=True)
        if lock_is_current:
            return
        # Local packages are installed from the spec, since their paths
        # differ between machines
        # Read as written, since pip writes it through the shell, e.g., with
        # CRLF on Windows, whatever Git checks it out with
        with open(lock_fpath_full, encoding="utf-8", newline="") as f:
            written = f.read()
        frozen = written.replace("\r\n", "\n")
        lock = "".join(
            ln for ln in frozen.splitlines(keepends=True) if not is_local(ln)
        )
        newline = calkit.git.get_checkout_newline(lock_fpath_full)
        if lock != frozen or (
            newline is not None and lock.replace("\n", newline) != written
        ):
            with open(
                lock_fpath_full, "w", encoding="utf-8", newline=newline
            ) as f:
                f.write(lock)
        lock_changed = lock != lock_before
        # All platforms are relocked together, so they agree; an existing
        # lock that matches is adopted as is, and one with no record is
        # only added to
        spec_changed = recorded_hash != spec_hash
        adopted = recorded_hash is None and not lock_changed
        if (lock_changed or spec_changed) and not adopted:
            calkit.environments.write_cross_platform_venv_locks(
                spec_fpath=path,
                lock_fpath=lock_fpath,
                python_version=python or venv_python_version(),
                wdir=wdir,
                verbose=verbose,
                relock=spec_changed and recorded_hash is not None,
            )
        # Last, so an interrupted relock isn't taken as current
        calkit.environments.write_env_spec_hash(
            lock_fpath, spec_hash, wdir=wdir
        )
        # Delete legacy lock file after use
        if used_legacy_lock:
            try:
                os.remove(full(used_legacy_lock))
                if verbose:
                    typer.echo(
                        "Deleted legacy lock file after use: "
                        f"{used_legacy_lock}"
                    )
            except Exception as e:
                if verbose:
                    typer.echo(
                        "Failed to delete legacy lock file "
                        f"{used_legacy_lock}: {e}"
                    )

    # A lock resolved from an older spec would bring back what the spec no
    # longer has, as would the env built from it, so both start over
    dep_file_txt = f"-r {path}"
    if recorded_hash is not None and recorded_hash != spec_hash:
        if verbose:
            typer.echo(f"Rebuilding {kind} at {prefix} since its spec changed")
        try:
            shutil.rmtree(prefix_full_path)
            create_venv()
        except OSError as e:
            warn(f"Failed to remove {kind} at {prefix}: {e}")
    elif os.path.isfile(full(reqs_to_use)):
        # If the lock file exists, try to install with that
        dep_file_txt += f" -r {reqs_to_use}"
    try:
        pip_install_and_freeze(dep_file_txt)
    except subprocess.CalledProcessError:
        # Try to rebuild after removing the prefix
        try:
            if verbose:
                typer.echo(
                    f"Removing existing {kind} at {prefix} and rebuilding"
                )
            if os.path.isdir(prefix_full_path):
                # This can fail if the environment is in use, e.g., on
                # Windows, where files can't be removed while open, in which
                # case we keep it and fall back to rebuilding from the spec
                shutil.rmtree(prefix_full_path)
            create_venv()
            pip_install_and_freeze(dep_file_txt)
        except (subprocess.CalledProcessError, OSError):
            if lock_is_current:
                warn_app_control(maybe=True)
                raise_error(
                    f"Failed to create {kind} at {prefix} from its lock file "
                    f"({lock_fpath}), which matches the spec ({path}). "
                    "Rebuilding from the spec would leave the environment "
                    "out of sync with its lock; delete the lock file to "
                    "re-resolve it, which reruns stages that depend on it"
                )
            warn(
                f"Failed to create environment from lock file ({reqs_to_use}); "
                f"attempting rebuild from input file {path}"
            )
            # Since we failed to use the lock file, rebuild from the spec
            try:
                pip_install_and_freeze(f"-r {path}")
            except subprocess.CalledProcessError:
                warn_app_control(maybe=True)
                raise_error(f"Failed to check {kind} from input file {path}")


@check_app.command(name="matlab-docker-env")
def check_matlab_docker_env(
    env_name: Annotated[
        str,
        typer.Option("--name", "-n", help="Environment name in calkit.yaml."),
    ],
    output_fpath: Annotated[str, typer.Option("--output", "-o")],
    rebuild: Annotated[
        bool,
        typer.Option("--rebuild", help="Rebuild the image from scratch."),
    ] = False,
) -> None:
    """Check a MATLAB Docker environment matches its spec and export a JSON
    lock file.
    """
    ck_info = calkit.load_calkit_info()
    environments = ck_info.get("environments", {})
    found = calkit.environments.get_env(env_name, environments)
    if found is None:
        raise_error(f"Environment '{env_name}' not found in calkit.yaml")
    env = found
    if env.get("kind") != "matlab-docker":
        raise_error(
            f"Environment '{env_name}' is not a MATLAB Docker environment"
        )
    if "version" not in env:
        raise_error("A MATLAB version must be specified")
    typer.echo(f"Checking MATLAB environment '{env_name}'")
    # First generate a Dockerfile for this environment
    out_dir = os.path.join(".calkit", "envs", env_name)
    os.makedirs(out_dir, exist_ok=True)
    dockerfile_fpath = os.path.join(out_dir, "Dockerfile")
    calkit.matlab.create_dockerfile(
        matlab_version=env["version"],
        additional_products=env.get("products", []),
        write=True,
        fpath_out=dockerfile_fpath,
    )
    # Now check that Docker environment
    tag = calkit.matlab.get_docker_image_name(
        ck_info=ck_info,
        env_name=env_name,
    )
    from calkit.environments import docker as env_docker

    # Kept on this machine, with no registry to push to, nor archived with a
    # release, since a MATLAB image isn't ours to redistribute. MathWorks'
    # images are only for linux/amd64, so there's one lock.
    env_docker.check_image(
        tag=tag,
        fpath=dockerfile_fpath,
        lock_fpath=output_fpath,
        platform="linux/amd64",
        rebuild=rebuild,
        env_name=env_name,
    )


@check_app.command(
    name="deps|dependencies",
    hidden=True,
    help=(
        "Check that a project's system-level requirements are met "
        "(alias for 'reqs')."
    ),
)
@check_app.command(name="reqs|requirements")
def check_project_requirements(
    names: Annotated[
        list[str] | None,
        typer.Argument(
            help=(
                "Only check requirements with these names, e.g., an app's, "
                "wherever they're declared."
            ),
        ),
    ] = None,
    app_env_name: Annotated[
        str | None,
        typer.Option(
            "--env",
            "-e",
            help=(
                "Look for the apps named in this environment (rather "
                "than checking the project's requirements)."
            ),
        ),
    ] = None,
    verbose: Annotated[
        bool,
        typer.Option(
            "--verbose",
            "-v",
            # Each requirement is always listed now, so this only says more
            # about loading .env
            hidden=True,
        ),
    ] = False,
    no_cache: Annotated[
        bool,
        typer.Option(
            "--no-cache",
            help=(
                "Re-probe every setup requirement, ignoring (and clearing) "
                "the cache at .calkit/local/dep-checks.sqlite."
            ),
        ),
    ] = False,
    stale_only: Annotated[
        bool,
        typer.Option(
            "--stale",
            help=(
                "Only check what 'calkit run' needs now: the project's "
                "requirements, and those of out-of-date stages and their "
                "environments."
            ),
        ),
    ] = False,
    install: Annotated[
        bool,
        typer.Option(
            "--install",
            help=(
                "Install or set up what's missing without asking, e.g., in "
                "CI: apps Calkit can install, fonts, and setup commands."
            ),
        ),
    ] = False,
) -> None:
    """Check that this machine meets the project's requirements.

    That's the project's own, and those of every stage and environment,
    including the app each environment is built with, e.g., Conda, and the
    one a stage's kind runs, e.g., Word, so this says whether the whole
    project can run here. One that runs in its stage's environment, e.g.,
    Inkscape in a Docker one, is asked for there, which checks the
    environment first. Subprojects' are checked too. On a terminal,
    what's missing is offered, as by 'calkit run', and with '--install' it's
    installed or set up without asking. Those of an environment
    on another machine are checked there, by 'calkit run'.

    With names, only requirements with those names are checked, e.g.,
    'calkit check reqs inkscape docker', to debug them. With '--env' too,
    each is an app looked for in that environment, by asking its version
    there, whether or not anything requires it, e.g.,
    'calkit check reqs soffice --env libreoffice'.
    """
    import contextlib
    import io

    import calkit.environments as envs_mod
    import calkit.markdown
    import calkit.pipeline
    import calkit.progress
    from calkit.core import _normalize_requirement

    def select(requirements: list) -> list:
        """Get those with the name asked for, if one is, and any that
        can't be read, which checking them says."""
        if names is None:
            return requirements
        selected = []
        for req in requirements:
            try:
                req_name = str(_normalize_requirement(req)["name"]).lower()
            except ValueError:
                selected.append(req)
                continue
            if req_name in names:
                names_found.add(req_name)
                selected.append(req)
        return selected

    def check(
        where: str,
        requirements: list | None = None,
        ck_info: dict | None = None,
    ) -> bool:
        """Check some requirements, or a project's own, listing how each is
        met, and what isn't rather than stopping, so everything is reported
        at once, and return whether they're all met. With a name asked for,
        only those with it are checked, and nothing is said without any."""
        if requirements is not None:
            requirements = select(requirements)
        elif names is not None:
            try:
                own = calkit.get_requirements(ck_info or {})
                # Git is required of a project whether or not it's declared
                if not any(
                    r["kind"] == "app" and r["name"] == "git"
                    for r in map(_normalize_requirement, own)
                ):
                    own.append("git")
                requirements = select(own)
                ck_info = None
            except ValueError:
                # Said by the check
                pass
        if requirements is not None and not requirements:
            return True
        typer.echo(f"Checking requirements of {where}")
        try:
            calkit.check_requirements(
                ck_info=ck_info,
                requirements=requirements,
                use_cache=not no_cache,
                checked=checked,
                report=lambda line: typer.echo(f"  {line}"),
            )
        except Exception as e:
            typer.echo(f"  {e}")
            problems.append(f"{where}: {e}")
            return False
        return True

    def check_env_app(where: str | None, app_name: str, env_name: str) -> None:
        """Check an app in an environment, e.g., the one a stage's kind
        runs there, like Inkscape in a Docker one, by asking its version
        there, which checks the environment first, so it may be built or
        pulled."""
        # By project too, since each names its own environments
        env_key = f"{os.getcwd()}:{env_name}"
        key = f"{env_key}:{app_name}"
        if env_key not in envs_checked:
            envs_checked[env_key] = None
            try:
                with calkit.progress.spinner(
                    f"Checking environment '{env_name}'", label=env_name
                ):
                    check_environment(env_name=env_name)
            except typer.Exit:
                # Its reason is already printed
                envs_checked[env_key] = (
                    f"environment '{env_name}' failed its check"
                )
            except Exception as e:
                envs_checked[env_key] = (
                    f"environment '{env_name}' failed its check: {e}"
                )
        if key not in env_apps_checked:
            problem = envs_checked[env_key]
            raw_version = None
            if problem is None:
                raw_version = calkit.core.get_dep_version(
                    app_name, env_name=env_name
                )
            if problem is None and raw_version is None:
                problem = (
                    f"app '{app_name}' not found in environment '{env_name}'"
                )
                # One named by hand may not say its version, which is how
                # it's asked for
                if where is None:
                    problem += ", or it doesn't say its version"
            env_apps_checked[key] = problem
            if problem is None:
                version = calkit.core.extract_version(raw_version or "")
                typer.echo(
                    f"  {app_name}: {version or 'found'} in environment "
                    f"'{env_name}'"
                )
        elif env_apps_checked[key] is None:
            typer.echo(f"  {app_name}: checked above")
        problem = env_apps_checked[key]
        if problem is not None:
            typer.echo(f"  {problem}")
            problems.append(f"{where}: {problem}" if where else problem)

    def prerequisites_met(env_names: list[str], envs: dict) -> bool:
        """Whether what environments need to be built here is met, i.e.,
        their own requirements and the apps they're built with, e.g.,
        Docker, wherever those are declared, without saying, since checking
        them has."""
        used = [(n, envs_mod.get_env(n, envs) or {}) for n in env_names]
        requirements = list(
            envs_mod.get_implied_requirements({}, used, []).values()
        )
        for _, env in used:
            requirements += env.get("requirements") or []
        try:
            calkit.check_requirements(
                requirements=requirements,
                interactive=False,
                use_cache=not no_cache,
                checked=checked,
            )
        except Exception:
            return False
        return True

    def add_env(
        env_name: str, envs: dict, env_names: list[str], where: str
    ) -> list[str]:
        """Add an environment to check, and what it picks if a switch,
        returning them."""
        env = envs.get(env_name)
        if not isinstance(env, dict):
            return []
        used = [env_name]
        if env.get("kind") == envs_mod.SWITCH_KIND:
            try:
                picked = envs_mod.resolve_switch(env_name, envs)
            except ValueError as e:
                problems.append(f"{where}: {e}")
                picked = None
            if picked is not None:
                used.append(picked)
        env_names.extend(n for n in used if n not in env_names)
        return used

    dotenv.load_dotenv(dotenv_path=".env", verbose=verbose)
    if install:
        os.environ[calkit.core.INSTALL_REQS_ENV_VAR] = "1"
    if no_cache:
        calkit.requirements.cache_clear()
    # Each requirement is checked once, however many declare it
    checked: dict[str, str | None] = {}
    # As is each environment an app is asked for in, and each app, with
    # what's wrong, if so
    envs_checked: dict[str, str | None] = {}
    env_apps_checked: dict[str, str | None] = {}
    problems: list[str] = []
    # Apps looked for in an environment, whatever requires them
    if app_env_name is not None:
        if not names:
            raise_error("--env needs a name, i.e., an app to look for in it")
        if (
            envs_mod.get_env(
                app_env_name,
                calkit.load_calkit_info().get("environments") or {},
            )
            is None
        ):
            raise_error(
                f"Environment '{app_env_name}' not found in calkit.yaml"
            )
        typer.echo(f"Checking apps in environment '{app_env_name}'")
        for app_name in names:
            check_env_app(None, app_name, app_env_name)
        if problems:
            raise_error(
                "This machine doesn't meet these requirements:\n"
                + "\n".join(f"  {p}" for p in problems)
            )
        calkit.echo("✅ All set!")
        return
    # The names asked for, however they're cased, and those something has
    names = [n.lower() for n in names] if names else None
    names_found: set[str] = set()
    projects = list(calkit.iter_projects())
    # The projects' own first, since what's out of date can't be known
    # until, e.g., the apps its environments are checked with are here
    for wdir, info in projects:
        with calkit.in_project(wdir):
            check(
                "the project" if wdir == "." else f"subproject '{wdir}'",
                ck_info=info,
            )
    # Which stages are out of date is asked as 'calkit status' asks it,
    # which doesn't check the environments of stages whose requirements
    # aren't met, so nothing here can change the answer
    stale: set[str] | None = None
    if stale_only:
        if problems:
            raise_error(
                "This machine doesn't meet these requirements:\n"
                + "\n".join(f"  {p}" for p in problems)
            )
        # What it says is missing is checked and said below
        with contextlib.redirect_stderr(io.StringIO()):
            status = calkit.pipeline.get_status()
        if status.errors or status.failed_environment_checks:
            raise_error(
                "Failed to determine which stages are out of date: "
                + "; ".join(
                    status.errors
                    + [
                        f"environment '{e}' failed its check"
                        for e in status.failed_environment_checks
                    ]
                )
            )
        stale = {name.split("@")[0] for name in status.stale_stage_names}
    for wdir, info in projects:
        with calkit.in_project(wdir):
            try:
                info = calkit.markdown.expand_ck_info(info).ck_info
            except Exception as e:
                problems.append(
                    f"{calkit.describe_project(wdir)}failed to read document "
                    f"stages: {e}"
                )
            envs = info.get("environments") or {}
            stages = (info.get("pipeline") or {}).get("stages") or {}
            # The environments to check, i.e., those the stages use, with
            # what a switch picks here, and the stages, with any of their
            # environments that's another machine
            env_names: list[str] = []
            remote_env_by_stage: dict[str, str | None] = {}
            # The app each environment a stage uses here is built with, as
            # 'calkit run' finds it, and those a stage uses at all
            implied: dict[str, str] = {}
            used_by_stages: set[str] = set()
            # The app each stage's kind runs from the system, e.g., Word,
            # or in its environment, e.g., Inkscape in a Docker one
            stage_apps: dict[str, str] = {}
            # With that environment, and what it picks if a switch
            stage_env_apps: dict[str, tuple[str, str, list[str]]] = {}
            try:
                project_requirements = calkit.get_requirements(info)
            except ValueError:
                # Said when the project's are checked
                project_requirements = []
            # A frozen stage never runs, unless named with 'calkit run
            # --force', so nor do environments only frozen stages use
            frozen_env_names: set[str] = set()
            for stage_name, stage in stages.items():
                qualified = calkit.qualify_with_project(wdir, stage_name)
                if isinstance(stage, dict) and stage.get("frozen"):
                    frozen_env_names.update(
                        str(stage.get("environment") or "").split(
                            envs_mod.COMPOSITE_ENV_SEP
                        )
                    )
                    if select(stage.get("requirements") or []):
                        calkit.echo(
                            f"Not checking stage '{qualified}', since it's "
                            "frozen"
                        )
                    continue
                if not isinstance(stage, dict) or (
                    stale is not None and qualified not in stale
                ):
                    continue
                used = []
                added: list[str] = []
                for env_name in str(stage.get("environment") or "").split(
                    envs_mod.COMPOSITE_ENV_SEP
                ):
                    added = add_env(
                        env_name, envs, env_names, f"stage '{qualified}'"
                    )
                    used += added
                remote_env_names = [
                    n
                    for n in used
                    if envs_mod.runs_elsewhere(envs_mod.get_env(n, envs) or {})
                ]
                # A kind that runs an app here does so whatever machine it
                # names
                remote_env_by_stage[stage_name] = (
                    remote_env_names[0]
                    if remote_env_names
                    and stage.get("kind") not in envs_mod.STAGE_KIND_APPS
                    else None
                )
                used_by_stages.update(used)
                used_envs = [
                    (n, envs_mod.get_env(n, envs) or {}) for n in used
                ]
                implied |= envs_mod.get_implied_requirements(
                    stage, used_envs, project_requirements
                )
                stage_app = envs_mod.get_implied_stage_app(
                    stage, used_envs, project_requirements
                )
                if stage_app is not None:
                    stage_apps[stage_name] = stage_app
                stage_app_env_name = envs_mod.get_stage_app_env_name(
                    stage, envs
                )
                if stage_app_env_name is not None:
                    stage_env_apps[stage_name] = (
                        envs_mod.STAGE_KIND_APPS[str(stage.get("kind"))],
                        stage_app_env_name,
                        added or [stage_app_env_name],
                    )
            # Without --stale, those no stage uses too, except a switch's
            # options it doesn't pick here, which nothing needs
            if stale is None:
                options: set[str] = set()
                for env_name, env in envs.items():
                    if (
                        isinstance(env, dict)
                        and env.get("kind") == envs_mod.SWITCH_KIND
                    ):
                        try:
                            options.update(
                                envs_mod.get_switch_options(env_name, envs)
                            )
                        except ValueError:
                            # Said when what it picks is resolved
                            pass
                for env_name in envs:
                    if env_name not in options and (
                        env_name in used_by_stages
                        or env_name not in frozen_env_names
                    ):
                        add_env(
                            env_name,
                            envs,
                            env_names,
                            "environment "
                            f"'{calkit.qualify_with_project(wdir, env_name)}'",
                        )
            # A script's own environment too
            env_names += [n for n in implied if n not in env_names]
            for env_name in env_names:
                env = envs_mod.get_env(env_name, envs) or {}
                requirements = list(env.get("requirements") or [])
                if env_name in implied:
                    requirements.append(implied[env_name])
                elif env_name not in used_by_stages:
                    # One no stage uses is checked as if one used it here
                    requirements += envs_mod.get_implied_requirements(
                        {}, [(env_name, env)], project_requirements
                    ).values()
                requirements = select(requirements)
                if not requirements:
                    continue
                where = (
                    "environment "
                    f"'{calkit.qualify_with_project(wdir, env_name)}'"
                )
                if envs_mod.runs_elsewhere(env):
                    calkit.echo(
                        f"Not checking {where} here, since it's another "
                        "machine; 'calkit run' checks it there"
                    )
                    continue
                check(where, requirements=requirements)
            for stage_name, elsewhere in remote_env_by_stage.items():
                stage_reqs = list(stages[stage_name].get("requirements") or [])
                if stage_name in stage_apps:
                    stage_reqs.append(stage_apps[stage_name])
                if elsewhere is None:
                    stage_reqs += (
                        calkit.pipeline.get_implied_font_requirements(
                            stages[stage_name], project_requirements
                        )
                    )
                stage_reqs = select(stage_reqs)
                env_app = stage_env_apps.get(stage_name)
                if (
                    env_app is not None
                    and names is not None
                    and env_app[0] not in names
                ):
                    env_app = None
                if env_app is not None:
                    names_found.add(env_app[0])
                # What an environment that can't be built here needs has
                # been said, unless names left it out, when its check says
                if (
                    env_app is not None
                    and names is None
                    and not prerequisites_met(env_app[2], envs)
                ):
                    env_app = None
                if not stage_reqs and env_app is None:
                    continue
                where = (
                    f"stage '{calkit.qualify_with_project(wdir, stage_name)}'"
                )
                if elsewhere is not None:
                    calkit.echo(
                        f"Not checking {where} here, since it runs on "
                        f"environment '{elsewhere}', which is another "
                        "machine; 'calkit run' checks it there"
                    )
                    continue
                stage_reqs_met = True
                if stage_reqs:
                    stage_reqs_met = check(where, requirements=stage_reqs)
                else:
                    typer.echo(f"Checking requirements of {where}")
                # Nor is it asked for by a stage that can't run here
                if env_app is not None and stage_reqs_met:
                    check_env_app(where, env_app[0], env_app[1])
    if problems:
        raise_error(
            "This machine doesn't meet these requirements:\n"
            + "\n".join(f"  {p}" for p in problems)
        )
    missing = [n for n in names or [] if n not in names_found]
    if missing:
        raise_error(
            "No requirement named " + ", ".join(f"'{n}'" for n in missing)
        )
    message = "✅ All set!"
    calkit.echo(message)


@check_app.command(name="stage-runs")
def check_stage_runs() -> None:
    """Check each stage in dvc.lock matches the recorded run that made it.

    A stage's entry in .calkit/stage-runs.json records a checksum of its
    dvc.lock entry after it ran, so one that disagrees got its dvc.lock
    entry some other way, e.g., 'dvc commit' after an output was edited, an
    edit or merge of dvc.lock, or running it outside Calkit. This catches
    mistakes and shortcuts, not forgery, since a matching entry can be
    written by anyone. Like DVC, it ignores the entries of stages no longer
    in the pipeline. Stages marked up to date with 'calkit update stage
    --mark-repro' are listed, with who vouched for them and why.
    """
    from dvc.parsing import DataResolver

    # Every pipeline 'calkit run' runs with this one is checked too, e.g., a
    # subproject's, against the record kept beside its dvc.lock: any other
    # dvc.yaml in this DVC repo. One inside a DVC repo of its own is run by
    # a wrapper stage, which doesn't record its stages.
    try:
        listed = subprocess.check_output(
            [
                "git",
                "ls-files",
                "--cached",
                "--others",
                "--exclude-standard",
                "--",
                "*/dvc.yaml",
            ],
            text=True,
        ).splitlines()
    except (OSError, subprocess.CalledProcessError):
        listed = []
    lock_dirs: list[str | None] = [None]
    for path in sorted(listed):
        parts = path.split("/")[:-1]
        if not os.path.isfile(path) or any(
            os.path.isdir(os.path.join(*parts[:i], ".dvc"))
            for i in range(1, len(parts) + 1)
        ):
            continue
        lock_dirs.append("/".join(parts))
    stage_runs: dict[str | None, dict] = {}
    for lock_dir in lock_dirs:
        try:
            stage_runs[lock_dir] = calkit.read_stage_runs(lock_dir)
        except json.JSONDecodeError as e:
            fpath = os.path.join(lock_dir or "", calkit.STAGE_RUNS_FPATH)
            raise_error(f"Can't read {fpath}: {e}")
    # This project's records of other pipelines' stages, under the names
    # they have here, from before they were kept beside their own dvc.lock
    parent_runs = {
        k.replace("\\", "/"): v for k, v in stage_runs[None].items()
    }
    # DVC keeps the dvc.lock entry of a stage removed from dvc.yaml, and
    # ignores it, so these are skipped, named as DVC resolves them, e.g.,
    # each foreach item. Nothing is skipped beside a dvc.yaml DVC can't read.
    removed: dict[str | None, set[str]] = {}
    try:
        dvc_repo = calkit.dvc.get_dvc_repo()
    except Exception:
        dvc_repo = None
    for lock_dir in lock_dirs if dvc_repo is not None else []:
        try:
            fpath = os.path.join(lock_dir or ".", "dvc.yaml")
            with open(fpath, encoding="utf-8") as f:
                dvc_yaml = calkit.core._load_yaml_readonly(f)
            resolver = DataResolver(
                dvc_repo, os.path.abspath(lock_dir or "."), dvc_yaml
            )
            removed[lock_dir] = {
                name
                for name in calkit.dvc.read_lock_stages(lock_dir)
                if not resolver.has_key(name)
            }
        except Exception:
            continue
    if dvc_repo is not None:
        dvc_repo.close()
    problems = []
    attested = []
    for lock_dir in lock_dirs:
        lock_stages = calkit.dvc.read_lock_stages(lock_dir)
        # DVC writes a frozen stage's entry whenever it verifies the stage's
        # outputs rather than running it, so there's no run to match
        try:
            frozen = calkit.pipeline.frozen_stage_base_names(wdir=lock_dir)
        except Exception:
            frozen = set()
        for lock_name, locked in sorted(lock_stages.items()):
            if not isinstance(locked, dict) or lock_name in removed.get(
                lock_dir, set()
            ):
                continue
            if calkit.pipeline.get_calkit_stage_name(lock_name) in frozen:
                continue
            name = (
                lock_name
                if lock_dir is None
                else f"{lock_dir}/dvc.yaml:{lock_name}"
            )
            # Either record matching will do, since a stage may have been
            # run from both directories before they were kept together
            candidates = [stage_runs[lock_dir].get(lock_name)]
            if lock_dir is not None:
                candidates.append(parent_runs.get(name))
            records = [r for r in candidates if isinstance(r, dict)]
            lock_hash = calkit.dvc.stage_lock_hash(locked)
            # Undoing what one was marked up to date after brings its run back
            matching = [
                r
                for record in records
                for r in [record, record.get("last_run") or {}]
                if r.get("dvc_lock_hash") == lock_hash
            ]
            if not records:
                problems.append(f"Stage '{name}' has no recorded run")
            elif not matching:
                problems.append(
                    f"Stage '{name}' has changed in dvc.lock since its last "
                    "recorded run"
                )
            elif note := calkit.pipeline.describe_attestation(matching[0]):
                shown_name = calkit.pipeline.get_shown_stage_name(name)
                attested.append(f"Stage '{shown_name}': {note}")
    for note in attested:
        typer.echo(note)
    for problem in problems:
        typer.echo(problem)
    if problems:
        raise_error(
            f"{len(problems)} stage(s) in dvc.lock don't match a recorded "
            f"run in {calkit.STAGE_RUNS_FPATH}; rerunning them with "
            "'calkit run --force <stage>' records them, or if that would "
            "change nothing, 'calkit update stage <stage> --mark-repro "
            "<reason>' does, from its own project's folder"
        )
    typer.echo(
        "Every stage in dvc.lock matches its recorded run"
        + (
            f", besides {len(attested)} marked up to date without one"
            if attested
            else ""
        )
    )


@check_app.command(name="env-vars")
def check_env_vars(
    verbose: Annotated[
        bool, typer.Option("--verbose", "-v", help="Print verbose output")
    ] = False,
) -> None:
    """Check that the project's required environmental variables exist.

    Subprojects' are included, since they are read from the same
    environment.
    """
    from calkit.core import _normalize_requirement

    typer.echo("Checking project environmental variables")
    dotenv.load_dotenv(dotenv_path=".env")
    for wdir, info in calkit.iter_projects():
        with calkit.in_project(wdir):
            for raw in calkit.get_requirements(info):
                req = _normalize_requirement(raw)
                if req["kind"] not in ("env-var", "env-var-path"):
                    continue
                name = req["name"]
                if verbose:
                    typer.echo(f"Checking for environmental variable '{name}'")
                is_set = (
                    calkit.requirements.resolve_env_var_path(name) is not None
                    if req["kind"] == "env-var-path"
                    else name in os.environ
                )
                if not is_set:
                    value = calkit.requirements.prompt_for_env_var_req(req)
                    if value is None:
                        raise_error(
                            f"{calkit.describe_project(wdir)}no value "
                            f"provided for '{name}'"
                        )
    message = "✅ All set!"
    calkit.echo(message)


@check_app.command(name="pipeline")
def check_pipeline(
    compile_to_dvc: Annotated[
        bool,
        typer.Option(
            "--compile",
            "-c",
            help="Compile the pipeline to DVC stages and merge into dvc.yaml.",
        ),
    ] = False,
) -> None:
    """Check that the project pipeline is defined correctly.

    Subprojects' pipelines are checked too, since those are stages the
    project runs.
    """
    from calkit.models.pipeline import Pipeline

    ck_info = calkit.load_calkit_info()
    projects = [
        (wdir, info)
        for wdir, info in calkit.iter_projects(ck_info=ck_info)
        if "pipeline" in info
    ]
    if not projects:
        raise_error("No pipeline is defined in calkit.yaml")
    for wdir, info in projects:
        where = calkit.describe_project(wdir)
        try:
            pipeline = Pipeline.model_validate(info["pipeline"], strict=True)
        except Exception as e:
            raise_error(f"{where}pipeline is not defined correctly: {e}")
        # Check that we have no leading underscores in stage names, since
        # those are reserved for auto-generated stages
        for stage_name in pipeline.stages.keys():
            if stage_name.startswith("_"):
                raise_error(
                    f"{where}stage names cannot start with an underscore"
                )
    message = "✅ This project's pipeline is defined correctly!"
    calkit.echo(message)
    if compile_to_dvc:
        typer.echo("Attempting to compile to DVC stages")
        try:
            calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
        except Exception as e:
            raise_error(
                f"Failed to compile pipeline: {e.__class__.__name__}: {e}"
            )


@check_app.command(name="storage")
def check_storage(
    fix: Annotated[
        bool,
        typer.Option(
            "--fix", help="Move each path to where it's declared to be stored."
        ),
    ] = False,
    as_json: Annotated[
        bool, typer.Option("--json", help="Output the problems as JSON.")
    ] = False,
) -> None:
    """Check that paths are tracked where they're declared to be stored.

    That is, nothing is tracked by both Git and DVC, no pipeline output has
    a .dvc file of its own too or is in a directory one tracks, no
    pipeline output stored in Git, or file in one, is ignored by it, and
    nothing in Git is too large for it.
    Large files are only reported.
    With --fix, the pipeline's declarations, or a file's .dvc file, decide
    where each path belongs, and the changes are staged.
    Files Git ignores in an output stored in Git are added in spite of the
    rule, unless they're in the output's 'ignore' list or too large.
    """
    import calkit.dvc
    import calkit.git
    import calkit.pipeline

    if fix and as_json:
        raise_error("--json can't be used with --fix")
    problems = calkit.dvc.get_storage_problems()
    if as_json:
        typer.echo(json.dumps(problems, indent=2))
    if not fix:
        if not as_json:
            for problem in problems:
                warn(problem["message"])
        if any(p["kind"] != "large" for p in problems):
            if not as_json and any(
                p["kind"] not in ("large", "stage-output-in-dvc-dir")
                for p in problems
            ):
                typer.echo("Run 'calkit check storage --fix' to fix these")
            raise typer.Exit(1)
        if not problems and not as_json:
            calkit.echo("✅ Every path is stored where it's declared to be")
        return
    repo = calkit.git.get_repo()
    gitignores = calkit.git.get_dirty_gitignores(repo)
    fixed = []
    unfixed = []
    # Pipeline outputs are recorded in DVC, which records their stages'
    # inputs too, so only for stages that are up to date
    to_record = []
    dvc_stages: dict = {}
    if any(p["kind"] == "stage-output-dvc-file" for p in problems):
        with open("dvc.yaml") as f:
            dvc_stages = calkit.ryaml.load(f)["stages"]
    for problem in problems:
        path = os.path.abspath(problem["path"])
        if problem["kind"] == "stage-output-dvc-file":
            # The stage says how it's made, so its own .dvc file goes, with
            # its hash kept in dvc.lock
            dvc_file = problem["dvc_file"]
            if not calkit.dvc.record_stage_output_dvc_file(
                problem, dvc_stages[problem["stage"]]
            ):
                warn(f"Keeping {dvc_file}: can't record its hash in dvc.lock")
                unfixed.append(problem)
                continue
            if repo.git.ls_files("--", dvc_file):
                repo.git.rm("-q", "--", dvc_file)
            elif os.path.isfile(dvc_file):
                os.remove(dvc_file)
        elif problem["kind"] == "excluded-tracked":
            # Left out of the output, so stored in neither, as declared
            calkit.dvc.untrack_files(repo, problem["files"])
        elif problem["store_in"] == "dvc":
            # Only those in both, if a directory has others only in Git
            to_untrack = [
                os.path.abspath(p) for p in problem.get("files", [])
            ] or [path]
            for i in range(0, len(to_untrack), 100):
                repo.git.rm(
                    "-r",
                    "-q",
                    "--cached",
                    "--",
                    *[f":(literal){p}" for p in to_untrack[i : i + 100]],
                )
            calkit.git.ensure_path_is_ignored(repo, path)
            if problem["kind"] == "both":
                to_record.append(problem)
        elif problem["store_in"] == "git":
            too_large = []
            if problem["kind"] == "ignored":
                calkit.git.ensure_path_is_not_ignored(repo, path)
                too_large = calkit.dvc.stage_git_outputs(repo, [path])
            # Files in it Git ignores are added in spite of the rule, which
            # for an output ignored as a whole can be one besides its own
            too_large += calkit.dvc.force_add_ignored_files(
                repo, problem.get("files", [])
            )
            if too_large:
                warn(
                    calkit.dvc.get_too_large_text(
                        list(dict.fromkeys(too_large))
                    )
                )
                unfixed.append(problem)
                continue
        else:
            unfixed.append(problem)
            continue
        fixed.append(problem)
        typer.echo(f"Fixed: {problem['message']}")
    # None when it can't be told which are stale, so none are recorded
    stale: set[str] | None = set()
    if any(p["stage"] for p in to_record):
        status = calkit.pipeline.get_status(
            check_environments=False,
            clean_notebooks=False,
            preprocess_stages=False,
        )
        if not status.errors:
            stale = {n.split("@")[0] for n in status.stale_stage_names}
        else:
            stale = None
    for problem in to_record:
        stage = problem["stage"]
        if stage and (
            stale is None
            or calkit.pipeline.get_calkit_stage_name(stage) in stale
        ):
            typer.echo(f"Run '{stage}' to record {problem['path']} in DVC")
            continue
        target = problem["dvc_file"] or stage
        if calkit.dvc.run_dvc_command(["commit", "-f", "-q", target]) != 0:
            warn(f"Couldn't record {problem['path']} in DVC")
    if os.path.isfile("dvc.lock") and any(
        p["kind"] == "stage-output-dvc-file" for p in fixed
    ):
        calkit.dvc.ensure_dvc_lock_not_ignored()
        repo.git.add("--", "dvc.lock")
    for message in calkit.git.stage_gitignores(repo, gitignores):
        warn(message)
    for problem in unfixed:
        warn(problem["message"])
    if fixed:
        typer.echo("Commit the staged changes")
    if any(p["kind"] != "large" for p in unfixed):
        raise typer.Exit(1)


@check_app.command(name="call")
def check_call(
    cmd: Annotated[str, typer.Argument(help="Command to check.")],
    if_error: Annotated[
        str,
        typer.Option(
            "--if-error", help="Command to run if there is an error."
        ),
    ],
) -> None:
    """Check that a command succeeds and run an alternate if not."""
    try:
        subprocess.check_call(cmd, shell=True)
        typer.echo("Command succeeded")
    except subprocess.CalledProcessError:
        typer.echo("Command failed")
        try:
            typer.echo("Attempting fallback call")
            subprocess.check_call(if_error, shell=True)
            typer.echo("Fallback call succeeded")
        except subprocess.CalledProcessError:
            raise_error("Fallback call failed")


@check_app.command(name="questions")
def check_questions(
    wdir: Annotated[
        str, typer.Option("--wdir", help="Project working directory.")
    ] = ".",
    verbose: Annotated[
        bool,
        typer.Option(
            "--verbose",
            "-v",
            help="List every answered question and its evidence, not only "
            "the ones needing attention.",
        ),
    ] = False,
    json_output: Annotated[
        bool, typer.Option("--json", help="Output the report as JSON.")
    ] = False,
    no_pipeline: Annotated[
        bool,
        typer.Option(
            "--no-pipeline",
            help="Skip asking DVC which stages are out of date, which is "
            "the slowest part of the check.",
        ),
    ] = False,
) -> None:
    """Check that answered questions are backed by current evidence.

    Reports, worst first: evidence that isn't there (never run, never
    pushed, or pinned to a Git ref that doesn't exist); broken references
    (a key that doesn't resolve, a placeholder that names no evidence, a
    label missing from the LaTeX, lines a cited file no longer has);
    evidence the pipeline would rebuild; and evidence from a frozen stage,
    or downstream of one, that no longer matches dvc.lock, which won't be
    rerun, unless the citation pins a git_ref. Subprojects' questions are
    checked too.

    Evidence pinned with a git_ref is checked at that ref rather than in
    the working tree. Exits with an error if any answered question is
    missing evidence, broken, or out of date with the pipeline.
    """
    from calkit.questions import check_questions as _check_questions
    from calkit.questions import format_status

    status = _check_questions(wdir=wdir, check_pipeline=not no_pipeline)
    if json_output:
        calkit.echo(json.dumps(status.model_dump(mode="json"), indent=2))
    else:
        calkit.echo(format_status(status, verbose=verbose))
    if not status.ok:
        raise typer.Exit(1)


@check_app.command(name="references|refs")
def check_references(
    path: Annotated[
        str,
        typer.Argument(
            help="What to check: a .tex or Markdown document, a PDF (via "
            "its source, or its printed reference list if it has none), or "
            "a .bib file, whose every entry is checked.",
        ),
    ],
    wdir: Annotated[
        str, typer.Option("--wdir", help="Project working directory.")
    ] = ".",
    verbose: Annotated[
        bool,
        typer.Option(
            "--verbose",
            "-v",
            help="List every cited reference, not only the ones needing "
            "attention.",
        ),
    ] = False,
    json_output: Annotated[
        bool, typer.Option("--json", help="Output the report as JSON.")
    ] = False,
    output: Annotated[
        str | None,
        typer.Option(
            "--output",
            "-o",
            help="Also write the report as JSON to this path.",
        ),
    ] = None,
    offline: Annotated[
        bool,
        typer.Option(
            "--offline",
            help="Use only cached answers instead of calling out to "
            "Crossref, DataCite, OpenAlex, and arXiv.",
        ),
    ] = False,
    refresh: Annotated[
        bool,
        typer.Option(
            "--refresh",
            help="Ignore cached answers and ask the services again.",
        ),
    ] = False,
    responses: Annotated[
        str | None,
        typer.Option(
            "--responses",
            help="Reuse the services' responses from this file instead of "
            "the local cache, and record there the ones this check used, "
            "so it can be reproduced.",
        ),
    ] = None,
) -> None:
    """Check that the references a document cites are real.

    Reads citation keys from the document and the files it inputs, or,
    for a PDF, from the .tex or Markdown file it's built from, then
    resolves each against the bibliographies the document names, or the
    collections calkit.yaml declares if it names none. A .bib file has
    each of its entries checked instead, and so does the reference list
    printed in a PDF with no source, e.g., a manuscript sent for review.
    Each entry is looked up in Crossref, DataCite, OpenAlex, and arXiv.
    Reports, worst first: a key defined in no bibliography, so the citation
    cannot resolve; a DOI that isn't registered; an entry whose identifier
    resolves to a different work than it describes; and an entry no
    service has, which is what a fabricated citation looks like, though a
    venue that registers no DOIs looks the same and is named as such.

    Answers are cached, so a rerun needs no network. A references-check
    pipeline stage runs this with --output and --responses, so its report
    is an output that goes stale when the document or a bibliography
    changes, and the responses it was based on are kept with it.

    Exits with an error if a key resolves to no entry, a DOI isn't
    registered, or an entry contradicts the record it was found in. A
    reference that simply isn't indexed anywhere is reported but doesn't
    fail the check.
    """
    from calkit.references import check_references as _check_references
    from calkit.references import compact, format_check, write_report

    try:
        check = _check_references(
            path,
            wdir=wdir,
            offline=offline,
            refresh=refresh,
            responses_path=responses,
        )
    except (FileNotFoundError, ValueError) as e:
        raise_error(str(e))
    if output is not None:
        write_report(check, output, wdir=wdir)
    if json_output:
        calkit.echo(
            json.dumps(compact(check.model_dump(mode="json")), indent=2)
        )
    else:
        calkit.echo(format_check(check, verbose=verbose))
    if not check.ok:
        raise typer.Exit(1)


def _echo_document_values(numbers: list[dict], title: str) -> None:
    """Values typed into LaTeX documents, and what each could be."""
    from rich.console import Console
    from rich.markup import escape
    from rich.table import Table

    statuses = {
        "mismatch": ("Mismatch", "red"),
        "matches": ("Matches", "yellow"),
        "no-source": ("No match", "dim"),
    }
    table = Table(title=title, title_justify="left", header_style="bold")
    # file:line:column in one column, which most terminals make clickable.
    # It wraps, so a long path leaves room for the values.
    table.add_column("Where", style="cyan", overflow="fold", ratio=2)
    table.add_column("Typed", no_wrap=True)
    table.add_column("Status", no_wrap=True)
    # Left out if empty, so there's more room for the context
    show_values = any(
        n["candidates"] or n["printed"] or n["cited"] for n in numbers
    )
    if show_values:
        table.add_column("Pipeline value", overflow="fold", ratio=4)
    table.add_column("Context", ratio=3)
    for n in numbers:
        label, style = statuses[n["status"]]
        typed = (
            (f"{n['constraint']} " if n["constraint"] else "")
            + n["text"]
            + n["suffix"]
            + ("%" if n["percent"] else "")
        )
        values = [
            f"{candidate['value']:g} -> {suggestion}"
            for candidate, suggestion in zip(n["candidates"], n["suggestions"])
        ]
        if n["status"] == "mismatch":
            values[0] = (
                f"{n['candidates'][0]['value']:g}, which rounds to "
                f"{n['shown']}: {n['suggestion']}"
            )
        values += [
            f"{v['value']:g}, printed by {v['notebook']} cell "
            f"{v['cell_index'] + 1}, but not saved"
            for v in n["printed"]
        ]
        if not values and n["cited"]:
            values = ["cites a reference"]
        row = [
            escape(f"{n['file']}:{n['line']}:{n['column']}"),
            escape(typed),
            f"[{style}]{label}[/{style}]",
        ]
        if show_values:
            row.append(escape("\n".join(values)))
        table.add_row(*row, escape(n["context"]))
    Console().print(table)


check_document_app = typer.Typer(cls=AliasGroup)
check_app.add_typer(check_document_app, name="document|doc")


@check_document_app.callback(invoke_without_command=True)
def check_documents(ctx: typer.Context) -> None:
    """Check documents (every check if none given)."""
    if ctx.invoked_subcommand is None:
        check_document_values()


@check_document_app.command(name="values")
def check_document_values(
    path: Annotated[
        str | None,
        typer.Argument(
            help="Document to check: its LaTeX source, or a PDF a pipeline "
            "stage builds from one. Defaults to every LaTeX document that's "
            "a publication or built by a stage in calkit.yaml.",
        ),
    ] = None,
    wdir: Annotated[
        str, typer.Option("--wdir", help="Project working directory.")
    ] = ".",
    json_output: Annotated[
        bool, typer.Option("--json", help="Output the report as JSON.")
    ] = False,
    fix: Annotated[
        bool,
        typer.Option(
            "--fix",
            help="In a terminal, go through each typed value, choosing a "
            "\\ckvalue to replace it with or marking it to ignore. "
            "Otherwise, replace clear matches.",
        ),
    ] = False,
    ignore_small_integers: Annotated[
        bool,
        typer.Option(
            "--ignore-small-integers",
            help="Skip integers from 1 to 9.",
        ),
    ] = False,
    ignore_math_integers: Annotated[
        bool,
        typer.Option(
            "--ignore-math-integers",
            help="Skip integers in LaTeX math mode.",
        ),
    ] = False,
) -> None:
    """Check that every value in a document has a defined origin.

    A value has one if the document reads it, with \\ckvalue from a file,
    e.g., a pipeline output or a config file with a setting, or with
    \\ckrefval from a reference. This finds the numbers typed into a LaTeX
    document, and the files it inputs, instead, and fails if there are any
    that aren't marked with a '% calkit: ignore' comment on their line.

    Each is matched to the values in the JSON, YAML, and TOML files the
    pipeline writes, including those notebook stages save from their cells,
    to say what it could be read from. One a pipeline value only nearly
    rounds to, e.g., 235 where the pipeline says 235.85, is a likely
    mismatch. One that only a notebook's printed output has is shown with
    its cell, whose variable can be saved.

    Comments, the preamble but for an abstract, citations,
    cross-references, options, years, days of a month, names, e.g., GPT-4,
    and numbers naming, e.g., a figure or section, are skipped.

    'calkit fix document values' is the same as using --fix.
    """
    from calkit.references.check import get_source_path
    from calkit.reproducibility import (
        DocumentValuesCheck,
        fix_document_values,
        get_latex_documents,
    )
    from calkit.reproducibility import (
        check_document_values as _check_document_values,
    )

    ck_info = calkit.load_calkit_info(wdir=wdir, read_only=True)
    if path is None:
        documents = get_latex_documents(wdir, ck_info)
        if not documents:
            raise_error(
                "No LaTeX documents in calkit.yaml; give a document's path"
            )
    else:
        try:
            document = get_source_path(path, wdir=wdir)
        except FileNotFoundError as e:
            raise_error(str(e))
        if not document.lower().endswith(".tex"):
            raise_error(f"Can only check LaTeX documents, not {document}")
        if not os.path.isfile(os.path.join(wdir, document)):
            raise_error(f"{document} doesn't exist")
        documents = [document]

    def run_check(document: str) -> DocumentValuesCheck:
        return _check_document_values(
            document,
            wdir=wdir,
            ck_info=ck_info,
            ignore_small_integers=ignore_small_integers,
            ignore_math_integers=ignore_math_integers,
        )

    checks = []
    replaced: list[str] = []
    ignored: list[str] = []
    for document in documents:
        # One at a time, since documents can share files a fix changes
        check = run_check(document)
        if fix:
            interactive = not json_output and calkit.core.is_terminal(
                sys.stdin
            )
            new_replaced, new_ignored = fix_document_values(
                check, wdir=wdir, interactive=interactive
            )
            replaced += new_replaced
            ignored += new_ignored
            if new_replaced or new_ignored:
                # Notebook stages may save more values now
                ck_info = calkit.load_calkit_info(wdir=wdir, read_only=True)
                check = run_check(document)
        checks.append(check)
    numbers = [n for check in checks for n in check.numbers]
    if json_output:
        calkit.echo(
            json.dumps([c.model_dump(mode="json") for c in checks], indent=2)
        )
        if numbers:
            raise typer.Exit(1)
        return
    for verb, items in [
        ("Replaced with \\ckvalue", replaced),
        ("Marked to ignore", ignored),
    ]:
        if items:
            calkit.echo(f"{verb} ({len(items)}):")
            for item in items:
                calkit.echo(f"  {item}")
            calkit.echo("")
    for check in checks:
        n_typed = len(check.numbers)
        if n_typed:
            _echo_document_values(
                [n.model_dump() for n in check.numbers],
                f"{check.document}: values with no defined origin ({n_typed})",
            )
        calkit.echo(
            f"{check.document}: {check.n_read} values read with "
            f"\\ckvalue or \\ckrefval, {n_typed} typed {calkit.check_or_x(not n_typed)}"
        )
        if n_typed and check.unbuilt:
            calkit.echo(
                "Not built yet, so not matched against: "
                + ", ".join(check.unbuilt)
            )
    if not numbers:
        return
    matches = [n for n in numbers if n.status == "matches"]
    n_mismatches = sum(n.status == "mismatch" for n in numbers)
    # How many typed numbers each pipeline value could be, since a match is
    # only clear if neither has another
    n_uses: dict[tuple[str, str], int] = {}
    for n in matches:
        for key in {(c.path, c.key) for c in n.candidates}:
            n_uses[key] = n_uses.get(key, 0) + 1
    n_exact = sum(
        len(n.candidates) == 1
        and n_uses[(n.candidates[0].path, n.candidates[0].key)] == 1
        for n in matches
    )
    calkit.echo(
        f"\nOf {len(numbers)} typed values, {n_exact} match one pipeline "
        f"value, {len(matches) - n_exact} match ambiguously, {n_mismatches} "
        f"nearly match, and {len(numbers) - len(matches) - n_mismatches} "
        "match none."
    )
    if n_mismatches:
        calkit.echo(
            "One that nearly matches may be a typo, truncated rather than "
            "rounded, or copied before the pipeline last ran. Check which "
            "is right."
        )
    calkit.echo(
        "Read each from its origin, i.e., with \\ckvalue from a pipeline "
        "output or a file with a setting, or \\ckrefval from a reference, "
        "or end its line with '% calkit: ignore'. If it's a result that "
        "matches none, have a script or notebook in the pipeline save it "
        "first. To go through them, run "
        "'calkit fix document values'."
    )
    raise typer.Exit(1)


@check_app.command(name="kit")
def check_kit(
    path: Annotated[str, typer.Argument(help="Path of a file with a calkit.")],
    dest_dir: Annotated[
        str | None,
        typer.Argument(
            help=(
                "Directory to unpack it into, or where it was unpacked "
                "before; defaults to a temporary one, removed if the file "
                "is reproduced."
            )
        ),
    ] = None,
    yes: Annotated[
        bool,
        typer.Option(
            "--yes", "-y", help="Run without asking first what it runs."
        ),
    ] = False,
) -> None:
    """Unpack the kit embedded in a file, rerun its pipeline, and check
    the file comes out the same.

    Inputs left out of the kit are pulled from the original project's
    storage first, which needs access to it. The pipeline is code, so look
    at what it runs before running a kit from someone you don't trust.
    """
    import hashlib
    import subprocess
    import sys
    import tempfile

    import calkit
    import calkit.kits
    import calkit.pipeline
    from calkit.core import is_tty

    def fail(message: str) -> None:
        # Keep what ran, to look at why
        if is_temp:
            typer.echo(f"Left in {dest_dir}")
        raise_error(message)

    def get_printable(text: object) -> str:
        # What a kit says comes from whoever made it, so escapes, e.g., to
        # overwrite a line, are shown rather than sent to the terminal
        return "".join(
            c if c.isprintable() else repr(c)[1:-1] for c in str(text)
        )

    try:
        kit = calkit.kits.get_embedded_kit(path)
    except ValueError as e:
        raise_error(str(e))
    is_temp = dest_dir is None
    if dest_dir is None:
        dest_dir = tempfile.mkdtemp(
            prefix=calkit.kits.get_project_dir_name(path, kit) + "-"
        )
    # Only reuse a folder this kit was unpacked into, since a pipeline
    # run in any other could be someone's own project
    if calkit.kits.unpacked_in(kit, dest_dir):
        typer.echo(f"Using kit unpacked in {dest_dir}")
    else:
        try:
            kit = calkit.kits.unpack(path, dest_dir)
        except ValueError as e:
            raise_error(str(e))
        typer.echo(f"Unpacked into {dest_dir}")
    if not kit.artifact_unchanged:
        warn(
            f"{kit.manifest.artifact.path} was modified since kit was created"
        )
    # The pipeline is someone else's code, so say what it runs before pulling
    # or running anything. Compile calkit.yaml into dvc.yaml as 'calkit run'
    # does, and list what DVC will then run: every stage in every dvc.yaml,
    # since compiling keeps stages it didn't make.
    ck_info = (
        calkit.load_calkit_info(wdir=dest_dir)
        if os.path.isfile(os.path.join(dest_dir, "calkit.yaml"))
        else {}
    )
    if (ck_info.get("pipeline") or {}).get("stages"):
        try:
            calkit.pipeline.to_dvc(
                ck_info=ck_info,
                wdir=dest_dir,
                write=True,
                manage_gitignore=False,
            )
        except Exception as e:
            raise_error(f"Can't read kit's pipeline: {e}")
    dvc_stages = {}
    for root, dirs, files in os.walk(dest_dir):
        dirs[:] = sorted(d for d in dirs if d not in (".git", ".dvc"))
        if "dvc.yaml" not in files:
            continue
        with open(os.path.join(root, "dvc.yaml")) as f:
            stages = (calkit.ryaml.load(f) or {}).get("stages") or {}
        rel_dir = os.path.relpath(root, dest_dir).replace(os.sep, "/")
        for name, stage in stages.items():
            key = name if rel_dir == "." else f"{rel_dir}/dvc.yaml:{name}"
            dvc_stages[key] = stage if isinstance(stage, dict) else {}
    if not dvc_stages:
        raise_error("Kit has no pipeline to run")
    envs = ck_info.get("environments") or {}
    if envs:
        typer.echo(
            "Environments: " + ", ".join(get_printable(e) for e in envs)
        )
    typer.echo("Stages to run:")
    for name, stage in dvc_stages.items():
        cmd = stage.get("cmd") or (stage.get("do") or {}).get("cmd")
        typer.echo(f"  {get_printable(name)}: {get_printable(cmd)}")
    missing = calkit.kits.get_missing_inputs(kit, dest_dir)
    if missing:
        typer.echo(
            f"Inputs to pull ({calkit.kits.get_n_files_text(len(missing))}): "
            + ", ".join(get_printable(p) for p in missing)
        )
    if not yes and (
        not is_tty() or not typer.confirm("Run them?", default=False)
    ):
        # Nothing ran, so there's nothing to look at
        if is_temp:
            calkit.git.rmtree(dest_dir)
        if not is_tty():
            raise_error("Rerun with --yes to run these")
        raise typer.Exit(1)
    # Rerunning needs every input that no stage makes
    if missing:
        typer.echo(
            f"Pulling {calkit.kits.get_n_files_text(len(missing))} left out"
        )
        subprocess.run(
            [sys.executable, "-m", "calkit", "pull", "--no-git"],
            cwd=dest_dir,
            check=False,
        )
        missing = calkit.kits.get_missing_inputs(kit, dest_dir)
        if missing:
            fail(
                "Missing inputs: "
                + ", ".join(get_printable(p) for p in missing)
                + "; pull them, or create kit with a larger --max-size"
            )
    typer.echo("Rerunning pipeline")
    res = subprocess.run(
        [sys.executable, "-m", "calkit", "run", "--force"], cwd=dest_dir
    )
    if res.returncode != 0:
        fail("Pipeline failed")
    artifact_path = os.path.join(dest_dir, kit.manifest.artifact.path)
    with open(artifact_path, "rb") as artifact_file:
        sha256 = hashlib.sha256(artifact_file.read()).hexdigest()
    if sha256 != kit.manifest.artifact.sha256:
        fail(
            f"Reran, but {kit.manifest.artifact.path} differs from the "
            "shared file"
        )
    if not kit.artifact_unchanged:
        fail(
            f"Reproduced {kit.manifest.artifact.path} as kit was created, "
            f"but {path} was modified since"
        )
    typer.echo(f"Reproduced {kit.manifest.artifact.path}: identical")
    if is_temp:
        calkit.git.rmtree(dest_dir)
