"""CLI for creating new objects."""

from __future__ import annotations

import csv
import os
import pathlib
import re
import shutil
import subprocess
import time
from enum import Enum
from typing import Literal

import typer
from typing_extensions import Annotated

import calkit
from calkit.cli import AliasGroup, OptionalValueCommand, raise_error, warn
from calkit.core import ryaml

new_app = typer.Typer(cls=AliasGroup, no_args_is_help=True)


class _NewProjectCommand(OptionalValueCommand):
    optional_value_options = {"--hub": "default", "--cloud": "default"}


def _check_path_dir(path: str):
    """If path is in a subdirectory, check that it exists."""
    dirname = os.path.dirname(path)
    if dirname:
        os.makedirs(dirname, exist_ok=True)


def _person_from_options(
    option: str,
    email: str | None,
    orcid: str | None,
    with_ai: list[str],
    name: str | None = None,
) -> dict | None:
    """Build a ``created_by`` entry from CLI options.

    Returns ``None`` when none were given. Validated through the model so
    a mistyped ORCID or a ``--with-ai`` with nobody to answer for it is
    refused here rather than by the next ``calkit.yaml`` validation.
    """
    from pydantic import ValidationError

    from calkit.models.core import _Person

    if email is None and orcid is None and name is None and not with_ai:
        return None
    # ``with_ai`` is a list, one entry per --with-ai given. A single tool is
    # written as a scalar, which is what the docs show and what reads best
    # in calkit.yaml; several stay a list
    with_ai_value: str | list[str] | None = None
    if len(with_ai) == 1:
        with_ai_value = with_ai[0]
    elif with_ai:
        with_ai_value = with_ai
    try:
        person = _Person(
            email=email, name=name, orcid=orcid, with_ai=with_ai_value
        )
    except ValidationError as e:
        raise_error(
            f"Invalid --{option}: "
            + "; ".join(str(err["msg"]) for err in e.errors())
        )
    return person.model_dump(exclude_none=True)


def _parse_template(
    template: str, hub_url: str
) -> tuple[str, str | None, str | None]:
    """Resolve a template to its name, Git URL, and directory in the repo.

    'owner/project[/dir]', or that under the hub URL, names a project on
    the hub, whose Git URL is looked up later, so it comes back as None.
    An HTTPS or SSH URL works on any host, e.g.,
    'https://github.com/owner/repo/dir'. One repo can hold several
    self-contained example projects, so a template may name a directory
    within it; the first two path segments are the repo. Other URLs,
    e.g., 'file://', are used as is.
    """
    import re

    hub_url = hub_url.rstrip("/")
    for prefix in (hub_url + "/", hub_url.split("://", 1)[-1] + "/"):
        if template.startswith(prefix):
            template = template.removeprefix(prefix)
            break
    m = re.match(r"^(https?://[^/]+/|[\w.-]+@[\w.-]+:)(.+)$", template)
    if m is None and "://" in template:
        return template, template, None
    base, path = m.groups() if m else (None, template)
    parts = path.strip("/").split("/")
    if len(parts) < 2:
        raise_error(f"Template '{template}' should be 'owner/project'")
    parts[1] = parts[1].removesuffix(".git")
    subdir = "/".join(parts[2:]) or None
    url = base + "/".join(parts[:2]) if base else None
    return "/".join(parts), url, subdir


@new_app.command(name="project", cls=_NewProjectCommand)
def new_project(
    path: Annotated[str, typer.Argument(help="Where to create the project.")],
    name: Annotated[
        str | None,
        typer.Option(
            "--name",
            "-n",
            help=(
                "Project name. Will be inferred as kebab-cased directory "
                "name if not provided."
            ),
        ),
    ] = None,
    title: Annotated[
        str | None, typer.Option("--title", help="Project title.")
    ] = None,
    description: Annotated[
        str | None, typer.Option("--description", help="Project description.")
    ] = None,
    hub: Annotated[
        str | None,
        typer.Option(
            "--hub",
            "--cloud",
            help=(
                "Create this project on a Calkit hub (and GitHub). "
                "Optionally takes a hub URL; bare --hub (or the special "
                "value 'default') uses the default_hub config value, "
                "else calkit.io. --cloud is a deprecated alias."
            ),
        ),
    ] = None,
    public: Annotated[
        bool,
        typer.Option(
            "--public",
            help="Create as a public project if --hub is selected.",
        ),
    ] = False,
    git_repo_url: Annotated[
        str | None,
        typer.Option(
            "--git-url",
            help=(
                "Git repo URL. "
                "Usually https://github.com/{your_name}/{project_name}."
            ),
        ),
    ] = None,
    template: Annotated[
        str | None,
        typer.Option(
            "--template",
            "--from",
            "-t",
            help=(
                "Template from which to derive the project: a hub project "
                "as 'owner/project' or its hub URL, or a Git URL on any "
                "host, e.g., 'https://github.com/owner/repo/dir'."
            ),
        ),
    ] = None,
    no_commit: Annotated[
        bool | None,
        typer.Option("--no-commit", help="Do not commit changes to Git."),
    ] = None,
    overwrite: Annotated[
        bool,
        typer.Option(
            "--overwrite",
            "-f",
            help="Overwrite project if one already exists.",
        ),
    ] = False,
    verbose: Annotated[
        bool, typer.Option("--verbose", help="Print verbose output.")
    ] = False,
):
    """Create a new project."""
    import git
    from git.exc import (
        GitCommandError,
        InvalidGitRepositoryError,
        NoSuchPathError,
    )

    from calkit.cli.update import update_devcontainer
    from calkit.dvc import run_dvc_command

    def _configure_identity(repo: git.Repo) -> None:
        for key, value in calkit.git.configure_identity(repo).items():
            typer.echo(f"Set Git {key} to {value} from your hub account")

    docs_url = "https://docs.calkit.org"
    success_message = (
        "\nCongrats on creating your new Calkit project!\n\n"
        "Next, you'll probably want to start building your pipeline.\n\n"
        f"Check out the docs at {docs_url}."
    )
    # Point subsequent hub API calls at the requested instance; 'default'
    # (a bare --hub) keeps the normal resolution: CALKIT_HUB if
    # set, else the default_hub config value, else calkit.io
    if hub is not None and hub != "default":
        if hub in ["test", "local", "staging", "production"]:
            raise_error(
                "--hub takes a hub URL, e.g., https://staging.calkit.io"
            )
        os.environ["CALKIT_HUB"] = hub
        try:
            calkit.hub.get_base_url()
        except ValueError as e:
            raise_error(str(e))
    abs_path = os.path.abspath(path)
    if template and os.path.exists(abs_path):
        raise_error("Must specify a new directory if using --template")
    try:
        repo = calkit.git.get_repo(abs_path)
    except (InvalidGitRepositoryError, NoSuchPathError):
        repo = None
    if hub is not None:
        # Creating on the hub here clones or scaffolds a whole repo, which
        # in a folder of a larger one would nest a second repo inside it
        parent = abs_path
        while not os.path.isdir(parent):
            parent = os.path.dirname(parent)
        try:
            top_dir = calkit.git.get_repo(parent).working_tree_dir
        except (InvalidGitRepositoryError, NoSuchPathError):
            top_dir = None
        if top_dir is not None and os.path.realpath(
            top_dir
        ) != os.path.realpath(abs_path):
            raise_error(
                "This folder is inside a Git repo; create the project "
                "without --hub, then run 'calkit update hub' in it"
            )
    if repo is not None and git_repo_url is None:
        if verbose:
            typer.echo("Detecting Git repo URL from existing repo")
        remote_names = [r.name for r in repo.remotes]
        if remote_names:
            try:
                remote = repo.remotes[
                    remote_names.index("origin")
                    if "origin" in remote_names
                    else 0
                ]
                git_repo_url = remote.url
                # Convert to HTTPS if it's SSH
                if git_repo_url.startswith("git@"):
                    git_repo_url = git_repo_url.replace(
                        "git@github.com:", "https://github.com/"
                    )
                git_repo_url = git_repo_url.removesuffix(".git")
            except Exception as e:
                git_repo_url = None
                raise_error(
                    f"Could not detect Git repo URL from existing repo: {e}"
                )
        elif hub is None:
            raise_error(
                "Existing Git repo has no remotes; "
                "specify --git-url or use --hub to create one"
            )
        # We don't have a project name but do have a Git repo URL, the
        # project name will be the Git repo name lowercased, since that's
        # how the hub will create the project name by default
        if name is None and git_repo_url is not None:
            name = git_repo_url.split("/")[-1].lower()
        # If this isn't a DVC repo, run `dvc init`
        if not os.path.isfile(os.path.join(abs_path, ".dvc", "config")):
            typer.echo("Initializing DVC repository")
            if verbose:
                typer.echo("Running 'dvc init'")
            try:
                result = run_dvc_command(
                    ["init", "-q"],
                    cwd=abs_path,
                )
                if result != 0:
                    raise subprocess.CalledProcessError(result, "dvc init")
            except subprocess.CalledProcessError as e:
                raise_error(f"Failed to initialize DVC repository: {e}")
            # Commit the DVC init changes
            if not no_commit:
                if hub is not None:
                    _configure_identity(repo)
                repo.git.add(".dvc")
                repo.git.commit(["-m", "Initialize DVC"])
    ck_info_fpath = os.path.join(abs_path, "calkit.yaml")
    if os.path.isfile(ck_info_fpath) and not overwrite:
        ck_info = calkit.load_calkit_info(wdir=abs_path)
        # Prefer values explicitly passed on the CLI; fall back to calkit.yaml
        name = name or ck_info.get("name")
        title = title or ck_info.get("title")
        description = description or ck_info.get("description")
        typer.echo(
            "Destination is already a Calkit project; "
            "will use existing project info where possible"
        )
    else:
        ck_info = {}
    if os.path.isdir(abs_path) and os.listdir(abs_path) and repo is None:
        warn(f"{abs_path} is not empty")
    if name is None:
        name = calkit.to_kebab_case(os.path.basename(abs_path))
    if " " in name:
        warn("Invalid name; replacing spaces with hyphens")
        name = name.replace(" ", "-")
    typer.echo(f"Creating project {name}")
    if title is None:
        title = typer.prompt("Enter a title (ex: 'My research project')")
    typer.echo(f"Using title: {title}")
    if hub is not None:
        # The hub should allow None, which will allow us to post just the name
        # NOTE: This will fail if the user hasn't logged into the hub
        # in 6 months, since their GitHub refresh token stored is expired
        # Strip control characters (e.g., stray newlines) the API rejects
        if description is not None:
            description = (
                "".join(
                    " " if (ord(c) < 32 and c != "\t") or ord(c) == 127 else c
                    for c in description
                ).strip()
                or None
            )
        typer.echo("Creating project on the hub")
        try:
            resp = calkit.hub.post(
                "/projects",
                json=dict(
                    name=name,
                    title=title,
                    description=description,
                    git_repo_url=git_repo_url,
                    is_public=public,
                    template=template,
                ),
            )
        except Exception as e:
            msg = f"Posting new project to the hub failed: {e}"
            if (
                git_repo_url is not None
                and "Can only create projects for yourself" in str(e)
            ):
                parts = git_repo_url.rstrip("/").split("/")
                if len(parts) >= 2:
                    detected_owner = parts[-2]
                    msg += (
                        f"\n\nThe owner '{detected_owner}' was detected from "
                        "your Git remote. If this is a GitHub organization, "
                        "make sure the organization exists on the hub "
                        "and that you have write access to it."
                    )
            elif "GitHub App not enabled" in str(e):
                msg += (
                    "\n\nInstall the Calkit GitHub App, or give it access to "
                    "this repo, from "
                    f"{calkit.hub.get_hub_url()}/settings?tab=connected-accounts"
                )
            raise_error(msg)
        # Now clone here
        # Git gets GitHub credentials from the hub, so this machine needs no
        # sign-in to GitHub, which the browser extension can't ask for
        if not os.path.isdir(abs_path):
            subprocess.run(
                [
                    "git",
                    *calkit.git.get_github_credential_args(),
                    "clone",
                    resp["git_repo_url"],
                    abs_path,
                ]
            )
            if os.path.isdir(os.path.join(abs_path, ".git")):
                cloned = calkit.git.get_repo(abs_path)
                calkit.git.configure_github_credentials(cloned)
                _configure_identity(cloned)
        elif repo is None:
            typer.echo("Fetching from newly created Git repo")
            repo = git.Repo.init(abs_path, initial_branch="main")
            repo.git.remote(["add", "origin", resp["git_repo_url"]])
            calkit.git.configure_github_credentials(repo)
            _configure_identity(repo)
            repo.git.fetch()
            checkout_cmd = ["-t", "origin/main"]
            if overwrite:
                checkout_cmd.append("--force")
            try:
                repo.git.checkout(checkout_cmd)
            except GitCommandError as e:
                raise_error(f"Failed to check out main branch: {e}")
        else:
            _configure_identity(repo)
            # Create a calkit.yaml file if one does not exist
            calkit_fpath = os.path.join(abs_path, "calkit.yaml")
            if not os.path.isfile(calkit_fpath):
                typer.echo("Creating calkit.yaml file")
                with open(calkit_fpath, "w", encoding="utf-8") as f:
                    ryaml.dump(
                        dict(
                            owner=resp["owner_account_name"],
                            name=resp["name"],
                            title=resp["title"],
                            description=resp["description"],
                            git_repo_url=resp["git_repo_url"],
                        ),
                        f,
                    )
                calkit.schema.ensure_modeline(calkit_fpath)
                repo.git.add("calkit.yaml")
                if not no_commit:
                    repo.git.commit(
                        ["calkit.yaml", "-m", "Create calkit.yaml"]
                    )
            else:
                # Merge with existing project info in calkit.yaml
                typer.echo("Updating existing calkit.yaml file")
                ck_info = (
                    dict(
                        owner=resp["owner_account_name"],
                        name=resp["name"],
                        title=resp["title"],
                        description=resp["description"],
                        git_repo_url=resp["git_repo_url"],
                    )
                    | ck_info
                )
                with open(calkit_fpath, "w", encoding="utf-8") as f:
                    ryaml.dump(ck_info, f)
                repo.git.add("calkit.yaml")
                if not no_commit and repo.git.diff("--staged"):
                    repo.git.commit(
                        ["calkit.yaml", "-m", "Update calkit.yaml"]
                    )
            # Set Git remote URL to match the one used in the hub repo
            if repo.remotes:
                typer.echo("Updating Git remote URL to match hub repo")
                # Use origin if present, otherwise fall back to the first remote
                remote_names = [r.name for r in repo.remotes]
                existing_remote = repo.remotes[
                    remote_names.index("origin")
                    if "origin" in remote_names
                    else 0
                ]
                current_url = existing_remote.url
                new_url = resp["git_repo_url"]
                if current_url.startswith("git@") and not new_url.startswith(
                    "git@"
                ):
                    new_url = resp["git_repo_url"].replace(
                        "https://github.com/", "git@github.com:"
                    )
                repo.git.remote(["set-url", existing_remote.name, new_url])
            else:
                typer.echo("Adding Git remote URL for hub repo")
                new_url = resp["git_repo_url"]
                repo.git.remote(["add", "origin", new_url])
            # Not for an SSH remote kept above, which doesn't need it
            if new_url.startswith("https://"):
                calkit.git.configure_github_credentials(repo)
        try:
            remote_name = calkit.dvc.configure_remote(wdir=abs_path)
            calkit.dvc.set_remote_auth(remote_name=remote_name, wdir=abs_path)
            if not no_commit and repo is not None:
                dvc_config = os.path.join(abs_path, ".dvc", "config")
                if os.path.isfile(dvc_config) and repo.git.diff(dvc_config):
                    repo.git.add(dvc_config)
                    repo.git.commit(
                        [dvc_config, "-m", "Configure Calkit DVC remote"]
                    )
        except Exception:
            warn("Failed to setup Calkit DVC remote")
        prj = calkit.detect_project_name(wdir=abs_path)
        hub_url = calkit.hub.get_hub_url()
        add_msg = f"\n\nYou can view your project at {hub_url}/{prj}"
        calkit.record_project_path(abs_path)
        typer.echo(success_message + add_msg)
        return
    # If using a template, clone it first
    if template:
        template_name, template_git_url, template_subdir = _parse_template(
            template, calkit.hub.get_hub_url()
        )
        if template_git_url is None:
            project = "/".join(template_name.split("/")[:2])
            # A template this package knows about carries its own repo URL,
            # so the common case needs no hub: no request, no login, and it
            # still works offline once the repo is reachable.
            known = calkit.templates.find_project_template(project)
            if known is not None:
                if verbose:
                    typer.echo(f"Using known template {project}")
                template_git_url = known.git_repo_url
                # One kept in a folder of its repo, among others
                template_subdir = template_subdir or known.subdir
            else:
                typer.echo(f"Fetching Git repo URL for {project} from the hub")
                try:
                    template_git_url = calkit.hub.get(f"/projects/{project}")[
                        "git_repo_url"
                    ]
                except Exception as e:
                    raise_error(
                        f"Could not fetch project {project} from the hub "
                        f"({e}); for a repo not on the hub, pass its URL, "
                        f"e.g., https://github.com/{template_name}"
                    )
        if template_subdir is None:
            # Now clone it
            subprocess.run(["git", "clone", template_git_url, abs_path])
            # Templates should always have DVC initialized, so no need to do
            # that
            repo = calkit.git.get_repo(abs_path)
            git_rev = repo.git.rev_parse("HEAD")
            # Rename origin remote as upstream
            typer.echo("Renaming template remote as upstream")
            repo.git.remote(["rename", "origin", "upstream"])
        else:
            # Only part of the repo is the template, so clone it somewhere
            # else and copy that directory out
            import tempfile

            with tempfile.TemporaryDirectory() as tmpdir:
                clone_path = os.path.join(tmpdir, "template")
                # Only its latest files are copied, so without its history,
                # unless its host can't clone that way
                shallow = subprocess.run(
                    [
                        "git",
                        "clone",
                        "--depth",
                        "1",
                        template_git_url,
                        clone_path,
                    ]
                )
                if shallow.returncode != 0:
                    subprocess.run(
                        ["git", "clone", template_git_url, clone_path],
                        check=True,
                    )
                git_rev = calkit.git.get_repo(clone_path).git.rev_parse("HEAD")
                src_path = os.path.join(clone_path, template_subdir)
                if not os.path.isdir(src_path):
                    raise_error(
                        f"Template '{template_name}' has no directory "
                        f"'{template_subdir}'"
                    )
                shutil.copytree(src_path, abs_path, dirs_exist_ok=True)
            typer.echo("Initializing Git repository")
            subprocess.run(["git", "init", "-q"], cwd=abs_path)
            repo = calkit.git.get_repo(abs_path)
            repo.git.remote(["add", "upstream", template_git_url])
        # Set git repo URL if provided
        if git_repo_url:
            typer.echo("Setting origin remote URL")
            repo.git.remote(["add", "origin", git_repo_url])
        # Update Calkit info in this project
        ck_info = calkit.load_calkit_info(wdir=abs_path)
        ck_info = ck_info | dict(
            name=name,
            title=title,
            description=description,
            git_repo_url=git_repo_url,
            derived_from=dict(
                project=template_name,
                git_repo_url=template_git_url,
                git_rev=git_rev,
            ),
        )
        # The template's questions are kept: an example template's question,
        # its evidence, and the stages that produce it are the working
        # example, and a new project reproduces the same answer from the
        # same pipeline. They're there to be edited or deleted.
        _ = ck_info.pop("owner", None)
        # The template's hub isn't this project's: it would point the CLI
        # there over the user's own default, and a hub adds a folder with a
        # matching hub as a project when its repo is pushed. Connecting to a
        # hub is its own step, e.g., 'calkit update hub'.
        _ = ck_info.pop("hub", None)
        # Write Calkit info
        with open(
            os.path.join(abs_path, "calkit.yaml"), "w", encoding="utf-8"
        ) as f:
            ryaml.dump(ck_info, f)
        calkit.schema.ensure_modeline(os.path.join(abs_path, "calkit.yaml"))
        # Update the README rather than replacing it: a template's README
        # is its instructions, and in a runnable README it is the pipeline
        # itself, so only the title and description are this project's
        readme_fpath = os.path.join(abs_path, "README.md")
        if os.path.isfile(readme_fpath):
            typer.echo("Updating README.md title and description")
            with open(readme_fpath, encoding="utf-8") as f:
                readme_txt = calkit.update_readme_content(
                    f.read(),
                    project_title=title,
                    project_description=description,
                )
        else:
            typer.echo("Generating README.md")
            readme_txt = calkit.make_readme_content(
                project_name=name,
                project_title=title,
                project_description=description,
            )
        with open(readme_fpath, "w", encoding="utf-8", newline="\n") as f:
            f.write(readme_txt)
        # Update DVC remote
        # TODO: This will fail because we don't know this user's account name
        typer.echo("Updating Calkit DVC remote")
        try:
            calkit.dvc.configure_remote(wdir=abs_path)
        except ValueError:
            warn(
                "Could not update Calkit DVC remote since "
                "no Git repo URL was provided"
            )
            warn(
                "You will need to manually run `git remote add origin` "
                "and `calkit config remote`"
            )
            result = run_dvc_command(
                ["remote", "remove", "calkit", "-q"],
                cwd=abs_path,
            )
            if result != 0:
                warn("Failed to remove DVC remote")
        try:
            calkit.dvc.set_remote_auth(wdir=abs_path)
        except Exception:
            warn("Could not set authentication for Calkit DVC remote")
        # Before adding, so what's committed is normalized by the rules
        calkit.write_eol_rules(abs_path)
        # Commit this stuff to Git
        repo.git.add(".")
        calkit.convert_worktree_eol(abs_path)
        if repo.git.diff("--staged"):
            repo.git.commit(["-m", f"Create new project from {template_name}"])
        calkit.record_project_path(abs_path)
        typer.echo(success_message)
        return
    os.makedirs(abs_path, exist_ok=True)
    try:
        repo = calkit.git.get_repo(abs_path)
    except InvalidGitRepositoryError:
        typer.echo("Initializing Git repository")
        subprocess.run(["git", "init", "-q"], cwd=abs_path)
    repo = calkit.git.get_repo(abs_path)
    # Before anything is added, so what's committed is normalized by them
    if calkit.write_eol_rules(abs_path):
        repo.git.add(".gitattributes")
    if not os.path.isfile(os.path.join(abs_path, ".dvc", "config")):
        typer.echo("Initializing DVC repository")
        result = run_dvc_command(
            ["init", "-q"],
            cwd=abs_path,
        )
        if result != 0:
            raise_error("Failed to initialize DVC repository")
    # Create calkit.yaml file
    ck_info = calkit.load_calkit_info(wdir=abs_path)
    ck_info = dict(name=name, title=title, description=description) | ck_info
    with open(
        os.path.join(abs_path, "calkit.yaml"), "w", encoding="utf-8"
    ) as f:
        ryaml.dump(ck_info, f)
    calkit.schema.ensure_modeline(os.path.join(abs_path, "calkit.yaml"))
    repo.git.add("calkit.yaml")
    # Create dev container spec
    update_devcontainer(wdir=abs_path)
    repo.git.add(".devcontainer")
    # Create README
    readme_fpath = os.path.join(abs_path, "README.md")
    if os.path.isfile(readme_fpath) and not overwrite:
        warn("README.md already exists; not modifying")
    else:
        typer.echo("Generating README.md")
        readme_txt = calkit.make_readme_content(
            project_name=name,
            project_title=title,  # type: ignore
            project_description=description,
        )
        with open(readme_fpath, "w", encoding="utf-8") as f:
            f.write(readme_txt)
        repo.git.add("README.md")
    if git_repo_url and not repo.remotes:
        typer.echo(f"Adding Git remote {git_repo_url}")
        repo.git.remote(["add", "origin", git_repo_url])
    elif not git_repo_url and not repo.remotes:
        warn("No Git remotes are configured")
    # Setup Calkit DVC remote
    if repo.remotes:
        typer.echo("Setting up Calkit DVC remote")
        try:
            calkit.dvc.configure_remote(wdir=abs_path)
            calkit.dvc.set_remote_auth(wdir=abs_path)
        except Exception as e:
            warn(f"Failed to set up Calkit DVC remote: {e}")
    # Files written here have this platform's line endings
    calkit.convert_worktree_eol(abs_path)
    if repo.git.diff("--staged") and not no_commit:
        repo.git.commit(["-m", "Initialize Calkit project"])
    calkit.record_project_path(abs_path)
    typer.echo(success_message)


@new_app.command(name="figure|fig")
def new_figure(
    path: str,
    title: Annotated[str, typer.Option("--title")],
    description: Annotated[str | None, typer.Option("--description")] = None,
    stage_name: Annotated[
        str | None,
        typer.Option(
            "--stage",
            help="Name of the pipeline stage that generates this figure.",
        ),
    ] = None,
    cmd: Annotated[
        str | None,
        typer.Option(
            "--cmd", help="Command to add to the stage, if specified."
        ),
    ] = None,
    deps: Annotated[
        list[str], typer.Option("--dep", help="Path to stage dependency.")
    ] = [],
    outs: Annotated[
        list[str],
        typer.Option(
            "--out",
            help=(
                "Path to stage output. "
                "Figure path will be added automatically."
            ),
        ),
    ] = [],
    outs_from_stage: Annotated[
        str | None,
        typer.Option(
            "--deps-from-stage-outs",
            help="Stage name from which to add outputs as dependencies.",
        ),
    ] = None,
    created_by_email: Annotated[
        str | None,
        typer.Option(
            "--created-by-email",
            help=(
                "Email of whoever made this figure, for one drawn by hand "
                "rather than produced by a stage."
            ),
        ),
    ] = None,
    created_by_name: Annotated[
        str | None,
        typer.Option("--created-by-name", help="Their name."),
    ] = None,
    created_by_orcid: Annotated[
        str | None,
        typer.Option(
            "--created-by-orcid", help="ORCID of whoever made this figure."
        ),
    ] = None,
    created_with_ai: Annotated[
        list[str],
        typer.Option(
            "--created-with-ai",
            help=(
                "Generative AI tool they used, e.g. 'Claude Opus 5'. "
                "Repeat for several."
            ),
        ),
    ] = [],
    google_slide: Annotated[
        str | None,
        typer.Option(
            "--google-slide",
            help=(
                "URL of a Google Slides slide to export the figure from, "
                "cropped to what's drawn on it, e.g., a diagram."
            ),
        ),
    ] = None,
    no_commit: Annotated[bool, typer.Option("--no-commit")] = False,
    overwrite: Annotated[
        bool,
        typer.Option(
            "--overwrite",
            "-f",
            help="Overwrite existing figure if one exists.",
        ),
    ] = False,
):
    """Create a new figure."""
    from calkit.dvc import run_dvc_command

    ck_info = calkit.load_calkit_info()
    figures = ck_info.get("figures", [])
    paths = [f.get("path") for f in figures]
    if not overwrite and path in paths:
        raise_error(f"Figure at path {path} already exists")
    elif overwrite and path in paths:
        figures = [fig for fig in figures if fig.get("path") != path]
    if google_slide is not None and (cmd or deps or outs or outs_from_stage):
        raise_error(
            "A figure from a slide is exported by the presentation's stage, "
            "so it takes no command, inputs, or outputs"
        )
    if cmd is not None and stage_name is None:
        raise_error("Stage name must be provided if command is specified")
    if (deps or outs or outs_from_stage) and not cmd:
        raise_error("Command must be provided")
    if (deps or outs or outs_from_stage) and not stage_name:
        raise_error("Stage name must be provided")
    created_by = _person_from_options(
        "created-by",
        created_by_email,
        created_by_orcid,
        created_with_ai,
        name=created_by_name,
    )
    obj: dict = dict(path=path, title=title)
    if description is not None:
        obj["description"] = description
    if google_slide is not None:
        from calkit.google import add_slide_figure_from_url

        # The figure's stage is found from its outputs
        add_slide_figure_from_url(ck_info, google_slide, path, stage_name)
    elif stage_name is not None:
        obj["stage"] = stage_name
    if created_by is not None:
        obj["created_by"] = created_by
    if cmd:
        if outs_from_stage:
            pipeline = calkit.dvc.read_pipeline()
            stages = pipeline.get("stages", {})
            if outs_from_stage not in stages:
                raise_error(f"Stage {outs_from_stage} does not exist")
            stage = stages[outs_from_stage]
            if "foreach" in stage:
                for val in stage["foreach"]:
                    for out in stage.get("do", {}).get("outs", []):
                        deps.append(out.replace("${item}", val))
            else:
                deps += stage.get("outs", [])
        if path not in outs:
            outs.append(path)
        deps_cmd = []
        for dep in deps:
            deps_cmd += ["-d", dep]
        outs_cmd = []
        for out in outs:
            outs_cmd += ["-o", out]
        result = run_dvc_command(
            [
                "stage",
                "add",
                "-n",
                stage_name,
            ]
            + (["-f"] if overwrite else [])
            + deps_cmd
            + outs_cmd
            + [cmd]
        )
        if result != 0:
            raise_error(f"Failed to add figure {obj}")
    figures.append(obj)
    ck_info["figures"] = figures
    with open("calkit.yaml", "w", encoding="utf-8") as f:
        ryaml.dump(ck_info, f)
    if not no_commit:
        repo = calkit.git.get_repo()
        repo.git.add("calkit.yaml")
        if cmd:
            repo.git.add("dvc.yaml")
        if google_slide is not None:
            repo.git.add(".calkit/google")
        if repo.git.diff("--staged"):
            repo.git.commit(["-m", f"Add figure {path}"])


def _new_simple_artifact(
    kind: Literal["results", "presentations"],
    path: str,
    title: str | None,
    description: str | None,
    stage_name: str | None,
    no_commit: bool,
    overwrite: bool,
    obj_kind: str | None = None,
    key: str | None = None,
    name: str | None = None,
) -> None:
    """Declare a simple artifact (path/title/description/stage) in calkit.yaml."""
    singular = kind.rstrip("s")
    ck_info = calkit.load_calkit_info()
    objects = ck_info.get(kind, [])
    # Results are identified by path and key together, since several can read
    # different values out of one file; everything else is just its path
    existing = [(o.get("path"), o.get("key")) for o in objects]
    if (path, key) in existing:
        if not overwrite:
            at_key = f" with key {key}" if key is not None else ""
            raise_error(
                f"{singular.capitalize()} at path {path}{at_key} "
                "already exists"
            )
        objects = [
            o for o in objects if (o.get("path"), o.get("key")) != (path, key)
        ]
    obj = dict(path=path)
    if name is not None:
        obj["name"] = name
    if key is not None:
        obj["key"] = key
    if title is not None:
        obj["title"] = title
    if obj_kind is not None:
        obj["kind"] = obj_kind
    if description is not None:
        obj["description"] = description
    if stage_name is not None:
        obj["stage"] = stage_name
    objects.append(obj)
    ck_info[kind] = objects
    with open("calkit.yaml", "w", encoding="utf-8") as f:
        ryaml.dump(ck_info, f)
    if not no_commit:
        repo = calkit.git.get_repo()
        repo.git.add("calkit.yaml")
        if repo.git.diff("--staged"):
            repo.git.commit(["-m", f"Add {singular} {path}"])


@new_app.command(name="result")
def new_result(
    path: str,
    name: Annotated[
        str | None,
        typer.Option(
            "--name",
            help=(
                "Short handle for referring to this result, which stays "
                "stable if the file is renamed."
            ),
        ),
    ] = None,
    title: Annotated[str | None, typer.Option("--title")] = None,
    key: Annotated[
        str | None,
        typer.Option(
            "--key",
            help=(
                "Path to the value within the file, e.g., 'metrics.mean'. "
                "Omit if the whole file is the result."
            ),
        ),
    ] = None,
    description: Annotated[str | None, typer.Option("--description")] = None,
    stage_name: Annotated[
        str | None,
        typer.Option(
            "--stage",
            help="Name of the pipeline stage that generates this result.",
        ),
    ] = None,
    no_commit: Annotated[bool, typer.Option("--no-commit")] = False,
    overwrite: Annotated[
        bool,
        typer.Option(
            "--overwrite",
            "-f",
            help="Overwrite existing result if one exists.",
        ),
    ] = False,
):
    """Declare a new result."""
    _new_simple_artifact(
        "results",
        path,
        title,
        description,
        stage_name,
        no_commit,
        overwrite,
        key=key,
        name=name,
    )


@new_app.command(name="presentation|pres")
def new_presentation(
    path: Annotated[
        str,
        typer.Argument(
            help=(
                "Path for the presentation. "
                "With a template, its source, or a folder for it."
            )
        ),
    ],
    title: Annotated[str, typer.Option("--title")],
    description: Annotated[str | None, typer.Option("--description")] = None,
    kind: Annotated[
        str | None,
        typer.Option(
            "--kind",
            help="Kind of presentation, either 'slides' or 'poster'.",
        ),
    ] = None,
    stage_name: Annotated[
        str | None,
        typer.Option(
            "--stage",
            help="Name of the pipeline stage that generates this presentation.",
        ),
    ] = None,
    template: Annotated[
        str | None,
        typer.Option(
            "--template",
            "-t",
            help=(
                "Template to start its source from, e.g., 'latex/beamer', "
                "with a stage that builds it, as 'calkit new document' does."
            ),
        ),
    ] = None,
    environment: Annotated[
        str | None,
        typer.Option(
            "--environment",
            "-e",
            help="Environment for its stage, when creating it.",
        ),
    ] = None,
    myst: Annotated[
        bool,
        typer.Option(
            "--myst",
            help="Start a .md source as MyST (front matter) rather than "
            "plain Markdown.",
        ),
    ] = False,
    no_commit: Annotated[bool, typer.Option("--no-commit")] = False,
    overwrite: Annotated[
        bool,
        typer.Option(
            "--overwrite",
            "-f",
            help="Overwrite existing presentation if one exists.",
        ),
    ] = False,
) -> None:
    """Declare a new presentation, or, with a template, create one."""
    import posixpath

    if kind is not None and kind not in ["slides", "poster"]:
        raise_error("Presentation kind must be either 'slides' or 'poster'")
    is_source = posixpath.splitext(path)[1].lower() in [
        ".tex",
        ".typ",
        ".qmd",
        ".md",
        ".markdown",
    ]
    # An existing source is declared, as before documents could be created
    creating = template is not None or (is_source and not os.path.exists(path))
    if creating and template is None and kind is None:
        raise_error("--kind is required to create a presentation")
    if creating:
        import calkit.templates

        template_obj = None
        if template is not None:
            try:
                template_obj = calkit.templates.get_template(template)
            except ValueError:
                raise_error(f"Template '{template}' does not exist")
        # Its kind, if not given, is the one presentation kind it's for
        if kind is None and template_obj is not None:
            kinds = [
                k
                for k in template_obj.get_document_kinds()
                if k in ["slides", "poster"]
            ]
            if len(kinds) != 1:
                raise_error(f"'{template}' is not for a presentation")
            kind = kinds[0]
        # A folder gets the template's document
        target = getattr(template_obj, "target", None)
        if not posixpath.splitext(path)[1] and target:
            path = posixpath.join(path, target)
        _new_document(
            path=path,
            title=title,
            description=description,
            myst=myst,
            kind=kind,
            template=template,
            stage_name=stage_name,
            environment=environment,
            no_commit=no_commit,
            overwrite=overwrite,
        )
        return
    if environment is not None:
        raise_error("--environment only applies when creating its source")
    if myst:
        raise_error("--myst only applies to a .md source")
    _new_simple_artifact(
        "presentations",
        path,
        title,
        description,
        stage_name,
        no_commit,
        overwrite,
        obj_kind=kind,
    )


@new_app.command(name="document|doc")
def new_document(
    path: Annotated[
        str,
        typer.Argument(
            help=(
                "Path for the document. Its extension sets the format: "
                ".tex (LaTeX), .qmd (Quarto), .typ (Typst), or .md "
                "(Markdown or MyST)."
            )
        ),
    ],
    title: Annotated[
        str, typer.Option("--title", help="Title of the document.")
    ],
    description: Annotated[
        str | None,
        typer.Option("--description", help="Description of the document."),
    ] = None,
    myst: Annotated[
        bool,
        typer.Option(
            "--myst",
            help="Start a .md document as MyST (front matter) rather than "
            "plain Markdown.",
        ),
    ] = False,
    template: Annotated[
        str | None,
        typer.Option(
            "--template",
            "-t",
            help=(
                "Template to start from, of the document's format, e.g., "
                "'latex/article' or 'typst/arxiv'."
            ),
        ),
    ] = None,
    stage_name: Annotated[
        str | None,
        typer.Option(
            "--stage",
            help="Name of the pipeline stage to add that builds it, e.g., "
            "'paper'; its folder's name, or with none, its own, by default.",
        ),
    ] = None,
    no_stage: Annotated[
        bool,
        typer.Option("--no-stage", help="Don't add a stage that builds it."),
    ] = False,
    environment: Annotated[
        str | None,
        typer.Option(
            "--environment",
            "-e",
            help="Environment for its stage, which should provide its "
            "format's tool; for LaTeX, the project's TeX Live environment "
            "or a new one, and otherwise this machine's (`_system`), by "
            "default.",
        ),
    ] = None,
    no_commit: Annotated[
        bool,
        typer.Option(
            "--no-commit", help="Do not commit resulting changes to the repo."
        ),
    ] = False,
    overwrite: Annotated[
        bool,
        typer.Option(
            "--overwrite", "-f", help="Overwrite the file if it exists."
        ),
    ] = False,
) -> None:
    """Create a new document and a stage that builds it.

    For a publication or presentation, use 'calkit new publication' or
    'calkit new presentation' with its source as the path.
    """
    _new_document(
        path=path,
        title=title,
        description=description,
        myst=myst,
        template=template,
        stage_name=stage_name,
        no_stage=no_stage,
        environment=environment,
        no_commit=no_commit,
        overwrite=overwrite,
    )


def _new_document(
    path: str,
    title: str,
    description: str | None = None,
    myst: bool = False,
    kind: str | None = None,
    template: str | None = None,
    stage_name: str | None = None,
    no_stage: bool = False,
    environment: str | None = None,
    no_commit: bool = False,
    overwrite: bool = False,
) -> None:
    """Create a document from a starter for its format, or a template, with
    a stage that builds it, declared as a publication or presentation of a
    kind, if given, or otherwise only if it'd not be found without being.
    """
    import json
    import posixpath
    import tempfile
    from typing import get_args

    import calkit.templates
    import calkit.typst
    from calkit.latex import escape_tex
    from calkit.models.core import (
        PresentationKind,
        PublicationKind,
        is_detected_document,
    )

    def check_inside(rel: str) -> None:
        # Where it resolves, since a symlink could send a write anywhere
        real = os.path.realpath(rel)
        root = os.path.realpath(".")
        git_dir = os.path.join(root, ".git")
        if not (real == root or real.startswith(root + os.sep)) or (
            real == git_dir or real.startswith(git_dir + os.sep)
        ):
            raise_error(f"{rel} is outside the project")

    # Check inputs
    posix_path = pathlib.PurePosixPath(path.replace("\\", "/"))
    if (
        posix_path.is_absolute()
        or ".." in posix_path.parts
        or ".git" in posix_path.parts
    ):
        raise_error("Document path must be inside the project")
    path = posix_path.as_posix()
    check_inside(path)
    if posix_path.suffix.lower() == ".typ":
        check_inside(
            posixpath.join(posixpath.dirname(path), calkit.typst.LIBRARY_FNAME)
        )
    ext = posix_path.suffix.lower()
    if ext not in [".tex", ".qmd", ".typ", ".md", ".markdown"]:
        raise_error(
            f"Unknown document format '{ext or path}'; "
            "use .tex, .qmd, .typ, or .md"
        )
    if myst and ext not in [".md", ".markdown"]:
        raise_error("--myst only applies to .md documents")
    if kind is None:
        declared_in = "documents"
    elif kind in get_args(PublicationKind):
        declared_in = "publications"
    elif kind in get_args(PresentationKind):
        declared_in = "presentations"
    else:
        kinds = get_args(PublicationKind) + get_args(PresentationKind)
        raise_error(
            f"Unknown document kind '{kind}'; use one of: {', '.join(kinds)}"
        )
    if posix_path.name == calkit.typst.LIBRARY_FNAME:
        raise_error(
            f"{calkit.typst.LIBRARY_FNAME} is Calkit's Typst library; "
            "name the document something else"
        )
    # Slides and posters start from their format's starter, if it has one
    if template is None and kind is not None:
        template = {
            (".tex", "slides"): "latex/beamer",
            (".tex", "poster"): "latex/beamerposter",
            (".typ", "slides"): "typst/slides",
            (".typ", "poster"): "typst/poster",
        }.get((ext, kind))
    template_obj = None
    if template is not None:
        template_obj = calkit.templates.find_template(template)
        formats = {".tex": "latex", ".typ": "typst"}
        if template_obj is None or template_obj.kind != formats.get(ext):
            raise_error(f"No {ext} template '{template}'")
        suited = template_obj.get_document_kinds()
        if kind is not None and kind not in suited:
            raise_error(
                f"Template '{template}' is for {', '.join(suited)}, not {kind}"
            )
    if no_stage and stage_name is not None:
        raise_error("Specify only one of --stage or --no-stage")
    # A stage is added unless asked not to, or, unless one is named, the
    # format has nothing to build it here
    stage_kind = None
    stage_env = environment or "_system"
    if not no_stage:
        stage_kind = {".tex": "latex", ".typ": "typst", ".qmd": "quarto"}.get(
            ext, "myst" if myst else None
        )
        problem = None
        if stage_kind is None:
            problem = (
                "Plain Markdown has no stage to build it; use --myst for MyST"
            )
        elif stage_kind == "myst":
            import calkit.myst

            if calkit.myst.get_target_paths(path)[0] is None:
                problem = (
                    "A MyST stage needs a myst.yml in the document's folder "
                    "or one above it, e.g., from 'myst init'"
                )
        if problem is not None and stage_name is not None:
            raise_error(problem)
        if problem is not None:
            stage_kind = None
    ck_info = calkit.load_calkit_info()
    if stage_kind is not None:
        import re

        import calkit.environments

        stages = (ck_info.get("pipeline") or {}).get("stages") or {}
        if stage_name is not None and stage_name in stages:
            raise_error(f"Stage '{stage_name}' already exists")
        if stage_name is None:
            base = posix_path.parent.name or posix_path.stem
            base = re.sub(r"[^\w-]+", "-", base).strip("-") or "document"
            stage_name, n = base, 1
            while stage_name in stages:
                n += 1
                stage_name = f"{base}-{n}"
        envs = ck_info.get("environments") or {}
        for env_name in stage_env.split(calkit.environments.COMPOSITE_ENV_SEP):
            if env_name != "_system" and env_name not in envs:
                raise_error(f"Environment '{env_name}' does not exist")
        # LaTeX builds in a TeX Live environment, so TeX needn't be
        # installed on the machine: the project's, else a new one
        if environment is None and stage_kind == "latex":
            from calkit.environments.texlive import DEFAULT_ENVIRONMENT
            from calkit.templates import LatexTemplate

            texlive = [
                n
                for n, e in envs.items()
                if isinstance(e, dict) and e.get("kind") == "texlive"
            ]
            if texlive:
                stage_env = texlive[0]
            else:
                stage_env, n = "tex", 1
                while stage_env in envs:
                    n += 1
                    stage_env = f"tex-{n}"
                env = dict(DEFAULT_ENVIRONMENT)
                if isinstance(template_obj, LatexTemplate) and (
                    template_obj.packages
                ):
                    env["packages"] = list(template_obj.packages)
                calkit.set_yaml_item(envs, stage_env, env)
                ck_info["environments"] = envs
    # Declared by the file its stage builds it into, e.g., its PDF, the
    # one it'd be exported as, or by itself without one
    built_path = None
    if stage_kind is not None:
        from calkit.models.pipeline import get_document_paths

        built_path = get_document_paths(
            {"kind": stage_kind, "environment": stage_env, "target_path": path}
        )[1]
    for section in ["documents", "publications", "presentations"]:
        for obj in ck_info.get(section) or []:
            if isinstance(obj, dict) and obj.get("path") in [path, built_path]:
                singular = section.removesuffix("s")
                raise_error(
                    f"{obj['path']} is already declared as a {singular}"
                )
    # Or a document a stage builds, which isn't declared
    for name, s in (
        (ck_info.get("pipeline") or {}).get("stages") or {}
    ).items():
        target = s.get("target_path") if isinstance(s, dict) else None
        if isinstance(target, str) and posixpath.normpath(
            posixpath.join(str(s.get("wdir") or ""), target)
        ) == posixpath.normpath(path):
            raise_error(f"{path} is already built by stage '{name}'")
    if os.path.exists(path) and not overwrite:
        raise_error(f"{path} already exists")
    # Write the starter file, or the template's, with its other files beside
    # it
    title_line = " ".join(title.split())
    template_files: dict[str, bytes] = {}
    if template_obj is not None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            calkit.templates.use_template(
                name=template,  # type: ignore[arg-type]
                dest_dir=os.path.join(tmp_dir, "t"),
                title=escape_tex(title_line) if ext == ".tex" else title_line,
            )
            target = getattr(template_obj, "target")
            for fname in sorted(os.listdir(os.path.join(tmp_dir, "t"))):
                if fname == ".gitignore":
                    continue
                with open(os.path.join(tmp_dir, "t", fname), "rb") as f:
                    data = f.read()
                if fname == target:
                    content = data.decode("utf-8")
                else:
                    dest = posixpath.join(posixpath.dirname(path), fname)
                    check_inside(dest)
                    if os.path.exists(dest) and not overwrite:
                        raise_error(f"{dest} already exists")
                    template_files[dest] = data
    elif ext == ".tex":
        content = (
            "\\documentclass{article}\n\n"
            f"\\title{{{escape_tex(title_line)}}}\n\n"
            "\\begin{document}\n\n"
            "\\maketitle\n\n"
            "Start writing here.\n\n"
            "\\end{document}\n"
        )
    elif ext == ".typ":
        # A JSON string is a valid Typst string
        typst_title = json.dumps(title_line, ensure_ascii=False)
        content = (
            f'#import "{calkit.typst.LIBRARY_FNAME}": *\n\n'
            f"#set document(title: {typst_title})\n\n"
            f'#align(center, text(17pt, weight: "bold", {typst_title}))\n\n'
            "Start writing here.\n"
        )
    elif ext == ".qmd" and kind == "slides":
        # A JSON string is a valid YAML double-quoted scalar
        yaml_title = json.dumps(title_line, ensure_ascii=False)
        content = (
            f"---\ntitle: {yaml_title}\nformat: revealjs\n---\n\n"
            "## First slide\n\n- Start writing here.\n"
        )
    elif ext == ".qmd" or myst:
        yaml_title = json.dumps(title_line, ensure_ascii=False)
        content = f"---\ntitle: {yaml_title}\n---\n\n"
    else:
        content = f"# {title_line}\n"
    _check_path_dir(path)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    for dest, data in template_files.items():
        with open(dest, "wb") as f:
            f.write(data)
    added = [path, "calkit.yaml"] + list(template_files)
    # With Calkit's library where it imports it, so it compiles before the
    # pipeline has
    if ext == ".typ":
        for lib in calkit.typst.get_library_paths(content, path):
            if calkit.typst.write_library(lib):
                added.append(lib)
    # Its entry in calkit.yaml, as a publication or presentation if it's
    # one, with the stage building it
    doc = dict(path=built_path or path, title=title)
    if kind is not None:
        doc["kind"] = kind
    if description is not None:
        doc["description"] = description
    if stage_kind is not None and stage_name is not None:
        import calkit.models.pipeline as pipeline_models

        doc["stage"] = stage_name
        stage: pipeline_models.Stage
        if stage_kind == "latex":
            stage = pipeline_models.LatexStage(
                environment=stage_env,
                target_path=path,
                inputs=_add_detected_latex_inputs(path, []),  # type: ignore
            )
        elif stage_kind == "typst":
            stage = pipeline_models.TypstStage(
                environment=stage_env, target_path=path
            )
        elif stage_kind == "quarto":
            stage = pipeline_models.QuartoStage(
                environment=stage_env, target_path=path
            )
        else:
            stage = pipeline_models.MystStage(
                environment=stage_env, target_path=path
            )
        pipeline = ck_info.setdefault("pipeline", {})
        if not isinstance(pipeline.get("stages"), dict):
            pipeline["stages"] = {}
        pipeline["stages"][stage_name] = stage.to_ck_dict()
    # A plain document is found from its folder or stage, titled as it
    # titles itself, so it's only declared when nothing else would find it
    # or it has a description
    if (
        kind is not None
        or description is not None
        or not is_detected_document(path, staged="stage" in doc)
    ):
        docs = ck_info.get(declared_in) or []
        docs.append(doc)
        ck_info[declared_in] = docs
    with open("calkit.yaml", "w", encoding="utf-8") as f:
        ryaml.dump(ck_info, f)
    if not no_commit:
        repo = calkit.git.get_repo()
        # Absolute since Git runs from the repo root, which may be above
        # a subproject
        repo.git.add([os.path.abspath(p) for p in added])
        if repo.git.diff("--staged"):
            repo.git.commit(["-m", f"Add document {path}"])


@new_app.command(name="google-slides")
def new_google_slides(
    title: Annotated[str, typer.Option("--title", help="Its title.")],
    path: Annotated[
        str,
        typer.Option(
            "--path", help="PDF to export it to, e.g., 'poster/poster.pdf'."
        ),
    ],
    kind: Annotated[
        str | None,
        typer.Option(
            "--kind",
            help="Kind of presentation, either 'slides' or 'poster'.",
        ),
    ] = None,
    stage_name: Annotated[
        str | None,
        typer.Option(
            "--stage",
            help="Name of the stage that exports it. Defaults to 'export-' "
            "and the PDF's name.",
        ),
    ] = None,
    figures: Annotated[
        list[str],
        typer.Option(
            "--figure",
            help="Project figure to put in it, a PNG, JPEG, or GIF.",
        ),
    ] = [],
    no_pptx: Annotated[
        bool,
        typer.Option(
            "--no-pptx", help="Don't keep a PowerPoint copy in the project."
        ),
    ] = False,
    no_commit: Annotated[bool, typer.Option("--no-commit")] = False,
) -> None:
    """Create a Google Slides presentation and add it to the project, with a
    stage that exports it.
    """
    import calkit.google
    from calkit.google import add_project_file, get_hub_response

    # Checked before it's created, so one that can't be added isn't left
    # behind in Drive
    stand_in = {
        "id": "x" * 20,
        "title": title,
        "kind": "presentation",
        "url": calkit.google.get_file_url("presentation", "x" * 20),
    }
    try:
        calkit.google.add_slides_presentation(
            calkit.load_calkit_info(),
            stand_in,
            path=path,
            kind=kind,
            stage_name=stage_name,
            figures=figures,
            pptx=not no_pptx,
        )
    except ValueError as e:
        raise_error(str(e))
    try:
        info = get_hub_response(
            "post", "/user/google/presentations", json={"title": title}
        )
    except Exception as e:
        raise_error(f"Failed to create the presentation: {e}")
    add_project_file(
        info,
        outputs=[path] + ([] if no_pptx else [path[:-4] + ".pptx"]),
        stage_name=stage_name,
        figures=figures,
        presentation_kind=kind,
        no_commit=no_commit,
    )


@new_app.command(name="google-docs-sync")
def new_google_docs_sync(
    url: Annotated[str, typer.Argument(help="The document's URL.")],
    path: Annotated[
        str,
        typer.Argument(
            help="Markdown file to keep the same as it, e.g., "
            "'docs/methods.md'."
        ),
    ],
    no_comments: Annotated[
        bool,
        typer.Option(
            "--no-comments", help="Leave its comments out of the file."
        ),
    ] = False,
    overwrite: Annotated[
        bool,
        typer.Option(
            "--overwrite",
            help="Replace a file that's different from the document.",
        ),
    ] = False,
    no_commit: Annotated[bool, typer.Option("--no-commit")] = False,
) -> None:
    """Keep a Markdown file the same as a Google Docs document, so it can be
    edited in either place.

    The file is written from the document, and 'calkit sync' then brings
    edits in from Google Docs and sends the project's. To only bring them in,
    use 'calkit import google-docs'.
    """
    from calkit.syncs import new_google_docs_sync

    new_google_docs_sync(
        url,
        path,
        comments=not no_comments,
        overwrite=overwrite,
        no_commit=no_commit,
    )


@new_app.command("question")
def new_question(
    question: str,
    commit: Annotated[bool, typer.Option("--commit")] = False,
):
    """Add a new question."""
    ck_info = calkit.load_calkit_info()
    questions = ck_info.get("questions", [])
    if question in questions:
        raise ValueError("Question already exists")
    if not question.endswith("?"):
        raise ValueError("Questions must end with a question mark")
    questions.append(question)
    ck_info["questions"] = questions
    with open("calkit.yaml", "w", encoding="utf-8") as f:
        ryaml.dump(ck_info, f)
    if commit:
        repo = calkit.git.get_repo()
        repo.git.add("calkit.yaml")
        repo.git.commit(["-m", "Add question"])


@new_app.command(name="subproject")
def new_subproject(
    path: Annotated[
        str,
        typer.Argument(help="Folder for the subproject, in this project."),
    ],
    name: Annotated[
        str | None,
        typer.Option(
            "--name",
            "-n",
            help="Name, unique in this project; defaults to the folder's.",
        ),
    ] = None,
    title: Annotated[
        str | None,
        typer.Option(
            "--title", "-t", help="Title; defaults to the folder's name."
        ),
    ] = None,
    description: Annotated[
        str | None,
        typer.Option("--description", "-d", help="Description."),
    ] = None,
    no_commit: Annotated[
        bool, typer.Option("--no-commit", help="Do not commit the changes.")
    ] = False,
) -> None:
    """Create a subproject in a folder of this project.

    A subproject's pipeline runs and is checked with this project's, and it
    shares this project's Git repo and DVC storage. A folder that already
    holds a project is made a subproject, keeping its calkit.yaml.
    """
    import posixpath

    import calkit.schema

    if not os.path.isfile("calkit.yaml"):
        raise_error(
            "No calkit.yaml here; run this from the folder of the project "
            "the subproject belongs to"
        )
    path = posixpath.normpath(path.replace("\\", "/"))
    if posixpath.isabs(path) or path in (".", "..") or path.startswith("../"):
        raise_error(f"'{path}' isn't a folder in this project")
    ck_info = calkit.load_calkit_info()
    subprojects = ck_info.get("subprojects") or []
    listed = [
        posixpath.normpath(s["path"] if isinstance(s, dict) else str(s))
        for s in subprojects
    ]
    if path in listed:
        raise_error(f"'{path}' is already a subproject")
    # A folder that already holds a project keeps what its calkit.yaml says,
    # apart from what's given here
    sub_ck_fpath = os.path.join(path, "calkit.yaml")
    exists = os.path.isfile(sub_ck_fpath)
    if exists:
        sub_info = calkit.load_calkit_info(wdir=path)
        typer.echo(f"Making the project in '{path}' a subproject")
    else:
        folder = posixpath.basename(path)
        sub_info = {
            "name": calkit.to_kebab_case(folder),
            "title": folder.replace("-", " ").replace("_", " ").capitalize(),
        }
        typer.echo(f"Creating subproject in '{path}'")
    for key, value in [
        ("name", name),
        ("title", title),
        ("description", description),
    ]:
        if value is not None:
            sub_info[key] = value
    # The name is part of the subproject's URL on a hub, under this one's
    sub_name = str(sub_info.get("name") or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,254}", sub_name):
        raise_error(
            f"'{sub_name}' can't be a subproject's name; give one with "
            "--name, at least 3 letters, numbers, dots, dashes, or "
            "underscores, starting with a letter or number"
        )
    if not exists:
        os.makedirs(path, exist_ok=True)
    if not exists or name or title or description is not None:
        with open(sub_ck_fpath, "w", encoding="utf-8") as f:
            ryaml.dump(sub_info, f)
        calkit.schema.ensure_modeline(sub_ck_fpath)
    entry = {"path": path}
    if description is not None:
        entry["description"] = description
    subprojects.append(entry)
    ck_info["subprojects"] = subprojects
    with open("calkit.yaml", "w", encoding="utf-8") as f:
        ryaml.dump(ck_info, f)
    if not no_commit:
        repo = calkit.git.get_repo()
        # Git runs from the top of the repo, which this project may be in a
        # folder of
        here = os.path.relpath(
            os.getcwd(), str(repo.working_tree_dir)
        ).replace(os.sep, "/")
        fpaths = [
            posixpath.normpath(posixpath.join(here, f))
            for f in ["calkit.yaml", posixpath.join(path, "calkit.yaml")]
        ]
        repo.git.add(fpaths)
        repo.git.commit(["-m", f"Add subproject {path}", "--", *fpaths])


@new_app.command(name="ref-value")
def new_ref_value(
    key: Annotated[str, typer.Argument(help="Citation key of the reference.")],
    name: Annotated[
        str,
        typer.Argument(
            help="A name for the value, unique within the reference."
        ),
    ],
    value: Annotated[
        str,
        typer.Option("--value", help="The value, as the reference gives it."),
    ],
    page: Annotated[
        int | None,
        typer.Option(
            "--page", help="The page of the reference's PDF, counting from 1."
        ),
    ] = None,
    context: Annotated[
        str | None,
        typer.Option(
            "--context",
            help="The passage the value is used in, copied from the "
            "reference.",
        ),
    ] = None,
    description: Annotated[
        str | None,
        typer.Option("--description", "-d", help="What the value is."),
    ] = None,
    collection: Annotated[
        str | None,
        typer.Option(
            "--collection",
            help="The reference collection, e.g., references.bib, if the key "
            "is in more than one.",
        ),
    ] = None,
    no_check: Annotated[
        bool,
        typer.Option(
            "--no-check", help="Don't check it against the reference's PDF."
        ),
    ] = False,
) -> None:
    """Record a value a document quotes from a reference, to cite with
    \\ckrefval.

    It's checked against the reference's PDF, if one can be found, unless
    --no-check is given.
    """
    import calkit.references.values

    ck_info = calkit.load_calkit_info()
    parsed: str | int | float = value
    for kind in (int, float):
        try:
            parsed = kind(value)
            break
        except ValueError:
            continue
    try:
        collection = calkit.references.values.add_value(
            ck_info,
            key=key,
            name=name,
            value=parsed,
            page=page,
            context=context,
            description=description,
            collection=collection,
        )
    except ValueError as e:
        raise_error(str(e))
    if not no_check:
        from calkit.references import load_collections

        entry = load_collections(paths=[collection]).get(collection, {})
        source = calkit.references.values.get_pdf(
            collection,
            key,
            entry=entry.get(key),
            file=calkit.references.values.get_entry_file(
                next(
                    c
                    for c in ck_info["references"]
                    if isinstance(c, dict) and c.get("path") == collection
                ),
                key,
            ),
            download=True,
        )
        if source is None:
            warn(f"Couldn't find a PDF of '{key}' to check it against")
        else:
            problem = calkit.references.values.check_value(
                calkit.references.values.read_pdf_pages(source.path),
                parsed,
                page=page,
                context=context,
            )
            if problem is not None:
                raise_error(
                    f"Not added, since in {source.source}, {problem}; "
                    "use --no-check to add it anyway"
                )
    calkit.save_calkit_info(ck_info)
    # What documents read the values from
    calkit.references.values.write_values_file(ck_info)
    typer.echo(f"Added '{name}' to '{key}' in {collection}")
    typer.echo(
        f"Quote it with \\ckrefval{{{key}}}{{{name}}} in LaTeX, "
        f"{{{{< ckrefval {key} {name} >}}}} in Quarto, or "
        f"<!-- ckrefval {key} {name} --><!-- /ckrefval --> in a Markdown "
        "stage's document, and cite the reference as usual"
    )


@new_app.command(name="comment")
def new_comment(
    path: Annotated[
        str,
        typer.Argument(
            help="File to comment in, or a PDF, whose comments go in its "
            "review file."
        ),
    ],
    text: Annotated[str, typer.Option("--text", "-m", help="The comment.")],
    line: Annotated[
        int | None,
        typer.Option(
            "--line",
            "-l",
            help="A line in, or just above, the paragraph to comment on; for "
            "a PDF, the line number printed in its margin, if any.",
        ),
    ] = None,
    page: Annotated[
        int | None,
        typer.Option("--page", help="For a PDF, the page it's about."),
    ] = None,
    highlight: Annotated[
        str | None,
        typer.Option(
            "--highlight", help="Rendered text in the paragraph it's about."
        ),
    ] = None,
    section: Annotated[
        str | None,
        typer.Option(
            "--section",
            help="For a PDF, the review's comments section to add it to "
            "(e.g., major or minor), made if missing; defaults to the last.",
        ),
    ] = None,
    occ: Annotated[
        int,
        typer.Option(
            "--occ", help="Which occurrence of the highlight text, from 0."
        ),
    ] = 0,
    column: Annotated[
        int | None,
        typer.Option(
            "--column",
            help="Where the highlight starts on --line, from 0, to set --occ "
            "from; it's dropped where it can't go, e.g., in Quarto code.",
        ),
    ] = None,
    author: Annotated[
        str | None,
        typer.Option("--author", help="Defaults to Git's user.name."),
    ] = None,
    email: Annotated[
        str | None,
        typer.Option("--email", help="Defaults to Git's user.email."),
    ] = None,
    as_json: Annotated[
        bool, typer.Option("--json", help="Output the thread as JSON.")
    ] = False,
) -> None:
    """Start a review comment thread above a paragraph of a LaTeX, Typst,
    or Markdown document, or after the text it's about in a Quarto
    document, printing its ID.

    A comment on a PDF is added to the publication's review file instead,
    as a numbered item saying where it's about, e.g., Page 3, line 120
    ("quoted text"), in a section like Major comments, so it can be pasted
    into a journal's review form.
    The review file is listed in calkit.yaml and made beside the PDF if
    there isn't one.
    """
    import json

    import calkit.latex
    from calkit.cli.latex import comment_entry

    if not os.path.isfile(path):
        raise_error(f"{path} does not exist")
    if path.lower().endswith(".pdf"):
        import calkit.reviews

        # The review file only says where a comment is about from its page
        if page is None and (line is not None or highlight):
            raise_error("--line and --highlight need --page for a PDF")
        review = calkit.reviews.ensure_review(path)
        comment = calkit.reviews.ReviewComment(
            text=text, page=page, line=line, quote=highlight or None
        )
        review_lines = (
            pathlib.Path(review).read_text(encoding="utf-8").split("\n")
        )
        review_lines = calkit.reviews.add(review_lines, comment, section)
        calkit.write_text(review, "\n".join(review_lines))
        ordinal = next(
            i
            for i, c in enumerate(calkit.reviews.parse(review_lines), 1)
            if c.lineno == comment.lineno
        )
        if as_json:
            typer.echo(
                json.dumps(
                    calkit.reviews.to_dict(review, ordinal, comment), indent=2
                )
            )
        else:
            typer.echo(f"{review}:{comment.lineno}")
        return
    if line is None:
        raise_error("--line is required, except for a PDF")
    # Quarto's are editorial marks after the text they're about
    if path.lower().endswith(".qmd"):
        import calkit.quarto

        content = pathlib.Path(path).read_text(encoding="utf-8")
        if highlight and column is not None:
            found = calkit.quarto.get_highlight_occ(
                content, line, column, highlight
            )
            if found is None:
                highlight = None
            else:
                occ = found
        entry = comment_entry(text, author, email)
        thread = calkit.quarto.QuartoComment(
            [
                calkit.quarto.CommentEntry(
                    entry.author, entry.text, entry.email, entry.date
                )
            ],
            highlight=highlight or None,
            id=calkit.quarto.new_comment_id(),
        )
        try:
            content, thread = calkit.quarto.add_comment(
                content, line, thread, occ=occ
            )
        except ValueError as e:
            raise_error(str(e))
        # With Calkit's filter, so Quarto 1 doesn't render it as text
        content, problem = calkit.quarto.add_filter(content, path)
        if problem is not None:
            warn(problem)
        thread = calkit.quarto.find_comment(content, id=thread.id) or thread
        calkit.write_text(path, content)
        if as_json:
            typer.echo(
                json.dumps(
                    calkit.quarto.comment_to_dict(path, thread, content),
                    indent=2,
                )
            )
        else:
            typer.echo(thread.id)
        return
    lines = pathlib.Path(path).read_text(encoding="utf-8").split("\n")
    if highlight and column is not None and line is not None:
        occ = calkit.latex.get_highlight_occ(
            path, lines, line, column, highlight
        )
    tc = calkit.latex.TexComment(
        [comment_entry(text, author, email)],
        highlight=highlight or None,
        highlight_occ=occ,
        id=calkit.latex.new_comment_id(),
        markdown=calkit.latex.is_markdown(path),
        typst=calkit.latex.is_typst(path),
    )
    try:
        calkit.latex.add_comment(lines, line, tc)
    except ValueError as e:
        raise_error(str(e))
    calkit.write_text(path, "\n".join(lines))
    if as_json:
        blks = calkit.latex.file_blocks(path, lines)
        typer.echo(
            json.dumps(calkit.latex.comment_to_dict(path, tc, blks), indent=2)
        )
    else:
        typer.echo(tc.id)


@new_app.command("notebook|nb")
def new_notebook(
    path: Annotated[str, typer.Argument(help="Notebook path (relative)")],
    title: Annotated[str, typer.Option("--title")],
    description: Annotated[str | None, typer.Option("--description")] = None,
    stage_name: Annotated[
        str | None,
        typer.Option(
            "--stage",
            help="Name of the pipeline stage that runs this notebook.",
        ),
    ] = None,
    commit: Annotated[bool, typer.Option("--commit")] = False,
):
    """Add a new notebook."""
    if os.path.isabs(path):
        raise ValueError("Path must be relative")
    if not os.path.isfile(path):
        raise ValueError("Path is not a file")
    if not path.endswith(".ipynb"):
        raise ValueError("Path does not have .ipynb extension")
    # TODO: Add option to create stage if one doesn't exist
    ck_info = calkit.load_calkit_info()
    notebooks = ck_info.get("notebooks", [])
    paths = [f.get("path") for f in notebooks]
    if path in paths:
        raise ValueError(f"Notebook at path {path} already exists")
    obj = dict(path=path, title=title)
    if description is not None:
        obj["description"] = description
    if stage_name is not None:
        if stage_name not in ck_info.get("pipeline", {}).get("stages", {}):
            raise ValueError(
                f"Stage '{stage_name}' does not exist in the pipeline"
            )
        obj["stage"] = stage_name
    notebooks.append(obj)
    ck_info["notebooks"] = notebooks
    with open("calkit.yaml", "w", encoding="utf-8") as f:
        ryaml.dump(ck_info, f)
    if commit:
        repo = calkit.git.get_repo()
        repo.git.add("calkit.yaml")
        repo.git.commit(["calkit.yaml", "-m", f"Add notebook {path}"])


@new_app.command("docker-env")
def new_docker_env(
    name: Annotated[
        str, typer.Option("--name", "-n", help="Environment name.")
    ],
    image_name: Annotated[
        str | None,
        typer.Option(
            "--image",
            help=(
                "Image identifier. Should be unique and descriptive. "
                "Will default to environment name if not specified."
            ),
        ),
    ] = None,
    base: Annotated[
        str | None,
        typer.Option(
            "--from",
            help="Base image, e.g., 'ubuntu', if creating a Dockerfile.",
        ),
    ] = None,
    path: Annotated[
        str | None,
        typer.Option(
            "--path",
            help=(
                "Dockerfile path. Will default to 'Dockerfile' "
                "if --from is specified."
            ),
        ),
    ] = None,
    layers: Annotated[
        list[str],
        typer.Option(
            "--add-layer",
            help="Add a layer (options: miniforge, foampy, uv, julia).",
        ),
    ] = [],
    env_vars: Annotated[
        list[str],
        typer.Option(
            "--env-var", help="Environment variables to set in the container."
        ),
    ] = [],
    gpus: Annotated[str | None, typer.Option("--gpus")] = None,
    args: Annotated[
        list[str],
        typer.Option(
            "--arg",
            help="Arguments to use when running container.",
        ),
    ] = [],
    inputs: Annotated[
        list[str],
        typer.Option(
            "--input",
            "--dep",
            help=(
                "Path to a file that gets added to the container, so "
                "editing it rebuilds the image."
            ),
        ),
    ] = [],
    wdir: Annotated[
        str, typer.Option("--wdir", help="Working directory.")
    ] = "/work",
    command_mode: Annotated[
        str,
        typer.Option(
            "--command-mode",
            help=(
                "How to execute commands in the container: "
                "'shell' runs shell -c, 'entrypoint' passes args "
                "directly to the image entrypoint."
            ),
        ),
    ] = "shell",
    user: Annotated[
        str | None,
        typer.Option(
            "--user", help="User account to use to run the container."
        ),
    ] = None,
    platform: Annotated[
        str | None,
        typer.Option(
            "--platform",
            help=(
                "Platform to pull and run the image as, e.g., 'linux/amd64'."
            ),
        ),
    ] = None,
    registry: Annotated[
        str | None,
        typer.Option(
            "--registry",
            help=(
                "Registry prefix to push built images to and pull them from "
                "instead of rebuilding, e.g., 'ghcr.io/someone/some-project', "
                "or 'ghcr.io' for the project's own namespace in the GitHub "
                "Container Registry."
            ),
        ),
    ] = None,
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
    ports: Annotated[
        list[str],
        typer.Option(
            "--port",
            help=(
                "Ports to expose in the container, e.g., '8080:80'. "
                "Can be specified multiple times."
            ),
        ),
    ] = [],
    description: Annotated[
        str | None, typer.Option("--description", help="Description.")
    ] = None,
    overwrite: Annotated[
        bool,
        typer.Option(
            "--overwrite",
            "-f",
            help="Overwrite any existing environment with this name.",
        ),
    ] = False,
    no_commit: Annotated[
        bool, typer.Option("--no-commit", help="Do not commit changes.")
    ] = False,
    no_check: Annotated[
        bool,
        typer.Option(
            "--no-check",
            help="Do not check environment is up-to-date after creation.",
        ),
    ] = False,
):
    """Create a new Docker environment."""
    from calkit.cli.check import check_environment
    from calkit.environments.docker import LAYERS

    if base is not None and path is None:
        path = "Dockerfile"
    if path is not None and base and os.path.isfile(path) and not overwrite:
        raise_error("Output path already exists (use -f to overwrite)")
    if image_name is None:
        typer.echo(
            "No image name specified; using project and environment name"
        )
        _, project_name = calkit.detect_project_name().split("/")
        image_name = f"{project_name}-{name}"
    if command_mode not in ["shell", "entrypoint"]:
        raise_error("--command-mode must be one of: shell, entrypoint")
    repo = calkit.git.get_repo()
    if base and path is not None:
        txt = "FROM " + base + "\n\n"
        for layer in layers:
            if layer not in LAYERS:
                raise_error(f"Unknown layer type '{layer}'")
            txt += LAYERS[layer] + "\n\n"
        txt += f"RUN mkdir {wdir}\n"
        txt += f"WORKDIR {wdir}\n"
        with open(path, "w", encoding="utf-8") as f:
            f.write(txt)
    # Add environment to Calkit info
    ck_info = calkit.load_calkit_info()
    # If environments is a list instead of a dict, reformulate it
    envs = ck_info.get("environments", {})
    if isinstance(envs, list):
        typer.echo("Converting environments from list to dict")
        envs = {env.pop("name"): env for env in envs}
    if name in envs and not overwrite:
        raise_error(
            f"Environment with name {name} already exists "
            "(use -f to overwrite)"
        )
    if base:
        repo.git.add(path)
    typer.echo("Adding environment to calkit.yaml")
    env = dict(
        kind="docker",
        image=image_name,
        wdir=wdir,
    )
    if base is not None or path is not None:
        env["path"] = path  # type: ignore
    if description is not None:
        env["description"] = description
    if layers:
        env["layers"] = layers  # type: ignore
    if platform:
        env["platform"] = platform
    if registry:
        env["registry"] = registry
    if build_platforms:
        env["build_platforms"] = build_platforms  # type: ignore
    if user:
        env["user"] = user
    if gpus:
        env["gpus"] = gpus
    if command_mode != "shell":
        env["command_mode"] = command_mode
    if env_vars:
        env["env_vars"] = {}  # type: ignore
        for var in env_vars:
            if "=" not in var:
                raise_error(f"Invalid environment variable format: {var}")
            key, value = var.split("=", 1)
            env["env_vars"][key] = value
    if args:
        env["args"] = args  # type: ignore
    if inputs:
        env["inputs"] = inputs  # type: ignore
    if ports:
        env["ports"] = ports  # type: ignore
    calkit.set_yaml_item(envs, name, env)
    ck_info["environments"] = envs
    with open("calkit.yaml", "w", encoding="utf-8") as f:
        ryaml.dump(ck_info, f)
    repo.git.add("calkit.yaml")
    if not no_check:
        env_lock_fpath = check_environment(env_name=name)
        if env_lock_fpath is not None:
            repo.git.add(env_lock_fpath)
    if not no_commit and repo.git.diff("--staged"):
        repo.git.commit(["-m", f"Add Docker environment {name}"])


@new_app.command(name="foreach-stage")
def new_foreach_stage(
    cmd: Annotated[
        str,
        typer.Option(
            "--cmd",
            help="Command to run. Can include {var} to fill with variable.",
        ),
    ],
    name: Annotated[str, typer.Option("--name", "-n", help="Stage name.")],
    vals: Annotated[list[str], typer.Argument(help="Values to iterate over")],
    deps: Annotated[
        list[str], typer.Option("--dep", help="Path to add as a dependency.")
    ] = [],
    outs: Annotated[
        list[str], typer.Option("--out", help="Path to add as an output.")
    ] = [],
    overwrite: Annotated[
        bool,
        typer.Option(
            "--overwrite", "-f", help="Overwrite stage if one already exists."
        ),
    ] = False,
    no_commit: Annotated[
        bool, typer.Option("--no-commit", help="Do not commit changes.")
    ] = False,
):
    """Create a new DVC 'foreach' stage.

    The list of values must be a simple list. For more complex objects,
    edit dvc.yaml directly.
    """
    pipeline = calkit.dvc.read_pipeline()
    if name in pipeline and not overwrite:
        raise_error("Stage already exists; use -f to overwrite")
    if "stages" not in pipeline:
        pipeline["stages"] = {}
    pipeline["stages"][name] = dict(
        foreach=vals,
        do=dict(
            cmd=cmd.replace("{var}", "${item}"),
            outs=[out.replace("{var}", "${item}") for out in outs],
            deps=[dep.replace("{var}", "${item}") for dep in deps],
        ),
    )
    with open("dvc.yaml", "w", encoding="utf-8") as f:
        calkit.ryaml.dump(pipeline, f)
    repo = calkit.git.get_repo()
    repo.git.add("dvc.yaml")
    if not no_commit and repo.git.diff("--staged"):
        repo.git.commit(["-m", f"Add foreach stage {name}"])


@new_app.command(name="dataset")
def new_dataset(
    path: str,
    title: Annotated[str, typer.Option("--title")],
    description: Annotated[str, typer.Option("--description")],
    stage_name: Annotated[
        str | None,
        typer.Option(
            "--stage",
            help="Name of the pipeline stage that generates this dataset.",
        ),
    ] = None,
    cmd: Annotated[
        str | None,
        typer.Option(
            "--cmd", help="Command to add to the stage, if specified."
        ),
    ] = None,
    deps: Annotated[
        list[str], typer.Option("--dep", help="Path to stage dependency.")
    ] = [],
    outs: Annotated[
        list[str],
        typer.Option(
            "--out",
            help=(
                "Path to stage output. "
                "Dataset path will be added automatically."
            ),
        ),
    ] = [],
    outs_from_stage: Annotated[
        str | None,
        typer.Option(
            "--deps-from-stage-outs",
            help="Stage name from which to add outputs as dependencies.",
        ),
    ] = None,
    created_by_email: Annotated[
        str | None,
        typer.Option(
            "--created-by-email",
            help=(
                "Email of whoever collected this data for the project, "
                "which marks it as primary rather than imported or computed."
            ),
        ),
    ] = None,
    created_by_name: Annotated[
        str | None,
        typer.Option("--created-by-name", help="Their name."),
    ] = None,
    created_by_orcid: Annotated[
        str | None,
        typer.Option(
            "--created-by-orcid",
            help="ORCID of whoever collected this data.",
        ),
    ] = None,
    created_with_ai: Annotated[
        list[str],
        typer.Option(
            "--created-with-ai",
            help=(
                "Generative AI tool they used, e.g. 'Claude Opus 5'. "
                "Repeat for several."
            ),
        ),
    ] = [],
    no_commit: Annotated[bool, typer.Option("--no-commit")] = False,
    overwrite: Annotated[
        bool,
        typer.Option(
            "--overwrite",
            "-f",
            help="Overwrite existing dataset if one exists.",
        ),
    ] = False,
):
    """Create a new dataset."""
    from calkit.dvc import run_dvc_command

    ck_info = calkit.load_calkit_info()
    datasets = ck_info.get("datasets", [])
    paths = [f.get("path") for f in datasets]
    if not overwrite and path in paths:
        raise_error(f"Dataset at path {path} already exists")
    elif overwrite and path in paths:
        datasets = [fig for fig in datasets if fig.get("path") != path]
    if cmd is not None and stage_name is None:
        raise_error("Stage name must be provided if command is specified")
    if (deps or outs or outs_from_stage) and not cmd:
        raise_error("Command must be provided")
    if (deps or outs or outs_from_stage) and not stage_name:
        raise_error("Stage name must be provided")
    created_by = _person_from_options(
        "created-by",
        created_by_email,
        created_by_orcid,
        created_with_ai,
        name=created_by_name,
    )
    obj: dict = dict(path=path, title=title)
    if description is not None:
        obj["description"] = description
    if stage_name is not None:
        obj["stage"] = stage_name
    if created_by is not None:
        obj["created_by"] = created_by
    if cmd:
        if outs_from_stage:
            pipeline = calkit.dvc.read_pipeline()
            stages = pipeline.get("stages", {})
            if outs_from_stage not in stages:
                raise_error(f"Stage {outs_from_stage} does not exist")
            stage = stages[outs_from_stage]
            if "foreach" in stage:
                for val in stage["foreach"]:
                    for out in stage.get("do", {}).get("outs", []):
                        deps.append(out.replace("${item}", val))
            else:
                deps += stage.get("outs", [])
        if path not in outs:
            outs.append(path)
        deps_cmd = []
        for dep in deps:
            deps_cmd += ["-d", dep]
        outs_cmd = []
        for out in outs:
            outs_cmd += ["-o", out]
        result = run_dvc_command(
            [
                "stage",
                "add",
                "-n",
                stage_name,
            ]
            + (["-f"] if overwrite else [])
            + deps_cmd
            + outs_cmd
            + [cmd]
        )
        if result != 0:
            raise_error(f"Failed to add dataset {obj}")
    datasets.append(obj)
    ck_info["datasets"] = datasets
    with open("calkit.yaml", "w", encoding="utf-8") as f:
        ryaml.dump(ck_info, f)
    if not no_commit:
        repo = calkit.git.get_repo()
        repo.git.add("calkit.yaml")
        if cmd:
            repo.git.add("dvc.yaml")
        if repo.git.diff("--staged"):
            repo.git.commit(["-m", f"Add dataset {path}"])


@new_app.command(name="publication|pub", help="Create a new publication.")
def new_publication(
    path: Annotated[
        str,
        typer.Argument(
            help=(
                "Path for the publication: its source, e.g., paper/main.tex, "
                "to create it, with a stage that builds it, or its output, "
                "e.g., a PDF, or, with a template, a folder for it."
            )
        ),
    ],
    title: Annotated[
        str, typer.Option("--title", help="The title of the publication.")
    ],
    kind: Annotated[
        str,
        typer.Option(
            "--kind", help="Kind of the publication, e.g., 'journal-article'."
        ),
    ],
    description: Annotated[
        str | None,
        typer.Option(
            "--description", help="A description of the publication."
        ),
    ] = None,
    stage_name: Annotated[
        str | None,
        typer.Option(
            "--stage",
            help="Name of the pipeline stage to build the output file.",
        ),
    ] = None,
    deps: Annotated[
        list[str], typer.Option("--dep", help="Path to stage dependency.")
    ] = [],
    outs_from_stage: Annotated[
        str | None,
        typer.Option(
            "--deps-from-stage-outs",
            help="Stage name from which to add outputs as dependencies.",
        ),
    ] = None,
    template: Annotated[
        str | None,
        typer.Option(
            "--template",
            "-t",
            help=(
                "Template with which to create the source files. "
                "Should be in the format {type}/{name}."
            ),
        ),
    ] = None,
    env_name: Annotated[
        str | None,
        typer.Option(
            "--environment",
            help="Name of the build environment to create, if desired.",
        ),
    ] = None,
    myst: Annotated[
        bool,
        typer.Option(
            "--myst",
            help="Start a .md source as MyST (front matter) rather than "
            "plain Markdown.",
        ),
    ] = False,
    no_commit: Annotated[
        bool,
        typer.Option(
            "--no-commit", help="Do not commit resulting changes to the repo."
        ),
    ] = False,
    overwrite: Annotated[
        bool,
        typer.Option(
            "--overwrite",
            "-f",
            help="Overwrite existing objects if they already exist.",
        ),
    ] = False,
) -> None:
    from typing import get_args

    from calkit.models.core import PublicationKind
    from calkit.models.pipeline import LatexStage
    from calkit.templates import LatexTemplate

    ck_info = calkit.load_calkit_info()
    # A new source is created as 'calkit new document' creates one,
    # declared as a publication, and an existing one only declared
    if pathlib.PurePosixPath(path).suffix.lower() in [
        ".tex",
        ".typ",
        ".qmd",
        ".md",
        ".markdown",
    ] and (template is not None or not os.path.exists(path)):
        if kind not in get_args(PublicationKind):
            kinds = ", ".join(get_args(PublicationKind))
            raise_error(
                f"Unknown publication kind '{kind}'; use one of: {kinds}"
            )
        if deps or outs_from_stage:
            raise_error(
                "Dependencies are detected from a new publication's source"
            )
        envs = ck_info.get("environments") or {}
        with open("calkit.yaml", encoding="utf-8") as f:
            ck_text = f.read()
        if env_name is not None and env_name not in envs:
            if not path.lower().endswith(".tex"):
                raise_error(f"Environment '{env_name}' does not exist")
            # Created as for a template's folder, below
            from calkit.environments.texlive import DEFAULT_ENVIRONMENT

            env = dict(DEFAULT_ENVIRONMENT)
            # An unknown template is refused below
            found = calkit.templates.find_template(template or "")
            if isinstance(found, LatexTemplate) and found.packages:
                env["packages"] = list(found.packages)
            calkit.set_yaml_item(envs, env_name, env)
            ck_info["environments"] = envs
            with open("calkit.yaml", "w", encoding="utf-8") as f:
                calkit.ryaml.dump(ck_info, f)
        try:
            _new_document(
                path=path,
                title=title,
                description=description,
                myst=myst,
                kind=kind,
                template=template,
                stage_name=stage_name,
                environment=env_name,
                no_commit=no_commit,
                overwrite=overwrite,
            )
        except BaseException:
            # Without the environment created for it
            with open("calkit.yaml", "w", encoding="utf-8") as f:
                f.write(ck_text)
            raise
        return
    if myst:
        raise_error("--myst only applies to a .md source")
    pubs = ck_info.get("publications", [])
    envs = ck_info.get("environments", {})
    pub_paths = [p.get("path") for p in pubs]
    if template is not None:
        template_type, _ = template.split("/")
    else:
        template_type = None
    # Check all of our inputs
    if template_type is not None and template_type not in ["latex"]:
        raise_error(f"Unknown template type '{template_type}'")
    if env_name is not None and template_type != "latex":
        raise_error("Environments can only be created for latex templates")
    if env_name is not None and env_name in envs and not overwrite:
        typer.echo(
            typer.style(
                f"Environment '{env_name}' already exists; overwriting",
                fg="yellow",
            )
        )
    if template_type is not None:
        try:
            template_obj = calkit.templates.get_template(template)  # type: ignore
        except ValueError:
            raise_error(f"Template '{template}' does not exist")
    # Parse outs from stage if specified
    if outs_from_stage:
        pipeline = calkit.dvc.read_pipeline()
        stages = pipeline.get("stages", {})
        if outs_from_stage not in stages:
            raise_error(f"Stage {outs_from_stage} does not exist")
        stage = stages[outs_from_stage]
        if "foreach" in stage:
            for val in stage["foreach"]:
                for out in stage.get("do", {}).get("outs", []):
                    deps.append(out.replace("${item}", val))
        else:
            deps += stage.get("outs", [])
    # Create publication object
    if template_type == "latex":
        pub_fpath = pathlib.Path(
            path,
            template_obj.target.removesuffix(".tex") + ".pdf",  # type: ignore
        ).as_posix()
    else:
        pub_fpath = path
    if not overwrite and pub_fpath in pub_paths:
        raise_error(f"Publication with path {pub_fpath} already exists")
    elif overwrite and pub_fpath in pub_paths:
        pubs = [p for p in pubs if p.get("path") != pub_fpath]
    pub = dict(
        path=pathlib.Path(pub_fpath).as_posix(),
        kind=kind,
        title=title,
        stage=stage_name,
    )
    # Keep calkit.yaml free of null entries for optional fields
    if description is not None:
        pub["description"] = description
    pubs.append(pub)
    ck_info["publications"] = pubs
    repo = calkit.git.get_repo()
    # Create environment if applicable
    if env_name is not None and template_type == "latex":
        from calkit.environments.texlive import DEFAULT_ENVIRONMENT

        env = dict(DEFAULT_ENVIRONMENT)
        # What the template's class needs that a build may not detect
        if isinstance(template_obj, LatexTemplate) and template_obj.packages:
            env["packages"] = list(template_obj.packages)
        calkit.set_yaml_item(envs, env_name, env)
        ck_info["environments"] = envs
    # Copy in template files if applicable. This happens before the stage is
    # built so its inputs can be detected from the document itself: a template
    # like jfm brings its own class, bibliography style, and style files, and
    # they're only dependencies of building the paper if declared.
    if template is not None and template_type == "latex":
        if overwrite and os.path.exists(path):
            shutil.rmtree(path)
        calkit.templates.use_template(
            name=template, dest_dir=path, title=title
        )
        repo.git.add(path)
    # Create stage if applicable
    if (
        stage_name is not None
        and template_type == "latex"
        and env_name is not None
    ):
        target_path = pathlib.Path(path, template_obj.target).as_posix()  # type: ignore
        stage = LatexStage(
            kind="latex",
            environment=env_name,
            target_path=target_path,
            inputs=_add_detected_latex_inputs(target_path, deps),  # type: ignore
            outputs=[pub_fpath],
        ).to_ck_dict()
        if "pipeline" not in ck_info:
            ck_info["pipeline"] = {}
        if "stages" not in ck_info["pipeline"]:
            ck_info["pipeline"]["stages"] = {}
        ck_info["pipeline"]["stages"][stage_name] = stage
    with open("calkit.yaml", "w", encoding="utf-8") as f:
        calkit.ryaml.dump(ck_info, f)
    repo.git.add("calkit.yaml")
    if not no_commit and repo.git.diff("--staged"):
        repo.git.commit(["-m", f"Add new publication {pub_fpath}"])


@new_app.command("conda-env")
def new_conda_env(
    name: Annotated[
        str, typer.Option("--name", "-n", help="Environment name.")
    ],
    packages: Annotated[
        list[str] | None,
        typer.Argument(help="Packages to include in the environment."),
    ] = None,
    conda_name: Annotated[
        str | None,
        typer.Option(
            "--conda-name",
            help=(
                "Name to use in the Conda environment file, if desired. "
                "Will be automatically generated if not provided. "
                "Note that these should be unique since Conda environments are "
                "a system-wide collection."
            ),
        ),
    ] = None,
    path: Annotated[
        str, typer.Option("--path", help="Environment YAML file path.")
    ] = "environment.yml",
    pip_packages: Annotated[
        list[str], typer.Option("--pip", help="Packages to install with pip.")
    ] = [],
    prefix: Annotated[
        str | None,
        typer.Option("--prefix", help="Prefix for environment location."),
    ] = None,
    description: Annotated[
        str | None, typer.Option("--description", help="Description.")
    ] = None,
    overwrite: Annotated[
        bool,
        typer.Option(
            "--overwrite",
            "-f",
            help="Overwrite any existing environment with this name.",
        ),
    ] = False,
    no_commit: Annotated[
        bool, typer.Option("--no-commit", help="Do not commit changes.")
    ] = False,
    no_check: Annotated[
        bool,
        typer.Option(
            "--no-check",
            help="Do not check environment is up-to-date after creation.",
        ),
    ] = False,
):
    """Create a new Conda environment."""
    from calkit.cli.check import check_environment

    if packages is not None and os.path.isfile(path) and not overwrite:
        raise_error("Output path already exists (use -f to overwrite)")
    elif packages is None and not os.path.isfile(path):
        raise_error("Packages must be provided if path doesn't exist")
    repo = calkit.git.get_repo()
    # Add environment to Calkit info
    ck_info = calkit.load_calkit_info()
    # If environments is a list instead of a dict, reformulate it
    envs = ck_info.get("environments", {})
    if isinstance(envs, list):
        typer.echo("Converting environments from list to dict")
        envs = {env.pop("name"): env for env in envs}
    if name in envs and not overwrite:
        raise_error(
            f"Environment with name {name} already exists "
            "(use -f to overwrite)"
        )
    if conda_name is None:
        project_name = calkit.detect_project_name(prepend_owner=False)
        conda_name = calkit.to_kebab_case(project_name) + "." + name
    if packages is not None:
        assert isinstance(packages, list)
        # Write environment to path
        _check_path_dir(path)
        conda_env: dict = dict(
            name=conda_name, channels=["conda-forge"], dependencies=packages
        )
        if prefix is not None:
            from calkit.cli.main import ignore

            conda_env["prefix"] = prefix
            ignore(prefix, no_commit=True)
            repo.git.add(".gitignore")
        if pip_packages:
            conda_env["dependencies"].append(dict(pip=pip_packages))
        with open(path, "w", encoding="utf-8") as f:
            ryaml.dump(conda_env, f)
    elif packages is None and os.path.isfile(path):
        with open(path, encoding="utf-8") as f:
            conda_env = ryaml.load(f)
        # Remove prefix
        conda_env.pop("prefix", None)
        if prefix is not None:
            conda_env["prefix"] = prefix
        # Rename so we can track it more uniquely
        conda_env["name"] = conda_name
        with open(path, "w", encoding="utf-8") as f:
            ryaml.dump(conda_env, f)
    repo.git.add(path)
    typer.echo("Adding environment to calkit.yaml")
    env = dict(path=path, kind="conda")
    if prefix is not None:
        env["prefix"] = prefix
    if description is not None:
        env["description"] = description
    calkit.set_yaml_item(envs, name, env)
    ck_info["environments"] = envs
    with open("calkit.yaml", "w", encoding="utf-8") as f:
        ryaml.dump(ck_info, f)
    repo.git.add("calkit.yaml")
    if not no_check:
        env_lock_fpath = check_environment(env_name=name)
        if env_lock_fpath is not None:
            repo.git.add(env_lock_fpath)
    if not no_commit and repo.git.diff("--staged"):
        repo.git.commit(["-m", f"Add Conda environment {name}"])


@new_app.command("uv-env")
def new_uv_env(
    name: Annotated[
        str, typer.Option("--name", "-n", help="Environment name.")
    ] = "main",
    path: Annotated[
        str | None,
        typer.Option(
            "--path",
            help="Environment file path. Must end with 'pyproject.toml'.",
        ),
    ] = None,
    python_version: Annotated[
        str | None, typer.Option("--python", "-p", help="Python version.")
    ] = None,
    packages: Annotated[
        list[str] | None,
        typer.Argument(
            help=(
                "Packages to include in the environment, e.g., "
                "'pandas==2.2.3' to keep a version."
            )
        ),
    ] = None,
    description: Annotated[
        str | None, typer.Option("--description", help="Description.")
    ] = None,
    no_check: Annotated[
        bool,
        typer.Option(
            "--no-check",
            help="Do not check environment is up-to-date after creation.",
        ),
    ] = False,
    no_commit: Annotated[
        bool, typer.Option("--no-commit", help="Do not commit changes.")
    ] = False,
):
    """Create a new uv project environment."""
    if path is not None and not path.endswith("pyproject.toml"):
        raise_error("Environment path must end with 'pyproject.toml'")
    ck_info = calkit.load_calkit_info()
    envs = ck_info.get("environments", {})
    if name in envs:
        raise_error(f"Environment with name {name} already exists")
    if path is None:
        if not envs:
            envdir = "."
            path = "pyproject.toml"
        else:
            envdir = f".calkit/envs/{name}"
            os.makedirs(envdir, exist_ok=True)
            path = os.path.join(envdir, "pyproject.toml")
    else:
        envdir = os.path.dirname(path)
        if envdir:
            os.makedirs(envdir, exist_ok=True)
        else:
            envdir = "."
    # uv picks the interpreter from .python-version, since requires-python
    # is only a floor, so one already there has to agree with --python
    python_version_path = os.path.join(envdir, ".python-version")
    if python_version and os.path.isfile(python_version_path):
        with open(python_version_path, encoding="utf-8") as f:
            lines = [ln.strip() for ln in f.read().splitlines()]
        existing_pin = next(
            (ln for ln in lines if ln and not ln.startswith("#")), ""
        )
        if existing_pin != python_version and not existing_pin.startswith(
            python_version + "."
        ):
            raise_error(
                f"'{python_version_path}' already pins Python "
                f"'{existing_pin}', not {python_version}; update it with "
                f"'uv python pin {python_version}' or drop --python"
            )
    if not os.path.isfile(path):
        res = subprocess.run(
            ["uv", "init", "--bare", "--directory", envdir, "--no-workspace"]
            + (["--python", python_version] if python_version else []),
        )
        if res.returncode != 0:
            raise_error("Failed to create uv environment")
    pinned_python = False
    if python_version and not os.path.isfile(python_version_path):
        res = subprocess.run(
            ["uv", "python", "pin", python_version], cwd=envdir
        )
        if res.returncode != 0:
            raise_error(f"Failed to pin Python {python_version}")
        pinned_python = True
    if packages:
        res = subprocess.run(["uv", "add"] + packages, cwd=envdir)
        if res.returncode != 0:
            raise_error("Failed to add packages to uv environment")
    if not no_check:
        res = subprocess.run(["uv", "sync"], cwd=envdir)
        if res.returncode != 0:
            raise_error("Failed to sync uv environment")
    env = dict(kind="uv", path=path)
    if description is not None:
        env["description"] = description
    calkit.set_yaml_item(envs, name, env)
    ck_info["environments"] = envs
    with open("calkit.yaml", "w", encoding="utf-8") as f:
        ryaml.dump(ck_info, f)
    if not no_commit:
        repo = calkit.git.get_repo()
        repo.git.add(path)
        # A project that ignores the pin has chosen not to commit it
        if pinned_python and not repo.ignored(python_version_path):
            repo.git.add(python_version_path)
        repo.git.add("calkit.yaml")
        if repo.git.diff("--staged"):
            repo.git.commit(["-m", f"Add uv environment {name}"])


def _new_js_env(
    kind: Literal["npm", "bun"],
    name: str,
    path: str | None,
    packages: list[str] | None,
    description: str | None,
    no_check: bool,
    no_commit: bool,
) -> None:
    """Create an npm or Bun environment."""
    from calkit.cli.check import check_environment
    from calkit.core import is_tty
    from calkit.environments import javascript
    from calkit.install import add_installed_to_path, prompt_and_install

    # The package manager reads the one by that name in its folder
    if path is not None and os.path.basename(path) != "package.json":
        raise_error("Environment path must be a 'package.json'")
    ck_info = calkit.load_calkit_info()
    envs = ck_info.get("environments", {})
    if name in envs:
        raise_error(f"Environment with name {name} already exists")
    # In the project directory, where scripts anywhere in the project find
    # its packages, unless another environment has it
    if path is None:
        path = "package.json"
        if any(
            os.path.normpath(e.get("path") or "") == path
            for e in envs.values()
        ):
            path = f".calkit/envs/{name}/package.json"
    for other_name, other_env in envs.items():
        if os.path.normpath(other_env.get("path") or "") == os.path.normpath(
            path
        ):
            raise_error(
                f"Environment '{other_name}' already uses '{path}'; "
                "select another with --path"
            )
    app = "npm" if kind == "npm" else "bun"
    if (
        (packages or not no_check)
        and not add_installed_to_path(app)
        and not prompt_and_install(app, interactive=is_tty())
    ):
        raise_error(f"{app} isn't installed")
    _check_path_dir(path)
    if not os.path.isfile(path):
        javascript.create_spec(path, name)
    env = dict(kind=kind, path=path)
    if packages:
        try:
            javascript.add_packages(env, packages)
        except RuntimeError as e:
            raise_error(str(e))
    if description is not None:
        env["description"] = description
    calkit.set_yaml_item(envs, name, env)
    ck_info["environments"] = envs
    with open("calkit.yaml", "w", encoding="utf-8") as f:
        ryaml.dump(ck_info, f)
    lock_fpath = javascript.get_lock_fpath(env)
    if not no_check:
        check_environment(env_name=name)
    if not no_commit:
        repo = calkit.git.get_repo()
        repo.git.add(path)
        if os.path.isfile(lock_fpath):
            repo.git.add(lock_fpath)
        repo.git.add("calkit.yaml")
        if repo.git.diff("--staged"):
            label = "npm" if kind == "npm" else "Bun"
            repo.git.commit(["-m", f"Add {label} environment {name}"])


@new_app.command("npm-env")
def new_npm_env(
    name: Annotated[
        str, typer.Option("--name", "-n", help="Environment name.")
    ],
    packages: Annotated[
        list[str] | None,
        typer.Argument(
            help="Packages to include in the environment, e.g., "
            "'@mermaid-js/mermaid-cli' or 'd3@7.9.0' to keep a version."
        ),
    ] = None,
    path: Annotated[
        str | None,
        typer.Option(
            "--path",
            help="Environment file path. Must end with 'package.json'.",
        ),
    ] = None,
    description: Annotated[
        str | None, typer.Option("--description", help="Description.")
    ] = None,
    no_check: Annotated[
        bool,
        typer.Option(
            "--no-check",
            help="Do not check environment is up-to-date after creation.",
        ),
    ] = False,
    no_commit: Annotated[
        bool, typer.Option("--no-commit", help="Do not commit changes.")
    ] = False,
) -> None:
    """Create a new npm environment for JavaScript packages."""
    _new_js_env(
        "npm",
        name=name,
        path=path,
        packages=packages,
        description=description,
        no_check=no_check,
        no_commit=no_commit,
    )


@new_app.command("bun-env")
def new_bun_env(
    name: Annotated[
        str, typer.Option("--name", "-n", help="Environment name.")
    ],
    packages: Annotated[
        list[str] | None,
        typer.Argument(
            help="Packages to include in the environment, e.g., "
            "'@mermaid-js/mermaid-cli' or 'd3@7.9.0' to keep a version."
        ),
    ] = None,
    path: Annotated[
        str | None,
        typer.Option(
            "--path",
            help="Environment file path. Must end with 'package.json'.",
        ),
    ] = None,
    description: Annotated[
        str | None, typer.Option("--description", help="Description.")
    ] = None,
    no_check: Annotated[
        bool,
        typer.Option(
            "--no-check",
            help="Do not check environment is up-to-date after creation.",
        ),
    ] = False,
    no_commit: Annotated[
        bool, typer.Option("--no-commit", help="Do not commit changes.")
    ] = False,
) -> None:
    """Create a new Bun environment for JavaScript packages, run with Bun
    rather than Node."""
    _new_js_env(
        "bun",
        name=name,
        path=path,
        packages=packages,
        description=description,
        no_check=no_check,
        no_commit=no_commit,
    )


def _check_scheduler_host(env_name: str, env: dict) -> None:
    """Check a scheduler env's host can be reached over SSH, offering to set
    it up on a terminal, and warn with what to do if it can't.

    Parameters
    ----------
    env_name : str
        The environment's name.
    env : dict
        The environment, whose ``host`` is checked unless it's this machine.
    """
    import calkit.environments
    import calkit.workspace as workspace
    from calkit.core import is_tty

    if calkit.environments.host_is_local(env.get("host")):
        return
    try:
        # Only connecting is checked, so where the workspace goes doesn't
        # matter yet
        ws = workspace.Workspace.from_env(
            env=env | {"wdir": env.get("wdir") or "~"}, env_name=env_name
        )
        workspace.ensure_ssh_host(ws, interactive=is_tty())
    except (ValueError, subprocess.CalledProcessError) as e:
        warn(f"Can't reach host '{env.get('host')}' yet: {e}")
        return
    typer.echo(f"Connected to '{ws.host}'")


@new_app.command("apptainer-env")
def new_apptainer_env(
    name: Annotated[
        str, typer.Option("--name", "-n", help="Environment name.")
    ],
    image: Annotated[
        str | None,
        typer.Option(
            "--image",
            help=(
                "Image to run in (for example 'docker://python:3.14'), or "
                "path of a .sif file in the project."
            ),
        ),
    ] = None,
    path: Annotated[
        str | None,
        typer.Option(
            "--path", help="Definition file to build the image from."
        ),
    ] = None,
    description: Annotated[
        str | None, typer.Option("--description", help="Description.")
    ] = None,
    overwrite: Annotated[
        bool,
        typer.Option(
            "--overwrite",
            "-f",
            help="Overwrite any existing environment with this name.",
        ),
    ] = False,
    no_commit: Annotated[
        bool, typer.Option("--no-commit", help="Do not commit changes.")
    ] = False,
    no_check: Annotated[
        bool,
        typer.Option(
            "--no-check", help="Lock environment without building its image."
        ),
    ] = False,
):
    """Create a new Apptainer environment."""
    from calkit.cli.check import check_environment
    from calkit.environments import apptainer, get_env_lock_fpath

    if bool(image) == bool(path):
        raise_error("Specify either --image or --path")
    if path and not os.path.isfile(path):
        raise_error(f"Definition file '{path}' does not exist")
    ck_info = calkit.load_calkit_info()
    envs = ck_info.get("environments", {})
    if name in envs and not overwrite:
        raise_error(
            f"Environment with name {name} already exists "
            "(use -f to overwrite)"
        )
    env = {"kind": "apptainer"}
    if image:
        env["image"] = image
    elif path:
        env["path"] = path
    if description is not None:
        env["description"] = description
    calkit.set_yaml_item(envs, name, env)
    ck_info["environments"] = envs
    with open("calkit.yaml", "w", encoding="utf-8") as f:
        ryaml.dump(ck_info, f)
    if no_check:
        try:
            apptainer.write_lock(name, env)
        except (ValueError, OSError) as e:
            raise_error(str(e))
    else:
        check_environment(env_name=name)
    if not no_commit:
        repo = calkit.git.get_repo()
        repo.git.add("calkit.yaml")
        repo.git.add(str(get_env_lock_fpath(env=env, env_name=name)))
        if path:
            repo.git.add(path)
        if repo.git.diff("--staged"):
            repo.git.commit(["-m", f"Add Apptainer environment {name}"])


def _new_scheduler_env(
    name: str,
    env: dict,
    label: str,
    default_options: list[str],
    default_setup: list[str],
    max_concurrent_jobs: int | None,
    description: str | None,
    overwrite: bool,
    no_commit: bool,
    no_check_host: bool,
) -> None:
    """Add a job scheduler environment to the project, starting with what's
    in ``env``.
    """
    from calkit.cli.check import check_environment

    if not env["host"]:
        raise_error("Host is required")
    ck_info = calkit.load_calkit_info()
    envs = ck_info.get("environments", {})
    if isinstance(envs, list):
        typer.echo("Converting environments from list to dict")
        envs = {e.pop("name"): e for e in envs}
    if name in envs and not overwrite:
        raise_error(
            f"Environment with name {name} already exists "
            "(use -f to overwrite)"
        )
    normalized_default_options = [
        opt.strip() for opt in default_options if opt.strip()
    ]
    normalized_default_setup = [
        cmd.strip() for cmd in default_setup if cmd.strip()
    ]
    if normalized_default_options:
        env["default_options"] = normalized_default_options
    if normalized_default_setup:
        env["default_setup"] = normalized_default_setup
    if max_concurrent_jobs is not None:
        if max_concurrent_jobs < 0:
            raise_error("--max-concurrent-jobs cannot be negative")
        # 0 means no limit, the same as it does for `calkit update`.
        if max_concurrent_jobs:
            env["max_concurrent_jobs"] = max_concurrent_jobs
    if description is not None:
        env["description"] = description
    calkit.set_yaml_item(envs, name, env)
    ck_info["environments"] = envs
    with open("calkit.yaml", "w", encoding="utf-8") as f:
        ryaml.dump(ck_info, f)
    env_lock_fpath = check_environment(env_name=name)
    if not no_commit:
        repo = calkit.git.get_repo()
        repo.git.add("calkit.yaml")
        if env_lock_fpath is not None:
            repo.git.add(str(env_lock_fpath))
        if repo.git.diff("--staged"):
            repo.git.commit(["-m", f"Add {label} environment {name}"])
    if not no_check_host:
        _check_scheduler_host(name, env)


@new_app.command("slurm-env")
def new_slurm_env(
    name: Annotated[
        str, typer.Option("--name", "-n", help="Environment name.")
    ],
    host: Annotated[
        str,
        typer.Option("--host", help="Host where SLURM commands should run."),
    ] = "localhost",
    default_options: Annotated[
        list[str],
        typer.Option(
            "--default-option",
            help=(
                "Default sbatch/srun option string (for example --gpus=1). "
                "Repeat for multiple options."
            ),
        ),
    ] = [],
    default_setup: Annotated[
        list[str],
        typer.Option(
            "--default-setup",
            help=(
                "Default shell setup command to run before SLURM jobs "
                "(for example 'module load julia/1.11'). Repeat for "
                "multiple commands."
            ),
        ),
    ] = [],
    max_concurrent_jobs: Annotated[
        int | None,
        typer.Option(
            "--max-concurrent-jobs",
            help=(
                "Maximum number of this project's jobs allowed in the "
                "queue at once, or 0 for no limit. Submissions beyond this "
                "wait for a slot, so an iterated stage does not take over a "
                "shared cluster's queue. Unlimited by default."
            ),
        ),
    ] = None,
    description: Annotated[
        str | None, typer.Option("--description", help="Description.")
    ] = None,
    overwrite: Annotated[
        bool,
        typer.Option(
            "--overwrite",
            "-f",
            help="Overwrite any existing environment with this name.",
        ),
    ] = False,
    no_commit: Annotated[
        bool, typer.Option("--no-commit", help="Do not commit changes.")
    ] = False,
    no_check_host: Annotated[
        bool,
        typer.Option(
            "--no-check-host",
            help="Don't check the host can be reached over SSH.",
        ),
    ] = False,
):
    """Create a new SLURM environment."""
    _new_scheduler_env(
        name=name,
        env={"kind": "slurm", "host": host.strip()},
        label="SLURM",
        default_options=default_options,
        default_setup=default_setup,
        max_concurrent_jobs=max_concurrent_jobs,
        description=description,
        overwrite=overwrite,
        no_commit=no_commit,
        no_check_host=no_check_host,
    )


@new_app.command("pbs-env")
def new_pbs_env(
    name: Annotated[
        str, typer.Option("--name", "-n", help="Environment name.")
    ],
    host: Annotated[
        str,
        typer.Option("--host", help="Host where PBS commands should run."),
    ] = "localhost",
    default_options: Annotated[
        list[str],
        typer.Option(
            "--default-option",
            help=(
                "Default qsub option string (for example "
                "--default-option=-l --default-option=walltime=01:00:00). "
                "Repeat for multiple options."
            ),
        ),
    ] = [],
    default_setup: Annotated[
        list[str],
        typer.Option(
            "--default-setup",
            help=(
                "Default shell setup command to run before PBS jobs "
                "(for example 'module load julia/1.11'). Repeat for "
                "multiple commands."
            ),
        ),
    ] = [],
    max_concurrent_jobs: Annotated[
        int | None,
        typer.Option(
            "--max-concurrent-jobs",
            help=(
                "Maximum number of this project's jobs allowed in the "
                "queue at once, or 0 for no limit. Submissions beyond this "
                "wait for a slot, so an iterated stage does not take over a "
                "shared cluster's queue. Unlimited by default."
            ),
        ),
    ] = None,
    description: Annotated[
        str | None, typer.Option("--description", help="Description.")
    ] = None,
    overwrite: Annotated[
        bool,
        typer.Option(
            "--overwrite",
            "-f",
            help="Overwrite any existing environment with this name.",
        ),
    ] = False,
    no_commit: Annotated[
        bool, typer.Option("--no-commit", help="Do not commit changes.")
    ] = False,
    no_check_host: Annotated[
        bool,
        typer.Option(
            "--no-check-host",
            help="Don't check the host can be reached over SSH.",
        ),
    ] = False,
):
    """Create a new PBS environment."""
    _new_scheduler_env(
        name=name,
        env={"kind": "pbs", "host": host.strip()},
        label="PBS",
        default_options=default_options,
        default_setup=default_setup,
        max_concurrent_jobs=max_concurrent_jobs,
        description=description,
        overwrite=overwrite,
        no_commit=no_commit,
        no_check_host=no_check_host,
    )


@new_app.command("htcondor-env")
def new_htcondor_env(
    name: Annotated[
        str, typer.Option("--name", "-n", help="Environment name.")
    ],
    host: Annotated[
        str,
        typer.Option(
            "--host", help="Host where HTCondor commands should run."
        ),
    ] = "localhost",
    default_options: Annotated[
        list[str],
        typer.Option(
            "--default-option",
            help=(
                "Default submit command (for example "
                "'request_memory=4GB'). Repeat for multiple commands."
            ),
        ),
    ] = [],
    default_setup: Annotated[
        list[str],
        typer.Option(
            "--default-setup",
            help=(
                "Default shell setup command to run before HTCondor jobs "
                "(for example 'export OMP_NUM_THREADS=1'). Repeat for "
                "multiple commands."
            ),
        ),
    ] = [],
    max_concurrent_jobs: Annotated[
        int | None,
        typer.Option(
            "--max-concurrent-jobs",
            help=(
                "Maximum number of this project's jobs allowed in the "
                "queue at once, or 0 for no limit. Submissions beyond this "
                "wait for a slot, so an iterated stage does not take over a "
                "shared cluster's queue. Unlimited by default."
            ),
        ),
    ] = None,
    osdf_dir: Annotated[
        str | None,
        typer.Option(
            "--osdf-dir",
            help=(
                "Directory on the host to serve images from through the "
                "Open Science Data Federation (for example "
                "'/ospool/ap40/data/$USER')."
            ),
        ),
    ] = None,
    description: Annotated[
        str | None, typer.Option("--description", help="Description.")
    ] = None,
    overwrite: Annotated[
        bool,
        typer.Option(
            "--overwrite",
            "-f",
            help="Overwrite any existing environment with this name.",
        ),
    ] = False,
    no_commit: Annotated[
        bool, typer.Option("--no-commit", help="Do not commit changes.")
    ] = False,
    no_check_host: Annotated[
        bool,
        typer.Option(
            "--no-check-host",
            help="Don't check the host can be reached over SSH.",
        ),
    ] = False,
):
    """Create a new HTCondor environment."""
    env = {"kind": "htcondor", "host": host.strip()}
    if osdf_dir:
        env["osdf_dir"] = osdf_dir
    _new_scheduler_env(
        name=name,
        env=env,
        label="HTCondor",
        default_options=default_options,
        default_setup=default_setup,
        max_concurrent_jobs=max_concurrent_jobs,
        description=description,
        overwrite=overwrite,
        no_commit=no_commit,
        no_check_host=no_check_host,
    )


@new_app.command("uv-venv")
def new_uv_venv(
    name: Annotated[
        str, typer.Option("--name", "-n", help="Environment name.")
    ],
    packages: Annotated[
        list[str] | None,
        typer.Argument(help="Packages to include in the environment."),
    ] = None,
    path: Annotated[
        str, typer.Option("--path", help="Path for requirements file.")
    ] = "requirements.txt",
    prefix: Annotated[
        str | None,
        typer.Option(
            "--prefix",
            help=(
                "Prefix for environment location (defaults to .venv, or "
                ".calkit/envs/<name>/.venv if .venv is already taken)."
            ),
        ),
    ] = None,
    python_version: Annotated[
        str | None, typer.Option("--python", "-p", help="Python version.")
    ] = None,
    description: Annotated[
        str | None, typer.Option("--description", help="Description.")
    ] = None,
    overwrite: Annotated[
        bool,
        typer.Option(
            "--overwrite",
            "-f",
            help="Overwrite any existing environment with this name.",
        ),
    ] = False,
    no_commit: Annotated[
        bool, typer.Option("--no-commit", help="Do not commit changes.")
    ] = False,
    no_check: Annotated[
        bool,
        typer.Option(
            "--no-check",
            help="Do not check environment is up-to-date after creation.",
        ),
    ] = False,
):
    """Create a new uv virtual environment."""
    from calkit.cli.check import check_environment
    from calkit.environments import DEFAULT_PYTHON_VERSION

    if python_version is None:
        python_version = DEFAULT_PYTHON_VERSION

    if os.path.isfile(path) and packages and not overwrite:
        raise_error("Output path already exists (use -f to overwrite)")
    elif packages is None and not os.path.isfile(path):
        raise_error("If path doesn't exist, packages must be specified")
    # Add environment to Calkit info
    ck_info = calkit.load_calkit_info()
    # If environments is a list instead of a dict, reformulate it
    envs = ck_info.get("environments", {})
    if isinstance(envs, list):
        typer.echo("Converting environments from list to dict")
        envs = {env.pop("name"): env for env in envs}
    if name in envs and not overwrite:
        raise_error(
            f"Environment with name {name} already exists "
            "(use -f to overwrite)"
        )
    # Only pin a prefix if one was explicitly given; otherwise it is resolved
    # on the fly (defaulting to .venv) at check/run time
    if prefix is not None and not overwrite:
        for other_name, other_env in envs.items():
            if other_env.get("prefix") == prefix:
                raise_error(
                    f"Environment '{other_name}' already exists with "
                    f"prefix '{prefix}'"
                )
    if packages is not None:
        packages_txt = "\n".join(packages)
        # Write environment to path
        _check_path_dir(path)
        with open(path, "w", encoding="utf-8") as f:
            f.write(packages_txt)
    typer.echo("Adding environment to calkit.yaml")
    env = dict(path=path, kind="uv-venv")
    if prefix is not None:
        env["prefix"] = prefix
    if python_version is not None:
        env["python"] = python_version
    if description is not None:
        env["description"] = description
    calkit.set_yaml_item(envs, name, env)
    ck_info["environments"] = envs
    with open("calkit.yaml", "w", encoding="utf-8") as f:
        ryaml.dump(ck_info, f)
    if not no_commit:
        repo = calkit.git.get_repo()
        repo.git.add(path)
        repo.git.add("calkit.yaml")
    if not no_check:
        env_lock_fpath = check_environment(env_name=name)
        if env_lock_fpath is not None and not no_commit:
            repo.git.add(env_lock_fpath)
    if not no_commit and repo.git.diff("--staged"):
        repo.git.commit(["-m", f"Add uv venv {name}"])


@new_app.command("venv")
def new_venv(
    packages: Annotated[
        list[str],
        typer.Argument(help="Packages to include in the environment."),
    ],
    name: Annotated[
        str, typer.Option("--name", "-n", help="Environment name.")
    ],
    path: Annotated[
        str, typer.Option("--path", help="Path for requirements file.")
    ] = "requirements.txt",
    prefix: Annotated[
        str | None,
        typer.Option(
            "--prefix",
            help=(
                "Prefix for environment location (defaults to .venv, or "
                ".calkit/envs/<name>/.venv if .venv is already taken)."
            ),
        ),
    ] = None,
    description: Annotated[
        str | None, typer.Option("--description", help="Description.")
    ] = None,
    overwrite: Annotated[
        bool,
        typer.Option(
            "--overwrite",
            "-f",
            help="Overwrite any existing environment with this name.",
        ),
    ] = False,
    no_commit: Annotated[
        bool, typer.Option("--no-commit", help="Do not commit changes.")
    ] = False,
    no_check: Annotated[
        bool,
        typer.Option(
            "--no-check",
            help="Do not check environment is up-to-date after creation.",
        ),
    ] = False,
):
    """Create a new Python virtual environment with venv."""
    from calkit.cli.check import check_environment

    if os.path.isfile(path) and not overwrite:
        raise_error("Output path already exists (use -f to overwrite)")
    repo = calkit.git.get_repo()
    # Add environment to Calkit info
    ck_info = calkit.load_calkit_info()
    # If environments is a list instead of a dict, reformulate it
    envs = ck_info.get("environments", {})
    if isinstance(envs, list):
        typer.echo("Converting environments from list to dict")
        envs = {env.pop("name"): env for env in envs}
    if name in envs and not overwrite:
        raise_error(
            f"Environment with name {name} already exists "
            "(use -f to overwrite)"
        )
    # Only pin a prefix if one was explicitly given; otherwise it is resolved
    # on the fly (defaulting to .venv) at check/run time
    if prefix is not None and not overwrite:
        for other_name, other_env in envs.items():
            if other_env.get("prefix") == prefix:
                raise_error(
                    f"Environment '{other_name}' already exists with "
                    f"prefix '{prefix}'"
                )
    packages_txt = "\n".join(packages)
    # Write environment to path
    _check_path_dir(path)
    with open(path, "w", encoding="utf-8") as f:
        f.write(packages_txt)
    repo.git.add(path)
    typer.echo("Adding environment to calkit.yaml")
    env = dict(path=path, kind="venv")
    if prefix is not None:
        env["prefix"] = prefix
    if description is not None:
        env["description"] = description
    calkit.set_yaml_item(envs, name, env)
    ck_info["environments"] = envs
    with open("calkit.yaml", "w", encoding="utf-8") as f:
        ryaml.dump(ck_info, f)
    repo.git.add("calkit.yaml")
    if not no_check:
        env_lock_fpath = check_environment(env_name=name)
        if env_lock_fpath is not None:
            repo.git.add(env_lock_fpath)
    if not no_commit and repo.git.diff("--staged"):
        repo.git.commit(["-m", f"Add venv {name}"])


@new_app.command("pixi-env")
def new_pixi_env(
    packages: Annotated[
        list[str],
        typer.Argument(help="Packages to include in the environment."),
    ],
    name: Annotated[
        str, typer.Option("--name", "-n", help="Environment name.")
    ],
    pip_packages: Annotated[
        list[str], typer.Option("--pip", help="Packages to install with pip.")
    ] = [],
    description: Annotated[
        str | None, typer.Option("--description", help="Description.")
    ] = None,
    platforms: Annotated[
        list[str], typer.Option("--platform", "-p", help="Platform.")
    ] = [],
    overwrite: Annotated[
        bool,
        typer.Option(
            "--overwrite",
            "-f",
            help="Overwrite any existing environment with this name.",
        ),
    ] = False,
    no_commit: Annotated[
        bool, typer.Option("--no-commit", help="Do not commit changes.")
    ] = False,
    no_check: Annotated[
        bool,
        typer.Option(
            "--no-check",
            help="Do not check environment is up-to-date after creation.",
        ),
    ] = False,
):
    """Create a new pixi virtual environment."""
    from calkit.cli.check import check_environment

    repo = calkit.git.get_repo()
    # Add environment to Calkit info
    ck_info = calkit.load_calkit_info()
    # If environments is a list instead of a dict, reformulate it
    envs = ck_info.get("environments", {})
    if isinstance(envs, list):
        typer.echo("Converting environments from list to dict")
        envs = {env.pop("name"): env for env in envs}
    if name in envs and not overwrite:
        raise_error(
            f"Environment with name {name} already exists "
            "(use -f to overwrite)"
        )
    # Create the environment now
    if not os.path.isfile("pixi.toml"):
        subprocess.run(
            [
                "pixi",
                "init",
                ".",
                "--format",
                "pixi",
            ]
        )
    # Ensure all platforms exist
    for p in platforms:
        subprocess.run(["pixi", "project", "platform", "add", p])
    # Install the packages
    for pkg in packages:
        subprocess.run(["pixi", "add", pkg, "--feature", name])
    # Install any PyPI packages
    for pkg in pip_packages:
        subprocess.run(["pixi", "add", "--pypi", pkg, "--feature", name])
    # Create a pixi environment
    subprocess.run(
        [
            "pixi",
            "project",
            "environment",
            "add",
            name,
            "--feature",
            name,
            "--force",
        ]
    )
    typer.echo("Adding environment to calkit.yaml")
    env = dict(kind="pixi", path="pixi.toml", name=name)
    if description is not None:
        env["description"] = description
    calkit.set_yaml_item(envs, name, env)
    ck_info["environments"] = envs
    with open("calkit.yaml", "w", encoding="utf-8") as f:
        ryaml.dump(ck_info, f)
    repo.git.add("pixi.toml")
    repo.git.add("calkit.yaml")
    if not no_check:
        env_lock_fpath = check_environment(env_name=name)
        if env_lock_fpath is not None:
            repo.git.add(env_lock_fpath)
    if not no_commit and repo.git.diff("--staged"):
        repo.git.commit(["-m", f"Add pixi env {name}"])


@new_app.command("julia-env")
def new_julia_env(
    packages: Annotated[
        list[str] | None,
        typer.Argument(
            help="Optional packages to include in the environment."
        ),
    ] = None,
    name: Annotated[
        str, typer.Option("--name", "-n", help="Environment name.")
    ] = "main",
    path: Annotated[
        str | None,
        typer.Option("--path", help="Path for Project.toml file."),
    ] = None,
    description: Annotated[
        str | None, typer.Option("--description", help="Description.")
    ] = None,
    julia_version: Annotated[
        str | None,
        typer.Option(
            "--julia",
            "-j",
            help="Julia version. Auto-detected if not supplied.",
        ),
    ] = None,
    overwrite: Annotated[
        bool,
        typer.Option(
            "--overwrite",
            "-f",
            help="Overwrite any existing environment with this name.",
        ),
    ] = False,
    no_commit: Annotated[
        bool, typer.Option("--no-commit", help="Do not commit changes.")
    ] = False,
    no_check: Annotated[
        bool,
        typer.Option(
            "--no-check",
            help="Do not check environment is up-to-date after creation.",
        ),
    ] = False,
):
    """Create a new Julia environment or add an existing one to calkit.yaml."""
    import git

    from calkit.cli.check import check_environment

    if path is None:
        path = "Project.toml"
    if not os.path.basename(path) == "Project.toml":
        raise_error(
            "Julia environment paths must point to a Project.toml file"
        )
    try:
        repo = calkit.git.get_repo()
    except git.InvalidGitRepositoryError:
        raise_error(
            "Current directory is not a Git repository; run calkit init"
        )
    # Add environment to Calkit info
    ck_info = calkit.load_calkit_info()
    # If environments is a list instead of a dict, reformulate it
    envs = ck_info.get("environments", {})
    if isinstance(envs, list):
        typer.echo("Converting environments from list to dict")
        envs = {env.pop("name"): env for env in envs}
    if name in envs and not overwrite:
        raise_error(
            f"Environment with name {name} already exists "
            "(use -f to overwrite)"
        )
    # Detect Julia version if not supplied
    if julia_version is None:
        try:
            julia_version = calkit.julia.get_version()
        except ValueError as e:
            raise_error(
                f"Failed to detect Julia version: {e}. "
                "Use --julia to specify a version."
            )
    # Check for duplicate Julia environments with same path and version
    for env_name, env_config in envs.items():
        if (
            env_config.get("kind") == "julia"
            and env_config.get("path") == path
            and env_config.get("julia") == julia_version
        ):
            raise_error(
                f"Julia environment '{env_name}' already exists with path "
                f"'{path}' and version '{julia_version}'; "
                f"Use a different path, version, or --overwrite to replace it"
            )
    env_dir = os.path.dirname(path)
    if env_dir:
        os.makedirs(env_dir, exist_ok=True)
    else:
        env_dir = "."
    project_exists = os.path.isfile(path)
    created_project_file = False
    # If packages are provided, initialize via Julia/Pkg.
    if packages:
        # First make sure the Julia version is installed
        cmd = ["juliaup", "add", julia_version]
        try:
            subprocess.run(cmd, check=True)
        except subprocess.CalledProcessError:
            raise_error(f"Failed to install Julia version {julia_version}")
        cmd = ["julia", f"+{julia_version}", f"--project={env_dir}", "-e"]
        install_cmd = f'using Pkg; Pkg.activate("{calkit.julia.escape_string(env_dir)}");'
        for package in packages or []:
            install_cmd += f' Pkg.add("{package}");'
        cmd.append(install_cmd)
        try:
            subprocess.run(cmd, check=True)
        except subprocess.CalledProcessError:
            raise_error("Failed to create new Julia environment")
    elif not project_exists:
        # Allow creating a Julia environment scaffold without requiring Julia
        # tooling at creation time. IJulia or other packages can be added later.
        with open(path, "w", encoding="utf-8") as f:
            f.write("[deps]\n")
        created_project_file = True
    typer.echo("Adding environment to calkit.yaml")
    env = dict(kind="julia", path=path, julia=julia_version)
    if description is not None:
        env["description"] = description
    calkit.set_yaml_item(envs, name, env)
    ck_info["environments"] = envs
    with open("calkit.yaml", "w", encoding="utf-8") as f:
        ryaml.dump(ck_info, f)
    if not no_commit:
        repo.git.add("calkit.yaml")
        if packages or created_project_file:
            repo.git.add(path)
        if packages:
            repo.git.add(os.path.join(env_dir, "Manifest.toml"))
        if not no_check and packages:
            env_lock_fpath = check_environment(env_name=name)
            if env_lock_fpath is not None:
                repo.git.add(env_lock_fpath)
        if repo.git.diff("--staged"):
            repo.git.commit(["-m", f"Add Julia env {name}"])


@new_app.command("renv")
def new_renv(
    name: Annotated[
        str, typer.Option("--name", "-n", help="Environment name.")
    ] = "main",
    packages: Annotated[
        list[str] | None,
        typer.Argument(help="Packages to include in the environment."),
    ] = None,
    path: Annotated[
        str | None,
        typer.Option(
            "--path",
            help="Environment file path. Must end with 'DESCRIPTION'.",
        ),
    ] = None,
    r_version: Annotated[
        str | None, typer.Option("--r-version", "-r", help="R version.")
    ] = None,
    description: Annotated[
        str | None, typer.Option("--description", help="Description.")
    ] = None,
    overwrite: Annotated[
        bool,
        typer.Option(
            "--overwrite",
            "-f",
            help="Overwrite any existing environment with this name.",
        ),
    ] = False,
    no_check: Annotated[
        bool,
        typer.Option(
            "--no-check",
            help="Do not check environment is up-to-date after creation.",
        ),
    ] = False,
    no_commit: Annotated[
        bool, typer.Option("--no-commit", help="Do not commit changes.")
    ] = False,
):
    """Create a new R environment with renv."""
    from calkit.environments import create_r_description_content
    from calkit.environments.renv import describe_missing_r, find_rscript

    if path is not None and not path.endswith("DESCRIPTION"):
        raise_error("Environment path must end with 'DESCRIPTION'")
    ck_info = calkit.load_calkit_info()
    envs = ck_info.get("environments", {})
    if name in envs and not overwrite:
        raise_error(
            f"Environment with name {name} already exists "
            "(use -f to overwrite)"
        )
    if path is None:
        if not envs:
            envdir = "."
            path = "DESCRIPTION"
        else:
            envdir = f".calkit/envs/{name}"
            os.makedirs(envdir, exist_ok=True)
            path = os.path.join(envdir, "DESCRIPTION")
    else:
        envdir = os.path.dirname(path)
        if envdir:
            os.makedirs(envdir, exist_ok=True)
        else:
            envdir = "."
    # Check if DESCRIPTION file exists and handle accordingly
    if os.path.isfile(path):
        if packages and not overwrite:
            raise_error(
                "DESCRIPTION file already exists (use -f to overwrite)"
            )
    else:
        # Create DESCRIPTION file
        if packages is None:
            packages = []
        desc_content = create_r_description_content(packages)
        with open(path, "w", encoding="utf-8") as f:
            f.write(desc_content)
    # If packages provided and overwrite, update DESCRIPTION
    if packages and overwrite and os.path.isfile(path):
        desc_content = create_r_description_content(packages)
        with open(path, "w", encoding="utf-8") as f:
            f.write(desc_content)
    # Check if renv is already initialized
    lock_path = os.path.join(envdir, "renv.lock")
    renv_already_initialized = os.path.isfile(lock_path)
    rscript = find_rscript(envdir, r_version, install=True)
    if rscript is None and not renv_already_initialized:
        raise_error(describe_missing_r(envdir, r_version))
    # Initialize renv if not already initialized
    if not renv_already_initialized:
        assert rscript is not None
        # First ensure renv is installed with CRAN mirror configured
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
        res = subprocess.run(install_cmd, cwd=envdir)
        if res.returncode != 0:
            raise_error("Failed to install renv package")
        # Now initialize renv
        init_cmd = [rscript, "-e", "renv::init(bare=TRUE)"]
        res = subprocess.run(init_cmd, cwd=envdir)
        if res.returncode != 0:
            raise_error("Failed to initialize renv environment")
    # Install packages from DESCRIPTION and create lockfile
    if packages and not no_check and not renv_already_initialized:
        assert rscript is not None
        # Use hydrate to install packages from DESCRIPTION
        hydrate_cmd = [rscript, "-e", "renv::hydrate()"]
        res = subprocess.run(hydrate_cmd, cwd=envdir)
        if res.returncode != 0:
            warn("Failed to hydrate environment from DESCRIPTION")
        # Create lockfile from DESCRIPTION
        snapshot_cmd = [
            rscript,
            "-e",
            "renv::snapshot(type='explicit', prompt=FALSE)",
        ]
        res = subprocess.run(snapshot_cmd, cwd=envdir)
        if res.returncode != 0:
            raise_error("Failed to create renv lockfile")
    # Add to calkit.yaml
    env_info = dict(kind="renv", path=path)
    if r_version:
        env_info["r"] = r_version
    if description:
        env_info["description"] = description
    calkit.set_yaml_item(envs, name, env_info)
    ck_info["environments"] = envs
    with open("calkit.yaml", "w", encoding="utf-8") as f:
        ryaml.dump(ck_info, f)
    if not no_commit:
        repo = calkit.git.get_repo()
        repo.git.add(path)
        if os.path.exists(lock_path):
            repo.git.add(lock_path)
        # Also add .Rprofile if it exists
        rprofile_path = os.path.join(envdir, ".Rprofile")
        if os.path.exists(rprofile_path):
            repo.git.add(rprofile_path)
        repo.git.add("calkit.yaml")
        if repo.git.diff("--staged"):
            repo.git.commit(["-m", f"Add renv environment {name}"])


@new_app.command("texlive-env")
def new_texlive_env(
    name: Annotated[
        str, typer.Option("--name", "-n", help="Environment name.")
    ] = "tex",
    packages: Annotated[
        list[str] | None,
        typer.Argument(
            help=(
                "TeX Live packages beyond the base set (pdfLaTeX, LuaLaTeX, "
                "latexmk); builds add what documents need anyway."
            )
        ),
    ] = None,
    release: Annotated[
        int | None,
        typer.Option(
            "--release",
            help=(
                "TeX Live release; defaults to the latest frozen one, "
                "written out so it only changes when you change it."
            ),
        ),
    ] = None,
    pandoc: Annotated[
        str | None,
        typer.Option(
            "--pandoc",
            help="Pandoc version to include, e.g., '3.12', for Markdown "
            "built into PDFs.",
        ),
    ] = None,
    description: Annotated[
        str | None, typer.Option("--description", help="Description.")
    ] = None,
    overwrite: Annotated[
        bool,
        typer.Option(
            "--overwrite", "-f", help="Overwrite an existing environment."
        ),
    ] = False,
    no_check: Annotated[
        bool,
        typer.Option(
            "--no-check",
            help="Don't lock and install it now.",
        ),
    ] = False,
    no_commit: Annotated[
        bool, typer.Option("--no-commit", help="Do not commit changes.")
    ] = False,
) -> None:
    """Create a new TeX Live environment, which builds LaTeX documents
    without Docker or a system TeX.
    """
    from calkit.cli.check import check_environment
    from calkit.environments.texlive import DEFAULT_RELEASE

    ck_info = calkit.load_calkit_info()
    envs = ck_info.get("environments", {})
    if name in envs and not overwrite:
        raise_error(
            f"Environment with name {name} already exists "
            "(use -f to overwrite)"
        )
    # Pinned, so a new default in Calkit doesn't move it
    env: dict = {"kind": "texlive", "release": release or DEFAULT_RELEASE}
    if packages:
        env["packages"] = packages
    if pandoc is not None:
        env["pandoc"] = pandoc
    if description is not None:
        env["description"] = description
    calkit.set_yaml_item(envs, name, env)
    ck_info["environments"] = envs
    calkit.save_calkit_info(ck_info)
    repo = calkit.git.get_repo()
    repo.git.add("calkit.yaml")
    if not no_check:
        env_lock_fpath = check_environment(env_name=name)
        if env_lock_fpath is not None:
            repo.git.add(env_lock_fpath)
    if not no_commit and repo.git.diff("--staged"):
        repo.git.commit(["-m", f"Add TeX Live environment {name}"])


@new_app.command("matlab-env")
def new_matlab_env(
    name: Annotated[
        str, typer.Option("--name", "-n", help="Environment name.")
    ] = "matlab",
    packages: Annotated[
        list[str] | None,
        typer.Argument(
            help="Packages to install, e.g., 'chebfun', 'cvx@2.2.2', or "
            "'owner/repo' for a GitHub repository's."
        ),
    ] = None,
    release: Annotated[
        str | None,
        typer.Option(
            "--release",
            "-r",
            help="MATLAB release, e.g., 'R2025b', or releases allowed, e.g., "
            "'>=R2024b', locked to one; defaults to the one on the PATH, "
            "written out so it only changes when you change it.",
        ),
    ] = None,
    products: Annotated[
        list[str] | None,
        typer.Option(
            "--product",
            "-p",
            help="MATLAB product needed, e.g., 'Optimization Toolbox'. Can "
            "be given more than once.",
        ),
    ] = None,
    paths: Annotated[
        list[str] | None,
        typer.Option(
            "--add-path",
            help="Project directory to put on MATLAB's path, with its "
            "subdirectories. Can be given more than once.",
        ),
    ] = None,
    description: Annotated[
        str | None, typer.Option("--description", help="Description.")
    ] = None,
    overwrite: Annotated[
        bool,
        typer.Option(
            "--overwrite", "-f", help="Overwrite an existing environment."
        ),
    ] = False,
    no_check: Annotated[
        bool,
        typer.Option("--no-check", help="Don't lock and install it now."),
    ] = False,
    no_commit: Annotated[
        bool, typer.Option("--no-commit", help="Do not commit changes.")
    ] = False,
) -> None:
    """Create a new MATLAB environment, with a locked MATLAB release,
    products, project paths, and packages.
    """
    from calkit.cli.check import check_environment

    ck_info = calkit.load_calkit_info()
    envs = ck_info.get("environments", {})
    if name in envs and not overwrite:
        raise_error(
            f"Environment with name {name} already exists "
            "(use -f to overwrite)"
        )
    try:
        if release is None:
            release = calkit.matlab.get_release(calkit.matlab.find_root())
        else:
            release = calkit.matlab.normalize_release_spec(release)
    except ValueError as e:
        raise_error(f"{e}; select a release with --release")
    env: dict = {"kind": "matlab"}
    if release is not None:
        env["release"] = release
    if products:
        env["products"] = products
    if paths:
        env["add_path"] = [pathlib.Path(p).as_posix() for p in paths]
    if packages:
        env["packages"] = packages
    if description is not None:
        env["description"] = description
    calkit.set_yaml_item(envs, name, env)
    ck_info["environments"] = envs
    calkit.save_calkit_info(ck_info)
    repo = calkit.git.get_repo()
    repo.git.add("calkit.yaml")
    if not no_check:
        env_lock_fpath = check_environment(env_name=name)
        if env_lock_fpath is not None:
            repo.git.add(env_lock_fpath)
    if not no_commit and repo.git.diff("--staged"):
        repo.git.commit(["-m", f"Add MATLAB environment {name}"])


@new_app.command("octave-env")
def new_octave_env(
    name: Annotated[
        str, typer.Option("--name", "-n", help="Environment name.")
    ] = "octave",
    packages: Annotated[
        list[str] | None,
        typer.Argument(
            help="Packages from Octave's package index, e.g., 'signal' or "
            "'signal@1.4.9'."
        ),
    ] = None,
    octave: Annotated[
        str | None,
        typer.Option(
            "--octave",
            help="Octave version, e.g., '10.3.0'; defaults to the one on "
            "the PATH, written out so it only changes when you change it.",
        ),
    ] = None,
    paths: Annotated[
        list[str] | None,
        typer.Option(
            "--add-path",
            help="Project directory to put on Octave's path, with its "
            "subdirectories. Can be given more than once.",
        ),
    ] = None,
    description: Annotated[
        str | None, typer.Option("--description", help="Description.")
    ] = None,
    overwrite: Annotated[
        bool,
        typer.Option(
            "--overwrite", "-f", help="Overwrite an existing environment."
        ),
    ] = False,
    no_check: Annotated[
        bool,
        typer.Option("--no-check", help="Don't lock and install it now."),
    ] = False,
    no_commit: Annotated[
        bool, typer.Option("--no-commit", help="Do not commit changes.")
    ] = False,
) -> None:
    """Create a new Octave environment, with a locked Octave version,
    project paths, and packages from Octave's package index.
    """
    from calkit.cli.check import check_environment
    from calkit.environments import octave as env_octave

    ck_info = calkit.load_calkit_info()
    envs = ck_info.get("environments", {})
    if name in envs and not overwrite:
        raise_error(
            f"Environment with name {name} already exists "
            "(use -f to overwrite)"
        )
    if octave is None:
        try:
            octave = env_octave.get_exe_version(env_octave.find_exe({}))
        except ValueError as e:
            raise_error(f"{e}; select a version with --octave")
    env: dict = {"kind": "octave"}
    if octave is not None:
        env["octave"] = octave
    if paths:
        env["add_path"] = [pathlib.Path(p).as_posix() for p in paths]
    if packages:
        env["packages"] = packages
    if description is not None:
        env["description"] = description
    calkit.set_yaml_item(envs, name, env)
    ck_info["environments"] = envs
    calkit.save_calkit_info(ck_info)
    repo = calkit.git.get_repo()
    repo.git.add("calkit.yaml")
    if not no_check:
        env_lock_fpath = check_environment(env_name=name)
        if env_lock_fpath is not None:
            repo.git.add(env_lock_fpath)
    if not no_commit and repo.git.diff("--staged"):
        repo.git.commit(["-m", f"Add Octave environment {name}"])


@new_app.command("nix-env")
def new_nix_env(
    packages: Annotated[
        list[str],
        typer.Argument(
            help="Nixpkgs packages to include in the dev shell (e.g. R)."
        ),
    ],
    name: Annotated[
        str, typer.Option("--name", "-n", help="Environment name.")
    ],
    path: Annotated[
        str | None,
        typer.Option(
            "--path",
            help="Flake file path. Must end with 'flake.nix'.",
        ),
    ] = None,
    nixpkgs_url: Annotated[
        str,
        typer.Option(
            "--nixpkgs-url",
            help="Flake input URL for nixpkgs.",
        ),
    ] = "github:NixOS/nixpkgs/nixos-unstable",
    description: Annotated[
        str | None, typer.Option("--description", help="Description.")
    ] = None,
    overwrite: Annotated[
        bool,
        typer.Option(
            "--overwrite",
            "-f",
            help="Overwrite any existing environment with this name.",
        ),
    ] = False,
    no_check: Annotated[
        bool,
        typer.Option(
            "--no-check",
            help="Do not run 'nix flake lock' after creating the flake.",
        ),
    ] = False,
    no_commit: Annotated[
        bool, typer.Option("--no-commit", help="Do not commit changes.")
    ] = False,
):
    """Create a new Nix flake-based environment."""
    import platform as _platform

    from calkit.environments import create_nix_flake_content

    if path is not None and not path.endswith("flake.nix"):
        raise_error("Environment path must end with 'flake.nix'")
    ck_info = calkit.load_calkit_info()
    envs = ck_info.get("environments", {})
    if name in envs and not overwrite:
        raise_error(
            f"Environment with name {name} already exists "
            "(use -f to overwrite)"
        )
    if path is None:
        # If no env exists yet, put the flake at the repo root; otherwise
        # nest it under .calkit/envs/<name>/ to keep peer flakes from
        # colliding on the same flake.lock.
        if not envs:
            envdir = "."
            path = "flake.nix"
        else:
            envdir = f".calkit/envs/{name}"
            os.makedirs(envdir, exist_ok=True)
            path = os.path.join(envdir, "flake.nix")
    else:
        envdir = os.path.dirname(path) or "."
        if envdir != ".":
            os.makedirs(envdir, exist_ok=True)
    if os.path.isfile(path) and not overwrite:
        raise_error(f"{path} already exists (use -f to overwrite)")
    content = create_nix_flake_content(
        packages=packages,
        description=description,
        nixpkgs_url=nixpkgs_url,
    )
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    # ``nix flake lock`` refuses to see files that aren't tracked by Git
    # when run inside a Git repo. Stage the new flake before locking so
    # the brand-new (still untracked) file is visible to Nix. Staging is
    # harmless when ``--no-commit`` is set -- the commit step is what we
    # gate on, not the staging.
    try:
        _flake_repo = calkit.git.get_repo()
    except calkit.git.InvalidGitRepositoryError:
        _flake_repo = None
    if _flake_repo is not None:
        _flake_repo.git.add(path)
    # Generate flake.lock for reproducibility unless skipped. The lock
    # is what makes the environment reproducible across machines, so we
    # want it committed alongside flake.nix.
    lock_path = os.path.join(envdir, "flake.lock")
    if not no_check:
        if shutil.which("nix") is None:
            if _platform.system() == "Windows":
                warn(
                    "Nix is not available natively on Windows; skipping "
                    "'nix flake lock'. Run Calkit inside WSL2 to generate "
                    "flake.lock."
                )
            else:
                warn(
                    "The 'nix' command was not found; skipping "
                    "'nix flake lock'. Install it with "
                    "'calkit install nix' or from https://nixos.org/download."
                )
        else:
            res = subprocess.run(
                [
                    "nix",
                    "--extra-experimental-features",
                    "nix-command flakes",
                    "flake",
                    "lock",
                ],
                cwd=envdir,
            )
            if res.returncode != 0:
                raise_error("Failed to generate flake.lock")
    env_info: dict = dict(kind="nix", path=path)
    if description:
        env_info["description"] = description
    calkit.set_yaml_item(envs, name, env_info)
    ck_info["environments"] = envs
    with open("calkit.yaml", "w", encoding="utf-8") as f:
        ryaml.dump(ck_info, f)
    if not no_commit and _flake_repo is not None:
        # ``path`` was already staged earlier so ``nix flake lock`` could
        # see it; just add the lock file (if produced) and calkit.yaml.
        if os.path.exists(lock_path):
            _flake_repo.git.add(lock_path)
        _flake_repo.git.add("calkit.yaml")
        if _flake_repo.git.diff("--staged"):
            _flake_repo.git.commit(["-m", f"Add nix environment {name}"])


class Status(str, Enum):
    in_progress = "in-progress"
    on_hold = "on-hold"
    completed = "completed"


@new_app.command(name="status")
def new_status(
    status: Annotated[
        Status,
        typer.Argument(help="Current status of the project."),
    ],
    message: Annotated[
        str,
        typer.Option(
            "--message",
            "-m",
            help="Optional message describing the status.",
        ),
    ] = "",
    no_commit: Annotated[
        bool,
        typer.Option(
            "--no-commit", help="Do not commit changes to the status log."
        ),
    ] = False,
):
    """Add a new project status to the log."""
    typer.echo(f"Adding {status.value} status log entry")
    fpath = os.path.join(".calkit", "status.csv")
    os.makedirs(".calkit", exist_ok=True)
    now = calkit.utcnow(remove_tz=False)
    # Append to end of CSV
    write_header = not os.path.isfile(fpath)
    with open(fpath, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if write_header:
            writer.writerow(["timestamp", "status", "message"])
        writer.writerow([now.isoformat(), status.value, message])
    if not no_commit:
        typer.echo("Committing")
        repo = calkit.git.get_repo()
        repo.git.add(fpath)
        repo.git.commit([fpath, "-m", f"Add {status.value} status log entry"])


class StageKind(str, Enum):
    python_script = "python-script"
    latex = "latex"
    r_script = "r-script"
    sh_script = "sh-script"
    bash_script = "bash-script"
    zsh_script = "zsh-script"
    matlab_script = "matlab-script"


class StageArgs:
    """This is just a way to deduplicate stage arguments."""

    name = Annotated[
        str,
        typer.Option("--name", "-n", help="Stage name, typically kebab-case."),
    ]
    environment = Annotated[
        str,
        typer.Option(
            "--environment", "-e", help="Environment to use to run the stage."
        ),
    ]
    inputs = Annotated[
        list[str],
        typer.Option(
            "--input", "-i", help="A path on which the stage depends."
        ),
    ]
    outputs = Annotated[
        list[str],
        typer.Option(
            "--output", "-o", help="A path that is produced by the stage."
        ),
    ]
    outs_no_delete = Annotated[
        list[str],
        typer.Option(
            "--out-no-delete",
            help="An output that should not be deleted before running.",
        ),
    ]
    outs_git = Annotated[
        list[str],
        typer.Option(
            "--out-git",
            help="An output that should be stored with Git instead of DVC.",
        ),
    ]
    outs_git_no_delete = Annotated[
        list[str],
        typer.Option(
            "--out-git-no-delete",
            help=(
                "An output that should be tracked with Git instead of DVC, "
                "and also should not be deleted before running stage."
            ),
        ),
    ]
    outs_no_store = Annotated[
        list[str],
        typer.Option(
            "--out-no-store",
            help="An output that should not be stored in version control.",
        ),
    ]
    outs_no_store_no_delete = Annotated[
        list[str],
        typer.Option(
            "--out-no-store-no-delete",
            help=(
                "An output that should not be stored in version control, "
                "and should not be deleted before running."
            ),
        ),
    ]
    overwrite = Annotated[
        bool,
        typer.Option(
            "--overwrite",
            "--force",
            "-f",
            help="Overwrite an existing stage with this name if necessary.",
        ),
    ]
    no_check = Annotated[
        bool,
        typer.Option(
            "--no-check",
            help="Do not check if the target, deps, environment, etc., exist.",
        ),
    ]
    no_commit = Annotated[
        bool, typer.Option("--no-commit", help="Do not commit changes to Git.")
    ]
    script_path = Annotated[
        str, typer.Option("--script-path", "-s", help="Path to script.")
    ]
    args = Annotated[
        list[str],
        typer.Option("--arg", help="Argument to pass to the script."),
    ]


def _save_stage(
    stage: calkit.models.pipeline.Stage,
    name: str,
    overwrite: bool = False,
    no_check: bool = False,
    no_commit: bool = False,
) -> None:
    """Save a Calkit pipeline stage."""
    from git.exc import InvalidGitRepositoryError

    ck_info = calkit.load_calkit_info()
    if "pipeline" not in ck_info:
        ck_info["pipeline"] = {}
    if "stages" not in ck_info["pipeline"]:
        ck_info["pipeline"]["stages"] = {}
    stages = ck_info["pipeline"]["stages"]
    if name in stages and not overwrite:
        raise_error(
            f"Stage '{name}' already exists; consider using --overwrite"
        )
    # Check its environments exist, each of a composed one, e.g., 'box:py',
    # other than this machine's
    if not no_check:
        env_names = ck_info.get("environments", {})
        for env_name in dict.fromkeys(
            [stage.outer_environment, stage.inner_environment]
        ):
            if env_name != "_system" and env_name not in env_names:
                raise_error(f"Environment {env_name} does not exist")
    stages[name] = stage.to_ck_dict()
    with open("calkit.yaml", "w", encoding="utf-8") as f:
        ryaml.dump(ck_info, f)
    if not no_commit:
        try:
            repo = calkit.git.get_repo()
        except InvalidGitRepositoryError:
            raise_error("Can't commit because this is not a Git repo")
        repo.git.add("calkit.yaml")
        if "calkit.yaml" in calkit.git.get_staged_files():
            repo.git.commit(
                [
                    "calkit.yaml",
                    "-m",
                    f"Add {stage.kind} pipeline stage '{name}'",
                ]
            )


def _add_detected_latex_inputs(
    target_path: str, inputs: list[str], wdir: str | None = None
) -> list[str]:
    """Append the files a LaTeX document reads to a stage's inputs.

    LaTeX resolves its own class, style, bibliography, and figure files,
    so without this they're invisible to the pipeline: editing the class
    file wouldn't rebuild the paper, and the web app's in-browser preview,
    which loads exactly what the stage declares, couldn't compile at all.
    Anything the user named explicitly is kept and not duplicated.
    """
    import calkit.latex
    from calkit.detect import filter_covered_inputs

    detected = filter_covered_inputs(
        calkit.latex.detect_inputs(target_path, wdir=wdir), inputs
    )
    if detected:
        typer.echo(f"Detected inputs: {', '.join(detected)}")
    return list(inputs) + detected


def _to_ck_outs(
    outputs: list[str],
    outs_git: list[str],
    outs_git_no_delete: list[str],
    outs_no_delete: list[str],
    outs_no_store: list[str],
    outs_no_store_no_delete: list[str],
) -> list[calkit.models.pipeline.StageOutput]:
    """Format stage outputs from CLI for Calkit pipeline."""
    ck_outs: list[calkit.models.pipeline.StageOutput] = list(outputs)
    for out in outs_git:
        ck_outs.append(
            calkit.models.pipeline.PathOutput(
                path=out,
                storage="git",
                delete_before_run=True,
            )
        )
    for out in outs_git_no_delete:
        ck_outs.append(
            calkit.models.pipeline.PathOutput(
                path=out,
                storage="git",
                delete_before_run=False,
            )
        )
    for out in outs_no_delete:
        ck_outs.append(
            calkit.models.pipeline.PathOutput(
                path=out,
                storage="dvc",
                delete_before_run=False,
            )
        )
    for out in outs_no_store:
        ck_outs.append(
            calkit.models.pipeline.PathOutput(
                path=out,
                storage=None,
                delete_before_run=True,
            )
        )
    for out in outs_no_store_no_delete:
        ck_outs.append(
            calkit.models.pipeline.PathOutput(
                path=out,
                storage=None,
                delete_before_run=False,
            )
        )
    return ck_outs


@new_app.command(name="python-script-stage")
def new_python_script_stage(
    name: StageArgs.name,
    environment: StageArgs.environment,
    script_path: StageArgs.script_path,
    args: StageArgs.args = [],
    inputs: StageArgs.inputs = [],
    outputs: StageArgs.outputs = [],
    outs_git: StageArgs.outs_git = [],
    outs_git_no_delete: StageArgs.outs_git_no_delete = [],
    outs_no_delete: StageArgs.outs_no_delete = [],
    outs_no_store: StageArgs.outs_no_store = [],
    outs_no_store_no_delete: StageArgs.outs_no_store_no_delete = [],
    iter_arg: Annotated[
        tuple[str, str] | None,
        typer.Option(
            "--iter",
            help=(
                "Iterate over an argument with a comma-separated list, e.g., "
                "--iter-arg var_name val1,val2,val3."
            ),
        ),
    ] = None,
    overwrite: StageArgs.overwrite = False,
    no_check: StageArgs.no_check = False,
    no_commit: StageArgs.no_commit = False,
) -> None:
    """Add a stage to the pipeline that runs a Python script."""
    from calkit.models.pipeline import StageIteration

    ck_outs = _to_ck_outs(
        outputs=outputs,
        outs_git=outs_git,
        outs_git_no_delete=outs_git_no_delete,
        outs_no_delete=outs_no_delete,
        outs_no_store=outs_no_store,
        outs_no_store_no_delete=outs_no_store_no_delete,
    )
    try:
        if iter_arg is not None:
            arg_name, vals = iter_arg
            i = [StageIteration(arg_name=arg_name, values=vals.split(","))]  # type: ignore
        else:
            i = None
        stage = calkit.models.pipeline.PythonScriptStage(
            kind="python-script",
            environment=environment,
            args=args,
            inputs=inputs,  # type: ignore
            outputs=ck_outs,
            script_path=script_path,
            iterate_over=i,
        )
    except Exception as e:
        raise_error(f"Invalid stage specification: {e}")
    _save_stage(
        stage=stage,
        name=name,
        overwrite=overwrite,
        no_check=no_check,
        no_commit=no_commit,
    )


@new_app.command(name="julia-script-stage")
def new_julia_script_stage(
    name: StageArgs.name,
    environment: StageArgs.environment,
    script_path: StageArgs.script_path,
    inputs: StageArgs.inputs = [],
    outputs: StageArgs.outputs = [],
    outs_git: StageArgs.outs_git = [],
    outs_git_no_delete: StageArgs.outs_git_no_delete = [],
    outs_no_delete: StageArgs.outs_no_delete = [],
    outs_no_store: StageArgs.outs_no_store = [],
    outs_no_store_no_delete: StageArgs.outs_no_store_no_delete = [],
    iter_arg: Annotated[
        tuple[str, str] | None,
        typer.Option(
            "--iter",
            help=(
                "Iterate over an argument with a comma-separated list, e.g., "
                "--iter-arg var_name val1,val2,val3."
            ),
        ),
    ] = None,
    overwrite: StageArgs.overwrite = False,
    no_check: StageArgs.no_check = False,
    no_commit: StageArgs.no_commit = False,
) -> None:
    """Add a stage to the pipeline that runs a Julia script."""
    from calkit.models.pipeline import StageIteration

    ck_outs = _to_ck_outs(
        outputs=outputs,
        outs_git=outs_git,
        outs_git_no_delete=outs_git_no_delete,
        outs_no_delete=outs_no_delete,
        outs_no_store=outs_no_store,
        outs_no_store_no_delete=outs_no_store_no_delete,
    )
    try:
        if iter_arg is not None:
            arg_name, vals = iter_arg
            i = [StageIteration(arg_name=arg_name, values=vals.split(","))]  # type: ignore
        else:
            i = None
        stage = calkit.models.pipeline.JuliaScriptStage(
            kind="julia-script",
            environment=environment,
            inputs=inputs,  # type: ignore
            outputs=ck_outs,
            script_path=script_path,
            iterate_over=i,
        )
    except Exception as e:
        raise_error(f"Invalid stage specification: {e}")
    _save_stage(
        stage=stage,
        name=name,
        overwrite=overwrite,
        no_check=no_check,
        no_commit=no_commit,
    )


@new_app.command(name="matlab-script-stage")
def new_matlab_script_stage(
    name: StageArgs.name,
    environment: StageArgs.environment,
    script_path: StageArgs.script_path,
    inputs: StageArgs.inputs = [],
    outputs: StageArgs.outputs = [],
    outs_git: StageArgs.outs_git = [],
    outs_git_no_delete: StageArgs.outs_git_no_delete = [],
    outs_no_delete: StageArgs.outs_no_delete = [],
    outs_no_store: StageArgs.outs_no_store = [],
    outs_no_store_no_delete: StageArgs.outs_no_store_no_delete = [],
    overwrite: StageArgs.overwrite = False,
    no_check: StageArgs.no_check = False,
    no_commit: StageArgs.no_commit = False,
):
    """Add a stage to the pipeline that runs a MATLAB script."""
    ck_outs = _to_ck_outs(
        outputs=outputs,
        outs_git=outs_git,
        outs_git_no_delete=outs_git_no_delete,
        outs_no_delete=outs_no_delete,
        outs_no_store=outs_no_store,
        outs_no_store_no_delete=outs_no_store_no_delete,
    )
    try:
        stage = calkit.models.pipeline.MatlabScriptStage(
            kind="matlab-script",
            environment=environment,
            inputs=inputs,  # type: ignore
            outputs=ck_outs,
            script_path=script_path,
        )
    except Exception as e:
        raise_error(f"Invalid stage specification: {e}")
    _save_stage(
        stage=stage,
        name=name,
        overwrite=overwrite,
        no_check=no_check,
        no_commit=no_commit,
    )


@new_app.command(name="latex-stage")
def new_latex_stage(
    name: StageArgs.name,
    environment: StageArgs.environment,
    target_path: Annotated[
        str, typer.Option("--target", help="Target .tex file path.")
    ],
    output_dir: Annotated[
        str | None,
        typer.Option(
            "--output-dir",
            help=(
                "Directory for the compiled PDF (passed to latexmk as "
                "-outdir). Ignored when a latexmkrc is provided."
            ),
        ),
    ] = None,
    aux_dir: Annotated[
        str | None,
        typer.Option(
            "--aux-dir",
            help=(
                "Directory for auxiliary files (passed to latexmk as "
                "-auxdir). Ignored when a latexmkrc is provided."
            ),
        ),
    ] = None,
    latexmkrc_path: Annotated[
        str | None,
        typer.Option(
            "--latexmkrc", help="Path to a latexmkrc file for compilation."
        ),
    ] = None,
    latexmk_args: Annotated[
        list[str],
        typer.Option(
            "--latexmk-arg",
            help=(
                "Extra argument passed through to latexmk. Repeat the option "
                "to pass more than one."
            ),
        ),
    ] = [],
    inputs: StageArgs.inputs = [],
    no_detect_inputs: Annotated[
        bool,
        typer.Option(
            "--no-detect-inputs",
            help=(
                "Don't add the class, style, bibliography, and figure files "
                "the document reads as inputs."
            ),
        ),
    ] = False,
    outputs: StageArgs.outputs = [],
    outs_git: StageArgs.outs_git = [],
    outs_git_no_delete: StageArgs.outs_git_no_delete = [],
    outs_no_delete: StageArgs.outs_no_delete = [],
    outs_no_store: StageArgs.outs_no_store = [],
    outs_no_store_no_delete: StageArgs.outs_no_store_no_delete = [],
    overwrite: StageArgs.overwrite = False,
    no_check: StageArgs.no_check = False,
    no_commit: StageArgs.no_commit = False,
):
    """Add a stage to the pipeline that compiles a LaTeX document."""
    ck_outs = _to_ck_outs(
        outputs=outputs,
        outs_git=outs_git,
        outs_git_no_delete=outs_git_no_delete,
        outs_no_delete=outs_no_delete,
        outs_no_store=outs_no_store,
        outs_no_store_no_delete=outs_no_store_no_delete,
    )
    if not no_detect_inputs:
        inputs = _add_detected_latex_inputs(target_path, inputs)
    try:
        stage = calkit.models.pipeline.LatexStage(
            kind="latex",
            environment=environment,
            target_path=target_path,
            output_dir=output_dir,
            aux_dir=aux_dir,
            latexmkrc_path=latexmkrc_path,
            latexmk_args=latexmk_args,
            inputs=inputs,  # type: ignore
            outputs=ck_outs,
        )
    except Exception as e:
        raise_error(f"Invalid stage specification: {e}")
    _save_stage(
        stage=stage,
        name=name,
        overwrite=overwrite,
        no_check=no_check,
        no_commit=no_commit,
    )


@new_app.command(name="markdown-stage")
def new_markdown_stage(
    name: StageArgs.name,
    target_path: Annotated[
        str, typer.Option("--target", help="Target Markdown file path.")
    ],
    environment: Annotated[
        str | None,
        typer.Option(
            "--environment",
            "-e",
            help="Environment for code blocks that don't name one.",
        ),
    ] = None,
    pdf: Annotated[
        bool,
        typer.Option(
            "--pdf", help="Also build it into a PDF with pandoc and LaTeX."
        ),
    ] = False,
    pdf_environment: Annotated[
        str | None,
        typer.Option(
            "--pdf-env",
            help="Environment for the PDF; by default the project's TeX Live "
            "environment, with pandoc added, or a new one.",
        ),
    ] = None,
    pdf_path: Annotated[
        str | None,
        typer.Option(
            "--pdf-path", help="Where to write the PDF, beside it by default."
        ),
    ] = None,
    inputs: StageArgs.inputs = [],
    overwrite: StageArgs.overwrite = False,
    no_check: StageArgs.no_check = False,
    no_commit: StageArgs.no_commit = False,
) -> None:
    """Add a stage to the pipeline from a Markdown file: its annotated code
    blocks, and optionally a PDF of it.
    """
    from calkit.environments.texlive import (
        DEFAULT_ENVIRONMENT,
        DEFAULT_PANDOC_VERSION,
    )

    if (pdf_environment or pdf_path) and not pdf:
        raise_error("--pdf-env and --pdf-path need --pdf")
    ck_info = calkit.load_calkit_info()
    stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    if name in stages and not overwrite:
        raise_error(
            f"Stage '{name}' already exists; consider using --overwrite"
        )
    ck_text = None
    if os.path.isfile("calkit.yaml"):
        with open("calkit.yaml", encoding="utf-8") as f:
            ck_text = f.read()
    pdf_cfg = None
    if pdf:
        # A TeX Live environment with pandoc, so neither has to be
        # installed on the machine: the project's, else a new one
        envs = ck_info.get("environments") or {}
        if pdf_environment is None:
            texlive = [
                n for n, e in envs.items() if e.get("kind") == "texlive"
            ]
            with_pandoc = [n for n in texlive if envs[n].get("pandoc")]
            if with_pandoc:
                pdf_environment = with_pandoc[0]
            elif texlive:
                pdf_environment = texlive[0]
                envs[pdf_environment]["pandoc"] = DEFAULT_PANDOC_VERSION
                # Its lock changes, which its stages depend on
                using = [
                    name
                    for name, st in (
                        (ck_info.get("pipeline") or {}).get("stages") or {}
                    ).items()
                    if isinstance(st, dict)
                    and pdf_environment
                    in [
                        st.get("environment"),
                        (st.get("pdf") or {}).get("environment"),
                    ]
                ]
                if using:
                    typer.echo(
                        f"Added pandoc to environment '{pdf_environment}'; "
                        f"its stages will rerun once: {', '.join(using)}"
                    )
            else:
                pdf_environment = "tex"
                n = 2
                while pdf_environment in envs:
                    pdf_environment = f"tex-{n}"
                    n += 1
                env = dict(DEFAULT_ENVIRONMENT)
                env["pandoc"] = DEFAULT_PANDOC_VERSION
                calkit.set_yaml_item(envs, pdf_environment, env)
            ck_info["environments"] = envs
            with open("calkit.yaml", "w", encoding="utf-8") as f:
                ryaml.dump(ck_info, f)
        elif not no_check and pdf_environment not in envs:
            raise_error(f"Environment {pdf_environment} does not exist")
        pdf_cfg = calkit.models.pipeline.MarkdownPdf(
            environment=pdf_environment, output_path=pdf_path
        )
    try:
        try:
            stage = calkit.models.pipeline.MarkdownStage(
                target_path=target_path,
                inputs=inputs,  # type: ignore
                pdf=pdf_cfg,
                environment=environment or "_system",
            )
        except Exception as e:
            raise_error(f"Invalid stage specification: {e}")
        _save_stage(
            stage=stage,
            name=name,
            overwrite=overwrite,
            no_check=no_check,
            no_commit=no_commit,
        )
    except BaseException:
        # Without the environment changed for it
        if ck_text is not None:
            with open("calkit.yaml", "w", encoding="utf-8") as f:
                f.write(ck_text)
        raise


@new_app.command(name="typst-stage")
def new_typst_stage(
    name: StageArgs.name,
    environment: StageArgs.environment,
    target_path: Annotated[
        str, typer.Option("--target", help="Target .typ file path.")
    ],
    output_path: Annotated[
        str | None,
        typer.Option(
            "--pdf", help="Path to write the PDF to, beside it by default."
        ),
    ] = None,
    typst_args: Annotated[
        list[str],
        typer.Option(
            "--typst-arg",
            help="Extra argument for 'typst compile'. Repeat the option to "
            "pass more than one.",
        ),
    ] = [],
    inputs: StageArgs.inputs = [],
    outputs: StageArgs.outputs = [],
    outs_git: StageArgs.outs_git = [],
    outs_git_no_delete: StageArgs.outs_git_no_delete = [],
    outs_no_delete: StageArgs.outs_no_delete = [],
    outs_no_store: StageArgs.outs_no_store = [],
    outs_no_store_no_delete: StageArgs.outs_no_store_no_delete = [],
    overwrite: StageArgs.overwrite = False,
    no_check: StageArgs.no_check = False,
    no_commit: StageArgs.no_commit = False,
) -> None:
    """Add a stage to the pipeline that compiles a Typst document.

    What it reads with Calkit's library, or with Typst's own functions
    given a path, and the Typst files it loads, are inputs without being
    listed.
    """
    try:
        stage = calkit.models.pipeline.TypstStage(
            environment=environment,
            target_path=target_path,
            output_path=output_path,
            args=typst_args,
            inputs=inputs,  # type: ignore
            outputs=_to_ck_outs(
                outputs=outputs,
                outs_git=outs_git,
                outs_git_no_delete=outs_git_no_delete,
                outs_no_delete=outs_no_delete,
                outs_no_store=outs_no_store,
                outs_no_store_no_delete=outs_no_store_no_delete,
            ),
        )
    except Exception as e:
        raise_error(f"Invalid stage specification: {e}")
    _save_stage(
        stage=stage,
        name=name,
        overwrite=overwrite,
        no_check=no_check,
        no_commit=no_commit,
    )


@new_app.command(name="quarto-stage")
def new_quarto_stage(
    name: StageArgs.name,
    environment: StageArgs.environment,
    target_path: Annotated[
        str, typer.Option("--target", help="Target .qmd file path.")
    ],
    to: Annotated[
        str | None,
        typer.Option(
            "--to",
            help="Output format, e.g., 'pdf', or what its front matter says "
            "by default.",
        ),
    ] = None,
    quarto_args: Annotated[
        list[str],
        typer.Option(
            "--quarto-arg",
            help="Extra argument for 'quarto render'. Repeat the option to "
            "pass more than one.",
        ),
    ] = [],
    inputs: StageArgs.inputs = [],
    outputs: StageArgs.outputs = [],
    outs_git: StageArgs.outs_git = [],
    outs_git_no_delete: StageArgs.outs_git_no_delete = [],
    outs_no_delete: StageArgs.outs_no_delete = [],
    outs_no_store: StageArgs.outs_no_store = [],
    outs_no_store_no_delete: StageArgs.outs_no_store_no_delete = [],
    overwrite: StageArgs.overwrite = False,
    no_check: StageArgs.no_check = False,
    no_commit: StageArgs.no_commit = False,
) -> None:
    """Add a stage to the pipeline that renders a Quarto document."""
    try:
        stage = calkit.models.pipeline.QuartoStage(
            environment=environment,
            target_path=target_path,
            to=to,
            args=quarto_args,
            inputs=inputs,  # type: ignore
            outputs=_to_ck_outs(
                outputs=outputs,
                outs_git=outs_git,
                outs_git_no_delete=outs_git_no_delete,
                outs_no_delete=outs_no_delete,
                outs_no_store=outs_no_store,
                outs_no_store_no_delete=outs_no_store_no_delete,
            ),
        )
    except Exception as e:
        raise_error(f"Invalid stage specification: {e}")
    _save_stage(
        stage=stage,
        name=name,
        overwrite=overwrite,
        no_check=no_check,
        no_commit=no_commit,
    )


@new_app.command(name="myst-stage")
def new_myst_stage(
    name: StageArgs.name,
    environment: StageArgs.environment,
    target_path: Annotated[
        str,
        typer.Option(
            "--target",
            help="The MyST project's folder, its myst.yml, or a document in "
            "it to build alone.",
        ),
    ],
    myst_args: Annotated[
        list[str],
        typer.Option(
            "--myst-arg",
            help="Extra argument for 'myst build', e.g., '--pdf'. Repeat the "
            "option to pass more than one.",
        ),
    ] = [],
    inputs: StageArgs.inputs = [],
    outputs: StageArgs.outputs = [],
    outs_git: StageArgs.outs_git = [],
    outs_git_no_delete: StageArgs.outs_git_no_delete = [],
    outs_no_delete: StageArgs.outs_no_delete = [],
    outs_no_store: StageArgs.outs_no_store = [],
    outs_no_store_no_delete: StageArgs.outs_no_store_no_delete = [],
    overwrite: StageArgs.overwrite = False,
    no_check: StageArgs.no_check = False,
    no_commit: StageArgs.no_commit = False,
) -> None:
    """Add a stage to the pipeline that builds a MyST project, or one
    document in it.
    """
    import calkit.myst

    if calkit.myst.get_target_paths(target_path)[0] is None:
        raise_error(f"There's no myst.yml for {target_path}")
    try:
        stage = calkit.models.pipeline.MystStage(
            environment=environment,
            target_path=target_path,
            args=myst_args,
            inputs=inputs,  # type: ignore
            outputs=_to_ck_outs(
                outputs=outputs,
                outs_git=outs_git,
                outs_git_no_delete=outs_git_no_delete,
                outs_no_delete=outs_no_delete,
                outs_no_store=outs_no_store,
                outs_no_store_no_delete=outs_no_store_no_delete,
            ),
        )
    except Exception as e:
        raise_error(f"Invalid stage specification: {e}")
    _save_stage(
        stage=stage,
        name=name,
        overwrite=overwrite,
        no_check=no_check,
        no_commit=no_commit,
    )


@new_app.command(name="mermaid-stage")
def new_mermaid_stage(
    name: StageArgs.name,
    source_path: Annotated[
        str,
        typer.Option("--source", help="Mermaid file to draw, e.g., a .mmd."),
    ],
    output_path: Annotated[
        str,
        typer.Option(
            "--output", "-o", help="File to draw to: a PDF, SVG, or PNG."
        ),
    ],
    environment: Annotated[
        str,
        typer.Option(
            "--environment",
            "-e",
            help="npm or Bun environment with the Mermaid CLI, created as "
            "an npm one if it doesn't exist.",
        ),
    ] = "mermaid",
    config_path: Annotated[
        str | None,
        typer.Option("--config", help="Mermaid configuration JSON file."),
    ] = None,
    overwrite: StageArgs.overwrite = False,
    no_check: StageArgs.no_check = False,
    no_commit: StageArgs.no_commit = False,
) -> None:
    """Add a stage to the pipeline that draws a Mermaid diagram."""
    from calkit.export import MERMAID_CLI_PACKAGE

    try:
        stage = calkit.models.pipeline.MermaidExportStage(
            kind="mermaid-export",
            environment=environment,
            source_path=source_path,
            outputs=[output_path],
            config_path=config_path,
        )
    except Exception as e:
        raise_error(f"Invalid stage specification: {e}")
    # The one drawing it, e.g., 'mermaid' in 'cluster:mermaid'
    env_name = stage.inner_environment
    envs = calkit.load_calkit_info().get("environments") or {}
    if env_name in envs and envs[env_name].get("kind") not in ("npm", "bun"):
        raise_error(f"Environment '{env_name}' isn't an npm or Bun one")
    if env_name not in envs:
        typer.echo(f"Creating npm environment '{env_name}'")
        _new_js_env(
            "npm",
            name=env_name,
            path=None,
            packages=[MERMAID_CLI_PACKAGE],
            description="Mermaid CLI, for drawing diagrams.",
            no_check=no_check,
            no_commit=no_commit,
        )
    _save_stage(
        stage=stage,
        name=name,
        overwrite=overwrite,
        no_check=no_check,
        no_commit=no_commit,
    )


class NotebookStorage(str, Enum):
    git = "git"
    dvc = "dvc"
    none = None


@new_app.command(name="jupyter-notebook-stage")
def new_jupyter_notebook_stage(
    name: StageArgs.name,
    environment: StageArgs.environment,
    notebook_path: Annotated[
        str, typer.Option("--notebook-path", help="Path to notebook.")
    ],
    inputs: StageArgs.inputs = [],
    outputs: StageArgs.outputs = [],
    outs_git: StageArgs.outs_git = [],
    outs_git_no_delete: StageArgs.outs_git_no_delete = [],
    outs_no_delete: StageArgs.outs_no_delete = [],
    outs_no_store: StageArgs.outs_no_store = [],
    outs_no_store_no_delete: StageArgs.outs_no_store_no_delete = [],
    html_storage: Annotated[
        NotebookStorage,
        typer.Option(
            "--html-storage",
            help=("In what system to store the HTML output of the notebook."),
        ),
    ] = NotebookStorage.dvc,
    cleaned_ipynb_storage: Annotated[
        NotebookStorage,
        typer.Option(
            "--cleaned-ipynb-storage",
            help=(
                "In what system to store the cleaned ipynb output of "
                "the notebook."
            ),
        ),
    ] = NotebookStorage.git,
    executed_ipynb_storage: Annotated[
        NotebookStorage,
        typer.Option(
            "--executed-ipynb-storage",
            help=(
                "In what system to store the executed ipynb output of "
                "the notebook."
            ),
        ),
    ] = NotebookStorage.dvc,
    overwrite: StageArgs.overwrite = False,
    no_check: StageArgs.no_check = False,
    no_commit: StageArgs.no_commit = False,
):
    """Add a stage to the pipeline that runs a Jupyter notebook."""
    ck_outs = _to_ck_outs(
        outputs=outputs,
        outs_git=outs_git,
        outs_git_no_delete=outs_git_no_delete,
        outs_no_delete=outs_no_delete,
        outs_no_store=outs_no_store,
        outs_no_store_no_delete=outs_no_store_no_delete,
    )
    try:
        stage = calkit.models.pipeline.JupyterNotebookStage(
            kind="jupyter-notebook",
            environment=environment,
            inputs=inputs,  # type: ignore
            outputs=ck_outs,
            notebook_path=notebook_path,
            html_storage=html_storage.value,
            cleaned_ipynb_storage=cleaned_ipynb_storage.value,
            executed_ipynb_storage=executed_ipynb_storage.value,
        )
    except Exception as e:
        raise_error(f"Invalid stage specification: {e}")
    _save_stage(
        stage=stage,
        name=name,
        overwrite=overwrite,
        no_check=no_check,
        no_commit=no_commit,
    )


@new_app.command(name="release")
def new_release(
    name: Annotated[
        str,
        typer.Option(
            "--name",
            "-n",
            help=(
                "A name for the release, typically kebab-case or a semantic "
                "version. "
                "Will be used for the Git tag and GitHub release title."
            ),
        ),
    ],
    release_kind: Annotated[
        str | None,
        typer.Option(
            "--kind",
            help=(
                "What kind of release to create. "
                "Will attempt to infer from path if not provided."
            ),
        ),
    ] = None,
    paths: Annotated[
        list[str] | None,
        typer.Argument(
            help=(
                "The path to release; '.' for a project release. "
                "A GitHub release can take several."
            )
        ),
    ] = None,
    release_title: Annotated[
        str | None,
        typer.Option(
            "--title",
            help=(
                "Title for the release where it's published. By default, "
                "an archive's record takes the title of what's released, "
                "and a GitHub release that title and the release name, or "
                "the name alone."
            ),
        ),
    ] = None,
    release_description: Annotated[
        str | None,
        typer.Option(
            "--description",
            "--desc",
            help=(
                "A description of the release. "
                "Will be auto-generated if not provided."
            ),
        ),
    ] = None,
    release_date: Annotated[
        str | None,
        typer.Option("--date", help="Release date. Will default to today."),
    ] = None,
    include_pipeline: Annotated[
        bool,
        typer.Option(
            "--pipeline",
            help=(
                "Include everything needed to reproduce the released path, "
                "i.e., the pipeline, its lock file, and the stages, inputs, "
                "and environments the path depends on. Stages unrelated to "
                "the path are left out."
            ),
        ),
    ] = False,
    embed_kit: Annotated[
        bool,
        typer.Option(
            "--kit",
            help=(
                "Embed a kit in the released file (what makes it, so it "
                "can be unpacked into a project); see 'calkit new kit'."
            ),
        ),
    ] = False,
    no_docker_images: Annotated[
        bool,
        typer.Option(
            "--no-docker-images",
            help=(
                "Do not archive the project's Docker images in the release."
            ),
        ),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Only print actions that would be taken but don't take them.",
        ),
    ] = False,
    no_commit: Annotated[
        bool,
        typer.Option(
            "--no-commit",
            help="Do not commit changes to Git repo.",
        ),
    ] = False,
    no_push: Annotated[
        bool,
        typer.Option(
            "--no-push",
            help="Do not push to Git remote.",
        ),
    ] = False,
    internal_release: Annotated[
        bool,
        typer.Option(
            "--internal",
            help=(
                "Create an internal release that is not published to an "
                "archival service. Still creates a Git tag and release "
                "record in calkit.yaml, but does not upload files or create "
                "a GitHub release."
            ),
        ),
    ] = False,
    no_github_release: Annotated[
        bool,
        typer.Option(
            "--no-github",
            help="Do not create a GitHub release.",
        ),
    ] = False,
    to: Annotated[
        str | None,
        typer.Option(
            "--to",
            help=(
                "Where to release to: an archival service (zenodo or "
                "caltechdata), or github, for a GitHub release with the "
                "paths as its files and no DOI; ignored for --internal "
                "releases. "
                "If not specified, default_archival_service from the config "
                "will be used."
            ),
        ),
    ] = None,
    draft_only: Annotated[
        bool,
        typer.Option(
            "--draft",
            help="Create draft record with reserved DOI but do not publish.",
        ),
    ] = False,
    github_latest: Annotated[
        bool | None,
        typer.Option(
            "--github-latest/--no-github-latest",
            help=(
                "With --to github, whether to mark the release as the "
                "repo's latest. By default, only a project release is."
            ),
        ),
    ] = None,
    license_ids: Annotated[
        list[str],
        typer.Option(
            "--license",
            help=(
                "License ID (from https://spdx.org/licenses). "
                "Multiple can be specified. "
                "Will try to infer from LICENSE file, if present."
            ),
        ),
    ] = [],
    verbose: Annotated[
        bool,
        typer.Option(
            "--verbose",
            "-v",
            help="Print verbose output.",
        ),
    ] = False,
):
    """Create a new release."""
    import tempfile

    import dotenv

    import calkit.dvc
    import calkit.github
    import calkit.kits
    import calkit.pipeline

    if to is None:
        to = calkit.config.read().default_archival_service
    to = to.lower()
    path = paths[0] if paths else "."
    to_github = to == "github" and not internal_release
    # An archival service gives a DOI to cite, and needs a record to match
    archived = not internal_release and not to_github
    if paths and len(paths) > 1:
        if not to_github:
            raise_error(
                "Only a GitHub release, i.e., --to github, takes more than "
                "one path"
            )
        if "." in paths:
            raise_error("A project release can't include other paths")
        if include_pipeline or embed_kit:
            raise_error("--pipeline and --kit take one path")
    if github_latest is not None and not to_github:
        raise_error("--github-latest only applies with --to github")
    if to_github:
        if draft_only:
            raise_error("A GitHub release can't be a draft")
        if no_github_release:
            raise_error("--no-github can't be used with --to github")
        # GitHub makes a release from a tag it has
        if no_push and not dry_run:
            raise_error("A GitHub release pushes its tag; drop --no-push")
    dotenv.load_dotenv()
    ck_info = calkit.load_calkit_info()
    releases = ck_info.get("releases", {})
    # TODO: Enable resuming a release if upload failed part-way?
    if name in releases:
        raise_error(f"Release with name '{name}' already exists")
    repo = calkit.git.get_repo()
    if name in repo.tags:
        raise_error(f"Git tag with name '{name}' already exists")
    # A release commits to calkit.yaml and pushes the branch it's on, neither
    # of which works from a detached HEAD. Check before anything is uploaded,
    # so a release can't get published and then fail on the way out.
    will_push = (
        not dry_run and not no_push and not no_commit and not draft_only
    )
    if repo.head.is_detached and will_push:
        # Suggest creating a branch rather than checking one out, since in a
        # worktree the branch they'd want may be checked out elsewhere
        raise_error(
            "HEAD is detached, so there is no branch to commit the release "
            "record to and push; create a branch at this revision first, "
            "e.g., with `git switch -c <branch>`"
        )
    # Detect the release kind from the path unless it was given with --kind. A
    # "." path is always a project release; otherwise prefer a declared
    # artifact in calkit.yaml, falling back to auto-detection from the path
    # (e.g. a PDF under slides/ is a presentation).
    kind_given = release_kind is not None
    if path == ".":
        if release_kind is None:
            release_kind = "project"
        artifact = None
    else:
        detected_kind, artifact = calkit.releases.find_artifact(path, ck_info)
        if detected_kind is None:
            detected_kind = calkit.detect.detect_artifact_kind(
                pathlib.Path(path).as_posix(),
            )
        if release_kind is None:
            # Several paths are of no one kind, and neither is one Calkit
            # can't tell the kind of
            if len(paths or []) > 1:
                detected_kind = None
            release_kind = detected_kind
    if release_kind is not None and release_kind not in [
        "project",
        "publication",
        "figure",
        "dataset",
        "presentation",
        "software",
    ]:
        raise_error(f"Unknown release type '{release_kind}'")
    # External (archival) releases require a valid service and access token;
    # internal releases are stored locally and need neither.
    github_url = None
    if internal_release:
        to = "none"
    elif to_github:
        github_url = calkit.detect_project_github_url()
        if github_url is None:
            raise_error("Project has no GitHub remote to release to")
        typer.echo("Checking for GitHub token")
        try:
            calkit.github.get_token()
        except Exception as e:
            raise_error(f"No access to GitHub: {e}")
    else:
        if to not in calkit.releases.SERVICES:
            raise_error(
                f"Unknown release destination '{to}'; choose from: "
                f"{[*calkit.releases.SERVICES.keys(), 'github']}"
            )
        publisher_name = calkit.releases.SERVICES[to]["name"]
        # Check that we have access to the service
        typer.echo(f"Checking for {to} token")
        try:
            calkit.invenio.get_token(service=to, connect=True)  # type: ignore
        except Exception as e:
            raise_error(str(e))
    # Check that the pipeline is up-to-date, limiting the check to the stage
    # that produces the released artifact when releasing a single path.
    targets = None
    # The stage that builds the released path, whose upstream stages define
    # what a --pipeline release carries
    pipeline_stage = ""
    if path != ".":
        stage_name = calkit.pipeline.get_stage_for_output(path, ck_info)
        if stage_name is None:
            if include_pipeline or embed_kit:
                raise_error(
                    f"No pipeline stage produces '{path}', "
                    "so there is no pipeline to release along with it"
                )
        else:
            targets = [stage_name]
            pipeline_stage = stage_name
    elif embed_kit:
        raise_error("Only a file can carry a kit, not a project release")
    elif include_pipeline:
        # A project release carries the whole pipeline already
        typer.echo("Project releases already include the pipeline")
        include_pipeline = False
    # A path released as a kind of thing the project doesn't yet declare
    # it as gets declared, so it's known as one from here on. With several
    # paths, which one is of that kind can't be told. Software is left
    # out, since its entry needs a title and description.
    if (
        kind_given
        and artifact is None
        and path != "."
        and len(paths or []) == 1
        and release_kind
        in ["publication", "dataset", "figure", "presentation"]
    ):
        ck_info.setdefault(f"{release_kind}s", []).append(
            {"path": pathlib.Path(path).as_posix()}
            | ({"stage": pipeline_stage} if pipeline_stage else {})
        )
    # With several paths, each one's stage is checked
    for other_path in (paths or [])[1:]:
        other_stage = calkit.pipeline.get_stage_for_output(other_path, ck_info)
        if other_stage is not None and other_stage not in (targets or []):
            targets = [*(targets or []), other_stage]
    # What's released, and what checking it reads, is fetched from the
    # project's storage if it's recorded for this commit but not on this
    # machine, so no pull is needed first
    try:
        calkit.releases.fetch_missing_paths(paths or ["."], targets)
    except Exception as e:
        raise_error(str(e))
    if embed_kit and include_pipeline:
        raise_error("Use --kit or --pipeline, not both")
    if embed_kit:
        if not os.path.isfile(path):
            raise_error(f"Only a file can carry a calkit: {path}")
        with open(path, "rb") as f:
            try:
                calkit.kits.get_format(f.read(), path)
            except ValueError as e:
                raise_error(str(e))
    # A release that carries its pipeline is checked by running it, which
    # needs the project's requirements met, so check them as 'calkit run'
    # does before anything slow, like building environments or archiving.
    # A project archive with no pipeline isn't run, as in
    # check_project_release_archive, so its requirements don't matter here.
    has_pipeline = bool(ck_info.get("pipeline")) or os.path.isfile("dvc.yaml")
    if include_pipeline or (path == "." and archived and has_pipeline):
        typer.echo("Checking project requirements")
        # Variables the project sets itself can meet its requirements, as
        # they do for 'calkit run'
        calkit.set_env_vars(ck_info=ck_info)
        for req_wdir, req_info in calkit.iter_projects(ck_info=ck_info):
            try:
                with calkit.in_project(req_wdir):
                    # A dry run doesn't install anything
                    calkit.check_requirements(
                        ck_info=req_info,
                        interactive=False if dry_run else None,
                    )
            except Exception as e:
                raise_error(
                    "Project requirements aren't met, so the release can't "
                    "be checked by running its pipeline: "
                    f"{calkit.describe_project(req_wdir)}{e}"
                )
    typer.echo("Checking pipeline is up-to-date for release")
    status = calkit.pipeline.get_status(
        ck_info=ck_info,
        targets=targets,
        check_environments=True,
        clean_notebooks=True,
        compile_to_dvc=True,
    )
    if status.errors:
        raise_error("Pipeline checks failed: " + "; ".join(status.errors))
    if status.failed_environment_checks:
        raise_error(
            "Pipeline environment checks failed for: "
            + ", ".join(status.failed_environment_checks)
        )
    if status.is_stale:
        raise_error(
            "Pipeline is not up-to-date; out-of-date stages: "
            + ", ".join(status.stale_stage_names)
        )
    release_dir = f".calkit/releases/{name}"
    if release_date is None:
        release_date = str(calkit.utcnow().date())
    typer.echo(f"Using release date: {release_date}")
    git_rev = repo.git.rev_parse(["--short", "HEAD"])
    # This goes both beside the archive, which is the copy the archival
    # service displays, and inside it, so an extracted copy still says what
    # produced it. Rebuilt below once a more specific title is known.
    release_readme = calkit.releases.create_release_readme(
        release_kind=release_kind,
        name=name,
        git_rev=git_rev,
        title=ck_info.get("title"),
    )
    # Fields below are populated only for external (archival) releases;
    # internal releases leave them empty.
    doi = None
    url = None
    record_id = None
    doi_md = None
    stored_path_posix = None
    if internal_release:
        # Internal releases are frozen local snapshots: store a
        # self-describing copy of the artifact in the repo. They are not
        # uploaded to an archival service, so they need no authors, license,
        # or DOI---just a stored file, a record, and a Git tag. Files are
        # stored as-is (renamed); folders and whole-project releases are
        # zipped.
        project_name = calkit.detect_project_name(prepend_owner=False)
        if path == "." or os.path.isdir(path):
            stored_filename = f"{project_name}-{name}.zip"
            is_zip = True
        elif os.path.isfile(path):
            # Releasing the pipeline along with the artifact means shipping
            # more than one file, so the artifact gets zipped up with it
            if include_pipeline:
                stored_filename = f"{project_name}-{name}.zip"
                is_zip = True
            else:
                _, ext = os.path.splitext(os.path.basename(path))
                stored_filename = f"{project_name}-{name}{ext}"
                is_zip = False
        else:
            raise_error(f"Release path '{path}' does not exist")
        stored_path = os.path.join(release_dir, stored_filename)
        stored_path_posix = pathlib.Path(stored_path).as_posix()
        if dry_run:
            action = "archive" if is_zip else "copy"
            typer.echo(f"Would {action} {path} to {stored_path_posix}")
        else:
            os.makedirs(release_dir, exist_ok=True)
            overrides: dict[str, str] = {}
            if include_pipeline:
                typer.echo(f"Pruning project to what builds {path}")
                try:
                    overrides, zipped_paths = calkit.releases.prune_for_stage(
                        ck_info, pipeline_stage
                    )
                except Exception as e:
                    raise_error(
                        f"Failed to prune project for stage "
                        f"'{pipeline_stage}': {e}"
                    )
            elif is_zip:
                zipped_paths = (
                    calkit.releases.ls_files() if path == "." else [path]
                )
            else:
                zipped_paths = []
            if is_zip:
                typer.echo(f"Archiving {path} to {stored_path_posix}")
                calkit.releases.zip_paths(
                    stored_path,
                    zipped_paths,
                    overrides=overrides
                    | {"CALKIT-RELEASE.md": release_readme},
                )
                if include_pipeline:
                    typer.echo("Checking extracted release archive")
                    try:
                        calkit.releases.check_project_release_archive(
                            stored_path, verbose=verbose
                        )
                    except Exception as e:
                        raise_error(str(e))
            elif embed_kit:
                typer.echo(f"Embedding kit in {stored_path_posix}")
                try:
                    calkit.kits.write_copy(
                        path,
                        stored_path,
                        up_to_date=True,
                        ck_info=ck_info,
                        allow_uncommitted=False,
                    )
                except ValueError as e:
                    raise_error(str(e))
            else:
                typer.echo(f"Copying {path} to {stored_path_posix}")
                shutil.copy2(path, stored_path)
            # Store the artifact with the same storage as its source (Git or
            # DVC), falling back to ``calkit add``'s auto-detection.
            from calkit.cli.main.core import add as add_to_repo

            storage = calkit.releases.get_storage_for_path(
                path, ck_info=ck_info
            )
            add_to_repo([stored_path], to=storage)
    elif to_github:
        # Only the record is kept in the project: files go to GitHub as they
        # are, or carrying a kit, and folders zipped
        project_name = calkit.detect_project_name(prepend_owner=False)
        url = f"{github_url}/releases/tag/{name}"
        with tempfile.TemporaryDirectory() as asset_dir:
            asset_paths: dict[str, str] = {}
            for release_path in paths or ["."]:
                if release_path == "." or os.path.isdir(release_path):
                    asset_name = (
                        f"{project_name}-{name}".replace("/", "-")
                        if release_path == "."
                        else os.path.basename(os.path.normpath(release_path))
                    ) + ".zip"
                    asset_path = os.path.join(asset_dir, asset_name)
                    if not dry_run:
                        typer.echo(f"Archiving {release_path} to {asset_name}")
                        calkit.releases.zip_paths(
                            asset_path,
                            calkit.releases.ls_files()
                            if release_path == "."
                            else [release_path],
                            overrides={"CALKIT-RELEASE.md": release_readme},
                        )
                elif os.path.isfile(release_path):
                    asset_name = os.path.basename(release_path)
                    asset_path = release_path
                    if embed_kit:
                        asset_path = os.path.join(asset_dir, asset_name)
                        if not dry_run:
                            typer.echo(f"Embedding kit in {asset_name}")
                            try:
                                calkit.kits.write_copy(
                                    release_path,
                                    asset_path,
                                    up_to_date=True,
                                    ck_info=ck_info,
                                    allow_uncommitted=False,
                                )
                            except ValueError as e:
                                raise_error(str(e))
                else:
                    raise_error(
                        f"Release path '{release_path}' does not exist"
                    )
                if asset_name in asset_paths:
                    raise_error(
                        "More than one released path would be named "
                        f"'{asset_name}' on GitHub"
                    )
                asset_paths[asset_name] = asset_path
            # What builds the path goes up beside it, checked by running it
            if include_pipeline:
                asset_name = (
                    f"{project_name}-{name}".replace("/", "-") + ".zip"
                )
                if asset_name in asset_paths:
                    raise_error(
                        f"'{path}' and its pipeline would both be named "
                        f"'{asset_name}' on GitHub"
                    )
                asset_path = os.path.join(asset_dir, asset_name)
                if not dry_run:
                    typer.echo(f"Pruning project to what builds {path}")
                    try:
                        (
                            pipeline_overrides,
                            pipeline_paths,
                        ) = calkit.releases.prune_for_stage(
                            ck_info, pipeline_stage
                        )
                    except Exception as e:
                        raise_error(
                            f"Failed to prune project for stage "
                            f"'{pipeline_stage}': {e}"
                        )
                    typer.echo(f"Archiving pipeline to {asset_name}")
                    calkit.releases.zip_paths(
                        asset_path,
                        pipeline_paths,
                        overrides=pipeline_overrides
                        | {"CALKIT-RELEASE.md": release_readme},
                    )
                    typer.echo("Checking extracted release archive")
                    try:
                        calkit.releases.check_project_release_archive(
                            asset_path, verbose=verbose
                        )
                    except Exception as e:
                        raise_error(str(e))
                asset_paths[asset_name] = asset_path
            if dry_run:
                typer.echo(
                    f"Would have created GitHub release {name} with: "
                    + ", ".join(asset_paths)
                )
            else:
                # The tag goes up first, for GitHub to make the release
                # from, and comes back down if that fails
                repo.git.tag(
                    [
                        "-a",
                        name,
                        "-m",
                        release_description or f"Release {name}",
                    ]
                )
                tag_pushed = False
                try:
                    repo.git.push(["origin", f"refs/tags/{name}"])
                    tag_pushed = True
                    typer.echo("Creating GitHub release")
                    url = calkit.github.create_release(
                        "/".join(str(github_url).rstrip("/").split("/")[-2:]),
                        name,
                        body=release_description or "",
                        asset_paths=asset_paths,
                        title=release_title
                        or calkit.releases.get_default_title(
                            name, paths or ["."], ck_info
                        ),
                        # A file's release isn't the project's latest
                        # version, unless that's asked for
                        make_latest=(
                            path == "."
                            if github_latest is None
                            else github_latest
                        ),
                    )["html_url"]
                except BaseException as e:
                    repo.git.tag(["-d", name])
                    # A tag already on the remote, which the push above
                    # was refused for, isn't this release's to remove
                    if tag_pushed:
                        try:
                            repo.git.push(["origin", f":refs/tags/{name}"])
                        except Exception:
                            warn(
                                f"Couldn't remove tag {name} from the "
                                "remote; delete it before trying again"
                            )
                    # An interrupt cleans up like a failure, then stops
                    if not isinstance(e, Exception):
                        raise
                    raise_error(f"Failed to create GitHub release: {e}")
                typer.echo(f"Created GitHub release at: {url}")
    else:
        release_files_dir = release_dir + "/files"
        os.makedirs(release_files_dir, exist_ok=True)
        # Ignore release files dir; external release artifacts are staged here for
        # upload only and are not committed to the repo.
        typer.echo(f"Ignoring {release_files_dir}")
        gitignore_path = release_dir + "/.gitignore"
        with open(gitignore_path, "w", encoding="utf-8") as f:
            f.write("/files\n")
        if not dry_run:
            repo.git.add(gitignore_path)
        project_description = ck_info.get("description")
        # Gather up the list of files to upload
        if path == ".":
            if release_kind is None:
                release_kind = "project"
            # Settle the title before building the archive, since the README
            # that goes inside it is headed with the title
            title = ck_info.get("title")
            if title is None:
                warn("Project has no title")
                title = typer.prompt("Enter a title for the project")
                ck_info["title"] = title
                if not dry_run:
                    with open("calkit.yaml", "w", encoding="utf-8") as f:
                        calkit.ryaml.dump(ck_info, f)
            release_readme = calkit.releases.create_release_readme(
                release_kind=release_kind,
                name=name,
                git_rev=git_rev,
                title=title,
            )
            zip_path = release_files_dir + "/archive.zip"
            all_paths = calkit.releases.ls_files()
            typer.echo(f"Adding files to {zip_path}")
            calkit.releases.zip_paths(
                zip_path,
                all_paths,
                overrides={"CALKIT-RELEASE.md": release_readme},
            )
            typer.echo("Checking extracted project release archive")
            try:
                calkit.releases.check_project_release_archive(
                    zip_path, verbose=verbose
                )
            except Exception as e:
                raise_error(str(e))
        else:
            # TODO: Handle directories, e.g., datasets
            if not os.path.isfile(path):
                raise_error("Single artifact releases must be a single file")
            if embed_kit:
                typer.echo(f"Embedding kit in copy in {release_files_dir}")
                try:
                    calkit.kits.write_copy(
                        path,
                        os.path.join(
                            release_files_dir, os.path.basename(path)
                        ),
                        up_to_date=True,
                        ck_info=ck_info,
                        allow_uncommitted=False,
                    )
                except ValueError as e:
                    raise_error(str(e))
            else:
                typer.echo(f"Copying {path} into {release_files_dir}")
                shutil.copy2(path, release_files_dir)
            title = None
            artifact = None
            if release_kind is not None:
                # Check that this artifact actually exists
                artifact_key = (
                    "software"
                    if release_kind == "software"
                    else f"{release_kind}s"
                )
                for a in ck_info.get(artifact_key, []):
                    if os.path.normpath(a.get("path", "")) == os.path.normpath(
                        path
                    ):
                        artifact = a
                        title = artifact.get("title")
                        break
                if artifact is None:
                    raise_error(
                        f"{release_kind} at {path} not defined in calkit.yaml"
                    )
            if title is None:
                # Nothing in calkit.yaml titles it, so the record is titled
                # for the project and the path, and not the release's name,
                # which is the record's version
                project_title = ck_info.get(
                    "title"
                ) or calkit.detect_project_name(prepend_owner=False)
                title = f"{project_title}: {path}"
            release_readme = calkit.releases.create_release_readme(
                release_kind=release_kind,
                name=name,
                git_rev=git_rev,
                title=title,
            )
            # Ship the artifact's provenance beside it: the stages that
            # build it, their inputs and environments, and a pipeline and
            # lock file pruned to match
            if include_pipeline:
                zip_path = release_files_dir + "/archive.zip"
                typer.echo(f"Pruning project to what builds {path}")
                try:
                    overrides, all_paths = calkit.releases.prune_for_stage(
                        ck_info, pipeline_stage
                    )
                except Exception as e:
                    raise_error(
                        f"Failed to prune project for stage "
                        f"'{pipeline_stage}': {e}"
                    )
                typer.echo(f"Adding files to {zip_path}")
                calkit.releases.zip_paths(
                    zip_path,
                    all_paths,
                    overrides=overrides
                    | {"CALKIT-RELEASE.md": release_readme},
                )
                typer.echo("Checking extracted project release archive")
                try:
                    calkit.releases.check_project_release_archive(
                        zip_path, verbose=verbose
                    )
                except Exception as e:
                    raise_error(str(e))
        # Save a metadata file with each DVC file's MD5 checksum
        dvc_md5s = calkit.releases.make_dvc_md5s(
            zipfile=(
                "archive.zip" if path == "." or include_pipeline else None
            ),
            paths=None if path == "." else [path],
        )
        dvc_md5s_path = release_dir + "/dvc-md5s.yaml"
        typer.echo(f"Saving DVC MD5 info to {dvc_md5s_path}")
        with open(dvc_md5s_path, "w", encoding="utf-8") as f:
            calkit.ryaml.dump(dvc_md5s, f)
        if not dry_run:
            repo.git.add(dvc_md5s_path)
        # Archive the project's Docker images, so reproducing it doesn't
        # depend on a registry keeping them around, and leave breadcrumbs
        # behind so the environment check can fetch them back
        if (path == "." or include_pipeline) and not no_docker_images:
            typer.echo("Archiving Docker images")
            docker_images = calkit.releases.save_docker_images(
                release_files_dir
            )
            if docker_images:
                docker_images_path = os.path.join(
                    release_dir, calkit.releases.DOCKER_IMAGES_FNAME
                )
                typer.echo(f"Saving Docker image info to {docker_images_path}")
                with open(docker_images_path, "w", encoding="utf-8") as f:
                    calkit.ryaml.dump(docker_images, f)
                if not dry_run:
                    repo.git.add(docker_images_path)
        # Write the same README beside the archive, since this is the copy
        # the archival service renders on the record page
        readme_path = release_files_dir + "/README.md"
        with open(readme_path, "w", encoding="utf-8") as f:
            f.write(release_readme)
        # Check size of files dir
        size = calkit.get_size(release_files_dir)
        typer.echo(f"Release size: {(size / 1e6):.1f} MB")
        if size >= 50e9:
            raise_error(f"Release is too large (>50 GB) to upload to {to}")
        # Upload to InvenioRDM instance
        # Is there already a record for this release, which indicates we should
        # create a new version?
        try:
            project_name = calkit.detect_project_name(prepend_owner=True)
        except Exception:
            raise_error("Could not detect project name")
        invenio_description = ""
        if project_description is not None:
            invenio_description += project_description + "\n\n"
        if release_description is not None:
            invenio_description += release_description + "\n\n"
        invenio_description += (
            f"This is an archive of release '{name}' from the Calkit project "
            f"'{project_name}'."
        )
        record_id = None
        # SPDX IDs are case-insensitive, but the InvenioRDM license vocabulary
        # used by Zenodo and CaltechDATA only accepts them lowercased
        license_ids = [lid.strip().lower() for lid in license_ids]
        # Detect project license IDs if necessary
        if not license_ids:
            license_file = calkit.licenses.find_license_file()
            if license_file is None:
                typer.echo("No project license found.")
                use_default_license = typer.confirm(
                    "Would you like to use the default (MIT/CC-BY-4.0)?",
                    default=True,
                )
                if not use_default_license:
                    raise_error("Please generate a license file and try again")
                copyright_holder = typer.prompt(
                    "Please enter the copyright holder for the license "
                    "(e.g., your full name)"
                )
                license_txt = calkit.licenses.LICENSE_TEMPLATE_DUAL.format(
                    year=calkit.utcnow().year,
                    copyright_holder=copyright_holder,
                )
                with open("LICENSE", "w", encoding="utf-8") as f:
                    f.write(license_txt)
                repo.git.add("LICENSE")
                license_ids = ["mit", "cc-by-4.0"]
            else:
                typer.echo(f"Detecting license(s) from {license_file}")
                with open(license_file, encoding="utf-8") as f:
                    license_txt = f.read()
                license_ids = calkit.licenses.detect_license_ids(license_txt)
                if license_ids:
                    typer.echo(
                        f"Detected license(s): {', '.join(license_ids)}"
                    )
                else:
                    warn(
                        f"Could not detect any known license in {license_file}; "
                        "specify one explicitly with --license"
                    )
        if not license_ids:
            raise_error("Project has no license(s) defined")
        if release_title is not None:
            title = release_title
        invenio_metadata = dict(
            title=title,
            description=invenio_description,
            notes=f"Created from Calkit project {project_name} release {name}.",
            publication_date=release_date,
            version=name,
            publisher=publisher_name,
            rights=[{"id": lid} for lid in license_ids],
        )
        # Add related identifiers
        github_url = calkit.detect_project_github_url()
        related_identifiers = []
        if github_url is not None:
            related_identifiers.append(
                {
                    "identifier": github_url,
                    "scheme": "url",
                    "relation_type": {"id": "issupplementto"},
                    "resource_type": {"id": "other"},
                }
            )
        invenio_metadata["related_identifiers"] = related_identifiers
        # TODO: Add calkit.io URL if applicable?
        # Determine creators from authors. CITATION.cff is the single source of
        # truth for authors, so read them from there; if none are defined yet,
        # prompt for them and persist them to CITATION.cff.
        authors = calkit.releases.read_authors_from_cff()
        if authors:
            typer.echo(f"Read {len(authors)} author(s) from CITATION.cff")
        else:
            warn("No authors defined for the project")
            # A dry run changes nothing, the config included
            authors = calkit.releases.prompt_authors(save_user=not dry_run)
            # Write authors out to CITATION.cff
            if not dry_run:
                typer.echo("Writing authors to CITATION.cff")
                calkit.releases.set_cff_authors(authors, ck_info=ck_info)
                repo.git.add("CITATION.cff")
        invenio_creators = []
        for author in authors:
            orcid = author.get("orcid")
            creator: dict = {
                "person_or_org": {
                    "type": "personal",
                    "given_name": author["first_name"],
                    "family_name": author["last_name"],
                    "identifiers": [{"identifier": orcid}] if orcid else [],
                },
            }
            # Affiliation is optional (e.g., authors read from CITATION.cff may
            # not specify one)
            affiliation = author.get("affiliation")
            if affiliation:
                creator["affiliations"] = [{"name": affiliation}]
            invenio_creators.append(creator)
        invenio_metadata["creators"] = invenio_creators  # type: ignore
        # Set InvenioRDM resource_type based on release_type and artifact kind
        if release_kind == "publication":
            pubtype = artifact.get("kind")  # type: ignore
            if pubtype == "journal-article":
                resource_type = "publication-article"
            else:
                resource_type = "publication-other"
        elif release_kind == "presentation":
            # Posters are presentations here, but InvenioRDM has a distinct
            # resource type for them
            if artifact.get("kind") == "poster":  # type: ignore
                resource_type = "poster"
            else:
                resource_type = "presentation"
        elif release_kind == "figure":
            resource_type = "image-figure"
        elif release_kind in ["dataset", "software"]:
            resource_type = release_kind
        else:
            # Default for "project" and other unknown types
            resource_type = "other"
        invenio_metadata["resource_type"] = {"id": resource_type}  # type: ignore
        doi = None
        url = None
        for existing_name, existing_release in releases.items():
            if (
                existing_release.get("kind") == release_kind
                and existing_release.get("path") == path
                and existing_release.get("publisher") == to
            ):
                record_id = existing_release.get("record_id")
                typer.echo(
                    f"Found existing {to} record ID {record_id} "
                    f"in release {existing_name} to create new version for"
                )
                break
        if not dry_run:
            typer.echo(f"Uploading to {to}")
            if record_id is not None:
                # Create a new version of the existing record
                # TODO: This might fail if a new version is in progress, in which
                # case we should discard that
                invenio_dep = calkit.invenio.post(
                    f"/records/{record_id}/versions",
                    service=to,  # type: ignore
                )
                typer.echo("Created new version record")
                record_id = invenio_dep["id"]
                typer.echo(f"Created new version with record ID: {record_id}")
                # Now update that draft with the metadata
                typer.echo("Updating draft metadata")
                calkit.invenio.put(
                    f"/records/{record_id}/draft",
                    json=dict(metadata=invenio_metadata),
                    service=to,  # type: ignore
                )
            else:
                invenio_dep = calkit.invenio.post(
                    "/records",
                    json=dict(metadata=invenio_metadata),
                    service=to,  # type: ignore
                )
                if verbose:
                    typer.echo(
                        f"Invenio records post response:\n{invenio_dep}"
                    )
                record_id = invenio_dep["id"]
            files = os.listdir(release_files_dir)
            for filename in files:
                calkit.invenio.upload_file_with_progress(
                    record_id,
                    os.path.join(release_files_dir, filename),
                    service=to,  # type: ignore
                )
            # Reserve a DOI on the draft before publishing. The publish action's
            # response only echoes back the DOI under "pids" if one was reserved
            # on the draft first (otherwise "pids" comes back empty), so always
            # reserve here to get a stable identifier.
            typer.echo(f"Reserving DOI for {to} draft record ID {record_id}")
            doi_resp = calkit.invenio.post(
                f"/records/{record_id}/draft/pids/doi",
                service=to,  # type: ignore
            )
            if verbose:
                typer.echo(f"DOI reservation response:\n{doi_resp}")
            doi = calkit.invenio.extract_doi(doi_resp)
            if doi is None:
                raise_error(
                    f"Failed to reserve DOI for {to} draft record {record_id}"
                )
            if draft_only:
                url = f"https://doi.org/{doi}"
                typer.echo(f"Created {to} draft with reserved DOI: {doi}")
            else:
                # Publish the record
                typer.echo(f"Publishing {to} record ID {record_id}")
                invenio_dep = calkit.invenio.post(
                    f"/records/{record_id}/draft/actions/publish",
                    service=to,  # type: ignore
                )
                if verbose:
                    typer.echo(f"Publish response:\n{invenio_dep}")
                record_id = invenio_dep["id"]
                # Prefer the DOI from the publish response, but fall back to the
                # reserved DOI (and a fetch of the published record) since the
                # publish action returns 202 and may not echo "pids" immediately.
                # Polling failures are tolerated: we already have the reserved DOI,
                # so a transient error while the record settles should not abort
                # the release.
                published_doi = calkit.invenio.extract_doi(invenio_dep)
                for _ in range(10):
                    if published_doi is not None:
                        break
                    time.sleep(1)
                    try:
                        record = calkit.invenio.get(
                            f"/records/{record_id}",
                            service=to,  # type: ignore
                        )
                    except Exception as e:
                        if verbose:
                            typer.echo(
                                f"Polling for published DOI failed: {e}"
                            )
                        continue
                    published_doi = calkit.invenio.extract_doi(record)
                if published_doi is not None:
                    doi = published_doi
                else:
                    typer.echo(
                        "Could not confirm minted DOI from published record; "
                        f"falling back to reserved DOI {doi}"
                    )
                url = f"https://doi.org/{doi}"
                typer.echo(f"Published to {to} with DOI: {doi}")
        else:
            typer.echo(f"Would have posted {to} record: {invenio_metadata}")
        # If this is a project release, add badge to project README
        doi_md = None
        if release_kind == "project" and doi is not None:
            typer.echo("Adding DOI badge to README.md")
            doi_md = calkit.releases.create_doi_badge(doi, to)
            if os.path.isfile("README.md"):
                with open("README.md", encoding="utf-8") as f:
                    readme_txt = f.read()
            else:
                readme_txt = ""
            readme_txt = calkit.releases.add_doi_badge_to_readme(
                readme_txt, badge=doi_md, title=title
            )
            if not dry_run:
                with open("README.md", "w", encoding="utf-8") as f:
                    f.write(readme_txt)
                # Stage only after the file is closed; otherwise the buffered
                # contents may not be flushed to disk yet and Git would stage an
                # empty file
                repo.git.add("README.md")
            else:
                typer.echo(f"Would have updated README.md to:\n{readme_txt}")
    # Create Git tag
    git_tag_message = release_description
    if git_tag_message is None:
        git_tag_message = f"Release {name}"
    if to_github and not dry_run:
        # Tagged above
        pass
    elif not dry_run and not draft_only:
        repo.git.tag(["-a", name, "-m", git_tag_message])
    else:
        typer.echo(
            f"Would have created Git tag {name} with message: "
            f"{git_tag_message}"
        )
    # Save release in Calkit info
    from calkit.models.core import Release

    release = Release(
        kind=release_kind,  # type: ignore
        path=paths if paths and len(paths) > 1 else path,
        title=release_title,
        git_rev=git_rev,
        calkit_version=calkit.__version__,
        date=release_date,
        publisher=None if internal_release else to,
        record_id=record_id,
        doi=doi,
        url=url,
        description=release_description,
        internal=internal_release,
        stored_path=stored_path_posix,
        includes_pipeline=include_pipeline,
    ).model_dump()
    releases[name] = release
    ck_info["releases"] = releases
    # Create/update CITATION.cff file, preserving existing authors
    # A GitHub release has no DOI to cite
    if release_kind == "project" and archived:
        cff = calkit.releases.create_citation_cff(
            ck_info=ck_info,
            release_name=name,
            release_date=release_date,
            authors=authors,
        )
        if dry_run:
            typer.echo(f"Would write CITATION.cff:\n{cff}")
        else:
            typer.echo("Writing CITATION.cff")
            with open("CITATION.cff", "w", encoding="utf-8") as f:
                calkit.ryaml.dump(cff, f)
            repo.git.add("CITATION.cff")
    if archived:
        # Add to references so it can be cited
        typer.echo("Adding BibTeX entry to references")
        reference_collections = ck_info.get("references", [])
        if len(reference_collections) > 1:
            warn("Multiple references collections; writing to first")
        if not reference_collections:
            references = dict(path="references.bib")
            ck_info["references"] = [references]
        else:
            references = reference_collections[0]
        ref_path = references.get("path", "references.bib")
        try:
            # Read the existing references as raw text so we can append the new
            # entry without reformatting the user's existing entries
            if os.path.isfile(ref_path):
                with open(ref_path, encoding="utf-8") as f:
                    existing_text = f.read()
            else:
                existing_text = ""
            bibtex_doi = doi
            if bibtex_doi is None and dry_run:
                mock_suffix = "".join(
                    ch if (ch.isalnum() or ch in ".-_") else "-"
                    for ch in name.lower()
                )
                bibtex_doi = f"10.0000/calkit-dry-run.{mock_suffix}"
            invenio_bibtex = calkit.releases.create_bibtex(
                authors=authors,
                release_date=release_date,
                title=title,  # type: ignore
                doi=bibtex_doi,
                record_id=record_id,  # type: ignore
                service=to,  # type: ignore
            )
            new_entries = calkit.releases.parse_bibtex(invenio_bibtex)
            if not new_entries:
                raise ValueError("Failed to parse generated BibTeX entry")
            new_entry = new_entries[0]
            # Search through existing entries for any with the same DOI, and
            # replace them (by citation key) if there is a match. Tolerate parse
            # errors here (e.g., non-standard or temporarily-invalid BibTeX) by
            # skipping replacement detection and still appending the new entry.
            new_doi = new_entry.get("doi")
            replace_ids = []
            if new_doi:
                try:
                    existing_entries = calkit.releases.parse_bibtex(
                        existing_text
                    )
                except Exception as e:
                    warn(f"Could not parse existing references to dedupe: {e}")
                    existing_entries = []
                replace_ids = [
                    entry["ID"]
                    for entry in existing_entries
                    if entry.get("doi") == new_doi
                ]
            if replace_ids:
                typer.echo(
                    "Found matching DOI in existing references "
                    f"({len(replace_ids)} entr"
                    f"{'y' if len(replace_ids) == 1 else 'ies'}); "
                    "replacing"
                )
            new_text = calkit.releases.add_bibtex_entry(
                existing_text, invenio_bibtex, replace_ids=replace_ids
            )
            if dry_run:
                typer.echo(f"Would write updated references to {ref_path}")
            else:
                with open(ref_path, "w", encoding="utf-8") as f:
                    f.write(new_text)
                repo.git.add(ref_path)
        except Exception as e:
            warn(f"Failed to add to references: {e}")
    # Write out Calkit metadata
    if not dry_run:
        typer.echo("Writing to calkit.yaml")
        with open("calkit.yaml", "w", encoding="utf-8") as f:
            calkit.ryaml.dump(ck_info, f)
        repo.git.add("calkit.yaml")
    else:
        typer.echo(f"Would have created release:\n{release}")
    # Commit with Git
    kind_text = f"{release_kind} " if release_kind else ""
    if not dry_run and calkit.git.get_staged_files() and not no_commit:
        repo.git.commit(["-m", f"Create new {kind_text}release {name}"])
    # Push with Git
    if will_push and to_github:
        # Its tag is already up, and no other local tag is its to push
        try:
            repo.git.push(["origin", repo.active_branch.name])
        except Exception as e:
            warn(
                f"Released to GitHub, but couldn't push the commit recording "
                f"it to {repo.active_branch.name}: {e}\nPush it, e.g., "
                "through a pull request if the branch is protected."
            )
    elif will_push:
        repo.git.push(["origin", repo.active_branch.name, "--tags"])
        # Now create GitHub release (external releases only)
        if archived and not no_github_release:
            typer.echo("Creating GitHub release")
            release_body = ""
            if doi_md is not None:
                release_body += doi_md + "\n\n"
            if release_description is not None:
                release_body += release_description
            resp = calkit.hub.post(
                f"/projects/{project_name}/github-releases",
                json=dict(
                    tag_name=name,
                    body=release_body,
                ),
            )
            typer.echo(f"Created GitHub release at: {resp['url']}")
            # TODO: Upload assets for GitHub release if they're not too big?
    typer.echo(f"New {kind_text}release {name} successfully created")
    return release


@new_app.command(name="workspace")
def new_workspace(
    branch: Annotated[
        str,
        typer.Argument(
            help=(
                "The branch to work on there, created from the current "
                "commit unless it exists here or on a remote."
            )
        ),
    ],
    path: Annotated[
        str | None,
        typer.Option(
            "--path",
            help=(
                "Where to put it; defaults to beside this one, named after "
                "it and the branch."
            ),
        ),
    ] = None,
    start_point: Annotated[
        str | None,
        typer.Option(
            "--from",
            help="What to start a new branch from, e.g., another branch.",
        ),
    ] = None,
) -> None:
    """Create another workspace for this project, e.g., to work on a change
    without disturbing this one.

    It's a Git worktree that shares the main checkout's DVC cache, so its data
    is checked out without being pulled again.
    """
    import calkit.dvc.zip

    repo = calkit.git.get_repo()
    root = str(repo.working_dir)
    # The main checkout, which differs when this is a worktree itself, so
    # every workspace is named after it and shares its DVC cache
    main_root = calkit.git.get_main_worktree_dir(repo) or root
    if path is None:
        name = re.sub(r"[^A-Za-z0-9._-]+", "-", branch).strip("-.")
        path = os.path.join(
            os.path.dirname(main_root), f"{os.path.basename(main_root)}-{name}"
        )
    path = os.path.abspath(path)
    if os.path.exists(path):
        raise_error(f"{path} already exists")
    # A branch only on a remote, e.g., pushed from another machine, tracks it
    # rather than starting over from here
    remote_ref = None
    if branch not in repo.heads and start_point is None:
        remotes = sorted(
            (r.name for r in repo.remotes), key=lambda n: n != "origin"
        )
        for remote in remotes:
            ref = f"refs/remotes/{remote}/{branch}"
            try:
                repo.git.rev_parse("--verify", "--quiet", ref)
            except Exception:
                continue
            remote_ref = ref
            break
    if branch in repo.heads:
        if start_point is not None:
            raise_error(f"Branch '{branch}' exists, so it can't start --from")
        args = ["--", path, branch]
    elif remote_ref is not None:
        args = ["--track", "-b", branch, "--", path, remote_ref]
    else:
        # Positionals after --, so none can be taken as an option
        args = ["-b", branch, "--", path]
        args += [start_point] if start_point else []
    try:
        repo.git.worktree("add", *args)
    except Exception as e:
        raise_error(f"Could not create the worktree: {e}")
    # Never through a link the branch committed in place of .dvc, which
    # could point outside the workspace
    if os.path.islink(os.path.join(path, ".dvc")):
        warn("Not setting up DVC there, since its .dvc is a link")
    # A branch can predate DVC being set up here, so it needs none
    elif os.path.isdir(os.path.join(root, ".dvc")) and os.path.isdir(
        os.path.join(path, ".dvc")
    ):
        # The remotes' settings, e.g., their auth, live in the local config,
        # which Git doesn't carry over
        cache_root = root
        if os.path.isdir(os.path.join(main_root, ".dvc")):
            cache_root = main_root
        for source in (root, main_root):
            local_config = os.path.join(source, ".dvc", "config.local")
            if os.path.isfile(local_config):
                # Never through a link the branch committed in its place
                dest = os.path.join(path, ".dvc", "config.local")
                if os.path.islink(dest):
                    os.remove(dest)
                shutil.copy(local_config, dest)
                break
        cache_dir = calkit.dvc.get_dvc_repo(cache_root).cache.local_cache_dir
        calkit.dvc.run_dvc_command(
            ["config", "--local", "cache.dir", cache_dir], cwd=path
        )
        # Data that was never pulled here stays missing until it is
        if calkit.dvc.run_dvc_command(["checkout", "--quiet"], cwd=path):
            warn("Some data isn't in the cache; run 'calkit pull' there")
        calkit.dvc.zip.sync_all(direction="to-workspace", wdir=path)
    typer.echo(f"Created a workspace at {path} on branch '{branch}'")


@new_app.command(name="kit")
def new_kit(
    path: Annotated[
        str, typer.Argument(help="Path of a figure or document to share.")
    ],
    output: Annotated[
        str | None,
        typer.Option(
            "--output",
            "-o",
            help="Where to write the copy; defaults to NAME.calkit.EXT here.",
        ),
    ] = None,
    max_size: Annotated[
        str | None,
        typer.Option(
            "--max-size",
            help=(
                "Largest the kit may grow, e.g., 500KB or 20MB; data that "
                "doesn't fit is left out. Defaults to the file's size or "
                "1MB, whichever is bigger."
            ),
        ),
    ] = None,
    no_data: Annotated[
        bool,
        typer.Option(
            "--no-data",
            help="Leave out all data, so the kit holds only the recipe.",
        ),
    ] = False,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            "-f",
            help=(
                "Create it even if the pipeline is out of date or there are "
                "uncommitted changes, which leave it unrecorded."
            ),
        ),
    ] = False,
    no_record: Annotated[
        bool,
        typer.Option(
            "--no-record",
            help="Don't record it as a Git tag, or push that tag.",
        ),
    ] = False,
    to_clipboard: Annotated[
        bool,
        typer.Option(
            "--to-clipboard",
            "-c",
            help="Copy it to the clipboard, to paste into a chat or email.",
        ),
    ] = False,
) -> None:
    """Write a copy of a figure or document with a kit embedded.

    The kit holds what makes the file (stages, scripts, environments, and
    data that fits) so anyone with the copy can see what made it with
    'calkit describe', open it as a project with 'calkit open kit', or
    rerun it with 'calkit check kit'. Works with PNG, PDF, SVG, and HTML files.

    It's recorded as a Git tag at the commit it came from, which is pushed,
    so 'calkit list kits' shows what's been shared and the commit stays
    available.
    """
    import calkit.kits
    import calkit.pipeline

    def parse_size(txt: str) -> int:
        match = re.fullmatch(
            r"\s*([\d.]+)\s*([kmg]?)b?\s*", txt, flags=re.IGNORECASE
        )
        if match is None:
            raise_error(f"Invalid size: {txt}")
        factor = {"": 1, "k": 1e3, "m": 1e6, "g": 1e9}[match.group(2).lower()]
        return int(float(match.group(1)) * factor)

    ck_info = calkit.load_calkit_info()
    if not os.path.isfile(path):
        raise_error(f"{path} doesn't exist")
    stage = calkit.pipeline.get_stage_for_output(path, ck_info)
    if stage is None:
        raise_error(
            f"No pipeline stage makes {path}, so there's nothing to put in "
            "its kit"
        )
    typer.echo(f"Checking stage '{stage}' is up to date")
    status = calkit.pipeline.get_status(
        ck_info=ck_info,
        targets=[stage],
        check_environments=True,
        clean_notebooks=True,
        compile_to_dvc=True,
    )
    if status.errors:
        raise_error("Pipeline checks failed: " + "; ".join(status.errors))
    if status.failed_environment_checks and not force:
        raise_error(
            "Pipeline environment checks failed for: "
            + ", ".join(status.failed_environment_checks)
            + "; fix them or use --force"
        )
    if status.is_stale and not force:
        raise_error(
            "Out of date: "
            + ", ".join(status.stale_stage_names)
            + "; run pipeline or use --force"
        )
    if output is None:
        stem, ext = os.path.splitext(os.path.basename(path))
        output = f"{stem}.calkit{ext}"
    if os.path.abspath(output) == os.path.abspath(path):
        raise_error("Output would overwrite the original")
    try:
        kit, manifest = calkit.kits.write_copy(
            path,
            output,
            up_to_date=not status.is_stale,
            max_size=None if max_size is None else parse_size(max_size),
            include_data=not no_data,
            ck_info=ck_info,
            allow_uncommitted=force,
        )
    except ValueError as e:
        raise_error(str(e))
    included = [f for f in manifest.files if f.included]
    left_out = [f for f in manifest.files if not f.included]
    kit_size = os.path.getsize(output) - manifest.artifact.size
    typer.echo(
        f"Wrote {output} (calkit: {kit_size / 1e3:.0f} KB, "
        f"{calkit.kits.get_n_files_text(len(included))})"
    )
    if left_out:
        typer.echo(
            f"Left out {calkit.kits.get_n_files_text(len(left_out))} "
            f"({sum(f.size for f in left_out) / 1e6:.1f} MB); "
            "an unpacked copy can pull or remake them"
        )
    if manifest.source.uncommitted_paths:
        warn(
            "Uncommitted changes, so kit matches no commit and isn't "
            "recorded: " + ", ".join(manifest.source.uncommitted_paths)
        )
    elif not no_record and manifest.source.commit_sha:
        try:
            tag_name = calkit.kits.record(kit, manifest)
        except Exception as e:
            warn(f"Couldn't record calkit: {e}")
        else:
            if "origin" in manifest.source.git_remotes:
                try:
                    calkit.kits.push_record(tag_name)
                except Exception as e:
                    stderr = getattr(e, "stderr", "") or str(e)
                    warn(
                        f"Recorded as tag {tag_name}, but couldn't push it: "
                        + stderr.strip()
                    )
                else:
                    typer.echo(f"Recorded as tag {tag_name}")
            else:
                typer.echo(f"Recorded as tag {tag_name} (no remote)")
    if not manifest.source.git_remotes:
        warn("No Git remote, so history can't be fetched from the kit")
    if to_clipboard:
        try:
            calkit.kits.copy_to_clipboard(output)
        except Exception as e:
            raise_error(f"Couldn't copy to clipboard: {e}")
        typer.echo(f"Copied {output} to clipboard")
