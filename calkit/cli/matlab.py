"""The ``calkit matlab`` command, which runs MATLAB as the project needs it."""

from __future__ import annotations

import os
from typing import Annotated

import typer

import calkit
from calkit.cli.core import raise_error


def run_matlab(
    code: Annotated[
        list[str] | None,
        typer.Argument(
            help="MATLAB code, or a script to run, e.g., 'disp(1)' or "
            "'scripts/run_sim.m'. Opens MATLAB if not given."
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
    """Run MATLAB code or open MATLAB with the project's release, products,
    and path.

    Without a MATLAB environment, the release and products are those the
    project's 'matlab' requirements need.
    """
    from calkit.core import _normalize_requirement
    from calkit.environments import matlab as env_matlab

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
            root = calkit.matlab.check_install(
                release, products, interactive=interactive
            )
            found = {"root": root, "paths": []}
    except (ValueError, RuntimeError, OSError) as e:
        raise_error(str(e))
    if not code:
        env_matlab.open_desktop(found)
        return
    text = " ".join(code)
    if len(code) == 1 and text.endswith(".m") and os.path.isfile(text):
        text = "run('" + text.replace("'", "''") + "');"
    status = env_matlab.run(found, text, verbose=verbose)
    if status:
        raise typer.Exit(status)
