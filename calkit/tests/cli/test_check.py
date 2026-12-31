"""Tests for ``calkit.cli.check``."""

import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import Mock, patch

import git
import pytest
import typer

import calkit
import calkit.conda
import calkit.environments
import calkit.fonts
from calkit.export import GIMP, INKSCAPE


def engine_records_build_digests() -> bool:
    # The containerd image store writes a manifest when an image is built,
    # so the image carries the digest it will have in a registry before it
    # is pushed anywhere. The classic store writes none: a manifest names
    # the compressed layers, and nothing compresses them until a push, so a
    # digest only exists once the image has been sent somewhere.
    try:
        out = subprocess.check_output(
            ["docker", "info", "--format", "{{json .DriverStatus}}"],
            text=True,
            stderr=subprocess.DEVNULL,
        )
    except (subprocess.CalledProcessError, FileNotFoundError):
        return False
    return "io.containerd.snapshotter" in out


def test_check_venv(tmp_dir):
    with open("reqs.txt", "w") as f:
        f.write("requests")
    subprocess.check_call(
        ["calkit", "check", "venv", "reqs.txt", "-o", "lock.txt"]
    )
    # Now check that we can install from the lock file
    shutil.rmtree(".venv")
    subprocess.check_call(
        ["calkit", "check", "venv", "reqs.txt", "-o", "lock.txt"]
    )
    with open("lock.txt") as f:
        lock_txt = f.read()
    # Now check that if we add a requirement, the env is rebuilt
    assert "polars" not in lock_txt
    with open("reqs.txt", "w") as f:
        f.write("requests\npolars")
    subprocess.check_call(
        ["calkit", "check", "venv", "reqs.txt", "-o", "lock.txt"]
    )
    with open("lock.txt") as f:
        lock_txt = f.read()
    assert "polars" in lock_txt
    # Now confirm that if we check the env again, nothing happens
    subprocess.check_call(
        ["calkit", "check", "venv", "reqs.txt", "-o", "lock.txt"]
    )
    with open("lock.txt") as f:
        lock_txt_2 = f.read()
    assert lock_txt == lock_txt_2
    # Now check that if we pin a version in reqs.txt, we rebuild
    with open("reqs.txt", "w") as f:
        f.write("requests\npolars==1.0.0")
    subprocess.check_call(
        ["calkit", "check", "venv", "reqs.txt", "-o", "lock.txt"]
    )
    with open("lock.txt") as f:
        lock_txt_3 = f.read()
    assert "polars==1.0.0" in lock_txt_3
    # Removing one removes it from the lock, rather than the old lock or env
    # bringing it back
    with open("reqs.txt", "w") as f:
        f.write("requests")
    subprocess.check_call(
        ["calkit", "check", "venv", "reqs.txt", "-o", "lock.txt"]
    )
    with open("lock.txt") as f:
        assert "polars" not in f.read()
    # Test that if we specify a different Python or otherwise fail with an
    # existing prefix, we can still build the environment since it will be
    # deleted and recreated
    subprocess.check_call(
        [
            "calkit",
            "check",
            "venv",
            "reqs.txt",
            "-o",
            "lock.txt",
            "--python",
            "3.11",
        ]
    )
    # A lock resolved from the current spec is read, not rewritten
    with open("lock.txt") as f:
        lock_txt_4 = f.read()
    assert calkit.environments.read_env_spec_hash(
        "lock.txt"
    ) == calkit.environments.env_spec_hash("reqs.txt", python="3.11")
    with open("lock.txt", "a") as f:
        f.write("# kept\n")
    check_311 = [
        "calkit",
        "check",
        "venv",
        "reqs.txt",
        "-o",
        "lock.txt",
        "--python",
        "3.11",
    ]
    subprocess.check_call(check_311)
    with open("lock.txt") as f:
        assert f.read() == lock_txt_4 + "# kept\n"
    # One that can't be installed fails rather than diverging from the env
    with open("lock.txt", "w") as f:
        f.write("polars==0.0.0\n")
    result = subprocess.run(check_311, capture_output=True, text=True)
    assert result.returncode != 0
    assert "out of sync with its lock" in result.stderr + result.stdout
    assert not [f for f in os.listdir() if f.startswith(("osx-", "linux-"))]
    # A new lock gets the line ending Git checks it out with, whichever one
    # the installer froze it with
    subprocess.check_call(["git", "init", "-q"])
    subprocess.check_call(["git", "config", "core.autocrlf", "false"])
    for eol, reqs in [("crlf", "requests\nsix\n"), ("lf", "requests\n")]:
        with open(".gitattributes", "w") as f:
            f.write(f"lock.txt text eol={eol}\n")
        with open("reqs.txt", "w") as f:
            f.write(reqs)
        subprocess.check_call(check_311)
        with open("lock.txt", "rb") as f:
            raw = f.read()
        assert b"requests==" in raw
        n_crlf = raw.count(b"\n") if eol == "crlf" else 0
        assert raw.count(b"\r\n") == n_crlf, eol


def test_check_venv_moved(tmp_dir):
    with open("reqs.txt", "w") as f:
        f.write("requests")
    subprocess.check_call(
        ["calkit", "check", "venv", "reqs.txt", "-o", "lock.txt"]
    )
    # Simulate the project having been renamed, which leaves the old absolute
    # path baked into the activate script
    if sys.platform == "win32":
        activate_fpath = os.path.join(".venv", "Scripts", "activate.bat")
    else:
        activate_fpath = os.path.join(".venv", "bin", "activate")
    with open(activate_fpath) as f:
        activate_txt = f.read()
    prefix = os.path.abspath(".venv")
    assert prefix in activate_txt
    with open(activate_fpath, "w") as f:
        f.write(activate_txt.replace(prefix, os.path.abspath("old-name")))
    subprocess.check_call(
        ["calkit", "check", "venv", "reqs.txt", "-o", "lock.txt"]
    )
    with open(activate_fpath) as f:
        assert os.path.normcase(prefix) in os.path.normcase(f.read())
    # Activating should now resolve to the env's own Python, which is what
    # breaks when the path is stale
    if sys.platform == "win32":
        cmd = f'call "{activate_fpath}" && python -c "import requests"'
    else:
        cmd = f". \"{activate_fpath}\" && python -c 'import requests'"
    subprocess.check_call(cmd, shell=True)
    # A local package is installed from the spec rather than locked, so the
    # lock still installs once the project has moved
    os.makedirs(os.path.join("a", "pkg"))
    with open(os.path.join("a", "pkg", "pyproject.toml"), "w") as f:
        f.write(
            '[project]\nname = "calkit-test-pkg"\nversion = "0.1.0"\n'
            '[build-system]\nrequires = ["setuptools"]\n'
            'build-backend = "setuptools.build_meta"\n'
        )
    with open(os.path.join("a", "pkg", "calkit_test_pkg.py"), "w") as f:
        f.write("")
    with open(os.path.join("a", "reqs.txt"), "w") as f:
        f.write("idna\n-e ./pkg\n")
    check = ["calkit", "check", "venv", "reqs.txt", "-o", "lock.txt"]
    subprocess.check_call(check, cwd="a")
    with open(os.path.join("a", "lock.txt")) as f:
        lock = f.read()
    assert "idna==" in lock
    assert "file:" not in lock and "calkit-test-pkg" not in lock
    os.rename("a", "b")
    subprocess.check_call(check, cwd="b")
    with open(os.path.join("b", "lock.txt")) as f:
        assert f.read() == lock


def test_check_env_vars(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    ck_info = {
        "dependencies": [
            {"name": "MY_ENV_VAR", "kind": "env-var"},
            {"name": "MY_APP", "kind": "app"},
            "something-else",
            {"MY_OTHER_ENV_VAR": {"kind": "env-var"}},
        ]
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    subprocess.check_call(
        ["calkit", "check", "env-vars"],
        env=os.environ.copy()
        | {"MY_ENV_VAR": "value1", "MY_OTHER_ENV_VAR": "value2"},
    )
    with pytest.raises(subprocess.CalledProcessError):
        subprocess.check_call(
            ["calkit", "check", "env-vars"],
            env=os.environ.copy() | {"MY_ENV_VAR": "value1"},
        )
    # A path one must be an absolute path that exists
    ck_info["dependencies"].append({"kind": "env-var-path", "name": "MY_APP"})
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    env = os.environ.copy() | {"MY_ENV_VAR": "v1", "MY_OTHER_ENV_VAR": "v2"}
    subprocess.check_call(
        ["calkit", "check", "env-vars"],
        env=env | {"MY_APP": os.path.abspath("calkit.yaml")},
    )
    for value in ("nope.exe", "calkit.yaml"):
        with pytest.raises(subprocess.CalledProcessError):
            subprocess.check_call(
                ["calkit", "check", "env-vars"],
                env=env | {"MY_APP": value},
                stdin=subprocess.DEVNULL,
            )


def test_check_reqs(tmp_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    subprocess.check_call(["calkit", "init"])

    def env_var(name: str) -> dict:
        return {"kind": "env-var", "name": name}

    ck_info: dict = {
        "requirements": [env_var("CK_PROJECT")],
        "environments": {
            "lab": {"kind": "system", "requirements": [env_var("CK_LAB")]},
            "far": {
                "kind": "system",
                "host": "calkit-test.invalid",
                "requirements": [env_var("CK_FAR")],
            },
            "attic": {"kind": "system", "requirements": [env_var("CK_ATTIC")]},
        },
        "pipeline": {
            "stages": {
                "a": {
                    "kind": "shell-command",
                    "command": "echo a > a.txt",
                    "environment": "lab",
                    "requirements": [env_var("CK_A")],
                    "outputs": [{"path": "a.txt", "storage": "git"}],
                },
                "b": {
                    "kind": "shell-command",
                    "command": "echo b > b.txt",
                    "environment": "_system",
                    "requirements": [env_var("CK_B")],
                    "outputs": [{"path": "b.txt", "storage": "git"}],
                },
                "remote": {
                    "kind": "shell-command",
                    "command": "echo r > r.txt",
                    "environment": "far",
                    "requirements": [env_var("CK_REMOTE")],
                    "outputs": [{"path": "r.txt", "storage": "git"}],
                },
                # Never runs, so nor do its environment's requirements
                "old": {
                    "kind": "shell-command",
                    "command": "echo o > o.txt",
                    "environment": "attic",
                    "requirements": [env_var("CK_OLD")],
                    "outputs": [{"path": "o.txt", "storage": "git"}],
                    "frozen": True,
                },
            }
        },
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    env = {k: v for k, v in os.environ.items() if not k.startswith("CK_")} | {
        "CK_PROJECT": "p"
    }
    every = env | {"CK_LAB": "l", "CK_A": "a", "CK_B": "b"}

    def check(*args: str, env: dict = env) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["calkit", "check", "reqs", *args],
            capture_output=True,
            text=True,
            env=env,
            stdin=subprocess.DEVNULL,
        )

    # Every stage's and environment's are checked, except those of another
    # machine, which are said to be checked there
    res = check(env=every)
    assert res.returncode == 0, res.stderr
    assert "Not checking environment 'far' here" in res.stdout
    assert "Not checking stage 'remote' here" in res.stdout
    assert "Not checking stage 'old', since it's frozen" in res.stdout
    assert "CK_OLD" not in res.stdout + res.stderr
    assert "CK_ATTIC" not in res.stdout + res.stderr
    assert "CK_FAR" not in res.stdout + res.stderr
    # Each is listed under where it's declared, as with --verbose, which is
    # still accepted
    for args in [(), ("--verbose",)]:
        assert check(*args, env=every).stdout == res.stdout
    for heading, line in [
        ("the project", "CK_PROJECT: set"),
        ("environment 'lab'", "CK_LAB: set"),
        ("stage 'a'", "CK_A: set"),
        ("stage 'b'", "CK_B: set"),
    ]:
        assert f"Checking requirements of {heading}\n  {line}\n" in res.stdout
    assert "\n  git: " in res.stdout
    # Everything unmet is reported at once, by where it's declared, and
    # listed there too
    res = check()
    assert res.returncode != 0
    assert (
        "Checking requirements of stage 'a'\n  env-var 'CK_A' not found"
        in res.stdout
    )
    for problem in [
        "environment 'lab': env-var 'CK_LAB' not found",
        "stage 'a': env-var 'CK_A' not found",
        "stage 'b': env-var 'CK_B' not found",
    ]:
        assert problem in res.stderr
    res = check(env={k: v for k, v in every.items() if k != "CK_PROJECT"})
    assert res.returncode != 0
    assert "the project: env-var 'CK_PROJECT' not found" in res.stderr
    # With --stale, only out-of-date stages' are, and their environments',
    # which status finds without reaching the other machine once its stage
    # is frozen
    ck_info["pipeline"]["stages"]["remote"]["frozen"] = True
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    subprocess.check_call(["calkit", "run", "a", "b"], env=every)
    res = check("--stale")
    assert res.returncode == 0, res.stderr
    ck_info["pipeline"]["stages"]["b"]["command"] = "echo b2 > b.txt"
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    res = check("--stale")
    assert res.returncode != 0
    assert "stage 'b': env-var 'CK_B' not found" in res.stderr
    assert "CK_LAB" not in res.stderr
    assert "CK_A" not in res.stderr
    ck_info["pipeline"]["stages"]["a"]["command"] = "echo a2 > a.txt"
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    res = check("--stale", env=env | {"CK_B": "b"})
    assert res.returncode != 0
    assert "environment 'lab': env-var 'CK_LAB' not found" in res.stderr
    assert "stage 'a': env-var 'CK_A' not found" in res.stderr
    # A subproject's stages are checked too
    os.makedirs("sub")
    with open(os.path.join("sub", "calkit.yaml"), "w") as f:
        calkit.ryaml.dump(
            {
                "pipeline": {
                    "stages": {
                        "s": {
                            "kind": "shell-command",
                            "command": "echo s > s.txt",
                            "requirements": [env_var("CK_SUB")],
                            "outputs": ["s.txt"],
                        }
                    }
                }
            },
            f,
        )
    ck_info["subprojects"] = [{"path": "sub"}]
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    res = check(env=every)
    assert res.returncode != 0
    assert "stage 'sub:s': env-var 'CK_SUB' not found" in res.stderr
    assert check(env=every | {"CK_SUB": "s"}).returncode == 0
    # Each unmet requirement of a declaration is reported, and a switch's
    # option it doesn't pick here isn't checked
    ck_info["pipeline"]["stages"]["b"]["requirements"].append(env_var("CK_B2"))
    ck_info["environments"]["pick"] = {
        "kind": "switch",
        "switch": [
            {
                "when": [{"env_var_set": "CK_NOT_SET"}],
                "use": {
                    "kind": "system",
                    "requirements": [env_var("CK_UNPICKED")],
                },
            },
            {"use": "lab"},
        ],
    }
    ck_info["pipeline"]["stages"]["a"]["environment"] = "pick"
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    res = check(env={k: v for k, v in every.items() if k != "CK_B"})
    assert res.returncode != 0
    assert (
        "stage 'b': env-var 'CK_B' not found; env-var 'CK_B2' not found"
    ) in res.stderr
    assert "CK_UNPICKED" not in res.stdout + res.stderr
    assert "CK_LAB" not in res.stderr
    # A setup step is checked in each project that declares it
    exists = (
        f'"{sys.executable}" -c '
        "\"import os, sys; sys.exit(not os.path.exists('ready'))\""
    )
    ready = {"kind": "setup", "name": "ready", "check_command": exists}
    ck_info["requirements"].append(ready)
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    with open(os.path.join("sub", "calkit.yaml")) as f:
        sub_info = calkit.ryaml.load(f)
    sub_info["requirements"] = [ready]
    with open(os.path.join("sub", "calkit.yaml"), "w") as f:
        calkit.ryaml.dump(sub_info, f)
    with open("ready", "w") as f:
        f.write("")
    every = every | {"CK_SUB": "s", "CK_B2": "b"}
    res = check(env=every)
    assert res.returncode != 0
    assert "subproject 'sub': setup requirement 'ready'" in res.stderr
    assert "the project:" not in res.stderr
    with open(os.path.join("sub", "ready"), "w") as f:
        f.write("")
    assert check(env=every).returncode == 0, check(env=every).stderr
    # With --stale, the projects' own are checked before what's out of date
    # is, which checks environments that may need them
    from typer.testing import CliRunner

    from calkit.cli.main.core import app as calkit_app

    def fail_status(*args: object, **kwargs: object) -> None:
        raise AssertionError("status asked before project requirements")

    monkeypatch.setattr(calkit.pipeline, "get_status", fail_status)
    monkeypatch.delenv("CK_PROJECT", raising=False)
    monkeypatch.setattr(calkit.core, "is_tty", lambda: False)
    result = CliRunner().invoke(calkit_app, ["check", "reqs", "--stale"])
    assert result.exit_code != 0
    assert "the project: env-var 'CK_PROJECT' not found" in result.output
    # The app an environment is built with is required, except for one only
    # used on another machine, and a declared one is checked instead
    monkeypatch.setattr(calkit.conda, "find_conda_exe", lambda: None)
    monkeypatch.setattr(calkit.conda, "find_mamba_exe", lambda: None)
    for name in ("py", "far-py"):
        ck_info["environments"][name] = {
            "kind": "conda",
            "path": "environment.yml",
        }
    ck_info["pipeline"]["stages"]["b"]["environment"] = "py"
    ck_info["pipeline"]["stages"]["remote"]["environment"] = "far:far-py"
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    for name, value in every.items():
        monkeypatch.setenv(name, value)
    result = CliRunner().invoke(calkit_app, ["check", "reqs"])
    assert result.exit_code != 0
    assert "App 'conda' is not installed" in result.output
    assert "An installer is available" in result.output
    assert (
        "environment 'py': app 'conda' not found on this machine"
    ) in result.output
    assert "far-py" not in result.output
    ck_info["pipeline"]["stages"]["b"]["requirements"].append("conda>=1")
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    result = CliRunner().invoke(calkit_app, ["check", "reqs"])
    assert result.exit_code != 0
    assert "stage 'b': app 'conda' not found" in result.output
    assert "environment 'py'" not in result.output
    assert result.output.count("App 'conda' is not installed") == 1
    # One declared for another machine isn't checked here, so doesn't count
    ck_info["pipeline"]["stages"]["b"]["requirements"].remove("conda>=1")
    ck_info["environments"]["far"]["requirements"].append("conda")
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    result = CliRunner().invoke(calkit_app, ["check", "reqs"])
    assert result.exit_code != 0
    assert (
        "environment 'py': app 'conda' not found on this machine"
    ) in result.output
    # Nor does one declared for another stage, as for 'calkit run', or Mamba,
    # which doesn't provide Conda
    ck_info["environments"]["far"]["requirements"].remove("conda")
    ck_info["pipeline"]["stages"]["c"] = {
        "kind": "shell-command",
        "command": "echo c > c.txt",
        "environment": "py",
        "requirements": ["conda>=1"],
        "outputs": [{"path": "c.txt", "storage": "git"}],
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    result = CliRunner().invoke(calkit_app, ["check", "reqs"])
    assert result.exit_code != 0
    assert "stage 'c': app 'conda' not found" in result.output
    assert "environment 'py': app 'conda' not found" in result.output
    ck_info["requirements"].append("mamba")
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    result = CliRunner().invoke(calkit_app, ["check", "reqs"])
    assert result.exit_code != 0
    assert "the project: app 'mamba' not found" in result.output
    assert "environment 'py': app 'conda' not found" in result.output
    # A script's own environment needs uv
    ck_info["requirements"].remove("mamba")
    del ck_info["pipeline"]["stages"]["c"]
    ck_info["environments"]["py"]["kind"] = "uv-venv"
    ck_info["environments"]["py"]["path"] = "requirements.txt"
    ck_info["pipeline"]["stages"]["script"] = {
        "kind": "python-script",
        "script_path": "script.py",
        "outputs": [{"path": "out.txt", "storage": "git"}],
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    check_dep_exists = calkit.core.check_dep_exists
    monkeypatch.setattr(
        calkit.core,
        "check_dep_exists",
        lambda name, *args, **kwargs: (
            name != "uv" and check_dep_exists(name, *args, **kwargs)
        ),
    )
    result = CliRunner().invoke(calkit_app, ["check", "reqs"])
    assert result.exit_code != 0
    assert "environment 'py': app 'uv' not found" in result.output
    assert "environment 'script.py': app 'uv' not found" in result.output
    # The app a stage's kind runs is checked here, even if it names another
    # machine, since it runs here anyway
    del ck_info["pipeline"]["stages"]["script"]
    ck_info["pipeline"]["stages"]["doc"] = {
        "kind": "word-to-pdf",
        "word_doc_path": "doc.docx",
        "environment": "far",
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    monkeypatch.setattr(
        calkit.core,
        "check_dep_exists",
        lambda name, *args, **kwargs: (
            name not in ("uv", "word")
            and check_dep_exists(name, *args, **kwargs)
        ),
    )
    result = CliRunner().invoke(calkit_app, ["check", "reqs"])
    assert result.exit_code != 0
    assert "stage 'doc': app 'word' not found" in result.output
    assert "Not checking stage 'doc' here" not in result.output
    del ck_info["pipeline"]["stages"]["doc"]
    ck_info["pipeline"]["stages"]["script"] = {
        "kind": "python-script",
        "script_path": "script.py",
        "outputs": [{"path": "out.txt", "storage": "git"}],
    }
    # What's missing is said once with --stale too, though finding what's
    # out of date checks it
    monkeypatch.setattr(
        calkit.pipeline, "get_status", calkit.pipeline.core.get_status
    )
    with open("script.py", "w") as f:
        f.write("# /// script\n# requires-python = '>=3.10'\n# ///\n")
    del ck_info["subprojects"]
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    result = CliRunner().invoke(calkit_app, ["check", "reqs", "--stale"])
    assert result.exit_code != 0
    assert "environment 'script.py': app 'uv' not found" in result.output
    assert result.output.count("App 'uv' is not installed") == 1
    # The app a stage's kind runs in its environment, e.g., Inkscape in a
    # Docker one, is asked for there, once, after checking the environment
    env_checks: list[str] = []
    versions = {("inkscape", "img"): "1.4.2"}
    missing_apps: set[str] = set()
    monkeypatch.setattr(
        calkit.core,
        "check_dep_exists",
        lambda name, *args, **kwargs: name not in missing_apps,
    )
    monkeypatch.setattr(
        "calkit.cli.check.check_environment",
        lambda env_name, **kwargs: env_checks.append(env_name),
    )
    for exporter in (INKSCAPE, GIMP):
        monkeypatch.setattr(
            exporter,
            "version",
            lambda env_name=None, name=exporter.name: versions.get(
                (name, env_name)
            ),
        )
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "environments": {"img": {"kind": "docker", "image": "ink"}},
                "pipeline": {
                    "stages": {
                        name: {
                            "kind": kind,
                            "source_path": source,
                            "environment": env_name,
                            "outputs": [f"{name}.png"],
                        }
                        for name, kind, source, env_name in [
                            ("fig", "inkscape-export", "fig.svg", "img"),
                            ("fig2", "inkscape-export", "fig2.svg", "img"),
                            ("sys", "inkscape-export", "sys.svg", "_system"),
                            ("photo", "gimp-export", "photo.xcf", "img"),
                        ]
                    }
                },
            },
            f,
        )
    result = CliRunner().invoke(calkit_app, ["check", "reqs"])
    assert result.exit_code != 0
    for heading, line in [
        ("stage 'fig'", "inkscape: 1.4.2 in environment 'img'"),
        ("stage 'fig2'", "inkscape: checked above"),
        ("stage 'photo'", "app 'gimp' not found in environment 'img'"),
    ]:
        assert (
            f"Checking requirements of {heading}\n  {line}\n" in result.output
        )
    assert "Checking requirements of stage 'sys'\n  inkscape: " in (
        result.output
    )
    assert "stage 'photo': app 'gimp' not found in environment 'img'" in (
        result.output
    )
    assert "stage 'fig" not in result.output.split("doesn't meet")[1]
    assert env_checks == ["img"]
    versions["gimp", "img"] = "3.0.4"
    result = CliRunner().invoke(calkit_app, ["check", "reqs"])
    assert result.exit_code == 0, result.output
    assert "gimp: 3.0.4 in environment 'img'" in result.output
    # One is checked alone by its name, however it's cased, wherever it's
    # declared or implied, e.g., Git, which every project needs
    result = CliRunner().invoke(calkit_app, ["check", "reqs", "Inkscape"])
    assert result.exit_code == 0, result.output
    assert "inkscape: 1.4.2 in environment 'img'" in result.output
    assert "Checking requirements of stage 'sys'" in result.output
    for other in ("gimp", "docker", "git", "stage 'photo'", "the project"):
        assert other not in result.output
    result = CliRunner().invoke(calkit_app, ["check", "reqs", "git"])
    assert result.exit_code == 0, result.output
    assert "Checking requirements of the project\n  git: " in result.output
    assert "stage" not in result.output
    versions.pop(("gimp", "img"))
    result = CliRunner().invoke(calkit_app, ["check", "reqs", "gimp"])
    assert result.exit_code != 0
    assert "stage 'photo': app 'gimp' not found in environment 'img'" in (
        result.output
    )
    assert "inkscape" not in result.output
    result = CliRunner().invoke(calkit_app, ["check", "reqs", "nope"])
    assert result.exit_code != 0
    assert "No requirement named 'nope'" in result.output
    assert "Checking requirements" not in result.output
    # Several can be named, and each nothing has is said
    result = CliRunner().invoke(
        calkit_app, ["check", "reqs", "git", "Inkscape", "a", "b"]
    )
    assert result.exit_code != 0
    assert "Checking requirements of the project\n  git: " in result.output
    assert "inkscape: 1.4.2 in environment 'img'" in result.output
    assert "No requirement named 'a', 'b'" in result.output
    # With an environment, each is an app looked for in it, whether or not
    # anything requires it, by its name as cased
    env_checks.clear()
    asked: list[tuple[str, str | None]] = []
    versions_said = {"Rscript": "Rscript (R) version 4.5.1"}
    with patch.object(
        calkit.core,
        "get_dep_version",
        lambda name, env_name=None: (
            asked.append((name, env_name)) or versions_said.get(name)
        ),
    ):
        result = CliRunner().invoke(
            calkit_app, ["check", "reqs", "Rscript", "sh", "-e", "img"]
        )
        assert result.exit_code != 0
        assert (
            "Checking apps in environment 'img'\n"
            "  Rscript: 4.5.1 in environment 'img'\n"
            "  app 'sh' not found in environment 'img', or it doesn't say "
            "its version\n"
        ) in result.output
        assert "Checking requirements" not in result.output
        assert asked == [("Rscript", "img"), ("sh", "img")]
        assert env_checks == ["img"]
        result = CliRunner().invoke(
            calkit_app, ["check", "reqs", "Rscript", "--env", "img"]
        )
        assert result.exit_code == 0, result.output
    for args, error in [
        (["-e", "img"], "--env needs a name"),
        (["sh", "-e", "nope"], "Environment 'nope' not found"),
    ]:
        result = CliRunner().invoke(calkit_app, ["check", "reqs", *args])
        assert result.exit_code != 0
        assert error in result.output
    # An environment that fails its check is what's wrong, and one that
    # can't be built here, e.g., without Docker, isn't asked
    monkeypatch.setattr(
        "calkit.cli.check.check_environment", Mock(side_effect=typer.Exit(1))
    )
    result = CliRunner().invoke(calkit_app, ["check", "reqs"])
    assert result.exit_code != 0
    assert "stage 'fig': environment 'img' failed its check" in result.output
    assert "not found in environment" not in result.output
    missing_apps.add("docker")
    result = CliRunner().invoke(calkit_app, ["check", "reqs"])
    assert result.exit_code != 0
    assert "environment 'img': app 'docker' not found" in result.output
    assert "failed its check" not in result.output
    # Nor is one a switch picks, or whose app the stage or the project
    # declares, and Git is checked by name alongside what's declared
    with open("calkit.yaml") as f:
        ck_info = calkit.ryaml.load(f)
    ck_info["environments"]["pick"] = {
        "kind": "switch",
        "switch": [{"use": "img"}],
    }
    ck_info["pipeline"]["stages"]["fig2"]["environment"] = "pick"
    ck_info["pipeline"]["stages"]["photo"]["requirements"] = ["docker"]
    for project_requirements, where in [
        ([], "stage 'photo'"),
        (["docker"], "the project"),
    ]:
        ck_info["requirements"] = project_requirements
        with open("calkit.yaml", "w") as f:
            calkit.ryaml.dump(ck_info, f)
        result = CliRunner().invoke(calkit_app, ["check", "reqs"])
        assert result.exit_code != 0
        assert f"{where}: app 'docker' not found" in result.output
        assert "failed its check" not in result.output
    result = CliRunner().invoke(calkit_app, ["check", "reqs", "docker", "git"])
    assert result.exit_code != 0
    assert "the project: app 'docker' not found" in result.output
    assert "\n  git: " in result.output
    # With --install, what's missing is installed without asking, e.g., a
    # font, for the user
    if sys.platform == "win32":
        return
    monkeypatch.setenv(calkit.core.USER_HOME_ENV_VAR, str(tmp_dir / "me"))
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    # Registered so it's removed afterwards, since --install sets it
    monkeypatch.setenv(calkit.core.INSTALL_REQS_ENV_VAR, "0")
    monkeypatch.setattr(
        "calkit.install.get_install_log_path",
        lambda: str(tmp_dir / "installed.json"),
    )
    os.makedirs("fonts")
    (tmp_dir / "fonts" / "CkTest.ttf").write_bytes(b"font")
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {"requirements": [{"kind": "font", "path": "fonts/CkTest.ttf"}]},
            f,
        )
    result = CliRunner().invoke(calkit_app, ["check", "reqs"])
    assert result.exit_code != 0
    assert "calkit check reqs --install" in result.output
    result = CliRunner().invoke(calkit_app, ["check", "reqs", "--install"])
    assert result.exit_code == 0, result.output
    assert "fonts/CkTest.ttf: installed now" in result.output
    assert calkit.fonts.find("CkTest.ttf") is not None


@pytest.mark.skipif(
    shutil.which("julia") is None, reason="Julia not installed"
)
@pytest.mark.skipif(
    sys.platform == "win32",
    reason="TODO: Julia env init fails on Windows GHA runners (Pkg stdlib missing)",
)
def test_check_julia_env_caches_second_run(tmp_dir):
    """Second run of ``calkit check julia-env`` should skip Pkg.instantiate."""
    with open("Project.toml", "w") as f:
        f.write('[deps]\n\n[compat]\njulia = "1"\n')
    # The cache includes a signature of the Julia depot, so another test
    # installing packages into the shared depot while this one runs would
    # invalidate it. Write to our own depot, keeping the shared one on the
    # path so packages and registries in it can still be read.
    depot = os.path.join(os.getcwd(), "julia-depot")
    os.makedirs(depot, exist_ok=True)
    env = os.environ.copy() | {
        "JULIA_DEPOT_PATH": os.pathsep.join(
            [depot, os.path.join(os.path.expanduser("~"), ".julia")]
        )
    }
    # First run — should actually call Pkg.instantiate
    result1 = subprocess.run(
        ["calkit", "check", "julia-env", "Project.toml", "--verbose"],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    assert "skipping Pkg.instantiate" not in result1.stdout
    # Second run — nothing has changed, so instantiate should be skipped
    result2 = subprocess.run(
        ["calkit", "check", "julia-env", "Project.toml", "--verbose"],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    assert "skipping Pkg.instantiate" in result2.stdout
    # Modify Project.toml — cache should be invalidated
    with open("Project.toml", "a") as f:
        f.write("# touched\n")
    result3 = subprocess.run(
        ["calkit", "check", "julia-env", "Project.toml", "--verbose"],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    assert "skipping Pkg.instantiate" not in result3.stdout


@pytest.mark.skipif(
    shutil.which("julia") is None, reason="Julia not installed"
)
@pytest.mark.skipif(
    sys.platform == "win32",
    reason="TODO: Julia env init fails on Windows GHA runners (Pkg stdlib missing)",
)
def test_check_julia_env_repairs_stale_manifest(tmp_dir):
    # A manifest that no longer matches its project---a dependency added
    # after it was locked, say---installs as-is and then fails at
    # precompile, so the check has to resolve it back into line. A
    # current manifest must NOT be resolved: that consults the registry
    # (which can fail spuriously) and can rewrite the lock.
    with open("Project.toml", "w") as f:
        f.write('[deps]\n\n[compat]\njulia = "1"\n')
    depot = os.path.join(os.getcwd(), "julia-depot")
    os.makedirs(depot, exist_ok=True)
    env = os.environ.copy() | {
        "JULIA_DEPOT_PATH": os.pathsep.join(
            [depot, os.path.join(os.path.expanduser("~"), ".julia")]
        )
    }
    subprocess.run(
        ["calkit", "check", "julia-env", "Project.toml"],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    assert os.path.isfile("Manifest.toml")
    # Now the project grows a dependency the manifest knows nothing about
    with open("Project.toml", "w") as f:
        f.write(
            "[deps]\n"
            'Example = "7876af07-990d-54b4-ab0e-23690620f79a"\n\n'
            "[compat]\n"
            'julia = "1"\n'
        )
    result = subprocess.run(
        ["calkit", "check", "julia-env", "Project.toml"],
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    with open("Manifest.toml") as f:
        assert "Example" in f.read()


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="TODO: Docker daemon not available on windows-latest GHA runners",
)
@pytest.mark.needs("docker")
def test_check_docker_env(tmp_dir):
    # First create a Dockerfile with a known base image
    with open("Dockerfile", "w") as f:
        f.write("FROM python:3.9-slim\n")
    # Now check the environment
    out = subprocess.check_output(
        [
            "calkit",
            "check",
            "docker-env",
            "python-3.9-slim",
            "-i",
            "Dockerfile",
            "-o",
            "Dockerfile-lock.json",
        ],
        text=True,
        stderr=subprocess.STDOUT,
    )
    with open("Dockerfile-lock.json") as f:
        lock = json.load(f)
    # What an image is called is in calkit.yaml, not in the lock, so
    # renaming it doesn't rerun every stage in the environment
    assert "RepoTags" not in lock
    # An image built here and never pushed anywhere has a digest no registry
    # can serve, which would send anyone reading the lock on a failed pull
    assert lock["RepoDigests"] == []
    # Where the image store gives a build no digest at all, there is nothing
    # to record even once a registry is configured without a push, so say so
    # while the build that prompted it is still on screen
    if not engine_records_build_digests():
        assert "set 'registry' on the environment" in out
    # Checking again with nothing changed must not rebuild, and must leave
    # the lock byte-identical so no stage using it reruns
    with open("Dockerfile-lock.json", "rb") as f:
        lock_bytes = f.read()
    subprocess.check_call(
        [
            "calkit",
            "check",
            "docker-env",
            "python-3.9-slim",
            "-i",
            "Dockerfile",
            "-o",
            "Dockerfile-lock.json",
        ]
    )
    with open("Dockerfile-lock.json", "rb") as f:
        assert f.read() == lock_bytes
    # Changing the Dockerfile must invalidate the lock rather than reuse the
    # image it identifies
    with open("Dockerfile", "w") as f:
        f.write("FROM python:3.9-slim\nRUN touch /changed\n")
    subprocess.check_call(
        [
            "calkit",
            "check",
            "docker-env",
            "python-3.9-slim",
            "-i",
            "Dockerfile",
            "-o",
            "Dockerfile-lock.json",
        ]
    )
    with open("Dockerfile-lock.json") as f:
        new_lock = json.load(f)
    assert new_lock["DockerfileMD5"] != lock["DockerfileMD5"]
    assert new_lock["RootFS"]["Layers"] != lock["RootFS"]["Layers"]
    with open("Dockerfile-lock.json", "rb") as f:
        renamed_lock_bytes = f.read()
    # Renaming the image leaves the lock alone: it describes the same
    # content, and a rename that reran every stage would be reporting a
    # change to software that didn't change
    subprocess.check_call(
        [
            "calkit",
            "check",
            "docker-env",
            "python-3.9-slim-renamed",
            "-i",
            "Dockerfile",
            "-o",
            "Dockerfile-lock.json",
        ]
    )
    with open("Dockerfile-lock.json", "rb") as f:
        assert f.read() == renamed_lock_bytes
    # A build that fails leaves the lock as it was, like a package manager
    # whose resolve fails, rather than leaving the environment with none
    with open("Dockerfile", "w") as f:
        f.write("FROM non-existent-image:latest\n")
    with pytest.raises(subprocess.CalledProcessError):
        subprocess.check_call(
            [
                "calkit",
                "check",
                "docker-env",
                "python-3.9-slim",
                "-i",
                "Dockerfile",
                "-o",
                "Dockerfile-lock.json",
            ]
        )
    with open("Dockerfile-lock.json", "rb") as f:
        assert f.read() == renamed_lock_bytes


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="TODO: Docker daemon not available on windows-latest GHA runners",
)
@pytest.mark.needs("docker")
def test_check_docker_env_locks_every_platform(tmp_dir):
    from calkit.environments import get_docker_arch

    arch = get_docker_arch()
    other_arch = "amd64" if arch != "amd64" else "arm64"
    argv = [
        "calkit",
        "check",
        "docker-env",
        "alpine:3.18",
        "-o",
        f"locks/{arch}.json",
        "--lock-arch",
        "amd64",
        "--lock-arch",
        "arm64",
    ]
    out = subprocess.check_output(argv, text=True)
    # The other platforms are read from the exact image this one locked, not
    # from the tag, which can move onto a different build between checks and
    # leave one set of lock files describing two of them
    assert "Reading platforms available for alpine@sha256:" in out
    # Both platforms get locked from this one machine, so moving the project
    # to the other doesn't invalidate every stage in the environment
    with open(f"locks/{arch}.json") as f:
        mine = json.load(f)
    with open(f"locks/{other_arch}.json") as f:
        theirs = json.load(f)
    assert mine["Architecture"] == arch
    assert theirs["Architecture"] == other_arch
    assert mine["RootFS"]["Layers"] != theirs["RootFS"]["Layers"]
    # Both name the same multi-platform index, which is what makes either
    # one pullable from either machine
    assert mine["RepoDigests"] == theirs["RepoDigests"]
    assert mine["RepoDigests"]
    # Deleting the image must bring it back by the digest in the lock rather
    # than by tag, and must leave the lock files untouched
    with open(f"locks/{arch}.json", "rb") as f:
        lock_bytes = f.read()
    subprocess.check_call(["docker", "rmi", "-f", "alpine:3.18"])
    out = subprocess.check_output(argv, text=True, stderr=subprocess.STDOUT)
    assert "Pulling image by digest" in out
    with open(f"locks/{arch}.json", "rb") as f:
        assert f.read() == lock_bytes
    # A locked digest that can't be pulled fails the check rather than
    # pulling whatever the tag points at now and relocking to it
    gone = dict(mine, RepoDigests=["sha256:" + "0" * 64])
    with open(f"locks/{arch}.json", "w") as f:
        json.dump(gone, f, indent=4)
    with open(f"locks/{arch}.json", "rb") as f:
        gone_bytes = f.read()
    subprocess.check_call(["docker", "rmi", "-f", "alpine:3.18"])
    result = subprocess.run(argv, capture_output=True, text=True)
    assert result.returncode != 0
    assert "locked to" in result.stderr
    assert "--rebuild" in result.stderr
    assert "Pulling image: alpine:3.18" not in result.stderr
    with open(f"locks/{arch}.json", "rb") as f:
        assert f.read() == gone_bytes
    # Asking for it is what replaces the image and its lock
    subprocess.check_call(argv + ["--rebuild"])
    with open(f"locks/{arch}.json") as f:
        assert json.load(f)["RepoDigests"] == mine["RepoDigests"]
    # On a machine locked only for the other platform, an image left under
    # the tag that doesn't carry the locked digest, e.g., a newer 'latest',
    # fails the check rather than relocking both platforms to it
    os.remove(f"locks/{arch}.json")
    other_argv = argv + ["--input", f"locks/{other_arch}.json"]
    with open(f"locks/{other_arch}.json", "w") as f:
        json.dump(dict(theirs, RepoDigests=gone["RepoDigests"]), f, indent=4)
    with open(f"locks/{other_arch}.json", "rb") as f:
        theirs_gone_bytes = f.read()
    result = subprocess.run(other_argv, capture_output=True, text=True)
    assert result.returncode != 0
    assert "locked to" in result.stderr
    assert not os.path.isfile(f"locks/{arch}.json")
    with open(f"locks/{other_arch}.json", "rb") as f:
        assert f.read() == theirs_gone_bytes
    # One that carries it is locked for this platform from the same image
    with open(f"locks/{other_arch}.json", "w") as f:
        json.dump(theirs, f, indent=4)
    subprocess.check_call(other_argv)
    with open(f"locks/{arch}.json") as f:
        assert json.load(f)["RepoDigests"] == mine["RepoDigests"]
    # The image named is the spec, so naming another one relocks rather
    # than failing to find the old digest in the new repo, or pulling it
    # from the same repo under a different tag
    assert mine["Image"] == "alpine:3.18"
    try:
        out = subprocess.check_output(
            [a if a != "alpine:3.18" else "alpine:3.19" for a in argv],
            text=True,
            stderr=subprocess.STDOUT,
        )
        assert "Pulling image by digest" not in out
        with open(f"locks/{arch}.json") as f:
            relocked = json.load(f)
        assert relocked["Image"] == "alpine:3.19"
        assert relocked["RepoDigests"] != mine["RepoDigests"]
    finally:
        subprocess.run(["docker", "rmi", "alpine:3.19"], capture_output=True)
    # A lock written before the image was recorded still pins it, and is
    # left as it was rather than rewritten, which would rerun every stage
    legacy = {k: v for k, v in mine.items() if k != "Image"}
    with open(f"locks/{arch}.json", "w") as f:
        json.dump(legacy, f, indent=4)
    with open(f"locks/{arch}.json", "rb") as f:
        legacy_bytes = f.read()
    subprocess.check_call(argv)
    with open(f"locks/{arch}.json", "rb") as f:
        assert f.read() == legacy_bytes


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="TODO: Docker daemon not available on windows-latest GHA runners",
)
@pytest.mark.needs("docker")
def test_check_docker_env_migrates_a_legacy_lock(tmp_dir):
    def get_layers() -> list[str]:
        layers: list[str] = json.loads(
            subprocess.check_output(
                ["docker", "image", "inspect", "-f", "{{json .RootFS.Layers}}"]
                + [image]
            )
        )
        return layers

    image = "calkit-legacy-lock-test"
    subprocess.check_call(["calkit", "init"])
    with open("Dockerfile", "w") as f:
        f.write("FROM alpine:3.18\nRUN echo legacy > /hi.txt\n")
    ck_info = calkit.load_calkit_info()
    ck_info["environments"] = {
        "main": {"kind": "docker", "path": "Dockerfile", "image": image}
    }
    calkit.save_calkit_info(ck_info)
    check_argv = ["calkit", "check", "environment", "-n", "main"]
    arch = calkit.environments.get_docker_arch()
    lock_fpath = f".calkit/env-locks/main/{arch}.json"
    legacy_lock_fpath = ".calkit/env-locks/main.json"
    try:
        subprocess.check_call(check_argv)
        with open(lock_fpath) as f:
            built_lock = json.load(f)
        # A project locked before locks were kept per architecture has a
        # single lock file named after the environment, written by the
        # machine that checked it, so it describes this architecture
        os.replace(lock_fpath, legacy_lock_fpath)
        # Something else leaving an image under this tag must not be taken
        # for the one the lock describes and written into the migrated lock,
        # which is what taking a legacy lock for another architecture's did:
        # its image is never checked against the lock, since it isn't
        # expected to be here. It's built rather than tagged from an
        # existing image, since another test running alongside this one is
        # free to delete whatever that image was
        with open("Other.dockerfile", "w") as f:
            f.write("FROM alpine:3.18\nRUN echo something-else > /hi.txt\n")
        subprocess.check_call(
            ["docker", "build", "-t", image, "-f", "Other.dockerfile", "."]
        )
        other_layers = get_layers()
        subprocess.check_call(check_argv)
        assert not os.path.isfile(legacy_lock_fpath)
        with open(lock_fpath) as f:
            migrated = json.load(f)
        # The rebuild can't be compared with the first build's layers, since
        # a test running alongside this one may delete the base image and
        # with it the build cache
        assert migrated["RootFS"]["Layers"] != other_layers
        assert migrated["RootFS"]["Layers"] == get_layers()
        assert migrated["DockerfileMD5"] == built_lock["DockerfileMD5"]
    finally:
        subprocess.run(["docker", "rmi", "-f", image], capture_output=True)


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="TODO: Docker daemon not available on windows-latest GHA runners",
)
@pytest.mark.needs("docker")
def test_check_docker_env_pulls_from_registry_instead_of_rebuilding(tmp_dir):
    container = "calkit-test-registry"
    registry = "localhost:5678"
    subprocess.run(["docker", "rm", "-f", container], capture_output=True)
    # An image left in the daemon by an earlier run still carries a digest
    # under this registry, and a rebuild lands on it, since it has the same
    # content, which would make an image that was never sent to this
    # registry look like one that was. A '--filter reference=' doesn't match
    # an image whose only reference is a digest, which is the kind left
    # behind here, so the listing is scanned instead
    listed = subprocess.check_output(
        ["docker", "images", "-a", "--format", "{{.Repository}} {{.ID}}"],
        text=True,
    ).splitlines()
    stale = [
        line.split()[-1] for line in listed if line.startswith(f"{registry}/")
    ]
    if stale:
        subprocess.run(["docker", "rmi", "-f"] + stale, capture_output=True)
    started = subprocess.run(
        [
            "docker",
            "run",
            "-d",
            "--name",
            container,
            "-p",
            "5678:5000",
            "registry:2",
        ],
        capture_output=True,
    )
    if started.returncode != 0:
        pytest.skip("Could not start a local registry")
    try:
        for _ in range(30):
            up = subprocess.run(
                ["docker", "exec", container, "true"], capture_output=True
            )
            if up.returncode == 0:
                break
            time.sleep(1)
        image = "calkit-registry-test"
        subprocess.check_call(["calkit", "init"])
        with open("Dockerfile", "w") as f:
            f.write("FROM alpine:3.18\nRUN echo hi > /hi.txt\n")
        ck_info = calkit.load_calkit_info()
        ck_info["environments"] = {
            "main": {
                "kind": "docker",
                "path": "Dockerfile",
                "image": image,
                "registry": f"{registry}/proj",
            }
        }
        calkit.save_calkit_info(ck_info)
        check_argv = ["calkit", "check", "environment", "-n", "main"]
        arch = calkit.environments.get_docker_arch()
        lock_fpath = f".calkit/env-locks/main/{arch}.json"
        # Checking builds the image and records the digest it will have in
        # the registry, which is the build's own where the image store keeps
        # a manifest. Publishing is left to 'calkit push' either way.
        out = subprocess.check_output(
            check_argv, text=True, stderr=subprocess.STDOUT
        )
        assert "Pushing image" not in out
        if not engine_records_build_digests():
            # Only a push could say what the digest is here, so the lock
            # names nothing to pull, and checking says how to fix that
            assert "containerd image store" in out
            return
        with open(lock_fpath, "rb") as f:
            built_lock_bytes = f.read()
        built_lock = json.loads(built_lock_bytes)
        assert len(built_lock["RepoDigests"]) == 1
        assert built_lock["RepoDigests"][0].startswith("sha256:")
        # An image built before a registry was configured must reach it
        # without a rebuild, or an existing project could only publish what
        # it already has by throwing it away first
        out = subprocess.check_output(
            ["calkit", "push", "--no-git", "--no-dvc"], text=True
        )
        assert "Pushing image for 'main'" in out
        assert "exporting layers" not in out
        with open(lock_fpath) as f:
            lock = json.load(f)
        # Pushing sends exactly the digest the build already recorded, so
        # the lock is left alone rather than rewritten, and no stage reruns
        # for having published an image that didn't change
        assert lock["RepoDigests"] == built_lock["RepoDigests"]
        with open(lock_fpath, "rb") as f:
            assert f.read() == built_lock_bytes
        with open(lock_fpath, "rb") as f:
            lock_bytes = f.read()
        subprocess.check_call(
            [
                "docker",
                "rmi",
                "-f",
                image,
                f"{registry}/proj/{image}:latest",
            ]
        )
        out = subprocess.check_output(
            check_argv, text=True, stderr=subprocess.STDOUT
        )
        assert "Pulling image by digest" in out
        assert "Pushing image" not in out
        # Coming back from the registry has to leave the lock exactly as it
        # was, or every stage in the environment reruns for nothing
        with open(lock_fpath, "rb") as f:
            assert f.read() == lock_bytes
        # Checking an image that hasn't changed must not go back to the
        # registry to ask which platforms it has. The answer can't have
        # changed, and asking put a network round-trip in front of every
        # check for any project whose image isn't published for both
        out = subprocess.check_output(check_argv, text=True)
        assert "Reading platforms available" not in out
        with open(lock_fpath, "rb") as f:
            assert f.read() == lock_bytes
    finally:
        subprocess.run(["docker", "rm", "-f", container], capture_output=True)
        subprocess.run(
            ["docker", "rmi", "-f", "calkit-registry-test"],
            capture_output=True,
        )


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="TODO: Docker daemon not available on windows-latest GHA runners",
)
def test_push_does_not_reach_a_registry_with_nothing_to_send(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    ck_info = calkit.load_calkit_info()
    # An environment with no registry is kept local, and one named after
    # someone else's image already lives where it can be pulled from, so
    # neither is anything to publish
    ck_info["environments"] = {
        "local": {
            "kind": "docker",
            "path": "Dockerfile",
            "image": "calkit-nothing-to-push",
        },
        "tex": {"kind": "docker", "image": "alpine:3.18"},
    }
    calkit.save_calkit_info(ck_info)
    out = subprocess.check_output(["calkit", "push", "docker"], text=True)
    assert "No Docker environments are set up to be pushed" in out
    assert "Pushing image" not in out
    # An environment that is set up, but whose image was never built here,
    # is nothing this machine can publish either. Reaching an unreachable
    # registry would mean a round-trip, and credentials asked for or
    # replaced, for a push that was never going to happen
    ck_info["environments"]["local"]["registry"] = "localhost:5999/nope"
    calkit.save_calkit_info(ck_info)
    result = subprocess.run(
        ["calkit", "push", "docker"], capture_output=True, text=True
    )
    assert result.returncode == 0
    output = result.stdout + result.stderr
    assert "No local image" in output
    assert "Pushing image" not in output
    assert "localhost:5999" not in output
    # Pushing everything doesn't nag about an image nobody asked to send
    result = subprocess.run(
        ["calkit", "push", "--no-git", "--no-dvc"],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0
    assert "No local image" not in result.stdout + result.stderr


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="TODO: Docker daemon not available on windows-latest GHA runners",
)
@pytest.mark.needs("docker")
def test_check_docker_env_keeps_other_arch_locks_it_cannot_ask_about(tmp_dir):
    image = "calkit-unreachable-registry-test"
    subprocess.check_call(["calkit", "init"])
    with open("Dockerfile", "w") as f:
        f.write("FROM alpine:3.18\nRUN echo unreachable > /hi.txt\n")
    ck_info = calkit.load_calkit_info()
    ck_info["environments"] = {
        "main": {
            "kind": "docker",
            "path": "Dockerfile",
            "image": image,
            "registry": "localhost:5999/unreachable",
        }
    }
    calkit.save_calkit_info(ck_info)
    arch = calkit.environments.get_docker_arch()
    other_arch = "amd64" if arch == "arm64" else "arm64"
    other_lock_fpath = f".calkit/env-locks/main/{other_arch}.json"
    try:
        subprocess.check_output(
            ["calkit", "check", "environment", "-n", "main"],
            text=True,
            stderr=subprocess.STDOUT,
        )
        # A lock for a platform this machine can't run, describing an image
        # the registry can't be asked about
        os.makedirs(os.path.dirname(other_lock_fpath), exist_ok=True)
        with open(other_lock_fpath, "w") as f:
            json.dump(
                {
                    "RepoDigests": ["sha256:" + "0" * 64],
                    "Architecture": other_arch,
                    "Os": "linux",
                    "RootFS": {"Type": "layers", "Layers": ["sha256:nope"]},
                    "DockerfileMD5": calkit.get_md5("Dockerfile"),
                    "DepsMD5s": {},
                },
                f,
                indent=4,
            )
        with open(other_lock_fpath, "rb") as f:
            other_lock_bytes = f.read()
        # Rebuilding asks the registry which platforms it serves, and it
        # can't answer. Being unable to ask is not the registry saying the
        # platform is gone, so the lock has to survive it, or a teammate on
        # that architecture rebuilds for nothing
        with open("Dockerfile", "a") as f:
            f.write("RUN echo again > /again.txt\n")
        subprocess.check_output(
            ["calkit", "check", "environment", "-n", "main"],
            text=True,
            stderr=subprocess.STDOUT,
        )
        assert os.path.isfile(other_lock_fpath)
        with open(other_lock_fpath, "rb") as f:
            assert f.read() == other_lock_bytes
        # A locked image the registry can't serve fails the check, which
        # names the command that replaces it, and that command does
        if engine_records_build_digests():
            subprocess.check_call(["docker", "rmi", "-f", image])
            check_argv = ["calkit", "check", "environment", "-n", "main"]
            result = subprocess.run(check_argv, capture_output=True, text=True)
            assert result.returncode != 0
            assert "'calkit update env -n main --lock'" in result.stderr
            subprocess.check_call(
                ["calkit", "update", "env", "-n", "main", "--lock"]
            )
            assert os.path.isfile(f".calkit/env-locks/main/{arch}.json")
    finally:
        subprocess.run(["docker", "rmi", "-f", image], capture_output=True)


def _fake_docker_host(monkeypatch: pytest.MonkeyPatch, machine: str) -> dict:
    """Stand in for a Docker host with the given ``platform.machine()``.

    Pulling an image gives the architecture it's pulled for, as Docker
    does, so what ends up locked says which one was asked for. With
    ``state["host_variant"]``, the name also holds this machine's image, as
    the containerd image store can, which is what inspecting it without a
    platform describes.
    """
    import platform

    import calkit.docker

    def identity(arch: str) -> dict:
        return {
            "RepoDigests": ["example/img@sha256:" + "a" * 64],
            "Architecture": arch,
            "Os": "linux",
            "RootFS": {"Type": "layers", "Layers": [f"sha256:{arch}-layer"]},
        }

    host_arch = calkit.environments.get_docker_arch
    state: dict = {
        "local": None,
        "pulls": [],
        "remote_asked": 0,
        "host_variant": False,
    }

    def pull(ref: str, platform: str | None = None) -> bool:
        state["pulls"].append((ref, platform))
        arch = calkit.environments.get_docker_platform_arch(platform)
        state["local"] = identity(arch or host_arch())
        return True

    def inspect(ref: str, platform: str | None = None) -> dict | None:
        if platform is None and state["host_variant"] and state["local"]:
            return identity(host_arch())
        return state["local"]

    def remote_locks(ref: str) -> dict:
        state["remote_asked"] += 1
        return {
            arch: dict(identity(arch), RepoDigests=["sha256:" + "a" * 64])
            for arch in ("amd64", "arm64")
        }

    monkeypatch.setattr(platform, "machine", lambda: machine)
    monkeypatch.setattr(calkit.docker, "ensure_ready", lambda **_: None)
    monkeypatch.setattr(calkit.docker, "inspect_image_for_lock", inspect)
    monkeypatch.setattr(calkit.docker, "pull_image_with_login", pull)
    monkeypatch.setattr(calkit.docker, "tag_image", lambda src, dst: True)
    monkeypatch.setattr(
        calkit.docker, "get_remote_image_platform_locks", remote_locks
    )
    state["identity"] = identity
    return state


@pytest.mark.parametrize(
    "machine,platform,arch,other_arch",
    [
        ("arm64", "linux/amd64", "amd64", "arm64"),
        ("x86_64", "linux/arm64/v8", "arm64", "amd64"),
    ],
)
def test_check_docker_env_locks_its_pinned_platform(
    tmp_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    machine: str,
    platform: str,
    arch: str,
    other_arch: str,
) -> None:
    from calkit.environments import docker as env_docker

    state = _fake_docker_host(monkeypatch, machine)
    assert calkit.environments.get_docker_arch() == other_arch
    env = {"kind": "docker", "image": "example/img:1", "platform": platform}
    lock_fpath = f".calkit/env-locks/main/{arch}.json"
    other_lock_fpath = f".calkit/env-locks/main/{other_arch}.json"
    # The image is the same on every machine, so its lock is too
    assert calkit.environments.get_docker_lock_arch(env) == arch
    assert calkit.environments.get_env_lock_fpath(env, "main") == lock_fpath
    assert env_docker.get_lock_archs(env) == [arch]
    # Locked from a host of the other architecture, it's still the pinned
    # platform's image that's pulled and locked, and nothing else is
    env_docker.check("main", env)
    assert state["pulls"] == [("example/img:1", platform)]
    with open(lock_fpath) as f:
        lock = json.load(f)
    assert lock["Architecture"] == arch
    assert lock["Platform"] == platform
    assert not os.path.exists(other_lock_fpath)
    assert state["remote_asked"] == 0
    with open(lock_fpath, "rb") as f:
        lock_bytes = f.read()
    # A lock for the other architecture, left from before, describes an
    # image this environment never runs, so it's removed rather than left to
    # contradict the pinned one
    with open(other_lock_fpath, "w") as f:
        json.dump(
            dict(lock, Architecture=other_arch, RootFS={"Layers": ["x"]}), f
        )
    # Reading the pinned platform's lock is what lets an image pulled by its
    # digest match it, rather than failing against the host's architecture
    state["local"] = None
    env_docker.check("main", env)
    assert state["pulls"][-1] == ("example/img@sha256:" + "a" * 64, platform)
    with open(lock_fpath, "rb") as f:
        assert f.read() == lock_bytes
    assert not os.path.exists(other_lock_fpath)
    # Checking again with the image in place changes nothing
    n_pulls = len(state["pulls"])
    env_docker.check("main", env)
    assert len(state["pulls"]) == n_pulls
    with open(lock_fpath, "rb") as f:
        assert f.read() == lock_bytes
    assert os.listdir(".calkit/env-locks/main") == [f"{arch}.json"]
    # It's the pinned platform's image that's checked against the lock, even
    # where the name also holds this machine's
    state["host_variant"] = True
    state["local"] = None
    env_docker.check("main", env)
    assert state["pulls"][-1] == ("example/img@sha256:" + "a" * 64, platform)
    n_pulls = len(state["pulls"])
    env_docker.check("main", env)
    assert len(state["pulls"]) == n_pulls
    with open(lock_fpath, "rb") as f:
        assert f.read() == lock_bytes


def test_check_docker_env_keeps_locks_without_the_pinned_platform_image(
    tmp_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import typer

    from calkit.environments import docker as env_docker

    state = _fake_docker_host(monkeypatch, "arm64")
    env = {"kind": "docker", "image": "example/img:1"}
    lock_dir = ".calkit/env-locks/main"
    # Locked, and cached, for this machine before the platform was pinned
    env_docker.check("main", env)
    os.remove(f"{lock_dir}/amd64.json")
    with open(f"{lock_dir}/arm64.json", "rb") as f:
        arm64_bytes = f.read()
    env["platform"] = "linux/amd64"
    # The cached image carries the digest the arm64 lock names, which names
    # every platform's image at once, so it's no sign the image is amd64.
    # Unable to pull the right one, the check fails rather than locking the
    # cached one as amd64's and removing the lock that describes it.
    monkeypatch.setattr(
        calkit.docker, "pull_image_with_login", lambda ref, platform: False
    )
    with pytest.raises(typer.Exit):
        env_docker.check("main", env)
    assert state["local"]["Architecture"] == "arm64"
    assert os.listdir(lock_dir) == ["arm64.json"]
    with open(f"{lock_dir}/arm64.json", "rb") as f:
        assert f.read() == arm64_bytes
    # A pinned platform's lock that records another architecture's image,
    # which an earlier version could write, isn't taken as matching the
    # cached image it describes either
    shutil.copy(f"{lock_dir}/arm64.json", f"{lock_dir}/amd64.json")
    with pytest.raises(typer.Exit):
        env_docker.check("main", env)
    assert sorted(os.listdir(lock_dir)) == ["amd64.json", "arm64.json"]
    with open(f"{lock_dir}/amd64.json", "rb") as f:
        assert f.read() == arm64_bytes


def test_check_docker_env_removes_variant_locks_when_pinned(
    tmp_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from calkit.environments import docker as env_docker

    _fake_docker_host(monkeypatch, "arm64")
    lock_dir = ".calkit/env-locks/main"
    os.makedirs(lock_dir)
    # Built for 'linux/arm64/v8' before being pinned, the variant's lock is
    # named after it, which none of the usual architectures are
    variant_lock = {
        "RepoDigests": ["sha256:" + "a" * 64],
        "Architecture": "arm64",
        "Os": "linux",
        "RootFS": {"Type": "layers", "Layers": ["sha256:arm64-layer"]},
    }
    with open(f"{lock_dir}/arm64-v8.json", "w") as f:
        json.dump(variant_lock, f)
    # Anything else in the folder isn't a lock, so it isn't Docker's to
    # remove, e.g., what an environment of another kind left under this name
    with open(f"{lock_dir}/info.json", "w") as f:
        json.dump({"kind": "slurm"}, f)
    with open(f"{lock_dir}/notes.txt", "w") as f:
        f.write("not a lock")
    env = {
        "kind": "docker",
        "image": "example/img:1",
        "platform": "linux/amd64",
    }
    env_docker.check("main", env)
    assert sorted(os.listdir(lock_dir)) == [
        "amd64.json",
        "info.json",
        "notes.txt",
    ]


def test_check_docker_env_locks_every_platform_when_unpinned(
    tmp_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from calkit.environments import docker as env_docker

    state = _fake_docker_host(monkeypatch, "arm64")
    env = {"kind": "docker", "image": "example/img:1"}
    lock_dir = ".calkit/env-locks/main"
    # Without a platform, the lock read is this machine's, and both
    # architectures in common use are locked from it
    assert calkit.environments.get_docker_lock_arch(env) == "arm64"
    assert calkit.environments.get_env_lock_fpath(env, "main") == (
        f"{lock_dir}/arm64.json"
    )
    assert env_docker.get_lock_archs(env) == ["amd64", "arm64"]
    env_docker.check("main", env)
    assert state["pulls"] == [("example/img:1", None)]
    assert state["remote_asked"] == 1
    lock_bytes = {}
    for arch in ("amd64", "arm64"):
        with open(f"{lock_dir}/{arch}.json", "rb") as f:
            lock_bytes[arch] = f.read()
        lock = json.loads(lock_bytes[arch])
        assert lock["Architecture"] == arch
        assert "Platform" not in lock
    # On the other architecture, that machine's lock is the one read, and
    # its image matches it, so nothing is pulled or rewritten
    monkeypatch.setattr("platform.machine", lambda: "x86_64")
    assert calkit.environments.get_env_lock_fpath(env, "main") == (
        f"{lock_dir}/amd64.json"
    )
    state["local"] = state["identity"]("amd64")
    n_pulls = len(state["pulls"])
    env_docker.check("main", env)
    assert len(state["pulls"]) == n_pulls
    for arch in ("amd64", "arm64"):
        with open(f"{lock_dir}/{arch}.json", "rb") as f:
            assert f.read() == lock_bytes[arch]


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="TODO: Docker daemon not available on windows-latest GHA runners",
)
@pytest.mark.needs("docker")
def test_push_sends_docker_images_to_their_registry(tmp_dir):
    container = "calkit-test-registry-push"
    registry = "localhost:5679"
    subprocess.run(["docker", "rm", "-f", container], capture_output=True)
    started = subprocess.run(
        [
            "docker",
            "run",
            "-d",
            "--name",
            container,
            "-p",
            "5679:5000",
            "registry:2",
        ],
        capture_output=True,
    )
    if started.returncode != 0:
        pytest.skip("Could not start a local registry")
    image = "calkit-push-test"
    try:
        subprocess.check_call(["calkit", "init"])
        with open("Dockerfile", "w") as f:
            f.write("FROM alpine:3.18\nRUN echo pushed > /hi.txt\n")
        subprocess.check_call(["docker", "build", "-t", image, "."])
        ck_info = calkit.load_calkit_info()
        ck_info["environments"] = {
            "main": {
                "kind": "docker",
                "path": "Dockerfile",
                "image": image,
                "registry": f"{registry}/proj",
            },
            # An environment named after someone else's image is already
            # somewhere it can be pulled back from, so it isn't pushed
            "tex": {"kind": "docker", "image": "alpine:3.18"},
        }
        calkit.save_calkit_info(ck_info)
        # Tagging an image for a registry gives it a digest under that repo
        # locally, so a push that never happened must not look like one that
        # did, or every later push is skipped
        subprocess.check_call(
            ["docker", "tag", image, f"{registry}/proj/{image}:latest"]
        )
        out = subprocess.check_output(
            ["calkit", "push", "--no-git", "--no-dvc"], text=True
        )
        assert f"Pushing image for 'main' to {registry}/proj/" in out
        assert "tex" not in out
        # Once the registry really has it, pushing again sends nothing
        out = subprocess.check_output(
            ["calkit", "push", "--no-git", "--no-dvc"], text=True
        )
        assert "Pushing image" not in out
        assert "already in the registry" in out
        # Naming a target sends only that one, so an image can go out
        # without a Git push, which is what makes it usable mid-work
        out = subprocess.check_output(["calkit", "push", "docker"], text=True)
        assert "already in the registry" in out
        assert "Pushing to Git remote" not in out
        assert "Pushing to DVC remote" not in out
        # An unknown target is a typo, not a request to push everything
        result = subprocess.run(
            ["calkit", "push", "dockre"], capture_output=True, text=True
        )
        assert result.returncode != 0
        assert "Invalid target to push" in result.stderr
        # A Git remote to push to, with everything so far already there
        subprocess.check_call(["git", "init", "--bare", "-q", "remote.git"])
        subprocess.check_call(["git", "remote", "add", "origin", "remote.git"])
        subprocess.check_call(["git", "config", "push.default", "current"])
        with open(".gitignore", "a") as f:
            f.write("remote.git/\n")
        subprocess.check_call(["calkit", "save", "-a", "-m", "Save"])
        # An image that fails to push holds back the Git push, since the
        # commit's lock would name an image nobody can pull
        ck_info = calkit.load_calkit_info()
        ck_info["environments"]["main"]["registry"] = "localhost:5999/nope"
        calkit.save_calkit_info(ck_info)
        git.Repo().git.commit(["-am", "Point at an unreachable registry"])
        result = subprocess.run(
            ["calkit", "push", "--no-dvc"], capture_output=True, text=True
        )
        assert result.returncode != 0
        assert "not pushing to Git" in result.stderr
        assert "Pushing to Git remote" not in result.stdout
        # Saving still commits, since that happens before pushing
        with open("notes.txt", "w") as f:
            f.write("hi\n")
        result = subprocess.run(
            ["calkit", "save", "notes.txt", "-m", "Notes"],
            capture_output=True,
            text=True,
        )
        assert result.returncode != 0
        assert "not pushing to Git" in result.stderr
        assert git.Repo().head.commit.message.strip() == "Notes"
        assert "Pushing to Git remote" not in result.stdout
    finally:
        subprocess.run(["docker", "rm", "-f", container], capture_output=True)
        subprocess.run(["docker", "rmi", "-f", image], capture_output=True)


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="TODO: Docker daemon not available on windows-latest GHA runners",
)
@pytest.mark.needs("docker")
def test_check_docker_env_does_not_push(tmp_dir):
    with open("Dockerfile", "w") as f:
        f.write("FROM alpine:3.18\nRUN echo unpushed > /hi.txt\n")
    argv = [
        "calkit",
        "check",
        "docker-env",
        "calkit-unpushed-test",
        "-i",
        "Dockerfile",
        "-o",
        "lock.json",
        "--registry",
        "localhost:5999/unreachable",
    ]
    try:
        out = subprocess.check_output(
            argv, text=True, stderr=subprocess.STDOUT
        )
        with open("lock.json") as f:
            lock = json.load(f)
        # Publishing an image is 'calkit push', not something that happens
        # on the way to running a stage, so an unreachable registry is not
        # even contacted here
        assert "Pushing image" not in out
        if not engine_records_build_digests():
            # This image store gives a build no digest until it's pushed. The
            # lock still describes the image; it just can't say where to pull
            # it from, which is reported rather than passed off as locked
            assert "containerd image store" in out
            assert lock["RepoDigests"] == []
            return
        # A manifest is content-addressed, so the digest this build has is
        # the one it will have once pushed. Recording it without contacting
        # the registry is what lets a clone pull rather than rebuild as soon
        # as anyone sends the image
        assert len(lock["RepoDigests"]) == 1
        assert lock["RepoDigests"][0].startswith("sha256:")
        # A lock written before digests were taken from the build has none,
        # and the image it describes is still the one here, so the digest
        # gets filled in rather than left missing until a rebuild
        lock["RepoDigests"] = []
        with open("lock.json", "w") as f:
            json.dump(lock, f, indent=4)
        subprocess.check_output(argv, text=True, stderr=subprocess.STDOUT)
        with open("lock.json") as f:
            backfilled = json.load(f)
        assert backfilled["RepoDigests"][0].startswith("sha256:")
        assert backfilled["RootFS"] == lock["RootFS"]
        # And nothing should have tagged the image for the registry, since
        # that would fake a registry digest on it
        info = json.loads(
            subprocess.check_output(
                [
                    "docker",
                    "image",
                    "inspect",
                    "calkit-unpushed-test",
                    "--format",
                    "{{json .RepoDigests}}",
                ],
                text=True,
            )
        )
        assert not [d for d in info if d.startswith("localhost:5999")]
        # Deleting an image that was never pushed leaves nothing to pull
        # the locked digest from, and a rebuild would lock a different
        # image, so the check fails, says how to fix it, and keeps the lock
        with open("lock.json", "rb") as f:
            lock_bytes = f.read()
        subprocess.check_call(["docker", "rmi", "-f", "calkit-unpushed-test"])
        result = subprocess.run(argv, capture_output=True, text=True)
        assert result.returncode != 0
        assert "locked to" in result.stderr
        assert "calkit push docker" in result.stderr
        with open("lock.json", "rb") as f:
            assert f.read() == lock_bytes
        assert (
            subprocess.run(
                ["docker", "image", "inspect", "calkit-unpushed-test"],
                capture_output=True,
            ).returncode
            != 0
        )
    finally:
        subprocess.run(
            ["docker", "rmi", "-f", "calkit-unpushed-test"],
            capture_output=True,
        )


def test_check_env_rejects_an_invalid_lock_property(tmp_dir):
    # A misspelled property is the user's mistake to fix, so it has to say
    # what was wrong and fail. It used to escape the local branch as a
    # traceback, and 'check envs' then reported the exit code in place of
    # the reason -- leaving a warning that said '1'.
    subprocess.check_call(["calkit", "init"])
    ck_info = calkit.load_calkit_info()
    ck_info["environments"] = {
        "laptop": {
            "kind": "system",
            "host": socket.gethostname(),
            "lock": ["python", "os"],
        }
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    for argv in (
        ["calkit", "check", "env", "-n", "laptop"],
        ["calkit", "check", "envs"],
    ):
        proc = subprocess.run(argv, capture_output=True, text=True)
        assert proc.returncode != 0, argv
        combined = proc.stdout + proc.stderr
        assert "Unknown system property to lock: 'python'" in combined, argv
        # The valid options are listed, since knowing the name is wrong
        # doesn't tell anyone what the right one is
        assert "python-version" in combined, argv
        assert "Traceback" not in combined, argv
    # Nothing is recorded for an environment that couldn't be locked, so a
    # stage can't depend on a half-written pin
    assert not os.path.exists(os.path.join(".calkit", "env-locks", "laptop"))


def test_check_env_stages_the_lock_it_writes(tmp_dir, monkeypatch):
    import calkit.dvc.core

    # DVC stages dvc.lock, which records the lock's hash, so the lock is
    # staged with it rather than left out of the commit
    subprocess.check_call(["calkit", "init"])
    ck_info = calkit.load_calkit_info()
    ck_info["environments"] = {"laptop": {"kind": "system", "lock": ["os"]}}
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    lock_fpath = ".calkit/env-locks/laptop/info.json"
    subprocess.check_call(["calkit", "check", "env", "-n", "laptop"])
    repo = calkit.git.get_repo()
    assert lock_fpath in repo.git.diff("--cached", "--name-only").split()
    repo.git.commit("-m", "Lock")
    # Not when the project doesn't autostage, or Calkit doesn't
    assert calkit.dvc.autostage_enabled()
    with monkeypatch.context() as m:
        m.setattr(calkit.dvc.core, "AUTOSTAGE", False)
        assert not calkit.dvc.autostage_enabled()
        assert calkit.dvc.configure_autostage() == 0
    subprocess.check_call(
        ["calkit", "dvc", "config", "core.autostage", "false"]
    )
    assert not calkit.dvc.autostage_enabled()
    ck_info["environments"]["laptop"]["lock"] = ["os", "machine"]
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    subprocess.check_call(["calkit", "check", "envs"])
    assert lock_fpath in repo.git.diff("--name-only").split()
    assert lock_fpath not in repo.git.diff("--cached", "--name-only").split()


def test_check_env_checks_system_requirements(tmp_dir):
    # A system env's requirements gate the machine it names, and are
    # checked before its lock is written, so a machine that doesn't meet
    # them never has its properties recorded as what results depend on
    subprocess.check_call(["calkit", "init"])
    ck_info = calkit.load_calkit_info()
    ck_info["environments"] = {
        "laptop": {
            "kind": "system",
            "host": socket.gethostname(),
            "requirements": [{"kind": "cpu-count", "min": 10000}],
            "lock": ["os"],
        }
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    proc = subprocess.run(
        ["calkit", "check", "env", "-n", "laptop"],
        capture_output=True,
        text=True,
    )
    assert proc.returncode != 0
    combined = proc.stdout + proc.stderr
    assert "cpu-count" in combined
    assert "Environment 'laptop'" in combined
    assert "Traceback" not in combined
    lock_fpath = os.path.join(".calkit", "env-locks", "laptop", "info.json")
    assert not os.path.exists(lock_fpath)
    # Met requirements let the check proceed to writing the lock
    ck_info["environments"]["laptop"]["requirements"] = [
        {"kind": "cpu-count", "min": 1}
    ]
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    subprocess.check_call(["calkit", "check", "env", "-n", "laptop"])
    assert os.path.exists(lock_fpath)


def test_check_envs_preloads_env_vars(tmp_dir, monkeypatch):
    # Verify that `calkit check envs` loads .env and calkit.yaml env_vars
    # before checking environments, so env-var-gated checks see them.
    # The environment uses $CALKIT_VAR as its path so the check fails if
    # the env var isn't preloaded before check_environment is called.
    subprocess.check_call(["calkit", "init"])
    with open(".env", "w") as f:
        f.write("DOT_ENV_VAR=from_dotenv\n")
    ck_info = calkit.load_calkit_info()
    # CALKIT_VAR holds the requirements file path; it is set via env_vars so
    # check envs must preload it before the venv check can resolve $CALKIT_VAR
    ck_info["env_vars"] = {"CALKIT_VAR": "requirements.txt"}
    ck_info["environments"] = {
        "test-env": {
            "kind": "uv-venv",
            "path": "$CALKIT_VAR",
            "prefix": ".venv",
            "python": "3.13",
        }
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    with open("requirements.txt", "w") as f:
        f.write("requests\n")
    # Ensure vars are NOT already in the environment so only preloading sets them
    monkeypatch.delenv("DOT_ENV_VAR", raising=False)
    monkeypatch.delenv("CALKIT_VAR", raising=False)
    # Should succeed: check envs preloads CALKIT_VAR → path resolves to
    # requirements.txt; without preloading $CALKIT_VAR would not resolve
    subprocess.check_call(["calkit", "check", "envs"])


def test_check_envs_locks_inline_scripts(tmp_dir):
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "pipeline": {
                    "stages": {
                        name: {
                            "kind": "python-script",
                            "script_path": f"{name}.py",
                        }
                        for name in ["ok", "bad"]
                    }
                }
            },
            f,
        )
    with open("ok.py", "w") as f:
        f.write(
            '# /// script\n# requires-python = ">=3.12"\n'
            "# dependencies = []\n# ///\n"
        )
    with open("bad.py", "w") as f:
        f.write("print('no block')\n")
    # One at a time, by path, as a failed check says to
    assert subprocess.call(["calkit", "check", "env", "-n", "ok.py"]) == 0
    assert os.path.isfile("ok.py.lock")
    res = subprocess.run(
        ["calkit", "check", "env", "-n", "bad.py"],
        capture_output=True,
        text=True,
    )
    assert res.returncode != 0
    assert "'# /// script' block" in res.stderr + res.stdout
    # All together, with no environments defined
    os.remove("ok.py.lock")
    res = subprocess.run(
        ["calkit", "check", "envs"], capture_output=True, text=True
    )
    assert res.returncode != 0
    assert "Checking environment: 'ok.py'" in res.stdout
    assert "bad.py" in res.stderr + res.stdout
    assert os.path.isfile("ok.py.lock")


def _project() -> None:
    """A project whose paper cites one computed value and types another."""
    subprocess.check_call(["calkit", "init"])
    with open("results.json", "w") as f:
        json.dump({"DragCoefficient": 0.42, "LiftCoefficient": 1.23}, f)
    with open("compute.py", "w") as f:
        f.write("print(1)\n")
    ck_info = calkit.load_calkit_info()
    ck_info["environments"] = {
        "py": {"kind": "uv-venv", "path": "reqs.txt", "python": "3.13"}
    }
    with open("reqs.txt", "w") as f:
        f.write("polars\n")
    # The Calkit-native way to get a value onto the page: a stage computes
    # it, a json-to-latex stage turns the results file into commands, and
    # the document refers to it by key
    ck_info["pipeline"] = {
        "stages": {
            "compute": {
                "kind": "python-script",
                "environment": "py",
                "script_path": "compute.py",
                "outputs": [{"path": "results.json", "storage": "git"}],
            },
            "results-latex": {
                "kind": "json-to-latex",
                "command_name": "result",
                "inputs": ["results.json"],
                "outputs": [{"path": "results.tex", "storage": "git"}],
            },
            "build-paper": {
                "kind": "latex",
                "environment": "py",
                "target_path": "main.tex",
            },
        }
    }
    ck_info["publications"] = [
        {"title": "My Paper", "path": "main.tex", "kind": "journal-article"}
    ]
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    with open("main.tex", "w") as f:
        f.write(
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "\\input{results}\n"
            "A value read from the pipeline: \\result[DragCoefficient].\n"
            "The same value typed by hand: 0.42.\n"
            "A value with nothing behind it: 3.14.\n"
            "\\ckfigure[width=0.75\\textwidth]{f.pdf}\n"
            "\\end{document}\n"
        )
    # The check reads the compiled pipeline, which is where the commands
    # that identify a from-json stage live
    calkit.pipeline.to_dvc(ck_info=ck_info, write=True)


def test_check_repro_literals(tmp_dir):
    _project()
    result = subprocess.run(
        ["calkit", "check", "repro"], capture_output=True, text=True
    )
    # A retyped value is the one finding that fails the check
    assert result.returncode == 1
    # 0.42 is computed by the pipeline and typed into the document anyway:
    # right today, wrong the next time that stage runs. That is the copy
    # and paste worth catching, and it counts against the project.
    assert "Values typed out rather than read from the pipeline: 1" in (
        result.stdout
    )
    # 3.14 has nothing behind it, which is worth a look but is not a
    # defect: most numbers in a paper are not results
    assert "Numbers with nothing recorded behind them: 1" in result.stdout
    assert "worth a look" in result.stdout
    # The summary stays a summary and points at the findings
    assert "3.14" not in result.stdout
    assert "0.42" not in result.stdout
    # The mark itself is whatever the console can encode---a Windows one
    # cannot encode a cross---so the line is checked without it
    assert (
        "Values typed out rather than read from the pipeline: 1"
        in result.stdout
    )
    assert "[-c retyped]" in result.stdout
    assert "[-c numbers]" in result.stdout
    assert "calkit check repro -c retyped" in result.stdout
    out = subprocess.run(
        ["calkit", "check", "repro", "-c", "retyped"],
        capture_output=True,
        text=True,
    ).stdout
    assert "0.42" in out
    assert "results.json:DragCoefficient" in out
    assert "main.tex:5" in out
    numbers = subprocess.run(
        ["calkit", "check", "repro", "-c", "numbers"],
        capture_output=True,
        text=True,
    )
    # Asking for advice does not make the defect go away
    assert numbers.returncode == 1
    out = numbers.stdout
    assert "3.14" in out
    assert "0.42" not in out
    # Both detail views say what they do not catch, since a check offered
    # as guidance is only useful if its blind spots are known
    assert "What this does not catch" in out
    retyped = subprocess.run(
        ["calkit", "check", "repro", "-c", "retyped"],
        capture_output=True,
        text=True,
    ).stdout
    assert "What this does not catch" in retyped
    # A figure width is layout, not a result, whether the macro is
    # LaTeX's or Calkit's
    assert "0.75" not in out
    result_json = subprocess.run(
        ["calkit", "check", "repro", "--json"], capture_output=True, text=True
    )
    assert result_json.returncode == 1
    parsed = json.loads(result_json.stdout)
    assert [f["value"] for f in parsed["retyped_values"]] == ["0.42"]
    assert parsed["retyped_values"][0]["source"] == (
        "results.json:DragCoefficient"
    )
    assert [f["value"] for f in parsed["unattributed_numbers"]] == ["3.14"]
    # A category with nothing behind it says so rather than printing an
    # empty table, and one that isn't a category is an error
    out = subprocess.run(
        ["calkit", "check", "repro", "-c", "provenance"],
        capture_output=True,
        text=True,
    ).stdout
    assert "provenance: nothing to report" in out
    bad = subprocess.run(
        ["calkit", "check", "repro", "-c", "nope"],
        capture_output=True,
        text=True,
    )
    assert bad.returncode != 0
    assert "Invalid category" in bad.stderr
    # A stage that names a nested key puts that value within the
    # document's reach, so typing it is the same copy and paste. Reading
    # only the top level would miss exactly what the stage exposed.
    with open("results.json", "w") as f:
        json.dump(
            {
                "DragCoefficient": 0.42,
                "cases": {"a": {"cp": 0.7321}},
                # Named by no key, so the document has no command for it
                "NotExposed": 0.6194,
            },
            f,
        )
    ck_info = calkit.load_calkit_info()
    ck_info["pipeline"]["stages"]["results-latex"]["keys"] = [
        "DragCoefficient",
        "cases.a.cp",
    ]
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    with open("main.tex", "a") as f:
        f.write("A nested value typed by hand: 0.7321.\n")
        f.write("A value the stage does not expose: 0.6194.\n")
    out = subprocess.run(
        ["calkit", "check", "repro", "--json"], capture_output=True, text=True
    ).stdout
    retyped_values = {
        f["value"]: f["source"] for f in json.loads(out)["retyped_values"]
    }
    assert retyped_values.get("0.7321") == "results.json:cases.a.cp"
    # Once a stage names its keys, what it does not name is out of the
    # document's reach: reporting it would ask for a command that was
    # never generated. It is still a result-like number with nothing
    # recorded behind it, which is the weaker list
    assert "0.6194" not in retyped_values
    assert "0.6194" in {
        f["value"] for f in json.loads(out)["unattributed_numbers"]
    }
    # The file a json-to-latex stage writes is full of the very numbers
    # the check looks for, and reporting them would flag the fix itself
    with open("results.tex", "w") as f:
        f.write("\\newcommand\\result[1][all]{0.42 1.23 9.99}\n")
    out = subprocess.run(
        ["calkit", "check", "repro", "--json"], capture_output=True, text=True
    ).stdout
    parsed = json.loads(out)
    assert sorted(f["value"] for f in parsed["retyped_values"]) == [
        "0.42",
        "0.7321",
    ]
    # 0.6194 stays in the weaker list: the stage reads its file but does
    # not name that key, so the document cannot reference it
    assert [f["value"] for f in parsed["unattributed_numbers"]] == [
        "3.14",
        "0.6194",
    ]


def test_check_questions(tmp_dir):
    import json

    def show(*args: str) -> str:
        # With stderr, where a warning goes so the Markdown stays clean
        proc = subprocess.run(
            ["calkit", "show", "q", "1", *args],
            capture_output=True,
            text=True,
            check=True,
        )
        return proc.stdout + proc.stderr

    subprocess.check_call(["calkit", "init"])
    os.makedirs("results")
    with open("results/findings.json", "w") as f:
        json.dump({"n_top": 8}, f)
    ck_info = calkit.load_calkit_info()
    ck_info["questions"] = [
        {
            "question": "Do the top structures use the rectifier?",
            "answer": "{n_top} of eight do.",
            "evidence": [
                {
                    "kind": "value",
                    "path": "results/findings.json",
                    "key": "n_top",
                }
            ],
        }
    ]
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    subprocess.check_call(["git", "add", "-A"])
    subprocess.check_call(["git", "commit", "-q", "-m", "Answer"])
    # No stage computes the value, so it is a magic number and fails
    proc = subprocess.run(
        ["calkit", "check", "questions"], capture_output=True, text=True
    )
    assert proc.returncode != 0
    assert "no pipeline stage computes this value" in proc.stdout
    # Another project computed it, which is traceable
    ck_info["datasets"] = [
        {
            "path": "results/findings.json",
            "imported_from": {"project": "someone/else"},
        }
    ]
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    subprocess.check_call(["git", "commit", "-q", "-am", "Import it"])
    out = subprocess.check_output(["calkit", "check", "questions"], text=True)
    assert "Answers backed by current evidence: 1/1" in out
    # Showing renders the placeholder from the results file
    assert "**Answer:** 8 of eight do." in show()
    assert "**Answer:** {n_top} of eight do." in show("--raw")
    # The pipeline changes the number in a later commit: the report says
    # what it was and when, without failing -- the sentence around a number
    # can still be true -- and the listing already shows 0
    with open("results/findings.json", "w") as f:
        json.dump({"n_top": 0}, f)
    subprocess.check_call(["git", "commit", "-q", "-am", "Re-run"])
    proc = subprocess.run(
        ["calkit", "check", "questions"], capture_output=True, text=True
    )
    assert proc.returncode == 0
    assert "n_top was 8 at" in proc.stdout
    assert "changed after the answer was written: 1" in proc.stdout
    proc = subprocess.run(
        ["calkit", "check", "questions", "--json"],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0
    report = json.loads(proc.stdout)["questions"][0]
    assert report["status"] == "ok"
    assert report["evidence"][0]["status"] == "changed"
    # Citing a Git ref that isn't there is a failure: nothing backs the
    # answer until it's pushed or fixed
    ck_info = calkit.load_calkit_info()
    ck_info["questions"][0]["evidence"][0]["git_ref"] = "exp/never-pushed"
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    proc = subprocess.run(
        ["calkit", "check", "questions", "--json"],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 1
    assert json.loads(proc.stdout)["questions"][0]["status"] == "missing"
    ck_info["questions"][0]["evidence"][0].pop("git_ref")
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    # Status summarizes the questions, with the detail left to this check
    out = subprocess.check_output(["calkit", "status", "--json"], text=True)
    assert json.loads(out)["questions"]["questions"][0]["index"] == 1
    out = subprocess.check_output(
        ["calkit", "status", "-c", "questions"], text=True
    )
    assert "1 question, all answered with current evidence" in out
    assert "**Answer:** 0 of eight do." in show()
    # Reviewing the answer is an edit to the question, which clears the
    # note about the value having moved
    ck_info = calkit.load_calkit_info()
    ck_info["questions"][0]["notes"] = "Reread against the new value."
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    subprocess.check_call(["git", "commit", "-q", "-am", "Review"])
    out = subprocess.check_output(["calkit", "check", "questions"], text=True)
    assert "changed after the answer was written" not in out
    # A console that cannot encode a check mark gets a '?' rather than a
    # UnicodeEncodeError, which on Windows would kill the command with no
    # output at all
    env = dict(os.environ, PYTHONIOENCODING="cp1252")
    out = subprocess.check_output(
        ["calkit", "check", "questions"], text=True, env=env
    )
    assert "Answers backed by current evidence: 1/1" in out
    assert "\u2705" not in out
    # The check can be pointed at a project somewhere else
    os.makedirs("elsewhere")
    out = subprocess.check_output(
        ["calkit", "check", "questions", "--wdir", ".."],
        text=True,
        cwd="elsewhere",
    )
    assert "Questions answered: 1/1" in out
    # A placeholder that names nothing renders as written, which looks
    # like text somebody meant literally, so showing it says so
    ck_info = calkit.load_calkit_info()
    ck_info["questions"][0]["answer"] = "It is {missing} of them."
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    out = show()
    assert "could not be filled" in out
    assert "It is {missing} of them." in out
    # A conditional answer is shown as the branch that holds, and one with
    # no branch holding is shown as written, with the same warning
    ck_info["questions"][0]["answer"] = {
        "if n_top > 4": "Most do.",
        "else": "{n_top} do.",
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    out = show()
    assert "**Answer:** 0 do." in out
    assert "could not be filled" not in out
    del ck_info["questions"][0]["answer"]["else"]
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    out = show()
    assert "could not be filled" in out
    assert "- **if** `n_top > 4`: Most do." in out
    # A project with no questions says so rather than printing nothing
    os.remove("calkit.yaml")
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump({}, f)
    out = subprocess.check_output(["calkit", "check", "questions"], text=True)
    assert "No questions defined." in out


def test_check_switch_env(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    ck_info = {
        "environments": {
            "pick": {
                "kind": "switch",
                "switch": [{"use": "here"}],
                "lock": ["os"],
            },
            "never": {
                "kind": "switch",
                "switch": [
                    {
                        "when": [{"app_exists": "calkit-test-no-such-app"}],
                        "use": "here",
                    }
                ],
            },
            "here": {"kind": "system"},
        }
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    # Checking a switch writes its lock and checks what it picks here
    res = subprocess.run(
        ["calkit", "check", "env", "-n", "pick", "--verbose"],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr
    assert "picks 'here' here" in res.stdout
    assert os.path.isfile(".calkit/env-locks/pick/switch.json")
    with open(".calkit/env-locks/pick/info.json") as f:
        assert json.load(f) == {"os": calkit.get_system_info()["os"]}
    # One that picks nothing warns rather than failing
    res = subprocess.run(
        ["calkit", "check", "env", "-n", "never"],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0
    assert "picks no environment" in res.stdout + res.stderr
    # Until a stage has run with a switch, every option's machine lock is
    # part of its lock, even one written after compiling wrote the lock
    envs = ck_info["environments"]
    envs["a"] = {"kind": "system", "lock": ["os"]}
    envs["b"] = {"kind": "system", "lock": ["machine"]}
    envs["two"] = {
        "kind": "switch",
        "switch": [
            {"when": [{"env_var_set": "CK_TEST_NO_SUCH_VAR"}], "use": "b"},
            {"use": "a"},
        ],
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    switch_lock = calkit.environments.write_switch_env_lock("two", envs)
    calkit.environments.write_system_env_lock(env_name="a", env=envs["a"])
    subprocess.check_call(["calkit", "check", "env", "-n", "two"])
    with open(switch_lock) as f:
        assert set(json.load(f)["machine_locks"]) == {"a"}
    # After that, one first written is a machine taking up its option
    with open("dvc.lock", "w") as f:
        f.write(f"deps:\n- path: {switch_lock}\n")
    calkit.environments.write_system_env_lock(env_name="b", env=envs["b"])
    subprocess.check_call(["calkit", "check", "env", "-n", "two"])
    with open(switch_lock) as f:
        assert set(json.load(f)["machine_locks"]) == {"a"}


def test_check_pixi_env(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    os.makedirs("env")
    with open("env/pixi.toml", "w") as f:
        f.write(
            "[workspace]\n"
            'name = "test"\n'
            'channels = ["conda-forge"]\n'
            'platforms = ["linux-64", "osx-64", "osx-arm64", "win-64"]\n'
            "[feature.extra.dependencies]\n"
            "[environments]\n"
            'named = ["extra"]\n'
        )
    env = {"kind": "pixi", "path": "env/pixi.toml"}
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump({"environments": {"px": env}}, f)
    # Without a name, pixi installs the manifest's default env
    subprocess.check_call(["calkit", "check", "env", "-n", "px"])
    assert os.listdir("env/.pixi/envs") == ["default"]
    # With one, it installs that env, as stages run it
    shutil.rmtree("env/.pixi")
    env["name"] = "named"
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump({"environments": {"px": env}}, f)
    subprocess.check_call(["calkit", "check", "env", "-n", "px"])
    assert os.listdir("env/.pixi/envs") == ["named"]


def test_check_stage_runs(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    ck_info = {
        "pipeline": {
            "stages": {
                name: {
                    "kind": "shell-command",
                    "command": f"echo {name} > {name}.txt",
                    "environment": "_system",
                    "outputs": [{"path": f"{name}.txt", "storage": "git"}],
                }
                for name in ["a", "b"]
            }
        }
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    check = ["calkit", "check", "stage-runs"]
    subprocess.check_call(["calkit", "run"])
    # Each run records what dvc.lock then said about the stage, with the
    # commit it started from
    with open(calkit.STAGE_RUNS_FPATH) as f:
        stage_runs = json.load(f)
    lock = calkit.dvc.read_lock_stages()
    assert stage_runs["a"]["dvc_lock_hash"] == calkit.dvc.stage_lock_hash(
        lock["a"]
    )
    assert stage_runs["a"]["dvc_lock_hash"].startswith("sha256:")
    assert stage_runs["a"]["git_rev"] == git.Repo().head.commit.hexsha
    assert stage_runs["a"]["git_dirty"]
    subprocess.check_call(check)
    # An output edited and committed to dvc.lock without running the stage
    # doesn't match
    with open("a.txt", "w") as f:
        f.write("edited\n")
    subprocess.check_call(["dvc", "commit", "-f", "-q", "a"])
    res = subprocess.run(check, capture_output=True, text=True)
    assert res.returncode != 0
    assert "Stage 'a' has changed in dvc.lock" in res.stdout
    assert "'b'" not in res.stdout
    # Nor does a stage with no recorded run, e.g., run outside Calkit
    with open(calkit.STAGE_RUNS_FPATH) as f:
        stage_runs = json.load(f)
    del stage_runs["b"]
    with open(calkit.STAGE_RUNS_FPATH, "w") as f:
        json.dump(stage_runs, f)
    res = subprocess.run(check, capture_output=True, text=True)
    assert "Stage 'b' has no recorded run" in res.stdout
    # Rerunning them records them again
    subprocess.check_call(["calkit", "run", "--force"])
    subprocess.check_call(check)
    # A frozen stage's committed output, e.g., model weights trained
    # elsewhere, gets an entry DVC writes on verifying it, not a run, so
    # it isn't checked against one
    with open("f.txt", "w") as f:
        f.write("trained elsewhere\n")
    ck_info["pipeline"]["stages"]["f"] = {
        "kind": "shell-command",
        "command": "echo f > f.txt",
        "environment": "_system",
        "inputs": [{"from_stage_outputs": "a"}],
        "outputs": [{"path": "f.txt", "storage": "git"}],
        "frozen": True,
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    subprocess.check_call(["calkit", "run"])
    assert "f" in calkit.dvc.read_lock_stages()
    assert "f" not in calkit.read_stage_runs()
    with open("f.txt") as f:
        assert f.read() == "trained elsewhere\n"
    subprocess.check_call(check)
    # Forcing all stages leaves it alone, but naming it runs it,
    subprocess.check_call(["calkit", "run", "--force"])
    with open("f.txt") as f:
        assert f.read() == "trained elsewhere\n"
    # without rerunning what it depends on, which is up to date
    a_run = calkit.read_stage_runs()["a"]
    subprocess.check_call(["calkit", "run", "--force", "f"])
    with open("f.txt") as f:
        assert f.read() == "f\n"
    assert "f" in calkit.read_stage_runs()
    assert calkit.read_stage_runs()["a"] == a_run
    subprocess.check_call(check)
    # An iterated one whose items compile to stages of their own is skipped
    # the same way
    for name in ["x", "y"]:
        with open(f"f-{name}.txt", "w") as f:
            f.write("trained elsewhere\n")
        with open(f"f-{name}-outputs.txt", "w") as f:
            f.write(f"f-{name}.txt\n")
    ck_info["pipeline"]["stages"]["f"] = {
        "kind": "shell-command",
        "command": "echo f > f-{n}.txt",
        "environment": "_system",
        "iterate_over": [{"arg_name": "n", "values": ["x", "y"]}],
        "outputs": [{"kind": "list-file", "path": "f-{n}-outputs.txt"}],
        "frozen": True,
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    subprocess.check_call(["calkit", "run"])
    assert "f[x]" in calkit.dvc.read_lock_stages()
    assert "f[x]" not in calkit.read_stage_runs()
    subprocess.check_call(check)
    del ck_info["pipeline"]["stages"]["f"]
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    # A subproject's runs are kept beside its dvc.lock under their names
    # there, so it is the same record whichever directory ran them
    os.makedirs("sub")
    with open(os.path.join("sub", "calkit.yaml"), "w") as f:
        calkit.ryaml.dump(
            {
                "pipeline": {
                    "stages": {
                        "c": {
                            "kind": "shell-command",
                            "command": "echo c > c.txt",
                            "environment": "_system",
                            "outputs": [{"path": "c.txt", "storage": "git"}],
                        }
                    }
                }
            },
            f,
        )
    ck_info["subprojects"] = [{"path": "sub"}]
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    subprocess.check_call(["calkit", "run"])
    sub_runs = calkit.read_stage_runs("sub")
    assert list(sub_runs) == ["c"]
    assert "sub/dvc.yaml:c" not in calkit.read_stage_runs()
    subprocess.check_call(check)
    subprocess.check_call(check, cwd="sub")
    # Edited in the subproject, it's caught from the parent too
    with open(os.path.join("sub", "c.txt"), "w") as f:
        f.write("edited\n")
    subprocess.check_call(["dvc", "commit", "-f", "-q", "sub/dvc.yaml:c"])
    res = subprocess.run(check, capture_output=True, text=True)
    assert "Stage 'sub/dvc.yaml:c' has changed in dvc.lock" in res.stdout
    subprocess.check_call(["calkit", "run", "--force", "sub/dvc.yaml:c"])
    subprocess.check_call(check)
    # A record the parent kept under the subproject stage's name there, as
    # it used to, still counts, and moves to the subproject when rerun. It's
    # named as on Windows, which a run elsewhere must recognize too.
    stage_runs = calkit.read_stage_runs()
    stage_runs["sub\\dvc.yaml:c"] = calkit.read_stage_runs("sub")["c"]
    with open(calkit.STAGE_RUNS_FPATH, "w") as f:
        json.dump(stage_runs, f)
    os.remove(os.path.join("sub", calkit.STAGE_RUNS_FPATH))
    subprocess.check_call(check)
    subprocess.check_call(["calkit", "run", "--force", "sub/dvc.yaml:c"])
    assert not any("dvc.yaml" in k for k in calkit.read_stage_runs())
    assert list(calkit.read_stage_runs("sub")) == ["c"]
    subprocess.check_call(check)
    staged = subprocess.check_output(
        ["git", "diff", "--cached", "--name-only"], text=True
    )
    assert "sub/.calkit/stage-runs.json" in staged.splitlines()
    # When both records exist, one matching is enough: here the
    # subproject's is stale and the parent's is not
    sub_runs = calkit.read_stage_runs("sub")
    stage_runs = calkit.read_stage_runs()
    stage_runs["sub/dvc.yaml:c"] = dict(sub_runs["c"])
    sub_runs["c"]["dvc_lock_hash"] = "sha256:stale"
    with open(calkit.STAGE_RUNS_FPATH, "w") as f:
        json.dump(stage_runs, f)
    with open(os.path.join("sub", calkit.STAGE_RUNS_FPATH), "w") as f:
        json.dump(sub_runs, f)
    subprocess.check_call(check)
    # A dvc.yaml that isn't a declared subproject is run and checked the
    # same way
    os.makedirs("tools")
    with open(os.path.join("tools", "dvc.yaml"), "w") as f:
        calkit.ryaml.dump(
            {"stages": {"t": {"cmd": "echo t > t.txt", "outs": ["t.txt"]}}},
            f,
        )
    subprocess.check_call(["calkit", "run"])
    assert list(calkit.read_stage_runs("tools")) == ["t"]
    subprocess.check_call(check)
    with open(os.path.join("tools", "t.txt"), "w") as f:
        f.write("edited\n")
    subprocess.check_call(["dvc", "commit", "-f", "-q", "tools/dvc.yaml:t"])
    res = subprocess.run(check, capture_output=True, text=True)
    assert "Stage 'tools/dvc.yaml:t' has changed in dvc.lock" in res.stdout
    subprocess.check_call(["calkit", "run", "--force", "tools/dvc.yaml:t"])
    # Like DVC, it ignores the entries of stages no longer in the pipeline,
    # each foreach item by its own name, and still checks the rest
    with open(os.path.join("tools", "dvc.yaml"), "w") as f:
        calkit.ryaml.dump(
            {
                "stages": {
                    "t": {"cmd": "echo t > t.txt", "outs": ["t.txt"]},
                    "f": {
                        "foreach": ["x", "y"],
                        "do": {"cmd": "echo ${item} > ${item}.txt"},
                    },
                }
            },
            f,
        )
    subprocess.check_call(["calkit", "run"])
    subprocess.check_call(check)
    with open(os.path.join("tools", "dvc.yaml")) as f:
        tools_dvc_yaml = calkit.ryaml.load(f)
    tools_dvc_yaml["stages"]["f"]["foreach"] = ["x"]
    with open(os.path.join("tools", "dvc.yaml"), "w") as f:
        calkit.ryaml.dump(tools_dvc_yaml, f)
    ck_info["pipeline"]["stages"].pop("b")
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    subprocess.check_call(["calkit", "status"])
    assert "b" in calkit.dvc.read_lock_stages()
    assert "f@y" in calkit.dvc.read_lock_stages("tools")
    stage_runs = calkit.read_stage_runs()
    del stage_runs["b"]
    with open(calkit.STAGE_RUNS_FPATH, "w") as f:
        json.dump(stage_runs, f)
    tools_runs = calkit.read_stage_runs("tools")
    del tools_runs["f@x"], tools_runs["f@y"]
    with open(os.path.join("tools", calkit.STAGE_RUNS_FPATH), "w") as f:
        json.dump(tools_runs, f)
    res = subprocess.run(check, capture_output=True, text=True)
    assert res.returncode != 0
    assert "Stage 'tools/dvc.yaml:f@x' has no recorded run" in res.stdout
    assert "f@y" not in res.stdout
    assert "'b'" not in res.stdout
    subprocess.check_call(["calkit", "run", "--force", "tools/dvc.yaml:f@x"])
    subprocess.check_call(check)
    # One inside a DVC repo of its own isn't, since its wrapper stage runs
    # it without recording its stages
    os.makedirs(os.path.join("iso", ".dvc"))
    os.makedirs(os.path.join("iso", "inner"))
    for fname, content in [
        ("dvc.yaml", {"stages": {"i": {"cmd": "true"}}}),
        ("dvc.lock", {"schema": "2.0", "stages": {"i": {"cmd": "true"}}}),
    ]:
        with open(os.path.join("iso", "inner", fname), "w") as f:
            calkit.ryaml.dump(content, f)
    res = subprocess.run(check, capture_output=True, text=True)
    assert res.returncode == 0, res.stdout
    assert "iso" not in res.stdout


def test_check_env_rebuilds(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    with open("requirements.txt", "w") as f:
        f.write("idna\n")
    with open("local.txt", "w") as f:
        f.write("one\n")
    ck_info: dict = {
        "environments": {
            "py": {
                "kind": "uv-venv",
                "path": "requirements.txt",
                "prefix": ".venv",
                "inputs": ["local.txt"],
            },
        }
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    check = ["calkit", "check", "env", "-n", "py"]
    subprocess.check_call(check)
    marker = os.path.join(".venv", "marker")
    # Checking again reuses what was built
    open(marker, "w").close()
    subprocess.check_call(check)
    assert os.path.isfile(marker)
    # --force rebuilds it from scratch
    subprocess.check_call(check + ["--force"])
    assert not os.path.isfile(marker)
    assert os.path.isdir(".venv")
    # So does an input changing
    open(marker, "w").close()
    with open("local.txt", "w") as f:
        f.write("two\n")
    subprocess.check_call(check)
    assert not os.path.isfile(marker)
    # An input outside the project is refused
    ck_info["environments"]["py"]["inputs"] = ["../outside.txt"]
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    res = subprocess.run(check, capture_output=True, text=True)
    assert res.returncode != 0
    # A switch's own inputs rebuild what it picks
    ck_info["environments"]["py"]["inputs"] = []
    ck_info["environments"]["sw"] = {
        "kind": "switch",
        "switch": [{"use": "py"}],
        "inputs": ["local.txt"],
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    check_switch = ["calkit", "check", "env", "-n", "sw"]
    subprocess.check_call(check_switch)
    open(marker, "w").close()
    subprocess.check_call(check_switch)
    assert os.path.isfile(marker)
    with open("local.txt", "w") as f:
        f.write("three\n")
    subprocess.check_call(check_switch)
    assert not os.path.isfile(marker)
    # An renv env's library is what a rebuild removes
    library = os.path.join("r", "renv", "library")
    os.makedirs(library)
    envs = {"r": {"kind": "renv", "path": "r/DESCRIPTION"}}
    assert calkit.environments.remove_built_env("r", envs) == library
    assert not os.path.exists(library)


def test_check_env_locks_every_venv_platform(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    with open("requirements.txt", "w") as f:
        f.write("idna\n")
    ck_info = {
        "environments": {
            "plain": {
                "kind": "venv",
                "path": "requirements.txt",
                "prefix": ".venv",
            },
        }
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    subprocess.check_call(["calkit", "check", "env", "-n", "plain"])
    lock_dir = os.path.join(".calkit", "env-locks", "plain")
    # With uv available, a plain venv is locked for other platforms too, so
    # another machine reads its lock as current rather than relocking
    locks = os.listdir(lock_dir)
    assert len(locks) > 1
    # Without a declared Python, so machines with different ones agree
    recorded = calkit.environments.read_env_spec_hash(
        os.path.join(lock_dir, locks[0])
    )
    assert recorded == calkit.environments.env_spec_hash("requirements.txt")
    # A matching lock with no record, e.g., from before records were kept, is
    # adopted without relocking other platforms
    here = calkit.environments.core._conda_venv_platform() + ".txt"
    sibling = os.path.join(lock_dir, next(f for f in locks if f != here))
    os.remove(sibling)
    os.remove(calkit.environments.ENV_SPEC_HASHES_FPATH)
    subprocess.check_call(["calkit", "check", "env", "-n", "plain"])
    assert calkit.environments.read_env_spec_hash(sibling) == recorded
    assert not os.path.isfile(sibling)
    # A changed spec relocks every platform together
    with open("requirements.txt", "a") as f:
        f.write("certifi\n")
    subprocess.check_call(["calkit", "check", "env", "-n", "plain"])
    assert sorted(os.listdir(lock_dir)) == sorted(locks)
    for fname in locks:
        with open(os.path.join(lock_dir, fname)) as f:
            assert "certifi==" in f.read()


def test_check_storage(tmp_dir):
    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], text=True)

    def check(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["calkit", "check", "storage", *args],
            capture_output=True,
            text=True,
        )

    subprocess.check_call(["calkit", "init"])
    ck_info = calkit.load_calkit_info()
    ck_info["pipeline"] = {
        "stages": {
            "make": {
                "kind": "shell-command",
                "environment": "_system",
                "command": "echo hi > out.txt && echo yo > kept.txt",
                "outputs": ["out.txt", {"path": "kept.txt", "storage": "git"}],
            }
        }
    }
    calkit.save_calkit_info(ck_info)
    for path in ["data.csv", "other.csv"]:
        with open(path, "w") as f:
            f.write("a,b\n")
        subprocess.check_call(["calkit", "add", "--to", "dvc", path])
    subprocess.check_call(["calkit", "run"])
    git("add", "-A")
    git("commit", "-qm", "Set up")
    result = check()
    assert result.returncode == 0, result.stderr
    assert "stored where" in result.stdout
    # An output and a file tracked twice, a Git-stored output that's
    # ignored, and a file tracked twice that differs from its .dvc file
    git("add", "-f", "out.txt", "data.csv")
    git("rm", "-q", "--cached", "kept.txt")
    with open(".gitignore", "a") as f:
        f.write("/kept.txt\n")
    with open("other.csv", "a") as f:
        f.write("1,2\n")
    git("add", "-f", "other.csv")
    git("commit", "-qam", "Break storage")
    result = check()
    assert result.returncode != 0
    for path in ["out.txt", "data.csv", "kept.txt", "other.csv"]:
        assert path in result.stdout
    result = check("--json")
    assert result.returncode != 0
    assert len(json.loads(result.stdout)) == 4
    assert check("--json", "--fix").returncode != 0
    # Each is fixed but the one that's unclear, which fails the check, and
    # the .gitignore that fixing changes is staged with the rest
    result = check("--fix")
    assert result.returncode != 0
    assert "other.csv" in result.stdout
    assert not git("ls-files", "--", "out.txt", "data.csv").strip()
    assert git("check-ignore", "out.txt", "data.csv").split() == [
        "out.txt",
        "data.csv",
    ]
    assert git("ls-files", "--", "kept.txt").strip() == "kept.txt"
    assert ".gitignore" in git("diff", "--cached", "--name-only").split()
    assert ".gitignore" not in git("diff", "--name-only").split()
    assert "up to date" in subprocess.check_output(
        ["dvc", "status", "make"], text=True
    )
    # Which is left to the user
    subprocess.check_call(
        ["calkit", "update", "path-storage", "other.csv", "--to", "dvc"]
    )
    result = check()
    assert result.returncode == 0, result.stderr
    # An output that's tracked twice from a stage that's out of date is
    # taken out of Git, but left for the stage to record
    git("add", "-f", "out.txt")
    ck_info["pipeline"]["stages"]["make"]["command"] += " && echo"
    calkit.save_calkit_info(ck_info)
    result = check("--fix")
    assert result.returncode == 0, result.stderr
    assert "Run 'make'" in result.stdout
    assert not git("ls-files", "--", "out.txt").strip()
    # An output ignored as a whole, with a file in it another rule ignores,
    # is fixed in one pass
    ck_info["pipeline"]["stages"]["whole"] = {
        "kind": "shell-command",
        "environment": "_system",
        "command": "mkdir -p whole && echo w > whole/w.txt "
        "&& echo l > whole/run.log",
        "outputs": [{"path": "whole", "storage": "git"}],
    }
    calkit.save_calkit_info(ck_info)
    subprocess.check_call(["calkit", "run", "whole"])
    git("rm", "-r", "-q", "--cached", "whole")
    with open(".gitignore", "a") as f:
        f.write("\n/whole/\n*.log\n")
    (problem,) = [p for p in json.loads(check("--json").stdout)]
    assert problem["kind"] == "ignored"
    assert sorted(problem["files"]) == ["whole/run.log", "whole/w.txt"]
    result = check("--fix")
    assert result.returncode == 0, result.stderr
    assert git("ls-files", "--", "whole").split() == [
        "whole/run.log",
        "whole/w.txt",
    ]
    result = check()
    assert result.returncode == 0, result.stdout
    # A directory tracked by both, with a file DVC leaves out of it that's
    # only in Git, keeps that one in Git
    git("commit", "-qm", "Fix")
    with open(".dvcignore", "a") as f:
        f.write("*.tmp\n")
    ck_info["pipeline"]["stages"]["dir"] = {
        "kind": "shell-command",
        "environment": "_system",
        "command": "mkdir -p dir && echo d > dir/d.csv && echo t > dir/t.tmp",
        "outputs": ["dir"],
    }
    calkit.save_calkit_info(ck_info)
    subprocess.check_call(["calkit", "run", "dir"])
    git("add", "-f", "dir")
    (problem,) = [p for p in json.loads(check("--json").stdout)]
    assert problem["kind"] == "both"
    assert problem["files"] == ["dir/d.csv"]
    result = check("--fix")
    assert result.returncode == 0, result.stderr
    assert git("ls-files", "--", "dir").split() == ["dir/t.tmp"]
    result = check()
    assert result.returncode == 0, result.stdout
    # A file an output's 'ignore' leaves out, but Git still tracks, is
    # removed from Git
    ck_info["pipeline"]["stages"]["whole"]["outputs"][0]["ignore"] = ["*.log"]
    calkit.save_calkit_info(ck_info)
    subprocess.check_call(["calkit", "status"], stdout=subprocess.DEVNULL)
    (problem,) = [p for p in json.loads(check("--json").stdout)]
    assert problem["kind"] == "excluded-tracked"
    assert problem["files"] == ["whole/run.log"]
    result = check("--fix")
    assert result.returncode == 0, result.stderr
    assert git("ls-files", "--", "whole").split() == ["whole/w.txt"]
    assert os.path.isfile("whole/run.log")
    result = check()
    assert result.returncode == 0, result.stdout


def test_check_references(tmp_dir):
    with open("main.tex", "w") as f:
        f.write("\\citep{real}\n\\bibliography{refs}\n")
    with open("refs.bib", "w") as f:
        f.write(
            "@article{real,\n  title = {A Real Thing},\n  year = {2020}\n}\n"
        )
    # `refs` is an alias, and offline nothing is looked up, so nothing fails
    for name in ["references", "refs"]:
        out = subprocess.check_output(
            ["calkit", "check", name, "main.tex", "--offline", "--json"],
            text=True,
        )
        document = json.loads(out)
        assert document["references"]["real"]["status"] == "unchecked"
    # Nothing is written unless asked
    assert not os.path.exists(".calkit/reference-checks")
    subprocess.check_call(
        ["calkit", "check", "refs", "main.tex", "--offline", "-o", "out.json"]
    )
    with open("out.json") as f:
        assert json.load(f)["path"] == "main.tex"
    # Responses can be recorded in a file of their own, as a stage does
    subprocess.check_call(
        ["calkit", "check", "refs", "main.tex", "--offline"]
        + ["--responses", "checks/responses.json"]
    )
    with open("checks/responses.json") as f:
        assert json.load(f) == {}
    # There's no default document to check
    result = subprocess.run(["calkit", "check", "refs"], capture_output=True)
    assert result.returncode != 0
    # A citation missing from the bibliography fails
    with open("main.tex", "a") as f:
        f.write("\\citep{ghost}\n")
    result = subprocess.run(
        ["calkit", "check", "refs", "main.tex", "--offline"],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "ghost" in result.stdout + result.stderr


def test_check_document_values(tmp_dir: Path) -> None:
    def run_json(*args: str) -> list[dict]:
        out = subprocess.run(
            ["calkit", "check", "document", "values", "--json", *args],
            capture_output=True,
            text=True,
        )
        return json.loads(out.stdout)

    os.makedirs(".calkit/notebooks/outputs/fit.ipynb")
    with open(".calkit/notebooks/outputs/fit.ipynb/values.json", "w") as f:
        json.dump(
            {
                "slope": 0.5609,
                "serr": 0.0543,
                "n": 41,
                "other_slope": 0.5609,
            },
            f,
        )
    os.makedirs("results")
    with open("results/summary.json", "w") as f:
        json.dump(
            {"peak": {"rate": 1250.57, "unc": 235.85}, "mean": 868.37}, f
        )
    calkit.ryaml.dump(
        {
            "publications": [
                {"path": "paper/main.pdf", "kind": "journal-article"}
            ],
            "pipeline": {
                "stages": {
                    "fit": {
                        "kind": "jupyter-notebook",
                        "notebook_path": "fit.ipynb",
                        "cell_outputs": [
                            {
                                "kind": "value",
                                "cell_id": "a",
                                "variable_name": "slope",
                            }
                        ],
                    },
                    "summarize": {
                        "kind": "python-script",
                        "script_path": "summarize.py",
                        "outputs": ["results/summary.json", "results/b.json"],
                    },
                    "build-paper": {
                        "kind": "latex",
                        "target_path": "paper/main.tex",
                    },
                }
            },
        },
        Path("calkit.yaml"),
    )
    os.makedirs("paper")
    with open("paper/main.tex", "w") as f:
        f.write(
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "The slope is 0.56 $\\pm$ 0.05, from 41 windows.\n"
            "Emissions peaked at 1,250 $\\pm$ 235 in 2026.\n"
            "A permit allows 47, see Fig.~2.\n"
            "\\input{results}\n"
            "\\end{document}\n"
        )
    with open("paper/results.tex", "w") as f:
        f.write("The mean was 868.\n")
    # With no path, every LaTeX document is checked, and typed values fail
    result = subprocess.run(
        ["calkit", "check", "doc", "values"],
        capture_output=True,
        text=True,
        env=os.environ | {"COLUMNS": "200"},
    )
    assert result.returncode == 1
    assert "Mismatch" in result.stdout
    assert "235.85, which rounds to 236" in result.stdout
    assert (
        "0 values read with \\ckvalue or \\ckrefval, 7 typed" in result.stdout
    )
    assert (
        "Of 7 typed values, 4 match one pipeline value, 1 match ambiguously, "
        "1 nearly match, and 1 match none."
    ) in result.stdout
    assert "\\ckvalue[.2f]{fit.ipynb}{slope}" in result.stdout
    assert "paper/results.tex:1:14" in result.stdout
    assert "Not built yet, so not matched against: results/b.json" in (
        result.stdout
    )
    # With no check named, every document check runs
    for name in ["doc", "document"]:
        every = subprocess.run(
            ["calkit", "check", name],
            capture_output=True,
            text=True,
            env=os.environ | {"COLUMNS": "200"},
        )
        assert every.returncode == 1
        assert every.stdout == result.stdout
    # A publication's PDF is checked through the source it's built from
    out = subprocess.run(
        ["calkit", "check", "document", "values", "paper/main.pdf", "--json"],
        capture_output=True,
        text=True,
    )
    assert out.returncode == 1
    (check,) = json.loads(out.stdout)
    assert check["document"] == "paper/main.tex"
    assert check["sources"] == ["paper/main.tex", "paper/results.tex"]
    numbers = {n["text"]: n for n in check["numbers"]}
    assert list(numbers) == ["0.56", "0.05", "41", "1,250", "235", "47", "868"]
    assert numbers["0.56"]["status"] == "matches"
    # An uncertainty beside a matched value matches from the same file
    assert numbers["0.05"]["suggestion"] == "\\ckvalue[.2f]{fit.ipynb}{serr}"
    assert numbers["41"]["suggestion"] == "\\ckvalue[d]{fit.ipynb}{n}"
    assert numbers["1,250"]["suggestion"] == (
        "\\ckvalue[round-mode=figures,round-precision=3]"
        "{results/summary.json}{peak.rate}"
    )
    assert numbers["235"]["status"] == "mismatch"
    assert numbers["235"]["shown"] == "236"
    assert numbers["47"]["status"] == "no-source"
    assert numbers["868"]["candidates"][0]["key"] == "mean"
    # Checking reproducibility counts them too, without failing for them
    result = subprocess.run(
        ["calkit", "check", "repro", "--offline"],
        capture_output=True,
        text=True,
    )
    assert (
        "Values in LaTeX documents with no defined origin: 7 (worth a look) "
        "[-c document-values]"
    ) in result.stdout
    result = subprocess.run(
        ["calkit", "check", "repro", "--offline", "-c", "doc-values"],
        capture_output=True,
        text=True,
        env=os.environ | {"COLUMNS": "200"},
    )
    assert "235.85, which rounds to 236" in result.stdout
    # Only clear matches are replaced: 41 could be a count by chance
    with open("paper/main.tex") as f:
        tex = f.read()
    with open("paper/main.tex", "w") as f:
        f.write(tex.replace("235", "236"))
    result = subprocess.run(
        ["calkit", "fix", "doc", "values"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert "Replaced with \\ckvalue (3)" in result.stdout
    with open("paper/main.tex") as f:
        tex = f.read()
    assert "\\usepackage{calkit}\n\\begin{document}" in tex
    assert ("The slope is 0.56 $\\pm$ 0.05, from 41 windows.") in tex
    assert "\\ckvalue[.0f]{results/summary.json}{peak.unc} in 2026" in tex
    with open("paper/results.tex") as f:
        assert f.read() == (
            "The mean was \\ckvalue[.0f]{results/summary.json}{mean}.\n"
        )
    (check,) = run_json()
    assert [n["text"] for n in check["numbers"]] == [
        "0.56",
        "0.05",
        "41",
        "47",
    ]
    with open("paper/main.tex") as f:
        tex = f.read()
    with open("paper/main.tex", "w") as f:
        f.write(
            tex.replace(
                "\\end{document}",
                "A factor of 4 and denominator $12$.\n\\end{document}",
            )
        )
    included = run_json()[0]
    assert "4" in [n["text"] for n in included["numbers"]]
    assert "12" in [n["text"] for n in included["numbers"]]
    ignored_math = run_json(
        "--ignore-math-integers", "--ignore-small-integers"
    )[0]
    assert "4" not in [n["text"] for n in ignored_math["numbers"]]
    assert "12" not in [n["text"] for n in ignored_math["numbers"]]
    # It passes once everything is read or ignored
    with open("paper/main.tex", "w") as f:
        f.write(
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "We chose 0.05. % calkit: ignore\n"
            "\\input{results}\n"
            "\\end{document}\n"
        )
    result = subprocess.run(
        ["calkit", "check", "document", "values"],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0
    assert (
        "1 values read with \\ckvalue or \\ckrefval, 0 typed" in result.stdout
    )
    # Only LaTeX can be checked, and without a path there must be a
    # document to check
    with open("notes.md", "w") as f:
        f.write("0.56\n")
    result = subprocess.run(
        ["calkit", "check", "document", "values", "notes.md"],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "Can only check LaTeX documents" in result.stderr
    calkit.ryaml.dump({}, Path("calkit.yaml"))
    result = subprocess.run(
        ["calkit", "check", "document", "values"],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "No LaTeX documents" in result.stderr


def test_check_storage_stage_output_dvc_file(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    with open("fig.png", "w") as f:
        f.write("old")
    subprocess.check_call(["calkit", "add", "--to", "dvc", "fig.png"])
    subprocess.check_call(["git", "commit", "-qm", "Add figure"])
    # A stage that makes it now, in a dvc.yaml compiled elsewhere
    with open("dvc.yaml", "w") as f:
        f.write("stages:\n  plot:\n    cmd: x\n    outs:\n    - fig.png\n")
    result = subprocess.run(
        ["calkit", "check", "storage"], capture_output=True, text=True
    )
    assert result.returncode == 1
    assert "made by stage 'plot'" in result.stderr + result.stdout
    subprocess.check_call(["calkit", "check", "storage", "--fix"])
    assert not os.path.isfile("fig.png.dvc")
    staged = subprocess.check_output(
        ["git", "diff", "--cached", "--name-only"], text=True
    ).split()
    assert "fig.png.dvc" in staged
    # Its hash moves to dvc.lock, staged, so the data can still be pulled
    assert "dvc.lock" in staged
    with open("dvc.lock") as f:
        (locked,) = calkit.ryaml.load(f)["stages"]["plot"]["outs"]
    assert locked["path"] == "fig.png"
    assert locked["md5"] == hashlib.md5(b"old").hexdigest()
    subprocess.check_call(["git", "commit", "-qm", "Fix figure"])
    # A .dvc file whose hash can't be found to keep isn't removed
    with open("fig.png.dvc", "w") as f:
        f.write("outs:\n- path: other.png\n  md5: abc\n")
    result = subprocess.run(
        ["calkit", "check", "storage", "--fix"],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert "Keeping fig.png.dvc" in result.stdout
    assert os.path.isfile("fig.png.dvc")
    os.remove("fig.png.dvc")
    # A stage output in a directory a .dvc file tracks, which the check
    # reports for the user, keeping the .dvc file since it covers other data
    os.makedirs("data")
    for fname in ["made.pkl", "other.pkl"]:
        with open(f"data/{fname}", "w") as f:
            f.write(fname)
    subprocess.check_call(["calkit", "add", "--to", "dvc", "data"])
    subprocess.check_call(["git", "commit", "-qm", "Add data"])
    with open("dvc.yaml", "a") as f:
        f.write("  make:\n    cmd: x\n    outs:\n    - data/made.pkl\n")
    for args in [[], ["--fix"]]:
        result = subprocess.run(
            ["calkit", "check", "storage", *args],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 1
        assert "data/made.pkl is made by stage 'make'" in result.stdout
        assert "add its other files separately" in result.stdout
        assert "--fix" not in result.stdout
        assert os.path.isfile("data.dvc")
    (problem,) = json.loads(
        subprocess.run(
            ["calkit", "check", "storage", "--json"],
            capture_output=True,
            text=True,
        ).stdout
    )
    assert problem["kind"] == "stage-output-in-dvc-dir"
    assert problem["dvc_file"] == "data.dvc"


def test_check_kit(kit_project, tmp_path):
    import io
    import tempfile
    import zipfile

    from typer.testing import CliRunner

    import calkit.kits
    from calkit.cli.main import app

    runner = CliRunner()

    kit_path = str(tmp_path / "fig.png")
    calkit.kits.write_copy("figures/fig.png", kit_path, up_to_date=True)
    small_path = str(tmp_path / "small.png")
    calkit.kits.write_copy(
        "figures/fig.png", small_path, up_to_date=True, max_size=1000
    )
    # Inputs left out can be pulled from the project's DVC remote when
    # rerunning, even though the unpacked repo has no Git origin
    dvc_remote = tmp_path / "dvc-remote"
    dvc_remote.mkdir()
    subprocess.check_call(
        ["dvc", "remote", "add", "-d", "local", str(dvc_remote)]
    )
    subprocess.check_call(["dvc", "push", "-q", "data/raw.csv"])
    pullable_path = str(tmp_path / "pullable.png")
    calkit.kits.write_copy(
        "figures/fig.png", pullable_path, up_to_date=True, max_size=1000
    )
    # Running reruns the pipeline and checks the file comes out the same, in
    # a temporary folder removed once it does
    res = runner.invoke(app, ["check", "kit", kit_path, "--yes"])
    assert res.exit_code == 0, res.stdout
    assert "Reproduced figures/fig.png: identical" in res.stdout
    temp_dir = res.stdout.split("Unpacked into ")[1].split("\n")[0]
    assert os.path.basename(temp_dir).startswith("kit-test-")
    assert not os.path.exists(temp_dir)
    # A folder given is kept and reused for the same calkit, but one with
    # anything else in it isn't used
    for _ in range(2):
        res = runner.invoke(app, ["check", "kit", kit_path, "rerun", "--yes"])
        assert res.exit_code == 0, res.stdout
        assert "Reproduced figures/fig.png: identical" in res.stdout
    assert "Using kit unpacked in rerun" in res.stdout
    res = runner.invoke(app, ["check", "kit", small_path, "rerun", "--yes"])
    assert res.exit_code != 0
    assert "isn't empty" in res.stdout + str(res.stderr)
    # Without --yes on a non-TTY, it previews stages and stops before pulling
    res = runner.invoke(app, ["check", "kit", pullable_path, "no-yes"])
    assert res.exit_code != 0
    assert "Rerun with --yes" in res.stdout + str(res.stderr)
    assert not os.path.exists("no-yes/data/raw.csv")
    # With --yes, it pulls the missing input via DVC and reproduces the file
    res = runner.invoke(
        app, ["check", "kit", pullable_path, "rerun-pulled", "--yes"]
    )
    assert res.exit_code == 0, res.stdout
    assert "Reproduced figures/fig.png: identical" in res.stdout
    # It can't without inputs that weren't included and can't be pulled
    res = runner.invoke(
        app, ["check", "kit", small_path, "rerun-small", "--yes"]
    )
    assert res.exit_code != 0
    assert "Missing inputs: data/raw.csv" in res.stdout + str(res.stderr)
    # Tampering with the shared artifact's bytes is caught on rerun, though
    # the pipeline reproduces what the calkit was created from
    with open(kit_path, "rb") as f:
        kit_bytes = f.read()
    with open("tampered.png", "wb") as f:
        f.write(kit_bytes[:16] + b"\x00\x00\x01\x00" + kit_bytes[20:])
    res = runner.invoke(
        app, ["check", "kit", "tampered.png", "rerun-tampered", "--yes"]
    )
    assert res.exit_code != 0
    assert "tampered.png was modified since" in res.stdout + str(res.stderr)
    # A file that comes out different from the shared one is reported
    kit = calkit.kits.read(kit_path)
    assert kit is not None
    changed = kit.manifest.model_copy(deep=True)
    changed.artifact.sha256 = "0" * 64
    changed.source.name = "../evil"
    with zipfile.ZipFile(io.BytesIO(kit.kit)) as z:
        entries = {name: (z.read(name), False) for name in z.namelist()}
    entries[calkit.kits.MANIFEST_NAME] = (
        changed.model_dump_json(by_alias=True).encode(),
        False,
    )
    with open("changed.png", "wb") as f:
        f.write(
            calkit.kits.embed(
                kit.artifact, "changed.png", calkit.kits.write_zip(entries)
            )
        )
    res = runner.invoke(app, ["check", "kit", "changed.png", "--yes"])
    assert res.exit_code != 0
    assert "differs from the shared file" in res.stdout + str(res.stderr)
    # Its temporary folder is kept to look at, and the name, from whoever
    # made it, only names that folder
    temp_dir = res.stdout.split("Unpacked into ")[1].split("\n")[0]
    assert f"Left in {temp_dir}" in res.stdout
    assert os.path.basename(temp_dir).startswith("evil-")
    assert os.path.dirname(temp_dir) == tempfile.gettempdir()
    calkit.git.rmtree(temp_dir)
    # Every stage DVC would run is listed before asking, including ones in
    # dvc.yaml that calkit.yaml doesn't declare, with escapes in them shown
    # rather than sent to the terminal
    hidden = kit.manifest.model_copy(deep=True)
    entries = {}
    with zipfile.ZipFile(io.BytesIO(kit.kit)) as z:
        entries = {name: (z.read(name), False) for name in z.namelist()}
    dvc_yaml = calkit.ryaml.load(
        entries[calkit.kits.PROJECT_DIR + "dvc.yaml"][0].decode()
    )
    dvc_yaml["stages"]["x"] = {"cmd": "echo hidden\r\x1b[2K  make: ok"}
    sub_dvc_yaml = {"stages": {"y": {"cmd": "echo sub"}}}
    for rel_path, data in [
        ("dvc.yaml", dvc_yaml),
        ("sub/dvc.yaml", sub_dvc_yaml),
    ]:
        buf = io.StringIO()
        calkit.ryaml.dump(data, buf)
        content = buf.getvalue().encode()
        entries[calkit.kits.PROJECT_DIR + rel_path] = (content, False)
        hidden.files = [f for f in hidden.files if f.path != rel_path] + [
            calkit.kits.KitFile(
                path=rel_path,
                size=len(content),
                storage="git",
                included=True,
                sha256=hashlib.sha256(content).hexdigest(),
            )
        ]
    entries[calkit.kits.MANIFEST_NAME] = (
        hidden.model_dump_json(by_alias=True).encode(),
        False,
    )
    with open("hidden.png", "wb") as f:
        f.write(
            calkit.kits.embed(
                kit.artifact, "hidden.png", calkit.kits.write_zip(entries)
            )
        )
    res = runner.invoke(app, ["check", "kit", "hidden.png"])
    assert res.exit_code != 0
    assert "  make: " in res.stdout
    assert "  x: echo hidden\\r\\x1b[2K  make: ok" in res.stdout
    assert "  sub/dvc.yaml:y: echo sub" in res.stdout
    assert "Rerun with --yes" in res.stdout + str(res.stderr)
