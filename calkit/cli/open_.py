"""CLI for opening things."""

from __future__ import annotations

import os
import re
from typing import Annotated, Literal

import typer

import calkit
from calkit.cli import raise_error, warn

open_app = typer.Typer(no_args_is_help=True)

# Commands for the editors 'default_editor' can name
EDITOR_COMMANDS = {
    "vscode": "code",
    "cursor": "cursor",
    "vscodium": "codium",
    "positron": "positron",
    "antigravity": "antigravity",
    "windsurf": "windsurf",
    "jupyterlab": "jupyter lab",
}
# Commands of editors built on VS Code, which take its extensions, from its
# marketplace or Open VSX, both of which have Calkit's
VSCODE_COMMANDS = {
    "code",
    "code-insiders",
    "cursor",
    "codium",
    "positron",
    "antigravity",
    "windsurf",
}
CALKIT_EXTENSION_ID = "calkit.calkit-vscode"


def split_command(command: str, windows: bool | None = None) -> list[str]:
    """Split a command into its arguments the way the platform's shell
    would, so a Windows path keeps its backslashes.
    """
    import shlex

    if windows is None:
        windows = os.name == "nt"
    if not windows:
        return shlex.split(command)
    # Non-POSIX mode keeps backslashes, but also the quotes around a quoted
    # argument, e.g., a path with spaces
    return [
        arg[1:-1] if len(arg) > 1 and arg[0] == arg[-1] == '"' else arg
        for arg in shlex.split(command, posix=False)
    ]


@open_app.command(name="project")
def open_project(
    project: Annotated[
        str,
        typer.Argument(
            help=(
                "Project name, or owner and name, e.g., 'someone/my-proj', "
                "with its hub to clone from another, e.g., "
                "'calkit.example.edu/someone/my-proj'."
            )
        ),
    ],
    file_path: Annotated[
        str | None,
        typer.Option(
            "--path",
            "-p",
            help=(
                "File in the project to open too, e.g., a notebook; a "
                "folder opens the project alone."
            ),
        ),
    ] = None,
    yes: Annotated[
        bool,
        typer.Option(
            "--yes",
            "-y",
            help="Clone into ~/calkit without asking if it isn't here.",
        ),
    ] = False,
    with_editor: Annotated[
        str | None,
        typer.Option(
            "--with",
            "-w",
            help=(
                "Editor to open it with instead of the default, e.g., "
                "'jupyterlab', or a command that takes the folder."
            ),
        ),
    ] = None,
    checkout: Annotated[
        str | None,
        typer.Option(
            "--checkout",
            help=(
                "Checkout to open, e.g., one of its Git worktrees, rather "
                "than finding one."
            ),
        ),
    ] = None,
    hub: Annotated[
        str | None,
        typer.Option(
            "--hub",
            help=(
                "Hub to clone it from if it isn't here, e.g., "
                "https://calkit.example.edu, or localhost for a development "
                "hub. Defaults to calkit.io."
            ),
        ),
    ] = None,
) -> None:
    """Open a project on this machine in its editor, from anywhere.

    Looks for it among the Calkit projects in your home folder, e.g., in
    ~/calkit or ~/dev, or wherever Calkit created or cloned it, and offers
    to clone it into ~/calkit if it isn't there. The editor is the
    'default_editor' setting, VS Code unless set otherwise, e.g., with
    'calkit config set default_editor cursor', or the one given with
    '--with'. Editors built on VS Code, e.g., Cursor, VSCodium, Positron,
    or Antigravity, get Calkit's extension if they don't have it.
    """
    import shutil
    import subprocess

    from calkit.core import is_tty

    # A hub only matters for cloning, since checkouts are found by owner and
    # name
    named_hub, owner, name = ([""] * 2 + project.split("/"))[-3:]
    if not name or project.count("/") > 2 or (named_hub and not owner):
        raise_error("Give the project as NAME, OWNER/NAME, or HUB/OWNER/NAME")
    # Read now, since cloning moves into the new repo, and a '.env' file
    # there must not get to choose what runs
    editor = with_editor or calkit.config.read().default_editor
    home = os.path.expanduser("~")
    default_path = os.path.join(home, "calkit", name)
    if checkout is not None:
        paths = [os.path.realpath(checkout)]
        if not os.path.isfile(os.path.join(paths[0], "calkit.yaml")):
            raise_error(f"{checkout} isn't a Calkit project")
    else:
        found = calkit.get_project_checkouts(name, owner=owner, warn=warn)
        owners = sorted(set(found.values()))
        if len(owners) > 1:
            raise_error(
                f"More than one project named '{name}' is on this machine; "
                "give its owner, e.g., "
                + ", ".join(
                    f"'calkit open project {o}/{name}'" for o in owners
                )
            )
        paths = sorted(found)
        # Clone it if it isn't here
        if not paths:
            if not owner:
                raise_error(
                    f"No project named '{name}' is on this machine; give its "
                    f"owner to clone it, e.g., 'calkit open project OWNER/{name}'"
                )
            if os.path.exists(default_path):
                raise_error(f"{default_path} exists, but isn't {owner}/{name}")
            if not yes:
                if not is_tty():
                    raise_error(
                        f"{owner}/{name} isn't on this machine; rerun with --yes "
                        f"to clone it into {default_path}"
                    )
                if not typer.confirm(
                    f"{owner}/{name} isn't on this machine. Clone it into "
                    f"{default_path}?",
                    default=True,
                ):
                    raise typer.Exit(1)
            from calkit.cli.main.core import clone

            clone(url=project, location=default_path, hub=hub)
            paths = [default_path]
        # With more than one checkout, e.g., Git worktrees, prefer the one in
        # ~/calkit, then the main checkout, whose .git is a folder rather than a
        # file pointing to it
        if len(paths) > 1:
            preferred = [
                p for p in paths if p == os.path.realpath(default_path)
            ] or [p for p in paths if os.path.isdir(os.path.join(p, ".git"))]
            if len(preferred) != 1:
                raise_error(
                    f"{owner or found[paths[0]]}/{name} is in more than one "
                    "place; open one with 'code PATH': " + ", ".join(paths)
                )
            paths = preferred
    path = paths[0]
    extra_args = []
    if file_path is not None:
        full_path = os.path.realpath(os.path.join(path, file_path))
        if os.path.commonpath([full_path, path]) != path:
            raise_error(f"{file_path} isn't in the project")
        if os.path.isfile(full_path):
            extra_args = [full_path]
        # A folder, e.g., a stage's data, is in the project as opened
        elif not os.path.isdir(full_path):
            raise_error(f"{file_path} isn't in {path}")
    # Open it in the configured editor, which is either one we know the
    # command for or a command itself
    cmd = split_command(EDITOR_COMMANDS.get(editor, editor))
    exe = shutil.which(cmd[0]) if cmd else None
    if exe is None and editor == "vscode":
        exe = find_or_install_vscode()
    if exe is None:
        warn(
            f"The default editor's command ({' '.join(cmd)!r}) isn't on PATH, "
            "so opening the folder instead; set another with 'calkit config "
            "set default_editor'"
        )
        typer.launch(path)
        return
    # Calkit's extension is how the editor shows the project's pipeline
    command_name = os.path.splitext(os.path.basename(cmd[0]))[0].lower()
    if command_name in VSCODE_COMMANDS:
        try:
            listed = subprocess.run(
                [exe, "--list-extensions"],
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
                timeout=60,
            ).stdout
        except (OSError, subprocess.SubprocessError) as e:
            warn(f"Couldn't check for Calkit's extension in {editor}: {e}")
            listed = CALKIT_EXTENSION_ID
        if CALKIT_EXTENSION_ID not in listed.lower().split():
            calkit.echo(f"Installing Calkit's extension in {editor}")
            subprocess.call([exe, "--install-extension", CALKIT_EXTENSION_ID])
    calkit.echo(f"Opening {path} with {editor}")
    # JupyterLab opens a file in the folder it's started from, where an
    # editor like VS Code takes the folder, then the file
    if editor == "jupyterlab" and extra_args:
        subprocess.call([exe, *cmd[1:], *extra_args], cwd=path)
    else:
        subprocess.call([exe, *cmd[1:], path, *extra_args])


def find_or_install_vscode() -> str | None:
    """Find VS Code's command, even where it isn't on PATH, or offer to
    install it, optionally with Calkit's recommended extensions and
    settings.
    """
    from calkit import install
    from calkit.core import is_tty

    code = install.find("code")
    if code is not None:
        return code
    entry = install.get_installer("code")
    download_url = install.DOWNLOAD_PAGES["code"]
    if not is_tty():
        hint = install.get_unsupported_message("code") or (
            "install it with 'calkit install code'"
        )
        warn(f"VS Code isn't installed; {hint}")
        return None
    if entry is None:
        if typer.confirm(
            "VS Code isn't installed. Open its download page?", default=True
        ):
            typer.launch(download_url)
        return None
    calkit.echo("VS Code isn't installed. Calkit can install it with:")
    calkit.echo(f"  {entry['script']}")
    choice = typer.prompt(
        "1. Install VS Code\n"
        "2. Install VS Code, with Calkit's recommended extensions and "
        "settings\n"
        "3. Open VS Code's download page instead\n"
        "4. Don't install it; open the folder\n"
        "Choose",
        default="1",
        type=Literal["1", "2", "3", "4"],
    )
    if choice == "3":
        typer.launch(download_url)
        calkit.echo("Once it's installed, run this again to open the project")
        return None
    if choice == "4":
        return None
    if not install.install("code"):
        warn("Couldn't install VS Code")
        return None
    code = install.find("code")
    if code is not None and choice == "2":
        install.add_vscode_recs(code)
    return code


@open_app.command(name="kit")
def open_kit(
    path: Annotated[str, typer.Argument(help="Path of a file with a calkit.")],
    dest_dir: Annotated[
        str | None,
        typer.Argument(
            help=(
                "Directory to unpack it into, or where it was unpacked "
                "before; needed unless opening with --clone or --hub."
            )
        ),
    ] = None,
    hub: Annotated[
        bool,
        typer.Option(
            "--hub",
            help="Open its project on the hub, at the commit it came from.",
        ),
    ] = False,
    clone: Annotated[
        bool,
        typer.Option(
            "--clone",
            help=(
                "Open the project it came from, with its history, instead: "
                "the copy on this machine, or one cloned into ~/calkit, "
                "saying what's changed there since."
            ),
        ),
    ] = False,
    yes: Annotated[
        bool,
        typer.Option(
            "--yes",
            "-y",
            help="With --clone, clone it without asking if it isn't here.",
        ),
    ] = False,
    unpack_only: Annotated[
        bool,
        typer.Option(
            "--unpack-only",
            help="Unpack it without opening an editor, e.g., for scripts.",
        ),
    ] = False,
    with_editor: Annotated[
        str | None,
        typer.Option(
            "--with",
            "-w",
            help="Editor to open it with instead of the default.",
        ),
    ] = None,
) -> None:
    """Open the project in a file's calkit.

    Unpacks the kit into a project in the folder given, unless that's been
    done already, and opens it in the default editor. A kit has no Git
    history, so with '--clone', opens the project it came from instead,
    finding it on this machine or cloning it from its hub or Git remote, and
    says what's changed there since, e.g., whether the file has been remade.
    With '--hub', opens that project on the hub at the commit the kit came
    from.
    """
    import subprocess
    from urllib.parse import urlparse

    import calkit.kits
    from calkit.cli.describe import echo_source_changes
    from calkit.core import is_tty

    def echo_changes(checkout: str) -> None:
        changes = calkit.kits.get_source_changes(kit, checkout)
        # The commit may only be on its remote, kept there by its record tag
        if changes is not None and not changes.commit_found:
            subprocess.run(
                ["git", "fetch", "--tags", "--quiet"],
                cwd=checkout,
                check=False,
            )
            changes = calkit.kits.get_source_changes(kit, checkout)
        if changes is None:
            warn(f"{checkout} doesn't have the commit kit came from")
        else:
            echo_source_changes(changes, kit.manifest.artifact.path)

    try:
        kit = calkit.kits.get_embedded_kit(path)
    except ValueError as e:
        raise_error(str(e))
    if hub + clone + unpack_only > 1:
        raise_error("Use only one of --hub, --clone, and --unpack-only")
    if clone:
        owner, name = calkit.kits.get_source_owner_and_name(kit.manifest)
        if not re.fullmatch(r"[\w.-]+", name) or (
            owner and not re.fullmatch(r"[\w.-]+", owner)
        ):
            raise_error("Kit names no project to find")
        found = calkit.get_project_checkouts(name, owner=owner, warn=warn)
        if not found:
            if not owner:
                raise_error(f"{name} isn't on this machine")
            default_path = os.path.join(
                os.path.expanduser("~"), "calkit", name
            )
            if kit.manifest.source.hub_url:
                parsed = urlparse(kit.manifest.source.hub_url)
                hub_url = (
                    f"{parsed.scheme}://{parsed.netloc}"
                    if parsed.scheme in ("http", "https") and parsed.netloc
                    else None
                )
                open_project(
                    project=f"{owner}/{name}",
                    file_path=None,
                    checkout=None,
                    with_editor=with_editor,
                    yes=yes,
                    hub=hub_url,
                )
                echo_changes(default_path)
                return
            # Not on a hub, so cloned from its Git remote, if it's one with
            # a host rather than a path on the machine that made the kit
            remotes = kit.manifest.source.git_remotes
            git_url = next(
                (
                    url
                    for url in [remotes.get("origin"), *remotes.values()]
                    if url
                    and re.fullmatch(
                        r"(https://|git@)[\w.-]+[/:][\w./~-]+", url
                    )
                ),
                None,
            )
            if git_url is None:
                raise_error("Kit names no Git remote to clone")
            if os.path.exists(default_path):
                raise_error(f"{default_path} exists, but isn't {owner}/{name}")
            if not yes:
                if not is_tty():
                    raise_error(
                        f"Rerun with --yes to clone {git_url} into "
                        f"{default_path}"
                    )
                if not typer.confirm(
                    f"Clone {git_url} into {default_path}?", default=True
                ):
                    raise typer.Exit(1)
            from calkit.cli.main.core import clone as clone_project

            clone_project(url=git_url, location=default_path)
            found = {os.path.realpath(default_path): owner}
        # Prefer the one in ~/calkit, then a main checkout over a worktree
        default_path = os.path.realpath(
            os.path.join(os.path.expanduser("~"), "calkit", name)
        )
        checkout = sorted(
            found,
            key=lambda p: (
                p != default_path,
                not os.path.isdir(os.path.join(p, ".git")),
                p,
            ),
        )[0]
        echo_changes(checkout)
        artifact_path = kit.manifest.artifact.path
        open_project(
            project=name,
            file_path=artifact_path
            if os.path.isfile(os.path.join(checkout, artifact_path))
            else None,
            checkout=checkout,
            with_editor=with_editor,
            yes=False,
            hub=None,
        )
        return
    if hub:
        url = calkit.kits.get_hub_file_url(kit.manifest)
        if url is None:
            raise_error("Kit names no hub project")
        typer.echo(f"Opening {url}")
        typer.launch(url)
        return
    if dest_dir is None:
        raise_error(
            "Give a folder to unpack it into, e.g., "
            f"'calkit open kit {path} {calkit.kits.get_project_dir_name(path, kit)}'"
        )
    if not calkit.kits.unpacked_in(kit, dest_dir):
        try:
            calkit.kits.unpack(path, dest_dir)
        except ValueError as e:
            raise_error(str(e))
        typer.echo(f"Unpacked into {dest_dir}")
        if not kit.artifact_unchanged:
            warn(
                f"{kit.manifest.artifact.path} was modified since kit was "
                "created"
            )
        left_out = [f for f in kit.manifest.files if not f.included]
        if left_out:
            n_files_text = calkit.kits.get_n_files_text(len(left_out))
            typer.echo(
                f"Left out of calkit: {n_files_text}; 'calkit pull --no-git' "
                "fetches them if you have access, 'calkit run' remakes outputs"
            )
    if unpack_only:
        return
    open_project(
        project=os.path.basename(os.path.abspath(dest_dir)),
        file_path=kit.manifest.artifact.path,
        checkout=dest_dir,
        with_editor=with_editor,
        yes=False,
        hub=None,
    )
