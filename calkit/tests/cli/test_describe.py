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
    assert "so also out of date: map (4 of 5), plot" in out


def test_describe_project_paths(tmp_dir):
    subprocess.check_call(["calkit", "init"])

    def get_stage(inputs: list, outputs: list, **kwargs) -> dict:
        return {
            "kind": "shell-command",
            "environment": "_system",
            "command": "true",
            "inputs": inputs,
            "outputs": [{"path": p, "storage": None} for p in outputs],
        } | kwargs

    def iterate(*values: str) -> dict:
        return {"iterate_over": [{"arg_name": "case", "values": list(values)}]}

    ck_info = {
        "publications": [{"path": "paper/main.pdf", "title": "Paper"}],
        "pipeline": {
            "stages": {
                # Names that would match more as patterns
                "odd": get_stage([], ["raw[1].csv", "raw1.csv"]),
                "use-odd": get_stage(["raw[1].csv"], ["odd.csv"]),
                # Another stage uses some of what one makes, or it's in a
                # folder one does, or the other way around
                "sim": get_stage([], ["{case}.csv"], **iterate("a", "b/c")),
                "use-one": get_stage(["b/c.csv"], ["one.csv"]),
                "maps": get_stage([], ["maps/{case}.png"], **iterate("a")),
                "use-maps": get_stage(["maps"], ["maps.csv"]),
                "runs": get_stage([], ["runs"]),
                "use-runs": get_stage(["runs/a/u.csv"], ["runs.csv"]),
                # Not one that's only beside what another uses
                "beside": get_stage([], ["maps-2/{case}.csv"], **iterate("a")),
                "paper": get_stage(
                    ["../odd.csv", "../.calkit/env-locks/py.json"],
                    ["main.pdf", "../figures/x.png"],
                    wdir="paper",
                ),
            }
        },
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    desc = json.loads(
        subprocess.check_output(
            ["calkit", "describe", "project", "--json"], text=True
        )
    )
    assert [o["path"] for o in desc["final_outputs"]] == [
        "paper/main.pdf",
        "raw1.csv",
        "one.csv",
        "maps.csv",
        "runs.csv",
        "maps-2/{case}.csv",
        "figures/x.png",
    ]
    assert desc["final_outputs"][0]["stage"] == "paper"
    assert {"path": "figures/x.png", "stage": "paper"} in desc["figures"]
    # None of them has been compiled or run, which isn't done here either
    assert set(desc["out_of_date"]) == set(ck_info["pipeline"]["stages"])
    assert all(s["never_run"] for s in desc["out_of_date"].values())
    assert not os.path.exists("dvc.yaml")


def test_describe_project_states(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    for path in ["in.txt", "sub/in.txt"]:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w") as f:
            f.write("1\n")

    def get_stage(inputs: list[str], output: str, **kwargs) -> dict:
        return {
            "kind": "shell-command",
            "environment": "_system",
            "command": f"date > {output}",
            "inputs": inputs,
            "outputs": [{"path": output, "storage": "git"}],
        } | kwargs

    stages = {
        "first": get_stage(["in.txt"], "first.txt"),
        "second": get_stage(["first.txt"], "second.txt"),
        "always": get_stage([], "always.txt", always_run=True),
        "frozen": get_stage(["first.txt"], "frozen.txt", frozen=True),
        "after": get_stage(["frozen.txt"], "after.txt"),
        "uses-sub": get_stage(["sub/out.txt"], "uses-sub.txt"),
    }
    ck_info = {
        "subprojects": [{"path": "sub"}],
        "pipeline": {"stages": stages},
        "questions": [
            {
                "question": "When?",
                "answer": "Then.",
                "evidence": [{"kind": "figure", "path": "second.txt"}],
            }
        ],
    }
    sub_info = {
        "pipeline": {"stages": {"one": get_stage(["in.txt"], "out.txt")}}
    }

    def write() -> None:
        with open("calkit.yaml", "w") as f:
            calkit.ryaml.dump(ck_info, f)
        with open("sub/calkit.yaml", "w") as f:
            calkit.ryaml.dump(sub_info, f)

    def describe() -> dict:
        return json.loads(
            subprocess.check_output(
                ["calkit", "describe", "project", "--json"], text=True
            )
        )

    stages["frozen"]["frozen"] = False
    write()
    subprocess.check_call(["calkit", "run"])
    stages["frozen"]["frozen"] = True
    write()
    subprocess.check_call(["calkit", "check", "pipeline", "-c"])
    desc = describe()
    assert desc["errors"] == []
    assert desc["out_of_date"] == {}
    assert (desc["always_run"], desc["frozen"]) == (["always"], ["frozen"])
    assert desc["questions"][0]["status"] == "ok"
    # A subproject's stages have their own records, and what's only
    # downstream of a frozen stage won't be rerun
    for path in ["in.txt", "sub/in.txt"]:
        with open(path, "w") as f:
            f.write("2\n")
    desc = describe()
    assert {k: v["reason"] for k, v in desc["out_of_date"].items()} == {
        "first": "modified in.txt",
        "sub:one": "modified sub/in.txt",
    }
    assert desc["downstream_of_out_of_date"] == ["second", "uses-sub"]
    assert desc["questions"][0]["status"] == "stale"
    subprocess.check_call(["calkit", "run"])
    # An edit counts before it's compiled, and a removed stage doesn't
    stages["second"]["command"] = "echo hi > second.txt"
    del stages["always"]
    write()
    desc = describe()
    assert {k: v["reason"] for k, v in desc["out_of_date"].items()} == {
        "second": "changed in calkit.yaml"
    }
    assert desc["questions"][0]["status"] == "stale"
    subprocess.check_call(["calkit", "run"])
    # One that can't be compiled is an error, not up to date, and the rest
    # is still described
    stages["second"]["iterate_over"] = [{"arg_name": "x"}]
    write()
    desc = describe()
    assert "iterate_over" in desc["errors"][0]
    assert desc["questions"][0]["status"] != "ok"
    del stages["second"]["iterate_over"]
    write()
    # Neither is a pipeline DVC can't read
    with open("dvc.lock", "a") as f:
        f.write("<<<<<<< HEAD\n")
    desc = describe()
    assert desc["errors"]
    assert desc["questions"][0]["status"] == "unchecked"
    out = subprocess.check_output(["calkit", "describe", "project"], text=True)
    assert "Couldn't tell what's out of date: " in out
    # It's only for a project
    res = subprocess.run(
        ["calkit", "describe", "project", "--wdir", ".calkit"],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 1
    assert "There's no calkit.yaml in" in res.stderr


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
