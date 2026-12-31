from __future__ import annotations

from typing import TYPE_CHECKING

from .core import *  # noqa: F403

if TYPE_CHECKING:
    import typer


def run() -> None:
    import os
    import sys

    # Intercept ``--use-version`` before Typer/Click parses argv: Click
    # processes eager options like ``--help`` and ``--version`` (and the
    # group's ``no_args_is_help``) ahead of the callback body, so an
    # invocation like ``calkit --use-version 0.1.1 -- --help`` would
    # otherwise print the *current* CLI's help instead of re-execing
    # under the requested version.
    _maybe_exec_with_version()
    if sys.platform == "win32":
        import io

        from calkit.core import is_mintty

        # pythonw, e.g., the hub link started at login, has no streams, so
        # they go nowhere until something takes their fds, e.g., a log
        for fd, name in ((1, "stdout"), (2, "stderr")):
            if getattr(sys, name) is None:
                devnull = os.open(os.devnull, os.O_WRONLY | os.O_BINARY)
                os.dup2(devnull, fd)
                os.close(devnull)
                stream = open(
                    fd, "w", encoding="utf-8", buffering=1, closefd=False
                )
                setattr(sys, name, stream)
        # mintty shows UTF-8, so emoji needn't be replaced, and output is
        # line buffered as it would be to a terminal
        for stream in (sys.stdout, sys.stderr):
            if isinstance(stream, io.TextIOWrapper) and is_mintty(stream):
                stream.reconfigure(encoding="utf-8", line_buffering=True)
    from .main import app

    try:
        # Completion lists commands, so needs them all
        if any(
            k.startswith("_") and k.endswith("_COMPLETE") for k in os.environ
        ):
            app()
        else:
            _run_recorded(app, sys.argv[1:])
    except ImportError as e:
        # GitPython can't be imported without Git, which a new machine,
        # e.g., on Windows, may not have
        if "git executable" not in str(e):
            raise
        import subprocess

        from calkit import install
        from calkit.core import get_calkit_cmd, is_tty

        # Where Git runs, installing it won't help, e.g., since
        # GIT_PYTHON_GIT_EXECUTABLE points elsewhere
        if install.can_run_git():
            raise
        print("Git not found", file=sys.stderr)
        unsupported = install.get_unsupported_message("git")
        if unsupported:
            print(unsupported, file=sys.stderr)
            sys.exit(1)
        if not install.prompt_and_install("git", interactive=is_tty()):
            sys.exit(1)
        # Where it's installed but still doesn't run, running again would
        # just offer it again
        if not install.can_run_git():
            print(
                "Git installed but doesn't run; restart your shell and "
                "run again",
                file=sys.stderr,
            )
            sys.exit(1)
        # The command stopped partway, so run it again from the start
        sys.exit(subprocess.call([*get_calkit_cmd(), *sys.argv[1:]]))


def _run_recorded(app: typer.Typer, args: list[str]) -> None:
    """Run the command ``args`` invoke, noting it for those who share usage."""
    import os
    import time

    from calkit import usage
    from calkit.core import get_user_home

    found: list[str] = []
    narrowed = _only_invoked(app, args, found=found)
    # A pipeline's stages call Calkit themselves, which nobody asked for, and
    # showing help isn't using the command
    own_args = args[: args.index("--")] if "--" in args else args
    counted = (
        bool(found)
        and not os.environ.get("CALKIT_PIPELINE_RUNNING")
        and "--help" not in own_args
        and "-h" not in own_args
    )
    source = usage.get_source()
    user_home = get_user_home()
    started = time.monotonic()
    outcome: usage.Outcome = "ok"
    try:
        narrowed()
    except BaseException as e:
        code = e.code if isinstance(e, SystemExit) else 1
        if isinstance(e, KeyboardInterrupt) or code == 130:
            outcome = "interrupted"
        elif code not in (None, 0):
            outcome = "error"
        raise
    finally:
        # Not if the project's .env moved where Calkit keeps its own files,
        # which would have a config of the project's making stand in for
        # the user's
        if counted and get_user_home() == user_home:
            usage.record(
                " ".join(found),
                outcome=outcome,
                seconds=time.monotonic() - started,
                source=source,
            )


def _only_invoked(
    app: typer.Typer,
    args: list[str],
    top: bool = True,
    found: list[str] | None = None,
) -> typer.Typer:
    """Narrow ``app`` to the command or group ``args`` invoke.

    Typer builds every command's options before running one, which for all
    of Calkit's takes a few tenths of a second, so this leaves out the ones
    that won't run. Anything else, e.g., ``--help`` or a misspelled command,
    keeps them all, so help and suggestions list everything.
    decisions/calkit.yaml has a question on how much that saves.

    The names of the group and command found are added to ``found``, as
    Calkit has them, whichever alias was used.
    """
    import copy
    import re

    from typer.main import get_command_name, solve_typer_info_defaults

    from .main.core import find_command_index

    # Find the command name, skipping the top level's options
    i = find_command_index(args) if top else 0
    if i >= len(args) or args[i].startswith("-"):
        return app
    name, rest = args[i], args[i + 1 :]

    def names(spec: str | None) -> list[str]:
        return re.split(r" ?[,|] ?", spec) if spec else []

    narrowed = copy.copy(app)
    for cmd in app.registered_commands:
        default = cmd.callback and get_command_name(cmd.callback.__name__)
        if name in names(cmd.name or default):
            if found is not None:
                found.append(names(cmd.name or default)[0])
            narrowed.registered_commands = [cmd]
            narrowed.registered_groups = []
            return narrowed
    for group in app.registered_groups:
        sub_app = group.typer_instance
        group_names = names(solve_typer_info_defaults(group).name)
        if sub_app and name in group_names:
            if found is not None:
                found.append(group_names[0])
            group = copy.copy(group)
            sub_narrowed = _only_invoked(sub_app, rest, top=False, found=found)
            # One with a default command needs it, whatever its args look
            # like, e.g., 'calkit mv stage a' for a file named 'stage'
            cls = solve_typer_info_defaults(group).cls
            if not getattr(cls, "default_command", None):
                group.typer_instance = sub_narrowed
            narrowed.registered_commands = []
            narrowed.registered_groups = [group]
            return narrowed
    return app


def _maybe_exec_with_version() -> None:
    import sys

    # Only scan the group's option region -- the tokens before the first
    # subcommand (or the ``--`` end-of-options marker). A ``--use-version``
    # buried in a forwarded arg (e.g. ``calkit xenv -- some-tool
    # --use-version 1.0``) must not trigger a re-exec.
    argv = sys.argv[1:]
    version_spec: str | None = None
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--":
            break
        if not a.startswith("-"):
            # First non-option token is the subcommand name; stop here.
            break
        if a == "--use-version" and i + 1 < len(argv):
            version_spec = argv[i + 1]
            break
        if a.startswith("--use-version="):
            version_spec = a.split("=", 1)[1]
            break
        # Skip past an option's value when it takes one (heuristic: a
        # following token that doesn't itself look like a flag). Worst
        # case we treat a flag-with-no-value as one with one, which only
        # affects where the loop terminates -- the outer ``break``s above
        # still fire first if --use-version is present.
        if i + 1 < len(argv) and not argv[i + 1].startswith("-"):
            i += 2
        else:
            i += 1
    if not version_spec:
        return
    from .main.core import _exec_with_version

    _exec_with_version(version_spec)
