"""Tests for ``calkit.cli.matlab``."""

import os
import subprocess
import sys

import pytest
from typer.testing import CliRunner

import calkit
from calkit.cli.main.core import app as calkit_app
from calkit.environments import matlab as env_matlab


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
    os.makedirs("proj/src")
    os.chdir("proj")
    subprocess.check_call(["calkit", "init"])
    here = os.getcwd()

    def run(*args: str) -> str:
        result = CliRunner().invoke(
            calkit_app, ["matlab", *args], catch_exceptions=False
        )
        assert result.exit_code == 0, result.output
        return result.output

    # Without an environment, the one on the PATH, if the project's
    # requirement allows it
    monkeypatch.setenv(
        "PATH",
        os.path.join(roots["R2019a"], "bin") + os.pathsep + os.environ["PATH"],
    )
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {"requirements": [{"kind": "matlab", "release": "R2019a"}]}, f
        )
    # Run as MATLAB code, recording the command and path
    calls: list[list[str]] = []
    monkeypatch.setattr(
        env_matlab.subprocess,
        "call",
        lambda cmd, **kwargs: (
            calls.append(cmd)
            or calls.append([kwargs["env"]["MATLABPATH"]])
            or 0
        ),
    )
    run("-c", "disp(1)")
    assert calls[0] == [
        os.path.join(roots["R2019a"], "bin", "matlab"),
        "-sd",
        here,
        "-noFigureWindows",
        "-batch",
        "disp(1)",
    ]
    # A script is run as one
    open("sim.m", "w").close()
    calls.clear()
    run("sim.m")
    assert calls[0][-1] == "run('sim.m');"
    # With an environment, its release and paths
    ck_info = calkit.load_calkit_info()
    ck_info["environments"] = {
        "ml": {"kind": "matlab", "release": "R2019b", "paths": ["src"]}
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    calls.clear()
    run("-c", "disp(2)")
    assert calls[0][0] == os.path.join(roots["R2019b"], "bin", "matlab")
    assert calls[1][0].split(os.pathsep)[0] == os.path.join(here, "src")
    # Without code, MATLAB is opened
    opened = []
    monkeypatch.setattr(
        env_matlab, "open_desktop", lambda found: opened.append(found)
    )
    run()
    assert opened[0]["root"] == roots["R2019b"]
    # One of several is selected
    ck_info["environments"]["other"] = {"kind": "matlab"}
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    result = CliRunner().invoke(calkit_app, ["matlab", "-c", "disp(3)"])
    assert result.exit_code != 0
    assert "Select an environment with --env: ml, other" in result.output
    calls.clear()
    run("-e", "ml", "-c", "disp(3)")
    assert calls[0][-1] == "disp(3)"
    # One that isn't there is said
    result = CliRunner().invoke(calkit_app, ["matlab", "-e", "nope"])
    assert "No MATLAB environment named 'nope'" in result.output
    # A script and a command can't both be given, and a script must exist
    for args, message in [
        (["sim.m", "-c", "disp(1)"], "not both"),
        (["nope.m"], "nope.m doesn't exist"),
    ]:
        result = CliRunner().invoke(calkit_app, ["matlab", *args])
        assert result.exit_code != 0
        assert message in result.output
