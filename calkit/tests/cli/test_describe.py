"""Tests for ``cli.describe``."""

import json
import os
import subprocess
from unittest.mock import MagicMock, patch

from typer.testing import CliRunner

import calkit
from calkit.cli.main import app


def test_describe_system():
    out = subprocess.check_output(
        ["calkit", "describe", "system", "--json"], text=True
    )
    info = json.loads(out)
    assert info["calkit_version"] == calkit.__version__
    # Without --json, output is human-readable key: value lines
    out = subprocess.check_output(["calkit", "describe", "system"], text=True)
    assert not out.startswith("{")
    assert f"calkit_version: {calkit.__version__}" in out
    # Apps beyond the ones always reported can be asked about
    out = subprocess.check_output(
        [
            "calkit",
            "describe",
            "system",
            "--json",
            "--app",
            "calkit",
            "--app",
            "calkit-test-no-such-app",
        ],
        text=True,
    )
    info = json.loads(out)
    assert info["calkit_version"]
    assert info["calkit-test-no-such-app_version"] is None


def test_describe_environments(tmp_dir):
    ck_info = {
        "environments": {
            "py": {
                "kind": "uv-venv",
                "path": "requirements.txt",
                "python": "3.13",
            },
            "img": {"kind": "docker", "path": "Dockerfile", "image": "img"},
        }
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    # A single environment, by both the long and short command names
    for cmd in ["environment", "env"]:
        out = subprocess.check_output(
            ["calkit", "describe", cmd, "-n", "py", "--json"], text=True
        )
        desc = json.loads(out)
        assert desc == {
            "kind": "uv-venv",
            "spec_path": "requirements.txt",
            "lock_path": calkit.environments.get_env_lock_fpath(
                env=ck_info["environments"]["py"], env_name="py"
            ),
            "prefix": None,
            "python": "3.13",
        }
    # Human-readable output keeps the same fields, minus the null ones
    out = subprocess.check_output(
        ["calkit", "describe", "environment", "-n", "py"], text=True
    )
    assert "kind: uv-venv" in out
    assert "spec_path: requirements.txt" in out
    assert "prefix" not in out
    # All environments, keyed by name
    for cmd in ["environments", "envs"]:
        out = subprocess.check_output(
            ["calkit", "describe", cmd, "--json"], text=True
        )
        descs = json.loads(out)
        assert set(descs) == {"py", "img"}
        assert descs["img"]["kind"] == "docker"
        assert descs["img"]["spec_path"] == "Dockerfile"
        assert descs["img"]["lock_path"] is not None
    out = subprocess.check_output(
        ["calkit", "describe", "environments"], text=True
    )
    assert "py:" in out
    assert "    kind: uv-venv" in out
    # Describing a nonexistent environment is an error
    proc = subprocess.run(
        ["calkit", "describe", "env", "-n", "nope", "--json"],
        capture_output=True,
        text=True,
    )
    assert proc.returncode != 0
    assert "not found" in proc.stderr


def test_describe_subprojects(tmp_dir):
    os.makedirs("sub/nested")
    os.makedirs("iso/.dvc")
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "subprojects": [
                    {"path": "sub", "description": "Sub."},
                    {"path": "iso"},
                ]
            },
            f,
        )
    with open("sub/calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "name": "sub",
                "title": "Sub",
                "subprojects": [{"path": "nested"}],
                "environments": {
                    "py": {"kind": "uv", "path": "pyproject.toml"}
                },
                "pipeline": {"stages": {"a": {}, "b": {}}},
            },
            f,
        )
    for path in ["sub/nested", "iso"]:
        with open(f"{path}/calkit.yaml", "w") as f:
            calkit.ryaml.dump({}, f)
    out = subprocess.check_output(
        ["calkit", "describe", "subprojects", "--json"], text=True
    )
    assert json.loads(out) == {
        "sub": {
            "parent": ".",
            "description": "Sub.",
            "name": "sub",
            "title": "Sub",
            "isolated": False,
            "environments": ["py"],
            "stages": ["a", "b"],
            "subprojects": ["sub/nested"],
        },
        "sub/nested": {
            "parent": "sub",
            "description": None,
            "name": None,
            "title": None,
            "isolated": False,
            "environments": [],
            "stages": [],
            "subprojects": [],
        },
        "iso": {
            "parent": ".",
            "description": None,
            "name": None,
            "title": None,
            "isolated": True,
            "environments": [],
            "stages": [],
            "subprojects": [],
        },
    }
    # Human-readable output drops what's null
    out = subprocess.check_output(
        ["calkit", "describe", "subprojects"], text=True
    )
    assert "sub/nested:\n    parent: sub\n" in out
    assert "title" not in out.split("sub/nested:")[1]


def test_describe_storage():
    runner = CliRunner()
    hf = {"kind": "hf-bucket", "bucket": "someone/proj"}
    responses = {
        "/projects/someone/proj/storage": {"dvc": hf, "previous": []},
        "/projects/someone/proj/storage/usage": {
            "project_used_gb": 0.25,
            "account": {"used_gb": 3.0, "limit_gb": 10},
        },
    }
    repo = MagicMock()
    repo.remote.return_value.url = "git@github.com:someone/proj.git"
    with (
        patch.object(
            calkit, "detect_project_name", return_value="someone/proj"
        ),
        patch.object(calkit.git, "get_repo", return_value=repo),
        patch.object(calkit.hub, "get", side_effect=responses.get),
    ):
        result = runner.invoke(app, ["describe", "storage", "--json"])
        assert result.exit_code == 0, result.output
        assert json.loads(result.output) == {
            "project": "someone/proj",
            "git": {
                "storage": "GitHub repo someone/proj",
                "url": "git@github.com:someone/proj.git",
            },
            "dvc": {
                "storage": "Hugging Face bucket someone/proj",
                "previous_storage": ["Calkit Hub storage"],
                "hub_used_gb": 0.25,
                "account_hub_used_gb": 3.0,
                "account_hub_limit_gb": 10,
            },
        }
        result = runner.invoke(app, ["describe", "storage"])
        assert "git storage: GitHub repo someone/proj" in result.output
        assert "dvc storage: Hugging Face bucket someone/proj" in result.output
        assert "dvc also read from: Calkit Hub storage" in result.output
        assert "hub storage used: 250.0 MB" in result.output
        # Box storage is one folder for all of an account's projects, named
        # by who connected it
        box = {"kind": "box-folder", "bucket": "123", "connected_by": "pete"}
        responses["/projects/someone/proj/storage"] = {
            "dvc": box,
            "previous": [hf],
        }
        result = runner.invoke(app, ["describe", "storage"])
        assert "dvc storage: Box, connected by pete" in result.output
        assert (
            "dvc also read from: Hugging Face bucket someone/proj, "
            "Calkit Hub storage"
        ) in result.output
        assert "account hub storage used: 3.00 GB of 10 GB" in result.output
        # S3 storage is shown by its URL, and read-only storage says so
        responses["/projects/someone/proj/storage"] = {
            "dvc": {"kind": "s3-bucket", "bucket": "lab/calkit"},
            "previous": [
                {"kind": "s3-bucket", "bucket": "shared", "read_only": True}
            ],
        }
        result = runner.invoke(app, ["describe", "storage"])
        assert "dvc storage: S3 bucket s3://lab/calkit" in result.output
        assert (
            "dvc also read from: S3 bucket s3://shared (read-only), "
            "Calkit Hub storage"
        ) in result.output
        # Someone who doesn't manage the account only sees the project's,
        # a project on the hub's own storage reads from nothing else, and a
        # remote elsewhere is shown as its URL, without credentials
        responses["/projects/someone/proj/storage"] = {
            "dvc": None,
            "previous": [],
        }
        responses["/projects/someone/proj/storage/usage"] = {
            "project_used_gb": 1.5,
            "account": None,
        }
        repo.remote.return_value.url = (
            "https://someone:secret@gitlab.com/someone/proj"
        )
        result = runner.invoke(app, ["describe", "storage"])
        assert "git storage: https://gitlab.com/someone/proj" in result.output
        assert "secret" not in result.output
        assert "dvc storage: Calkit Hub storage" in result.output
        assert "also read from" not in result.output
        assert "hub storage used: 1.50 GB" in result.output
        assert "account hub storage used" not in result.output


def test_describe_project(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    with open("raw.txt", "w") as f:
        f.write("3\n")
    ck_info = calkit.load_calkit_info()
    ck_info |= {
        "title": "Rectifier study",
        "publications": [
            {
                "path": "paper.pdf",
                "kind": "journal-article",
                "title": "The paper",
                "stage": "paper",
            }
        ],
        "pipeline": {
            "stages": {
                "count": {
                    "kind": "shell-command",
                    "environment": "_system",
                    "command": 'echo "{\\"n\\": $(cat raw.txt)}" > n.json',
                    "inputs": ["raw.txt"],
                    "outputs": [{"path": "n.json", "storage": "git"}],
                },
                "plot": {
                    "kind": "shell-command",
                    "environment": "_system",
                    "command": "cp n.json fig.png && cp n.json alone.csv",
                    "inputs": ["n.json"],
                    "outputs": [
                        {"path": "fig.png", "storage": "git"},
                        {"path": "alone.csv", "storage": "git"},
                    ],
                },
                "paper": {
                    "kind": "shell-command",
                    "environment": "_system",
                    "command": "cp fig.png paper.pdf",
                    "inputs": ["fig.png"],
                    "outputs": [{"path": "paper.pdf", "storage": "git"}],
                },
            }
        },
        "questions": [
            {
                "question": "How many use the rectifier?",
                "answer": "{n} of them.",
                "evidence": [
                    {"kind": "value", "path": "n.json", "key": "n"},
                    {"kind": "figure", "path": "fig.png"},
                ],
            }
        ],
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    subprocess.check_call(["calkit", "run"])

    def describe(*args: str) -> str:
        return subprocess.run(
            ["calkit", "describe", "project", *args],
            capture_output=True,
            text=True,
            check=True,
        ).stdout

    # Current: the answer rendered, with what backs it
    out = describe()
    assert "# Rectifier study" in out
    assert "1. [ok] How many use the rectifier?" in out
    assert "3 of them." in out
    assert "n.json:n (count)" in out
    assert "Other figures: fig.png (plot)" in out
    # What another stage uses isn't final
    assert "Final outputs (2):" in out
    assert "- paper.pdf (publication, paper): The paper" in out
    assert "- alone.csv (plot)" in out
    assert "Out of date" not in out
    # An input changed: the stage that reads it and what's downstream
    with open("raw.txt", "w") as f:
        f.write("4\n")
    out = describe()
    assert "1. [stale]" in out
    assert "- count: modified raw.txt" in out
    assert "so also out of date: paper, plot" in out
    desc = json.loads(describe("--json"))
    assert desc["out_of_date"]["count"]["modified_inputs"] == ["raw.txt"]
    assert desc["questions"][0]["answer"] == "3 of them."
    assert desc["n_questions"] == 1
    assert [o["path"] for o in desc["final_outputs"]] == [
        "paper.pdf",
        "alone.csv",
    ]


def test_describe_project_iterated(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    with open("config.yaml", "w") as f:
        f.write("tilt: 6\n")
    ck_info = calkit.load_calkit_info()
    cases = {"iterate_over": [{"arg_name": "case", "values": list("abcde")}]}
    ck_info |= {
        "description": "Compare solvers.\n",
        "pipeline": {
            "stages": {
                "sim": {
                    "kind": "shell-command",
                    "environment": "_system",
                    "command": "mkdir -p raw/{case}; echo 1 > raw/{case}/u",
                    "inputs": ["config.yaml"],
                    "outputs": [{"path": "raw/{case}", "storage": None}],
                }
                | cases,
                "plot": {
                    "kind": "shell-command",
                    "environment": "_system",
                    "command": "cat raw/*/u > loads.png",
                    "inputs": [{"from_stage_outputs": "sim"}],
                    "outputs": [{"path": "loads.png", "storage": "git"}],
                },
                "map": {
                    "kind": "shell-command",
                    "environment": "_system",
                    "command": "mkdir -p maps; cp raw/{case}/u maps/{case}.png",
                    "inputs": ["raw/{case}/u"],
                    "outputs": [{"path": "maps/{case}.png", "storage": "git"}],
                }
                | cases,
            }
        },
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    subprocess.check_call(["calkit", "check", "pipeline", "-c"])

    def describe() -> str:
        return subprocess.check_output(
            ["calkit", "describe", "project"], text=True
        )

    # A stage's items are one line, saying what hasn't been run rather than
    # every input it has
    out = describe()
    assert "- sim (all 5): never run" in out
    assert "- map (all 5): never run" in out
    # Ones out of date themselves aren't also downstream
    assert "Downstream" not in out
    # What every item makes is one output, unless another stage uses it
    assert "Final outputs (2):" in out
    assert "- loads.png (figure, plot)" in out
    assert "- maps/{case}.png (figure, map)" in out
    # Named there, so not again
    assert "Other figures" not in out
    subprocess.check_call(["calkit", "run", "sim@a", "sim@b"])
    out = describe()
    assert "- sim (c, d, e): never run" in out
    subprocess.check_call(["calkit", "run"])
    assert "Out of date" not in describe()
    with open("config.yaml", "w") as f:
        f.write("tilt: 0\n")
    subprocess.check_call(["calkit", "run", "sim@a"])
    out = describe()
    assert "- sim (4 of 5): modified config.yaml" in out
    assert "Downstream of those, so also out of date: map, plot" in out
