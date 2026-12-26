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
    assert "Figures: fig.png (plot)" in out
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


def test_describe_connections(tmp_dir):
    subprocess.check_call(["git", "init", "-q"])
    subprocess.check_call(
        ["git", "remote", "add", "origin", "git@github.com:someone/proj.git"]
    )
    os.makedirs("paper")
    with open("paper/main.tex", "w") as f:
        f.write(
            "\\documentclass{article}\n\\usepackage{graphicx}\n"
            "\\begin{document}\n\\includegraphics{plot.png}\n"
            "\\includegraphics{photo.png}\n\\end{document}\n"
        )
    for name in ("plot.png", "photo.png"):
        with open(f"paper/{name}", "wb") as f:
            f.write(b"png")
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "environments": {
                    "py": {"kind": "uv", "path": "pyproject.toml"}
                },
                "pipeline": {
                    "stages": {
                        "plot": {
                            "kind": "python-script",
                            "script_path": "plot.py",
                            "environment": "py",
                        },
                        "paper": {
                            "kind": "latex",
                            "target_path": "paper/main.tex",
                        },
                    }
                },
                "overleaf_sync": {
                    "paper": {"url": "https://www.overleaf.com/project/1"}
                },
                "owner": "someone",
                "name": "proj",
                "hub": "localhost:5173",
            },
            f,
        )
    with open("dvc.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "stages": {
                    "plot": {
                        "cmd": "python plot.py",
                        "deps": ["plot.py"],
                        "outs": ["paper/plot.png"],
                    },
                    "paper": {
                        "cmd": "calkit latex build paper/main.tex",
                        "deps": ["paper/main.tex", "paper/plot.png"],
                        "outs": ["paper/main.pdf"],
                    },
                }
            },
            f,
        )
    # A stage since removed, which dvc.lock still has, isn't a component
    with open("dvc.lock", "w") as f:
        calkit.ryaml.dump(
            {
                "stages": {
                    "old": {
                        "cmd": "python old.py",
                        "outs": [{"path": "paper/photo.png", "md5": "a"}],
                    }
                }
            },
            f,
        )
    # As JSON, the graph says what the paper shows, which of it has no
    # origin, and where the project is kept
    result = CliRunner().invoke(app, ["describe", "connections", "--json"])
    assert result.exit_code == 0, result.output
    graph = json.loads(result.output)
    nodes = {node["id"]: node for node in graph["nodes"]}
    assert nodes["paper/plot.png"]["parent"] == "stage:plot"
    assert nodes["stage:paper:paper/photo.png"]["missing"] is True
    assert "stage:old" not in nodes
    assert {
        "source": "paper/plot.png",
        "target": "stage:paper:paper/plot.png",
    } in (graph["edges"])
    assert [s["id"] for s in graph["systems"]] == [
        "overleaf:paper",
        "hub",
        "git",
    ]
    assert [e["id"] for e in graph["environments"]] == ["env:py"]
    # A hub named without a scheme still gets a link that opens
    assert graph["systems"][1]["url"] == "http://localhost:5173/someone/proj"
    # Without, the same is listed for reading
    result = CliRunner().invoke(app, ["describe", "connections"])
    assert result.exit_code == 0, result.output
    assert "document main.tex (overleaf)" in result.output
    assert "shows figure plot.png <- figure plot.png from plot.py" in (
        result.output
    )
    assert "shows figure photo.png: missing origin" in result.output


def test_describe_file(kit_project, tmp_path):
    import calkit.hub
    import calkit.kits

    runner = CliRunner()
    kit_path = str(tmp_path / "fig.png")
    calkit.kits.write_copy(
        "figures/fig.png", kit_path, up_to_date=True, max_size=1000
    )
    # A file with a kit is described by it, from anywhere, and only as
    # 'describe file', so a file can't be taken for another subcommand
    res = runner.invoke(app, ["describe", kit_path])
    assert res.exit_code != 0
    res = runner.invoke(app, ["describe", "file", kit_path])
    assert res.exit_code == 0, res.stdout
    assert "figures/fig.png from kit-test at" in res.stdout
    assert "https://github.com/someone/kit-test.git" in res.stdout
    assert "On hub" not in res.stdout
    assert "Made by stage: make" in res.stdout
    assert "Unchanged since kit was created" in res.stdout
    assert "origin not defined for data/raw.csv" in res.stdout
    assert "  - data/raw.csv" in res.stdout
    assert "    scripts/make.py" in res.stdout
    # Here in its source project, it says what's changed since
    assert "From this project, at HEAD" in res.stdout
    assert "No newer figures/fig.png here" in res.stdout
    res = runner.invoke(app, ["describe", "file", kit_path, "--json"])
    assert res.exit_code == 0, res.stdout
    info = json.loads(res.stdout)
    assert info["this_project"]["commit_found"] is True
    assert info["artifact_unchanged"] is True
    assert info["matches_pipeline"] is True
    assert info["calkit"]["artifact"]["stage"] == "make"
    assert info["calkit"]["provenance_gaps"][0]["path"] == "data/raw.csv"
    # A file in the project is described as part of it
    res = runner.invoke(app, ["describe", "file", "figures/fig.png"])
    assert res.exit_code == 0, res.stdout
    assert "figures/fig.png: not declared in calkit.yaml" in res.stdout
    assert "Made by stage: make" in res.stdout
    assert "Up to date" in res.stdout
    assert "origin not defined for data/raw.csv" in res.stdout
    assert "calkit new kit figures/fig.png" in res.stdout
    # Defining the input's origin and declaring the figure fills the gaps
    ck_info = calkit.load_calkit_info()
    ck_info["figures"] = [{"path": "figures/fig.png", "title": "Squares"}]
    ck_info["datasets"] = [
        {"path": "data/raw.csv", "imported_from": {"url": "https://x.org/a"}}
    ]
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    res = runner.invoke(app, ["describe", "file", "figures/fig.png", "--json"])
    assert res.exit_code == 0, res.stdout
    info = json.loads(res.stdout)
    assert info["kind"] == "figures"
    assert info["title"] == "Squares"
    assert info["provenance_gaps"] == []
    res = runner.invoke(app, ["describe", "file", "data/raw.csv"])
    assert "data/raw.csv: dataset" in res.stdout
    assert "Imported from:" in res.stdout
    assert "Provenance defined for all inputs" in res.stdout
    # Missing files and folders are errors
    for path, message in [
        ("nope.png", "doesn't exist"),
        ("data", "is a folder"),
    ]:
        res = runner.invoke(app, ["describe", "file", path])
        assert res.exit_code != 0
        assert message in res.stdout + str(res.stderr)
