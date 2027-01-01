"""Tests for ``calkit.environments.apptainer``."""

import json
import os
import subprocess

import pytest

import calkit
from calkit.environments import apptainer, check_all_in_pipeline


def _write_lock(env_name: str, env: dict, text: str) -> None:
    fpath = str(
        calkit.environments.get_env_lock_fpath(env=env, env_name=env_name)
    )
    os.makedirs(os.path.dirname(fpath) or ".", exist_ok=True)
    with open(fpath, "w") as f:
        f.write(text)


def _fake_apptainer(monkeypatch) -> list[list[str]]:
    cmds: list[list[str]] = []

    def check_call(cmd, **kwargs):
        cmds.append(cmd)
        if cmd[1] == "build":
            with open(cmd[-2], "w") as f:
                f.write(cmd[-1])

    monkeypatch.setattr(apptainer.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(apptainer.subprocess, "check_call", check_call)
    return cmds


def test_check(tmp_dir, monkeypatch):
    subprocess.check_call(["calkit", "init"])
    cmds = _fake_apptainer(monkeypatch)
    digests = iter(["sha256:aaa", "sha256:bbb"])
    monkeypatch.setattr(
        apptainer, "get_registry_digest", lambda image: next(digests)
    )
    env: dict = {"kind": "apptainer", "image": "docker://debian:12"}
    fpath = apptainer.check("deb", env)
    assert cmds[0][-1] == "docker://debian@sha256:aaa"
    assert apptainer.read_lock("deb", env)["digest"] == "sha256:aaa"
    assert apptainer.is_built("deb", env)
    # The tag moving doesn't change what's locked, and nothing is built again
    assert apptainer.check("deb", env) == fpath
    assert len(cmds) == 1
    # Another tag is locked to its own digest, and the old image is removed
    env["image"] = "docker://debian:13"
    new_fpath = apptainer.check("deb", env)
    assert cmds[1][-1] == "docker://debian@sha256:bbb"
    assert os.path.isfile(new_fpath) and not os.path.isfile(fpath)
    # One from a definition file is built again if an input changes
    with open("a.def", "w") as f:
        f.write("Bootstrap: docker\nFrom: alpine\n")
    for text in ["one", "two"]:
        with open("in.txt", "w") as f:
            f.write(text)
        built = {"kind": "apptainer", "path": "a.def", "inputs": ["in.txt"]}
        apptainer.check("built", built)
    assert len(cmds) == 4 and cmds[3][-1] == "a.def"
    # An image in the project is used where it is
    with open("mine.sif", "w") as f:
        f.write("image")
    mine = {"kind": "apptainer", "image": "mine.sif"}
    assert apptainer.check("mine", mine) == "mine.sif"
    assert len(cmds) == 4
    # Locking doesn't take Apptainer, but building does
    monkeypatch.setattr(apptainer.shutil, "which", lambda name: None)
    os.remove(new_fpath)
    assert apptainer.write_lock("deb", env)["digest"] == "sha256:bbb"
    with pytest.raises(RuntimeError, match="needs Apptainer"):
        apptainer.check("deb", env)


def test_run(tmp_dir, monkeypatch):
    subprocess.check_call(["calkit", "init"])
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump({"env_vars": {"FROM_PROJECT": "p"}}, f)
    with open("mine.sif", "w") as f:
        f.write("image")
    env = {
        "kind": "apptainer",
        "image": "mine.sif",
        "env_vars": {"LIST": "a,b"},
        "gpus": True,
        "args": ["--writable-tmpfs"],
    }
    calls = []
    monkeypatch.setattr(apptainer.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(
        apptainer.subprocess,
        "check_call",
        lambda cmd, env: calls.append((cmd, env)),
    )
    apptainer.run("mine", env, ["echo", "a b"], wdir="sub")
    cmd, process_env = calls[0]
    assert cmd[:5] == ["apptainer", "exec", "--cleanenv", "--no-home", "--nv"]
    assert cmd[cmd.index("--bind") + 1] == f"{os.getcwd()}:/work"
    assert cmd[cmd.index("--pwd") + 1] == "/work/sub"
    assert cmd[-5:-1] == ["--writable-tmpfs", "mine.sif", "sh", "-c"]
    assert process_env["APPTAINERENV_LIST"] == "a,b"
    assert process_env["APPTAINERENV_FROM_PROJECT"] == "p"


def test_make_equivalent_env(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    os.makedirs("py")
    with open("py/pyproject.toml", "w") as f:
        f.write('[project]\nname = "x"\nversion = "0"\n')
    uv_env = {"kind": "uv", "path": "py/pyproject.toml"}
    with pytest.raises(ValueError, match="isn't locked"):
        apptainer.make_equivalent_env("py", uv_env)
    _write_lock("py", uv_env, 'source = { virtual = "." }\n')
    made = apptainer.make_equivalent_env("py", uv_env)
    assert made["inputs"] == ["py/uv.lock", "py/pyproject.toml"]
    with open(made["path"]) as f:
        definition = f.read()
    assert "uv sync --frozen --no-install-project" in definition
    assert "py/uv.lock /opt/calkit/env/uv.lock" in definition
    # Its image changes with its lock
    before = apptainer.get_lock_data(made)
    _write_lock("py", uv_env, 'source = { virtual = "." }\n# New\n')
    made = apptainer.make_equivalent_env("py", uv_env)
    assert apptainer.get_lock_data(made) != before
    # Packages in the project wouldn't be in the image
    _write_lock("py", uv_env, 'source = { editable = "." }\n')
    with pytest.raises(ValueError, match="installs a package from the"):
        apptainer.make_equivalent_env("py", uv_env)
    # Requirements and Conda environments are made from their locks
    venv = {"kind": "uv-venv", "path": "r.txt", "python": "3.13"}
    _write_lock("v", venv, "idna==3.10\n")
    with open(apptainer.make_equivalent_env("v", venv)["path"]) as f:
        definition = f.read()
    assert "uv venv --managed-python --python 3.13" in definition
    conda = {"kind": "conda", "path": "environment.yml"}
    _write_lock("c", conda, "dependencies:\n  - jq=1.8.1\n")
    with open(apptainer.make_equivalent_env("c", conda)["path"]) as f:
        assert "micromamba create" in f.read()
    # A Docker image is pulled by the digest it's locked to
    docker = {"kind": "docker", "image": "debian:12"}
    digest = "sha256:" + "a" * 64
    _write_lock("d", docker, json.dumps({"RepoDigests": [digest]}))
    made = apptainer.make_equivalent_env("d", docker)
    assert made["image"] == f"docker://debian@{digest}"
    # Those there's no image to make from
    bad: list[tuple[dict, str]] = [
        ({"kind": "docker", "image": "x", "path": "Dockerfile"}, "registry"),
        ({"kind": "matlab", "version": "R2024b"}, "of kind 'matlab'"),
        (venv | {"with": ["d"]}, "composed into it"),
    ]
    for env, match in bad:
        with pytest.raises(ValueError, match=match):
            apptainer.make_equivalent_env("bad", env)


def test_envs_used_only_on_another_machine_are_locked_here(
    tmp_dir, monkeypatch
):
    subprocess.check_call(["calkit", "init"])
    monkeypatch.setattr(apptainer.shutil, "which", lambda name: None)
    monkeypatch.setattr(
        apptainer, "get_registry_digest", lambda image: "sha256:aaa"
    )
    checked = []
    monkeypatch.setattr(
        "calkit.cli.check.check_environment",
        lambda env_name, **kwargs: checked.append(env_name),
    )
    envs = {
        "osp": {"kind": "htcondor", "host": "calkit-test.invalid"},
        "deb": {"kind": "apptainer", "image": "docker://debian:12"},
        "py": {"kind": "uv-venv", "path": "requirements.txt"},
    }
    with open("requirements.txt", "w") as f:
        f.write("idna\n")
    stage = {"kind": "shell-command", "command": "true"}
    stages = {n: stage | {"environment": f"osp:{n}"} for n in ["deb", "py"]}
    ck_info = {"environments": envs, "pipeline": {"stages": stages}}
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    # One that's never been locked is, since its stage depends on that
    check_all_in_pipeline()
    assert "py" in checked and "deb" not in checked
    assert apptainer.read_lock("deb", envs["deb"])["digest"] == "sha256:aaa"
    # Then it's left to the other machine
    checked.clear()
    _write_lock("py", envs["py"], "idna==3.10\n")
    check_all_in_pipeline(force=True)
    assert "py" not in checked
