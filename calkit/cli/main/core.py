"""Core functionality in the main namespace of the CLI."""

from __future__ import annotations

import codecs
import contextlib
import csv
import io
import json
import locale
import logging
import os
import posixpath
import re
import shlex
import shutil
import signal
import subprocess
import sys
import textwrap
import threading
import time
import uuid
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import dotenv
import typer
from typing_extensions import Annotated, Optional

import calkit
import calkit.file_parts
import calkit.merge
import calkit.progress
from calkit import (
    DVC_EXTENSIONS,
    FIGURE_DVC_SIZE_THRESH_BYTES,
    FIGURE_EXTENSIONS,
    STAGE_RUNS_FPATH,
    get_dvc_size_thresh_bytes,
)
from calkit.cli import (
    AliasGroup,
    complete_stage_names,
    load_dotenv,
    print_sep,
    raise_error,
    run_cmd,
    warn,
    warn_app_control,
)
from calkit.cli.browser_link import browser_link_app
from calkit.cli.check import (
    check_app,
    check_conda_env,
    check_environment,
    check_matlab_docker_env,
    check_venv,
)
from calkit.cli.config import config_app
from calkit.cli.delete import delete_app
from calkit.cli.describe import describe_app
from calkit.cli.detect import detect_app
from calkit.cli.dev import dev_app
from calkit.cli.export import export_app
from calkit.cli.fix import (
    OursOpt,
    PreferOpt,
    RerunOpt,
    TheirsOpt,
    fix_app,
)
from calkit.cli.hub import hub_app
from calkit.cli.import_ import import_app
from calkit.cli.latex import latex_app
from calkit.cli.list import list_app
from calkit.cli.matlab import run_matlab
from calkit.cli.myst import myst_app
from calkit.cli.new import new_app
from calkit.cli.notebooks import notebooks_app
from calkit.cli.office import office_app
from calkit.cli.open_ import open_app
from calkit.cli.overleaf import overleaf_app
from calkit.cli.quarto import quarto_app
from calkit.cli.rename import rename_app
from calkit.cli.scheduler import scheduler_app
from calkit.cli.show import show_app
from calkit.cli.sync import sync_app
from calkit.cli.update import update_app

if TYPE_CHECKING:
    import git

app = typer.Typer(
    cls=AliasGroup,
    invoke_without_command=True,
    no_args_is_help=True,
    context_settings=dict(help_option_names=["-h", "--help"]),
    pretty_exceptions_show_locals=False,
)
app.add_typer(config_app, name="config", help="Configure Calkit.")
app.add_typer(new_app, name="new|create", help="Create a new Calkit object.")
app.add_typer(delete_app, name="delete|rm", help="Delete a Calkit object.")
app.add_typer(
    rename_app,
    name="rename|mv",
    help=(
        "Rename or move something, updating what refers to it, e.g., "
        "'calkit mv old.csv new.csv'."
    ),
)
app.add_typer(
    notebooks_app,
    name="notebooks|nb",
    help="Work with computational notebooks.",
)
app.add_typer(list_app, name="list|ls", help="List Calkit objects.")
app.add_typer(show_app, name="show", help="Show Calkit objects.")
app.add_typer(describe_app, name="describe|desc", help="Describe things.")
app.add_typer(import_app, name="import", help="Import objects.")
app.add_typer(office_app, name="office", help="Work with Microsoft Office.")
app.add_typer(open_app, name="open", help="Open things.")
app.add_typer(
    browser_link_app,
    name="browser-link",
    help="Link the browser extension to Calkit on this machine.",
)
app.add_typer(
    export_app,
    name="export",
    help="Export data and artifacts from various applications.",
)
app.add_typer(update_app, name="update", help="Update objects.")
app.add_typer(check_app, name="check", help="Check things.")
app.add_typer(fix_app, name="fix", help="Fix things.")
app.add_typer(latex_app, name="latex|tex", help="Work with LaTeX.")
# What MATLAB, Quarto, MyST, and generated stages run, rather than something
# for people to use; see docs/dev/cli.md
app.add_typer(
    detect_app, name="detect", help="Detect what stages use.", hidden=True
)
app.command(name="matlab", hidden=True)(run_matlab)
app.add_typer(quarto_app, name="quarto", help="Work with Quarto.", hidden=True)
app.add_typer(myst_app, name="myst", help="Work with MyST.", hidden=True)
app.add_typer(overleaf_app, name="overleaf|ol", help="Interact with Overleaf.")
app.add_typer(hub_app, name="hub|cloud", help="Interact with a Calkit hub.")
app.add_typer(
    scheduler_app,
    name="scheduler|sch",
    help="Work with a job scheduler (SLURM or PBS).",
)
app.add_typer(dev_app, name="dev", help="Developer tools.", hidden=True)
app.add_typer(sync_app, name="sync", help="Sync with external systems.")


# Where a running pipeline tells its stages about the run: its log, and the
# commit it started from and whether that was all there was
RUN_INFO_ENV_VAR = "CALKIT_RUN_INFO"


def _to_shell_cmd(cmd: list[str]) -> str:
    """Join a command to be compatible with running at the shell.

    This is similar to ``shlex.join`` but works with Git Bash on Windows.

    A single argument is passed through untouched, because that is someone
    writing a shell command line rather than a program and its arguments:
    ``-- "cat a > b"`` means the redirect, and quoting it would turn the
    whole thing into the name of a program that does not exist.
    """
    if len(cmd) == 1:
        return cmd[0]
    quoted_cmd = []
    for part in cmd:
        if (
            any(c.isspace() for c in part)
            or '"' in part[1:-1]
            or "'" in part[1:-1]
        ):
            # Quotes are escaped, and backslashes before one, including the
            # closing quote, are doubled so they stay literal
            escaped = ""
            backslashes = 0
            for c in part:
                if c == "\\":
                    backslashes += 1
                    continue
                if c == '"':
                    escaped += "\\" * (2 * backslashes + 1) + c
                else:
                    escaped += "\\" * backslashes + c
                backslashes = 0
            escaped += "\\" * 2 * backslashes
            quoted_cmd.append(f'"{escaped}"')
        else:
            quoted_cmd.append(part)
    return " ".join(quoted_cmd)


# The top level's options that take a value, which narrowing the CLI to the
# command being run has to skip along with their values
APP_OPTIONS_WITH_VALUES = {
    "directory": ("-C", "--directory"),
    "use_version": ("--use-version",),
}


def find_command_index(args: list[str]) -> int:
    """Index of the command in ``args``, i.e., what's after the top level's
    options, or the length of ``args`` if there's no command.
    """
    takes_value = {
        flag for flags in APP_OPTIONS_WITH_VALUES.values() for flag in flags
    }
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in takes_value else 1
    return min(i, len(args))


def get_passthrough_args(depth: int = 1) -> list[str]:
    """Arguments after a command that passes them to another program, which
    Typer would otherwise take ``--`` and ``--help`` out of.

    ``depth`` is how many words the command is, e.g., 2 for 'dev python'.
    """
    args = sys.argv[1:]
    return args[find_command_index(args) + depth :]


@app.callback()
def main(
    ctx: typer.Context,
    version: Annotated[
        bool,
        typer.Option("--version", help="Show version and exit."),
    ] = False,
    directory: Annotated[
        Optional[str],
        typer.Option(
            *APP_OPTIONS_WITH_VALUES["directory"],
            help=(
                "Change to this directory before doing anything else, so a "
                "project can be worked with from outside it."
            ),
        ),
    ] = None,
    use_version: Annotated[
        Optional[str],
        typer.Option(
            *APP_OPTIONS_WITH_VALUES["use_version"],
            help=(
                "Re-invoke the CLI under a specific calkit-python version "
                "via 'uvx --from'."
            ),
        ),
    ] = None,
) -> None:
    if version:
        typer.echo(f"Calkit {calkit.__version__}")
        raise typer.Exit()
    # Change directory first, so everything below---the project's .env, the
    # config it reads, and whatever command runs next---sees the project
    # rather than wherever the user happened to be standing.
    if directory is not None:
        if not os.path.isdir(directory):
            raise_error(f"Directory does not exist: {directory}")
        os.chdir(directory)
    if use_version:
        _exec_with_version(use_version)
    # Load the project's .env here rather than in the handful of commands
    # that happen to need a secret from it. Which hub a command targets
    # must not depend on that: 'calkit run' loaded it and 'calkit push'
    # didn't, so a CALKIT_HUB in .env sent the two to different hubs.
    load_dotenv()
    _warn_on_stale_calkit_env()
    calkit.upgrade.check(ctx.invoked_subcommand)


def _warn_on_stale_calkit_env() -> None:
    """Warn that ``CALKIT_ENV`` no longer picks a hub.

    It used to, so a leftover one in a shell or a project's .env would
    otherwise silently stop doing anything.
    """
    env = os.environ.get("CALKIT_ENV")
    if not env or env == "test":
        return
    hub_url = calkit.hub.HUB_URLS.get(env)
    # On stderr: this fires on every command, and some of them write
    # machine-readable output on stdout
    warn(
        f"CALKIT_ENV={env} no longer selects a hub; "
        + (
            f"use CALKIT_HUB={hub_url}"
            if hub_url
            else "name the hub by its URL in CALKIT_HUB"
        )
        + " or the project's 'hub' key",
        err=True,
    )


def _exec_with_version(version_spec: str) -> None:
    """Replace this process with ``uvx --from calkit-python<spec> calkit ...``.

    Strips ``--use-version`` from ``sys.argv`` before re-invoking so the
    child process doesn't loop. Requires ``uv`` to be available on PATH.
    """
    from calkit.requirements import _format_uvx_from

    if shutil.which("uvx") is None:
        raise_error(
            "'--use-version' requires 'uvx' (install uv: "
            "https://docs.astral.sh/uv/)."
        )
    cleaned: list[str] = []
    argv = sys.argv[1:]
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--use-version":
            i += 2
            continue
        if a.startswith("--use-version="):
            i += 1
            continue
        cleaned.append(a)
        i += 1
    # A leading ``--`` was only needed to escape *our* option parser
    # (e.g. ``ck --use-version 0.3 -- --version``). Forwarding it would
    # leave the child CLI to interpret it as a positional, so older
    # versions error with "No such command '--version'".
    if cleaned and cleaned[0] == "--":
        cleaned = cleaned[1:]
    cmd = [
        "uvx",
        "--from",
        _format_uvx_from(version_spec),
        "calkit",
    ] + cleaned
    # Building from Git needs Node for the JupyterLab extension, which the
    # CLI doesn't use
    if shutil.which("node") is None:
        os.environ["SKIP_JUPYTER_BUILDER"] = "1"
    os.execvp(cmd[0], cmd)


def project_is_initialized() -> bool:
    """Determine whether the working directory is a Calkit project."""
    import git
    from git.exc import InvalidGitRepositoryError

    # Parent directories count, since a project can be a self-contained
    # directory inside a larger repo and so has no .git of its own. What
    # makes it initialized is its own DVC repo and calkit.yaml.
    try:
        git.Repo(".", search_parent_directories=True)
    except InvalidGitRepositoryError:
        return False
    return os.path.isfile(".dvc/config") and os.path.isfile("calkit.yaml")


@app.command(name="init")
def init(
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            "-f",
            help="Re-initialize even if the project is already initialized.",
        ),
    ] = False,
    no_commit: Annotated[
        bool,
        typer.Option(
            "--no-commit",
            help="Stage the initial files rather than committing them.",
        ),
    ] = False,
) -> None:
    """Initialize the current working directory."""
    from git.exc import InvalidGitRepositoryError

    if project_is_initialized() and not force:
        raise_error(
            "This project is already initialized. "
            "Use --force to re-initialize."
        )
    # Only create a Git repo if we're not already inside one; a project
    # can be a self-contained directory within a larger repo, and nesting
    # a second repo there hides its contents from the outer one.
    try:
        calkit.git.get_repo()
        # A directory the enclosing repo ignores is not part of it, so it
        # gets its own repo rather than being treated as a subdirectory of
        # one that will never track it.
        needs_own_repo = calkit.dvc.enclosing_repo_ignores()
    except InvalidGitRepositoryError:
        needs_own_repo = True
    if needs_own_repo:
        subprocess.run(["git", "init"])
    # A DVC repo can already exist here without a calkit.yaml, e.g., on
    # platforms that set one up for us, so leave it alone rather than
    # failing on DVC's refusal to initialize over an existing .dvc. The
    # marker is .dvc/config, as elsewhere: a .dvc directory without one is
    # an interrupted initialization, which has nothing worth keeping and
    # which DVC will only initialize over with --force.
    if os.path.isfile(os.path.join(".dvc", "config")) and not force:
        typer.echo("DVC is already initialized")
    else:
        result = calkit.dvc.init(force=force or os.path.isdir(".dvc"))
        if result != 0:
            raise_error("Failed to initialize DVC")
    if calkit.dvc.configure_autostage() != 0:
        raise_error("Failed to configure DVC autostage")
    # Commit the newly created .dvc directory. Paths are made absolute
    # because Git resolves them against the repo root, which is not this
    # directory when the project is a subdirectory of a larger repo.
    repo = calkit.git.get_repo()
    repo.git.add(os.path.abspath(".dvc"))
    if not no_commit and calkit.git.get_staged_files(repo=repo):
        repo.git.commit("-m", "Initialize DVC")
    # Pinned before there's a pipeline, so dvc.lock never records hashes
    # of files with this machine's line endings. Committed files keep
    # their content, so none reads as changed.
    attrs = os.path.abspath(".gitattributes")
    pinned = calkit.pin_eol().wrote_gitattributes
    if pinned:
        repo.git.add(attrs)
    # Create an empty calkit.yaml if one doesn't already exist
    if not os.path.isfile("calkit.yaml"):
        calkit.schema.ensure_modeline("calkit.yaml")
        repo.git.add(os.path.abspath("calkit.yaml"))
        if not no_commit and calkit.git.get_staged_files(repo=repo):
            repo.git.commit("-m", "Initialize Calkit")
    elif pinned and not no_commit:
        repo.git.commit(attrs, "-m", "Pin line endings")
    calkit.record_project_path()
    # TODO: Initialize `dvc.yaml`
    # TODO: Add a sane .gitignore file
    # TODO: Add a sane LICENSE file?


@app.command(name="clone")
def clone(
    url: Annotated[
        str,
        typer.Argument(
            help=(
                "Project as OWNER/NAME, or HUB/OWNER/NAME for one on another "
                "hub, e.g., calkit.example.edu/someone/my-proj, or a Git "
                "repo URL."
            )
        ),
    ],
    location: Annotated[
        str | None,
        typer.Argument(
            help="Location to clone to (default will be ./{repo_name})"
        ),
    ] = None,
    use_ssh: Annotated[
        bool | None,
        typer.Option(
            "--ssh/--https",
            help=(
                "Use SSH or HTTPS with Git. Defaults to SSH for GitHub if "
                "it's set up, i.e., GitHub accepts a key here."
            ),
        ),
    ] = None,
    hub: Annotated[
        str | None,
        typer.Option(
            "--hub",
            help=(
                "URL of the project's hub, e.g., https://calkit.example.edu. "
                "Defaults to calkit.io."
            ),
        ),
    ] = None,
    no_config_remote: Annotated[
        bool,
        typer.Option(
            "--no-config-remote",
            help="Do not automatically configure Calkit DVC remote.",
        ),
    ] = False,
    no_dvc_pull: Annotated[
        bool, typer.Option("--no-dvc-pull", help="Do not pull DVC objects.")
    ] = False,
    non_recursive: Annotated[
        bool,
        typer.Option(
            "--no-recursive", help="Do not recursively clone submodules."
        ),
    ] = False,
) -> None:
    """Clone or download a copy of a project."""
    from calkit import install
    from calkit.config import normalize_hub_url

    def hub_url(hub: str) -> str:
        # 'localhost' is the development hub, whose web app has a port
        url = normalize_hub_url(hub)
        return (
            calkit.hub.HUB_URLS["local"] if url == "http://localhost" else url
        )

    # GitHub's SSH URL can also be written the way uv and pip write it
    if url.startswith("ssh://git@github.com/"):
        url = "git@github.com:" + url.removeprefix("ssh://git@github.com/")
    # A project named by its owner and name, and maybe its hub, has its repo
    # URL fetched from that hub
    from_hub = False
    parts = url.split("/")
    if url.startswith(("github.com/", "gitlab.com/")):
        url = "https://" + url
    elif not url.startswith(("https://", "http://", "git@", "ssh://")):
        if len(parts) == 3:
            if hub is not None and hub_url(hub) != hub_url(parts[0]):
                raise_error(
                    f"--hub {hub} doesn't match the hub in {url}; give one"
                )
            hub, parts = parts[0], parts[1:]
        if len(parts) != 2 or not all(parts):
            raise_error(
                "Calkit projects must be specified like OWNER/NAME, or "
                "HUB/OWNER/NAME, e.g., calkit.example.edu/someone/my-proj"
            )
        owner_name, project_name = parts
        if hub is not None:
            calkit.config.set_hub(hub_url(hub))
        typer.echo("Fetching Git repo URL from the hub")
        try:
            project = calkit.hub.get(f"/projects/{owner_name}/{project_name}")
        except Exception as e:
            raise_error(f"Failed to fetch project information: {e}")
        url = project["git_repo_url"]
        if not url.endswith(".git"):
            url += ".git"
        from_hub = True
    # Set up the project for its hub, e.g., its DVC remote, even when it's
    # given by its repo URL
    if hub is not None:
        calkit.config.set_hub(hub_url(hub))
    # A new machine may not have Git yet
    if not install.can_run_git() and not install.prompt_and_install(
        "git", interactive=calkit.core.is_tty()
    ):
        raise_error(
            install.get_unsupported_message("git") or "Git is required"
        )
    # Use SSH for GitHub when it's set up, unless asked for one or the other,
    # so pushing later needs no token
    ssh_given = use_ssh is True
    if use_ssh is False and url.startswith("git@github.com:"):
        url = "https://github.com/" + url.removeprefix("git@github.com:")
    on_github = url.startswith("https://github.com/")
    ssh_ok = False
    if use_ssh is None:
        use_ssh = ssh_ok = on_github and calkit.github.can_use_ssh()
        if use_ssh:
            typer.echo("Cloning over SSH, which is set up for GitHub")
    if use_ssh and on_github:
        url = url.replace("https://github.com/", "git@github.com:")
    # Cloning over SSH needs a key GitHub accepts, so offer to add one
    if (
        url.startswith("git@github.com:")
        and not ssh_ok
        and calkit.core.is_tty()
        and not calkit.github.can_use_ssh()
    ):
        if typer.confirm(
            "SSH not set up for GitHub. Set up now?", default=True
        ):
            from calkit.cli.config import config_github_ssh

            # It exits early if SSH works after all, e.g., once GitHub's
            # host key is trusted, or if setting it up fails
            try:
                config_github_ssh()
            except typer.Exit:
                pass
            ssh_ok = calkit.github.can_use_ssh(interactive=True)
        if not ssh_ok and not ssh_given:
            typer.echo("Cloning over HTTPS")
            url = "https://github.com/" + url.removeprefix("git@github.com:")
    # Over HTTPS, Git gets GitHub credentials for a hub's project from the
    # hub, if it has them, so this machine needs no sign-in to GitHub, which
    # the browser extension can't ask for; only for a hub's project, which
    # its GitHub App can reach, since the user's own credentials are dropped
    hub_credentials = False
    if from_hub and url.startswith("https://github.com/"):
        try:
            calkit.hub.get(
                "/user/github-token", allow_login=False, max_retries=2
            )
            hub_credentials = True
        except Exception:
            pass
    # Git clone
    cmd = ["git"]
    if hub_credentials:
        cmd += calkit.git.get_github_credential_args()
    cmd += ["clone", url]
    if not non_recursive:
        cmd.append("--recursive")
    if location is not None:
        cmd.append(location)
    try:
        subprocess.check_call(cmd)
    except subprocess.CalledProcessError:
        raise_error("Failed to clone with Git")
    if location is None:
        location = url.split("/")[-1].removesuffix(".git")
    typer.echo(f"Moving into repo dir: {location}")
    os.chdir(location)
    cloned = calkit.git.get_repo()
    if hub_credentials:
        calkit.git.configure_github_credentials(cloned)
    # Over SSH or from any URL too, while signed in, if Git has none
    for key, value in calkit.git.configure_identity(cloned).items():
        typer.echo(f"Set Git {key} to {value} from your hub account")
    calkit.record_project_path()
    # So Git merges dvc.lock and stage run records stage by stage
    calkit.merge.configure_driver()
    # Submodules the project's .gitattributes can't reach would otherwise
    # be checked out with this platform's line endings, so stages that use
    # them read as out of date wherever dvc.lock wasn't written
    if converted := calkit.pin_submodules_eol().converted:
        typer.echo(
            f"Rewrote {len(converted)} files in submodules with the line "
            "endings they were committed with"
        )
    # Setup auth for any Calkit remotes
    if not no_config_remote:
        remotes = calkit.dvc.get_remotes()
        for name, url in remotes.items():
            if name == "calkit" or name.startswith("calkit:"):
                typer.echo(f"Setting up authentication for DVC remote: {name}")
                calkit.dvc.set_remote_auth(remote_name=name)
    # DVC pull, where outputs of stages that haven't run and data no remote
    # has don't fail the clone, but a remote that can't be reached does
    if not no_dvc_pull:
        try:
            result = calkit.dvc.run_dvc_command(["pull", "--allow-missing"])
            if result != 0:
                raise_error("Failed to pull from DVC remote(s)")
        except Exception as e:
            raise_error(f"Failed to pull from DVC remote(s): {e}")
        calkit.dvc.zip.sync_all(direction="to-workspace")
        zipped = {
            zip_path: workspace_path
            for workspace_path, zip_path in (
                calkit.dvc.zip.get_zip_path_map().items()
            )
        }
        missing = [zipped.get(p, p) for p in calkit.dvc.get_missing_outs()]
        if missing:
            reason = (
                "they aren't in the project's DVC remote"
                if calkit.dvc.get_remotes()
                else "the project has no DVC remote"
            )
            listed = "\n".join(f"  {path}" for path in missing[:10])
            if len(missing) > 10:
                listed += f"\n  ...and {len(missing) - 10} more"
            warn(
                f"These outputs weren't pulled, since {reason}:\n{listed}\n"
                "Copy them from a machine that has them, or run "
                "'calkit push' there to store them"
            )


def _format_dvc_data_status(status: dict, zip_path_map: dict[str, str]) -> str:
    """Format DVC data status, substituting zip paths with workspace paths."""
    reverse_zip = {zip_p: ws for ws, zip_p in zip_path_map.items()}
    color_map = {
        "added": typer.colors.GREEN,
        "modified": typer.colors.YELLOW,
        "deleted": typer.colors.RED,
        "renamed": typer.colors.CYAN,
    }

    def transform(path: str) -> str | None:
        if path in reverse_zip:
            return reverse_zip[path] + " (zipped)"
        return path

    def format_section(changes: dict, title: str) -> list[str]:
        entries = []
        for change_type, color in color_map.items():
            for item in changes.get(change_type, []):
                if isinstance(item, dict):
                    old = transform(item.get("old", ""))
                    new = transform(item.get("new", ""))
                    if old is not None and new is not None:
                        line = typer.style(
                            f"        {change_type}: {old} -> {new}", fg=color
                        )
                        entries.append(line)
                else:
                    display = transform(item)
                    if display is not None:
                        line = typer.style(
                            f"        {change_type}: {display}", fg=color
                        )
                        entries.append(line)
        if not entries:
            return []
        return [title] + entries

    lines = []
    lines += format_section(
        status.get("committed", {}), "DVC committed changes:"
    )
    lines += format_section(
        status.get("uncommitted", {}), "DVC uncommitted changes:"
    )
    not_in_cache = [transform(p) for p in status.get("not_in_cache", [])]
    not_in_cache = [p for p in not_in_cache if p is not None]
    if not_in_cache:
        lines.append(typer.style("Files not in cache:", bold=True))
        for p in not_in_cache:
            lines.append(f"        {p}")
    not_in_remote = [transform(p) for p in status.get("not_in_remote", [])]
    not_in_remote = [p for p in not_in_remote if p is not None]
    if not_in_remote:
        lines.append(typer.style("Files not in remote:", bold=True))
        for p in not_in_remote:
            lines.append(f"        {p}")
    if not lines:
        return "No changes.\n"
    return "\n".join(lines) + "\n"


@app.command(name="status|st")
def get_status(
    targets: Annotated[
        list[str] | None,
        typer.Argument(
            help=(
                "Optional targets to check status for. These may be "
                "pipeline stage names or repo paths."
            ),
        ),
    ] = None,
    categories: Annotated[
        list[str] | None,
        typer.Option(
            "--category",
            "-c",
            help=(
                "Status categories to show: project, questions, git, dvc, "
                "pipeline, syncs, or imports. By default, all but imports are "
                "shown, since checking imports asks each one's source. "
                "Naming syncs asks each system for new edits, which is "
                "otherwise done at most every few minutes. Can be specified "
                "multiple times."
            ),
        ),
    ] = None,
    no_check_envs: Annotated[
        bool,
        typer.Option(
            "--no-env-check",
            help=(
                "Skip environment checks. "
                "Note that this may produce an inaccurate pipeline status "
                "if materialized environments have changed."
            ),
        ),
    ] = False,
    as_json: Annotated[
        bool, typer.Option("--json", help="Output status as JSON.")
    ] = False,
) -> None:
    """View status (project, version control, syncs, and/or pipeline)."""
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import AbstractContextManager, nullcontext

    import git
    from git.exc import InvalidGitRepositoryError
    from rich.status import Status

    def step(text: str) -> None:
        # Say what's being worked out, while there's a spinner to say it
        if isinstance(spinner, Status):
            spinner.update(text)

    def start_docker() -> None:
        # Asked with the spinner out of the way, as in 'calkit run'
        import calkit.docker

        if isinstance(spinner, Status):
            spinner.stop()
        try:
            calkit.docker.ensure_ready(interactive=True)
        finally:
            if isinstance(spinner, Status):
                spinner.start()

    def get_pipeline_status() -> calkit.pipeline.PipelineStatus:
        return calkit.pipeline.get_status(
            ck_info=ck_info,
            targets=targets,
            check_environments=not no_check_envs,
            clean_notebooks=True,
            compile_to_dvc=True,
            with_data_status="dvc" in (categories or []),
            with_storage_problems="dvc" in (categories or []),
            quiet_environment_checks=True,
            progress=step,
            start_docker=start_docker if can_ask else None,
        )

    def get_requirements_problem(interactive: bool) -> str | None:
        # What the project's requirements need that this machine lacks,
        # offering to install it with the spinner out of the way
        import contextlib
        import io

        if interactive and isinstance(spinner, Status):
            spinner.stop()
        try:
            # Quiet unless asking, keeping stdout clean for --json
            out = sys.stderr if interactive else io.StringIO()
            with contextlib.redirect_stdout(out):
                for req_wdir, req_info in calkit.iter_projects(
                    ck_info=ck_info
                ):
                    with calkit.in_project(req_wdir):
                        calkit.check_requirements(
                            ck_info=req_info, interactive=interactive
                        )
        except Exception as e:
            # E.g., typer.Exit, which says nothing
            return str(e) or "Unmet requirements"
        finally:
            if interactive and isinstance(spinner, Status):
                spinner.start()
        return None

    def get_dvc_data_status() -> dict:
        # Reuse what the pipeline status computed under the same DVC lock
        if (
            pipeline_status is not None
            and pipeline_status.dvc_data_status is not None
        ):
            return dict(pipeline_status.dvc_data_status)
        return dict(calkit.dvc.get_dvc_repo().data_status())

    load_dotenv()
    # Status only reads calkit.yaml, so skip the slower round-trip parser
    ck_info = calkit.load_calkit_info(read_only=True)
    # As 'calkit run' does, so requirements and switches see the same
    # variables in both
    calkit.set_env_vars(ck_info=ck_info)
    # Status is usually the first command someone runs on a project that
    # isn't theirs, which is exactly when the variables it declares are
    # missing. Ask while there's somebody to answer -- the environment
    # checks below need them. Unlike 'calkit run', status reports rather
    # than enforces, so anything still unset is a warning: it must not stop
    # the rest of the status from being shown.
    if ck_info:
        # Named bare, since a subproject reads the same variables, and
        # setting one here sets it for all of them
        missing_env_vars: list[str] = []
        for sp_wdir, sp_info in calkit.iter_projects(ck_info=ck_info):
            with calkit.in_project(sp_wdir):
                for name in calkit.requirements.resolve_env_var_deps(sp_info):
                    if name not in missing_env_vars:
                        missing_env_vars.append(name)
        if missing_env_vars:
            warn(
                "Missing environmental variable(s): "
                + ", ".join(missing_env_vars)
                + ". Set with 'calkit set-env-var <name> <value>'.",
                # Keep machine-readable output on stdout uncorrupted
                err=as_json,
            )
    # If there's anything in ck_info and this isn't a Git repo, initialize one.
    # Use search_parent_directories so a subproject folder inside a parent repo
    # is discovered correctly rather than getting a new git init.
    if ck_info:
        try:
            calkit.git.get_repo()
        except InvalidGitRepositoryError:
            git.Repo.init()
        # Likewise, if this isn't a DVC repo, initialize one so the pipeline
        # can be compiled and its status reported. DVC init requires a Git
        # repo, which the block above ensures exists. Ask DVC rather than
        # looking for ./.dvc, since its discovery walks up and a subproject
        # inside an initialized parent would otherwise get a nested repo.
        from dvc.exceptions import NotDvcRepoError

        try:
            calkit.dvc.get_dvc_repo()
        except NotDvcRepoError:
            # Not for a project with nothing for DVC, e.g., a website
            # showing imported results, which an editor checking its status
            # would otherwise turn into a DVC repo
            if (
                (ck_info.get("pipeline") or {}).get("stages")
                or ck_info.get("subprojects")
                or os.path.isfile("dvc.yaml")
            ):
                typer.echo("Initializing DVC repository")
                try:
                    result = calkit.dvc.init(quiet=True)
                    if result != 0:
                        raise subprocess.CalledProcessError(result, "dvc init")
                except subprocess.CalledProcessError as e:
                    raise_error(f"Failed to initialize DVC repository: {e}")
        except Exception as e:
            # E.g., DVC's site cache dir isn't writable, which init can't fix
            raise_error(
                f"Failed to open DVC repo: {e.__class__.__name__}: {e}"
            )
    default_categories = [
        "project",
        "questions",
        "git",
        "dvc",
        "syncs",
        "pipeline",
    ]
    valid_categories = default_categories + ["imports"]
    # Asked for by name, it's worth waiting for
    quick_syncs = categories is None
    if categories is not None:
        for category in categories:
            if category not in valid_categories:
                raise_error(
                    f"Invalid category: {category}. Valid categories are: "
                    f"{valid_categories}"
                )
    else:
        categories = default_categories
    # Without calkit.yaml, these would read as an empty project
    if {"project", "questions", "pipeline", "syncs", "imports"} & set(
        categories
    ):
        # Stop at the Git top level, since a nested repo is its own project,
        # and before home, where a calkit.yaml is likely stray
        home_path = os.path.realpath(os.path.expanduser("~"))
        project_dir: str | None = os.path.abspath(".")
        while project_dir is not None and not os.path.isfile(
            os.path.join(project_dir, "calkit.yaml")
        ):
            parent = os.path.dirname(project_dir)
            at_top = (
                parent == project_dir
                or home_path in (project_dir, parent)
                or os.path.exists(os.path.join(project_dir, ".git"))
            )
            project_dir = None if at_top else parent
        if project_dir != os.path.abspath("."):
            if project_dir is None:
                warn(
                    f"No calkit.yaml in {os.getcwd()}; not a Calkit "
                    "project. Run 'calkit init' or change to project "
                    "directory.",
                    err=as_json,
                )
            else:
                warn(
                    f"No calkit.yaml in {os.getcwd()}; project is at "
                    f"{project_dir}. Change to that directory.",
                    err=as_json,
                )
    # Everything is worked out before anything is shown, which can take a
    # while, e.g., when environments are checked again, so a spinner shows
    # until then. It writes to its own copy of the terminal, since what the
    # environment checks' tools print is discarded.
    # Whether there's someone to ask is worked out before the spinner starts
    can_ask = not as_json and calkit.core.is_tty()
    spinner: AbstractContextManager = nullcontext()
    mintty = calkit.core.is_mintty(sys.stderr)
    if not as_json and (calkit.core.is_terminal(sys.stderr) or mintty):
        import logging

        from rich.console import Console

        # mintty takes ANSI and UTF-8, though it isn't a console
        spinner = Console(
            file=os.fdopen(
                os.dup(2), "w", encoding="utf-8" if mintty else None
            ),
            force_terminal=mintty or None,
            legacy_windows=False if mintty else None,
        ).status("Checking status")
        # DVC's progress bars would each be printed above the spinner, and
        # they're shown only if this is at or below their level
        logging.getLogger("dvc.progress").setLevel(logging.CRITICAL + 1)
        # Importing DVC sets up its logging and colorama on the streams it
        # finds, which would otherwise be the spinner's stand-ins for them
        import dvc  # noqa: F401
    with spinner, ThreadPoolExecutor(max_workers=8) as pool:
        # Asked for while everything else is worked out, so it adds no time
        # unless it's slower than all of that
        sync_futures = []
        overleaf_futures = {}
        sync_problems: list[str] = []
        if "syncs" in categories:
            from calkit.syncs import (
                get_google_doc_status,
                get_overleaf_project_ids,
                get_syncs,
                pull_from_overleaf_quickly,
            )

            try:
                sync_futures = [
                    pool.submit(get_google_doc_status, s, quick=quick_syncs)
                    for s in get_syncs(ck_info)
                ]
            except Exception as e:
                sync_problems.append(str(e))
            # One that can't be read mustn't keep the rest from being shown
            try:
                if quick_syncs:
                    overleaf_futures = {
                        project_id: pool.submit(
                            pull_from_overleaf_quickly, project_id
                        )
                        for project_id in get_overleaf_project_ids()
                    }
            except Exception:
                # Said below, where it happens again
                pass
        pipeline_status = None
        running_status = None
        import_statuses = None
        if "imports" in categories:
            from calkit.provenance import get_import_statuses

            step("Checking imports against their sources")
            import_statuses = get_import_statuses(ck_info)
        if "pipeline" in categories or "dvc" in categories:
            # If a run is in progress it holds the DVC lock, so computing
            # the full status would just error out (and would mutate files
            # like dvc.yaml or notebooks mid-run). Report the running stage
            # from the run log instead.
            running_status = _get_running_pipeline_status(ck_info=ck_info)
        if running_status is None and (
            "pipeline" in categories or "dvc" in categories
        ):
            # Sync zips so the zip files reflect current workspace state before
            # reporting status
            step("Syncing zip files")
            calkit.dvc.zip.sync_all(direction="to-zip")
            if _has_google_stages(ck_info):
                from calkit.google import record_edit_times

                step("Checking Google files")
                try:
                    record_edit_times(ck_info, quick=True)
                except Exception as e:
                    warn(
                        f"Failed to check Google files for edits ({e}), so "
                        "edited ones may not show as out of date",
                        err=as_json,
                    )
            pipeline_status = get_pipeline_status()
            unmet = None
            if pipeline_status.failed_environment_checks:
                # One may fail to build for an app the project requires,
                # e.g., Node.js, which is offered as 'calkit run' does
                step("Checking requirements")
                unmet = get_requirements_problem(interactive=False)
                if unmet is not None and can_ask:
                    unmet = get_requirements_problem(interactive=True)
                    if unmet is None:
                        pipeline_status = get_pipeline_status()
            if pipeline_status.failed_environment_checks:
                warn(
                    "Failed pipeline environment checks for: "
                    + ", ".join(pipeline_status.failed_environment_checks)
                    + ". Run 'calkit check env -n <name>' for details."
                    + (
                        f"\n{unmet}\nRun 'calkit check reqs' to install or "
                        "set up what's missing."
                        if unmet is not None
                        else ""
                    ),
                    err=as_json,
                )
        # Checking questions needs to know which stages are stale, which is the
        # expensive part of the pipeline status computed above, so reuse that
        # rather than asking DVC a second time
        questions_status = None
        if "questions" in categories and ck_info.get("questions"):
            from calkit.pipeline import (
                frozen_tainted_stage_names,
                get_downstream_stage_names,
            )
            from calkit.questions import check_questions

            stale_stages = None
            frozen_stages = None
            # A pipeline status that bailed out, e.g., on a failed environment
            # check, has no staleness in it; let the check work it out itself
            # rather than reporting evidence as current because nothing was
            # computed
            if (
                pipeline_status is not None
                and not pipeline_status.errors
                and not pipeline_status.failed_environment_checks
            ):
                # What reads an out-of-date stage's outputs is rebuilt with it
                stale_stages = get_downstream_stage_names(
                    {
                        n.split("@")[0]
                        for n in pipeline_status.stale_stage_names
                    }
                )
                try:
                    frozen_stages = frozen_tainted_stage_names(ck_info=ck_info)
                except Exception:
                    frozen_stages = set()
            # The summary doesn't say what changed since an answer was edited,
            # which is the only part that needs history, so skip reading it
            step("Checking questions")
            questions_status = check_questions(
                ck_info=ck_info,
                stale_stages=stale_stages,
                frozen_stages=frozen_stages,
                check_history=False,
            )
        # Paths tracked where they shouldn't be, found with the pipeline's
        # status, which builds the DVC index this needs anyway, unless it
        # stopped short
        storage_problems = None
        if "dvc" in categories and running_status is None:
            if pipeline_status is not None:
                storage_problems = pipeline_status.storage_problems
            if storage_problems is None:
                step("Checking where files are stored")
                try:
                    storage_problems = calkit.dvc.get_storage_problems()
                except Exception:
                    pass
        sync_statuses: list[dict] = []
        if "syncs" in categories:
            from calkit.syncs import get_overleaf_statuses

            step("Checking syncs")
            sync_statuses = [f.result() for f in sync_futures]
            try:
                sync_statuses += get_overleaf_statuses(
                    {k: f.result() for k, f in overleaf_futures.items()}
                    if quick_syncs
                    else None
                )
            except Exception as e:
                sync_problems.append(f"Couldn't check Overleaf: {e}")
    if as_json:
        status_dict: dict[str, Any] = {}
        if "project" in categories:
            status = calkit.get_latest_project_status()
            status_dict["project"] = (
                None
                if status is None
                else {
                    "status": status.status,
                    "message": status.message,
                    "timestamp": status.timestamp.isoformat(),
                }
            )
        if questions_status is not None:
            status_dict["questions"] = questions_status.model_dump(mode="json")
        if "git" in categories:
            try:
                repo = calkit.git.get_repo()
                changed_files = calkit.git.get_changed_files(repo=repo)
                staged_files = calkit.git.get_staged_files(repo=repo)
                untracked_files = calkit.git.get_untracked_files(repo=repo)
                if targets:
                    target_prefixes = [
                        Path(target).as_posix().rstrip("/")
                        for target in targets
                    ]

                    def _matches_target(path: str) -> bool:
                        path = Path(path).as_posix()
                        return any(
                            path == prefix or path.startswith(prefix + "/")
                            for prefix in target_prefixes
                        )

                    changed_files = [
                        path for path in changed_files if _matches_target(path)
                    ]
                    staged_files = [
                        path for path in staged_files if _matches_target(path)
                    ]
                    untracked_files = [
                        path
                        for path in untracked_files
                        if _matches_target(path)
                    ]
                status_dict["git"] = {
                    "branch": None
                    if repo.head.is_detached
                    else repo.active_branch.name,
                    "is_dirty": repo.is_dirty(untracked_files=True),
                    "changed_files": changed_files,
                    "staged_files": staged_files,
                    "untracked_files": untracked_files,
                }
            except InvalidGitRepositoryError:
                status_dict["git"] = {"error": "Not a Git repository"}
        if "dvc" in categories:
            try:
                data_status = get_dvc_data_status()
                data_status.pop("git", None)
                status_dict["dvc"] = calkit.dvc.data_status_as_posix(
                    data_status
                )
            except Exception as e:
                status_dict["dvc"] = {"error": f"{e.__class__.__name__}: {e}"}
            status_dict["storage"] = storage_problems
        if "pipeline" in categories or "dvc" in categories:
            if running_status is not None:
                status_dict["pipeline"] = running_status
            elif pipeline_status is None:
                status_dict["pipeline"] = None
            else:
                status_dict["pipeline"] = pipeline_status.model_dump(
                    mode="json"
                )
        if "syncs" in categories:
            status_dict["syncs"] = sync_statuses
            if sync_problems:
                status_dict["sync_problems"] = sync_problems
        if import_statuses is not None:
            status_dict["imports"] = import_statuses
        print(json.dumps(status_dict, indent=2, default=str))
        return
    if "project" in categories:
        print_sep("Project")
        # Print latest status
        status = calkit.get_latest_project_status()
        if status is not None:
            ts = status.timestamp.strftime("%Y-%m-%d %H:%M:%S")
            colors = {
                "in-progress": "blue",
                "on-hold": "yellow",
                "completed": "green",
            }
            status_txt = typer.style(
                status.status, fg=colors.get(status.status)
            )
            typer.echo(f"Current status: {status_txt} (updated {ts} UTC)")
        else:
            typer.echo(
                'Project status not set. Use "calkit new status" to update.'
            )
        typer.echo()
    if questions_status is not None:
        from calkit.questions import format_summary

        print_sep("Questions")
        # The summary can carry a check mark, which a Windows console
        # can't encode
        calkit.echo(format_summary(questions_status))
        if not questions_status.ok:
            typer.echo("Run 'calkit check questions' for details.")
        typer.echo()
    if import_statuses is not None:
        print_sep("Imports")
        if not import_statuses:
            typer.echo("Nothing is imported.")
        labels = {
            "up-to-date": ("up to date", "green"),
            "update-available": ("update available", "yellow"),
            "source-moved": ("source has moved on", "yellow"),
            "source-changed": ("source changed in calkit.yaml", "yellow"),
            "edited": ("edited since imported", "red"),
            "missing": ("missing", "red"),
            "unknown": ("can't tell", None),
        }
        for s in import_statuses:
            label, color = labels[s["status"]]
            detail = f" ({s['detail']})" if s["detail"] else ""
            typer.echo(
                f"{s['path']}: {typer.style(label, fg=color)}{detail}, "
                f"from {s['source']}"
            )
        if any(
            s["status"]
            in (
                "update-available",
                "source-moved",
                "source-changed",
                "missing",
            )
            for s in import_statuses
        ):
            typer.echo("Run 'calkit sync import <path>' to bring one in.")
        typer.echo()
    if sync_statuses or sync_problems or categories == ["syncs"]:
        from calkit.syncs import APPS, describe_status

        print_sep("Syncs")
        for problem in sync_problems:
            warn(problem)
        if not sync_statuses and not sync_problems:
            typer.echo("No files are synced")
        for s in sync_statuses:
            text, color = describe_status(s)
            typer.echo(
                f"{s['path']} ({APPS[s['kind']]}): "
                + typer.style(text, fg=color)
            )
        if any(s["edited_here"] or s["edited_there"] for s in sync_statuses):
            typer.echo("Run 'calkit sync' to sync them.")
        typer.echo()
    if "git" in categories:
        print_sep("Git")
        git_cmd = ["git", "status"]
        if targets:
            git_cmd += ["--"] + targets
        run_cmd(git_cmd)
        try:
            repo = calkit.git.get_repo()
            unmerged = calkit.merge.get_unmerged_paths(repo)
            operation = calkit.merge.get_operation(repo)
        except Exception:
            unmerged, operation = [], None
        if operation is not None and any(
            calkit.merge.is_merged_file(p) for p in unmerged
        ):
            typer.echo(
                "Run 'calkit fix merge-conflicts' to resolve the conflicts "
                "in dvc.lock and stage run records"
            )
        typer.echo()
    if "dvc" in categories:
        print_sep("DVC")
        from dvc.exceptions import NotDvcRepoError

        try:
            calkit.dvc.get_dvc_repo()
        except NotDvcRepoError:
            typer.echo("This is not a DVC repository.\n")
        except Exception as e:
            typer.echo(
                f"Failed to open DVC repo: {e.__class__.__name__}: {e}\n"
            )
        else:
            zip_path_map = calkit.dvc.zip.get_zip_path_map()
            raw = get_dvc_data_status()
            raw.pop("git", None)
            raw = calkit.dvc.data_status_as_posix(raw)
            typer.echo(_format_dvc_data_status(raw, zip_path_map))
            # A pipeline can have an output per item, each with the same
            # problem, so only the first few are shown
            n_shown = 10
            for problem in (storage_problems or [])[:n_shown]:
                warn(problem["message"])
            if storage_problems and len(storage_problems) > n_shown:
                warn(
                    f"...and {len(storage_problems) - n_shown} more", prefix=""
                )
            if any(p["kind"] != "large" for p in storage_problems or []):
                typer.echo(
                    "Run 'calkit check storage' for detail, or 'calkit fix "
                    "storage' to fix them.\n"
                )
            elif storage_problems:
                typer.echo("Run 'calkit check storage' for detail.\n")
    if "pipeline" in categories or "dvc" in categories:
        print_sep("Pipeline")
        if running_status is not None:
            _print_running_pipeline_status(running_status)
            return
        for switch_name, picked in (
            pipeline_status.switches if pipeline_status else {}
        ).items():
            if picked is None:
                typer.echo(
                    f"Environment '{switch_name}' picks nothing on this "
                    "machine"
                )
            else:
                typer.echo(
                    f"Environment '{switch_name}' picks '{picked}' here"
                )
        # Nicely format the results from pipeline status
        if pipeline_status and pipeline_status.errors:
            warn("Pipeline status unavailable due to errors:")
            for error in pipeline_status.errors:
                warn(error)
            return
        if pipeline_status and not pipeline_status.has_pipeline:
            typer.echo("This project has no pipeline.")
            return
        # A failed environment check makes get_status bail out before computing
        # staleness, leaving stale_stages empty. Don't let that masquerade as an
        # up-to-date pipeline---say plainly that the status is unknown.
        elif pipeline_status and pipeline_status.failed_environment_checks:
            # The failing environments were already named in the warning emitted
            # right after computing pipeline_status, so keep this explanatory
            # only rather than repeating the list.
            typer.echo(
                "Pipeline status unavailable until the failed environment "
                "checks above are resolved."
            )
            return
        elif pipeline_status and pipeline_status.is_stale:
            typer.echo("Stale stages:")
            ck_stages = (ck_info.get("pipeline") or {}).get("stages") or {}
            for stage_name in pipeline_status.stale_stage_names:
                stale_stage = pipeline_status.stale_stages.get(stage_name)
                if stale_stage is None:
                    continue
                typer.echo(f"        {typer.style(stage_name, fg='yellow')}:")
                ck_stage = ck_stages.get(stage_name)
                if (
                    isinstance(ck_stage, dict)
                    and ck_stage.get("kind") == "manual-step"
                ):
                    warn(
                        "          is a manual step: "
                        f"{ck_stage.get('message')}",
                        prefix="",
                    )
                if stale_stage.cannot_run_here:
                    # 'calkit check reqs' details requirements, so the line
                    # stays short; anything else is said here
                    reason = stale_stage.cannot_run_here
                    if calkit.pipeline.REQUIREMENTS_FIX_HINT in reason:
                        line = (
                            "can't run on this machine; "
                            "see 'calkit check reqs' for details"
                        )
                    else:
                        line = f"can't run on this machine: {reason}"
                    warn(f"          {line}", prefix="")
                if stale_stage.always_run:
                    typer.echo("          always runs")
                if stale_stage.modified_command:
                    typer.echo("          modified command")
                if stale_stage.unmet_requirements:
                    typer.echo("          unmet requirements:")
                    for unmet in stale_stage.unmet_requirements:
                        typer.echo(f"            {unmet}")
                # Show stale outputs for this stage
                if stale_stage.stale_outputs:
                    typer.echo("          stale outputs:")
                    for output_path in stale_stage.stale_outputs:
                        typer.echo(f"            {output_path}")
                # Show modified outputs from this stage
                if stale_stage.modified_outputs:
                    typer.echo("          modified outputs:")
                    for output_path in stale_stage.modified_outputs:
                        typer.echo(f"            {output_path}")
                # Show modified inputs making the stage stale
                if stale_stage.modified_inputs:
                    typer.echo("          modified inputs:")
                    # Parts of a file are shown as the file, naming them
                    for input_path in calkit.file_parts.describe(
                        stale_stage.modified_inputs
                    ):
                        ignored = stale_stage.ignored_files_in_inputs.get(
                            input_path
                        )
                        if ignored:
                            warn(
                                f"            {input_path} (contains "
                                f"Git-ignored files: {', '.join(ignored)})",
                                prefix="",
                            )
                        else:
                            typer.echo(f"            {input_path}")
            if pipeline_status.always_run_stage_names:
                typer.echo("Always-run stages:")
                for stage_name in pipeline_status.always_run_stage_names:
                    typer.echo(f"        {typer.style(stage_name, fg='cyan')}")
        elif pipeline_status:
            typer.echo("Pipeline is up to date.")
            if pipeline_status.always_run_stage_names:
                typer.echo("Always-run stages:")
                for stage_name in pipeline_status.always_run_stage_names:
                    typer.echo(f"        {typer.style(stage_name, fg='cyan')}")
        # Ignored files aren't carried to other machines by Git, so the stage
        # hashes its input differently there and looks stale, e.g., in CI
        if pipeline_status and pipeline_status.ignored_files_in_inputs:
            warn(
                "Git-ignored files in stage inputs, so these stages will be "
                "stale on other machines, e.g., in CI:"
            )
            for (
                stage_name,
                inputs,
            ) in pipeline_status.ignored_files_in_inputs.items():
                warn(f"        {stage_name}:", prefix="")
                for input_path, files in inputs.items():
                    warn(f"          {input_path}:", prefix="")
                    for path in files:
                        warn(f"            {path}", prefix="")


@app.command(name="diff")
def diff(
    staged: Annotated[
        bool,
        typer.Option(
            "--staged", help="Show a diff from files staged with Git."
        ),
    ] = False,
) -> None:
    """Get a unified Git and DVC diff."""
    print_sep("Code (Git)")
    git_cmd = ["git", "diff"]
    if staged:
        git_cmd.append("--staged")
    run_cmd(git_cmd)
    print_sep("Pipeline (DVC)")
    calkit.dvc.run_dvc_command(["diff"])


@app.command(name="add")
def add(
    paths: list[str],
    existing_only: Annotated[
        bool,
        typer.Option(
            "--existing",
            "-e",
            help=(
                "Only add files that already exist in the repo, i.e., "
                "don't add any untracked ones."
            ),
        ),
    ] = False,
    commit_message: Annotated[
        str | None,
        typer.Option(
            "-m",
            "--commit-message",
            help="Automatically commit and use this as a message.",
        ),
    ] = None,
    auto_commit_message: Annotated[
        bool,
        typer.Option(
            "--auto-message",
            "-M",
            help="Commit with an automatically-generated message.",
        ),
    ] = False,
    disable_auto_ignore: Annotated[
        bool, typer.Option("--no-auto-ignore", help="Disable auto-ignore.")
    ] = False,
    push_commit: Annotated[
        bool, typer.Option("--push", help="Push after committing.")
    ] = False,
    to: Annotated[
        str | None,
        typer.Option(
            "--to",
            "-t",
            help="System with which to add (git, dvc, or dvc-zip).",
        ),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            "--dry",
            help="Show what would be added without actually adding it.",
        ),
    ] = False,
) -> None:
    """Add paths to the repo.

    Code will be added to Git and data will be added to DVC.

    Note: This will enable the 'autostage' feature of DVC, automatically
    adding any .dvc files to Git when adding to DVC.
    """
    import dvc.repo
    from dvc.exceptions import NotDvcRepoError
    from git.exc import GitCommandError, InvalidGitRepositoryError

    def git_add(*paths_to_add: str) -> None:
        """Stage paths, saying why rather than stopping if Git refuses.

        Git refuses for reasons that don't make the rest of what was asked
        for wrong, e.g., a path a .gitignore excludes, and this used to
        shell out and ignore the exit status entirely. Paths are relative
        to the working directory, which is what someone running this from
        a subdirectory means.
        """
        # Resolved here, since GitPython runs Git from the repo's root while
        # these paths are relative to the working directory
        abs_paths = [os.path.abspath(p) for p in paths_to_add]
        try:
            # Outputs stored in Git in or under them are staged as a run
            # stages them, leaving out new files too large for Git
            targets = []
            for path in abs_paths:
                posix = Path(path).resolve().as_posix()
                for out_path in git_out_paths:
                    if posix == out_path or posix.startswith(out_path + "/"):
                        targets.append(posix)
                        break
                    if out_path.startswith(posix.rstrip("/") + "/"):
                        if os.path.exists(out_path):
                            targets.append(out_path)
            too_large = []
            if targets:
                too_large = calkit.dvc.stage_git_outputs(
                    repo, list(dict.fromkeys(targets))
                )
                if too_large:
                    warn(calkit.dvc.get_too_large_text(too_large))
            repo.git.add(
                *abs_paths,
                *[f":(top,literal,exclude){p}" for p in too_large],
            )
        except GitCommandError as e:
            # GitPython labels and quotes what Git wrote; what it wrote is
            # the part worth reading
            reason = (e.stderr or str(e)).strip()
            reason = reason.removeprefix("stderr: ").strip("'")
            warn(f"Failed to add {', '.join(paths_to_add)} to Git: {reason}")

    def dvc_add(path: str) -> None:
        # A project below this one's data goes in its own DVC repo, since
        # this one's isn't pushed or pulled there. A link is added as itself,
        # so only the folder it's in is resolved.
        folder, fname = os.path.split(os.path.abspath(path))
        folder = os.path.realpath(folder)
        full_path = os.path.join(folder, fname)
        is_dir = os.path.isdir(full_path) and not os.path.islink(full_path)
        search_dir = full_path if is_dir else folder
        top_dir = os.path.realpath(str(repo.working_tree_dir))
        own_dir = os.path.realpath(dvc_repo.root_dir)
        owner_dir = own_dir
        if Path(search_dir).is_relative_to(top_dir):
            needs_repo_dir = calkit.dvc.find_project_needing_repo(search_dir)
            if needs_repo_dir is not None:
                warn(
                    f"Not adding {path}, since it's in another project; run "
                    f"'calkit -C {os.path.relpath(needs_repo_dir)} save -a'"
                )
                return
            # Git runs from the top of the repo
            calkit.git.ensure_dvc_pointer_is_not_ignored(
                repo, os.path.relpath(full_path, top_dir)
            )
            try:
                owner_dir = os.path.realpath(
                    dvc.repo.Repo.find_root(search_dir)
                )
            except NotDvcRepoError:
                # DVC says what's wrong
                pass
        # A whole project can't be added to its own DVC repo
        if owner_dir in (own_dir, full_path):
            calkit.dvc.run_dvc_command(["add", path])
            return
        result = calkit.dvc.run_dvc_command(
            ["add", os.path.relpath(full_path, owner_dir)], cwd=owner_dir
        )
        if result != 0:
            return
        # DVC only stages these if that project has it set to
        repo.git.add(
            *[
                p
                for p in [
                    full_path + ".dvc",
                    os.path.join(folder, ".gitignore"),
                ]
                if os.path.isfile(p)
            ]
        )
        pushed_dirs = [
            os.path.realpath(p)
            for p in calkit.dvc.get_isolated_subproject_paths()
        ]
        if owner_dir not in pushed_dirs:
            warn(
                f"{path} is in another project; push its data with "
                f"'calkit -C {os.path.relpath(owner_dir)} push dvc'"
            )

    def auto_ignore(path: str) -> bool:
        """Ignore a path rather than add it, if it's one Calkit ignores
        automatically, returning whether it is.

        Each line is written to the project's ``.gitignore`` once, however
        many paths it covers.
        """
        # As written in the project's .gitignore
        ignore_path = calkit.get_auto_ignore_path(
            os.path.relpath(os.path.join(here, path), project_dir)
        )
        if ignore_path is None:
            return False
        if ignore_path in auto_ignored:
            return True
        gitignore_path = os.path.relpath(
            os.path.join(project_dir, ".gitignore")
        )
        if os.path.isfile(gitignore_path):
            with open(gitignore_path) as f:
                if ignore_path in f.read().splitlines():
                    typer.echo(f"Skipping {path} since it's ignored")
                    return True
        auto_ignored.add(ignore_path)
        if dry_run:
            typer.echo(f"Would ignore {ignore_path}")
        else:
            typer.echo(f"Automatically ignoring {ignore_path}")
            with open(gitignore_path, "a") as f:
                f.write("\n" + ignore_path + "\n")
            # Staged now, since it may already have been visited
            git_add(gitignore_path)
        return True

    def add_dir_files(dir_path: str) -> None:
        """Queue a directory's new and changed files to be added one by
        one, leaving out those Git ignores.
        """
        listed = repo.git.ls_files(
            "-z",
            "--modified",
            "--others",
            "--exclude-standard",
            "--",
            os.path.abspath(dir_path),
        ).split("\0")
        dir_files = calkit.git.get_paths_in_dir(
            repo, [f for f in listed if f], dir_path
        )
        if not dir_files:
            typer.echo(f"No new or changed files in {dir_path}")
        # The loop over paths visits these after the rest
        paths.extend([f for f in dict.fromkeys(dir_files) if f not in paths])

    # A copy, since the queue grows as directories are split, and a caller,
    # e.g., save, keeps what it asked for
    paths = list(paths)
    # Absolute and posix, found once DVC's repo is open
    git_out_paths: list[str] = []
    # Lines this call ignores, so each is written once
    auto_ignored: set[str] = set()
    if dry_run:
        typer.echo("Dry run: No files will be added")
    if auto_commit_message:
        if commit_message is not None:
            raise_error(
                "Commit message should not be provided if using "
                "automatic message"
            )
        if "." in paths:
            raise_error("Cannot auto-generate commit message for '.'")
        if len(paths) > 1:
            raise_error(
                "Cannot auto-generate commit message for more than one path"
            )
    if to is not None and to not in ["git", "dvc", "dvc-zip"]:
        raise_error(f"Invalid option for 'to': {to}")
    try:
        repo = calkit.git.get_repo()
    except InvalidGitRepositoryError:
        if dry_run:
            typer.echo("This is not a Git repository; would offer to init")
            return
        # Prompt user if they want to run git init here
        warn("Current directory is not a Git repo")
        auto_init = typer.confirm(
            "Do you want to initialize the current directory with Git?",
            default=False,
        )
        if auto_init:
            subprocess.check_call(["git", "init"])
        else:
            raise_error("Not currently in a Git repo; run `calkit init` first")
        repo = calkit.git.get_repo()
    needs_repo_dir = None
    try:
        dvc_repo = calkit.dvc.get_dvc_repo()
        needs_repo_dir = calkit.dvc.find_project_needing_repo()
        if needs_repo_dir is not None:
            raise NotDvcRepoError("Found another project's DVC repo")
    except NotDvcRepoError:
        if dry_run:
            dvc_repo = None
            typer.echo(
                "This is not a DVC repository; would initialize DVC here"
            )
        elif (
            needs_repo_dir is None
            and calkit.dvc.dvc_init_needs_subdir()
            and not os.path.isfile("calkit.yaml")
            and not os.path.isfile("dvc.yaml")
        ):
            # Bootstrapping a project from nothing is fine, and is what
            # this does at the root of a new repo. What isn't fine is doing
            # it in some subdirectory of an existing repo, which would put
            # a .dvc directory wherever the user happened to be standing.
            raise_error(
                f"No calkit.yaml or dvc.yaml in {os.getcwd()}, which is a "
                "subdirectory of an existing Git repository, so this is "
                "not a project. Run 'calkit init' first, or change to the "
                "project directory."
            )
        else:
            warn("DVC not initialized yet; initializing")
            dvc_repo = dvc.repo.Repo.init(
                needs_repo_dir or os.curdir,
                subdir=calkit.dvc.dvc_init_needs_subdir(needs_repo_dir),
            )
    if not dry_run:
        calkit.dvc.configure_autostage()
        # A superproject's is left for a save of that. Git runs from the repo
        # root, which may be above the project.
        dvc_dir = os.path.realpath(dvc_repo.root_dir)
        if Path(dvc_dir).is_relative_to(calkit.core.find_project_dir()):
            repo.git.add(os.path.join(dvc_dir, ".dvc", "config"))
    dvc_paths = [] if dvc_repo is None else calkit.dvc.list_paths()
    pipeline_output_storage = calkit.pipeline.get_output_storage_map()
    # An ignore rule left on an output stored in Git, e.g., by an older
    # Calkit, would hide its new files from everything below
    for out in calkit.git.get_ignored_by_rule(
        repo,
        *[
            out
            for out, storage in pipeline_output_storage.items()
            if storage == "git" and os.path.exists(out)
        ],
    ):
        if dry_run:
            typer.echo(f"Would un-ignore {out} since it's stored in Git")
        else:
            typer.echo(f"Un-ignoring {out} since it's stored in Git")
            calkit.git.ensure_path_is_not_ignored(repo, out)
    if dvc_repo is not None:
        try:
            git_out_paths = list(
                calkit.dvc.get_git_output_paths(dvc_repo=dvc_repo)
            )
        except Exception as e:
            warn(f"Couldn't find the pipeline's outputs stored in Git: {e}")
    # Files in them a rule ignores, e.g., a generic '*.log', would be left
    # out of everything below, and so be in neither Git nor DVC, so they're
    # added in spite of it, since the output is declared as stored in Git
    if to in (None, "git") and not existing_only:
        requested_paths = [os.path.abspath(p) for p in paths]
        ignored_files = []
        rules: list[str] = []
        try:
            unstored_outputs = calkit.dvc.get_unstored_output_files(
                dvc_repo=dvc_repo
            )
        except Exception as e:
            warn(
                f"Couldn't check outputs stored in Git for ignored files: {e}"
            )
            unstored_outputs = []
        for unstored in unstored_outputs:
            files = [
                os.path.abspath(f)
                for f in unstored["files"]
                if any(
                    os.path.abspath(f) == p
                    or os.path.abspath(f).startswith(p.rstrip(os.sep) + os.sep)
                    for p in requested_paths
                )
            ]
            if files:
                ignored_files += files
                rules += [r for r in unstored["rules"] if r not in rules]
        too_large = calkit.dvc.force_add_ignored_files(
            repo, ignored_files, dry_run=dry_run
        )
        ignored_files = [f for f in ignored_files if f not in too_large]
        if ignored_files:
            n_files_txt = (
                f"{len(ignored_files)} file"
                f"{'s' if len(ignored_files) > 1 else ''}"
            )
            files_txt = calkit.dvc.get_unstored_files_text(
                [Path(os.path.relpath(f)).as_posix() for f in ignored_files],
                rules,
            )
            if dry_run:
                typer.echo(
                    f"Would force-add {n_files_txt} Git ignores in "
                    f"outputs stored in Git: {files_txt}"
                )
            else:
                warn(
                    f"Force-added {n_files_txt} Git ignores in outputs "
                    "stored in Git, which would otherwise be in neither Git "
                    f"nor DVC: {files_txt}; to leave them out of the output "
                    "instead, add them to its 'ignore' list"
                )
        if too_large:
            warn(
                calkit.dvc.get_too_large_text(
                    [Path(os.path.relpath(f)).as_posix() for f in too_large]
                )
            )
    # Here, which can be in a folder of the repo
    here = os.path.realpath(".")
    project_dir = calkit.core.find_project_dir()
    untracked_git_files = calkit.git.get_paths_in_dir(
        repo, repo.untracked_files, here
    )
    if existing_only:
        # Swap each path for the changed files Git tracks within it, so an
        # untracked file in a directory doesn't come along with it
        existing_paths = []
        for path in paths:
            # Without --to, '.' is handled below without untracked files,
            # but with it, '.' would be passed straight to Git or DVC
            is_dvc_path = Path(path).as_posix().rstrip("/") in dvc_paths
            if (path == "." and to is None) or is_dvc_path:
                existing_paths.append(path)
                continue
            # Git runs from the repo root and lists paths relative to it
            for changed in repo.git.ls_files(
                "--modified", "-z", "--", os.path.abspath(path)
            ).split("\0"):
                if not changed:
                    continue
                changed = os.path.relpath(
                    os.path.join(str(repo.working_tree_dir), changed)
                )
                if changed not in existing_paths:
                    existing_paths.append(changed)
        paths = existing_paths
        if not paths:
            typer.echo("No changes to files already in the repo")
            return
    if auto_commit_message:
        # See if this path is in the repo already
        if paths[0] in dvc_paths or repo.git.ls_files(
            "--", os.path.abspath(paths[0])
        ):
            commit_message = f"Update {paths[0]}"
        else:
            commit_message = f"Add {paths[0]}"
    if to is not None:
        if dry_run:
            for path in paths:
                typer.echo(f"Would add {path} to {to}")
        elif to == "git":
            git_add(*paths)
        elif to == "dvc":
            for path in paths:
                dvc_add(path)
        elif to == "dvc-zip":
            for path in paths:
                typer.echo(f"Adding {path} as a DVC zip")
                calkit.dvc.zip.add(path)
        else:
            raise_error(f"Invalid option for 'to': {to}")
    else:
        if "." in paths:
            paths.remove(".")
            status_dirs = [] if dvc_repo is None else [dvc_repo.root_dir]
            # Subprojects can have DVC repos of their own, and a submodule is
            # saved on its own
            status_dirs += [
                p
                for p in calkit.dvc.get_isolated_subproject_paths()
                if not os.path.exists(os.path.join(p, ".git"))
            ]
            for i, status_dir in enumerate(status_dirs):
                try:
                    status_repo = (
                        dvc_repo
                        if dvc_repo is not None and i == 0
                        else calkit.dvc.get_dvc_repo(status_dir)
                    )
                    dvc_status = status_repo.data_status()
                except Exception as e:
                    if i == 0:
                        raise
                    warn(f"Can't check data in {status_dir}: {e}")
                    continue
                uncommitted = dvc_status["uncommitted"]
                root_dir = os.path.realpath(status_dir)

                # Those in this folder, as named from it, without following
                # any that are links
                def from_here(dvc_paths: list[str]) -> list[str]:
                    full_paths = [
                        os.path.normpath(os.path.join(root_dir, p))
                        for p in dvc_paths
                    ]
                    return [
                        os.path.relpath(p, here).replace(os.sep, "/")
                        for p in full_paths
                        if p.startswith(os.path.join(here, ""))
                    ]

                dvc_not_in_cache = set(
                    from_here(dvc_status.get("not_in_cache", []))
                )
                dvc_uncommitted_all = from_here(
                    uncommitted.get("modified", [])
                    + uncommitted.get("deleted", [])
                )
                missing_from_cache = []
                for dvc_uncommitted in dvc_uncommitted_all:
                    if os.path.exists(dvc_uncommitted):
                        if dry_run:
                            typer.echo(
                                f"Would commit {dvc_uncommitted} to DVC"
                            )
                        else:
                            typer.echo(f"Adding {dvc_uncommitted} to DVC")
                            calkit.dvc.commit_path(
                                status_repo, dvc_uncommitted
                            )
                    elif dvc_uncommitted in dvc_not_in_cache:
                        # The data isn't on this machine at all, so this isn't
                        # a real deletion and there's nothing to commit
                        missing_from_cache.append(dvc_uncommitted)
                    else:
                        if dry_run:
                            typer.echo(
                                f"Would commit deleted {dvc_uncommitted} to DVC"
                            )
                        else:
                            typer.echo(
                                f"Committing deleted {dvc_uncommitted} to DVC"
                            )
                            calkit.dvc.commit_path(
                                status_repo, dvc_uncommitted
                            )
                if missing_from_cache:
                    n_shown = 5
                    paths_txt = ", ".join(missing_from_cache[:n_shown])
                    if len(missing_from_cache) > n_shown:
                        paths_txt += (
                            f", and {len(missing_from_cache) - n_shown} more"
                        )
                    warn(
                        f"Not committing {len(missing_from_cache)} missing "
                        f"DVC-tracked path(s) since their data is not in the "
                        f"cache ({paths_txt}); "
                        "run 'calkit pull' to fetch their data"
                    )
            if not disable_auto_ignore and not existing_only:
                for untracked_file in untracked_git_files:
                    auto_ignore(untracked_file)
            # TODO: Figure out if we should group large folders for dvc
            # Now add untracked files automatically
            if not existing_only:
                paths += calkit.git.get_paths_in_dir(
                    repo, repo.untracked_files, here
                )
            # Now add changed files
            paths += calkit.git.get_paths_in_dir(
                repo, calkit.git.get_changed_files(repo=repo), here
            )
        zip_path_map = calkit.dvc.zip.get_zip_path_map()
        lock_out_paths = calkit.dvc.get_lock_out_paths()
        cached_out_paths: set[str] | None = None
        dvc_scm = None
        for path in paths:
            # Check if this path is already registered as a zip
            posix_path = Path(path).as_posix()
            # A file inside an output stored in Git, e.g., one written to a
            # persistent output directory, goes to Git like the output does
            output_storage = pipeline_output_storage.get(posix_path)
            if output_storage is None and any(
                posix_path.startswith(out + "/")
                for out, storage in pipeline_output_storage.items()
                if storage == "git"
            ):
                output_storage = "git"
            locked_out = next(
                (
                    out
                    for out in lock_out_paths
                    if posix_path == out or posix_path.startswith(out + "/")
                ),
                None,
            )
            if locked_out is not None and cached_out_paths is None:
                cached_out_paths = calkit.dvc.get_cached_out_paths()
            if posix_path in zip_path_map:
                if dry_run:
                    typer.echo(f"Would add {path} via DVC zip")
                else:
                    typer.echo(f"Adding {path} via DVC zip")
                    calkit.dvc.zip.add(path)
                continue
            in_git = bool(repo.git.ls_files("--", os.path.abspath(path)))
            is_dir = os.path.isdir(path)
            # Whether it was named or found in a directory, it's never added
            can_ignore = not (in_git or is_dir or disable_auto_ignore)
            if can_ignore and auto_ignore(path):
                continue
            # A directory headed for Git has its files sized up one by one,
            # so, e.g., a slide deck in it goes to DVC; submodules, links,
            # and directories with outputs stored in Git are added whole
            abs_posix = Path(path).resolve().as_posix().rstrip("/")
            split_dir = (
                is_dir
                and not os.path.islink(path)
                and not os.path.exists(os.path.join(path, ".git"))
                and output_storage is None
                and not any(
                    out == abs_posix
                    or out.startswith(abs_posix + "/")
                    or abs_posix.startswith(out + "/")
                    for out in git_out_paths
                )
            )
            # Detect if this file should be tracked with Git or DVC
            # First see if it's in Git
            if in_git and split_dir:
                add_dir_files(path)
            elif in_git:
                if dry_run:
                    typer.echo(
                        f"Would add {path} to Git (already tracked in repo)"
                    )
                else:
                    typer.echo(
                        f"Adding {path} to Git since it's already in the repo"
                    )
                    git_add(path)
            elif path in dvc_paths:
                if dry_run:
                    typer.echo(
                        f"Would add {path} to DVC (already tracked with DVC)"
                    )
                else:
                    typer.echo(
                        f"Adding {path} to DVC since it's already tracked "
                        "with DVC"
                    )
                    dvc_add(path)
            elif output_storage is not None:
                # Respect storage explicitly set in the pipeline definition
                if output_storage == "git":
                    if dry_run:
                        typer.echo(
                            f"Would add {path} to Git "
                            "(pipeline output storage)"
                        )
                    else:
                        typer.echo(
                            f"Adding {path} to Git per pipeline output storage"
                        )
                        git_add(path)
                elif output_storage == "dvc-zip":
                    if dry_run:
                        typer.echo(
                            f"Would add {path} as a DVC zip "
                            "(pipeline output storage)"
                        )
                    else:
                        typer.echo(
                            f"Adding {path} as a DVC zip per pipeline output "
                            "storage"
                        )
                        calkit.dvc.zip.add(path)
                else:
                    if dry_run:
                        typer.echo(
                            f"Would add dvc.lock to Git "
                            f"({path} is a DVC pipeline output)"
                        )
                    else:
                        typer.echo(
                            f"Adding dvc.lock to Git "
                            f"({path} is a DVC pipeline output)"
                        )
                        git_add("dvc.lock")
            elif locked_out in (cached_out_paths or set()):
                # DVC already caches this, and it's only showing up at all
                # because its ignore entry went missing, e.g., DVC removes
                # every entry a failed repro added, including those for the
                # stages that succeeded. Sized up like a new file, a small
                # one would go to Git alongside DVC's copy. Outputs DVC
                # doesn't cache were never ignored, so they don't count.
                if dry_run:
                    typer.echo(
                        f"Would ignore {path} ({path} is a DVC pipeline output)"
                    )
                else:
                    typer.echo(
                        f"Ignoring {path} since it's a DVC pipeline output"
                    )
                    # Where and how DVC itself would have written the entry
                    if dvc_scm is None:
                        dvc_scm = calkit.dvc.get_dvc_repo().scm
                    gitignore = dvc_scm.ignore(os.path.abspath(locked_out))
                    if gitignore:
                        repo.git.add(gitignore)
                    repo.git.add(os.path.abspath("dvc.lock"))
            elif os.path.splitext(path)[-1] in DVC_EXTENSIONS:
                if dry_run:
                    typer.echo(f"Would add {path} to DVC (per extension)")
                else:
                    typer.echo(f"Adding {path} to DVC per its extension")
                    dvc_add(path)
            elif calkit.dvc.zip.is_zip_candidate(path):
                if dry_run:
                    typer.echo(
                        f"Would add {path} as a DVC zip "
                        "(large directory of small files)"
                    )
                else:
                    typer.echo(
                        f"Adding {path} as a DVC zip "
                        "(large directory of small files)"
                    )
                    calkit.dvc.zip.add(path)
            elif calkit.get_size(path) > get_dvc_size_thresh_bytes(path):
                limit_mb = get_dvc_size_thresh_bytes(path) / 1e6
                if dry_run:
                    typer.echo(f"Would add {path} to DVC (>{limit_mb:g} MB)")
                else:
                    typer.echo(
                        f"Adding {path} to DVC since it's greater than "
                        f"{limit_mb:g} MB"
                    )
                    dvc_add(path)
            elif split_dir:
                add_dir_files(path)
            else:
                if dry_run:
                    typer.echo(f"Would add {path} to Git")
                else:
                    typer.echo(f"Adding {path} to Git")
                    git_add(path)
    if not dry_run:
        if commit_message is not None:
            try:
                commit(message=commit_message)
            except typer.Exit as e:
                # Nothing staged is a normal outcome here, e.g., when what
                # was asked for was already committed
                if e.exit_code != 0:
                    raise
        if push_commit:
            push()
    else:
        if commit_message is not None:
            typer.echo(f"Would commit with message: {commit_message}")
        if push_commit:
            typer.echo("Would push to Git and DVC after committing")


@app.command(name="commit")
def commit(
    paths: Annotated[
        Optional[list[str]],
        typer.Argument(
            help=(
                "Paths to commit. If not provided, will default to "
                "any changed files that have been added previously."
            ),
        ),
    ] = None,
    all_changed: Annotated[
        Optional[bool],
        typer.Option(
            "--all", "-a", help="Automatically stage all changed files."
        ),
    ] = False,
    message: Annotated[
        Optional[str], typer.Option("--message", "-m", help="Commit message.")
    ] = None,
    auto_commit_message: Annotated[
        bool,
        typer.Option(
            "--auto-commit-message",
            "-M",
            help="Automatically generate a commit message.",
        ),
    ] = False,
    push_commit: Annotated[
        bool,
        typer.Option(
            "--push", help="Push to both Git and DVC after committing."
        ),
    ] = False,
    verbose: Annotated[
        bool, typer.Option("--verbose", help="Print verbose output.")
    ] = False,
) -> bool:
    """Commit a change to the repo."""

    from git.exc import GitCommandError

    repo = calkit.git.get_repo()
    # This project's folder, as Git lists paths, from the top of the repo,
    # which can hold other projects
    project_dir = calkit.core.find_project_dir()
    project_path = Path(
        os.path.relpath(
            project_dir, os.path.realpath(str(repo.working_tree_dir))
        )
    ).as_posix()
    project_pathspec = f":(top,literal){project_path}"
    if all_changed:
        if project_path == ".":
            repo.git.add("-u")
        # Git refuses a path it has no files in
        elif repo.git.ls_files("--", project_pathspec):
            repo.git.add("-u", "--", project_pathspec)
    staged_status = calkit.git.get_staged_files_with_status(repo=repo)
    staged_paths = [f["path"] for f in staged_status]
    # Git runs from the repo root, so interpret any requested paths, which
    # were typed relative to the working directory, relative to that
    repo_root = Path(str(repo.working_dir)).resolve()
    requested_paths = [
        Path(os.path.relpath(Path(p).resolve(), repo_root)).as_posix()
        for p in (paths if paths else [])
    ]
    # Git refuses to commit a subset of the paths mid-merge, so in that case
    # we commit everything that's staged, like a merge commit should
    merging = any(
        (Path(str(repo.git_dir)) / head).exists()
        for head in ["MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD"]
    )
    if requested_paths and merging:
        warn("Committing all staged changes since a merge is in progress")
    # All of a project in a folder of the repo, leaving whatever else is
    # staged, e.g., by a run in another project
    whole_project = not paths and project_path != "." and not merging

    def get_all_staged(*pathspecs: str) -> list[str]:
        # Both names of a renamed file
        listed: str = repo.git.diff(
            "--staged", "--name-only", "--no-renames", "-z", "--", *pathspecs
        )
        return [p for p in listed.split("\0") if p]

    if whole_project:
        staged_paths = get_all_staged(project_pathspec)
        if not staged_paths:
            typer.echo("No changes to commit; exiting")
            raise typer.Exit(0)
    restrict = bool(requested_paths) and not merging
    if restrict:
        zip_path_map = calkit.dvc.zip.get_zip_path_map()
        # A pipeline output is recorded in dvc.lock, so that's its own change
        lock_path = posixpath.normpath(
            posixpath.join(project_path, "dvc.lock")
        )
        lock_out_paths: list[str] = []
        if lock_path in staged_paths:
            lock_out_paths = [
                posixpath.normpath(posixpath.join(project_path, p))
                for p in calkit.dvc.get_lock_out_paths(wdir=project_dir)
            ]

        def staged_for(path: str) -> tuple[list[str], list[str]]:
            # A requested path is often not what ends up staged for it, e.g.,
            # a DVC-tracked file stays out of Git entirely and is represented
            # by a .dvc pointer and an ignore rule, so committing the path
            # itself would fail with an unknown pathspec
            candidates = set(calkit.git.get_staged_files(path=path, repo=repo))
            candidates.add(path + ".dvc")
            if path in zip_path_map:
                candidates.add(zip_path_map[path] + ".dvc")
            if any(
                path == out
                or path.startswith(out + "/")
                or out.startswith(path + "/")
                for out in lock_out_paths
            ):
                candidates.add(lock_path)
            # Bookkeeping Calkit writes for whatever is being added rides
            # along, but alone doesn't count as a change to this path
            shared = {
                lock_path,
                posixpath.normpath(
                    posixpath.join(project_path, calkit.dvc.zip.PATH_MAP_PATH)
                ),
            }
            # What .dvcignore excludes decides the hashes in dvc.lock
            for parent in [Path(path)] + list(Path(path).parents):
                shared.add((parent / ".gitignore").as_posix())
                shared.add((parent / ".dvcignore").as_posix())
            return (
                [p for p in staged_paths if p in candidates],
                [p for p in staged_paths if p in shared],
            )

        commit_paths = []
        for requested_path in requested_paths:
            owned, shared = staged_for(requested_path)
            if not owned:
                # Commit the rest, but don't drop this one silently
                warn(f"No changes staged for {requested_path}; skipping")
                continue
            for staged_path in owned + shared:
                if staged_path not in commit_paths:
                    commit_paths.append(staged_path)
        if not commit_paths:
            typer.echo(f"No changes staged for {requested_paths}; exiting")
            raise typer.Exit(0)
    elif not staged_paths:
        typer.echo("No changes to commit; exiting")
        raise typer.Exit(0)
    else:
        commit_paths = staged_paths
    if auto_commit_message and message is None:
        # A renamed file is one change
        message_paths = requested_paths or [
            f["path"] for f in staged_status if f["path"] in staged_paths
        ]
        if verbose:
            typer.echo(f"Generating commit message for: {message_paths}")
        if len(message_paths) != 1:
            raise_error(
                "Automatic commit messages can only be generated when "
                f"changing one file (changed: {message_paths})"
            )
        # Note that a single path can stage multiple files, e.g., a directory,
        # or a DVC pointer and the ignore rule that keeps its target out of
        # Git, and since we touch ignore rules when adding and updating
        # alike, they say nothing about which this is
        statuses = [
            f["status"] for f in staged_status if f["path"] in commit_paths
        ]
        statuses_excl_ignore = [
            f["status"]
            for f in staged_status
            if f["path"] in commit_paths
            and os.path.basename(f["path"]) != ".gitignore"
        ]
        if statuses_excl_ignore:
            statuses = statuses_excl_ignore
        verb = "Add" if all(s == "A" for s in statuses) else "Update"
        message = f"{verb} {message_paths[0]}"
    if message is None:
        typer.echo("No message provided; entering interactive mode")
        typer.echo("Creating a commit including the following paths:")
        for path in commit_paths:
            typer.echo(f"- {path}")
        typer.echo("Please provide a message describing the changes.")
        typer.echo("Example: Add new data to data/raw")
        message = typer.prompt("Message")
    # Figure out if we have any DVC files in this commit, and if not, we can
    # skip pushing to DVC
    any_dvc = any(
        os.path.basename(path) == "dvc.lock" or path.endswith(".dvc")
        for path in commit_paths
    )
    cmd = ["-m", message]
    modified: list[str] = []
    if restrict:
        # A commit restricted to certain paths takes their contents from the
        # working tree rather than the index, so say so if those differ
        modified = [
            path
            for path in calkit.git.get_changed_files(repo=repo)
            if path in commit_paths
        ]
        if modified:
            warn(f"Committing unstaged changes in {modified}")
    # Committing paths takes them from the working tree, which would put back
    # a file taken out of Git but kept on disk, e.g., one an output's
    # 'ignore' now leaves out, so then the commit is made from an index of
    # its own, holding only what's staged for those paths
    kept_removals = [
        f["path"]
        for f in staged_status
        if restrict
        and f["path"] in commit_paths
        and f["status"] == "D"
        and os.path.lexists(repo_root / f["path"])
    ]
    try:
        if kept_removals or whole_project:
            if modified:
                repo.git.add("--", *modified)
            output = calkit.git.commit_staged(repo, commit_paths, message)
        else:
            if restrict:
                cmd += ["--"] + commit_paths
            output = repo.git.commit(cmd)
    except GitCommandError as e:
        raise_error(f"Git commit failed: {(e.stderr or str(e)).strip()}")
    if output:
        typer.echo(output)
    if push_commit:
        if verbose and not any_dvc:
            typer.echo("Not pushing to DVC since no DVC files were committed")
        push(no_dvc=not any_dvc)
    # Callers use this to know whether the data needs to be pushed as well
    return any_dvc


@app.command(name="save|sv")
def save(
    paths: Annotated[
        Optional[list[str]],
        typer.Argument(
            help=(
                "Paths to add and commit. If not provided, will default to "
                "any changed files that have been added previously."
            ),
        ),
    ] = None,
    save_all: Annotated[
        Optional[bool],
        typer.Option(
            "--all",
            "-a",
            help=("Save all, automatically handling staging and ignoring."),
        ),
    ] = False,
    existing_only: Annotated[
        bool,
        typer.Option(
            "--existing",
            "-e",
            help=(
                "Only save files that already exist in the repo, i.e., "
                "don't automatically add new ones."
            ),
        ),
    ] = False,
    message: Annotated[
        Optional[str], typer.Option("--message", "-m", help="Commit message.")
    ] = None,
    auto_commit_message: Annotated[
        bool,
        typer.Option(
            "--auto-message",
            "-M",
            help="Commit with an automatically-generated message.",
        ),
    ] = False,
    to: Annotated[
        str | None,
        typer.Option(
            "--to", "-t", help="System with which to add (git or dvc)."
        ),
    ] = None,
    no_push: Annotated[
        bool,
        typer.Option(
            "--no-push", help="Do not push to Git and DVC after committing."
        ),
    ] = False,
    git_push_args: Annotated[
        list[str],
        typer.Option(
            "--git-push",
            help="Additional Git args to pass when pushing.",
        ),
    ] = [],
    dvc_push_args: Annotated[
        list[str],
        typer.Option(
            "--dvc-push",
            help="Additional DVC args to pass when pushing.",
        ),
    ] = [],
    no_recursive: Annotated[
        bool, typer.Option("--no-recursive", help="Do not push to submodules.")
    ] = False,
    sync_overleaf: Annotated[
        bool,
        typer.Option(
            "--overleaf", "-O", help="Sync with Overleaf after saving."
        ),
    ] = False,
    verbose: Annotated[
        bool, typer.Option("--verbose", "-v", help="Print verbose output.")
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            "--dry",
            help="Show what would be saved without actually saving it.",
        ),
    ] = False,
) -> None:
    """Save paths by committing and pushing.

    This is essentially git/dvc add, commit, and push in one step.
    """
    if not paths and not save_all:
        raise_error("Paths must be provided if not using --all")
    # All of the project is saved from its own folder, which its paths are
    # relative to
    project_dir = calkit.core.find_project_dir()
    if (
        save_all
        and not paths
        and os.path.realpath(".") != project_dir
        and os.path.isfile(os.path.join(project_dir, "calkit.yaml"))
    ):
        with calkit.in_project(project_dir):
            return save(
                save_all=True,
                existing_only=existing_only,
                message=message,
                auto_commit_message=auto_commit_message,
                to=to,
                no_push=no_push,
                git_push_args=git_push_args,
                dvc_push_args=dvc_push_args,
                no_recursive=no_recursive,
                sync_overleaf=sync_overleaf,
                verbose=verbose,
                dry_run=dry_run,
            )
    # Asked before anything else runs: the Git and DVC commands below read
    # from the terminal too, and would take an answer typed ahead
    connected = False
    if not dry_run and not no_push and not _has_somewhere_to_push():
        connected = _offer_to_connect()
        no_push = not connected
    commit_paths = paths
    if not dry_run:
        moved = _offer_dvc_for_large_figures()
        # What moving them changed goes in the same commit, including taking
        # the figures out of Git, which is already staged
        if moved and paths is not None:
            paths = [*paths, *_get_paths_changed_by_move(moved)]
            commit_paths = [*paths, *moved]
    if paths is not None:
        add(paths, to=to, existing_only=existing_only, dry_run=dry_run)
    elif save_all:
        add(paths=["."], to=to, existing_only=existing_only, dry_run=dry_run)
    if dry_run:
        typer.echo("Would commit" + ("" if no_push else " and push"))
        return
    nothing_to_push = False
    try:
        any_dvc = commit(
            paths=commit_paths,
            all_changed=True if paths is None else False,
            message=message,
            auto_commit_message=auto_commit_message,
            verbose=verbose,
        )
    except typer.Exit as e:
        # Connecting commits on its own, which can leave nothing else to
        # commit, but the connection still has to be pushed, as do commits
        # made before, e.g., merging in someone else's, and Overleaf synced
        if e.exit_code != 0:
            raise
        to_push = not no_push and (
            connected or calkit.git.get_n_unpushed_commits() > 0
        )
        if not to_push and not sync_overleaf:
            raise
        nothing_to_push = not to_push
        any_dvc = False
    if not no_push and not nothing_to_push:
        # Connecting gives data committed before this somewhere to go too.
        # Data with nowhere to go is offered storage by the push.
        push_dvc = any_dvc or connected
        if verbose and not push_dvc:
            typer.echo("Not pushing to DVC since no DVC files were staged")
        push(
            no_dvc=not push_dvc,
            git_args=git_push_args,
            dvc_args=dvc_push_args,
            no_recursive=no_recursive,
        )
    if sync_overleaf:
        from calkit.cli.overleaf import sync as overleaf_sync

        overleaf_sync(verbose=verbose, no_push=no_push)


def _get_paths_changed_by_move(moved: list[str]) -> list[str]:
    """What moving ``moved`` to DVC changes besides the figures."""
    gitignores = {
        os.path.join(os.path.dirname(path), ".gitignore") for path in moved
    }
    return [
        path
        for path in [
            "calkit.yaml",
            "dvc.yaml",
            "dvc.lock",
            *sorted(gitignores),
        ]
        if os.path.isfile(path)
    ]


def _offer_dvc_for_large_figures() -> list[str]:
    """Offer to move figures in Git that have grown past the size limit to
    DVC, since Git keeps each version for good, returning those moved.

    Without a terminal to ask at, says how. A figure already that big in the
    last commit was left in Git on purpose, so isn't asked about again.
    """
    import git as gitpython

    from calkit.cli.update import update_path_storage

    try:
        repo = calkit.git.get_repo()
        storage = calkit.pipeline.get_output_storage_map()
    except Exception:
        return []
    repo_root = Path(str(repo.working_dir)).resolve()
    large = {}
    for path, where in storage.items():
        if (
            where != "git"
            or os.path.splitext(path)[-1].lower() not in FIGURE_EXTENSIONS
            or not os.path.isfile(path)
        ):
            continue
        size = os.path.getsize(path)
        if size <= FIGURE_DVC_SIZE_THRESH_BYTES:
            continue
        # Git runs from the repo root, which may be above the project
        in_repo = Path(os.path.relpath(Path(path).resolve(), repo_root))
        try:
            committed = int(
                repo.git.cat_file("-s", f"HEAD:{in_repo.as_posix()}")
            )
        except (gitpython.GitCommandError, ValueError):
            committed = 0
        if committed <= FIGURE_DVC_SIZE_THRESH_BYTES:
            large[path] = size
    moved = []
    for path, size in large.items():
        text = f"{path} is {size / 1e6:.1f} MB"
        if not sys.stdin.isatty():
            warn(
                f"{text}; to keep it out of Git history, run "
                f"'calkit update path-storage {path} --to dvc'"
            )
        elif typer.confirm(f"{text}. Store with DVC?", default=True):
            # One at a time, so one that can't move, e.g., from a stage
            # that's out of date, says why and is saved in Git as it is,
            # without stopping the save. Nothing changes before it fails.
            try:
                update_path_storage([path], to="dvc", no_commit=True)
            except typer.Exit as e:
                if e.exit_code == 0:
                    raise
                warn(f"Leaving {path} in Git, since it couldn't move")
                continue
            moved.append(path)
    return moved


def _warn_on_hub_mismatch() -> None:
    """Warn if the project declares a hub other than the one commands are
    currently targeting.

    The declared hub is respected by default, so this only fires when an
    explicit override (``CALKIT_HUB`` or ``--hub``) points somewhere
    else, e.g., when pushing a copy of a project to staging during
    development.
    """
    from calkit import config

    try:
        declared = calkit.load_calkit_info().get("hub")
    except Exception:
        return
    if not declared or not isinstance(declared, str):
        return
    active = calkit.hub.get_hub_url()
    if config.normalize_hub_url(declared) != active.rstrip("/"):
        warn(
            f"This project declares hub {declared}, but commands are "
            f"currently targeting {active}"
        )


# What ``calkit pull`` can bring in, in the order it does
PULL_TARGETS = ["git", "dvc", "google"]


@app.command(name="pull")
def pull(
    targets: Annotated[
        Optional[list[str]],
        typer.Argument(
            help=(
                "What to pull: 'git', 'dvc', 'google' (whether Google files "
                "the pipeline exports were edited), or 'all'. Defaults to all."
            ),
        ),
    ] = None,
    no_check_auth: Annotated[bool, typer.Option("--no-check-auth")] = False,
    no_dvc: Annotated[
        bool, typer.Option("--no-dvc", help="Do not pull from DVC.")
    ] = False,
    no_git: Annotated[
        bool, typer.Option("--no-git", help="Do not pull from Git.")
    ] = False,
    git_args: Annotated[
        list[str],
        typer.Option("--git-arg", help="Additional Git args."),
    ] = [],
    dvc_args: Annotated[
        list[str],
        typer.Option("--dvc-arg", help="Additional DVC args."),
    ] = [],
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            "-f",
            help="Force pull, potentially overwriting local changes.",
        ),
    ] = False,
    no_recursive: Annotated[
        bool,
        typer.Option(
            "--no-recursive", help="Do not recursively pull from submodules."
        ),
    ] = False,
) -> None:
    """Pull with Git and DVC, and check whether Google files the pipeline
    exports were edited.
    """
    selected = set(PULL_TARGETS)
    if targets:
        selected = set()
        for target in targets:
            if target == "all":
                selected.update(PULL_TARGETS)
            elif target in PULL_TARGETS:
                selected.add(target)
            else:
                raise_error(
                    f"Invalid target to pull: '{target}'; choose from "
                    + ", ".join(PULL_TARGETS + ["all"])
                )
    for target, excluded in [("dvc", no_dvc), ("git", no_git)]:
        if excluded:
            selected.discard(target)
    _warn_on_hub_mismatch()
    if force:
        if "-f" not in git_args and "--force" not in git_args:
            git_args.append("-f")
        if "-f" not in dvc_args and "--force" not in dvc_args:
            dvc_args.append("-f")
    if "git" in selected:
        typer.echo("Git pulling")
        # So Git merges dvc.lock and stage run records stage by stage
        calkit.merge.configure_driver()
        try:
            git_cmd = ["git", "pull"]
            if not no_recursive and "--recurse-submodules" not in git_args:
                git_cmd.append("--recurse-submodules")
            subprocess.check_call(git_cmd + git_args)
        except subprocess.CalledProcessError:
            repo = calkit.git.get_repo()
            if calkit.merge.get_operation(repo) is not None and any(
                calkit.merge.is_merged_file(p)
                for p in calkit.merge.get_unmerged_paths(repo)
            ):
                typer.echo(
                    "Run 'calkit fix merge-conflicts' to resolve the "
                    "conflicts in dvc.lock and stage run records"
                )
            raise_error("Git pull failed")
    import dvc.repo
    from dvc.exceptions import NotDvcRepoError

    try:
        dvc.repo.Repo.find_root()
        # One that shares a repo with this project isn't its own
        has_dvc = calkit.dvc.find_project_needing_repo() is None
    except NotDvcRepoError:
        # E.g., a project that keeps everything in Git
        has_dvc = False
    if targets and "dvc" in targets and not has_dvc:
        typer.echo("This isn't a DVC repo, so there's nothing to DVC pull")
    # Every project is pulled even if another's pull fails, so one bad
    # remote doesn't leave the rest unfetched
    failed = []
    if "dvc" in selected and has_dvc:
        typer.echo("DVC pulling")
        if not no_check_auth:
            # Check that our dvc remotes all have our DVC token set for them
            # Those a superproject has are set up there
            remotes = calkit.dvc.get_remotes(include_implied=False)
            for name, url in remotes.items():
                if calkit.dvc.detect_calkit_remote_type(name, url) == "http":
                    typer.echo(
                        f"Checking authentication for DVC remote: {name}"
                    )
                    calkit.dvc.set_remote_auth(remote_name=name)
        if (
            not no_recursive
            and "--recursive" not in dvc_args
            and "-R" not in dvc_args
        ):
            dvc_args.append("--recursive")
        result = calkit.dvc.run_dvc_command(
            ["pull"] + dvc_args,
            lock_timeout=calkit.dvc.DEFAULT_RUN_LOCK_TIMEOUT,
        )
        # A zip a failed pull didn't bring would be taken for deleted, and
        # its folder removed
        if result != 0:
            failed.append("this project")
        else:
            calkit.dvc.zip.sync_all(direction="to-workspace")
    if "dvc" in selected and not no_recursive:
        # Pull DVC in isolated subprojects (those with their own .dvc folder)
        for sp_path in calkit.dvc.get_isolated_subproject_paths():
            typer.echo(f"DVC pulling subproject: {sp_path}")
            sp_result = calkit.dvc.run_dvc_command(
                ["pull"] + dvc_args,
                cwd=sp_path,
                lock_timeout=calkit.dvc.DEFAULT_RUN_LOCK_TIMEOUT,
            )
            if sp_result != 0:
                failed.append(f"subproject {sp_path}")
            else:
                calkit.dvc.zip.sync_all(direction="to-workspace", wdir=sp_path)
    if failed:
        raise_error("DVC pull failed for " + ", ".join(failed))
    # Said, not done: an import only moves when asked to
    from calkit.provenance import get_imports_with_updates

    try:
        updated = get_imports_with_updates(calkit.load_calkit_info())
    except Exception:
        updated = []
    if updated:
        typer.echo(
            f"{len(updated)} import(s) have a newer version at their "
            f"source: {', '.join(updated)}; run 'calkit sync import "
            "<path>' to bring one in"
        )
    # Google files edited since they were exported
    ck_info = calkit.load_calkit_info()
    if "google" in selected and _has_google_stages(ck_info):
        from calkit.google import record_edit_times

        typer.echo("Checking Google files")
        try:
            edited = record_edit_times(ck_info, connect=True)
        except Exception as e:
            # Only a failure of what was asked for by name fails the pull
            msg = f"Failed to check whether Google files were edited: {e}"
            if targets and "google" in targets:
                raise_error(msg)
            warn(msg)
        else:
            typer.echo(
                "Edited in Google, so out of date: " + ", ".join(edited)
                if edited
                else "No Google files were edited"
            )
    elif targets and "google" in targets:
        typer.echo("The project exports no Google files")


def _has_google_stages(ck_info: dict) -> bool:
    import calkit.google
    from calkit.google import STAGE_KINDS

    for wdir, info in calkit.iter_projects(ck_info=ck_info):
        stages = (info.get("pipeline") or {}).get("stages") or {}
        if any(
            isinstance(s, dict) and s.get("kind") in STAGE_KINDS
            for s in stages.values()
        ):
            return True
        # A document that can't be read is reported by compiling it
        try:
            if calkit.google.get_document_stages(info, wdir=wdir):
                return True
        except ValueError:
            pass
    return False


# What ``calkit push`` can send, in the order it sends them
PUSH_TARGETS = ["dvc", "docker", "git"]


@app.command(name="push")
def push(
    targets: Annotated[
        Optional[list[str]],
        typer.Argument(
            help=(
                "What to push: 'git', 'dvc', 'docker', or 'all'. "
                "Defaults to all."
            ),
        ),
    ] = None,
    no_check_auth: Annotated[
        bool,
        typer.Option(
            "--no-check-auth", help="Do not check DVC remote authentication."
        ),
    ] = False,
    no_dvc: Annotated[
        bool, typer.Option("--no-dvc", help="Do not push to DVC remotes.")
    ] = False,
    no_git: Annotated[
        bool, typer.Option("--no-git", help="Do not push to Git remote.")
    ] = False,
    git_args: Annotated[
        list[str],
        typer.Option("--git-arg", help="Additional Git args."),
    ] = [],
    dvc_args: Annotated[
        list[str],
        typer.Option("--dvc-arg", help="Additional DVC args."),
    ] = [],
    no_docker: Annotated[
        bool,
        typer.Option(
            "--no-docker",
            help="Do not push Docker images to their registries.",
        ),
    ] = False,
    no_recursive: Annotated[
        bool, typer.Option("--no-recursive", help="Do not push to submodules.")
    ] = False,
) -> None:
    """Push to Git, DVC, and any Docker registries."""

    def offer_dvc_remote() -> bool:
        """Offer a hub's storage to data with nowhere to go, e.g., in a
        project cloned from GitHub, which can push its code but not its
        data. True if it has a DVC remote now.
        """
        import calkit.hub
        from calkit.cli.update import update_hub
        from calkit.core import ensure_local_dir, is_tty

        typer.echo(
            "This project has data in DVC but no DVC remote to push it to, "
            "so it would stay on this machine."
        )
        if not is_tty():
            warn("Skipping DVC push; run 'calkit update hub' to connect")
            return False
        answer = typer.prompt(
            f"Store it on {calkit.hub.get_hub_url()}? [Y/n]",
            default="y",
            show_default=False,
        )
        if answer.strip().lower() not in ("", "y", "yes"):
            # Keeping data local is a fine choice, so it's asked about once
            ensure_local_dir()
            Path(calkit.dvc.DECLINED_STORAGE_PATH).touch()
            warn(
                "Skipping DVC push, and not asking again on this machine; "
                "run 'calkit update hub' to store data on a hub, or "
                "'dvc remote add' to use your own storage"
            )
            return False
        # The code goes either way
        try:
            update_hub()
        except typer.Exit:
            warn("Skipping DVC push since connecting failed")
            return False
        return bool(calkit.dvc.get_remotes())

    selected = set(PUSH_TARGETS)
    if targets:
        selected = set()
        for target in targets:
            if target == "all":
                selected.update(PUSH_TARGETS)
            elif target in PUSH_TARGETS:
                selected.add(target)
            else:
                raise_error(
                    f"Invalid target to push: '{target}'; choose from "
                    + ", ".join(PUSH_TARGETS + ["all"])
                )
    # The --no-* options subtract from what was asked for, so they keep
    # working on their own and still mean something alongside a target
    for target, excluded in [
        ("dvc", no_dvc),
        ("git", no_git),
        ("docker", no_docker),
    ]:
        if excluded:
            selected.discard(target)
    _warn_on_hub_mismatch()
    dvc_remotes: dict[str, str] = {}
    if selected & {"git", "dvc"} and not _has_somewhere_to_push():
        if not _offer_to_connect():
            return
    elif "dvc" in selected and not os.path.isfile(
        calkit.dvc.DECLINED_STORAGE_PATH
    ):
        try:
            dvc_remotes = calkit.dvc.get_remotes()
            # Only outputs that exist here have anything to push
            has_data = not dvc_remotes and any(
                os.path.exists(p) for p in calkit.dvc.get_cached_out_paths()
            )
        except Exception:
            # The DVC push says what's wrong
            has_data = False
        if has_data and not offer_dvc_remote():
            selected.discard("dvc")
    # The hub has to exist before its storage can take the data
    if selected & {"git", "dvc"} and not _ensure_on_declared_hub():
        try:
            on_hub_storage = any(
                calkit.dvc.detect_calkit_remote_type(name, url) is not None
                for name, url in calkit.dvc.get_remotes().items()
            )
        except Exception:
            on_hub_storage = False
        if on_hub_storage:
            selected.discard("dvc")
    # A project with no DVC repo of its own has nothing to push, and finds
    # that of another it shares the repo with
    if "dvc" in selected and calkit.dvc.find_project_needing_repo():
        selected.discard("dvc")
    # Reported once everything else is pushed
    failed_subprojects: list[str] = []
    if "dvc" in selected:
        remotes = dvc_remotes or calkit.dvc.get_remotes()
        if not no_check_auth:
            # Check that our dvc remotes all have our DVC token set for them,
            # except those a superproject has, which are set up there
            configured = calkit.dvc.get_remotes(include_implied=False)
            for name, url in configured.items():
                if calkit.dvc.detect_calkit_remote_type(name, url) == "http":
                    typer.echo(
                        f"Checking authentication for DVC remote: {name}"
                    )
                    calkit.dvc.set_remote_auth(remote_name=name)
        if remotes:
            typer.echo("Pushing to DVC remote")
            result = calkit.dvc.run_dvc_command(
                ["push"] + dvc_args,
                lock_timeout=calkit.dvc.DEFAULT_RUN_LOCK_TIMEOUT,
            )
            if result != 0:
                raise_error("DVC push failed")
        else:
            warn("No DVC remotes configured; skipping DVC push")
        # Args naming targets or a remote mean this project's
        named_args = [
            a
            for i, a in enumerate(dvc_args)
            if a.startswith(("-r", "--remote"))
            or not (
                a.startswith("-")
                or (i > 0 and dvc_args[i - 1] in ("-j", "--jobs"))
            )
        ]
        if not no_recursive and not named_args:
            # Subprojects with their own DVC repos have their own data
            for sp_path in calkit.dvc.get_isolated_subproject_paths():
                try:
                    # Nothing here to push, e.g., someone else's submodule
                    if not any(
                        os.path.exists(os.path.join(sp_path, p))
                        for p in calkit.dvc.get_cached_out_paths(wdir=sp_path)
                    ):
                        continue
                    if not calkit.dvc.get_remotes(wdir=sp_path):
                        warn(
                            f"No DVC remotes for subproject {sp_path}; "
                            "skipping DVC push"
                        )
                        continue
                    configured = calkit.dvc.get_remotes(
                        wdir=sp_path, include_implied=False
                    )
                    for name, url in configured.items():
                        remote_type = calkit.dvc.detect_calkit_remote_type(
                            name, url
                        )
                        if remote_type == "http" and not no_check_auth:
                            calkit.dvc.set_remote_auth(
                                remote_name=name, wdir=sp_path
                            )
                    typer.echo(f"DVC pushing subproject: {sp_path}")
                    result = calkit.dvc.run_dvc_command(
                        ["push"] + dvc_args,
                        cwd=sp_path,
                        lock_timeout=calkit.dvc.DEFAULT_RUN_LOCK_TIMEOUT,
                    )
                    if result == 0:
                        continue
                    warn(f"DVC push failed in subproject: {sp_path}")
                except Exception as e:
                    # E.g., its pipeline can't be read, and Git's push
                    # shouldn't wait on that
                    warn(f"DVC push failed in subproject: {sp_path}: {e}")
                # A submodule is a repo of its own, perhaps someone else's
                if not os.path.exists(os.path.join(sp_path, ".git")):
                    failed_subprojects.append(sp_path)
    if "docker" in selected:
        from calkit.environments import docker as env_docker

        # Everything that can be settled locally is settled before the
        # network: a project with no image to publish must not reach a
        # registry at all, since that means a round-trip, and credentials
        # asked for or replaced, on behalf of a push that was never on
        images = env_docker.get_pushable_images()
        asked_for_docker = "docker" in (targets or [])
        pushable = {}
        for env_name, info in images.items():
            identity = calkit.docker.inspect_image_for_lock(
                info["image"], platform=info["env"].get("platform")
            )
            if identity is None:
                # Not an error: an environment whose image was never built
                # here is one this machine has nothing to publish for
                if asked_for_docker:
                    warn(
                        "No local image for Docker environment "
                        f"'{env_name}' to push; run pipeline"
                    )
                continue
            pushable[env_name] = dict(info, identity=identity)
        if not images and asked_for_docker:
            typer.echo(
                "No Docker environments are set up to be pushed; set "
                "'registry' on one built from a Dockerfile to publish it"
            )
        failed = []
        for env_name, info in pushable.items():
            remote_ref = info["remote_ref"]
            # Ask the registry rather than trusting the image's own
            # digests: tagging an image for a registry gives it one whether
            # or not anything was ever pushed there
            if calkit.docker.registry_has_image(remote_ref, info["identity"]):
                typer.echo(
                    f"Image for '{env_name}' is already in the registry"
                )
                continue
            typer.echo(f"Pushing image for '{env_name}' to {remote_ref}")
            if not calkit.docker.tag_image(info["image"], remote_ref):
                warn(f"Failed to tag image as {remote_ref}")
                failed.append(env_name)
                continue
            success, push_output = calkit.docker.push_image_with_login(
                remote_ref, interactive=sys.stdin.isatty()
            )
            if not success:
                # Leaving the tag would fake a registry digest on the image
                calkit.docker.untag_image(remote_ref)
                hint = calkit.docker.registry_login_hint(
                    remote_ref, push_output
                )
                warn(
                    f"Failed to push image to {remote_ref}\n"
                    + textwrap.indent(push_output.strip()[-500:], "    ")
                    + (f"\n{hint}" if hint else "")
                )
                failed.append(env_name)
        # A commit whose lock names an image nobody can pull sends everyone
        # who checks it out to rebuild that image, so it stays here
        if failed:
            msg = "Failed to push the image for " + ", ".join(
                f"'{name}'" for name in failed
            )
            if "git" in selected:
                msg += (
                    "; not pushing to Git, since its lock file names an "
                    "image the registry doesn't have; fix the push, or skip "
                    "it with --no-docker"
                )
            raise_error(msg)
    if "git" in selected:
        typer.echo("Pushing to Git remote")
        git_cmd = ["git", "push"]
        if not no_recursive and "--recurse-submodules" not in git_args:
            git_cmd.append("--recurse-submodules=on-demand")
        # A plain `git push` leaves tags behind, so annotated tags end
        # up only on the machine that made them
        if not {
            "--follow-tags",
            "--no-follow-tags",
            "--tags",
        }.intersection(git_args):
            git_cmd.append("--follow-tags")
        git_cmd += calkit.git.get_set_upstream_args(
            calkit.git.get_repo(), git_args
        )
        # Its advice to pull is what happens next, if pushing is refused
        git_cmd[1:1] = ["-c", "advice.pushUpdateRejected=false"]
        process = subprocess.run(git_cmd + git_args)
        # Someone else's pushed first, e.g., from another machine or the
        # hub, so theirs is merged in and this push tried again, as told by
        # the remote having commits this machine doesn't, rather than by
        # Git's message, which may not be in English
        if process.returncode != 0 and not git_args and merge_remote_changes():
            process = subprocess.run(git_cmd)
        if process.returncode != 0:
            raise_error("Git push failed")
    _tell_hub_we_pushed(sorted(selected), git_args)
    if failed_subprojects:
        raise_error(
            "DVC push failed in subprojects: " + ", ".join(failed_subprojects)
        )


def merge_remote_changes(commit_first: bool = False) -> bool:
    """Merge in what the branch's remote has that this machine doesn't.

    A stage that ran on both sides is left to rerun. A conflict in a file
    someone wrote stops here, saying how to finish. With ``commit_first``,
    changes on this machine are saved first, since Git won't merge over
    them. True if anything was merged.
    """
    repo = calkit.git.get_repo()
    if repo.head.is_detached:
        return False
    upstream = repo.active_branch.tracking_branch()
    if upstream is None:
        return False
    fetched = subprocess.run(
        ["git", "fetch", "--quiet", upstream.remote_name],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    if fetched.returncode != 0:
        warn(f"Couldn't check for changes on {upstream.remote_name}")
        return False
    if repo.git.rev_list("--count", f"HEAD..{upstream.name}") == "0":
        return False
    url = repo.remote(upstream.remote_name).url
    where = "GitHub" if "github.com" in url else upstream.remote_name
    if commit_first and repo.is_dirty(untracked_files=True):
        try:
            save(
                save_all=True,
                message=f"Save work before merging changes from {where}",
                no_push=True,
            )
        except typer.Exit as e:
            # Nothing Git would stage, e.g., edits in a submodule
            if e.exit_code != 0:
                raise
    typer.echo(f"Merging changes from {where}")
    merge(branch=upstream.name, prefer="rerun")
    return True


def _offer_to_connect() -> bool:
    """Offer to connect a project that has nowhere to push to a hub.

    Pushing it would fail on a Git remote that isn't there, which says
    nothing about what to do next. What it needs is a hub, so offer one
    rather than reporting the symptom. True if it can be pushed now.
    """
    from calkit.cli.update import update_hub
    from calkit.core import is_tty

    # Not remembered when declined: running 'calkit push' is asking to push
    skipping = (
        "Skipping push; run 'calkit update hub' to connect, "
        "or add a Git or DVC remote of your own"
    )
    typer.echo(
        "This project isn't connected to a hub, so there's nowhere to "
        "push its code and data."
    )
    if not is_tty():
        warn(skipping)
        return False
    answer = typer.prompt(
        "Connect it now? [Y/n]", default="y", show_default=False
    )
    if answer.strip().lower() not in ("", "y", "yes"):
        warn(skipping)
        return False
    update_hub()
    return True


def _ensure_on_declared_hub() -> bool:
    """Put a project that names a hub in ``calkit.yaml`` on it, if missing.

    Naming the hub is the consent, so a project that was never there is
    created without asking. One that stores data on the hub but is gone
    was likely deleted on purpose, so recreating it is asked first. False
    if the project should be on its hub but isn't, so the hub's storage
    can't be pushed to.
    """
    import calkit.hub
    from calkit.cli.update import (
        find_hub_project,
        get_repo_url_and_path,
        hub_project_is_here,
        update_hub,
    )
    from calkit.core import is_tty

    def say_yes(question: str) -> bool:
        answer = typer.prompt(question, default="y", show_default=False)
        return answer.strip().lower() in ("", "y", "yes")

    def names_project(url: str) -> bool:
        # A remote for this project's storage, not one whose name only
        # starts the same, e.g., 'o/paper' for 'o/paper-figs'
        url = url.rstrip("/")
        return (
            url.endswith(f"/{project}")
            or f"/{project}/" in url
            or url == f"ck://{project}"
        )

    try:
        ck_info = calkit.load_calkit_info()
        declared = ck_info.get("hub")
        project = calkit.hub.get_project_name()
    except Exception:
        return True
    if not declared or not isinstance(declared, str):
        return True
    try:
        git_repo_url, project_path = get_repo_url_and_path(ck_info)
    except ValueError:
        git_repo_url, project_path = None, None
    # A subproject goes on the hub when its superproject is pushed, unless
    # it was made a project of its own there
    if "~" in project:
        on_hub = find_hub_project(git_repo_url, project_path)
        if on_hub is None or "~" in str(on_hub.get("name", "~")):
            return True
        project = f"{on_hub['owner_account_name']}/{on_hub['name']}"
    hub_url = calkit.hub.get_hub_url()
    # Logged out is asked about once, then the lookup is tried again
    for attempt in range(2):
        try:
            info = calkit.hub.get(
                f"/projects/{project}", allow_login=False, max_retries=0
            )
        except Exception as e:
            status_code = getattr(
                getattr(e, "response", None), "status_code", 0
            )
            if status_code == 404:
                break
            # No token raises ValueError; a rejected one, 401 or 403
            if not isinstance(e, ValueError) and status_code not in (
                401,
                403,
            ):
                warn(f"Failed to reach {hub_url}: {e}")
                return False
            not_logged_in = f"Not logged in to {hub_url}"
            if (
                attempt
                or not is_tty()
                or not calkit.hub.is_interactive_login_allowed()
            ):
                warn(f"{not_logged_in}; run 'calkit hub login'")
                return False
            typer.echo(not_logged_in)
            if not say_yes("Log in now? [Y/n]"):
                warn(f"{not_logged_in}; run 'calkit hub login'")
                return False
            try:
                calkit.hub.run_device_flow()
            except Exception as e:
                warn(f"Failed to log in to {hub_url}: {e}")
                return False
            continue
        # Found, but the same name on another repo or folder is another
        # project, e.g., the one this was forked from, and pushing as this
        # one would mix them up, so the push stops
        if git_repo_url is not None and not hub_project_is_here(
            info, git_repo_url, project_path
        ):
            raise_error(
                f"'{project}' on {hub_url} is another project; give this "
                "one a different 'name' in calkit.yaml"
            )
        return True
    # Data on this project's storage on the hub means it was there before
    try:
        was_there = any(
            calkit.dvc.detect_calkit_remote_type(name, url) is not None
            and names_project(url)
            for name, url in calkit.dvc.get_remotes(
                include_implied=False
            ).items()
        )
    except Exception:
        was_there = False
    if was_there:
        typer.echo(f"{project} isn't on {hub_url}; it may have been deleted")
        not_recreating = (
            "Not recreating it; run 'calkit update hub' to recreate it, or "
            "remove 'hub' from calkit.yaml to disconnect"
        )
        if not is_tty() or not say_yes("Recreate it? [Y/n]"):
            warn(not_recreating)
            return False
    # Failing to, e.g., since another project has its name, stops the push
    update_hub(hub=declared)
    return True


def _has_somewhere_to_push() -> bool:
    """Whether a push has anywhere at all to go.

    Any remote counts, not only a hub's. Plenty of projects push to a Git
    remote they set up themselves and keep their data elsewhere, and a
    push for them works exactly as it always did.
    """
    try:
        if calkit.git.get_repo().remotes:
            return True
    except Exception:
        pass
    try:
        return bool(calkit.dvc.get_remotes())
    except Exception:
        return False


def _is_connected_to_a_hub() -> bool:
    """Whether this project belongs to a hub at all.

    Plenty of projects don't: Calkit works on its own, and being logged in
    somewhere says something about the person, not about the project in
    front of them. A project is connected if it names a hub in
    ``calkit.yaml`` or stores its data on a Calkit DVC remote.
    """
    try:
        if calkit.load_calkit_info().get("hub"):
            return True
    except Exception:
        pass
    try:
        return any(
            calkit.dvc.detect_calkit_remote_type(name, url) is not None
            for name, url in calkit.dvc.get_remotes().items()
        )
    except Exception:
        return False


def _tell_hub_we_pushed(targets: list[str], git_args: list[str]) -> None:
    """Let the hub know this project has moved, so it can get ready.

    Everything the hub shows for a project is worked out from its latest
    commit, and that work takes long enough to be worth doing before someone
    opens the page rather than while they wait. The hub hears about pushes
    through GitHub anyway; this arrives sooner, and covers projects it can't
    be told about that way.

    Reported for any push, not only a Git one. Sending data to a DVC remote
    changes what the hub can show -- which figures resolve, which stages
    look up to date -- without moving a commit, and the hub can only know
    that from ``targets``.

    Entirely best-effort: a push has already succeeded by the time this runs,
    so nothing here is worth failing it or slowing it down for.
    """
    if not _is_connected_to_a_hub():
        return
    try:
        project = calkit.hub.get_project_name()
    except Exception:
        return
    # What was pushed and where. The hub reads the repo itself to find the
    # current state, so this is for the record rather than for it to act on,
    # and anything we can't work out is simply left out.
    body: dict[str, object] = {"targets": targets}
    try:
        repo = calkit.git.get_repo()
        body["git_rev"] = repo.head.commit.hexsha
        body["branch"] = repo.active_branch.name
        # The remote git actually pushed to: whatever was named on the
        # command line, else the branch's own upstream, else origin.
        named = [a for a in git_args if not a.startswith("-")]
        upstream = repo.active_branch.tracking_branch()
        if named:
            body["remote"] = named[0]
        elif upstream is not None:
            body["remote"] = upstream.remote_name
        else:
            body["remote"] = "origin"
    except Exception:
        body.setdefault("remote", "origin")
    try:
        calkit.hub.post(
            f"/projects/{project}/events/push",
            json=body,
            # The push has already succeeded, so this is worth doing but not
            # worth waiting on: no backoff, and no stopping to ask someone
            # who isn't logged in to log in.
            max_retries=0,
            allow_login=False,
            timeout=5,
        )
    except Exception:
        # Not connected to a hub, not logged in, offline, or a hub that
        # doesn't know this project: none of them are the user's problem
        # right now.
        pass


@app.command(name="ignore")
def ignore(
    path: Annotated[str, typer.Argument(help="Path to ignore.")],
    no_commit: Annotated[
        bool,
        typer.Option(
            "--no-commit", help="Do not commit changes to .gitignore."
        ),
    ] = False,
) -> None:
    """Ignore a file, i.e., keep it out of version control."""
    repo = calkit.git.get_repo()
    # Ensure path makes it into .gitignore as a POSIX path
    path = Path(path).as_posix()
    if repo.ignored(path):
        typer.echo(f"{path} is already ignored")
        return
    typer.echo(f"Adding '{path}' to .gitignore")
    txt = "\n" + path + "\n"
    with open(".gitignore", "a") as f:
        f.write(txt)
    if not no_commit:
        repo = calkit.git.get_repo()
        repo.git.reset()
        repo.git.add(".gitignore")
        if calkit.git.get_staged_files():
            repo.git.commit(["-m", f"Ignore {path}"])


# Stage output is teed into the run log and can look exactly like a DVC log
# record (the "%(asctime)s - %(levelname)s - %(message)s" format is a common
# one in user scripts), so it's bracketed by these and skipped when parsing.
STAGE_OUTPUT_START = "--- calkit stage output ---"
STAGE_OUTPUT_END = "--- end calkit stage output ---"
MPL_FONTS_DOCS_URL = (
    "https://docs.calkit.org/environments/"
    "#using-tex-from-python-eg-for-matplotlib"
)
# The machine properties recorded for each stage run
STAGE_RUN_SYSTEM_PROPERTIES = (
    "machine_id",
    "os",
    "os_version",
    "machine",
    "processor",
    "cpu_count",
    "memory_gb",
)


def _inject_markdown_stage_output(log_content: str) -> list[str]:
    """Write each stage's output into its Markdown file's output blocks.

    This is post-processing rather than a stage output: two stages in one
    file would both claim the Markdown, and DVC forbids two stages
    producing the same path. Output blocks are never read back when
    extracting scripts, so writing one can't make its stage stale.

    Returns the names of the DVC stages whose cached output changed. Each
    of those depends on its cache, which was hashed before the stage ran,
    so the caller has to record the new hash or the stage reads as stale.
    """
    import calkit.markdown

    stdout_by_stage = _stage_stdout_from_log_content(log_content)
    if not stdout_by_stage:
        return []
    ck_info = calkit.load_calkit_info()
    md_stages = calkit.markdown.get_markdown_stages(ck_info)
    if not md_stages:
        return []
    sep = calkit.markdown.STAGE_NAME_SEPARATOR
    # Group by Markdown stage so each file is read and written once
    by_stage: dict[str, dict[str, str]] = {}
    for dvc_stage_name, output in stdout_by_stage.items():
        if sep not in dvc_stage_name:
            continue
        md_stage_name, block_name = dvc_stage_name.rsplit(sep, 1)
        if md_stage_name not in md_stages:
            continue
        by_stage.setdefault(md_stage_name, {})[block_name] = output
    changed_stages = []
    for md_stage_name, outputs in by_stage.items():
        md_path = md_stages[md_stage_name]
        if not os.path.isfile(md_path):
            continue
        with open(md_path, encoding="utf-8") as f:
            text = f.read()
        new_text, changed = calkit.markdown.set_output_blocks(text, outputs)
        if changed:
            with open(md_path, "w", encoding="utf-8", newline="\n") as f:
                f.write(new_text)
        # Keep each block's cache in step with the block itself. Read back
        # from the written text rather than from what was injected, so the
        # cache can only ever hold exactly what the file says.
        cached = calkit.markdown.extract_outputs(
            calkit.markdown.parse_markdown(new_text, path=md_path),
            md_path,
        )
        before = {}
        for block_name in cached:
            cache_path = calkit.markdown.get_output_cache_path(
                md_path, block_name
            )
            if os.path.isfile(cache_path):
                with open(cache_path, encoding="utf-8") as f:
                    before[block_name] = f.read()
        cache_paths = calkit.markdown.write_output_caches(cached, md_path)
        for block_name, cache_path in cache_paths.items():
            with open(cache_path, encoding="utf-8") as f:
                if f.read() != before.get(block_name):
                    changed_stages.append(md_stage_name + sep + block_name)
    return changed_stages


def _inject_markdown_values() -> tuple[list[str], list[str]]:
    """Bring each Markdown file's includes into line with the files they
    name, then its value markers into line with its results, and its frozen
    figures with their copies.

    Done after every run rather than only for stages that ran: the
    results files are tracked outputs, so whatever they hold is what the
    prose should say. Returns the paths of the files that changed and an
    error message for each that couldn't be parsed, which doesn't stop
    the rest from being written.
    """
    import calkit.markdown
    import calkit.syncs

    ck_info = calkit.load_calkit_info()
    results = calkit.markdown.results_by_name(ck_info)
    changed_paths = []
    error_messages = []
    for md_path in sorted(
        set(calkit.markdown.get_markdown_stages(ck_info).values())
    ):
        if not os.path.isfile(md_path):
            continue
        with open(md_path, encoding="utf-8") as f:
            text = f.read()
        try:
            new_text = calkit.markdown.fill(text, md_path, results=results)
            if new_text != text:
                calkit.markdown.write_filled(new_text, md_path)
                changed_paths.append(md_path)
            calkit.syncs.update_frozen_figures(new_text, md_path)
        except (
            calkit.markdown.MarkdownParseError,
            calkit.syncs.SyncError,
        ) as e:
            error_messages.append(str(e))
    return changed_paths, error_messages


def _stage_stdout_from_log_content(log_content: str) -> dict[str, str]:
    """Collect each stage's captured standard output from a run log.

    The run log already brackets stage output with the markers above, so
    this reads what a stage printed without capturing it a second time.
    Stages that ran but printed nothing map to an empty string, which is
    what lets a stale output block be emptied rather than left wrong.
    """
    res: dict[str, list[str]] = {}
    current_stage_name: str | None = None
    in_stage_output = False
    for line in log_content.splitlines():
        if line == STAGE_OUTPUT_START:
            in_stage_output = True
            continue
        if line.endswith(STAGE_OUTPUT_END):
            # The marker shares its line with output that lacked a final
            # newline, so keep whatever came before it
            remainder = line.removesuffix(STAGE_OUTPUT_END)
            if remainder and current_stage_name is not None:
                res.setdefault(current_stage_name, []).append(remainder)
            in_stage_output = False
            continue
        if in_stage_output:
            if current_stage_name is not None:
                res.setdefault(current_stage_name, []).append(line)
            continue
        ls = line.split(" -", maxsplit=2)
        if len(ls) < 3:
            continue
        message = ls[2].strip()
        if message.startswith("Running stage "):
            current_stage_name = (
                message.removeprefix("Running stage ").rstrip(":").strip("'")
            )
            # Recorded now so a stage that printed nothing is still known
            # to have run
            res.setdefault(current_stage_name, [])
    return {name: "\n".join(lines) for name, lines in res.items()}


def _get_matplotlib_font_warnings_by_stage(
    log_content: str,
) -> dict[str, list[str]]:
    """Return Matplotlib's messages about fonts each stage couldn't find,
    one per font family, from a run log.

    Matplotlib has no strict mode: it draws with another font and only logs
    a warning, which reaches the stage's stderr unless the script
    configures logging otherwise.
    """
    import re

    pattern = re.compile(
        r"findfont: (((?:Font|Generic) family) (.+?) not found.*)"
    )
    res: dict[str, list[str]] = {}
    stdout_by_stage = _stage_stdout_from_log_content(log_content)
    for stage_name, output in stdout_by_stage.items():
        # By family, since Matplotlib can report one as 'X' and as ['X']
        messages: dict[tuple[str, str], str] = {}
        for message, kind, family in pattern.findall(output):
            # Without the final period, since they're joined into a sentence
            messages.setdefault(
                (kind, family.strip("[]")), message.strip().rstrip(".")
            )
        if messages:
            res[stage_name] = list(messages.values())
    return res


def _stage_run_info_from_log_content(
    log_content: str, run_finished: bool = False
) -> dict:
    """Parse per-stage timing and status out of a run log.

    ``run_finished`` closes out the last stage, which has no later log record
    to end it. It's left open while a run is in progress, since that's how
    ``calkit status`` sees which stage is running.
    """

    def add_stage_info(
        stage_name: str, key: str, value: str | datetime
    ) -> None:
        if isinstance(value, datetime):
            # Convert datetime to ISO format for consistency
            value = value.isoformat()
        if stage_name not in res:
            res[stage_name] = {}
        res[stage_name][key] = value

    res: dict[str, dict[str, str]] = {}
    errored_timestamp = None
    lines = log_content.splitlines()
    current_stage_name = None
    current_stage_status = None
    in_stage_output = False
    last_timestamp = None
    for line in lines:
        if line == STAGE_OUTPUT_START:
            in_stage_output = True
            continue
        # Ends the line it's on, which it shares with any stage output that
        # lacked a final newline
        if line.endswith(STAGE_OUTPUT_END):
            in_stage_output = False
            continue
        if in_stage_output:
            continue
        # Log lines should be able to be split into timestamp, type, message
        ls = line.split(" -", maxsplit=2)
        if len(ls) < 2:
            continue
        timestamp_str, log_type, message = (
            ls[0].strip(),
            ls[1].strip(),
            ls[2].strip() if len(ls) > 2 else "",
        )
        try:
            timestamp = datetime.fromisoformat(timestamp_str)
        except ValueError:
            # If the timestamp is not in ISO format, skip this line
            continue
        last_timestamp = timestamp
        # If we hit an error, the logs should print a traceback and end
        if log_type == "ERROR":
            errored_timestamp = timestamp
            break
        if message.startswith("Running stage "):
            if (
                current_stage_name is not None
                and current_stage_status == "running"
            ):
                # If we were already running a stage, add its end time
                add_stage_info(current_stage_name, "end_time", timestamp)
                add_stage_info(current_stage_name, "status", "completed")
            # This is a stage run. The line is ``Running stage '<name>':``;
            # strip only the trailing ``:`` delimiter and surrounding quotes
            # so colons inside the name (e.g. ``sub1/dvc.yaml:stage-a`` for an
            # inline subproject target) are preserved.
            current_stage_name = (
                message.removeprefix("Running stage ").rstrip(":").strip("'")
            )
            current_stage_status = "running"
            add_stage_info(current_stage_name, "start_time", timestamp)
        elif message.startswith("Stage ") and "skipping" in message:
            gated = "can't run on this machine" in message
            if (
                current_stage_name is not None
                and current_stage_status == "running"
            ):
                # If we were already running a stage, add its end time
                add_stage_info(current_stage_name, "end_time", timestamp)
                add_stage_info(current_stage_name, "status", "completed")
            current_stage_name = message.removeprefix("Stage '").split("'")[0]
            current_stage_status = "gated" if gated else "skipped"
            # A run can pass over the pipeline again, e.g., with inputs
            # detected, which doesn't undo what it did before
            if res.get(current_stage_name, {}).get("status") in (
                "completed",
                "failed",
            ):
                continue
            add_stage_info(current_stage_name, "start_time", timestamp)
            add_stage_info(current_stage_name, "end_time", timestamp)
            add_stage_info(current_stage_name, "status", current_stage_status)
    if (
        run_finished
        and errored_timestamp is None
        and current_stage_status == "running"
        and last_timestamp is not None
        and current_stage_name is not None
    ):
        # The last stage has no later record to end it, so use the run's
        # final record (DVC updates the lock file right after the stage)
        add_stage_info(current_stage_name, "end_time", last_timestamp)
        add_stage_info(current_stage_name, "status", "completed")
    if errored_timestamp is not None:
        # Figure out which stage failed
        for line in lines[-1::-1]:
            if line.startswith(
                "dvc.exceptions.ReproductionError: failed to reproduce "
            ):
                stage_name = (
                    line.strip()
                    .removeprefix(
                        "dvc.exceptions.ReproductionError: failed to reproduce "
                    )
                    .replace("'", "")
                )
                # One that failed without its command running, e.g., for a
                # missing input, did after the one before it finished
                if (
                    current_stage_name not in (None, stage_name)
                    and current_stage_status == "running"
                ):
                    add_stage_info(
                        str(current_stage_name), "end_time", errored_timestamp
                    )
                    add_stage_info(
                        str(current_stage_name), "status", "completed"
                    )
                add_stage_info(stage_name, "end_time", errored_timestamp)
                add_stage_info(stage_name, "status", "failed")
                break
    return res


# How many times a run compiles and runs the pipeline again when its stages
# change it, e.g., by detecting inputs
MAX_RUN_PASSES = 3


def _run_dvc_repro(argv: list[str]) -> int | None:
    """Run ``dvc repro`` via the DVC CLI, tolerating teardown failures.

    Returns DVC's exit code, or ``None`` if the command ran but DVC's
    post-command teardown failed to import a module. After ``do_run`` finishes,
    ``dvc.cli.main`` reports anonymous analytics and cleans up cached repos,
    importing ``dvc.daemon`` and ``dvc.repo.open_repo`` only at that point. In
    some broken or mixed installs those submodules can't be imported, so the
    teardown raises a ``ModuleNotFoundError`` that escapes DVC entirely and
    crashes the run with a confusing traceback once the pipeline has already
    finished (see issue #1018). That doesn't affect the pipeline result, so
    swallow it and signal ``None`` so the caller derives success/failure from
    the run log instead of a lost exit code.

    Only those two modules are tolerated, and deliberately so. ``dvc.cli.main``
    runs the command inside a broad ``except Exception`` that turns any failure
    into an exit code, so nothing from the command itself reaches here; but it
    also imports ``dvc._debug``/``dvc.config``/``dvc.logger`` *before* that
    block, and a broken install can fail there too. Swallowing those would leave
    an empty run log and report a pipeline that never ran as successful, so
    anything but a teardown module must propagate and fail loudly.
    """
    from dvc.cli import main as dvc_cli_main

    # A pull here sends the remotes' auth, so gate it as run_dvc_command does
    calkit.dvc.clear_off_hub_auth()
    calkit.dvc.ensure_writable_site_cache()
    try:
        return int(dvc_cli_main(argv))
    except ModuleNotFoundError as e:
        if e.name not in ("dvc.daemon", "dvc.repo.open_repo"):
            raise
        warn(f"DVC post-run teardown failed and was ignored ({e})")
        return None


def _prune_run_logs(
    logs_dir: str,
    keep: int = 10,
    protect: str | None = None,
    suffix: str = ".log",
) -> None:
    """Keep only the most recent ``keep`` files in ``logs_dir``.

    Files are named by their start timestamp, so sorting by name orders
    them by time; the oldest beyond ``keep`` are removed so the directory
    doesn't grow without bound. ``protect`` (the active run's filename) is
    never deleted, guarding against clock skew or odd names that could
    otherwise sort the live file into the prune set.
    """
    if not os.path.isdir(logs_dir):
        return
    logs = sorted(f for f in os.listdir(logs_dir) if f.endswith(suffix))
    for fname in logs[:-keep]:
        if fname == protect:
            continue
        try:
            os.remove(os.path.join(logs_dir, fname))
        except OSError:
            pass


def _get_latest_run_log_content(wdir: str = ".") -> str | None:
    """Return the contents of the most recent run log, or ``None``."""
    latest = _get_latest_run_log_path(wdir)
    if latest is None:
        return None
    # Only the end of a large one, which is read while a run goes, e.g., by
    # a hub link at every check-in
    try:
        with open(latest, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 10_000_000))
            return f.read().decode("utf-8", errors="replace")
    except OSError:
        return None


def _get_latest_run_log_path(wdir: str = ".") -> str | None:
    """Return the path of the most recent run log, or ``None``.

    Looks in the private ``.calkit/local/logs`` directory (always written)
    and the tracked ``.calkit/logs`` directory, choosing the latest ``.log``
    file across both by name (logs are named by start timestamp).
    """
    candidates = []
    root = os.path.realpath(wdir)
    for d in [
        os.path.join(wdir, ".calkit", "local", "logs"),
        os.path.join(wdir, ".calkit", "logs"),
    ]:
        if os.path.isdir(d):
            candidates += [
                os.path.join(d, f) for f in os.listdir(d) if f.endswith(".log")
            ]
    # A repo can commit a link named like a log to any file, e.g., an SSH
    # key, which a hub link would send the hub
    candidates = [
        c
        for c in candidates
        if not os.path.islink(c)
        and os.path.realpath(c).startswith(root + os.sep)
    ]
    if not candidates:
        return None
    return max(candidates, key=os.path.basename)


def _format_run_elapsed(start_iso: str) -> str:
    """Format the time elapsed since ``start_iso`` (a UTC ISO timestamp)."""
    try:
        start = datetime.fromisoformat(start_iso)
    except ValueError:
        return "?"
    total = int((calkit.utcnow(remove_tz=True) - start).total_seconds())
    total = max(total, 0)
    hours, rem = divmod(total, 3600)
    minutes, seconds = divmod(rem, 60)
    if hours:
        return f"{hours}h{minutes}m{seconds}s"
    if minutes:
        return f"{minutes}m{seconds}s"
    return f"{seconds}s"


def _stage_target_from_cmd(cmd: str) -> str | None:
    """Extract a DVC stage target from a ``dvc repro`` command string.

    Concurrent scheduler items (an ``iterate_over`` sweep) run as separate
    ``dvc repro --single-item <stage>`` processes whose stage name is the
    trailing positional argument recorded in the DVC lock. This lets the
    sweep items be named even before the main run log exists. Returns
    ``None`` for commands without an explicit target (e.g. a full-pipeline
    ``dvc repro`` or the parent ``calkit run``).
    """
    tokens = cmd.split()
    if "repro" not in tokens:
        return None
    after = tokens[tokens.index("repro") + 1 :]
    targets = [t for t in after if not t.startswith("-")]
    return targets[-1] if targets else None


def _get_iteration_item_counts(ck_info: dict) -> dict[str, int]:
    """How many items each iterated stage has, by stage name."""
    from calkit.pipeline import get_iteration_items

    counts = {}
    stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    for name, stage in stages.items():
        if not isinstance(stage, dict) or not stage.get("iterate_over"):
            continue
        try:
            items = get_iteration_items(stage, ck_info.get("parameters"))
        except Exception:
            # A count is only a nicety, so a stage it can't be worked out
            # for is shown without one
            continue
        if items:
            counts[name] = len(items)
    return counts


def _get_running_pipeline_status(
    wdir: str = ".", ck_info: dict | None = None
) -> dict | None:
    """Return live pipeline run progress, or ``None`` if no run is running.

    A run is in progress when a live process holds DVC's rwlock. The most
    recent run log is then parsed to report which stages have finished and
    which is currently running. Concurrently-run scheduler items execute in
    their own processes before the run log exists, so their stage names are
    also recovered from the lock's command strings. Each iterated stage's
    item count is included, so its progress can be shown as a fraction.
    """
    processes = calkit.dvc.get_running_pipeline_processes(wdir)
    if not processes:
        return None
    if ck_info is None:
        try:
            ck_info = calkit.load_calkit_info(wdir=wdir, read_only=True)
        except Exception:
            ck_info = {}
    item_counts = _get_iteration_item_counts(ck_info)
    # Stage targets in the lock commands identify concurrently-run scheduler
    # items (an iterate_over sweep). These run in their own processes during a
    # prepass, before the current run's log exists, so the latest log on disk
    # is from a previous run; report only the lock's items in that case to
    # avoid mixing in stale stages.
    concurrent_stages: list[str] = []
    for proc in processes:
        target = _stage_target_from_cmd(proc.get("cmd", ""))
        if target is not None:
            target = calkit.pipeline.get_shown_stage_name(target)
        if target is not None and target not in concurrent_stages:
            concurrent_stages.append(target)
    if concurrent_stages:
        return {
            "running": True,
            "processes": processes,
            "stages": {},
            "running_stages": concurrent_stages,
            "item_counts": item_counts,
        }
    content = _get_latest_run_log_content(wdir)
    stages = (
        _stage_run_info_from_log_content(content)
        if content is not None
        else {}
    )
    # As they're shown, e.g., an item's own stage as the item, and the one
    # detecting a stage's inputs as the stage, until the stage runs
    stages = {
        calkit.pipeline.get_shown_stage_name(name): info
        for name, info in stages.items()
    }
    running_stages = [
        name for name, info in stages.items() if "status" not in info
    ]
    return {
        "running": True,
        "processes": processes,
        "stages": stages,
        "running_stages": running_stages,
        "item_counts": item_counts,
    }


def _print_running_pipeline_status(running_status: dict) -> None:
    """Print a human-readable summary of an in-progress pipeline run.

    An iterated stage is shown once, with how many of its items have
    finished, rather than item by item, which for a big sweep would bury
    the rest of the pipeline.
    """

    def group_stage_items(names: list[str]) -> dict[str, list[str]]:
        """Stage names grouped by the stage they're an item of, in order."""
        groups: dict[str, list[str]] = {}
        for name in names:
            groups.setdefault(
                calkit.pipeline.get_calkit_stage_name(name), []
            ).append(name)
        return groups

    def is_item(name: str) -> bool:
        return "@" in calkit.pipeline.get_shown_stage_name(name)

    def get_progress(stage: str, items: list[str]) -> str | None:
        """How many of an iterated stage's items have finished."""
        if not any(is_item(item) for item in items):
            return None
        done = len([n for n in finished_groups.get(stage, []) if is_item(n)])
        total = item_counts.get(stage)
        return f"{done}/{total}" if total else f"{done} done"

    processes = running_status["processes"]
    pids = ", ".join(str(p["pid"]) for p in processes)
    typer.echo(f"Run in progress (PID {pids})")
    stages = running_status["stages"]
    item_counts = running_status.get("item_counts") or {}
    finished = [
        name
        for name, info in stages.items()
        if info.get("status") in ("completed", "skipped")
    ]
    running_stages = running_status["running_stages"]
    finished_groups = group_stage_items(finished)
    running_groups = group_stage_items(running_stages)
    # A stage with items still running is shown as running
    completed = []
    for stage, items in finished_groups.items():
        if stage in running_groups:
            continue
        fraction = get_progress(stage, items)
        completed.append(
            stage if fraction is None else f"{stage} ({fraction})"
        )
    if completed:
        typer.echo(f"        completed: {', '.join(completed)}")
    if running_stages:
        for stage, items in running_groups.items():
            details = []
            fraction = get_progress(stage, items)
            if fraction is not None:
                details.append(fraction)
            if len(items) > 1:
                details.append(f"{len(items)} running")
            starts = [
                stages[item]["start_time"]
                for item in items
                if stages.get(item, {}).get("start_time")
            ]
            if starts:
                details.append(_format_run_elapsed(max(starts)))
            text = typer.style(stage, fg="green")
            if details:
                text += f" ({', '.join(details)})"
            typer.echo(f"        running:   {text}")
    elif not finished:
        typer.echo("        starting up...")


def _store_git_outputs(repo: git.Repo, stage_names: set[str]) -> None:
    """Make sure Git has the outputs these stages store in it, staging them
    when autostaging, and warning about any files it's kept from having.
    """
    # Whether to stage a subproject's is this project's setting
    autostage = calkit.dvc.autostage_enabled()
    root = Path(repo.working_dir).resolve()
    dvc_repo = calkit.dvc.get_dvc_repo()
    try:
        git_out_paths = [
            Path(p).relative_to(root).as_posix()
            for p, n in calkit.dvc.get_git_output_paths(
                dvc_repo=dvc_repo
            ).items()
            if n in stage_names and os.path.exists(p)
        ]
        # An iterated stage's outputs, e.g., can be ignored as a
        # whole, since compiling only un-ignores literal paths
        # Chunked to stay under command line length limits
        ignored_out_paths = [
            p
            for i in range(0, len(git_out_paths), 100)
            for p in calkit.git.get_ignored_by_rule(
                repo, *git_out_paths[i : i + 100]
            )
        ]
        for path in ignored_out_paths:
            calkit.git.ensure_path_is_not_ignored(repo, path)
        too_large = []
        if autostage:
            too_large = calkit.dvc.stage_git_outputs(repo, git_out_paths)
        unstored = calkit.dvc.get_unstored_output_files(
            dvc_repo=dvc_repo, stages=stage_names
        )
        # Left out of the outputs, e.g., by their 'ignore', but
        # still in Git, which doesn't match what DVC hashed
        excluded = calkit.dvc.get_unstored_output_files(
            dvc_repo=dvc_repo, stages=stage_names, tracked=True
        )
    finally:
        dvc_repo.close()
    files = [f for u in unstored for f in u["files"]]
    rules = list(dict.fromkeys(r for u in unstored for r in u["rules"]))
    if files and autostage:
        too_large += calkit.dvc.force_add_ignored_files(repo, files)
        files = [f for f in files if f not in too_large]
    n_files_txt = f"{len(files)} file{'s' if len(files) > 1 else ''}"
    files_txt = calkit.dvc.get_unstored_files_text(files, rules)
    if files and autostage:
        warn(
            f"Force-added {n_files_txt} Git ignores in outputs "
            "stored in Git, which would otherwise be in neither "
            f"Git nor DVC: {files_txt}; to leave them out of the "
            "output instead, add them to its 'ignore' list"
        )
    elif files:
        warn(
            f"{n_files_txt} Git ignores in outputs stored in Git "
            f"will be in neither Git nor DVC: {files_txt}; run "
            "'calkit fix storage' to add them, or add them to the "
            "output's 'ignore' list"
        )
    if too_large:
        warn(calkit.dvc.get_too_large_text(too_large))
    excluded_files = [f for u in excluded for f in u["files"]]
    if excluded_files:
        n_files_txt = (
            f"{len(excluded_files)} file"
            f"{'s' if len(excluded_files) > 1 else ''}"
        )
        files_txt = calkit.dvc.get_unstored_files_text(excluded_files, [])
        if autostage:
            calkit.dvc.untrack_files(repo, excluded_files)
            warn(
                f"Removed {n_files_txt} from Git that outputs stored "
                f"in it leave out: {files_txt}"
            )
        else:
            warn(
                f"Git still tracks {n_files_txt} that outputs stored "
                f"in it leave out: {files_txt}; run 'calkit fix "
                "storage' to remove them from Git"
            )


def _concurrent_scheduler_prepass(
    ck_info: dict,
    targets: list[str],
    keep_going: bool,
    quiet: bool,
    skip_stages: dict[str, str] | None = None,
) -> None:
    """Submit iterated scheduler-stage jobs concurrently before ``dvc repro``.

    DVC's ``repro`` runs matrix items serially, so each scheduler item would
    otherwise submit-and-wait one at a time. Here we build each eligible
    stage's upstreams (serially, to avoid an rwlock race), then fan its items
    out as concurrent ``dvc repro --single-item`` processes---all at once,
    leaving it to the cluster's scheduler to queue them. The trailing
    ``dvc repro`` then sees the items as up-to-date and records them,
    preserving granular per-item caching so a failed sweep resumes only the
    failed items. Not used under --force (the caller runs those serially).
    ``skip_stages`` are stages or items to leave alone, with the reasons.
    """
    import calkit.pipeline

    skip_stages = skip_stages or {}
    eligible = calkit.pipeline.get_concurrent_scheduler_stages(ck_info)
    eligible = [name for name in eligible if name not in skip_stages]
    if targets:
        eligible = [name for name in eligible if name in targets]
    if not eligible:
        return
    for stage_name in eligible:
        item_targets, upstream_targets = (
            calkit.pipeline.get_matrix_item_targets(stage_name)
        )
        item_targets = [t for t in item_targets if t not in skip_stages]
        if not item_targets:
            continue
        # Each item holds a local polling process for the job's lifetime, so
        # cap the fan-out to avoid exhausting local resources; a sweep larger
        # than this should be split into multiple runs.
        max_jobs = 100
        if len(item_targets) > max_jobs:
            raise_error(
                f"Stage '{stage_name}' would submit {len(item_targets)} jobs "
                f"at once, exceeding the limit of {max_jobs}. Each concurrent "
                "submission holds a local process, so reduce the sweep size "
                "or split it across multiple runs."
            )
        # Build shared upstreams first; if two items raced to build the same
        # stale dependency, one would fail with an rwlock "busy" error. Those
        # skipped are only known to this process, so it's done here.
        if upstream_targets:
            with (
                calkit.dvc.dvc_lock_timeout(
                    calkit.dvc.DEFAULT_RUN_LOCK_TIMEOUT
                ),
                calkit.dvc.skip_stages(skip_stages),
            ):
                returncode = _run_dvc_repro(["repro"] + upstream_targets)
            if returncode:
                raise_error(
                    f"Failed to build dependencies for stage '{stage_name}'"
                )
        # One still lacking an input is left for the main run to deal with
        item_targets = calkit.pipeline.get_targets_with_inputs(item_targets)
        if not item_targets:
            continue
        if not quiet:
            calkit.echo(
                f"🧵 Submitting {len(item_targets)} '{stage_name}' jobs"
            )
        results = calkit.pipeline.reproduce_targets_concurrently(
            item_targets, max_workers=len(item_targets)
        )
        failed = [t for t, rc in results.items() if rc != 0]
        if failed:
            msg = (
                f"{len(failed)} of {len(item_targets)} '{stage_name}' jobs "
                f"failed: {', '.join(failed)}"
            )
            if keep_going:
                warn(msg)
            else:
                raise_error(
                    msg + ". Successful jobs are cached; rerun to resume."
                )


def _get_subproject_targets_for_run(
    subproject_path: str,
    targets: list[str] | None,
    include_dvc_yaml_targets: bool = False,
) -> tuple[bool, list[str] | None]:
    """Return whether and which subproject stages a run target selects."""
    if not targets:
        return True, None
    sp = Path(subproject_path).as_posix()
    target_prefixes = {sp, Path(sp).name}
    if include_dvc_yaml_targets:
        target_prefixes.add(f"{sp}/dvc.yaml")
    selected_stages = []
    for target in targets:
        target_prefix, separator, stage_name = target.partition(":")
        if target_prefix not in target_prefixes:
            continue
        if not separator or not stage_name:
            return True, None
        selected_stages.append(stage_name)
    return bool(selected_stages), selected_stages or None


def _cleans_up_after_run(func: Any) -> Any:
    """Undo a run's process-wide state however it ends."""
    import functools

    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        import calkit.workspace

        try:
            return func(*args, **kwargs)
        finally:
            os.environ.pop("CALKIT_PIPELINE_RUNNING", None)
            cache_dir = os.environ.pop(
                calkit.workspace.REMOTE_INFO_CACHE_ENV_VAR, None
            )
            if cache_dir:
                shutil.rmtree(cache_dir, ignore_errors=True)

    return wrapper


def _warn_rewritten_line_endings() -> None:
    """Warn if this checkout has CRLF where Git has LF in files the pipeline
    hashes, e.g., on Windows, which then disagree with ``dvc.lock``.

    Only the rewrite itself is reported here, since it's what makes stages
    rerun, and it can only happen where Git converts line endings. Files
    whose line endings could be rewritten elsewhere are for
    `calkit check repro`, rather than a warning on every run.
    """

    try:
        rewritten = [f for f in calkit.check_pipeline_eol() if f.rewritten]
    except Exception:
        return
    if not rewritten:
        return
    paths = [f.path for f in rewritten]
    n = len(paths)
    message = (
        f"{n} {'file' if n == 1 else 'files'} the pipeline hashes "
        f"{'has' if n == 1 else 'have'} CRLF line endings here but LF in "
        f"Git ({calkit.summarize_paths(paths)}), so stages that use them look "
        "out of date compared with other machines, and rerunning them "
        "changes dvc.lock for everyone. "
    )
    if all(f.pinned for f in rewritten):
        # .gitattributes pins them already, so only this checkout is behind
        message += (
            "They were checked out before .gitattributes pinned them, or "
            "something here wrote them with CRLF, e.g., an editor or a "
            "script writing text on Windows; `calkit fix line-endings` "
            "rewrites them."
        )
    else:
        message += f"To fix it, {calkit.EOL_FIX}."
    warn(message)


@app.command(name="run")
@_cleans_up_after_run
def run(
    targets: Annotated[
        list[str] | None,
        typer.Argument(
            help="Stages to run.",
            autocompletion=complete_stage_names,
        ),
    ] = None,
    quiet: Annotated[
        bool, typer.Option("-q", "--quiet", help="Be quiet.")
    ] = False,
    verbose: Annotated[
        bool, typer.Option("-v", "--verbose", help="Print verbose output.")
    ] = False,
    force: Annotated[
        bool,
        typer.Option(
            "-f",
            "--force",
            help="Run even if stages or inputs have not changed.",
        ),
    ] = False,
    interactive: Annotated[
        bool,
        typer.Option(
            "-i",
            "--interactive",
            help="Ask for confirmation before running each stage.",
        ),
    ] = False,
    single_item: Annotated[
        bool,
        typer.Option(
            "-s",
            "--single-item",
            help="Run only a single stage without any dependents.",
        ),
    ] = False,
    pipeline: Annotated[
        Optional[str], typer.Option("-p", "--pipeline")
    ] = None,
    all_pipelines: Annotated[
        bool,
        typer.Option(
            "-P", "--all-pipelines", help="Run all pipelines in the repo."
        ),
    ] = False,
    recursive: Annotated[
        bool,
        typer.Option(
            "-R", "--recursive", help="Run pipelines in subdirectories."
        ),
    ] = False,
    downstream: Annotated[
        Optional[list[str]],
        typer.Option(
            "--downstream",
            help="Start from the specified stage and run all downstream.",
            autocompletion=complete_stage_names,
        ),
    ] = None,
    force_downstream: Annotated[
        bool,
        typer.Option(
            "--force-downstream",
            help=(
                "Force downstream stages to run even if "
                "they are still up-to-date."
            ),
        ),
    ] = False,
    pull: Annotated[
        bool,
        typer.Option("--pull", help="Try automatically pulling missing data."),
    ] = False,
    allow_missing: Annotated[
        bool,
        typer.Option("--allow-missing", help="Skip stages with missing data."),
    ] = False,
    dry: Annotated[
        bool,
        typer.Option(
            "--dry",
            "--dry-run",
            help="Only print commands that would execute.",
        ),
    ] = False,
    keep_going: Annotated[
        bool,
        typer.Option(
            "--keep-going",
            "-k",
            help=(
                "Continue executing, skipping stages with failed "
                "inputs from other stages."
            ),
        ),
    ] = False,
    ignore_errors: Annotated[
        bool,
        typer.Option("--ignore-errors", help="Ignore errors from stages."),
    ] = False,
    glob: Annotated[
        bool,
        typer.Option("--glob", help="Match stages with glob-style patterns."),
    ] = False,
    no_commit: Annotated[
        bool, typer.Option("--no-commit", help="Do not save to the run cache.")
    ] = False,
    no_run_cache: Annotated[
        bool, typer.Option("--no-run-cache", help="Ignore the run cache.")
    ] = False,
    save_logs: Annotated[
        bool,
        typer.Option(
            "--log", "-l", help="Log the run and system information."
        ),
    ] = False,
    save_after_run: Annotated[
        bool,
        typer.Option("--save", "-S", help="Save the project after running."),
    ] = False,
    save_message: Annotated[
        str | None,
        typer.Option(
            "--save-message", "-m", help="Commit message for saving."
        ),
    ] = None,
    target_inputs: Annotated[
        list[str],
        typer.Option(
            "--input",
            "--dep",
            help="Run stages that depend on given input dependency path.",
        ),
    ] = [],
    target_outputs: Annotated[
        list[str],
        typer.Option(
            "--output",
            "--out",
            help="Run stages that produce the given output path.",
        ),
    ] = [],
    sync_overleaf: Annotated[
        bool,
        typer.Option(
            "--overleaf",
            "-O",
            help="Sync with Overleaf before and after running.",
        ),
    ] = False,
    no_push: Annotated[
        bool,
        typer.Option(
            "--no-push", help="Do not push to Git and DVC after saving."
        ),
    ] = False,
    mock_scheduler: Annotated[
        bool,
        typer.Option(
            "--mock-scheduler",
            "-K",
            help=(
                "Run job-scheduler (SLURM/PBS) stages locally instead of "
                "submitting them to a real scheduler."
            ),
        ),
    ] = False,
    strict: Annotated[
        bool,
        typer.Option(
            "--strict",
            help=(
                "Fail if an out-of-date stage can't run on this machine "
                "rather than skipping it, e.g., in CI for a project whose "
                "stages should all run there."
            ),
        ),
    ] = False,
    skip: Annotated[
        list[str],
        typer.Option(
            "--skip",
            help=(
                "Skip stage, keeping its outputs, e.g., a scheduled one in CI "
                "for pull requests."
            ),
            shell_complete=complete_stage_names,
        ),
    ] = [],
) -> dict:
    """Check requirements and run the pipeline."""
    import contextlib
    from collections.abc import Callable, Iterator

    import dvc.log
    import dvc.repo
    import dvc.repo.reproduce
    import dvc.stage.run
    import dvc.ui
    from git.exc import InvalidGitRepositoryError

    import calkit.docker
    import calkit.dvc.zip
    import calkit.environments
    import calkit.markdown
    import calkit.pipeline
    from calkit.cli.overleaf import sync as overleaf_sync
    from calkit.core import is_tty

    def step(text: str, emoji: str = "") -> None:
        """Say what's being done to get ready, on the spinner if there is
        one, or else a line of its own."""
        if spinner:
            spinner.update(text)
        elif not quiet:
            calkit.echo(f"{emoji} {text}" if emoji else text)

    @contextlib.contextmanager
    def paused() -> Iterator[None]:
        """Step the spinner aside for something that prints or asks."""
        if spinner:
            spinner.stop()
        try:
            yield
        finally:
            if spinner:
                spinner.start()

    # What finds the stages waiting on others, the stages it looks through,
    # and the names of those to look at, or None for all
    find_waiting: Callable[..., Any] = calkit.pipeline.get_waiting_finder({})
    gate_stages: dict[str, dict] = {}
    gate_scope: set[str] | None = set()

    def update_gated_stages() -> None:
        """Work out which stages are skipped, i.e., those that can't run
        themselves, and those that need what one of them hasn't made."""
        waiting, waiting_errors, blocked = find_waiting(
            own_gated,
            own_errors,
            stage_names=gate_scope,
            offered=unmet_requirements,
        )
        blocked_by.clear()
        blocked_by.update(blocked)
        gate_errors.clear()
        gate_errors.update(own_errors | waiting_errors)
        gated_stages.clear()
        gated_stages.update(own_gated | waiting | gate_errors)

    def would_wait(name: str, met: set[str]) -> bool:
        """Whether all of a stage would still need something that a skipped
        stage hasn't made if these stages' requirements were met."""
        if not blocked_by.get(name):
            return False
        waiting, waiting_errors, _ = find_waiting(
            {n: r for n, r in own_gated.items() if n not in met},
            {n: r for n, r in own_errors.items() if n not in met},
            stage_names=gate_scope,
        )
        waiting |= waiting_errors
        items = calkit.pipeline.get_iteration_items(
            gate_stages.get(name) or {}, params=ck_info.get("parameters")
        )
        return name in waiting or (
            bool(items) and all(f"{name}@{item}" in waiting for item in items)
        )

    def gate(stage_names: set[str] | None) -> None:
        """Skip the stages that can't run here, of these or all of them."""
        nonlocal find_waiting, gate_scope, gate_stages
        expanded = calkit.markdown.expand_ck_info(ck_info).ck_info
        # A frozen stage named with --force runs, so whether it can is
        # checked like any other's
        stages = expanded.get("pipeline", {}).get("stages", {})
        thawing = {
            n
            for n in {t.split("@")[0] for t in targets or []}
            if force
            and isinstance(stages.get(n), dict)
            and stages[n].get("frozen")
        }
        if thawing:
            expanded = expanded | {
                "pipeline": expanded["pipeline"]
                | {
                    "stages": stages
                    | {n: stages[n] | {"frozen": False} for n in thawing}
                }
            }
        try:
            # What's missing is said once it's known whether anything that
            # would run needs it, rather than through the spinner
            with (
                calkit.progress.discard_output()
                if spinner
                else (contextlib.nullcontext())
            ):
                gated, errors = calkit.pipeline.get_gated_stages(
                    expanded,
                    stage_names=stage_names,
                    system_info=system_info,
                    interactive=False if spinner else None,
                    manual=can_ask,
                    requirements_by_stage=unmet_requirements,
                    checked=gate_checked,
                    machines_by_stage=remote_machines,
                    unreachable=unreachable_stages,
                    waiting=False,
                )
            # A machine that couldn't be reached may only need asking about,
            # e.g., for its host
            if errors and spinner and can_ask:
                with paused():
                    retried, errors = calkit.pipeline.get_gated_stages(
                        expanded,
                        stage_names=set(errors),
                        system_info=system_info,
                        interactive=True,
                        checked=gate_checked,
                        waiting=False,
                    )
                gated |= retried
            # Those skipped as requested needn't be able to run, nor be
            # offered what they need to
            for found in (gated, errors, unmet_requirements):
                for name in list(found):
                    if name.split("@")[0] in skip:
                        del found[name]
            own_gated.update(gated)
            own_errors.update(errors)
            if stage_names is None:
                gate_scope = None
            elif gate_scope is not None:
                gate_scope = gate_scope | stage_names
            gate_stages = expanded.get("pipeline", {}).get("stages", {})
            find_waiting = calkit.pipeline.get_waiting_finder(expanded)
            known_errors = set(gate_errors)
            update_gated_stages()
        except Exception as e:
            raise_error(f"Failed to check stage requirements: {e}")
        # One that lacks an app may be offered it, and is reported at the
        # end if it's still skipped
        for stage_name, reason in gate_errors.items():
            if (
                stage_name not in unmet_requirements
                and stage_name not in known_errors
            ):
                warn(f"Stage '{stage_name}' can't run: {reason}")

    def check_envs(
        info: dict,
        targets: list[str] | None,
        skip_stages: list[str] | None = None,
        sp: str = ".",
    ) -> None:
        """Check a project's environments, warning about any that fail.

        Raises ``DockerNotReadyError`` if Docker is needed but not ready.
        """

        def progress(text: str) -> None:
            step(text if sp == "." else f"{text} in subproject '{sp}'")

        def check(interactive: bool) -> dict:
            return calkit.environments.check_all_in_pipeline(
                ck_info=info,
                targets=targets,
                force=force,
                skip_stages=skip_stages,
                # What the tools print would garble the spinner
                quiet=bool(spinner),
                progress=progress if spinner else None,
                interactive=interactive,
                # Stages picked by --input or --output aren't known until
                # the pipeline is compiled, so they may not need Docker
                docker_required=not (target_inputs or target_outputs),
            )

        try:
            results = check(interactive=not spinner and can_ask)
        except calkit.docker.DockerNotReadyError:
            if not spinner or not can_ask:
                raise
            # Docker can be started, if whoever's running this says so
            with paused():
                calkit.docker.ensure_ready(interactive=True)
            results = check(interactive=False)
        except ValueError as e:
            # E.g., an environment with a 'with' that can't be composed
            raise_error(str(e))
        for env_name, result in results.items():
            qualified = calkit.qualify_with_project(sp, env_name)
            if verbose:
                typer.echo(f"{qualified}: {result}")
            if result.get("success", False):
                failed_envs.pop(qualified, None)
                continue
            # The project's own skip the stages that use them
            if sp == ".":
                failed_envs[env_name] = result.get("output") or ""
                continue
            message = f"Failed to check environment '{qualified}'"
            if spinner:
                # Its tools' output wasn't shown
                message += (
                    f"; run 'calkit -C {sp} check env -n {env_name}' "
                    "for details"
                )
            warn(message)

    def prepare_projects(
        upstream_by_project: dict[str, set[str] | None] | None,
    ) -> None:
        """Check environments and clean notebooks, in this project and its
        subprojects, for the stages upstream of the run's targets, or for
        all of them if that's not known."""
        # Check the pipeline's environments (with caching)
        # If any failed, warn the user that we might have problems running
        step("Checking environments", "📦")
        try:
            if upstream_by_project is None:
                check_envs(
                    ck_info, targets=targets, skip_stages=list(gated_stages)
                )
            elif upstream_by_project.get("."):
                check_envs(
                    ck_info,
                    targets=sorted(upstream_by_project["."] or []),
                    skip_stages=list(gated_stages),
                )
        except calkit.docker.DockerNotReadyError as e:
            os.environ.pop("CALKIT_PIPELINE_RUNNING", None)
            raise_error(str(e))
        # Clean all notebooks in the pipeline
        try:
            step("Cleaning notebooks", "📓")
            calkit.notebooks.clean_all_in_pipeline(ck_info=ck_info)
        except Exception as e:
            raise_error(
                f"Failed to clean notebooks: {e.__class__.__name__}: {e}"
            )
        # Check environments and clean notebooks for each subproject, nested
        # ones included
        subprojects = ck_info.get("subprojects", [])
        if subprojects:
            prev_cwd = os.getcwd()
            for sp_wdir, _ in calkit.iter_projects(ck_info=ck_info):
                if sp_wdir == ".":
                    continue
                sp = Path(sp_wdir).as_posix()
                if single_item:
                    sp_selected, sp_targets = _get_subproject_targets_for_run(
                        subproject_path=sp,
                        targets=targets,
                        include_dvc_yaml_targets=not os.path.isdir(
                            os.path.join(sp, ".dvc")
                        ),
                    )
                    if not sp_selected:
                        continue
                elif upstream_by_project is not None:
                    # One in a subproject wholly upstream is too
                    parts = sp.split("/")
                    if any(
                        upstream_by_project.get(d, set()) is None
                        for d in (
                            "/".join(parts[:i])
                            for i in range(1, len(parts) + 1)
                        )
                    ):
                        sp_targets = None
                    elif upstream_by_project.get(sp):
                        sp_targets = sorted(upstream_by_project[sp] or [])
                    else:
                        continue
                else:
                    sp_targets = None
                os.chdir(sp)
                try:
                    sp_ck_info = calkit.load_calkit_info()
                    step(f"Checking environments for subproject: {sp}", "📦")
                    check_envs(sp_ck_info, targets=sp_targets, sp=sp)
                    step(f"Cleaning notebooks for subproject: {sp}", "📓")
                    calkit.notebooks.clean_all_in_pipeline(ck_info=sp_ck_info)
                except calkit.docker.DockerNotReadyError as e:
                    os.chdir(prev_cwd)
                    os.environ.pop("CALKIT_PIPELINE_RUNNING", None)
                    raise_error(str(e))
                except Exception as e:
                    warn(
                        f"Failed to prepare subproject '{sp}': "
                        f"{e.__class__.__name__}: {e}"
                    )
                finally:
                    os.chdir(prev_cwd)

    def iter_pipeline_files() -> Iterator[tuple[str, str]]:
        # Each dvc.yaml this run's DVC reads, with its project's folder:
        # this project's and its inline subprojects', which share its DVC
        # repo, unlike those with their own, which their own runs cover
        isolated: list[str] = []
        for project_wdir, _ in calkit.iter_projects(ck_info=ck_info):
            folder = Path(project_wdir).as_posix()
            if any(folder.startswith(i + "/") for i in isolated):
                continue
            if folder != "." and os.path.isdir(
                os.path.join(project_wdir, ".dvc")
            ):
                isolated.append(folder)
                continue
            yield folder, os.path.join(project_wdir, "dvc.yaml")

    def read_pipeline_files() -> dict[str, str]:
        texts = {}
        for _, path in iter_pipeline_files():
            try:
                with open(path, encoding="utf-8") as f:
                    texts[path] = f.read()
            except OSError:
                pass
        return texts

    # The stages upstream of the run's targets, by project, when only they
    # are prepared
    upstream_by_project: dict[str, set[str] | None] | None = None

    def prepare_newly_upstream() -> bool:
        """Prepare the projects for what's upstream of the run's targets
        that wasn't when last read, returning whether anything was, since
        that can change what compiling reads."""
        nonlocal upstream_by_project
        if upstream_by_project is None or not targets:
            return False
        upstream_now = calkit.pipeline.get_upstream_stages_by_project(
            targets, ck_info=ck_info
        )
        if upstream_now == upstream_by_project:
            return False
        upstream_by_project = upstream_now
        prepare_projects(upstream_now)
        return True

    def gate_failed_envs() -> None:
        """Skip the stages that use an environment that failed its check,
        and those that need what they haven't made, as for a machine that
        can't be reached, warning about each environment."""
        if not failed_envs:
            return
        reasons = {
            env_name: (
                f"its environment '{env_name}' failed its check; run "
                f"'calkit check env -n {env_name}' for details"
            )
            for env_name in failed_envs
        }
        expanded = calkit.markdown.expand_ck_info(ck_info).ck_info
        all_stages = set(expanded.get("pipeline", {}).get("stages", {}))
        candidates = {
            n
            for n in (
                gate_stage_names
                if gate_stage_names is not None
                else all_stages
            )
            if n not in gated_stages
        }
        try:
            gated, errors = calkit.pipeline.get_gated_stages(
                expanded,
                stage_names=candidates,
                system_info=system_info,
                interactive=False,
                # Already checked, so not again
                remote=False,
                manual=can_ask,
                failed_environments=reasons,
            )
        except Exception as e:
            raise_error(f"Failed to check stage requirements: {e}")
        newly = {n: r for n, r in (gated | errors).items() if n not in skip}
        gated_stages.update(newly)
        # Something's wrong, rather than the project saying they can't run
        # here, so the run fails once the rest have run, as for a machine
        # that can't be reached
        gate_errors.update(newly)
        try:
            would_run = (
                calkit.pipeline.get_stages_that_would_run(
                    list(newly), force=force, single_item=single_item
                )
                if newly and not dry
                else set()
            )
        except Exception:
            # Without knowing, assume they would
            would_run = set(newly)
        for env_name, output in failed_envs.items():
            skipped = [n for n, r in newly.items() if f"'{env_name}'" in r]
            stale = [n for n in skipped if n in would_run]
            message = f"Failed to check environment '{env_name}'"
            if stale:
                message += (
                    f", so skipping out-of-date "
                    f"{'stages' if len(stale) > 1 else 'stage'} "
                    f"{', '.join(repr(n) for n in stale)}"
                )
                if output:
                    message += f":\n\n{output}\n\n"
                elif spinner:
                    message += "; "
                else:
                    message += "; see above, or "
            else:
                message += "; "
            message += f"run 'calkit check env -n {env_name}' for details"
            warn(message)

    # Environments of this project that failed their check, with the end
    # of what their tools printed, if it wasn't shown
    failed_envs: dict[str, str] = {}
    if (target_inputs or target_outputs) and targets:
        raise_error("Cannot specify both targets and inputs")
    os.environ["CALKIT_PIPELINE_RUNNING"] = "1"
    # Remote machines' properties are read once per run, and not reused
    # from the last one, since a machine can change between runs, nor
    # shared with a run going on at the same time
    import calkit.workspace

    remote_info_dir = os.path.abspath(
        os.path.join(
            calkit.ensure_local_dir(), "remote-system-info", str(os.getpid())
        )
    )
    shutil.rmtree(remote_info_dir, ignore_errors=True)
    os.environ[calkit.workspace.REMOTE_INFO_CACHE_ENV_VAR] = remote_info_dir
    # Mock the scheduler for this run (and any subprocesses) so SLURM/PBS
    # stages execute locally; child processes inherit it via os.environ
    if mock_scheduler:
        os.environ[calkit.cli.scheduler.MOCK_ENV_VAR] = "1"
    load_dotenv(verbose=verbose)
    # Refuse to run anywhere that isn't a project. Everything below
    # initializes Git and DVC as needed, so without this check a mistyped
    # path or a wrong working directory would silently scatter a .dvc
    # directory into an unrelated folder.
    if not os.path.isfile("calkit.yaml") and not os.path.isfile("dvc.yaml"):
        os.environ.pop("CALKIT_PIPELINE_RUNNING", None)
        raise_error(
            f"No calkit.yaml or dvc.yaml in {os.getcwd()}, so there is no "
            "pipeline to run here. Run 'calkit init' to make this a "
            "project, or change to the project directory."
        )
    # Ensure Git is initialized so DVC can be used.
    # Use search_parent_directories so running from a subproject folder
    # discovers the parent repo instead of triggering a new git init.
    try:
        calkit.git.get_repo()
    except InvalidGitRepositoryError:
        if not quiet:
            typer.echo("Initializing Git repo")
        try:
            subprocess.check_call(["git", "init"])
        except subprocess.CalledProcessError:
            raise_error("Failed to initialize Git repo")
    # So Git merges dvc.lock and stage run records stage by stage
    calkit.merge.configure_driver()
    # What's been pushed from elsewhere comes in before anything reads the
    # project, so the run includes it, e.g., a stage a coauthor added, and
    # the save after can push
    if (
        not dry
        and (save_after_run or save_message is not None)
        and not no_push
    ):
        merge_remote_changes(commit_first=True)
    ck_info = calkit.load_calkit_info()
    calkit.usage.note_stage_kinds(ck_info)
    # Set env vars
    calkit.set_env_vars(ck_info=ck_info)
    # Stages that can't run here are skipped, keeping their outputs, and
    # their environments aren't checked
    gated_stages: dict[str, str] = {
        name: calkit.dvc.SKIP_REQUESTED for name in skip
    }
    gate_errors: dict[str, str] = {}
    # What each requirement the gate checks came to, so it's checked and
    # said once, however many times the gate runs
    gate_checked: dict[str, str | None] = {}
    # The machine each stage runs on, where that's another one
    remote_machines: dict[str, tuple[str, dict]] = {}
    # Those of them skipped because it couldn't be reached
    unreachable_stages: set[str] = set()
    # Those skipped for requirements, with them, which are offered for each
    # one that would run, and those skipped for another's missing output
    unmet_requirements: dict[str, list] = {}
    blocked_by: dict[str, set[str]] = {}
    # Those that can't run themselves, rather than for needing what one of
    # these hasn't made, which is worked out again as requirements are met
    own_gated = dict(gated_stages)
    own_errors: dict[str, str] = {}
    # Filled in by the run with the skipped stages that were out of date
    skipped_stale: dict[str, str] = {}
    # Getting ready to run takes a step per project, so one spinner says
    # which, as in 'calkit status', rather than a line each. It writes to its
    # own copy of the terminal, since what the environment checks' tools
    # print is discarded under it.
    # Under the spinner, stdout isn't the terminal, so whether there's
    # someone to ask is worked out first
    can_ask = is_tty()
    spinner: Any = None
    mintty = calkit.core.is_mintty(sys.stderr)
    if not (quiet or verbose) and (
        calkit.core.is_terminal(sys.stderr) or mintty
    ):
        from rich.console import Console

        # mintty takes ANSI and UTF-8, though it isn't a console
        spinner = Console(
            file=os.fdopen(
                os.dup(2), "w", encoding="utf-8" if mintty else None
            ),
            force_terminal=mintty or None,
            legacy_windows=False if mintty else None,
        ).status("Getting ready to run")
    with (
        spinner or contextlib.nullcontext(),
        calkit.dvc.hide_progress_bars()
        if spinner
        else contextlib.nullcontext(),
    ):
        step("Getting system information", "💻")
        # Only the stages this run can reach are checked, so nothing else
        # is probed. Running downstream stages or other pipelines reaches
        # further than the targets' upstream stages.
        gate_stage_names = None
        targets_bound_run = not (
            target_inputs
            or target_outputs
            or downstream
            or pipeline
            or all_pipelines
            or recursive
        )
        if targets_bound_run:
            gate_stage_names = calkit.pipeline.get_stages_to_gate(targets)
        # Get system information, with the app versions requirements check
        try:
            version_checked_apps = calkit.get_version_checked_app_names(
                ck_info, stage_names=gate_stage_names
            )
        except ValueError as e:
            raise_error(str(e))
        # Every tool's version only for the tracked run record, since each
        # costs a subprocess
        system_info = calkit.get_system_info(
            apps=version_checked_apps, all_apps=save_logs
        )
        if save_logs:
            for subdir in ("logs", "runs"):
                os.makedirs(os.path.join(".calkit", subdir), exist_ok=True)
        # First check the host meets the project's requirements
        step("Checking system-level requirements", "🔗")
        # Subprojects' requirements are the host's too, and checking them
        # here rather than in the loop below keeps the whole answer to "can
        # this machine run this?" ahead of the first environment being built
        for req_wdir, req_info in calkit.iter_projects(ck_info=ck_info):
            try:
                with calkit.in_project(req_wdir):
                    # Quiet when an unmet one is asked about below, so it
                    # isn't reported twice
                    hide_unmet = bool(spinner) and can_ask
                    try:
                        with contextlib.redirect_stdout(
                            io.StringIO() if hide_unmet else sys.stdout
                        ):
                            calkit.check_requirements(
                                ck_info=req_info,
                                system_info=system_info,
                                interactive=False if spinner else None,
                            )
                    except Exception:
                        # An unmet one may be one to ask about or install
                        if not spinner or not can_ask:
                            raise
                        with paused():
                            calkit.check_requirements(
                                ck_info=req_info,
                                system_info=system_info,
                                interactive=True,
                            )
            except Exception as e:
                os.environ.pop("CALKIT_PIPELINE_RUNNING", None)
                raise_error(f"{calkit.describe_project(req_wdir)}{e}")
        # Extract anything the project's Markdown files declare before the
        # environments are checked, since an environment declared there
        # must be in calkit.yaml before it can be created or entered.
        try:
            markdown = calkit.pipeline.sync_markdown(ck_info=ck_info)
        except Exception as e:
            os.environ.pop("CALKIT_PIPELINE_RUNNING", None)
            raise_error(f"Failed to read document stages: {e}")
        # A misspelled stage to skip would otherwise run
        known = set(ck_info.get("pipeline", {}).get("stages", {})) | set(
            markdown.ck_info.get("pipeline", {}).get("stages", {})
        )
        if unknown := [name for name in skip if name not in known]:
            os.environ.pop("CALKIT_PIPELINE_RUNNING", None)
            raise_error(f"No stage to skip named: {', '.join(unknown)}")
        # Stages that can't run here are skipped, keeping their outputs,
        # and their environments aren't checked
        gate(gate_stage_names)
        # Only the environments of the targets' stages and those upstream
        # of them are checked, in this project and its subprojects, since
        # any other may take long to build or not build
        if targets and targets_bound_run and not single_item:
            upstream_by_project = (
                calkit.pipeline.get_upstream_stages_by_project(
                    targets, ck_info=ck_info
                )
            )
        prepare_projects(upstream_by_project)
        # If specified, perform initial Overleaf sync. A stale pipeline is
        # expected here -- fixing it is what this command is about to do --
        # so the usual refusal to sync from one doesn't apply until
        # afterwards. It says what it's doing, and may ask, so the spinner
        # steps aside.
        if sync_overleaf:
            with paused():
                overleaf_sync(
                    no_commit=False,
                    no_push=True,
                    verbose=verbose,
                    allow_stale=True,
                    no_build=True,
                )
        # The ignore files compiling and running change are staged with what
        # they decide, unless they had changes already, which aren't ours to
        # commit
        ignore_files_before = None
        if not dry and calkit.dvc.autostage_enabled():
            try:
                ignore_files_before = calkit.git.get_dirty_gitignores(
                    calkit.git.get_repo(), fnames=(".gitignore", ".dvcignore")
                )
            except Exception:
                pass
        # Compile the DVC pipeline (and subproject pipelines)
        dvc_stages = None
        if ck_info.get("pipeline", {}) or ck_info.get("subprojects"):
            # Only a pipeline compiled differently can put more upstream
            pipeline_files_before = (
                read_pipeline_files()
                if upstream_by_project is not None
                else None
            )
            step("Compiling DVC pipeline", "🔀")
            try:
                dvc_stages = calkit.pipeline.to_dvc(
                    ck_info=ck_info,
                    write=True,
                    for_run=True,
                    preprocess_stages=True,
                )
            except Exception as e:
                os.environ.pop("CALKIT_PIPELINE_RUNNING", None)
                raise_error(f"Pipeline compilation failed: {e}")
            # What's upstream was read from the pipeline as last compiled,
            # which can miss some, e.g., a subproject added since, whose
            # notebooks a stage then waits on
            if (
                pipeline_files_before is not None
                and read_pipeline_files() != pipeline_files_before
                and prepare_newly_upstream()
            ):
                step("Compiling DVC pipeline", "🔀")
                try:
                    dvc_stages = calkit.pipeline.to_dvc(
                        ck_info=ck_info,
                        write=True,
                        for_run=True,
                        preprocess_stages=True,
                    )
                except Exception as e:
                    os.environ.pop("CALKIT_PIPELINE_RUNNING", None)
                    raise_error(f"Pipeline compilation failed: {e}")
            _warn_rewritten_line_endings()
        # Initialize DVC repo if necessary
        from dvc.exceptions import NotDvcRepoError

        # With nothing for DVC to run, e.g., a project with no pipeline
        # whose Markdown only shows values, it needn't become a DVC repo
        dvc_yaml_stages = dvc_stages
        if dvc_stages is None and os.path.isfile("dvc.yaml"):
            with open("dvc.yaml") as f:
                dvc_yaml_stages = (calkit.ryaml.load(f) or {}).get("stages")
        nothing_for_dvc = not (dvc_yaml_stages or ck_info.get("subprojects"))
        try:
            calkit.dvc.get_dvc_repo()
            if calkit.dvc.find_project_needing_repo() is not None:
                raise NotDvcRepoError("Found another project's DVC repo")
        except NotDvcRepoError:
            if not nothing_for_dvc:
                step("Initializing DVC repo")
                # DVC says what it's done, and what to do next
                with paused():
                    result = calkit.dvc.init(
                        wdir=calkit.dvc.find_project_needing_repo()
                    )
                if result != 0:
                    raise_error("Failed to initialize DVC repo")
        except Exception as e:
            # E.g., DVC's site cache dir isn't writable, which 'dvc init'
            # can't fix
            raise_error(
                f"Failed to open DVC repo: {e.__class__.__name__}: {e}"
            )
        else:
            # A DVC repo can hold pipelines Calkit doesn't declare, e.g., a
            # nested dvc.yaml, which DVC still runs
            nothing_for_dvc = False
        # The pipeline as just compiled can reach stages the last one
        # didn't, e.g., through an input just added
        if gate_stage_names is not None and not nothing_for_dvc:
            reached = calkit.pipeline.get_stages_to_gate(targets)
            if reached is None or reached - gate_stage_names:
                gate(None if reached is None else reached - gate_stage_names)
        # The last edit of each Google file this run can reach, so one
        # edited since it was exported reruns. Nobody is asked to connect
        # here; the stage exporting a file that can't be reached does that.
        if _has_google_stages(ck_info):
            from calkit.google import record_edit_times

            step("Checking Google files", "📽️")
            try:
                record_edit_times(
                    ck_info,
                    stage_names=calkit.pipeline.get_stages_to_gate(targets)
                    if targets_bound_run and not nothing_for_dvc
                    else None,
                )
            except Exception as e:
                warn(f"Failed to check whether Google files were edited: {e}")
        # Only the stages named run with --single-item, as DVC names them,
        # e.g., a Markdown stage's blocks
        named = None
        if single_item:
            try:
                named_targets = calkit.pipeline.translate_run_targets(
                    deepcopy(targets or []), ck_info=ck_info
                )[0]
            except ValueError:
                named_targets = list(targets or [])
            named = {
                calkit.pipeline.get_calkit_stage_name(t) for t in named_targets
            }
        # Now that it's known which would run, what they need is offered
        # for them, as the project's is. Their environments couldn't be
        # checked until it was met, and checking one now can put another
        # stage using it out of date, so that one is offered next.
        offered = [
            name
            for name in unmet_requirements
            if name in gated_stages
            and (
                named is None
                or calkit.pipeline.get_calkit_stage_name(name) in named
            )
        ]
        # Each requirement is asked about once, however many stages share it
        asked: dict[str, str | None] = {}
        # Those whose requirements are now met, which run once nothing they
        # wait on is still skipped
        reqs_met: set[str] = set()
        # Without a terminal, only what was agreed to ahead of time is
        # installed, and no value is asked for
        can_offer = can_ask or calkit.core.install_agreed()
        while offered and can_offer and not dry and not nothing_for_dvc:
            try:
                would_run = calkit.pipeline.get_stages_that_would_run(
                    offered, force=force, single_item=single_item
                )
            except Exception as e:
                os.environ.pop("CALKIT_PIPELINE_RUNNING", None)
                raise_error(f"Failed to find which stages would run: {e}")
            # Those asked about, and so declined if not met
            visited: set[str] = set()
            with paused():
                for gated_name in offered:
                    if gated_name not in would_run:
                        continue
                    # Nothing to ask if what it waits on won't run
                    may_be_met = {n for n in offered if n not in visited}
                    if would_wait(gated_name, met=reqs_met | may_be_met):
                        continue
                    visited.add(gated_name)
                    reqs = unmet_requirements[gated_name]
                    if any(
                        calkit.get_requirement_key(r) not in asked
                        for r in reqs
                    ):
                        typer.echo(
                            f"Stage '{gated_name}' is out of date, but this "
                            "machine doesn't meet its requirements yet"
                        )
                    try:
                        calkit.check_requirements(
                            requirements=reqs,
                            system_info=system_info,
                            interactive=True if can_ask else None,
                            checked=asked,
                        )
                    except ValueError:
                        continue
                    reqs_met.add(gated_name)
            # Each runs once nothing it waits on is skipped, freeing those
            # waiting on it, but not one still lacking its own requirements,
            # nor items of one that need something else
            for name in reqs_met:
                own_gated.pop(name, None)
                own_errors.pop(name, None)
            gated_before = list(gated_stages)
            update_gated_stages()
            met = [n for n in gated_before if n not in gated_stages]
            if not met:
                break
            step("Checking environments", "📦")
            try:
                check_envs(
                    ck_info, targets=met, skip_stages=list(gated_stages)
                )
            except calkit.docker.DockerNotReadyError as e:
                os.environ.pop("CALKIT_PIPELINE_RUNNING", None)
                raise_error(str(e))
            # What was just set, e.g., an env var a stage reads, goes in its
            # compiled inputs
            step("Compiling DVC pipeline", "🔀")
            try:
                dvc_stages = calkit.pipeline.to_dvc(
                    ck_info=ck_info,
                    write=True,
                    for_run=True,
                    preprocess_stages=True,
                )
            except Exception as e:
                os.environ.pop("CALKIT_PIPELINE_RUNNING", None)
                raise_error(f"Pipeline compilation failed: {e}")
            offered = [n for n in offered if n not in would_run]
        gate_failed_envs()
    if nothing_for_dvc:
        os.environ.pop("CALKIT_PIPELINE_RUNNING", None)
        md_stages = calkit.markdown.get_markdown_stages(ck_info)
        if target_inputs or target_outputs:
            raise_error("No stages found to run")
        unknown = [t for t in targets or [] if t not in md_stages]
        if unknown:
            raise_error(f"No stage(s) named: {', '.join(unknown)}")
        try:
            md_changed_paths, md_value_errors = _inject_markdown_values()
        except Exception as e:
            raise_error(f"Failed to write values into markdown: {e}")
        if md_value_errors:
            raise_error(
                "Failed to write values into markdown:\n  "
                + "\n  ".join(md_value_errors)
            )
        if not quiet:
            for md_path in md_changed_paths:
                typer.echo(f"Updated values in {md_path}")
        calkit.echo("Pipeline completed successfully ✅")
        if save_after_run or save_message is not None:
            if save_message is None:
                save_message = "Run pipeline"
            if not quiet:
                typer.echo("Saving the project after successful run")
            save(save_all=True, message=save_message, no_push=no_push)
        return {"dvc_stages": {}, "stage_run_info": {}}
    # Convert deps into target stage names
    # TODO: This could probably be merged back upstream into DVC
    if dvc_stages is None:
        if os.path.exists("dvc.yaml"):
            with open("dvc.yaml") as f:
                dvc_stages = calkit.ryaml.load(f).get("stages", {})
        else:
            dvc_stages = {}
    if target_inputs or target_outputs:
        targets = []
        input_abs_paths = [os.path.abspath(dep) for dep in target_inputs]
        output_abs_paths = [os.path.abspath(out) for out in target_outputs]
        for dvc_stage_name, dvc_stage in dvc_stages.items():
            stage_deps = dvc_stage.get("deps", [])
            for stage_dep in stage_deps:
                # Check absolute path equality
                abs_stage_dep = os.path.abspath(stage_dep)
                if abs_stage_dep in input_abs_paths:
                    if dvc_stage_name not in targets:
                        typer.echo(
                            f"Detected stage target {dvc_stage_name} "
                            f"from input {stage_dep}"
                        )
                        targets.append(dvc_stage_name)
            stage_outs = dvc_stage.get("outs", [])
            for stage_out in stage_outs:
                if isinstance(stage_out, str):
                    abs_stage_out = os.path.abspath(stage_out)
                elif isinstance(stage_out, dict):
                    abs_stage_out = os.path.abspath(list(stage_out.keys())[0])
                else:
                    raise_error(f"Malformed output in stage: {dvc_stage_name}")
                if abs_stage_out in output_abs_paths:
                    if dvc_stage_name not in targets:
                        typer.echo(
                            f"Detected stage target {dvc_stage_name} "
                            f"from output {stage_out}"
                        )
                        targets.append(dvc_stage_name)
        if not targets:
            raise_error("No stages found to run")
    # Get status of Git repo before running
    repo = calkit.git.get_repo()
    try:
        git_rev = repo.head.commit.hexsha
    except ValueError:
        # If no commits exist yet
        git_rev = None
    try:
        git_branch = repo.active_branch.name
    except TypeError:
        # If no branch is checked out, we are in a detached HEAD state
        git_branch = None
    git_changed_files_before = calkit.git.get_changed_files(repo=repo)
    git_staged_files_before = calkit.git.get_staged_files(repo=repo)
    git_untracked_files_before = calkit.git.get_untracked_files(repo=repo)
    # Get status of DVC repo before running. This is only done with --log,
    # since it's a full data status scan, and it takes a read lock on every
    # tracked output---which a parent `calkit run` holds while running the
    # stage this run may be nested inside of.
    dvc_repo = None
    dvc_status_before = None
    dvc_data_status_before = None
    if save_logs:
        dvc_repo = calkit.dvc.get_dvc_repo()
        dvc_status_before = dvc_repo.status()
        dvc_data_status_before = dvc_repo.data_status()
        dvc_data_status_before.pop("git", None)  # Remove git status
    if targets is None:
        targets = []
    try:
        args, isolated_sp_targets = calkit.pipeline.translate_run_targets(
            deepcopy(targets), ck_info=ck_info
        )
        # One in an isolated subproject is left for DVC to say it can't find
        if downstream:
            downstream = [
                name
                for target in downstream
                for name in calkit.pipeline.translate_run_targets(
                    [target], ck_info=ck_info
                )[0]
                or [target]
            ]
    except ValueError as e:
        os.environ.pop("CALKIT_PIPELINE_RUNNING", None)
        raise_error(str(e))
    # Extract any boolean args
    for name in [
        "quiet",
        "verbose",
        "force",
        "interactive",
        "single-item",
        "all-pipelines",
        "recursive",
        "pull",
        "allow-missing",
        "dry",
        "keep-going",
        "ignore-errors",
        "force-downstream",
        "glob",
        "no-commit",
        "no-run-cache",
    ]:
        if locals()[name.replace("-", "_")]:
            args.append("--" + name)
    # Inline subprojects (no .dvc/ dir) share the parent DVC project.
    # Tell DVC to discover all pipelines so their dvc.yaml files are included,
    # unless the user already specified targets that include dvc.yaml paths
    # (translated from subproject shorthand), named stages to start from
    # with --downstream, which all pipelines would run in full instead, or
    # passed --all-pipelines.
    inline_subprojects = [
        sp
        for sp in ck_info.get("subprojects", [])
        if isinstance(sp, dict)
        and sp.get("path")
        and not os.path.isdir(os.path.join(sp["path"], ".dvc"))
    ]
    translated_targets_have_dvc_yaml = any(
        "dvc.yaml" in t for t in args if not t.startswith("--")
    )
    if (
        inline_subprojects
        and not targets
        and not downstream
        and not all_pipelines
        and not translated_targets_have_dvc_yaml
    ):
        args.append("--all-pipelines")
    # Each cluster a stage this run would run submits jobs to has to answer
    # without a prompt, which is checked once per login, before anything
    # runs, rather than failing partway through with an SSH error
    from calkit.cli.scheduler import SCHEDULER_KINDS, _mock_enabled

    # One skipped because its cluster couldn't be reached, e.g., to check its
    # requirements, would fail the run, so that's said now too
    unreachable_clusters = unreachable_stages & set(gate_errors)
    on_clusters = {
        stage_name: machine
        for stage_name, machine in remote_machines.items()
        if (
            stage_name not in gated_stages
            or stage_name in unreachable_clusters
        )
        and machine[1].get("kind") in SCHEDULER_KINDS
    }
    # As are those of subprojects that run with this project, rather than
    # from a DVC repo of their own, named as DVC names them here, and shown
    # as Calkit does
    shown_as: dict[str, str] = {}
    for sp_wdir, sp_info in calkit.iter_projects(ck_info=ck_info):
        sp = Path(sp_wdir).as_posix()
        parts = sp.split("/")
        if sp == "." or any(
            os.path.isdir(os.path.join(*parts[:i], ".dvc"))
            for i in range(1, len(parts) + 1)
        ):
            continue
        try:
            with calkit.in_project(sp_wdir):
                sp_machines = calkit.pipeline.get_stage_machines(
                    calkit.markdown.expand_ck_info(sp_info).ck_info
                )
        except Exception:
            # Its stages are left to fail as they're submitted, if they do
            continue
        for sp_stage, sp_machine in sp_machines.items():
            if sp_machine[1].get("kind") in SCHEDULER_KINDS:
                on_clusters[f"{sp}/dvc.yaml:{sp_stage}"] = sp_machine
                shown_as[f"{sp}/dvc.yaml:{sp_stage}"] = (
                    calkit.qualify_with_project(sp, sp_stage)
                )
    # The stages named to DVC, without the arguments added to them below
    parent_targets = [a for a in args if not a.startswith("--")]

    def get_reached_names() -> set[str] | None:
        """The stages this run reaches, as its targets and selectors, e.g.,
        ``--downstream``, decide, by the names DVC has them under, those
        they're shown as, and those in ``calkit.yaml``, or None if that
        can't be known."""
        # Targets only in isolated subprojects are run from their own DVC
        # repos, and nothing here is
        if isolated_sp_targets and not parent_targets:
            return set()
        try:
            in_run = calkit.pipeline.get_stages_in_repro(
                parent_targets
                + ([pipeline] if pipeline is not None else [])
                + (downstream or []),
                recursive=recursive,
                pipeline=pipeline is not None,
                all_pipelines="--all-pipelines" in args,
                downstream=downstream is not None,
                single_item=single_item,
                glob=glob,
            )
        except Exception:
            return None
        return (
            in_run
            | set(map(calkit.pipeline.get_shown_stage_name, in_run))
            | set(map(calkit.pipeline.get_calkit_stage_name, in_run))
        )

    if on_clusters and not dry and not _mock_enabled():
        # Without knowing which the run reaches, assume it's them all
        reached = get_reached_names()
        if reached is not None:
            on_clusters = {
                n: m for n, m in on_clusters.items() if n in reached
            }
        try:
            would_run = calkit.pipeline.get_stages_that_would_run(
                list(on_clusters), force=force, single_item=single_item
            )
        except Exception:
            # Without knowing, assume they would
            would_run = set(on_clusters)
        # A host is checked once per account and key it's logged in to with,
        # since one may be let in where another isn't
        hosts: dict[tuple[str, ...], tuple[str, dict, list[str]]] = {}
        for cluster_stage in sorted(would_run):
            machine_name, machine = on_clusters[cluster_stage]
            connection = tuple(
                os.path.expandvars(str(machine.get(field) or ""))
                for field in ("host", "user", "ssh_key")
            )
            if connection not in hosts:
                hosts[connection] = (machine_name, machine, [])
            hosts[connection][2].append(cluster_stage)
        for connection, (machine_name, machine, names) in hosts.items():
            ssh_host, ssh_user, _ = connection
            cluster_host = f"{ssh_user}@{ssh_host}" if ssh_user else ssh_host
            if not quiet:
                calkit.echo(f"🔌 Checking connection to {cluster_host}")
            try:
                # Only connecting is checked, so where the workspace goes
                # doesn't matter yet
                ws = calkit.workspace.Workspace.from_env(
                    env=machine | {"wdir": machine.get("wdir") or "~"},
                    env_name=machine_name,
                )
                # Whoever's there was already asked about one that couldn't
                # be reached
                calkit.workspace.ensure_ssh_host(
                    ws,
                    interactive=can_ask
                    and not unreachable_clusters & set(names),
                )
            except (ValueError, subprocess.CalledProcessError) as e:
                os.environ.pop("CALKIT_PIPELINE_RUNNING", None)
                raise_error(
                    f"Can't reach host '{cluster_host}' to submit "
                    f"{'stages' if len(names) > 1 else 'stage'} "
                    f"{', '.join(repr(shown_as.get(n, n)) for n in names)}: "
                    f"{e}"
                )
    failed = False
    # Run isolated subproject stage targets directly inside their directories.
    if isolated_sp_targets:
        for sp_path, stage_name in isolated_sp_targets:
            sp_args = [stage_name] if stage_name else []
            if dry:
                sp_args.append("--dry")
            if force:
                sp_args.append("--force")
            original_dir = os.getcwd()
            try:
                os.chdir(sp_path)
                with calkit.dvc.dvc_lock_timeout(
                    calkit.dvc.DEFAULT_RUN_LOCK_TIMEOUT
                ):
                    sp_res = _run_dvc_repro(["repro"] + sp_args)
            finally:
                os.chdir(original_dir)
            # ``None`` means the stage ran but DVC's teardown failed; treat that
            # as success since the exit code is unrecoverable here.
            if sp_res is not None and sp_res != 0:
                failed = True
        if not args or all(a.startswith("--") for a in args):
            # Only isolated subproject stage targets were given; skip the parent
            # run, but still report failure the way the parent path does below,
            # else a failing subproject stage would exit zero.
            os.environ.pop("CALKIT_PIPELINE_RUNNING", None)
            if failed:
                raise_error("Pipeline failed")
            calkit.echo("Pipeline completed successfully ✅")
            return {}
    if pipeline is not None:
        args += ["--pipeline", pipeline]
    if downstream is not None:
        args.append("--downstream")
        args += downstream
    # Pre-submit iterated scheduler-stage jobs concurrently; the main repro
    # below then records them. Skipped for --dry so the dry plan stays intact,
    # and for --force, which re-runs every item: those go serially through the
    # main repro so we don't both pre-run and re-run each job. Also skipped
    # when a selector narrows the run (--downstream/--pipeline/--recursive/
    # --glob/--all-pipelines): positional ``targets`` is empty then, so the
    # prepass can't tell which sweeps will actually run and would otherwise
    # submit all of them.
    run_is_narrowed = bool(
        downstream or pipeline or recursive or glob or all_pipelines
    )
    if dvc_stages and not dry and not force and not run_is_narrowed:
        _concurrent_scheduler_prepass(
            ck_info=ck_info,
            targets=targets,
            keep_going=keep_going,
            quiet=quiet,
            skip_stages=gated_stages,
        )
    start_time_no_tz = calkit.utcnow(remove_tz=True)
    start_time = calkit.utcnow(remove_tz=False)
    run_id = uuid.uuid4().hex
    run_fname_prefix = (
        start_time_no_tz.isoformat(timespec="seconds").replace(":", "-")
        + "-"
        + run_id
    )
    log_fname = run_fname_prefix + ".log"
    # Always write the run log under the gitignored .calkit/local/logs so
    # `calkit status` can report which stage is running while the pipeline
    # holds the DVC lock. With --log, the log is additionally saved to the
    # tracked .calkit/logs directory along with run information.
    local_logs_dir = os.path.join(calkit.ensure_local_dir(), "logs")
    os.makedirs(local_logs_dir, exist_ok=True)
    log_fpath = os.path.join(local_logs_dir, log_fname)
    if verbose:
        typer.echo(f"Starting run ID: {run_id}")
        typer.echo(f"Saving logs to {log_fpath}")
    # Create a file handler for dvc.stage.run logger. Append mode matters:
    # stage output is teed into this file through a second handle, and a
    # truncating handle would overwrite it.
    file_handler = logging.FileHandler(log_fpath, mode="a", encoding="utf-8")
    run_history_length = calkit.config.read().run_history_length
    # Keep the private log directory bounded; the new log counts toward the
    # cap and is protected so it can never be pruned out from under this run.
    _prune_run_logs(local_logs_dir, keep=run_history_length, protect=log_fname)
    file_handler.setLevel(logging.DEBUG)
    formatter = logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")
    formatter.converter = time.gmtime  # Use UTC time for asctime
    file_handler.setFormatter(formatter)
    dvc.log.logger.addHandler(file_handler)
    # Remove newline logging in dvc.repo.reproduce
    dvc.repo.reproduce.logger.setLevel(logging.WARNING)
    # Disable other misc DVC output
    dvc.ui.ui.write = lambda *args, **kwargs: None
    # Tell `calkit scheduler batch` to resubmit completed jobs under --force;
    # otherwise it skips jobs it sees as already done.
    if force:
        os.environ["CALKIT_FORCE"] = "1"
    # DVC logs only its own output, so tee each stage process's stdout and
    # stderr into the run log as well as the terminal. DVC's repro is serial,
    # so stages can't interleave here.
    orig_run = dvc.stage.run._run

    def _patched_run(executable: str, cmd: str, **kwargs: Any) -> None:
        kwargs["stdout"] = subprocess.PIPE
        kwargs["stderr"] = subprocess.STDOUT
        # Its output still reaches a terminal through this tee, which passes
        # on prompts as they come, so it can still ask someone there
        if calkit.core.is_terminal(sys.stdout):
            kwargs["env"] = dict(kwargs.get("env") or os.environ) | {
                calkit.core.RUN_TERMINAL_ENV: "1"
            }
        exec_cmd = dvc.stage.run._make_cmd(executable, cmd)
        # Like DVC, ignore SIGINT while the stage runs so it reaches the child
        # process group; only the main thread can set signal handlers
        in_main_thread = threading.current_thread() is threading.main_thread()
        old_handler = None
        handler_set = False
        with open(log_fpath, "a", encoding="utf-8", errors="replace") as log_f:
            log_f.write(STAGE_OUTPUT_START + "\n")
            log_f.flush()
            try:
                p = subprocess.Popen(exec_cmd, **kwargs)
                if in_main_thread:
                    old_handler = signal.signal(signal.SIGINT, signal.SIG_IGN)
                    handler_set = True
                assert p.stdout is not None  # Type guard; set above
                # Passed on as it arrives rather than by line, so a prompt
                # shows before it waits for an answer
                decoder = io.IncrementalNewlineDecoder(
                    codecs.getincrementaldecoder(
                        locale.getpreferredencoding(False)
                    )(errors="replace"),
                    translate=True,
                )
                fd = p.stdout.fileno()
                while True:
                    chunk = os.read(fd, 65536)
                    text = decoder.decode(chunk, final=not chunk)
                    sys.stdout.write(text)
                    sys.stdout.flush()
                    log_f.write(text)
                    log_f.flush()
                    if not chunk:
                        break
                p.stdout.close()
                p.wait()
                if p.returncode != 0:
                    raise dvc.stage.run.StageCmdFailedError(cmd, p.returncode)
            finally:
                # SIG_DFL is falsy, so check explicitly for having set it
                if handler_set:
                    signal.signal(signal.SIGINT, old_handler)
                # Written as-is so the log stays byte-for-byte what the stage
                # emitted; it shares a line if the output had no final newline
                log_f.write(STAGE_OUTPUT_END + "\n")

    # DVC won't save an output Git tracks, e.g., a figure imported from
    # Overleaf before its stage stored it with DVC
    if dvc_stages and not dry:
        for found in calkit.dvc.untrack_cached_stage_outputs(dvc_stages):
            warn(
                f"Stopped tracking {found['path']} with Git, since stage "
                f"'{found['stage']}' stores it with DVC"
            )
    dvc.stage.run._run = _patched_run
    # DVC never runs a frozen stage, so one named outright with --force is
    # thawed for this run. When those are all that's named, only they're
    # forced, so what they depend on reruns only if it's out of date, e.g.,
    # retraining a model doesn't regenerate its data
    targeted_names = {t.split("@")[0] for t in targets or []}
    thawed = (
        calkit.pipeline.frozen_stage_base_names(ck_info=ck_info)
        & targeted_names
        if force
        else set()
    )
    force_only_thawed = bool(thawed) and thawed == targeted_names
    # A stage whose last run had an app version its requirements no longer
    # allow runs again, though DVC sees nothing changed
    unmet_run_requirements = calkit.pipeline.get_unmet_run_requirements(
        markdown.ck_info
    )
    # A stage that failed last time may need a file added since that
    # detection couldn't find, e.g., a function it calls, so its inputs are
    # detected again
    detect_again_path = os.path.join(
        calkit.ensure_local_dir(), "detect-again.json"
    )
    try:
        with open(detect_again_path, encoding="utf-8") as f:
            to_detect_again = {str(name) for name in json.load(f)}
    except (OSError, ValueError, TypeError):
        to_detect_again = set()
    to_force = set(unmet_run_requirements) | to_detect_again
    # What a stage can say about this run while it's going, e.g., a
    # document showing when the stages it's made from last ran, before
    # their runs are recorded at the end
    os.environ[RUN_INFO_ENV_VAR] = json.dumps(
        {
            "log_path": os.path.abspath(log_fpath),
            "project_dir": os.path.realpath(os.getcwd()),
            "git_rev": git_rev,
            "git_dirty": bool(
                git_changed_files_before
                or git_staged_files_before
                or git_untracked_files_before
            ),
        }
    )

    def compile_pipeline() -> dict:
        compiled = calkit.pipeline.to_dvc(
            ck_info=ck_info, write=True, for_run=True, preprocess_stages=True
        )
        # What a stage found can put more upstream of the run's targets,
        # e.g., a stage making one of them, whose environment is then checked
        if prepare_newly_upstream():
            compiled = calkit.pipeline.to_dvc(
                ck_info=ck_info,
                write=True,
                for_run=True,
                preprocess_stages=True,
            )
        return compiled

    def get_stages_run_since(log_pos: int) -> tuple[set[str], int, bool]:
        # The stages that completed after a place in the log, its end, and
        # whether a stage's command failed, rather than, e.g., an input of
        # one being gone
        with open(log_fpath, encoding="utf-8", errors="replace") as f:
            log_text = f.read()
        info = _stage_run_info_from_log_content(
            log_text[log_pos:], run_finished=True
        )
        completed = {
            n for n, i in info.items() if i.get("status") == "completed"
        }
        # Forcing was for one run of each
        to_force.difference_update(completed)
        return (
            completed,
            len(log_text),
            "failed to run: " in log_text[log_pos:],
        )

    def get_find_targets() -> list[str]:
        # This project's stages finding the inputs of those this run
        # reaches, whose own inputs are all there, so they can run alone. A
        # subproject's run in the pipeline's order instead, since DVC can't
        # be given one in another folder by a name with a slash in it.
        suffix = calkit.pipeline.DETECT_INPUTS_SUFFIX
        reached = get_reached_names()
        find_targets = []
        try:
            with open("dvc.yaml", encoding="utf-8") as f:
                stages = (calkit.ryaml.load(f) or {}).get("stages") or {}
        except OSError:
            return []
        for name, stage in stages.items():
            # One whose stage is skipped or frozen is too
            if (
                not name.endswith(suffix)
                or stage.get("frozen")
                or name.removesuffix(suffix) in gated_stages
                or (
                    reached is not None
                    and name.removesuffix(suffix) not in reached
                )
            ):
                continue
            if all(
                os.path.exists(os.path.join(stage.get("wdir") or ".", dep))
                for dep in stage.get("deps") or []
                if isinstance(dep, str)
            ):
                find_targets.append(name)
        return find_targets

    # Whether a stage can change the pipeline as it runs, by finding paths
    finds_paths = False
    for _, project_info in calkit.iter_projects(ck_info=markdown.ck_info):
        project_stages = (project_info.get("pipeline") or {}).get("stages")
        finds_paths = finds_paths or any(
            calkit.pipeline.stage_finds_paths(stage)
            for stage in (
                project_stages.values()
                if isinstance(project_stages, dict)
                else []
            )
        )
    try:
        # Wait generously for the repo lock instead of failing after DVC's 3s
        # default. Brief contention is common and benign: a background
        # `calkit status` poller (e.g. the VS Code extension), a stage whose
        # command is itself `calkit run`, or DVC's own per-stage re-lock (DVC
        # releases the repo lock while a stage command runs and re-acquires it
        # the instant it finishes) can all hold it momentarily. Without this,
        # such a collision aborts the whole run with "Unable to acquire lock".
        with (
            calkit.dvc.dvc_lock_timeout(calkit.dvc.DEFAULT_RUN_LOCK_TIMEOUT),
            calkit.dvc.skip_stages(gated_stages, skipped=skipped_stale),
            calkit.dvc.thaw_stages(thawed, force_only=force_only_thawed),
            calkit.dvc.force_stages(to_force),
        ):
            # Stages finding inputs that can run now do so first, alone, so
            # everything else runs in a pipeline compiled with what they
            # found. One waiting on what another stage makes runs in its
            # place, as does every one when forced.
            res: int | None = 0
            pass_start = 0
            find_targets = (
                [] if dry or force or not finds_paths else get_find_targets()
            )
            if find_targets:
                step("Finding stage inputs", "🔎")
                files_before = read_pipeline_files()
                res = _run_dvc_repro(
                    ["repro", "--single-item"]
                    + (["--keep-going"] if keep_going else [])
                    + find_targets
                )
                ran_now, pass_start, _ = get_stages_run_since(pass_start)
                # Stages that don't wait on one that failed still run
                if keep_going and res not in (0, None):
                    failed = True
                    res = 0
                if res in (0, None) and ran_now:
                    try:
                        dvc_stages = compile_pipeline()
                    except Exception as e:
                        typer.echo(
                            f"Pipeline compilation failed: {e}", err=True
                        )
                        res = 1
                    # What they found is now among their inputs, which is
                    # recorded rather than found again
                    to_commit = [
                        t for t in get_find_targets() if t in find_targets
                    ]
                    if (
                        res != 1
                        and to_commit
                        and read_pipeline_files() != files_before
                        and calkit.dvc.run_dvc_command(
                            ["commit", "--force", "--quiet"] + to_commit
                        )
                    ):
                        warn("Failed to record found inputs in dvc.lock")
            if res in (0, None):
                files_before = read_pipeline_files() if finds_paths else {}
                res = _run_dvc_repro(["repro"] + args)
            # A stage can still change the pipeline as it runs, e.g., one
            # finding inputs after another makes what it reads, so it's
            # compiled and run again until it doesn't
            n_passes = 1
            while finds_paths and not dry:
                ran_now, pass_start, command_failed = get_stages_run_since(
                    pass_start
                )
                # An input can be gone because the pipeline changed, e.g.,
                # one a file no longer lists, but a command that failed
                # would again
                if not ran_now or (res not in (0, None) and command_failed):
                    break
                try:
                    dvc_stages = compile_pipeline()
                except Exception as e:
                    typer.echo(f"Pipeline compilation failed: {e}", err=True)
                    failed = True
                    break
                if read_pipeline_files() == files_before:
                    break
                if n_passes >= MAX_RUN_PASSES:
                    warn(
                        f"The pipeline still changed after {n_passes} passes; "
                        "run it again"
                    )
                    break
                n_passes += 1
                step("Running updated pipeline", "🔁")
                files_before = read_pipeline_files()
                # Forcing was for one run of each stage, which they've had
                res = _run_dvc_repro(
                    ["repro"] + [a for a in args if a != "--force"]
                )
    finally:
        os.environ.pop("CALKIT_FORCE", None)
        os.environ.pop(RUN_INFO_ENV_VAR, None)
        dvc.stage.run._run = orig_run
    # Parse log to get timing and which stages ran
    with open(log_fpath, encoding="utf-8", errors="replace") as f:
        log_content = f.read()
        stage_run_info = _stage_run_info_from_log_content(
            log_content, run_finished=True
        )
    if res is None:
        # DVC's exit code was lost to a teardown failure; fall back to the log,
        # which records any stage that failed to reproduce.
        failed = failed or any(
            info.get("status") == "failed" for info in stage_run_info.values()
        )
    else:
        failed = failed or res != 0
    # Those whose inputs are detected again next time
    if not dry:

        def is_compiled(name: str) -> bool:
            project, bare = calkit.dvc.split_lock_stage_name(name)
            compiled = calkit.dvc.read_pipeline(project or ".") or {}
            return bare in (compiled.get("stages") or {})

        detect_again = {
            name
            for name in to_detect_again
            if stage_run_info.get(name, {}).get("status") != "completed"
        } | {
            calkit.pipeline.get_calkit_stage_name(name)
            + calkit.pipeline.DETECT_INPUTS_SUFFIX
            for name, info in stage_run_info.items()
            if info.get("status") == "failed"
        }
        detect_again = set(filter(is_compiled, detect_again))
        if detect_again != to_detect_again:
            with open(detect_again_path, "w", encoding="utf-8") as f:
                json.dump(sorted(detect_again), f)
    # A skip is only fine when the project says the stage can't run here and
    # nobody asked for it by name, or for every stage with --strict
    targeted = {t.split("@")[0] for t in targets or []}
    # Skipped as requested, so not reported with those that can't run here
    skipped_as_asked = [
        addressing
        for addressing, reason in skipped_stale.items()
        if reason == calkit.dvc.SKIP_REQUESTED
    ]
    for addressing in skipped_as_asked:
        del skipped_stale[addressing]
    for addressing, reason in skipped_stale.items():
        if (
            strict
            or addressing in gate_errors
            or calkit.pipeline.get_calkit_stage_name(addressing) in gate_errors
            or calkit.pipeline.get_calkit_stage_name(addressing) in targeted
        ):
            typer.echo(
                f"Stage '{addressing}' is out of date and couldn't run: "
                f"{reason}",
                err=True,
            )
            failed = True
        # One found stale only once the run was done was logged as skipped
        if addressing in stage_run_info:
            stage_run_info[addressing]["status"] = "gated"
    # Write what each stage printed back into any 'calkit output' blocks
    # in the Markdown that declared it
    try:
        md_changed_stages = _inject_markdown_stage_output(log_content)
    except Exception as e:
        warn(f"Failed to write stage output into markdown: {e}")
        md_changed_stages = []
    if md_changed_stages:
        # A stage depends on its output cache, which DVC hashed before the
        # stage ran. Now that the cache holds what the stage just printed,
        # record it in the lock, or the stage would read as stale and run
        # again just to arrive at the same place.
        res_commit = calkit.dvc.run_dvc_command(
            ["commit", "--force", "--quiet"] + md_changed_stages
        )
        if res_commit != 0:
            warn("Failed to record markdown output in dvc.lock")
    # ...and bring any values the Markdown shows into line with the
    # results files the stages produced
    try:
        _, md_value_errors = _inject_markdown_values()
    except Exception as e:
        md_value_errors = [str(e)]
    # Stale values in a document are a failure, not a warning
    for message in md_value_errors:
        typer.echo(
            f"Failed to write values into markdown: {message}", err=True
        )
    if md_value_errors:
        failed = True
    # Zip dvc-zip outputs for stages that actually ran
    if stage_run_info:
        from calkit.models.io import PathOutput
        from calkit.models.pipeline import Pipeline

        ck_info = calkit.load_calkit_info()
        pipeline_cfg = ck_info.get("pipeline", {})
        if pipeline_cfg:
            try:
                ck_pipeline = Pipeline.model_validate(pipeline_cfg)
                zip_input_paths = []
                for stage_name in stage_run_info:
                    stage = ck_pipeline.stages.get(stage_name)
                    if stage is None:
                        continue
                    for out in stage.outputs or []:
                        if (
                            isinstance(out, PathOutput)
                            and out.storage == "dvc-zip"
                        ):
                            zip_input_paths.append(out.path)
                if zip_input_paths:
                    calkit.dvc.zip.sync_some(
                        zip_input_paths, direction="to-zip"
                    )
            except Exception:
                # Fall back to syncing all zips if pipeline parsing fails
                calkit.dvc.zip.sync_all(direction="to-zip")
    # Close logger file handler to prevent permissions issues if deleting
    dvc.log.logger.removeHandler(file_handler)
    file_handler.close()
    # Get Git status after running
    git_changed_files_after = calkit.git.get_changed_files(repo=repo)
    git_staged_files_after = calkit.git.get_staged_files(repo=repo)
    git_untracked_files_after = calkit.git.get_untracked_files(repo=repo)
    # Get DVC status after running (see above for why only with --log)
    dvc_status_after = None
    dvc_data_status_after = None
    if dvc_repo is not None:
        dvc_status_after = dvc_repo.status()
        dvc_data_status_after = dvc_repo.data_status()
        dvc_data_status_after.pop("git", None)  # Remove git status
    # Save run information to a file
    if verbose:
        typer.echo("Saving run info")
    run_info = {
        "id": run_id,
        "system": system_info,
        "start_time": start_time.isoformat(),
        "end_time": calkit.utcnow(remove_tz=False).isoformat(),
        "targets": targets,
        "force": force,
        "dvc_args": args,
        "status": "failed" if failed else "completed",
        "stages": stage_run_info,
        "git_rev": git_rev,
        "git_branch": git_branch,
        "git_changed_files_before": git_changed_files_before,
        "git_staged_files_before": git_staged_files_before,
        "git_untracked_files_before": git_untracked_files_before,
        "git_changed_files_after": git_changed_files_after,
        "git_staged_files_after": git_staged_files_after,
        "git_untracked_files_after": git_untracked_files_after,
        "dvc_status_before": dvc_status_before,
        "dvc_data_status_before": dvc_data_status_before,
        "dvc_status_after": dvc_status_after,
        "dvc_data_status_after": dvc_data_status_after,
    }
    # Which environment each switch picked, so where results were made is
    # recorded even though nothing in the project says
    run_envs = markdown.ck_info.get("environments", {})
    switch_picks = {}
    for env_name, env in run_envs.items():
        if env.get("kind") == calkit.environments.SWITCH_KIND:
            try:
                switch_picks[env_name] = calkit.environments.resolve_switch(
                    env_name, run_envs
                )
            except ValueError:
                switch_picks[env_name] = None
    # Each stage's environment, and what the switches in it picked, with
    # Markdown blocks' stages among them
    run_stages = markdown.ck_info.get("pipeline", {}).get("stages", {})
    stage_envs = {
        n: str(
            (
                run_stages.get(calkit.pipeline.get_calkit_stage_name(n)) or {}
            ).get("environment")
            or ""
        )
        for n in stage_run_info
    }
    stage_switch_picks = {
        n: {
            part: switch_picks[part]
            for part in env.split(calkit.environments.COMPOSITE_ENV_SEP)
            if part in switch_picks
        }
        for n, env in stage_envs.items()
    }
    if skipped_stale:
        run_info["gated"] = skipped_stale
    if switch_picks:
        run_info["switches"] = switch_picks
        for stage_name, info in stage_run_info.items():
            if stage_switch_picks[stage_name]:
                info["switches"] = stage_switch_picks[stage_name]
    run_info_fname = run_fname_prefix + ".json"
    local_runs_dir = os.path.join(calkit.ensure_local_dir(), "runs")
    local_run_info_fpath = os.path.join(local_runs_dir, run_info_fname)
    os.makedirs(local_runs_dir, exist_ok=True)
    with open(local_run_info_fpath, "w") as f:
        json.dump(run_info, f, indent=2)
    # Only the local run history is capped. Run info written to the tracked
    # .calkit/runs with --log is version controlled---often deliberately, e.g.
    # to keep a record of CI runs---so pruning it would delete committed files.
    _prune_run_logs(
        local_runs_dir,
        keep=run_history_length,
        protect=run_info_fname,
        suffix=".json",
    )
    if save_logs:
        run_info_fpath = os.path.join(".calkit", "runs", run_info_fname)
        shutil.copy2(local_run_info_fpath, run_info_fpath)
        # Also keep the raw log in the tracked .calkit/logs directory
        saved_log_fpath = os.path.join(".calkit", "logs", log_fname)
        shutil.copy2(log_fpath, saved_log_fpath)
    # Record how each stage's outputs were made, kept with the project. Only
    # a completed stage replaces its entry: a skipped one still has the
    # outputs its entry describes, and a failed one left dvc.lock as it was.
    ran = [
        n
        for n, info in stage_run_info.items()
        if info.get("status") == "completed"
    ]
    written: list[str] = []
    if ran and not dry:
        # By the directory of the dvc.lock recording each stage, since a
        # subproject's runs are kept with it. This project's too, for the
        # records it holds of a subproject's from before.
        stage_runs: dict[str | None, dict] = {}
        for lock_dir in {None} | {
            calkit.dvc.split_lock_stage_name(n)[0] for n in ran
        }:
            try:
                stage_runs[lock_dir] = calkit.read_stage_runs(lock_dir)
            except json.JSONDecodeError:
                stage_runs[lock_dir] = {}
        # By machine env, where None is this machine; a remote machine's
        # properties were already read once this run
        machine_info: dict[str, dict | None] = {}
        # By directory, for a subproject's stages
        lock_stages: dict[str | None, dict] = {}
        # Each app's version, read once for all the stages requiring it,
        # except one not read before, which may have been installed since
        app_versions = {k: v for k, v in system_info.items() if v is not None}
        # The commit the run started from, which the results' commit will
        # follow, and whether it was all there was
        git_dirty = bool(
            git_changed_files_before
            or git_staged_files_before
            or git_untracked_files_before
        )
        for stage_name in ran:
            env_name = stage_envs[stage_name]
            picks = stage_switch_picks[stage_name]
            entry: dict[str, Any] = {
                "start_time": stage_run_info[stage_name].get("start_time"),
                "end_time": stage_run_info[stage_name].get("end_time"),
            }
            if picks:
                entry["environment"] = {
                    "name": env_name,
                    "switch": picks.get(env_name, picks),
                }
            elif env_name:
                entry["environment"] = env_name
            entry["git_rev"] = git_rev
            entry["git_dirty"] = git_dirty
            # What dvc.lock records the stage ran and made, so an entry it
            # got some other way, e.g., 'dvc commit', can be told apart
            lock_dir, lock_name = calkit.dvc.split_lock_stage_name(stage_name)
            if lock_dir not in lock_stages:
                lock_stages[lock_dir] = calkit.dvc.read_lock_stages(lock_dir)
            if isinstance(lock_stages[lock_dir].get(lock_name), dict):
                entry["dvc_lock_hash"] = calkit.dvc.stage_lock_hash(
                    lock_stages[lock_dir][lock_name]
                )
            entry["calkit_version"] = system_info.get("calkit_version")
            if system_info.get("calkit_git_rev"):
                entry["calkit_git_rev"] = system_info["calkit_git_rev"]
            # The machine is the outer env's, as picked
            outer = env_name.split(calkit.environments.COMPOSITE_ENV_SEP)[0]
            outer = switch_picks.get(outer) or outer
            if outer not in machine_info:
                outer_env = calkit.environments.get_env(outer, run_envs) or {}
                try:
                    machine_info[outer] = (
                        calkit.environments.picked_machine_info(
                            outer,
                            outer_env,
                            ck_info,
                            lock=outer_env.get("lock"),
                        )
                    )
                except Exception as e:
                    warn(
                        "Couldn't read the properties of the machine "
                        f"'{outer}' to record them: {e}"
                    )
                    machine_info[outer] = {}
            props = machine_info[outer]
            if props is None:
                props = system_info
            if props:
                entry["system"] = {
                    k: props.get(k) for k in STAGE_RUN_SYSTEM_PROPERTIES
                }
                if isinstance(props.get("memory_gb"), (int, float)):
                    entry["system"]["memory_gb"] = round(props["memory_gb"], 1)
            # What it found for each requirement, and the versions of apps it
            # runs without declaring them, read here, so only for a run on
            # this machine
            # Detecting a stage's inputs doesn't need what running it does.
            base_name = calkit.pipeline.get_calkit_stage_name(lock_name)
            ck_stage = (
                run_stages.get(base_name)
                if lock_dir is None
                and machine_info[outer] is None
                and lock_name
                != base_name + calkit.pipeline.DETECT_INPUTS_SUFFIX
                else None
            )
            if isinstance(ck_stage, dict):
                import calkit.requirements
                from calkit.install import NAME_ALIASES
                from calkit.models.pipeline import Pipeline

                item = ck_stage
                try:
                    items = calkit.pipeline.get_stage_items(
                        base_name, ck_stage, params=ck_info.get("parameters")
                    )
                    item = items.get(
                        calkit.pipeline.get_shown_stage_name(lock_name)
                    ) or items.get(base_name, ck_stage)
                    reqs = calkit.pipeline.get_stage_requirements(
                        item, run_envs, picks
                    )
                except Exception as e:
                    warn(f"Couldn't read {stage_name}'s requirements: {e}")
                    reqs = []
                try:
                    # In the item's environment, if it depends on its values
                    model = Pipeline.model_validate(
                        {
                            "stages": {
                                base_name: ck_stage
                                | {
                                    k: v
                                    for k, v in item.items()
                                    if k == "environment"
                                }
                            }
                        }
                    ).stages[base_name]
                    undeclared = model.get_app_versions()
                except Exception as e:
                    warn(f"Couldn't read what {stage_name} records: {e}")
                    undeclared = {}
                for req in reqs:
                    binary = NAME_ALIASES.get(req["name"], req["name"])
                    version_key = f"{binary.lower()}_version"
                    if (
                        req["kind"] == "app"
                        and binary != "calkit"
                        and version_key not in app_versions
                    ):
                        app_versions[version_key] = calkit.get_dep_version(
                            binary
                        )
                found = calkit.requirements.get_found_values(
                    reqs, app_versions
                )
                undeclared = {
                    name: version
                    for name, version in undeclared.items()
                    if version is not None
                }
                if undeclared:
                    found["apps"] = undeclared | found.get("apps", {})
                if found:
                    entry["requirements"] = found
            stage_runs[lock_dir][lock_name] = entry
            # Replacing a record made from here, from before a subproject's
            # were kept with it
            if lock_dir is not None:
                for key in list(stage_runs[None]):
                    if calkit.dvc.split_lock_stage_name(key) == (
                        lock_dir,
                        lock_name,
                    ):
                        del stage_runs[None][key]
        for lock_dir, runs in stage_runs.items():
            fpath = os.path.join(lock_dir or "", STAGE_RUNS_FPATH)
            if not runs and not os.path.exists(fpath):
                continue
            os.makedirs(os.path.dirname(fpath), exist_ok=True)
            # Sorted so runs on different machines merge cleanly, and with
            # LF endings, as Calkit pins its own files to, since on Windows
            # open() writes CRLF
            with open(fpath, "w", encoding="utf-8", newline="\n") as f:
                json.dump(dict(sorted(runs.items())), f, indent=2)
                f.write("\n")
            written.append(fpath)
    # The private log under .calkit/local/logs is retained either way so the
    # last run's status stays inspectable; it is gitignored.
    os.environ.pop("CALKIT_PIPELINE_RUNNING", None)
    # A subproject's record is staged with this project's files, since
    # whether to stage them is this project's setting
    calkit.environments.stage_calkit_files(
        extra_paths=[p for p in written if p != STAGE_RUNS_FPATH]
    )
    # The outputs stored in Git of the stages that ran are staged too, since
    # dvc.lock records their hashes, along with any files Git ignores in
    # them, which would otherwise be in neither Git nor DVC, leaving the
    # output modified in a clone and its stage stale
    # As DVC names them from here, e.g., 'sub/dvc.yaml:stage'
    ran_names = {n.replace("\\", "/") for n in ran if n is not None}
    if ran_names and not dry:
        try:
            _store_git_outputs(repo, ran_names)
            # What .dvcignore excludes decides the hashes dvc.lock records
            if ignore_files_before is not None:
                for message in calkit.git.stage_gitignores(
                    repo,
                    ignore_files_before,
                    fnames=(".gitignore", ".dvcignore"),
                ):
                    warn(message)
        except Exception as e:
            warn(f"Couldn't check where the stages' outputs are stored: {e}")
    # When each Google file was last edited, which its export stage depends
    # on, so dvc.lock's hashes for them match what's committed
    if not dry and _has_google_stages(ck_info):
        try:
            if calkit.dvc.autostage_enabled():
                edit_time_dirs = [
                    path
                    for wdir, _ in calkit.iter_projects(ck_info=ck_info)
                    if os.path.isdir(
                        path := os.path.join(wdir, ".calkit", "google")
                    )
                ]
                if edit_time_dirs:
                    repo.git.add(["-A", "--", *edit_time_dirs])
        except Exception as e:
            warn(f"Failed to stage when Google files were last edited: {e}")
    # Matplotlib only logs a font it can't find, and draws with another
    for stage_name, messages in _get_matplotlib_font_warnings_by_stage(
        log_content
    ).items():
        warn(
            f"Matplotlib in stage '{stage_name}' used a fallback font, "
            "so its figures can look different on another machine: "
            f"{'; '.join(messages)}; see {MPL_FONTS_DOCS_URL}"
        )
    for addressing in skipped_as_asked:
        typer.echo(f"Skipped out-of-date stage '{addressing}' as requested")
    if failed:
        try:
            calkit.dvc.restore_output_ignores()
        except Exception as e:
            warn(f"Failed to re-ignore pipeline outputs: {e}")
        warn_app_control(output=log_content)
        raise_error("Pipeline failed")
    elif skipped_stale:
        for addressing, reason in skipped_stale.items():
            warn(
                f"Stage '{addressing}' is out of date but can't run on this "
                f"machine: {reason}"
            )
        calkit.echo(
            f"Pipeline completed, skipping {len(skipped_stale)} out-of-date "
            "stage(s) that can't run on this machine ⚠️"
        )
    else:
        calkit.echo("Pipeline completed successfully ✅")
    if save_after_run or save_message is not None:
        if save_message is None:
            save_message = "Run pipeline"
        if not quiet:
            typer.echo("Saving the project after successful run")
        try:
            save(save_all=True, message=save_message, no_push=no_push)
        except typer.Exit as e:
            # Nothing new to save still leaves Overleaf to sync
            if e.exit_code != 0:
                raise
    # If specified, perform final Overleaf sync
    if sync_overleaf:
        overleaf_sync(
            verbose=verbose,
            no_commit=False,
            no_push=not save_after_run,
            no_build=True,
        )
    return {"dvc_stages": dvc_stages, "stage_run_info": stage_run_info}


@app.command(name="manual-step", help="Execute a manual step.")
def manual_step(
    message: Annotated[
        str,
        typer.Option(
            "--message",
            "-m",
            help="Message to display as a prompt.",
        ),
    ],
    cmd: Annotated[
        str | None, typer.Option("--cmd", help="Command to run.")
    ] = None,
    app: Annotated[
        str | None,
        typer.Option("--app", help="App to open, e.g., 'Inkscape'."),
    ] = None,
    open_path: Annotated[
        str | None,
        typer.Option("--open", help="File to open with the app."),
    ] = None,
    outputs: Annotated[
        list[str],
        typer.Option(
            "--output",
            "-o",
            help=(
                "File the step writes, which must change for it to be "
                "considered done."
            ),
        ),
    ] = [],
    show_stdout: Annotated[
        bool, typer.Option("--show-stdout", help="Show stdout.")
    ] = False,
    show_stderr: Annotated[
        bool, typer.Option("--show-stderr", help="Show stderr.")
    ] = False,
) -> None:
    import textwrap

    from calkit.provenance import hash_path

    def ask() -> str:
        # Windows calls an empty stdin a terminal, so its end says so too
        try:
            return input()
        except EOFError:
            raise_error(
                f"Needs a manual step, with nobody here to do it: {message}"
            )

    # Waiting for someone who isn't there would hang, e.g., in CI
    if not sys.stdin.isatty():
        raise_error(
            f"Needs a manual step, with nobody here to do it: {message}"
        )
    # The app is named rather than left to the default for the file, which
    # differs between machines, e.g., Illustrator rather than Inkscape
    if open_path is not None and app is None:
        raise_error("Name the app to open it with, with --app")
    if open_path is not None and not os.path.exists(open_path):
        raise_error(f"{open_path} doesn't exist")
    before = {path: hash_path(path) for path in outputs}
    if app is not None:
        args = [] if open_path is None else [open_path]
        typer.echo(f"Opening {open_path or app} with {app}")
        # macOS finds apps by name wherever they're installed
        exe = shutil.which(app) or shutil.which(app.lower())
        opened = False
        if sys.platform == "darwin":
            opened = (
                subprocess.run(
                    ["open", "-a", app, *args], capture_output=True
                ).returncode
                == 0
            )
        elif exe is not None:
            subprocess.Popen(
                [exe, *args],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            opened = True
        if not opened:
            warn(f"Can't find {app} here; open it yourself")
    if cmd is not None:
        typer.echo(f"Running command: {cmd}")
        subprocess.Popen(
            cmd,
            stderr=subprocess.PIPE if not show_stderr else None,
            stdout=subprocess.PIPE if not show_stdout else None,
            shell=True,
        )
    # Each prompt ends its line, since 'calkit run' passes stage output on
    # a line at a time, so a prompt waiting on its line wouldn't show
    while True:
        prompt = f"{message.rstrip('.')}. Press Enter when done."
        # Paths aren't split, so they can still be copied
        print(
            textwrap.fill(
                prompt,
                width=80,
                break_long_words=False,
                break_on_hyphens=False,
            ),
            flush=True,
        )
        ask()
        missing = [path for path in outputs if not os.path.exists(path)]
        if missing:
            typer.echo(f"Not there yet: {', '.join(missing)}")
            continue
        # Unchanged is fine when it was already done, but is asked about,
        # since otherwise it's an old output recorded as a new one
        unchanged = [
            path for path in outputs if hash_path(path) == before[path]
        ]
        if unchanged:
            print(
                f"Unchanged: {', '.join(unchanged)}. Keep as is? [y/N]",
                flush=True,
            )
            if ask().strip().lower() not in ("y", "yes"):
                continue
        break
    typer.echo("Done")


def _env_prefix_exists(env: dict, envs: dict, env_name: str) -> bool:
    """Check that a venv-like environment's prefix exists on disk.

    The environment check cache only hashes a prefix that's pinned in
    ``calkit.yaml``, so a virtual environment living at its default location
    could have been deleted since the last check without invalidating the
    cache, in which case it still needs to be rebuilt.
    """
    if env.get("kind") not in ["uv-venv", "venv"]:
        return True
    if env.get("prefix") or "path" not in env:
        return True
    prefix = calkit.environments.get_default_venv_prefix(
        envs, env["path"], env_name
    )
    return os.path.isdir(prefix)


@app.command(
    name="xenv|runenv",
    help="Execute a command in an environment.",
    context_settings={"ignore_unknown_options": True},
)
def run_in_env(
    cmd: Annotated[
        list[str], typer.Argument(help="Command to run in the environment.")
    ],
    env_name: Annotated[
        str | None,
        typer.Option(
            "--name",
            "-n",
            help=(
                "Environment name in which to run. "
                "Only necessary if there are multiple in this project and "
                "path is not provided."
            ),
        ),
    ] = None,
    env_path: Annotated[
        str | None,
        typer.Option(
            "--env-path",
            "-p",
            help=(
                "Path of spec of environment in which to run. "
                "Will be added to the project if it doesn't exist."
            ),
        ),
    ] = None,
    wdir: Annotated[
        str | None,
        typer.Option(
            "--wdir",
            help=(
                "Directory to run the command in (default: current). The "
                "environment is always the nearest calkit.yaml's."
            ),
        ),
    ] = None,
    no_check: Annotated[
        bool,
        typer.Option(
            "--no-check",
            help="Don't check the environment is valid before running in it.",
        ),
    ] = False,
    relaxed_check: Annotated[
        bool,
        typer.Option(
            "--relaxed",
            help="Check the environment in a relaxed way, if applicable.",
        ),
    ] = False,
    setup_cmds: Annotated[
        list[str],
        typer.Option(
            "--setup",
            help=(
                "Shell command to run before the command, in the same "
                "shell (repeat for multiple). A pipeline stage gets these "
                "from its own 'setup' and its environment's "
                "'default_setup', already combined when the pipeline is "
                "compiled."
            ),
        ),
    ] = [],
    setup_file: Annotated[
        str | None,
        typer.Option(
            "--setup-file",
            help=(
                "Path to a JSON list of setup commands, used instead of "
                "--setup. This is what a compiled pipeline stage carries, "
                "since a path survives being parsed by cmd.exe on Windows "
                "and by a POSIX shell elsewhere, and quoted commands "
                "don't."
            ),
        ),
    ] = None,
    env_var: Annotated[
        list[str],
        typer.Option(
            "--env-var",
            help=(
                "Environmental variable to set for the command, as "
                "KEY=VALUE. Can be given multiple times. Set in the "
                "process the command runs in, and passed into a container "
                "for an environment that runs in one."
            ),
        ),
    ] = [],
    verbose: Annotated[
        bool, typer.Option("--verbose", "-v", help="Print verbose output.")
    ] = False,
) -> None:
    from calkit.environments import (
        env_from_name_and_or_path,
        get_env_lock_fpath,
    )

    # From a directory inside a project, e.g., a stage's wdir, which DVC
    # runs its command from, the environment is the nearest calkit.yaml's,
    # so it's resolved and checked from the project's directory, and the
    # command runs here
    orig_dir = os.getcwd()
    project_dir = orig_dir
    while not os.path.isfile(os.path.join(project_dir, "calkit.yaml")):
        parent_dir = os.path.dirname(project_dir)
        if parent_dir == project_dir:
            project_dir = orig_dir
            break
        project_dir = parent_dir
    if project_dir != orig_dir:
        # Paths given relative to here, relative to the project instead
        rel_path = os.path.relpath(orig_dir, project_dir)
        os.chdir(project_dir)
        try:
            run_in_env(
                cmd=cmd,
                env_name=env_name,
                env_path=(
                    None
                    if env_path is None
                    else os.path.normpath(os.path.join(rel_path, env_path))
                ),
                # POSIX, since Docker and remote workspaces join it so
                wdir=Path(
                    os.path.normpath(os.path.join(rel_path, wdir or "."))
                ).as_posix(),
                no_check=no_check,
                relaxed_check=relaxed_check,
                setup_cmds=setup_cmds,
                setup_file=(
                    None
                    if setup_file is None
                    else os.path.normpath(os.path.join(rel_path, setup_file))
                ),
                env_var=env_var,
                verbose=verbose,
            )
        finally:
            os.chdir(orig_dir)
        return
    load_dotenv(verbose=verbose)
    ck_info = calkit.load_calkit_info()
    calkit.set_env_vars(ck_info=ck_info)
    try:
        res = env_from_name_and_or_path(
            name=env_name, path=env_path, ck_info=ck_info
        )
    except Exception as e:
        raise_error(f"Failed to determine environment: {e}")
    envs = ck_info.get("environments", {})
    if not res.exists:
        envs[res.name] = res.env
        ck_info["environments"] = envs
        with open("calkit.yaml", "w") as f:
            calkit.ryaml.dump(ck_info, f)
    env_name = res.name
    env = res.env
    try:
        calkit.environments.get_guest_envs(env_name, env, envs)
    except ValueError as e:
        raise_error(str(e))
    if env.get("kind") == calkit.environments.SWITCH_KIND:
        from calkit.cli.scheduler import _gate_switch_machine_lock

        try:
            picked = calkit.environments.resolve_switch(env_name, envs)
        except ValueError as e:
            raise_error(str(e))
        if picked is None:
            raise_error(
                calkit.environments.describe_switch_no_match(env_name, env)
            )
        _gate_switch_machine_lock(env_name, env, picked, envs, ck_info)
        if verbose:
            typer.echo(f"Environment '{env_name}' picks '{picked}' here")
        env_name, env = (
            picked,
            (calkit.environments.get_env(picked, envs) or {}),
        )
    # Only a system env runs setup commands here; a scheduler env's go
    # through 'calkit scheduler batch', and the other kinds hand the
    # command to a runtime with no shell of its own to prepare. Refused
    # rather than dropped, since a stage whose setup silently never ran is
    # a stage that ran against the wrong toolchain.
    if setup_file is not None:
        if setup_cmds:
            raise_error("Give --setup or --setup-file, not both")
        try:
            with open(setup_file) as f:
                setup_cmds = json.load(f)
        except (OSError, ValueError) as e:
            raise_error(
                f"Could not read setup commands from {setup_file}: {e}"
            )
    if setup_cmds and env.get("kind") != "system":
        raise_error(
            "--setup only applies to a 'system' environment, and "
            f"'{env_name}' is of kind '{env.get('kind')}'"
        )
    # Set here rather than per kind: a container is handed them below,
    # and everything else runs as a child of this process
    extra_env_vars = {}
    for item in env_var:
        key, sep, value = item.partition("=")
        if not sep or not key:
            raise_error(f"Invalid --env-var '{item}'; write it as KEY=VALUE")
        extra_env_vars[key] = value
        os.environ[key] = value
    # Matplotlib puts the time in PDFs otherwise, so reruns would differ
    if cmd and re.fullmatch(
        r"python(\d+(\.\d+)?)?|py",
        os.path.basename(cmd[0]).lower().removesuffix(".exe"),
    ):
        date_env_vars = calkit.core.get_output_date_env_vars()
        extra_env_vars |= date_env_vars
        os.environ.update(date_env_vars)
    # Environments composed into this one with 'with' put their programs on
    # PATH for its command, which gets them rather than this process, since
    # it may be a long-lived one, e.g., Jupyter's. What the project and
    # --env-var set wins.
    try:
        run_env_vars = calkit.environments.get_composed_env_vars(
            env_name,
            env,
            envs,
            keep=[
                *(ck_info.get("env_vars") or {}),
                *dotenv.dotenv_values(".env"),
                *extra_env_vars,
            ],
            verbose=verbose,
        )
    except (ValueError, RuntimeError, OSError) as e:
        raise_error(str(e))

    def _with_system_env_setup(shell_cmd: str) -> list[str] | None:
        """Chain the setup commands before a stage's command.

        The setup commands and the stage share one shell, so a variable the
        setup sets or a function it defines is in scope for the stage,
        exported or not -- only a child process needs that. What to run is
        decided before this point: a pipeline stage arrives with its own
        ``setup`` and its environment's ``default_setup`` already combined
        by the compiler, so this just runs what it was given. The chain
        runs in the environment's shell (bash by default) rather than the
        platform's, since ``source`` is a bashism and sourcing a setup
        script is the case this exists for.

        Returns the invocation as a program and its arguments, or None
        when there is nothing to set up. Left as a list rather than a
        string so the caller decides how to quote it: over SSH the far end
        is a POSIX shell, but locally on Windows it would be cmd.exe, which
        reads single quotes as ordinary characters.
        """
        setup = [c for c in setup_cmds if c.strip()]
        if not setup:
            return None
        chained = " && ".join([*setup, shell_cmd])
        return [
            env.get("shell", calkit.environments.SYSTEM_ENV_DEFAULT_SHELL),
            "-c",
            chained,
        ]

    # Detected by now, which mypy loses track of through the call above
    assert env_name is not None
    detected_env_name = env_name

    def save_env_check_cache() -> None:
        """Record a successful check so repeat calls can skip it."""
        try:
            calkit.environments.save_cache(
                env_name=detected_env_name, env=env, success=True
            )
        except Exception as e:
            if verbose:
                typer.echo(f"Failed to save environment check cache: {e}")

    # This command is typically called once per pipeline stage, so checking
    # the environment every time is wasteful, and on Windows can fail
    # outright, e.g., if a package installed into the environment provides
    # the executable that's currently running. Consult the same cache
    # ``calkit run`` uses and only check if something relevant has changed.
    if (
        not no_check
        and env["kind"] not in calkit.environments.KINDS_NO_CHECK
        and calkit.environments.cacheable(env)
        and calkit.environments.check_cache(env_name=env_name, env=env)
        and _env_prefix_exists(env=env, envs=envs, env_name=env_name)
    ):
        if verbose:
            typer.echo(
                f"Skipping check for environment '{env_name}' since it was "
                "recently checked and nothing has changed"
            )
        no_check = True

    def checking() -> contextlib.AbstractContextManager:
        # On a terminal, what the tools print is only shown if it fails
        return calkit.progress.spinner(
            f"Checking environment '{env_name}'",
            label=env_name,
            show=not verbose,
        )

    if env["kind"] == "docker":
        from calkit.environments import docker as env_docker

        if not no_check:
            with checking():
                env_docker.check(env_name, env, verbose=verbose)
                save_env_check_cache()
        env_docker.run(
            env_name,
            env,
            cmd,
            wdir=wdir,
            env_vars=extra_env_vars,
            verbose=verbose,
        )
    elif env["kind"] == "conda":
        with open(env["path"]) as f:
            conda_env = calkit.ryaml.load(f)
        if not no_check:
            with checking():
                check_conda_env(
                    env_fpath=env["path"],
                    output_fpath=get_env_lock_fpath(
                        env=env, env_name=env_name, as_posix=False
                    ),
                    relaxed=relaxed_check,
                    quiet=not verbose,
                    prefix=env.get("prefix"),
                )
                save_env_check_cache()
        # Where the environment is kept can be set in either calkit.yaml or
        # the spec
        prefix = env.get("prefix") or conda_env.get("prefix")
        # Conda is often not on the PATH (especially on Windows), so search
        # typical install locations rather than relying on the bare name,
        # which would fail with a confusing FileNotFoundError traceback.
        conda_exe = calkit.conda.find_conda_exe()
        if conda_exe is None:
            raise_error(
                "Cannot find Conda executable; "
                "ensure Conda is installed and on the PATH"
            )
        conda_cmd = [conda_exe, "run"]
        if prefix is not None:
            conda_cmd += ["--prefix", os.path.abspath(prefix)]
            env_prefix = os.path.abspath(prefix)
        else:
            conda_cmd += ["-n", conda_env["name"]]
            env_prefix = calkit.conda.find_named_env_prefix(
                conda_env["name"], conda_exe
            )
        cmd = conda_cmd + cmd
        # Activating an environment while Conda's base is on PATH swaps it in
        # at base's position rather than putting it first, so anything
        # earlier on PATH, e.g., a Quarto or Python installed with Homebrew
        # or Pixi, would win over the environment's own
        bin_dirs = []
        if env_prefix is not None:
            bin_dirs = (
                [env_prefix, os.path.join(env_prefix, "Library", "bin")]
                + [os.path.join(env_prefix, "Scripts")]
                if sys.platform == "win32"
                else [os.path.join(env_prefix, "bin")]
            )
        bin_dirs = [d for d in bin_dirs if os.path.isdir(d)]
        if bin_dirs:
            run_env_vars = dict(
                run_env_vars if run_env_vars is not None else os.environ
            )
            run_env_vars["PATH"] = os.pathsep.join(
                bin_dirs + [run_env_vars.get("PATH", "")]
            )
        if verbose:
            typer.echo(f"Running command: {cmd}")
        try:
            subprocess.check_call(cmd, cwd=wdir, env=run_env_vars)
        except subprocess.CalledProcessError as e:
            warn_app_control(returncode=e.returncode)
            raise_error("Failed to run in Conda environment")
    elif env["kind"] == "pixi":
        env_cmd = []
        if "name" in env:
            env_cmd += ["--environment", env["name"]]
        env_path = env.get("path")
        # Named whenever it doesn't run beside it, so Pixi finds it
        if env_path and (os.path.dirname(env_path) or wdir):
            env_cmd += ["--manifest-path", os.path.abspath(env_path)]
        cmd = ["pixi", "run"] + env_cmd + cmd
        if verbose:
            typer.echo(f"Running command: {cmd}")
        try:
            subprocess.check_call(cmd, cwd=wdir, env=run_env_vars)
        except subprocess.CalledProcessError as e:
            warn_app_control(returncode=e.returncode)
            raise_error("Failed to run in Pixi environment")
    elif env["kind"] == "uv":
        env_dir = os.path.dirname(os.path.abspath(env["path"]))
        try:
            extras = calkit.environments.get_uv_extras(env)
        except ValueError as e:
            raise_error(str(e))
        cmd = (
            ["uv", "run", "--project", env_dir]
            + [arg for extra in extras for arg in ("--extra", extra)]
            + cmd
        )
        if verbose:
            typer.echo(f"Running command: {cmd}")
        try:
            subprocess.check_call(cmd, cwd=wdir, env=run_env_vars)
        except subprocess.CalledProcessError as e:
            warn_app_control(returncode=e.returncode)
            raise_error("Failed to run in uv environment")
    elif env["kind"] in ("npm", "bun"):
        from calkit.environments import javascript

        if not no_check:
            with checking():
                try:
                    javascript.check(env_name, env, verbose=verbose)
                except RuntimeError as e:
                    raise_error(str(e))
                save_env_check_cache()
        run_env_vars = javascript.get_run_env_vars(env, env_vars=run_env_vars)
        # Windows looks programs up on this process's PATH, and only runs a
        # package's .cmd by its full name
        if exe := shutil.which(cmd[0], path=run_env_vars["PATH"]):
            cmd = [exe] + cmd[1:]
        if verbose:
            typer.echo(f"Running command: {cmd}")
        try:
            if cmd[0].lower().endswith((".cmd", ".bat")):
                subprocess.check_call(
                    javascript.get_cmd_exe_line(cmd),
                    cwd=wdir,
                    env=run_env_vars,
                )
            else:
                subprocess.check_call(cmd, cwd=wdir, env=run_env_vars)
        except subprocess.CalledProcessError as e:
            warn_app_control(returncode=e.returncode)
            raise_error(f"Failed to run in {env['kind']} environment")
    elif (kind := env["kind"]) in ["uv-venv", "venv"]:
        if "path" not in env:
            raise_error("venv environments require a path")
        path = env["path"]
        # Resolve the prefix on the fly if it isn't pinned in calkit.yaml
        prefix = env.get("prefix")
        if prefix is None:
            prefix = calkit.environments.get_default_venv_prefix(
                envs, path, env_name
            )
        shell_cmd = _to_shell_cmd(cmd)
        # Found from wherever it runs
        activate_cmd = calkit.environments.get_venv_activate_cmd(
            os.path.abspath(prefix) if wdir else prefix
        )
        if verbose:
            typer.echo(f"Raw command: {cmd}")
            typer.echo(f"Shell command: {shell_cmd}")
        # Check environment
        if not no_check:
            with checking():
                check_venv(
                    path=path,
                    prefix=prefix,
                    use_uv=kind == "uv-venv",
                    python=env.get("python"),
                    lock_fpath=get_env_lock_fpath(
                        env=env, env_name=env_name, as_posix=False
                    ),
                    quiet=True,
                    verbose=verbose,
                )
                save_env_check_cache()
        # Now run the command
        cmd = f"{activate_cmd} && {shell_cmd} && deactivate"  # type: ignore
        if verbose:
            typer.echo(f"Running command: {cmd}")
        try:
            subprocess.check_call(cmd, shell=True, cwd=wdir, env=run_env_vars)
        except subprocess.CalledProcessError as e:
            warn_app_control(returncode=e.returncode)
            raise_error(f"Failed to run in {kind}")
    elif env["kind"] == "julia":
        if not no_check:
            with checking():
                check_environment(env_name=env_name, verbose=verbose)
                save_env_check_cache()
        env_path = env.get("path")
        if env_path is None:
            raise_error(
                "Julia environments require a path pointing to Project.toml"
            )
        assert isinstance(env_path, str)
        julia_version = env.get("julia")
        env_fname = os.path.basename(env_path)
        if not env_fname == "Project.toml":
            raise_error(
                "Julia environments require a path pointing to Project.toml"
            )
        env_dir = os.path.dirname(env_path)
        if not env_dir:
            env_dir = "."
        # If command starts with 'julia', remove it since we are already
        # calling julia
        if cmd[0] == "julia":
            cmd = cmd[1:]
        # If there are any --project= args, remove them since we are already
        # specifying the project
        cmd = [arg for arg in cmd if not arg.startswith("--project=")]
        julia_cmd = [
            calkit.julia.get_julia_exe(),
            f"+{julia_version}",
            "--project=" + (os.path.abspath(env_dir) if wdir else env_dir),
        ] + cmd
        try:
            julia_cmd = calkit.julia.check_version_in_command(julia_cmd)
        except Exception as e:
            raise_error(f"Failed to check Julia version: {e}")
        julia_cmd = calkit.julia.ensure_startup_file_disabled_in_command(
            julia_cmd
        )
        if verbose:
            typer.echo(f"Running command: {julia_cmd}")
        try:
            subprocess.check_call(
                julia_cmd,
                cwd=wdir,
                env=(run_env_vars or os.environ.copy())
                | {"JULIA_LOAD_PATH": calkit.julia.load_path()},
            )
        except subprocess.CalledProcessError:
            raise_error("Failed to run in julia environment")
    elif env["kind"] == "system" and not calkit.environments.env_is_local(
        {"host": "localhost", **env}
    ):
        # A system env on another machine. The project needs a workspace
        # there to run in, and that workspace has to hold exactly what the
        # stage would see here -- including edits that were never committed,
        # since running something other than what is on screen is the whole
        # problem this transfer exists to avoid.
        import calkit.workspace as workspace

        try:
            ws = workspace.Workspace.from_env(
                env=env,
                env_name=env_name,
                ck_info=ck_info,
            )
            # The default workspace lives under the connecting user's home,
            # which only that machine can resolve
            ws = workspace.resolve_wdir(ws, verbose=verbose)
        except (ValueError, subprocess.CalledProcessError) as e:
            raise_error(str(e))
        # Checked here for the same reason the local branch checks: an
        # environment that has never been set up should say so before a
        # command is dispatched to it, and a 'lock' should be recorded from
        # the machine that is about to run the stage. Compiled pipeline
        # commands pass --no-check, having already done this once up front.
        if not no_check:
            with checking():
                check_environment(env_name=env_name, verbose=verbose)
                save_env_check_cache()
        # Gated like the local branch, using the far end's properties. Its
        # shell is recorded by the check, with nothing to compare here.
        if env.get("lock"):
            try:
                mismatch = calkit.environments.gate_system_env_lock(
                    env_name,
                    env,
                    system_info=workspace.remote_system_info(
                        ws,
                        apps=calkit.environments.lock_app_names(
                            env.get("lock")
                        ),
                    ),
                )
            except (ValueError, subprocess.CalledProcessError) as e:
                raise_error(str(e))
            if mismatch:
                raise_error(
                    calkit.environments.describe_system_env_lock_mismatch(
                        env_name, mismatch
                    )
                )
        repo = calkit.git.get_repo()
        remote_shell_cmd = _to_shell_cmd(
            calkit.environments.check_inner_env_there(cmd)
        )
        if (
            setup_argv := _with_system_env_setup(remote_shell_cmd)
        ) is not None:
            remote_shell_cmd = shlex.join(setup_argv)
        try:
            workspace.run_in_workspace(
                workspace=ws,
                command=remote_shell_cmd,
                job_key=f"{env_name}::{remote_shell_cmd}",
                label=env_name,
                wdir=wdir,
                repo=repo,
                echo=typer.echo,
                verbose=verbose,
            )
        except (ValueError, subprocess.CalledProcessError) as e:
            raise_error(str(e))
    elif env["kind"] == "renv":
        from calkit.cli.check import check_renv
        from calkit.environments.renv import (
            describe_missing_r,
            find_rscript,
        )

        env_path = env.get("path")
        if env_path is None:
            raise_error("renv environments require a path to DESCRIPTION")
        assert isinstance(env_path, str)
        if not no_check:
            with checking():
                check_renv(
                    env_path=env_path, verbose=verbose, r_version=env.get("r")
                )
                save_env_check_cache()
        # For renv, we need to run from the renv project directory so renv
        # properly initializes the library, but the script needs to run
        # from its original working directory
        # We set RENV_PROJECT to tell renv where to find its configuration,
        # then create a wrapper command that changes directory before sourcing
        # the script
        env_dir = os.path.dirname(os.path.abspath(env_path))
        if not env_dir:
            env_dir = "."
        abs_wdir = os.path.abspath(wdir) if wdir else os.getcwd()
        env_vars = run_env_vars or os.environ.copy()
        env_vars["RENV_PROJECT"] = env_dir
        # Run with the R the environment needs, including what it runs
        rscript = find_rscript(env_dir, env.get("r"))
        if rscript is None:
            raise_error(describe_missing_r(env_dir, env.get("r")))
        if rscript != shutil.which("Rscript"):
            env_vars["PATH"] = os.pathsep.join(
                [os.path.dirname(rscript), env_vars.get("PATH", "")]
            )
        # Check if the first argument is an R script, rather than an option,
        # e.g., -e
        if (
            cmd
            and cmd[0] == "Rscript"
            and len(cmd) > 1
            and not cmd[1].startswith("-")
        ):
            script_path = cmd[1]
            script_abspath = os.path.abspath(
                os.path.join(abs_wdir, script_path)
            )
            # Use -e to inline the setwd + source command instead of a temp
            # file
            # Properly escape paths for R string literals (backslash and quote
            # escaping)
            escaped_wdir = abs_wdir.replace("\\", "\\\\").replace('"', '\\"')
            escaped_script = script_abspath.replace("\\", "\\\\").replace(
                '"', '\\"'
            )
            wrapper_cmd = (
                f'setwd("{escaped_wdir}"); source("{escaped_script}")'
            )
            cmd = ["Rscript", "-e", wrapper_cmd] + cmd[2:]
        # Windows looks programs up on this process's PATH, not the one given
        if cmd and cmd[0] == "Rscript":
            cmd[0] = rscript
        if verbose:
            typer.echo(f"Setting RENV_PROJECT={env_dir}")
        try:
            subprocess.check_call(cmd, cwd=env_dir, env=env_vars)
        except subprocess.CalledProcessError:
            raise_error("Failed to run in renv")
    elif env["kind"] == "nix":
        from calkit.cli.check import check_nix_env

        env_path = env.get("path")
        if env_path is None:
            raise_error(
                "Nix environments require a path pointing to flake.nix"
            )
        assert isinstance(env_path, str)
        if os.path.basename(env_path) != "flake.nix":
            raise_error(
                "Nix environments require a path pointing to flake.nix"
            )
        if not no_check:
            with checking():
                check_nix_env(env=env, verbose=verbose)
                save_env_check_cache()
        env_dir = os.path.dirname(os.path.abspath(env_path)) or "."
        flake_ref = f"path:{env_dir}"
        shell_name = env.get("shell")
        if shell_name:
            flake_ref = f"{flake_ref}#{shell_name}"
        shell_cmd = _to_shell_cmd(cmd)
        nix_cmd = [
            "nix",
            "--extra-experimental-features",
            "nix-command flakes",
            "develop",
            flake_ref,
            "--command",
            "sh",
            "-c",
            shell_cmd,
        ]
        if verbose:
            typer.echo(f"Running command: {nix_cmd}")
        try:
            subprocess.check_call(nix_cmd, cwd=wdir)
        except subprocess.CalledProcessError:
            raise_error("Failed to run in Nix environment")
    elif env["kind"] == "texlive":
        from calkit.environments import texlive as env_texlive

        # Checked even with --no-check, since that's what finds the
        # environment, and it only reads the lock when the env is ready
        try:
            view_dir = env_texlive.check(env_name, env, verbose=verbose)
        except (ValueError, RuntimeError, OSError) as e:
            raise_error(f"Environment '{env_name}': {e}")
        save_env_check_cache()
        status = env_texlive.run(view_dir, cmd, wdir=wdir, verbose=verbose)
        if status:
            raise_error(
                "Failed to run in TeX Live environment: command exited "
                f"with status {status}"
            )
    elif env["kind"] in ("matlab", "octave"):
        from calkit.environments import matlab as env_matlab
        from calkit.environments import octave as env_octave

        env_module = env_matlab if env["kind"] == "matlab" else env_octave
        # Checked even with --no-check, since that's what finds the runtime
        # and the packages, and it only reads the lock when the env is ready
        try:
            found = env_module.check(
                env_name,
                env,
                verbose=verbose,
                # Not offered in the middle of a pipeline
                interactive=calkit.core.is_tty()
                and not os.getenv("DVC_STAGE"),
            )
        except (ValueError, RuntimeError, OSError) as e:
            raise_error(f"Environment '{env_name}': {e}")
        save_env_check_cache()
        # As for Julia, the command is the runtime's own command line, which
        # it may start with
        names = (
            ["matlab"] if env["kind"] == "matlab" else ["octave", "octave-cli"]
        )
        if cmd and os.path.basename(cmd[0]).removesuffix(".exe") in names:
            cmd = cmd[1:]
        status = env_module.run_cli(found, cmd, wdir=wdir, verbose=verbose)
        if status:
            raise_error(
                f"Failed to run in environment '{env_name}': exited with "
                f"status {status}"
            )
    elif env["kind"] == "matlab-docker":
        if not no_check:
            with checking():
                check_matlab_docker_env(
                    env_name=env_name,
                    output_fpath=get_env_lock_fpath(
                        env=env, env_name=env_name, as_posix=False
                    ),  # type: ignore
                )
                save_env_check_cache()
        image_name = calkit.matlab.get_docker_image_name(
            ck_info=ck_info,
            env_name=env_name,
        )
        if cmd and os.path.basename(cmd[0]).removesuffix(".exe") == "matlab":
            cmd = cmd[1:]
        try:
            docker_cmd = calkit.matlab.get_docker_run_cmd(
                image_name, cmd, wdir=wdir
            )
        except ValueError as e:
            raise_error(str(e))
        if verbose:
            typer.echo(f"Running command: {docker_cmd}")
        try:
            subprocess.check_call(docker_cmd)
        except subprocess.CalledProcessError:
            raise_error("Failed to run in MATLAB environment")
    elif env["kind"] == "system":
        # A system env whose host is this machine: nothing to activate, so
        # the command runs right here, like a stage in the built-in
        # '_system' env. The check still matters, since it records the
        # machine properties the env locks.
        if not no_check:
            with checking():
                check_environment(env_name=env_name, verbose=verbose)
                save_env_check_cache()
        # Checked even with --no-check, since a stage that needs to run on
        # a machine that doesn't match the lock must not
        try:
            mismatch = calkit.environments.gate_system_env_lock(env_name, env)
        except ValueError as e:
            raise_error(f"Environment '{env_name}': {e}")
        if mismatch:
            raise_error(
                calkit.environments.describe_system_env_lock_mismatch(
                    env_name, mismatch
                )
            )
        # The env's 'wdir' is deliberately ignored here. It says where to
        # put the project when it has to be sent to another machine; we are
        # already on that machine, in a checkout of the project, and that
        # checkout is the one the user is working in. Running in the
        # tool-managed workspace instead would execute a different copy of
        # the project from the one DVC is about to hash. Only the stage's
        # own wdir, which is relative to the project root, applies.
        shell_cmd = _to_shell_cmd(cmd)
        setup_argv = _with_system_env_setup(shell_cmd)
        if verbose:
            typer.echo(
                "Running command: "
                + (shlex.join(setup_argv) if setup_argv else shell_cmd)
            )
        try:
            if setup_argv is not None:
                # Run directly rather than through the platform shell, so
                # the chain reaches bash intact on Windows too. The shell
                # is found on PATH here rather than left to CreateProcess,
                # which on Windows looks in System32 first and finds WSL's
                # stub bash.exe instead of Git Bash.
                setup_argv[0] = shutil.which(setup_argv[0]) or setup_argv[0]
                subprocess.check_call(setup_argv, cwd=wdir)
            else:
                subprocess.check_call(shell_cmd, shell=True, cwd=wdir)
        except subprocess.CalledProcessError:
            raise_error("Failed to run in system environment")
    else:
        raise_error("Environment kind not supported")


@app.command(name="shell")
def open_env_shell(
    env_name: Annotated[
        str | None,
        typer.Option(
            "--environment",
            "-e",
            help="Environment to activate in the shell. There's no default.",
        ),
    ] = None,
    shell: Annotated[
        str | None,
        typer.Option(
            "--shell",
            help=(
                "Shell to open, e.g., bash, zsh, fish, pwsh, or cmd. "
                "Defaults to the one in SHELL, or PowerShell on Windows."
            ),
        ),
    ] = None,
    no_check: Annotated[
        bool,
        typer.Option(
            "--no-check",
            help="Don't check the environment is valid before opening it.",
        ),
    ] = False,
    verbose: Annotated[
        bool, typer.Option("--verbose", "-v", help="Print verbose output.")
    ] = False,
) -> None:
    """Open a shell with an environment activated.

    The environment is checked, and created if it doesn't exist yet, as
    `calkit xenv` does. In the shell, its programs come first on PATH, and
    the prompt starts with its name. Run `exit` to leave.

    Conda, uv, venv, and Pixi environments open in a shell on this
    machine, and a Docker environment in its container's shell.
    """
    from calkit.environments import shell as env_shell

    if active := os.environ.get("CALKIT_SHELL"):
        raise_error(
            f"Already in a shell for environment '{active}'; run 'exit' to "
            "leave it first"
        )
    load_dotenv(verbose=verbose)
    ck_info = calkit.load_calkit_info()
    calkit.set_env_vars(ck_info=ck_info)
    envs = ck_info.get("environments") or {}
    if env_name is None:
        if not envs:
            raise_error("No environments defined in calkit.yaml")
        raise_error(
            "Name the environment to open with '-e', one of: "
            + ", ".join(envs)
        )
    if env_name == "_system":
        raise_error(
            "Environment '_system' is this machine, which has nothing to "
            "activate"
        )
    env = calkit.environments.get_env(env_name, envs)
    if env is None:
        raise_error(f"Environment '{env_name}' does not exist")
    if env.get("kind") == calkit.environments.SWITCH_KIND:
        from calkit.cli.scheduler import _gate_switch_machine_lock

        try:
            picked = calkit.environments.resolve_switch(env_name, envs)
        except ValueError as e:
            raise_error(str(e))
        if picked is None:
            raise_error(
                calkit.environments.describe_switch_no_match(env_name, env)
            )
        _gate_switch_machine_lock(env_name, env, picked, envs, ck_info)
        env_name, env = (
            picked,
            (calkit.environments.get_env(picked, envs) or {}),
        )
    kind = env.get("kind")
    if kind == "docker":
        if env.get("command_mode", "shell") != "shell":
            raise_error(
                f"Can't open a shell in Docker environment '{env_name}', "
                "since its commands are arguments to its image's entrypoint"
            )
        # The container's shell, which 'calkit xenv' runs commands in
        run_in_env(
            cmd=[env.get("shell", "sh")],
            env_name=env_name,
            no_check=no_check,
            verbose=verbose,
        )
        return
    if kind not in env_shell.SHELL_KINDS:
        raise_error(env_shell.get_unsupported_message(env_name, kind))
    if (
        not no_check
        and kind not in calkit.environments.KINDS_NO_CHECK
        and not (
            calkit.environments.cacheable(env)
            and calkit.environments.check_cache(env_name=env_name, env=env)
            and _env_prefix_exists(env=env, envs=envs, env_name=env_name)
        )
    ):
        # On a terminal, what the tools print is only shown if it fails
        with calkit.progress.spinner(
            f"Checking environment '{env_name}'",
            label=env_name,
            show=not verbose,
        ):
            check_environment(env_name=env_name, verbose=verbose)
        try:
            calkit.environments.save_cache(
                env_name=env_name, env=env, success=True
            )
        except Exception as e:
            if verbose:
                typer.echo(f"Failed to save environment check cache: {e}")
    # What the project sets, and the environments composed in with 'with'
    try:
        base_env = calkit.environments.get_composed_env_vars(
            env_name,
            env,
            envs,
            keep=[
                *(ck_info.get("env_vars") or {}),
                *dotenv.dotenv_values(".env"),
            ],
            verbose=verbose,
        )
    except (ValueError, RuntimeError, OSError) as e:
        raise_error(str(e))
    try:
        activation = env_shell.get_activation(env_name, env, envs)
    except ValueError as e:
        raise_error(str(e))
    shell = shell or env_shell.get_default_shell()
    typer.echo(
        f"Opening {os.path.basename(shell)} in environment '{env_name}'; "
        "run 'exit' to leave",
        err=True,
    )
    if verbose:
        typer.echo(f"Putting first on PATH: {activation.path}", err=True)
    try:
        status = env_shell.start(shell, activation, base_env=base_env)
    except OSError as e:
        raise_error(f"Failed to open {shell}: {e}")
    raise typer.Exit(status)


@app.command(
    name="install",
    help=(
        "Install a registered native dependency (e.g., pixi, uv) via its "
        "upstream installer for the current platform. For a coding agent "
        "(claude, codex, opencode), also add Calkit's plugin."
    ),
)
def install_app(
    name: Annotated[
        str,
        typer.Argument(
            help="The app to install (e.g., 'pixi', 'uv', 'claude').",
        ),
    ],
    yes: Annotated[
        bool,
        typer.Option(
            "--yes",
            "-y",
            help="Skip the confirmation prompt and install immediately.",
        ),
    ] = False,
) -> None:
    from calkit import install as _install
    from calkit.core import is_tty

    name = _install.NAME_ALIASES.get(name, name)
    is_agent = name in _install.AGENT_PLUGIN_CMDS
    # Installing puts the installer's folder on PATH only for this process
    shell_path = [
        os.path.normcase(os.path.normpath(p))
        for p in os.environ.get("PATH", "").split(os.pathsep)
        if p
    ]
    # An agent that's already installed only needs Calkit's plugin
    binary_path = _install.find(name) if is_agent else None
    if binary_path is None:
        # Surface a platform-specific "use X instead" message before the
        # generic "no installer" error -- e.g., Nix on Windows needs WSL2.
        unsupported = _install.get_unsupported_message(name)
        if unsupported:
            raise_error(unsupported)
        if _install.get_installer(name) is None:
            raise_error(
                f"No registered installer for '{name}'. Known apps: "
                + ", ".join(sorted(_install.INSTALLERS))
            )
        # ``--yes`` makes this scriptable (CI, provisioning) without losing
        # the safety prompt for plain interactive use, which says what
        # Docker needs on Windows itself
        if yes:
            if name == "docker" and sys.platform == "win32":
                docker_message = _install.get_docker_windows_message()
                if docker_message:
                    warn(docker_message)
            ok = _install.install(name)
        else:
            ok = _install.prompt_and_install(name, interactive=is_tty())
        if not ok:
            raise_error(f"Failed to install '{name}'")
        calkit.echo(f"✅ Installed '{name}'")
        entry = _install.get_installer(name)
        found = shutil.which(entry.get("binary", name) if entry else name)
        folder = os.path.dirname(found) if found else None
        if folder and os.path.normcase(folder) not in shell_path:
            how = (
                "add it to PATH"
                if sys.platform == "win32"
                else f"add 'export PATH=\"{folder}:$PATH\"' to your shell's "
                "startup file"
            )
            warn(
                f"'{name}' is in {folder}, which isn't on PATH; "
                f"restart your shell, or if it's still missing, {how}"
            )
    if not is_agent:
        return
    binary_path = _install.find(name)
    if binary_path is None:
        raise_error(f"'{name}' not found on PATH; restart your shell")
    # Plugin marketplaces are cloned with Git
    if not _install.can_run_git():
        if yes:
            ok = _install.install("git")
        else:
            ok = _install.prompt_and_install("git", interactive=is_tty())
        if not ok:
            raise_error(
                _install.get_unsupported_message("git")
                or "Git is required to add Calkit's plugin"
            )
    # Claude Code adds plugins only once logged in, which a new install isn't
    if not _install.is_agent_logged_in(name, binary_path):
        login_cmd = [binary_path, "auth", "login"]
        if not is_tty() or subprocess.call(login_cmd) != 0:
            raise_error(
                f"Log in with '{name} auth login', then run "
                f"'calkit install {name}' again to add Calkit's plugin"
            )
    calkit.echo(f"Adding Calkit plugin to '{name}'")
    if not _install.add_agent_plugin(name, binary_path):
        raise_error(f"Failed to add Calkit plugin to '{name}'")
    calkit.echo(f"✅ Added Calkit plugin to '{name}'")


@app.command(name="freeze")
def freeze(
    path: Annotated[str, typer.Argument(help="Markdown file.")],
    ref: Annotated[
        str,
        typer.Option(
            "--ref",
            help="Commit, tag, or branch to show values and figures from. "
            "The commit it is now is what's recorded.",
        ),
    ] = "HEAD",
) -> None:
    """Keep the values and figures a document shows as they were at a commit,
    e.g., once it's been sent to someone.

    Each still says where it came from, and at which commit. Values are left
    alone by 'calkit run', and figures are shown from copies in .calkit/frozen,
    which are to be committed with it. The text can still be edited and synced.
    Ones already frozen are left as they are; undo it with 'calkit unfreeze'.
    """
    import calkit.markdown
    import calkit.syncs
    from calkit.pipeline import read_artifact_at_ref

    path = Path(path).as_posix()
    if not path.lower().endswith((".md", ".markdown")):
        raise_error("Only Markdown files can be frozen so far")
    if not os.path.isfile(path):
        raise_error(f"{path} does not exist")
    if calkit.markdown.has_includes(path):
        raise_error(
            f"{path} includes text from other files, which can't be frozen yet"
        )
    repo = calkit.git.get_repo()
    full_sha = calkit.git.resolve_ref(repo, f"{ref}^{{commit}}")
    if full_sha is None:
        raise_error(f"'{ref}' is not a commit, tag, or branch")
    # What's recorded is the commit, since a ref can be moved to another one
    rev = str(repo.git.rev_parse("--short", full_sha))

    def read(source_path: str) -> bytes:
        return read_artifact_at_ref(source_path, full_sha)

    ck_info = calkit.load_calkit_info()
    try:
        then = calkit.ryaml.load(read("calkit.yaml").decode("utf-8")) or {}
    except FileNotFoundError:
        then = {}
    with open(path, encoding="utf-8") as f:
        text = f.read()
    try:
        frozen = calkit.markdown.freeze(
            text,
            path,
            rev=rev,
            read=read,
            is_made=lambda p: (
                calkit.syncs.get_image_source(p, ck_info) is not None
            ),
            results=calkit.markdown.results_by_name(ck_info),
            ck_info=then,
        )
    except calkit.markdown.MarkdownParseError as e:
        raise_error(str(e))
    if frozen.text == text:
        typer.echo(f"Nothing in {path} to freeze")
        return
    calkit.markdown.write_filled(frozen.text, path)
    try:
        calkit.syncs.update_frozen_figures(frozen.text, path)
    except (calkit.markdown.MarkdownParseError, calkit.syncs.SyncError) as e:
        raise_error(str(e))
    typer.echo(
        f"Froze {frozen.n_values} value(s) and {frozen.n_figures} "
        f"figure(s) in {path} at {rev}"
    )
    if frozen.n_changed_values:
        typer.echo(
            f"{frozen.n_changed_values} value(s) changed to what they were "
            "then"
        )


@app.command(name="unfreeze")
def unfreeze(
    path: Annotated[str, typer.Argument(help="Markdown file.")],
) -> None:
    """Let the values and figures in a document follow the project again,
    undoing 'calkit freeze'.

    Values are updated the next time the pipeline runs, or with 'calkit update
    markdown'. The figures' copies are removed if no other document shows them.
    """
    import calkit.markdown
    import calkit.syncs

    path = Path(path).as_posix()
    if not os.path.isfile(path):
        raise_error(f"{path} does not exist")
    with open(path, encoding="utf-8") as f:
        text = f.read()
    try:
        text, n_values, n_figures = calkit.markdown.unfreeze(text, path)
    except calkit.markdown.MarkdownParseError as e:
        raise_error(str(e))
    if not n_values and not n_figures:
        typer.echo(f"Nothing in {path} is frozen")
        return
    calkit.markdown.write_filled(text, path)
    calkit.syncs.update_frozen_figures(text, path)
    typer.echo(f"Unfroze {n_values} value(s) and {n_figures} figure(s)")


@app.command(name="xproc|runproc", help="Execute a procedure.")
def run_procedure(
    name: Annotated[str, typer.Argument(help="The name of the procedure.")],
    no_commit: Annotated[
        bool,
        typer.Option("--no-commit", help="Do not commit after each action."),
    ] = False,
) -> None:
    def wait(seconds: float) -> None:
        typer.echo(f"Wait {seconds} seconds")
        dt = 0.1
        while seconds >= 0:
            mins, secs = divmod(seconds, 60)
            mins, secs = int(mins), int(secs)
            out = f"Time left: {mins:02d}:{secs:02d}\r"
            typer.echo(out, nl=False)
            time.sleep(dt)
            seconds -= dt
        typer.echo("Done")

    def convert_value(value: Any, dtype: str) -> Any:
        if dtype == "int":
            return int(value)
        elif dtype == "float":
            return float(value)
        elif dtype == "str":
            return str(value)
        elif dtype == "bool":
            return bool(value)
        return value

    ck_info = calkit.load_calkit_info()
    calkit.set_env_vars(ck_info=ck_info)
    if name not in ck_info.get("procedures", {}):
        raise_error(f"'{name}' is not defined as a procedure")
    # Read from its own file if that's where it's kept, so the rest of this
    # sees the same thing either way
    try:
        proc = calkit.procedures.load(name, ck_info=ck_info)
    except Exception as e:
        raise_error(f"Procedure '{name}' is invalid: {e}")
    git_repo = calkit.git.get_repo()
    # The procedure's own definition has to be committed, so a run is a
    # record of carrying out an agreed procedure rather than one someone
    # was editing at the time. Only its definition: a procedure that is a
    # pipeline stage runs after earlier stages have written their outputs,
    # so a whole-tree check could never hold there, and unrelated changes
    # say nothing about which procedure was carried out. The run log is
    # committed on its own after each step, so other work in progress is
    # never swept up either.
    definition = calkit.procedures.definition_paths(name, ck_info=ck_info)
    dirty = [
        path
        for path in definition
        if str(git_repo.git.status("--porcelain", "--", path)).strip()
    ]
    if dirty:
        raise_error(
            "Cannot execute a procedure whose definition has uncommitted "
            "changes: " + ", ".join(dirty)
        )
    t_start_overall = calkit.utcnow()
    # Formulate headers for CSV file, which must contain all inputs from all
    # steps
    headers = [
        "calkit_version",
        "procedure_name",
        "step",
        "start",
        "end",
    ]
    for step in proc.steps:
        if step.inputs:
            for iname in step.inputs:
                if iname not in headers:
                    headers.append(iname)
    # TODO: Add ability to process periodic logic
    # See if now falls between start and end, and if there is a run with a
    # timestamp corresponding to the period in which now falls
    # If so, exit
    # If not, continue
    # Create empty CSV if one doesn't exist. Colons are not legal in a
    # Windows filename, so the time is separated the same way the run logs
    # separate theirs.
    t_start_overall_str = t_start_overall.isoformat(
        timespec="seconds"
    ).replace(":", "-")
    fpath = f".calkit/procedure-runs/{name}/{t_start_overall_str}.csv"
    dirname = os.path.dirname(fpath)
    if not os.path.isdir(dirname):
        os.makedirs(dirname)
    if not os.path.isfile(fpath):
        with open(fpath, "w") as f:
            csv.writer(f).writerow(headers)
    for n, step in enumerate(proc.steps):
        typer.echo(f"Starting step {n}")
        t_start = calkit.utcnow()
        if step.wait_before_s:
            wait(step.wait_before_s)
        # Execute the step
        inputs = step.inputs
        input_vals = {}
        if not inputs:
            input(f"{step.summary} and press enter when complete: ")
        else:
            typer.echo(step.summary)
            for input_name, i in inputs.items():
                msg = f"Enter {input_name}"
                if i.units:
                    msg += f" ({i.units})"
                msg += " and press enter: "
                success = False
                while not success:
                    val = input(msg)
                    if i.dtype:
                        try:
                            val = convert_value(val, i.dtype)
                            success = True
                        except ValueError:
                            typer.echo(
                                typer.style(
                                    f"Invalid {i.dtype} value", fg="red"
                                )
                            )
                    else:
                        success = True
                input_vals[input_name] = val
        t_end = calkit.utcnow()
        # Log step completion
        row = (
            dict(
                procedure_name=name,
                step=n,
                calkit_version=calkit.__version__,
                start=t_start.isoformat(),
                end=t_end.isoformat(),
            )
            | input_vals
        )
        row = {k: row.get(k, "") for k in headers}
        # Log this row to CSV
        with open(fpath, "a") as f:
            csv.writer(f).writerow(row.values())
        typer.echo(f"Logged step {n} to {fpath}")
        if not no_commit:
            typer.echo("Committing to Git repo")
            git_repo.git.reset()
            git_repo.git.add(fpath)
            git_repo.git.commit(
                [
                    "-m",
                    f"Execute procedure {name} step {n}",
                ]
            )
        if step.wait_after_s:
            wait(step.wait_after_s)


@app.command(name="calc")
def run_calculation(
    name: Annotated[str, typer.Argument(help="Calculation name.")],
    inputs: Annotated[
        list[str],
        typer.Option(
            "--input", "-i", help="Inputs defined like x=1 (with no spaces.)"
        ),
    ] = [],
    no_formatting: Annotated[
        bool,
        typer.Option(
            "--no-format", help="Do not format output before printing"
        ),
    ] = False,
) -> None:
    """Run a project's calculation."""
    ck_info = calkit.load_calkit_info()
    calcs = ck_info.get("calculations", {})
    if name not in calcs:
        raise_error(f"Calculation '{name}' not defined in calkit.yaml")
    try:
        calc = calkit.calc.parse(calcs[name])
    except Exception as e:
        raise_error(f"Invalid calculation: {e}")
    # Parse inputs
    parsed_inputs = {}
    for i in inputs:
        iname, ival = i.split("=")
        parsed_inputs[iname] = ival
    try:
        if no_formatting:
            typer.echo(calc.evaluate(**parsed_inputs))
        else:
            typer.echo(calc.evaluate_and_format(**parsed_inputs))
    except Exception as e:
        raise_error(f"Calculation failed: {e}")


@app.command(name="set-env-var")
def set_env_var(
    name: Annotated[str, typer.Argument(help="Name of the variable.")],
    value: Annotated[str, typer.Argument(help="Value of the variable.")],
) -> None:
    """Set an environmental variable for the project in its '.env' file."""
    # Ensure that .env is ignored by git
    repo = calkit.git.get_repo()
    if not repo.ignored(".env"):
        typer.echo("Adding .env to .gitignore")
        with open(".gitignore", "a") as f:
            f.write("\n.env\n")
    dotenv.set_key(dotenv_path=".env", key_to_set=name, value_to_set=value)


@app.command(name="upgrade")
def upgrade(
    skills: Annotated[
        bool, typer.Option("--skills", help="Upgrade agent skills as well.")
    ] = False,
) -> None:
    """Upgrade Calkit.

    A dev (editable) install is updated from the branch it's on, as with
    'calkit dev upgrade'.
    """
    from calkit.upgrade import (
        get_dev_upgrade_cmds,
        get_editable_path,
        get_upgrade_cmd,
        run_upgrade_cmds,
    )

    try:
        if get_editable_path() is not None:
            cmds = get_dev_upgrade_cmds()
        else:
            cmds = [get_upgrade_cmd()]
        run_upgrade_cmds(cmds)
    except Exception as e:
        raise_error(str(e))
    if skills:
        from calkit.cli.update import update_agent_skills

        update_agent_skills()


@app.command(name="switch-branch")
def switch_branch(
    name: Annotated[str, typer.Argument(help="Branch name.")],
) -> None:
    """Switch to a different branch."""
    repo = calkit.git.get_repo()
    if name not in repo.heads:
        typer.echo(f"Branch '{name}' does not exist; creating")
        cmd = ["-b", name]
    else:
        cmd = [name]
    repo.git.checkout(cmd)
    # After switching branches, DVC-tracked zips may have changed; check out
    # the new branch's DVC data and unzip to the workspace
    calkit.dvc.run_dvc_command(["checkout"])
    calkit.dvc.zip.sync_all(direction="to-workspace")


@app.command(name="merge")
def merge(
    branch: Annotated[
        str | None,
        typer.Argument(help="Branch or commit to merge into the current one."),
    ] = None,
    cont: Annotated[
        bool,
        typer.Option(
            "--continue", help="Finish a merge stopped by conflicts."
        ),
    ] = False,
    abort: Annotated[
        bool, typer.Option("--abort", help="Abort the merge in progress.")
    ] = False,
    squash: Annotated[
        bool,
        typer.Option(
            "--squash", help="Combine the branch's changes into one commit."
        ),
    ] = False,
    message: Annotated[
        str | None,
        typer.Option(
            "--message",
            "-m",
            help="Commit message (default: Git's for the merge or squash).",
        ),
    ] = None,
    ours: OursOpt = [],
    theirs: TheirsOpt = [],
    rerun: RerunOpt = [],
    prefer: PreferOpt = None,
    git_args: Annotated[
        list[str],
        typer.Option("--git-arg", help="Additional Git merge args."),
    ] = [],
) -> None:
    """Merge a branch, resolving dvc.lock and stage run records per stage.

    A stage changed on both sides needs a choice: ours, theirs, or rerun,
    which also decides its run record and Git-tracked outputs. DVC-tracked
    outputs are checked out to match afterwards. Other conflicts are left
    to resolve before 'calkit merge --continue'.
    """
    from calkit.cli.fix import checkout_dvc_outputs, resolve_merge_conflicts

    if sum([branch is not None, cont, abort]) != 1:
        raise_error("Give a branch, --continue, or --abort")
    if squash and branch is None:
        raise_error("--squash needs a branch")
    repo = calkit.git.get_repo()

    def commit() -> None:
        cmd = ["git", "commit"] + (
            ["-m", message] if message else ["--no-edit"]
        )
        if subprocess.call(cmd) != 0:
            raise_error("Git commit failed")
        checkout_dvc_outputs()

    if abort:
        op = calkit.merge.get_operation(repo)
        # A squash merge has no merge to abort, only changes to reset
        if op is not None and op[0] == "squash":
            cmd = ["git", "reset", "--merge"]
        else:
            cmd = ["git", "merge", "--abort"]
        if subprocess.call(cmd) != 0:
            raise_error("Git merge abort failed")
        checkout_dvc_outputs()
        return
    if branch is not None:
        calkit.merge.configure_driver()
        cmd = ["git", "merge", "--no-edit"]
        if squash:
            cmd.append("--squash")
        elif message:
            cmd += ["-m", message]
        if subprocess.call(cmd + git_args + [branch]) == 0:
            # A squash merge stops short of committing
            staged = subprocess.call(["git", "diff", "--cached", "--quiet"])
            if squash and staged:
                commit()
            else:
                checkout_dvc_outputs()
            return
    op = calkit.merge.get_operation(repo)
    if op is None or op[0] not in ("merge", "squash"):
        raise_error(
            "Git merge failed"
            if branch is not None
            else "No merge is in progress"
        )
    if any(
        calkit.merge.is_merged_file(p)
        for p in calkit.merge.get_unmerged_paths(repo)
    ):
        result = resolve_merge_conflicts(
            ours=ours, theirs=theirs, rerun=rerun, prefer=prefer
        )
        unmerged = result["unmerged"]
    else:
        unmerged = calkit.merge.get_unmerged_paths(repo)
    kinds = calkit.merge.get_unmerged_kinds(repo, unmerged)
    # A text file with no marks left is resolved, as 'git add' would say,
    # but a binary one or one deleted on a side never had any
    if cont and unmerged:
        marked = calkit.merge.get_paths_with_markers(repo, unmerged)
        resolved = [
            p for p in unmerged if kinds[p] == "text" and p not in marked
        ]
        if resolved:
            repo.git.add("-A", "--", *resolved)
        kinds = {p: k for p, k in kinds.items() if p not in resolved}
    if kinds:
        raise_error(
            calkit.merge.get_unmerged_message(kinds, "calkit merge --continue")
        )
    commit()


@app.command(name="merge-driver", hidden=True)
def merge_driver(
    base: Annotated[str, typer.Argument()],
    ours: Annotated[str, typer.Argument()],
    theirs: Annotated[str, typer.Argument()],
    path: Annotated[str, typer.Argument()],
) -> None:
    """Merge a file whose content is grouped by stage, as Git's merge driver."""
    raise typer.Exit(calkit.merge.run_driver(base, ours, theirs, path))


@app.command(name="stash")
def stash(
    action: Annotated[
        str,
        typer.Argument(
            help=(
                "'push' to stash changes, which is the default, or 'pop' to "
                "bring back the most recent stash."
            )
        ),
    ] = "push",
    message: Annotated[
        str | None,
        typer.Option(
            "--message", "-m", help="A message to stash the changes with."
        ),
    ] = None,
    pop: Annotated[
        bool, typer.Option("--pop", help="Same as 'calkit stash pop'.")
    ] = False,
) -> None:
    """Stash workspace changes, including DVC-tracked data, or bring them
    back.

    Stashing commits changed DVC-tracked data to the DVC cache, including
    zipped folders, so the Git stash holds pointers to it, then checks out
    the committed data. Popping restores the stash and checks out the data
    it points to.
    """
    if pop:
        action = "pop"
    if action not in ("push", "pop"):
        raise_error(f"Unknown action '{action}'; use 'push' or 'pop'")

    def changed_data(deleted: bool = False) -> list[str]:
        # DVC-tracked data that doesn't match what its pointers say
        if not os.path.isdir(".dvc"):
            return []
        status = calkit.dvc.get_dvc_repo().data_status()
        uncommitted = status.get("uncommitted", {})
        paths = list(uncommitted.get("modified", []))
        if deleted:
            # Except what was never pulled, which can't be brought back
            not_in_cache = status.get("not_in_cache", [])
            paths += [
                p
                for p in uncommitted.get("deleted", [])
                if p not in not_in_cache
            ]
        return paths

    def check_out_changed_data() -> None:
        for path in changed_data(deleted=True):
            if calkit.dvc.run_dvc_command(["checkout", path, "--force"]):
                raise_error(f"Failed to check out {path}")
        calkit.dvc.zip.sync_all(direction="to-workspace")

    if action == "pop":
        subprocess.check_call(["git", "stash", "pop"])
        check_out_changed_data()
        return
    # Zipped folders go into their zips, and changed data into the cache, so
    # the stash can point at both
    calkit.dvc.zip.sync_all(direction="to-zip")
    # Only outputs are committed, so a stage that was out of date stays so
    modified = changed_data()
    if modified:
        dvc_repo = calkit.dvc.get_dvc_repo()
        for path in modified:
            calkit.dvc.commit_path(dvc_repo, path, outs_only=True)
    subprocess.check_call(
        ["git", "stash", "push"] + (["-m", message] if message else [])
    )
    check_out_changed_data()


@app.command(
    name="dvc",
    add_help_option=False,
    context_settings={
        "ignore_unknown_options": True,
        "allow_extra_args": True,
    },
)
def call_dvc(
    ctx: typer.Context,
    help: Annotated[bool, typer.Option("-h", "--help")] = False,
) -> None:
    """Run a command with the DVC CLI.

    Useful if Calkit is installed as a tool, e.g., with `uv tool` or `pipx`,
    and DVC is not installed.
    """
    args = get_passthrough_args()
    if args[:1] and args[0] in ("add", "commit", "fetch", "pull", "push"):
        needs_repo_dir = calkit.dvc.find_project_needing_repo()
        if needs_repo_dir is not None:
            raise_error(
                f"{os.path.relpath(needs_repo_dir)} has no DVC repo of its "
                "own; run 'calkit init' there"
            )
    result = calkit.dvc.run_dvc_command(args)
    if result != 0 and args[:1] == ["add"]:
        typer.secho(
            "Hint: If DVC failed because a .dvc pointer file is git-ignored, "
            "use `calkit add --to=dvc <path>` instead so Calkit can "
            "automatically manage the gitignore exception.",
            fg=typer.colors.YELLOW,
            err=True,
        )
    sys.exit(result)


@app.command(
    name="jupyter",
    add_help_option=False,
    context_settings={
        "ignore_unknown_options": True,
        "allow_extra_args": True,
    },
)
def run_jupyter(
    ctx: typer.Context,
    help: Annotated[bool, typer.Option("-h", "--help")] = False,
) -> None:
    """Run a command with the Jupyter CLI."""
    args = get_passthrough_args()
    # Starting a server, not a subcommand like `server list`, in a scheduler
    # job is an interactive session worth tracking
    if (
        args
        and args[0] in ("lab", "notebook", "server")
        and (len(args) == 1 or args[1].startswith("-"))
    ):
        from calkit.cli.scheduler import record_interactive_job

        record_interactive_job("jupyter")
    # Jupyter runs a subcommand, e.g., jupyter-lab, from the first one on
    # PATH, which may be another install without Calkit's extensions, so
    # this Python's come first
    import sysconfig

    env = os.environ.copy()
    env["PATH"] = os.pathsep.join(
        [sysconfig.get_path("scripts"), env.get("PATH", "")]
    )
    process = subprocess.run([sys.executable, "-m", "jupyter"] + args, env=env)
    sys.exit(process.returncode)


@app.command(name="map-paths")
def map_paths(
    file_to_file: Annotated[
        list[str],
        typer.Option(
            "--file-to-file",
            help=(
                "Map a file to another file, e.g., "
                "--file-to-file 'results.tex->paper/results.tex'."
            ),
        ),
    ] = [],
    file_to_dir: Annotated[
        list[str],
        typer.Option(
            "--file-to-dir",
            help=(
                "Map a file into a directory, e.g., "
                "--file-to-dir 'results.tex->paper/results'."
            ),
        ),
    ] = [],
    dir_to_dir_replace: Annotated[
        list[str],
        typer.Option(
            "--dir-to-dir-replace",
            help=(
                "Copy directory to another directory and replace it, "
                "e.g., --dir-to-dir-replace 'figures->paper/figures'."
            ),
        ),
    ] = [],
    dir_to_dir_merge: Annotated[
        list[str],
        typer.Option(
            "--dir-to-dir-merge",
            help=(
                "Merge directory into another directory. "
                "This is useful for merging contents of one directory into "
                "another, e.g., --dir-to-dir-merge 'figures->paper/figures'."
            ),
        ),
    ] = [],
) -> None:
    """Map paths in a project.

    Currently this is done with copying. Outputs are ensured to be ignored by
    Git.
    """
    from calkit.models.pipeline import check_path_relative_and_child_of_cwd

    repo = calkit.git.get_repo()

    def validate_and_split(mapping: str) -> tuple[str, str]:
        if "->" not in mapping:
            raise_error(
                f"Invalid path mapping format: '{mapping}'; "
                "Expected format: 'src->dest'"
            )
        parts = mapping.split("->")
        if len(parts) != 2:
            raise_error(
                f"Invalid path mapping format: '{mapping}'; "
                "Expected exactly one '->' separator"
            )
        src, dest = parts[0].strip(), parts[1].strip()
        # These paths come from the project's own calkit.yaml, and this
        # command copies into and (for dir-to-dir-replace) deletes the
        # destination. Anywhere this runs against a repo whose contents
        # aren't fully trusted, an unchecked '../' would read, overwrite, or
        # delete outside the project.
        checked = []
        for path in (src, dest):
            try:
                # Use the checked value, which has any '..' collapsed; the
                # path as written would otherwise be acted on verbatim
                checked.append(check_path_relative_and_child_of_cwd(path))
            except ValueError as e:
                raise_error(f"Invalid path mapping '{mapping}': {e}")
        return checked[0], checked[1]

    for copy_file in file_to_file:
        src_path, dest_path = validate_and_split(copy_file)
        if os.path.isdir(dest_path):
            raise_error(f"Destination path '{dest_path}' is a directory")
        parent_dir = os.path.dirname(dest_path)
        if parent_dir:
            os.makedirs(parent_dir, exist_ok=True)
        shutil.copy2(src_path, dest_path)
        calkit.git.ensure_path_is_ignored(
            repo, path=os.path.abspath(dest_path)
        )
    for copy_file in file_to_dir:
        src_path, dest_dir = validate_and_split(copy_file)
        if os.path.isfile(dest_dir):
            raise_error(f"Destination path '{dest_dir}' is a file")
        if not os.path.isdir(dest_dir):
            os.makedirs(dest_dir, exist_ok=True)
        dest_path = os.path.join(dest_dir, os.path.basename(src_path))
        shutil.copy2(src_path, dest_path)
        calkit.git.ensure_path_is_ignored(
            repo, path=os.path.abspath(dest_path)
        )
    for replace_dir_with_dir in dir_to_dir_replace:
        src_dir, dest_dir = validate_and_split(replace_dir_with_dir)
        # This deletes the destination before copying, so the project root
        # is never a valid target
        if dest_dir == ".":
            raise_error(
                f"Invalid path mapping '{replace_dir_with_dir}': destination "
                "must not be the project root"
            )
        if os.path.isfile(dest_dir):
            raise_error(f"Destination path '{dest_dir}' is a file")
        if os.path.isfile(src_dir):
            raise_error(f"Source path '{src_dir}' is a file")
        if os.path.isdir(dest_dir):
            shutil.rmtree(dest_dir)
        parent_dir = os.path.dirname(dest_dir)
        if parent_dir:
            os.makedirs(parent_dir, exist_ok=True)
        shutil.copytree(src_dir, dest_dir)
        calkit.git.ensure_path_is_ignored(repo, path=os.path.abspath(dest_dir))
    for merge_dir_to_dir in dir_to_dir_merge:
        src_dir, dest_dir = validate_and_split(merge_dir_to_dir)
        if os.path.isfile(dest_dir):
            raise_error(f"Destination path '{dest_dir}' is a file")
        if os.path.isfile(src_dir):
            raise_error(f"Source path '{src_dir}' is a file")
        if not os.path.isdir(dest_dir):
            os.makedirs(dest_dir, exist_ok=True)
        for item in os.listdir(src_dir):
            if item.startswith("."):
                continue
            src_item = os.path.join(src_dir, item)
            dest_item = os.path.join(dest_dir, item)
            if os.path.isdir(src_item):
                shutil.copytree(src_item, dest_item, dirs_exist_ok=True)
            else:
                shutil.copy2(src_item, dest_item)
            calkit.git.ensure_path_is_ignored(repo, path=dest_item)
