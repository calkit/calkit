"""Tests for ``cli.describe``."""

import json
import os
import subprocess
import sys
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


def test_describe_file_stages(tmp_dir):
    import dvc.repo

    import calkit.dvc

    def describe(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["calkit", "describe", "file", "--all", *args],
            capture_output=True,
            text=True,
        )

    def write_stages() -> None:
        ck_info = calkit.load_calkit_info()
        ck_info["pipeline"] = {"stages": stages}
        with open("calkit.yaml", "w") as f:
            calkit.ryaml.dump(ck_info, f)

    subprocess.check_call(["calkit", "init"])
    with open("data.csv", "w") as f:
        f.write("x\n1\n")
    # The same in Windows' shell as in others
    py = f'"{sys.executable}" -c'
    stages: dict = {
        "clean": {
            "kind": "command",
            "environment": "_system",
            "command": (
                f"{py} \"open('clean.csv', 'w').write(open('data.csv')"
                '.read())"'
            ),
            "inputs": ["data.csv"],
            "outputs": ["clean.csv"],
        },
        "summarize": {
            "kind": "command",
            "environment": "_system",
            "command": (
                f'{py} "import json; '
                "json.dump({'n': 1}, open('results.json', 'w'))\""
            ),
            "inputs": ["clean.csv"],
            "outputs": ["results.json"],
        },
        "each": {
            "kind": "command",
            "environment": "_system",
            "command": f"{py} \"open('{{n}}.txt', 'w').write('{{n}}')\"",
            "iterate_over": [{"arg_name": "n", "values": ["x", "y"]}],
            "outputs": ["{n}.txt"],
        },
    }
    write_stages()
    subprocess.check_call(["calkit", "run"])
    # The value, that it's current, and each stage behind it, nearest first,
    # down to the data nothing records the origin of
    res = describe("results.json", "--key", "n")
    assert res.returncode == 0, res.stderr
    out = res.stdout
    assert out.startswith(
        "results.json: not declared in calkit.yaml\nn = 1\n"
        "Made by stage: summarize\nUp to date\n"
    )
    assert out.index("Stage summarize") < out.index("Stage clean")
    assert "Makes: clean.csv" in out
    assert "Inputs:\n    clean.csv: from stage clean" in out
    assert "data.csv: origin not defined" in out
    assert " UTC, " in out
    # Only its own stage is described without --all
    out = subprocess.check_output(
        ["calkit", "describe", "file", "results.json"], text=True
    )
    assert "Stage summarize" in out and "Stage clean" not in out
    assert "Stages upstream (add --all to describe them):\n  clean\n" in out
    # Complete for agents, with nothing else on stdout
    chain = json.loads(describe("results.json", "-k", "n", "--json").stdout)
    assert chain["value"] == 1 and chain["up_to_date"] is True
    assert chain["status_error"] is None
    assert [s["name"] for s in chain["stages"]] == ["summarize", "clean"]
    assert chain["stages"][1]["last_run"]["git_rev"]
    # A key that isn't there is an error naming those that are
    res = describe("results.json", "--key", "nope")
    assert res.returncode != 0
    assert "No key 'nope' in results.json; it has n" in res.stderr
    # An iteration's command is as it ran
    out = describe("x.txt").stdout
    assert "Stage each@x (command)" in out
    assert "write('x')" in out and "{n}" not in out
    assert "Command: calkit" not in out
    # What a stage's source is, or reads it, rather than what makes it
    out = describe("data.csv").stdout
    assert "Read by stage: clean" in out
    # Whether it's up to date isn't said if it can't be checked, e.g., while
    # another process holds DVC's lock
    with open("data.csv", "w") as f:
        f.write("x\n2\n")
    dvc_repo = calkit.dvc.get_dvc_repo()
    try:
        with dvc.repo.lock_repo(dvc_repo):
            res = describe("results.json")
            chain = json.loads(describe("results.json", "--json").stdout)
    finally:
        dvc_repo.close()
    assert "Couldn't check whether it's up to date" in res.stderr
    assert "Status unknown" in res.stdout and "Up to date" not in res.stdout
    assert chain["up_to_date"] is None and chain["status_error"]
    # A change upstream says what changed, and what's waiting on it
    out = describe("results.json").stdout
    assert "\nOut of date: waiting on clean.csv\n" in out
    assert "  Out of date: data.csv modified" in out
    assert "data.csv: origin not defined; modified" in out
    # Something read now that wasn't when it last ran is new, not modified,
    # and the stage making it is followed
    stages["summarize"]["inputs"].append("x.txt")
    write_stages()
    out = describe("results.json").stdout
    assert "Out of date: x.txt new since last run" in out
    assert "x.txt: from stage each@x; new since last run" in out
    assert "Stage each@x" in out
    stages["summarize"]["inputs"].remove("x.txt")
    # A frozen stage whose inputs changed says what did, and that running
    # the pipeline won't remake it, and so does what's made after it
    stages["clean"]["frozen"] = True
    write_stages()
    out = describe("results.json").stdout
    assert (
        "\nOut of date: made from outputs of frozen stage clean, which "
        "`calkit run` won't remake without --force\n"
    ) in out
    assert (
        "  Frozen: inputs changed since its outputs were made (data.csv); "
        "only `calkit run clean --force` remakes them"
    ) in out
    assert "waiting on" not in out
    chain = json.loads(describe("results.json", "--json").stdout)
    summarize, clean = chain["stages"]
    assert summarize["after_frozen"] == ["clean"] and not summarize["frozen"]
    assert clean["frozen"] and clean["frozen_changes"] == ["data.csv"]
    del stages["clean"]["frozen"]
    write_stages()
    subprocess.check_call(["calkit", "run"])
    # An output that isn't here may only need pulling
    os.remove("clean.csv")
    out = describe("clean.csv").stdout
    assert "Missing: clean.csv; `calkit pull` may be all it needs" in out
    # So may a frozen stage's, whose inputs haven't changed, so --force isn't
    # what it needs
    stages["clean"]["frozen"] = True
    write_stages()
    out = describe("clean.csv").stdout
    assert "Missing: clean.csv; `calkit pull` may be all it needs" in out
    assert "--force" not in out
    assert "--force" not in describe("results.json").stdout
    del stages["clean"]["frozen"]
    # Only what changed in a folder is modified, not all that's in it
    os.makedirs("src/more")
    for name in ["src/a.py", "src/b.py"]:
        with open(name, "w") as f:
            f.write("x = 1\n")
    stages["clean"]["inputs"] += ["src", "src/a.py", "src/b.py"]
    write_stages()
    subprocess.check_call(["calkit", "run"])
    with open("src/a.py", "w") as f:
        f.write("x = 2\n")
    out = describe("clean.csv").stdout
    assert "    src: modified\n" in out
    assert "    src/a.py: modified\n" in out
    assert "    src/b.py\n" in out
    # The project is found from a folder in it
    res = subprocess.run(
        ["calkit", "describe", "file", "../../clean.csv", "--json"],
        capture_output=True,
        text=True,
        cwd="src/more",
    )
    assert json.loads(res.stdout)["path"] == "clean.csv"
    # Something that isn't there, and nothing makes, is an error
    res = describe("typo.json")
    assert res.returncode != 0
    assert "doesn't exist" in res.stderr


def test_describe_file_environment(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    os.makedirs("env")
    spec = (
        '[project]\nname = "e"\nversion = "0"\n'
        'requires-python = ">=3.10"\ndependencies = []\n'
    )
    with open("env/pyproject.toml", "w") as f:
        f.write(spec)
    ck_info: dict = {
        "environments": {"main": {"kind": "uv", "path": "env/pyproject.toml"}},
        "pipeline": {
            "stages": {
                "make": {
                    "kind": "shell-command",
                    "command": "echo 1 > a.txt",
                    "environment": "main",
                    "outputs": [{"path": "a.txt", "storage": "git"}],
                }
            }
        },
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    subprocess.check_call(["calkit", "run"])

    def describe() -> dict:
        res = subprocess.run(
            ["calkit", "describe", "file", "a.txt", "--json"],
            capture_output=True,
            text=True,
        )
        assert res.returncode == 0, res.stderr
        return json.loads(res.stdout)

    assert describe()["up_to_date"]
    # Editing the environment's spec puts what's made in it out of date,
    # though its lock file hasn't been updated yet
    with open("env/pyproject.toml", "w") as f:
        f.write(spec.replace(">=3.10", ">=3.11"))
    assert describe()["up_to_date"] is False
    # One that can't be created leaves whether it's up to date unknown
    with open("env/pyproject.toml", "w") as f:
        f.write("not toml")
    described = describe()
    assert described["up_to_date"] is None
    assert "'main' failed its check" in described["status_error"]
