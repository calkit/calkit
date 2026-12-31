"""Tests for ``cli.rename``."""

import json
import os
import subprocess
import sys

import calkit
import calkit.git
from calkit.cli.rename import ENV_FLAG_RE, _edit_calkit_args


def test_rename_path(tmp_dir):
    subprocess.check_call(["git", "init"])
    subprocess.check_call(["calkit", "init"])
    ck_yaml = """\
publications:
  - path: paper/paper.pdf
    title: A title long enough that it would be wrapped if the file were rewritten
    stage: build-paper
datasets:
  - path: data/raw.csv
pipeline:
  stages:
    plot:
      kind: python-script
      script_path: scripts/plot.py
      environment: _system
      args: [--out, figures]
      inputs:
        - data/raw.csv
      outputs:
        - figures/plot.png
    build-paper:
      kind: latex
      environment: _system
      target_path: paper/paper.tex
      inputs:
        - figures/plot.png
      outputs:
        # The PDF, in Git
        - path: paper/paper.pdf
          storage: git
"""
    paper = "\\usepackage{calkit}\n\\ckfigure{figures/plot}\n"
    files = {
        "calkit.yaml": ck_yaml,
        "paper/paper.tex": paper,
        "paper/paper.pdf": "PDF",
        "scripts/plot.py": "open('data/raw.csv')\n",
        "data/raw.csv": "x\n1\n",
        "figures/plot.png": "PNG",
        "figures/.gitignore": "/plot.png\n",
    }
    for path, content in files.items():
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w") as f:
            f.write(content)
    subprocess.check_call(["calkit", "add", "--to", "dvc", "data/raw.csv"])
    subprocess.check_call(
        ["git", "add", "calkit.yaml", "paper", "scripts", "figures"]
    )
    subprocess.check_call(["git", "commit", "-m", "Add files"])
    # A dry run changes nothing
    out = subprocess.check_output(
        ["calkit", "mv", "path", "paper/paper.tex", "paper/main.tex", "--dry"],
        text=True,
    )
    assert "Would move paper/paper.tex to paper/main.tex with Git" in out
    assert "Would move paper/paper.pdf to paper/main.pdf with Git" in out
    assert "publications[0].path: paper/paper.pdf -> paper/main.pdf" in out
    assert os.path.isfile("paper/paper.tex")
    with open("calkit.yaml") as f:
        assert f.read() == ck_yaml
    # Moving a document's source moves the PDF it's built into, committing
    # only what changed
    with open("scripts/plot.py", "a") as f:
        f.write("# Unrelated\n")
    subprocess.check_call(["git", "add", "scripts/plot.py"])
    subprocess.check_call(
        ["calkit", "rename", "path", "paper/paper.tex", "paper/main.tex"]
    )
    committed = subprocess.check_output(
        ["git", "show", "--name-status", "--format=%s", "HEAD"], text=True
    ).split("\n")
    assert committed[0] == "Move paper/paper.tex to paper/main.tex"
    assert sorted(committed[2:-1]) == [
        "M\tcalkit.yaml",
        "R100\tpaper/paper.pdf\tpaper/main.pdf",
        "R100\tpaper/paper.tex\tpaper/main.tex",
    ]
    assert calkit.git.get_staged_files() == ["scripts/plot.py"]
    subprocess.check_call(["git", "commit", "-m", "Change script"])
    assert not os.path.exists("paper/paper.pdf")
    with open("calkit.yaml") as f:
        assert f.read() == ck_yaml.replace("paper/paper.", "paper/main.")
    # What a stage's code writes only moves with --force, and documents
    # citing it are updated
    res = subprocess.run(
        ["calkit", "mv", "path", "figures/plot.png", "figures/fig.png"],
        capture_output=True,
        text=True,
    )
    assert res.returncode != 0
    assert "figures/plot.png by stage 'plot'" in res.stderr + res.stdout
    assert os.path.isfile("figures/plot.png")
    out = subprocess.check_output(
        [
            "calkit",
            "mv",
            "path",
            "figures/plot.png",
            "figures/fig.png",
            "-f",
            "--no-commit",
        ],
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert "Change stage 'plot' to write figures/fig.png" in out
    assert os.path.isfile("figures/fig.png")
    with open("figures/.gitignore") as f:
        assert f.read() == "/fig.png\n"
    with open("paper/main.tex") as f:
        assert f.read() == paper.replace("figures/plot", "figures/fig")
    ck_info = calkit.load_calkit_info()
    stages = ck_info["pipeline"]["stages"]
    assert stages["plot"]["outputs"] == ["figures/fig.png"]
    assert stages["build-paper"]["inputs"] == ["figures/fig.png"]
    assert "paper/main.tex" in calkit.git.get_changed_files()
    subprocess.check_call(["git", "commit", "-am", "Move figure"])
    # An arg that may not be a path is pointed out rather than changed
    out = subprocess.check_output(
        ["calkit", "mv", "path", "figures", "figs", "-f", "--dry-run"],
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert "Stage 'plot' has figures in its args" in out
    # Something tracked with DVC moves with it, into a folder
    os.makedirs("inputs")
    out = subprocess.check_output(
        ["calkit", "mv", "path", "data/raw.csv", "inputs"],
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert "Moved data/raw.csv to inputs/raw.csv with DVC" in out
    assert "scripts/plot.py mentions data/raw.csv" in out
    assert os.path.isfile("inputs/raw.csv.dvc")
    assert not os.path.exists("data/raw.csv.dvc")
    ck_info = calkit.load_calkit_info()
    assert ck_info["datasets"] == [{"path": "inputs/raw.csv"}]
    assert ck_info["pipeline"]["stages"]["plot"]["inputs"] == [
        "inputs/raw.csv"
    ]
    committed = subprocess.check_output(
        ["git", "show", "--name-only", "--no-renames", "--format=", "HEAD"],
        text=True,
    ).split()
    assert sorted(committed) == [
        "calkit.yaml",
        "data/.gitignore",
        "data/raw.csv.dvc",
        "inputs/.gitignore",
        "inputs/raw.csv.dvc",
    ]
    # What can't be moved isn't
    for args in [
        ["missing.txt", "other.txt"],
        ["scripts/plot.py", "paper/main.tex"],
        ["calkit.yaml", "project.yaml"],
        ["paper", "paper/sub"],
    ]:
        res = subprocess.run(
            ["calkit", "mv", "path"] + args, capture_output=True
        )
        assert res.returncode != 0
    assert os.path.isfile("scripts/plot.py")


def test_rename_stage(tmp_dir, monkeypatch):
    monkeypatch.setenv("CALKIT_MOCK_SCHEDULER", "1")
    subprocess.check_call(["git", "init"])
    subprocess.check_call(["calkit", "init"])
    ck_yaml = """\
figures:
  - path: out-1.txt
    stage: loop
pipeline:
  stages:
    # Makes the data
    make-data:
      kind: shell-command
      environment: _system
      command: echo $((1 + 1)) > data.txt
      outputs:
        - path: data.txt
          storage: git
    loop:
      kind: shell-command
      environment: _system
      command: cat data.txt > out-{n}.txt
      iterate_over:
        - arg_name: n
          values: [1, 2]
      inputs:
        - from_stage_outputs: make-data
      outputs:
        - path: out-{n}.txt
          storage: git
"""
    with open("calkit.yaml", "a") as f:
        f.write(ck_yaml)
    subprocess.check_call(["calkit", "run"])
    subprocess.check_call(["git", "add", "-A"])
    subprocess.check_call(["git", "commit", "-m", "Run pipeline"])
    assert os.path.isfile(".calkit/stage-commands/make-data.sh")
    # A dry run changes nothing
    out = subprocess.check_output(
        ["calkit", "rename", "stage", "make-data", "gen", "--dry-run"],
        text=True,
    )
    assert "pipeline.stages: make-data -> gen" in out
    assert (
        "pipeline.stages.loop.inputs[0].from_stage_outputs: make-data -> gen"
        in out
    )
    assert "Would update dvc.lock" in out
    assert subprocess.check_output(["git", "status", "--short"]) == b""
    # Renaming it renames its runs and the files kept for it, so nothing
    # reruns, and is committed
    subprocess.check_call(["calkit", "rename", "stage", "make-data", "gen"])
    subprocess.check_call(["calkit", "mv", "stage", "loop", "copy"])
    assert subprocess.check_output(["git", "status", "--short"]) == b""
    assert subprocess.check_output(
        ["git", "log", "-2", "--format=%s"], text=True
    ).split("\n")[:2] == [
        "Rename stage loop to copy",
        "Rename stage make-data to gen",
    ]
    with open("calkit.yaml") as f:
        text = f.read()
    assert "# Makes the data\n    gen:" in text
    assert "    stage: copy\n" in text
    assert "from_stage_outputs: gen\n" in text
    assert os.path.isfile(".calkit/stage-commands/gen.sh")
    assert not os.path.exists(".calkit/stage-commands/make-data.sh")
    with open("dvc.lock") as f:
        lock = calkit.ryaml.load(f)
    assert list(lock["stages"]) == ["gen", "copy@1", "copy@2"]
    assert sorted(calkit.read_stage_runs()) == ["copy@1", "copy@2", "gen"]
    out = subprocess.check_output(["calkit", "status"], text=True)
    assert "Pipeline is up to date." in out
    subprocess.check_call(["calkit", "check", "stage-runs"])
    # What can't be renamed isn't
    for args in [
        ["missing", "other"],
        ["gen", "copy"],
        ["gen", "has space"],
        ["gen", "a@b"],
    ]:
        res = subprocess.run(
            ["calkit", "rename", "stage"] + args, capture_output=True
        )
        assert res.returncode != 0
    # A scheduler's job, and its log, are named after it
    if sys.platform == "win32":
        return
    ck_info = calkit.load_calkit_info()
    ck_info["environments"] = {"cluster": {"kind": "slurm"}}
    ck_info["pipeline"]["stages"]["sim"] = {
        "kind": "shell-command",
        "environment": "cluster",
        "command": "echo hi > sim.txt",
        "outputs": [{"path": "sim.txt", "storage": "git"}],
    }
    calkit.save_calkit_info(ck_info)
    subprocess.check_call(["calkit", "run"])
    subprocess.check_call(["git", "add", "-A"])
    subprocess.check_call(["git", "commit", "-m", "Run pipeline"])
    assert os.path.isfile(".calkit/scheduler/logs/sim.out")
    out = subprocess.check_output(
        ["calkit", "rename", "stage", "sim", "simulate", "--no-commit"],
        text=True,
    )
    assert (
        "Moved .calkit/scheduler/logs/sim.out to "
        ".calkit/scheduler/logs/simulate.out" in out
    )
    assert "calkit.yaml" in calkit.git.get_changed_files()
    with open("dvc.lock") as f:
        lock = calkit.ryaml.load(f)
    assert "--name simulate " in lock["stages"]["simulate"]["cmd"]
    out = subprocess.check_output(["calkit", "status"], text=True)
    assert "Pipeline is up to date." in out


def test_rename_environment(tmp_dir, monkeypatch):
    monkeypatch.setenv("CALKIT_MOCK_SCHEDULER", "1")
    subprocess.check_call(["git", "init"])
    subprocess.check_call(["calkit", "init"])
    ck_yaml = """\
name: renames
environments:
  # Python
  py:
    kind: uv-venv
    path: requirements.txt
    python: "3.12"
  py2:
    kind: uv-venv
    path: py2/requirements.txt
    python: "3.12"
  box:
    kind: docker
    path: Dockerfile
notebooks:
  - path: nb.ipynb
    environment: py
pipeline:
  stages:
    hello:
      kind: shell-command
      environment: py
      command: echo hi -e py > hello.txt
      outputs:
        - path: hello.txt
          storage: git
    each:
      kind: shell-command
      environment: "{env}"
      command: echo {n} > each-{n}.txt
      iterate_over:
        - arg_name: [env, n]
          values: [[py, 1], [py2, 2]]
      outputs:
        - path: each-{n}.txt
          storage: git
"""
    with open("calkit.yaml", "a") as f:
        f.write(ck_yaml)
    os.makedirs("py2")
    for path in ["requirements.txt", "py2/requirements.txt", "Dockerfile"]:
        with open(path, "w") as f:
            f.write("")
    subprocess.check_call(["calkit", "run"])
    subprocess.check_call(["git", "add", "-A"])
    subprocess.check_call(["git", "commit", "-m", "Run pipeline"])
    lock_names = list(calkit.read_stage_runs())
    # A dry run changes nothing
    out = subprocess.check_output(
        ["calkit", "rename", "env", "py", "main", "--dry-run"], text=True
    )
    assert "pipeline.stages.hello.environment: py -> main" in out
    assert "Would move .calkit/env-locks/py to .calkit/env-locks/main" in out
    assert subprocess.check_output(["git", "status", "--short"]) == b""
    # Renaming it moves its lock and updates the runs of the stages using
    # it, including an iterated stage's item, so nothing reruns
    subprocess.check_call(["calkit", "rename", "environment", "py", "main"])
    assert subprocess.check_output(["git", "status", "--short"]) == b""
    assert subprocess.check_output(
        ["git", "log", "-1", "--format=%s"], text=True
    ) == ("Rename environment py to main\n")
    with open("calkit.yaml") as f:
        text = f.read()
    assert "  # Python\n  main:\n" in text
    assert "values: [[main, 1], [py2, 2]]" in text
    ck_info = calkit.load_calkit_info()
    assert ck_info["notebooks"][0]["environment"] == "main"
    assert ck_info["pipeline"]["stages"]["hello"]["environment"] == "main"
    assert os.path.isdir(".calkit/env-locks/main")
    assert not os.path.exists(".calkit/env-locks/py")
    with open(".calkit/env-spec-hashes.json") as f:
        assert ".calkit/env-locks/main" in json.load(f)
    # But not where the command it runs names it
    with open("dvc.lock") as f:
        lock = calkit.ryaml.load(f)
    hello_cmd = lock["stages"]["hello"]["cmd"]
    assert "-n main " in hello_cmd
    assert "echo hi -e py >" in hello_cmd
    renamed = [n.replace("@py-", "@main-") for n in lock_names]
    assert sorted(calkit.read_stage_runs()) == sorted(renamed)
    out = subprocess.check_output(["calkit", "status"], text=True)
    assert "Pipeline is up to date." in out
    subprocess.check_call(["calkit", "check", "stage-runs"])
    # A Docker image named after it keeps its name
    out = subprocess.check_output(
        ["calkit", "mv", "env", "box", "container", "--no-commit"], text=True
    )
    assert "environments.container.image: renames.box (added)" in out
    assert "calkit.yaml" in calkit.git.get_changed_files()
    # What can't be renamed isn't
    for args in [
        ["missing", "other"],
        ["main", "py2"],
        ["main", "a:b"],
        ["main", "_main"],
    ]:
        res = subprocess.run(
            ["calkit", "rename", "env"] + args, capture_output=True
        )
        assert res.returncode != 0
    # One that's part of another, e.g., a cluster's
    if sys.platform == "win32":
        return
    subprocess.check_call(["git", "checkout", "calkit.yaml"])
    ck_info = calkit.load_calkit_info()
    ck_info["environments"]["cluster"] = {"kind": "slurm"}
    ck_info["pipeline"]["stages"]["hello"]["environment"] = "cluster:main"
    calkit.save_calkit_info(ck_info)
    subprocess.check_call(["calkit", "run"])
    subprocess.check_call(["git", "add", "-A"])
    subprocess.check_call(["git", "commit", "-m", "Run on cluster"])
    out = subprocess.check_output(
        ["calkit", "rename", "env", "cluster", "hpc"], text=True
    )
    assert "pipeline.stages.hello.environment: cluster:main -> hpc:main" in out
    with open("dvc.lock") as f:
        lock = calkit.ryaml.load(f)
    assert "--environment hpc " in lock["stages"]["hello"]["cmd"]
    out = subprocess.check_output(["calkit", "status"], text=True)
    assert "Pipeline is up to date." in out
    subprocess.check_call(["calkit", "check", "stage-runs"])


def test_rename_path_commits_nothing_unrelated(tmp_dir):
    subprocess.check_call(["git", "init"])
    subprocess.check_call(["calkit", "init"])
    head = calkit.git.get_repo().head.commit.hexsha
    # An untracked file nothing refers to leaves nothing to commit, so what
    # the user staged for something else stays staged
    for path in ["notes.txt", "other.txt"]:
        with open(path, "w") as f:
            f.write("x\n")
    subprocess.check_call(["git", "add", "other.txt"])
    subprocess.check_call(["calkit", "mv", "path", "notes.txt", "todo.txt"])
    assert os.path.isfile("todo.txt")
    assert calkit.git.get_repo().head.commit.hexsha == head
    assert calkit.git.get_staged_files() == ["other.txt"]


def test_rename_path_points_out_embedded_args(tmp_dir):
    subprocess.check_call(["git", "init"])
    subprocess.check_call(["calkit", "init"])
    ck_info = calkit.load_calkit_info()
    ck_info["pipeline"] = {
        "stages": {
            "plot": {
                "kind": "python-script",
                "script_path": "plot.py",
                "environment": "_system",
                "args": ["--input=data/raw.csv", "--mode=data-raw"],
            }
        }
    }
    calkit.save_calkit_info(ck_info)
    os.makedirs("data")
    for path in ["plot.py", "data/raw.csv"]:
        with open(path, "w") as f:
            f.write("\n")
    # A path in an arg with more around it isn't changed, but pointed out
    out = subprocess.check_output(
        ["calkit", "mv", "path", "data/raw.csv", "data/in.csv", "--dry-run"],
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert "Stage 'plot' has --input=data/raw.csv in its args" in out
    assert "--mode=data-raw" not in out


def test_rename_path_edge_cases(tmp_dir):
    def git(*args):
        return subprocess.check_output(["git", *args], text=True)

    def write(path, text):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def read(path):
        with open(path) as f:
            return f.read()

    def rename(*args, fails=False):
        res = subprocess.run(
            ["calkit", "rename", *args], capture_output=True, text=True
        )
        assert (res.returncode != 0) == fails, res.stdout + res.stderr
        assert "Traceback" not in res.stderr
        return " ".join((res.stdout + res.stderr).split())

    def get_committed():
        return git(
            "show", "--name-only", "--no-renames", "--format=", "HEAD"
        ).split()

    git("init")
    subprocess.check_call(["calkit", "init"])
    ck_yaml = (
        "title: x\npipeline:\n  stages:\n    run:\n"
        "      kind: python-script\n      environment: _system\n"
        "      wdir: run\n      script_path: r.py\n"
    )
    write("calkit.yaml", ck_yaml)
    write("run/r.py", "print(1)\n")
    write(".gitignore", "secret.txt\n")
    for name in ["r1", "r2", "r[0-9]"]:
        write(f"data/{name}.csv", name)
    for path in ["a.txt", "stage", ".gitmodules", "data/x.txt"]:
        write(path, "")
    git("add", "-A")
    git("commit", "-m", "Add files")
    # Options can come first, and a file can be named like a subcommand
    assert "Would move stage to s2" in rename("--dry-run", "stage", "s2")
    rename("stage", "s2")
    rename("s2", "stage")
    assert "Stage 'a' doesn't exist" in rename(
        "--dry-run", "stage", "a", "b", fails=True
    )
    assert "Can't rename a 'figure'" in rename("figure", "a", "b", fails=True)
    # Only what's named is committed, not what its name would match as a
    # pattern, or submodules' settings
    write("data/r1.csv", "changed")
    write(".gitmodules", "# Changed\n")
    # Click expands patterns itself on Windows, so there it's a plain name
    name = "r2" if sys.platform == "win32" else "r[0-9]"
    rename(f"data/{name}.csv", "data/all.csv")
    assert get_committed() == ["data/all.csv", f"data/{name}.csv"]
    git("checkout", ".")
    # A file ignored by its name anywhere still is under another
    write("d/secret.txt", "")
    rename("d/secret.txt", "d/key.txt")
    assert read(".gitignore") == "secret.txt\n/d/key.txt\n"
    assert git("status", "--short") == ""
    if sys.platform != "win32":
        # A link isn't what it points to
        write("d/secret.txt", "precious")
        os.symlink("secret.txt", "d/latest.txt")
        rename("d/latest.txt", "d/secret.txt", fails=True)
        assert read("d/secret.txt") == "precious"
        os.remove("d/latest.txt")
        # Nor is a folder's link part of a path Git can track
        os.symlink("data", "link")
        git("add", "link")
        git("commit", "-m", "Add link")
        rename("a.txt", "link/")
        assert get_committed() == ["a.txt", "data/a.txt"]
        assert git("status", "--short") == ""
        rename("data/a.txt", "a.txt")
    if os.path.exists("DATA"):
        # Written another way than on disk, where case is ignored
        rename("Data/X.txt", "data/y.txt")
        assert get_committed() == ["data/x.txt", "data/y.txt"]
        rename("data/y.txt", "data/x.txt")
        # Only the case changing, which has to be in the commit too
        rename("data/x.txt", "data/X.txt")
        assert get_committed() == ["data/X.txt", "data/x.txt"]
        rename("data/X.txt", "data/x.txt")
        assert git("status", "--short") == ""
    # What can't work changes nothing
    commit_sha = git("rev-parse", "HEAD")
    write(".calkit/imports.json", "<<<<<<<")
    assert "isn't valid JSON" in rename("a.txt", "b.txt", fails=True)
    os.remove(".calkit/imports.json")
    write("big.bin.dvc", "outs: []\n")
    assert "move that instead" in rename("big.bin.dvc", "b", fails=True)
    os.remove("big.bin.dvc")
    assert "isn't a folder" in rename("a.txt", "archive/", fails=True)
    # A stage can't run a script outside its folder
    assert "wouldn't be valid" in rename("run/r.py", "lib/r.py", fails=True)
    git("checkout", "-qb", "other")
    git("commit", "-qm", "Other", "--allow-empty")
    git("checkout", "-q", "-")
    git("merge", "-q", "--no-ff", "--no-commit", "other")
    assert "Finish the merge first" in rename("a.txt", "b.txt", fails=True)
    git("merge", "--abort")
    assert git("rev-parse", "HEAD") == commit_sha
    assert git("status", "--short") == ""
    # One that can't be committed is left staged, and says so
    if sys.platform != "win32":
        write(".git/hooks/pre-commit", "#!/bin/sh\nexit 1\n")
        os.chmod(".git/hooks/pre-commit", 0o755)
        assert "not committed" in rename("a.txt", "b.txt", fails=True)
        assert git("status", "--short") == "R  a.txt -> b.txt\n"


def test_rename_stage_in_references(tmp_dir):
    def get_stage(name, command, out, more=""):
        return (
            f"    {name}:\n      kind: shell-command\n"
            f"      environment: _system\n      command: {command}\n{more}"
            f"      outputs:\n        - path: {out}\n"
            "          storage: git\n"
        )

    items = "      iterate_over:\n        - arg_name: n\n          values: [1, 2]\n"
    ck_yaml = (
        "title: x\nparameters:\n  stage: sim\nsubprojects:\n  - path: sub\n"
        "pipeline:\n  stages:\n"
        + get_stage("sim", "echo $((1 + {n})) > s{n}.txt", "s{n}.txt", items)
        + get_stage(
            "one",
            "echo $((1 + 1)) > one.txt",
            "one.txt",
            "      inputs:\n        - from_stage_outputs: sim@1\n",
        )
        + get_stage(
            "each",
            "cat s{n}.txt > e{n}.txt",
            "e{n}.txt",
            items + '      inputs:\n        - from_stage_outputs: "sim@{n}"\n',
        )
        + get_stage(
            "found",
            "cat a.txt > b.txt",
            "b.txt",
            "      wdir: lib\n      detect_inputs: [x.py]\n",
        )
    )
    subprocess.check_call(["git", "init"])
    subprocess.check_call(["calkit", "init"])
    for path, text in {
        "calkit.yaml": ck_yaml,
        "lib/a.txt": "1\n",
        "lib/x.py": "print(open('a.txt').read())\n",
        "sub/calkit.yaml": "name: sub\npipeline:\n  stages:\n"
        + get_stage("sim", "echo $((1 + 1)) > a.txt", "a.txt"),
    }.items():
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
    # A subproject with its own DVC repo and a stage of the same name
    subprocess.check_call(["dvc", "init", "--subdir", "-q"], cwd="sub")
    subprocess.check_call(["calkit", "run"])
    subprocess.check_call(["git", "add", "-A"])
    subprocess.check_call(["git", "commit", "-m", "Run"])
    subprocess.check_call(["calkit", "rename", "stage", "sim", "model"])
    subprocess.check_call(["calkit", "rename", "stage", "found", "detect"])
    with open("calkit.yaml") as f:
        text = f.read()
    assert "from_stage_outputs: model@1" in text
    assert 'from_stage_outputs: "model@{n}"' in text
    assert "parameters:\n  stage: sim\n" in text
    assert os.path.isfile("lib/.calkit/detected-inputs/detect.json")
    out = subprocess.check_output(["calkit", "status"], text=True)
    assert "Pipeline is up to date." in out
    assert subprocess.check_output(["git", "status", "--short"]) == b""
    # Only its case changing, along with the file its command is kept in
    subprocess.check_call(["calkit", "rename", "stage", "one", "One"])
    assert subprocess.check_output(["git", "status", "--short"]) == b""
    files = subprocess.check_output(
        ["git", "ls-tree", "-r", "--name-only", "HEAD"], text=True
    )
    assert "stage-commands/One" in files
    assert "stage-commands/one" not in files
    out = subprocess.check_output(["calkit", "status"], text=True)
    assert "Pipeline is up to date." in out
    # A subproject's can be renamed by the name it's shown with
    subprocess.check_call(["calkit", "rename", "stage", "sub:sim", "go"])
    with open("sub/calkit.yaml") as f:
        assert "    go:\n" in f.read()
    assert subprocess.check_output(["git", "status", "--short"]) == b""


def test_rename_environment_in_iterations(tmp_dir):
    def rename(*args, fails=False):
        res = subprocess.run(
            ["calkit", "rename", "env", *args], capture_output=True, text=True
        )
        assert (res.returncode != 0) == fails, res.stdout + res.stderr
        return " ".join((res.stdout + res.stderr).split())

    def write(path, text):
        with open(path, "w") as f:
            f.write(text)

    ck_yaml = """\
title: x
environments:
  py:
    kind: uv-venv
    path: requirements.txt
    python: "3.12"
  py2:
    kind: uv-venv
    path: requirements2.txt
    python: "3.12"
pipeline:
  stages:
    pairs:
      kind: shell-command
      environment: "{e}"
      command: echo {n} > p{n}.txt
      iterate_over:
        - arg_name: [e, n]
          values: [[py, 1], [py2, 2]]
      outputs:
        - path: p{n}.txt
          storage: git
    reads:
      kind: shell-command
      environment: _system
      command: cat p1.txt > reads.txt
      inputs:
        - from_stage_outputs: pairs@py-1
      outputs:
        - path: reads.txt
          storage: git
    rows:
      kind: shell-command
      environment: "{row.env}"
      command: echo {row.name} > r{row.name}.txt
      iterate_over:
        - arg_name: row
          values: [{name: x, env: py}, {name: y, env: py2}]
      outputs:
        - path: r{row.name}.txt
          storage: git
    some:
      kind: shell-command
      environment: "{e}"
      command: echo {n} > s{n}.txt
      iterate_over:
        - arg_name: e
          values: [py, py2]
          exclude: [{e: py, n: 1}, {e: py2, n: 2}]
        - arg_name: n
          values: [1, 2]
      outputs:
        - path: s{n}.txt
          storage: git
    found:
      kind: shell-command
      environment: "{e}"
      command: echo {n} > f{n}.txt
      detect_inputs: [x.py]
      iterate_over:
        - arg_name: [e, n]
          values: [[py, 1], [py2, 2]]
      outputs:
        - path: f{n}.txt
          storage: git
    plain:
      kind: shell-command
      environment: py
      command: echo 1 > plain.txt
      detect_inputs: [x.py]
      outputs:
        - path: plain.txt
          storage: git
"""
    subprocess.check_call(["git", "init"])
    subprocess.check_call(["calkit", "init"])
    write("calkit.yaml", ck_yaml)
    write("x.py", "print(open('a.txt').read())\n")
    write("a.txt", "1\n")
    write("requirements.txt", "")
    write("requirements2.txt", "")
    subprocess.check_call(["calkit", "run"])
    subprocess.check_call(["git", "add", "-A"])
    subprocess.check_call(["git", "commit", "-m", "Run"])
    rename("py", "main")
    with open("calkit.yaml") as f:
        text = f.read()
    assert "[[main, 1], [py2, 2]]" in text
    assert "from_stage_outputs: pairs@main-1" in text
    assert "{name: x, env: main}" in text
    assert "exclude: [{e: main, n: 1}, {e: py2, n: 2}]" in text
    assert os.path.isfile(".calkit/detected-inputs/found/main-1.json")
    out = subprocess.check_output(["calkit", "status"], text=True)
    assert "Pipeline is up to date." in out, out
    assert subprocess.check_output(["git", "status", "--short"]) == b""
    # Where one is named some other way, e.g., by a parameter, the pipeline
    # wouldn't compile, so nothing changes
    text = text.replace(
        "title: x\n", "title: x\nparameters:\n  envs: [main]\n"
    )
    text += """\
    params:
      kind: shell-command
      environment: "{e}"
      command: echo 1 > param.txt
      iterate_over:
        - arg_name: e
          values:
            - parameter: envs
      outputs:
        - path: param.txt
          storage: git
"""
    write("calkit.yaml", text)
    subprocess.check_call(["git", "commit", "-qam", "Add stage"])
    assert "wouldn't compile" in rename("main", "py", fails=True)
    assert subprocess.check_output(["git", "status", "--short"]) == b""


def test_rename_subproject(tmp_dir):
    def git(*args):
        return subprocess.check_output(["git", *args], text=True)

    def write(files):
        for path, text in files.items():
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            with open(path, "w") as f:
                f.write(text)

    def read(path):
        with open(path) as f:
            return f.read()

    def rename(*args, cwd="."):
        return subprocess.check_output(
            ["calkit", "mv", *args],
            stderr=subprocess.STDOUT,
            text=True,
            cwd=cwd,
        )

    def get_stage(name, inp, out, command):
        return (
            f"pipeline:\n  stages:\n    {name}:\n"
            "      kind: shell-command\n      environment: _system\n"
            f"      command: {command}\n      inputs:\n        - {inp}\n"
            f"      outputs:\n        - path: {out}\n"
            "          storage: git\n"
        )

    git("init")
    subprocess.check_call(["calkit", "init"])
    files = {
        "calkit.yaml": (
            "name: parent\nsubprojects:\n  - path: old\n  - path: other\n"
            "figures:\n  - path: old/fig.txt\n    title: From old\n"
        ),
        "shared/in.txt": "1\n",
        "old/calkit.yaml": "name: old\ntitle: Old\n"
        + get_stage(
            "make",
            "../shared/in.txt",
            "fig.txt",
            "cat ../shared/in.txt > fig.txt",
        )
        + (
            "    paper:\n      kind: latex\n      environment: _system\n"
            "      target_path: paper/main.tex\n"
        ),
        "old/paper/main.tex": (
            "\\ckfigure{fig.txt}\n\\input{../../shared/a.tex}\n"
        ),
        "shared/a.tex": "Text\n",
        "old/.calkit/imports.json": json.dumps({"data.csv": {"md5": "a"}}),
        "old/data.csv": "1\n",
        "other/calkit.yaml": "name: other\n"
        + get_stage("copy", "../old/fig.txt", "b.txt", "echo 1 > b.txt"),
        "notes.md": "See old/calkit.yaml, an old idea, and gold/x.\n",
    }
    write(files)
    subprocess.check_call(["calkit", "run", "old:make", "other"])
    git("add", "-A")
    git("commit", "-m", "Run")
    # A dry run changes nothing
    res = subprocess.run(["calkit", "mv", "subproject", "shared", "x"])
    assert res.returncode != 0
    out = rename("subproject", "old", "new", "--dry-run")
    assert "Would move old to new" in out
    assert "notes.md:1" in out
    assert "calkit.yaml:" not in out.split("mentioned in these")[1]
    assert git("status", "--short") == ""
    # Everything that refers to it is updated, in every project, including
    # its name, and committed
    out = rename("old", "new")
    assert "- notes.md:1" in out
    assert "Update" in out and "name: old -> new" in out
    assert git("status", "--short") == ""
    assert not os.path.exists("old")
    assert read("calkit.yaml") == files["calkit.yaml"].replace(
        "path: old", "path: new"
    )
    assert read("new/calkit.yaml") == files["old/calkit.yaml"].replace(
        "name: old", "name: new"
    )
    assert "../new/fig.txt" in read("other/calkit.yaml")
    assert "../new/fig.txt" in read("other/dvc.yaml")
    assert read("new/paper/main.tex") == files["old/paper/main.tex"]
    # What it doesn't use still doesn't rerun
    status = json.loads(
        subprocess.check_output(["calkit", "status", "--json"], text=True)
    )
    assert "new:make" not in status["pipeline"]["stale_stages"]
    # From inside it, somewhere deeper, where paths out of it change
    if sys.platform == "win32":
        # A folder a program is running in can't be moved there
        out = rename("new", "studies/pilot")
    else:
        out = rename("../new", "../studies/pilot", cwd="new")
    assert "check the paths outside it" in out
    text = read("studies/pilot/calkit.yaml")
    assert "name: pilot\ntitle: Old\n" in text
    assert "- ../../shared/in.txt" in text and "- path: fig.txt" in text
    assert "\\input{../../../shared/a.tex}" in read(
        "studies/pilot/paper/main.tex"
    )
    assert "\\ckfigure{fig.txt}" in read("studies/pilot/paper/main.tex")
    assert git("status", "--short") == ""
    # A file in it is updated in its own project and the others, along with
    # where Calkit recorded it came from, wherever it's moved from
    rename("data.csv", "raw.csv", cwd="studies/pilot")
    assert json.loads(read("studies/pilot/.calkit/imports.json")) == {
        "raw.csv": {"md5": "a"}
    }
    rename("shared/in.txt", "shared/input.txt")
    assert "- ../../shared/input.txt" in read("studies/pilot/calkit.yaml")
    rename("studies/pilot/fig.txt", "studies/pilot/plot.txt", "--force")
    assert "path: studies/pilot/plot.txt" in read("calkit.yaml")
    assert "- path: plot.txt" in read("studies/pilot/calkit.yaml")
    assert "../studies/pilot/plot.txt" in read("other/calkit.yaml")
    assert "\\ckfigure{plot.txt}" in read("studies/pilot/paper/main.tex")
    assert git("status", "--short") == ""
    # A name that isn't its folder's is kept, and so is one a hub has it by
    text = read("other/calkit.yaml")
    for start in ["name: x\n", "name: other\nhub: https://calkit.io\n"]:
        write({"other/calkit.yaml": text.replace("name: other\n", start)})
        rename("other", "another", "--no-commit")
        assert read("another/calkit.yaml").startswith(start)
        if "hub" not in start:
            rename("another", "other", "--no-commit")
    git("add", "-A")
    git("commit", "-m", "Rename")
    # What's Calkit's can't be moved in a subproject either, and one that's
    # a repo of its own has to be changed from there
    for args in [
        ["another/calkit.yaml", "another/x.yaml"],
        ["another/.calkit", "another/x"],
    ]:
        res = subprocess.run(["calkit", "mv", *args], capture_output=True)
        assert res.returncode != 0
    write({"lib/a.txt": "1\n"})
    subprocess.check_call(["git", "init"], cwd="lib")
    res = subprocess.run(
        ["calkit", "mv", "lib/a.txt", "lib/b.txt"],
        capture_output=True,
        text=True,
    )
    assert res.returncode != 0
    assert "lib is a Git repo of its own" in res.stderr + res.stdout
    # One with its own DVC repo moves its files with that
    subprocess.check_call(["dvc", "init", "--subdir", "-q"], cwd="another")
    write({"another/big.csv": "1\n"})
    subprocess.check_call(["dvc", "add", "-q", "big.csv"], cwd="another")
    git("add", "another")
    git("commit", "-m", "Add data")
    rename("another/big.csv", "another/large.csv")
    assert os.path.isfile("another/large.csv.dvc")
    assert os.path.isfile("another/large.csv")
    rename("another", "isolated")
    assert os.path.isfile("isolated/large.csv")
    assert "path: isolated" in read("calkit.yaml")
    assert git("status", "--short", "--", ":!lib") == ""


def test_rename_stage_with_detected_inputs(tmp_dir):
    subprocess.check_call(["git", "init"])
    subprocess.check_call(["calkit", "init"])
    os.makedirs("src")
    for path, text in {
        "a.txt": "1\n",
        "src/x.py": "print(open('a.txt').read())\n",
        "calkit.yaml": """\
pipeline:
  stages:
    old:
      kind: shell-command
      environment: _system
      command: echo {n} > out-{n}.txt
      detect_inputs: [src/x.py]
      iterate_over:
        - arg_name: n
          values: [1, 2]
      outputs:
        - path: out-{n}.txt
          storage: git
    one:
      kind: shell-command
      environment: _system
      command: echo 1 > one.txt
      detect_inputs: [src/x.py]
      outputs:
        - path: one.txt
          storage: git
""",
    }.items():
        with open(path, "w") as f:
            f.write(text)
    subprocess.check_call(["calkit", "run"])
    subprocess.check_call(["git", "add", "-A"])
    subprocess.check_call(["git", "commit", "-m", "Run"])
    # What was detected for it is kept, so it isn't detected or run again
    subprocess.check_call(["calkit", "mv", "stage", "old", "new"])
    subprocess.check_call(["calkit", "mv", "stage", "one", "uno"])
    assert os.path.isfile(".calkit/detected-inputs/uno.json")
    assert not os.path.exists(".calkit/detected-inputs/one.json")
    assert not os.path.exists(".calkit/detected-inputs/old")
    out = subprocess.check_output(["calkit", "status"], text=True)
    assert "Pipeline is up to date." in out
    assert subprocess.check_output(["git", "status", "--short"]) == b""
    # The files to detect from move too
    subprocess.check_call(["calkit", "mv", "src/x.py", "src/y.py"])
    with open("calkit.yaml") as f:
        assert f.read().count("detect_inputs: [src/y.py]") == 2


def test_rename_markdown_stage(tmp_dir, monkeypatch):
    if sys.platform == "win32":
        return
    monkeypatch.setenv("CALKIT_MOCK_SCHEDULER", "1")
    monkeypatch.setenv("MY_VAR", "1")
    subprocess.check_call(["git", "init"])
    subprocess.check_call(["calkit", "init"])
    ck_yaml = """\
environments:
  cluster:
    kind: slurm
    inputs:
      - kind: env-var
        name: MY_VAR
pipeline:
  stages:
    doc:
      kind: markdown
      target_path: README.md
    greet:
      kind: shell-command
      environment: _system
      command: echo --name doc > greet.txt
      outputs:
        - path: greet.txt
          storage: git
"""
    with open("calkit.yaml", "a") as f:
        f.write(ck_yaml)
    with open("README.md", "w") as f:
        f.write(
            "# Doc\n\n"
            "```bash calkit stage name=sub environment=cluster "
            "outputs=[out.txt]\n"
            "echo hi > out.txt\n"
            "```\n"
        )
    subprocess.check_call(["calkit", "run"])
    subprocess.check_call(["git", "add", "-A"])
    subprocess.check_call(["git", "commit", "-m", "Run pipeline"])
    env_vars = os.listdir(".calkit/env-vars")
    assert len(env_vars) == 1 and env_vars[0].startswith("doc_sub-")
    assert os.path.isfile(".calkit/scheduler/logs/doc/sub.out")
    # What's kept by the names of the stages the file declares is renamed
    # with them, so they don't rerun, but not a --name of the user's own
    subprocess.check_call(["calkit", "rename", "stage", "doc", "paper"])
    env_vars = os.listdir(".calkit/env-vars")
    assert len(env_vars) == 1 and env_vars[0].startswith("paper_sub-")
    assert os.path.isfile(".calkit/scheduler/logs/paper/sub.out")
    assert not os.path.exists(".calkit/scheduler/logs/doc")
    with open("dvc.lock") as f:
        lock = calkit.ryaml.load(f)
    cmd = lock["stages"]["paper/sub"]["cmd"]
    assert "--name paper/sub " in cmd
    assert f".calkit/env-vars/{env_vars[0]}" in cmd
    assert "--name doc " in lock["stages"]["greet"]["cmd"]
    out = subprocess.check_output(["calkit", "status"], text=True)
    assert "Pipeline is up to date." in out
    assert subprocess.check_output(["git", "status", "--short"]) == b""


def test_rename_environment_with_defaults(tmp_dir):
    subprocess.check_call(["git", "init"])
    subprocess.check_call(["calkit", "init"])
    # What leaves out its environment uses the default, so isn't changed
    ck_info = calkit.load_calkit_info()
    ck_info["environments"] = {"py": {"kind": "uv-venv", "path": "req.txt"}}
    ck_info["notebooks"] = [{"path": "nb.ipynb"}]
    ck_info["pipeline"] = {
        "stages": {
            "doc": {
                "kind": "word-to-pdf",
                "word_doc_path": "doc.docx",
            },
            "paper": {
                "kind": "latex",
                "environment": "_system",
                "target_path": "paper.tex",
                "diff_filter": {"script_path": "filter.py"},
            },
            "plot": {
                "kind": "python-script",
                "environment": "py",
                "script_path": "plot.py",
            },
        }
    }
    calkit.save_calkit_info(ck_info)
    subprocess.check_call(["calkit", "mv", "env", "py", "main", "--dry"])
    subprocess.check_call(["calkit", "mv", "env", "py", "main", "--no-commit"])
    ck_info = calkit.load_calkit_info()
    stages = ck_info["pipeline"]["stages"]
    assert stages["plot"]["environment"] == "main"
    assert "environment" not in stages["doc"]
    assert "environment" not in stages["paper"]["diff_filter"]
    assert ck_info["notebooks"] == [{"path": "nb.ipynb"}]


def test_edit_calkit_args():
    def rename(cmd: str) -> str:
        return _edit_calkit_args(
            cmd,
            lambda part: ENV_FLAG_RE.sub(
                lambda m: (
                    m.group("passed")
                    or m.group("flag")
                    + ("main" if m.group("env") == "py" else m.group("env"))
                ),
                part,
            ),
        )

    # Calkit's own commands, including one a scheduler's job runs, but not
    # what they run, nor args they pass on
    assert rename("calkit xenv -n py --no-check -- grep -e py x.txt") == (
        "calkit xenv -n main --no-check -- grep -e py x.txt"
    )
    assert rename(
        "calkit scheduler batch --name s --environment hpc --command -- "
        "calkit xenv -n py --no-check -- run --env=py"
    ) == (
        "calkit scheduler batch --name s --environment hpc --command -- "
        "calkit xenv -n main --no-check -- run --env=py"
    )
    assert rename(
        "calkit latex diff -e py --filter-env=py --filter-arg -e "
        "--filter-arg --env=py"
    ) == (
        "calkit latex diff -e main --filter-env=main --filter-arg -e "
        "--filter-arg --env=py"
    )
    assert rename("calkit slurm batch --setup 'conda -n py' -e py") == (
        "calkit slurm batch --setup 'conda -n py' -e main"
    )
    assert rename("grep -e py x.txt") == "grep -e py x.txt"


def test_rename_environment_keeps_venv_prefixes(tmp_dir):
    import calkit.environments

    subprocess.check_call(["git", "init"])
    subprocess.check_call(["calkit", "init"])
    # Venvs with specs in one folder are each kept under their own names,
    # so pinning one's prefix would free the folder's .venv for another
    ck_info = calkit.load_calkit_info()
    ck_info["environments"] = {
        name: {"kind": "uv-venv", "path": path}
        for name, path in [
            ("a", "env/a.txt"),
            ("b", "env/b.txt"),
            ("d", "other/d.txt"),
        ]
    }
    calkit.save_calkit_info(ck_info)

    def get_prefixes() -> list[str]:
        envs = calkit.load_calkit_info()["environments"]
        return [
            e.get("prefix")
            or calkit.environments.get_default_venv_prefix(
                envs, e["path"], name
            )
            for name, e in envs.items()
        ]

    before = get_prefixes()
    assert before[:2] == [".calkit/envs/a/.venv", ".calkit/envs/b/.venv"]
    subprocess.check_call(["calkit", "mv", "env", "a", "x", "--no-commit"])
    assert get_prefixes() == before
    envs = calkit.load_calkit_info()["environments"]
    assert list(envs) == ["x", "b", "d"]
    assert "prefix" not in envs["d"]


def test_rename_environment_of_scheduled_items(tmp_dir, monkeypatch):
    if sys.platform == "win32":
        return
    monkeypatch.setenv("CALKIT_MOCK_SCHEDULER", "1")
    subprocess.check_call(["git", "init"])
    subprocess.check_call(["calkit", "init"])
    ck_yaml = """\
environments:
  cluster:
    kind: slurm
  py:
    kind: uv-venv
    path: requirements.txt
    python: "3.12"
pipeline:
  stages:
    sim:
      kind: shell-command
      environment: "cluster:{env}"
      command: echo {n} > sim-{n}.txt
      iterate_over:
        - arg_name: [env, n]
          values: [[py, 1]]
      outputs:
        - path: sim-{n}.txt
          storage: git
"""
    with open("calkit.yaml", "a") as f:
        f.write(ck_yaml)
    with open("requirements.txt", "w") as f:
        f.write("")
    subprocess.check_call(["calkit", "run"])
    subprocess.check_call(["git", "add", "-A"])
    subprocess.check_call(["git", "commit", "-m", "Run pipeline"])
    assert os.path.isfile(".calkit/scheduler/logs/sim@py,1.out")
    # An item's job, and its log, are named by the environment too
    subprocess.check_call(["calkit", "rename", "env", "py", "main"])
    assert os.path.isfile(".calkit/scheduler/logs/sim@main,1.out")
    assert not os.path.exists(".calkit/scheduler/logs/sim@py,1.out")
    with open("dvc.lock") as f:
        lock = calkit.ryaml.load(f)
    assert "--name sim@main,1 " in lock["stages"]["sim@main-1"]["cmd"]
    out = subprocess.check_output(["calkit", "status"], text=True)
    assert "Pipeline is up to date." in out
    assert subprocess.check_output(["git", "status", "--short"]) == b""


def test_rename_path_moves_wdir(tmp_dir):
    subprocess.check_call(["git", "init"])
    subprocess.check_call(["calkit", "init"])
    ck_info = calkit.load_calkit_info()
    ck_info["pipeline"] = {
        "stages": {
            "fit": {
                "kind": "shell-command",
                "environment": "_system",
                "wdir": "analysis",
                "command": "cat ../data.csv > fit.txt",
                "inputs": ["../data.csv"],
                "outputs": ["fit.txt"],
            }
        }
    }
    calkit.save_calkit_info(ck_info)
    os.makedirs("analysis")
    with open("data.csv", "w") as f:
        f.write("x\n")
    # Its inputs outside it still point at them, and its command, which
    # isn't changed, is pointed out
    out = subprocess.check_output(
        ["calkit", "mv", "path", "analysis", "nested/analysis", "-f"],
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert "Stage 'fit' runs in nested/analysis now" in out
    stage = calkit.load_calkit_info()["pipeline"]["stages"]["fit"]
    assert stage["wdir"] == "nested/analysis"
    assert stage["inputs"] == ["../../data.csv"]
    assert stage["outputs"] == ["fit.txt"]


def test_rename_path_moves_document_folder(tmp_dir):
    subprocess.check_call(["git", "init"])
    subprocess.check_call(["calkit", "init"])
    ck_info = calkit.load_calkit_info()
    ck_info["pipeline"] = {
        "stages": {
            "build-paper": {
                "kind": "latex",
                "environment": "_system",
                "target_path": "paper/main.tex",
            }
        }
    }
    calkit.save_calkit_info(ck_info)
    paper = (
        "\\documentclass{article}\n"
        "\\usepackage{graphicx}\n"
        "\\begin{document}\n"
        "\\includegraphics{../figures/plot.pdf}\n"
        "\\includegraphics{../figures/missing}\n"
        "\\input{intro}\n"
        "\\end{document}\n"
    )
    for path, content in {
        "paper/main.tex": paper,
        "paper/intro.tex": "Hi\n",
        "figures/plot.pdf": "PDF",
    }.items():
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(content)
    subprocess.check_call(["git", "add", "-A"])
    subprocess.check_call(["git", "commit", "-m", "Add paper"])
    # What it includes that didn't move is pointed at from where it is now,
    # and what isn't there yet is pointed out
    out = subprocess.check_output(
        ["calkit", "mv", "path", "paper", "docs/paper"],
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert "TeX may not find ../figures/missing" in out
    with open("docs/paper/main.tex") as f:
        assert f.read() == paper.replace(
            "{../figures/plot", "{../../figures/plot"
        )
    stage = calkit.load_calkit_info()["pipeline"]["stages"]["build-paper"]
    assert stage["target_path"] == "docs/paper/main.tex"
    assert subprocess.check_output(["git", "status", "--short"]) == b""
