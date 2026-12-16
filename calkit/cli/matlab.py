"""The ``calkit matlab`` command, which MATLAB stages run in their
environment.
"""

from __future__ import annotations

import os
from typing import Annotated, Literal

import typer

import calkit
from calkit.cli.core import raise_error


def run_matlab(
    script_path: Annotated[
        str | None,
        typer.Argument(help="Script to run, e.g., 'scripts/run_sim.m'."),
    ] = None,
    command: Annotated[
        str | None,
        typer.Option(
            "--command", "-c", help="MATLAB code to run, e.g., 'disp(1)'."
        ),
    ] = None,
    env_name: Annotated[
        str,
        typer.Option(
            "--environment",
            "-e",
            help="MATLAB, MATLAB in Docker, or Octave environment.",
        ),
    ] = "",
    matlab_path: Annotated[
        list[str],
        typer.Option(
            "--matlab-path",
            "-p",
            help="Folder to put on the path with its subfolders, relative "
            "to here. Can be given more than once.",
        ),
    ] = [],
    env_add_path: Annotated[
        Literal["merge", "replace", "ignore"],
        typer.Option(
            "--env-add-path",
            help="How to combine --matlab-path with the environment's add_path.",
        ),
    ] = "merge",
    no_env_check: Annotated[
        bool,
        typer.Option(
            "--no-env-check",
            help="Don't check a MATLAB in Docker environment first; others "
            "are always checked, since that finds what runs.",
        ),
    ] = False,
    verbose: Annotated[
        bool, typer.Option("--verbose", "-v", help="Print verbose output.")
    ] = False,
) -> None:
    """Run a MATLAB stage's script or code in its environment.

    What 'matlab-script' and 'matlab-command' stages run, rather than
    something for people to use; see docs/dev/cli.md. To run MATLAB in an
    environment, use 'calkit xenv'.
    """
    import subprocess

    import dotenv

    from calkit.environments import matlab as env_matlab
    from calkit.environments import octave as env_octave

    if (script_path is None) == (command is None):
        raise_error("Give a script or a command")
    if not env_name:
        raise_error("Give an environment with --environment")
    if script_path is not None and not os.path.isfile(script_path):
        raise_error(f"{script_path} doesn't exist")
    for path in matlab_path:
        if not os.path.isdir(path):
            raise_error(f"Folder {path} in matlab_path doesn't exist")
    # From a stage's wdir, which DVC runs its command in, the environment is
    # the nearest calkit.yaml's, and is checked from there
    stage_dir = os.getcwd()
    project_dir = stage_dir
    while not os.path.isfile(os.path.join(project_dir, "calkit.yaml")):
        parent_dir = os.path.dirname(project_dir)
        if parent_dir == project_dir:
            project_dir = stage_dir
            break
        project_dir = parent_dir
    rel_wdir = os.path.relpath(stage_dir, project_dir)
    if script_path is not None:
        command = "run('" + script_path.replace("'", "''") + "');"
    assert command is not None
    os.chdir(project_dir)
    try:
        dotenv.load_dotenv(dotenv_path=".env", verbose=verbose)
        ck_info = calkit.load_calkit_info()
        calkit.set_env_vars(ck_info=ck_info)
        envs = ck_info.get("environments") or {}
        env = envs.get(env_name)
        if env is None:
            raise_error(f"No environment named '{env_name}'")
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
            env_name = picked
            env = calkit.environments.get_env(picked, envs) or {}
        stage_dirs = env_matlab.expand_paths(
            [
                {"path": os.path.join(rel_wdir, p), "recursive": True}
                for p in matlab_path
            ],
            project_dir,
        )
        interactive = calkit.core.is_tty() and not os.getenv("DVC_STAGE")
        kind = env.get("kind")
        if kind in ("matlab", "octave"):
            env_module = env_matlab if kind == "matlab" else env_octave
            try:
                found = env_module.check(
                    env_name, env, verbose=verbose, interactive=interactive
                )
            except (ValueError, RuntimeError, OSError) as e:
                raise_error(f"Environment '{env_name}': {e}")
            found["matlab_path"] = env_matlab.combine_path_dirs(
                found["matlab_path"], stage_dirs, env_add_path
            )
            status = env_module.run(
                found, command, wdir=stage_dir, verbose=verbose
            )
        elif kind == "matlab-docker":
            from calkit.cli.check import check_matlab_docker_env
            from calkit.environments import get_env_lock_fpath

            if not no_env_check:
                check_matlab_docker_env(
                    env_name=env_name,
                    output_fpath=str(
                        get_env_lock_fpath(
                            env=env, env_name=env_name, as_posix=False
                        )
                    ),
                )
            # The project's mounted in the container, so its folders are
            # given relative to it
            try:
                docker_cmd = calkit.matlab.get_docker_run_cmd(
                    calkit.matlab.get_docker_image_name(ck_info, env_name),
                    ["-noFigureWindows", "-batch", command],
                    wdir=rel_wdir,
                    matlab_path=[
                        os.path.relpath(d, project_dir) for d in stage_dirs
                    ],
                )
            except ValueError as e:
                raise_error(str(e))
            if verbose:
                typer.echo(f"Running command: {docker_cmd}")
            status = subprocess.call(docker_cmd)
        else:
            raise_error(
                f"Environment '{env_name}' is of kind '{kind}', not "
                "'matlab', 'matlab-docker', or 'octave'"
            )
    finally:
        os.chdir(stage_dir)
    if status:
        raise typer.Exit(status)
