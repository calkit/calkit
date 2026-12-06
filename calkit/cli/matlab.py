"""The ``calkit matlab`` command, which runs MATLAB as the project needs it."""

from __future__ import annotations

import os
from typing import Annotated

import typer

import calkit
from calkit.cli.core import raise_error


def run_matlab(
    script_path: Annotated[
        str | None,
        typer.Argument(
            help="Script to run, e.g., 'scripts/run_sim.m'. Opens MATLAB if "
            "neither it nor a command is given."
        ),
    ] = None,
    command: Annotated[
        str | None,
        typer.Option(
            "--command", "-c", help="MATLAB code to run, e.g., 'disp(1)'."
        ),
    ] = None,
    env_name: Annotated[
        str | None,
        typer.Option(
            "--env",
            "-e",
            help="MATLAB environment; defaults to the project's only one.",
        ),
    ] = None,
    verbose: Annotated[
        bool, typer.Option("--verbose", "-v", help="Print verbose output.")
    ] = False,
) -> None:
    """Run a MATLAB script or command, or open MATLAB, with the project's
    release, products, and path.

    Without a MATLAB environment, it's the one on the PATH, as for stages,
    checked against the project's 'matlab' requirements.
    """
    from calkit.core import _normalize_requirement
    from calkit.environments import matlab as env_matlab

    if script_path is not None and command is not None:
        raise_error("Give a script or a command, not both")
    if script_path is not None and not os.path.isfile(script_path):
        raise_error(f"{script_path} doesn't exist")
    ck_info = calkit.load_calkit_info()
    envs = ck_info.get("environments") or {}
    matlab_envs = [n for n, e in envs.items() if e.get("kind") == "matlab"]
    if env_name is None and len(matlab_envs) > 1:
        raise_error(
            "Select an environment with --env: " + ", ".join(matlab_envs)
        )
    if env_name is None and matlab_envs:
        env_name = matlab_envs[0]
    interactive = calkit.core.is_tty()
    try:
        if env_name is not None:
            env = envs.get(env_name)
            if not env or env.get("kind") != "matlab":
                raise_error(f"No MATLAB environment named '{env_name}'")
            found = env_matlab.check(
                env_name, env, verbose=verbose, interactive=interactive
            )
        else:
            reqs = [
                req
                for req in map(
                    _normalize_requirement, calkit.get_requirements(ck_info)
                )
                if req["kind"] == "matlab"
            ]
            release = next(
                (r["release"] for r in reqs if r.get("release")), None
            )
            products = sorted(
                {p for r in reqs for p in r.get("products") or []}
            )
            root = calkit.matlab.check_path_install(
                release, products, interactive=interactive
            )
            found = {"root": root, "paths": []}
    except (ValueError, RuntimeError, OSError) as e:
        raise_error(str(e))
    if script_path is not None:
        command = "run('" + script_path.replace("'", "''") + "');"
    if command is None:
        env_matlab.open_desktop(found)
        return
    status = env_matlab.run(found, command, verbose=verbose)
    if status:
        raise typer.Exit(status)
