"""Tests for ``calkit.cli.matlab``."""

import os
import subprocess
import sys

import pytest
from typer.testing import CliRunner

import calkit
from calkit.cli.main.core import app as calkit_app
from calkit.environments import octave as env_octave


@pytest.mark.skipif(
    sys.platform == "win32", reason="Fakes MATLAB with a shell script"
)
def test_run_matlab(tmp_dir, monkeypatch):
    # A fake MATLAB that says how it was run
    roots = {}
    for release in ["R2019a", "R2019b"]:
        root = os.path.join(os.getcwd(), "MATLAB", release)
        os.makedirs(os.path.join(root, "bin"))
        os.makedirs(os.path.join(root, "appdata", "products"))
        with open(os.path.join(root, "VersionInfo.xml"), "w") as f:
            f.write(f"<x><release>{release}</release></x>\n")
        exe_path = os.path.join(root, "bin", "matlab")
        with open(exe_path, "w") as f:
            f.write(f'#!/bin/sh\necho "{release} $MATLABPATH $*"\n')
        os.chmod(exe_path, 0o755)
        roots[release] = root
    monkeypatch.setattr(calkit.matlab, "find_installs", lambda: dict(roots))
    monkeypatch.delenv("MATLABPATH", raising=False)
    os.makedirs("proj/src")
    os.makedirs("proj/sub/tests/deeper")
    os.chdir("proj")
    subprocess.check_call(["calkit", "init"])
    project_dir = os.getcwd()
    ck_info = calkit.load_calkit_info()
    ck_info["environments"] = {
        "ml": {"kind": "matlab", "release": "R2019b", "matlab_path": ["src"]},
        "py": {"kind": "uv", "path": "pyproject.toml"},
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    # Run as a stage with a wdir is, from there, recording the command and
    # path
    os.chdir("sub")
    open("sim.m", "w").close()
    calls: list[list[str]] = []
    monkeypatch.setattr(
        subprocess,
        "call",
        lambda cmd, **kwargs: (
            calls.append(cmd)
            or calls.append(
                (kwargs.get("env") or {})
                .get("MATLABPATH", "")
                .split(os.pathsep)
            )
            or 0
        ),
    )

    def run(*args: str) -> str:
        result = CliRunner().invoke(
            calkit_app, ["matlab", *args], catch_exceptions=False
        )
        assert result.exit_code == 0, result.output
        return result.output

    run("-e", "ml", "--no-check", "-p", "tests", "sim.m")
    here = os.getcwd()
    assert calls[0] == [
        os.path.join(roots["R2019b"], "bin", "matlab"),
        "-sd",
        here,
        "-noFigureWindows",
        "-batch",
        "run('sim.m');",
    ]
    # The stage's folders, relative to its wdir, then the environment's
    tests_dir = os.path.join(here, "tests")
    src_dir = os.path.join(project_dir, "src")
    assert calls[1] == [
        tests_dir,
        os.path.join(tests_dir, "deeper"),
        src_dir,
    ]
    assert os.getcwd() == here
    # Code, and the stage's folders instead of the environment's
    calls.clear()
    run(
        "-e",
        "ml",
        "-c",
        "disp(1)",
        "-p",
        "tests",
        "--env-matlab-path",
        "ignore",
    )
    assert calls[0][-1] == "disp(1)"
    assert calls[1] == [tests_dir, os.path.join(tests_dir, "deeper")]
    # Octave runs the same code
    ck_info["environments"]["oct"] = {"kind": "octave"}
    with open(os.path.join(project_dir, "calkit.yaml"), "w") as f:
        calkit.ryaml.dump(ck_info, f)
    ran = []
    monkeypatch.setattr(
        env_octave,
        "check",
        lambda *args, **kwargs: {
            "exe": "octave",
            "prelude": "",
            "matlab_path": [src_dir],
        },
    )
    monkeypatch.setattr(
        env_octave,
        "run",
        lambda found, code, wdir=None, verbose=False: (
            ran.append((found["matlab_path"], code, wdir)) or 0
        ),
    )
    run("-e", "oct", "-p", "tests", "sim.m")
    assert ran == [
        (
            [tests_dir, os.path.join(tests_dir, "deeper"), src_dir],
            "run('sim.m');",
            here,
        )
    ]
    # So does MATLAB in Docker, with the project mounted
    ck_info["environments"]["dock"] = {
        "kind": "matlab-docker",
        "version": "R2024b",
    }
    with open(os.path.join(project_dir, "calkit.yaml"), "w") as f:
        calkit.ryaml.dump(ck_info, f)
    monkeypatch.setenv("MATLAB_LICENSE_SERVER", "27000@license")
    calls.clear()
    run("-e", "dock", "--no-check", "-p", "tests", "sim.m")
    docker_cmd = calls[0]
    assert docker_cmd[:2] == ["docker", "run"]
    assert f"{project_dir}:/work" in docker_cmd
    assert "MATLABPATH=/work/sub/tests:/work/sub/tests/deeper" in docker_cmd
    assert docker_cmd[-6:] == [
        calkit.matlab.get_docker_image_name(ck_info, "dock"),
        "-sd",
        "/work/sub",
        "-noFigureWindows",
        "-batch",
        "run('sim.m');",
    ]
    # What's wrong is said
    for args, message in [
        (["sim.m", "-e", "ml", "-c", "disp(1)"], "Give a script or a command"),
        (["-e", "ml"], "Give a script or a command"),
        (["sim.m"], "Give an environment with --environment"),
        (["sim.m", "-e", "ml", "-p", "nope"], "Folder nope in matlab_path"),
        (["nope.m", "-e", "ml"], "nope.m doesn't exist"),
        (["sim.m", "-e", "nope"], "No environment named 'nope'"),
        (["sim.m", "-e", "py"], "is of kind 'uv', not 'matlab'"),
    ]:
        result = CliRunner().invoke(calkit_app, ["matlab", *args])
        assert result.exit_code != 0
        assert message in result.output
    # A failure is passed on
    monkeypatch.setattr(subprocess, "call", lambda cmd, **kwargs: 3)
    result = CliRunner().invoke(calkit_app, ["matlab", "-e", "ml", "sim.m"])
    assert result.exit_code == 3
    # Not something for people to use
    result = CliRunner().invoke(calkit_app, ["--help"])
    assert "matlab" not in result.output.lower()
