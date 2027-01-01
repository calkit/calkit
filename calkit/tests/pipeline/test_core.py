"""Tests for ``calkit.pipeline``."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import warnings
from pathlib import Path
from typing import Any
from unittest import mock

import git
import pytest

import calkit
import calkit.docker
import calkit.git
import calkit.notebooks
import calkit.pipeline
from calkit.environments import get_env_lock_fpath
from calkit.models.pipeline import LatexStage, Pipeline, StageIteration
from calkit.pipeline import (
    StaleStage,
    collapse_dvc_stages,
    stages_are_similar,
)
from calkit.pipeline.core import (
    _dump_yaml_if_changed,
    _ensure_latex_aux_gitignore,
    _expand_dep_excluding_subprojects,
    _status_target_matches,
    _warn_on_latexmkrc_out_dir_mismatch,
    get_iteration_matrix,
)


def test_stages_are_similar():
    # Test identical Python script stages
    stage1 = {
        "kind": "python-script",
        "script_path": "process.py",
        "args": ["--verbose"],
    }
    stage2 = {
        "kind": "python-script",
        "script_path": "process.py",
        "args": ["--verbose"],
    }
    assert stages_are_similar(stage1, stage2)
    # Test different script paths
    stage3 = {
        "kind": "python-script",
        "script_path": "other.py",
        "args": ["--verbose"],
    }
    assert not stages_are_similar(stage1, stage3)
    # Test different args
    stage4 = {
        "kind": "python-script",
        "script_path": "process.py",
        "args": ["--quiet"],
    }
    assert not stages_are_similar(stage1, stage4)
    # Test different kinds
    stage5 = {"kind": "julia-script", "script_path": "process.py"}
    assert not stages_are_similar(stage1, stage5)
    # Test shell commands
    cmd1 = {"kind": "shell-command", "command": "echo 'Hello World'"}
    cmd2 = {"kind": "shell-command", "command": "echo 'Hello World'"}
    assert stages_are_similar(cmd1, cmd2)
    cmd3 = {"kind": "shell-command", "command": "echo 'Goodbye'"}
    assert not stages_are_similar(cmd1, cmd3)
    # Test notebook stages
    nb1 = {"kind": "jupyter-notebook", "notebook_path": "analysis.ipynb"}
    nb2 = {"kind": "jupyter-notebook", "notebook_path": "analysis.ipynb"}
    assert stages_are_similar(nb1, nb2)
    nb3 = {"kind": "jupyter-notebook", "notebook_path": "other.ipynb"}
    assert not stages_are_similar(nb1, nb3)
    # Test LaTeX stages
    tex1 = {"kind": "latex", "target_path": "paper.tex"}
    tex2 = {"kind": "latex", "target_path": "paper.tex"}
    assert stages_are_similar(tex1, tex2)
    tex3 = {"kind": "latex", "target_path": "thesis.tex"}
    assert not stages_are_similar(tex1, tex3)
    # Test MATLAB command
    mat1 = {"kind": "matlab-command", "command": "disp('hello')"}
    mat2 = {"kind": "matlab-command", "command": "disp('hello')"}
    assert stages_are_similar(mat1, mat2)
    mat3 = {"kind": "matlab-command", "command": "disp('goodbye')"}
    assert not stages_are_similar(mat1, mat3)
    # Test plain command stages
    command1 = {"kind": "command", "command": "-i figure.mmd -o figure.svg"}
    command2 = {"kind": "command", "command": "-i figure.mmd -o figure.svg"}
    assert stages_are_similar(command1, command2)
    command3 = {"kind": "command", "command": "-i other.mmd -o other.svg"}
    assert not stages_are_similar(command1, command3)


def test_to_dvc():
    # Test typical proper usage
    envs = {
        "py": {
            "kind": "venv",
            "path": "requirements.txt",
            "prefix": ".venv",
        },
        "something": {
            "kind": "conda",
            "path": "environment.yaml",
        },
    }
    ck_info = {
        "environments": envs,
        "pipeline": {
            "stages": {
                "get-data": {
                    "kind": "python-script",
                    "environment": "py",
                    "script_path": "something/my-cool-script.py",
                    "outputs": [
                        "my-output.out",
                        {
                            "path": "something/else.pickle",
                            "storage": "git",
                            "delete_before_run": False,
                        },
                    ],
                }
            }
        },
    }
    stages = calkit.pipeline.to_dvc(ck_info=ck_info, write=False)
    stage = stages["get-data"]
    assert stage["outs"][0] == "my-output.out"
    env_lock = get_env_lock_fpath(
        env=ck_info["environments"]["py"],
        env_name="py",
        as_posix=True,
        for_dvc=True,
    )
    assert env_lock in stage["deps"]
    # TODO: Test other stage types
    # With no environment, the script's own is used, which it's checked to
    # declare once it's there
    ck_info = {
        "environments": envs,
        "pipeline": {
            "stages": {
                "get-data": {
                    "kind": "python-script",
                    "script_path": "something/my-cool-script.py",
                    "outputs": [
                        "my-output.out",
                    ],
                }
            }
        },
    }
    stage = calkit.pipeline.to_dvc(ck_info=ck_info, write=False)["get-data"]
    assert stage["cmd"] == (
        "uv run --locked --script something/my-cool-script.py"
    )
    assert "something/my-cool-script.py.lock" in stage["deps"]
    # Test that we can define inputs from stage outputs
    ck_info = {
        "environments": envs,
        "pipeline": {
            "stages": {
                "get-data": {
                    "kind": "python-script",
                    "environment": "something",
                    "script_path": "something/my-cool-script.py",
                    "outputs": [
                        "my-output.out",
                        {"path": "my-output.csv", "storage": "git"},
                    ],
                },
                "process-data": {
                    "kind": "python-script",
                    "script_path": "something.py",
                    "environment": "py",
                    "inputs": [
                        {"from_stage_outputs": "get-data"},
                        "something.else.txt",
                        # Also named directly, so it's already a dep
                        "my-output.csv",
                    ],
                },
            }
        },
    }
    dvc_stages = calkit.pipeline.to_dvc(ck_info=ck_info, write=False)
    print(dvc_stages)
    deps = dvc_stages["process-data"]["deps"]
    assert "my-output.out" in deps
    assert "something.else.txt" in deps
    assert deps.count("my-output.csv") == 1
    # Test a complex pipeline with iterations and parameters
    ck_info = {
        "environments": envs,
        "parameters": {
            "param1": [{"range": {"start": 5, "stop": 23, "step": 2}}],
            "param2": ["s", "m", "l"],
            "param3": [
                {"range": {"start": 0.1, "stop": 1.1, "step": 0.11}},
                55,
                "something",
            ],
        },
        "pipeline": {
            "stages": {
                "get-data": {
                    "kind": "python-script",
                    "environment": "something",
                    "script_path": "something/my-cool-script.py",
                    "args": ["{my_parameter}"],
                    "outputs": [
                        "my-output.out",
                    ],
                    "iterate_over": [
                        {"arg_name": "my_parameter", "values": [1, 2, 3.5]}
                    ],
                },
                "process-data": {
                    "kind": "python-script",
                    "script_path": "something.py",
                    "args": ["--something", "{param_a}"],
                    "environment": "py",
                    "inputs": ["my-input-{param_a}"],
                    "outputs": ["out-{param_a}.txt"],
                    "iterate_over": [
                        {
                            "arg_name": "param_a",
                            "values": [{"parameter": "param3"}],
                        }
                    ],
                },
            }
        },
    }
    dvc_stages = calkit.pipeline.to_dvc(ck_info=ck_info, write=False)
    matrix = dvc_stages["process-data"]["matrix"]
    assert matrix["param_a"][0] == 0.1
    assert 55 in matrix["param_a"]
    assert "something" in matrix["param_a"]
    outs = dvc_stages["process-data"]["outs"]
    assert outs[0] == "out-${item.param_a}.txt"
    # A flag and its value in one item still splits, with a warning even
    # when it ends in a backslash, and an iterated value with a space in it
    # stays one argument
    ck_info["pipeline"]["stages"] = {
        "plot": {
            "kind": "python-script",
            "script_path": "plot.py",
            "args": [
                "--theta {theta}",
                "--output C:\\tmp\\",
                "--title",
                "{title}",
            ],
            "environment": "py",
            "iterate_over": [
                {"arg_name": "theta", "values": [1]},
                {"arg_name": "title", "values": ["a b"]},
            ],
        }
    }
    with pytest.warns(UserWarning) as record:
        dvc_stages = calkit.pipeline.to_dvc(ck_info=ck_info, write=False)
    messages = [str(w.message) for w in record]
    assert any("['--theta', '{theta}']" in m for m in messages)
    assert any(r"['--output', 'C:\\tmp\\']" in m for m in messages)
    assert dvc_stages["plot"]["cmd"].endswith(
        "plot.py --theta ${item.theta} --output C:\\tmp\\ --title ${item.title}"
    )


def test_to_dvc_calkit_commands_exist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import inspect
    import re
    import shlex
    from typing import Any

    import typer
    import typer.main
    from typer.core import TyperGroup

    import calkit.models.pipeline as models
    from calkit.cli.main.core import app

    monkeypatch.chdir(tmp_path)
    subprocess.check_call(["git", "init", "-q"])
    os.makedirs("paper")
    os.makedirs("site")
    nb = {"cells": [], "metadata": {}, "nbformat": 4, "nbformat_minor": 5}
    for path, text in {
        "paper/main.tex": "\\documentclass{article}\n",
        "doc.qmd": "---\ntitle: x\n---\n",
        "site/myst.yml": "version: 1\n",
        "nb.ipynb": json.dumps(nb),
        "app.py": "import marimo\n",
        "notes.md": "# Notes\n",
        "script.py": "",
        "requirements.txt": "",
        "vals.json": "{}",
        "a.txt": "",
        "fig.svg": "<svg/>",
        "img.xcf": "",
        "deck.pptx": "",
        "letter.docx": "",
    }.items():
        Path(path).write_text(text)
    stages = {
        "py": {
            "kind": "python-script",
            "environment": "py",
            "script_path": "script.py",
        },
        "latex": {
            "kind": "latex",
            "environment": "tex",
            "target_path": "paper/main.tex",
            "diffs": ["main"],
        },
        "quarto": {
            "kind": "quarto",
            "environment": "py",
            "target_path": "doc.qmd",
        },
        "myst": {"kind": "myst", "environment": "py", "target_path": "site"},
        "map": {
            "kind": "map-paths",
            "paths": [{"kind": "file-to-file", "src": "a.txt", "dest": "b"}],
        },
        "j2l": {
            "kind": "json-to-latex",
            "inputs": ["vals.json"],
            "outputs": ["vals.tex"],
        },
        "q2l": {"kind": "questions-to-latex", "outputs": ["questions.tex"]},
        "refs": {"kind": "references-check", "target_path": "paper/main.tex"},
        "nb": {
            "kind": "jupyter-notebook",
            "environment": "py",
            "notebook_path": "nb.ipynb",
        },
        "word": {"kind": "word-to-pdf", "word_doc_path": "letter.docx"},
        "manual": {"kind": "manual-step", "message": "Do it"},
        "inkscape": {
            "kind": "inkscape-export",
            "source_path": "fig.svg",
            "outputs": ["fig.pdf"],
        },
        "gimp": {
            "kind": "gimp-export",
            "source_path": "img.xcf",
            "outputs": ["img.png"],
        },
        "pptx": {
            "kind": "pptx-export",
            "source_path": "deck.pptx",
            "outputs": ["deck.pdf"],
        },
        "mermaid": {
            "kind": "mermaid-export",
            "environment": "js",
            "source_path": "flow.mmd",
            "outputs": ["flow.pdf"],
        },
        "marimo": {
            "kind": "marimo-html-wasm",
            "environment": "py",
            "notebook_path": "app.py",
            "output_dir": "site",
        },
        "proc": {"kind": "procedure", "procedure_name": "prep"},
        "google-slides": {
            "kind": "google-slides-export",
            "url": "https://docs.google.com/presentation/d/1AbCdEfGhIjKlMnOpQrStUv",
            "outputs": ["deck.pdf"],
        },
        "google": {
            "kind": "google-drawings-export",
            "url": "https://docs.google.com/drawings/d/1AbCdEfGhIjKlMnOpQrStUv",
            "outputs": ["drawing.png"],
        },
        "mdpdf": {
            "kind": "markdown-pdf",
            "environment": "tex",
            "target_path": "notes.md",
            "pdf_path": "notes.pdf",
        },
        "mdincludes": {
            "kind": "markdown-includes",
            "environment": "_system",
            "target_path": "notes.md",
        },
        "google-docs": {
            "kind": "google-docs-export",
            "url": "https://docs.google.com/document/d/1AbCdEfGhIjKlMnOpQrStUv",
            "outputs": ["doc.pdf"],
        },
        "google-sheets": {
            "kind": "google-sheets-export",
            "url": "https://docs.google.com/spreadsheets/d/1AbCdEfGhIjKlMnOpQrStUv",
            "outputs": ["sheet.csv"],
        },
        "matlab": {
            "kind": "matlab-script",
            "environment": "ml",
            "script_path": "sim.m",
        },
        "matlab-cmd": {
            "kind": "matlab-command",
            "environment": "ml",
            "command": "disp(1)",
        },
    }
    ck_info = {
        "environments": {
            "tex": {"kind": "texlive"},
            "py": {"kind": "uv-venv", "path": "requirements.txt"},
            "js": {"kind": "npm", "path": "package.json"},
            "ml": {"kind": "matlab"},
        },
        "procedures": {"prep": {"title": "Prep", "steps": [{"summary": "x"}]}},
        "pipeline": {"stages": stages},
    }
    calkit.save_calkit_info(ck_info)
    # Every stage kind compiling to a Calkit command is covered here, so a
    # new one is too, including from a class it extends
    kinds = set()
    for cls in vars(models).values():
        if not (inspect.isclass(cls) and issubclass(cls, models.Stage)):
            continue
        kind = cls.model_fields["kind"].default
        if isinstance(kind, str) and any(
            re.search(r'"calkit [a-z]', inspect.getsource(c))
            for c in cls.__mro__
            if issubclass(c, models.Stage) and c is not models.Stage
        ):
            kinds.add(kind)
    assert kinds <= {s["kind"] for s in stages.values()}
    # Each Calkit command in the compiled pipeline still exists, even if
    # hidden, since renaming one would rerun users' stages
    cli = typer.main.get_command(app)
    dvc_stages = calkit.pipeline.to_dvc(ck_info=ck_info, write=False)
    n_checked = 0
    for name, stage in dvc_stages.items():
        for part in stage["cmd"].split(" -- "):
            words = shlex.split(part)
            if words[:1] != ["calkit"]:
                continue
            command: Any = cli
            for word in words[1:]:
                if not isinstance(command, TyperGroup) or word[0] == "-":
                    break
                sub = command.get_command(typer.Context(command), word)
                assert sub is not None, (name, stage["cmd"])
                command = sub
            assert not isinstance(command, TyperGroup), (name, stage["cmd"])
            n_checked += 1
    assert n_checked > len(stages)


def test_to_dvc_matlab_stages(tmp_dir):
    subprocess.check_call(["git", "init", "-q"])
    envs = {
        "ml": {"kind": "matlab", "release": "R2025b"},
        "oct": {"kind": "octave"},
        "dock": {"kind": "matlab-docker", "version": "R2024b"},
        "cluster": {"kind": "slurm"},
        "lab": {"kind": "system"},
        # With a shell and MATLAB on its PATH, unlike MathWorks' image, whose
        # entrypoint runs MATLAB with whatever it's given
        "box": {"kind": "docker", "image": "my-matlab-image"},
        # A switch is a MATLAB environment if all it may pick are
        "either": {
            "kind": "switch",
            "switch": [
                {"when": [{"os_is": "windows"}], "use": "oct"},
                {"use": "ml"},
            ],
        },
        "mixed": {
            "kind": "switch",
            "switch": [
                {"when": [{"os_is": "windows"}], "use": "box"},
                {"use": "ml"},
            ],
        },
    }
    stages = {
        "sys-script": {
            "kind": "matlab-script",
            "environment": "_system",
            "script_path": "a.m",
            "matlab_path": "src",
        },
        "sys-cmd": {
            "kind": "matlab-command",
            "environment": "_system",
            "command": 'disp("x")',
        },
        "env-script": {
            "kind": "matlab-script",
            "environment": "ml",
            "script_path": "a.m",
        },
        "env-path": {
            "kind": "matlab-script",
            "environment": "ml",
            "script_path": "a.m",
            "matlab_path": ["tests"],
            "env_add_path": "ignore",
        },
        "octave": {
            "kind": "matlab-command",
            "environment": "oct",
            "command": 'disp("x")',
        },
        "docker": {
            "kind": "matlab-script",
            "environment": "dock",
            "script_path": "a.m",
        },
        "slurm": {
            "kind": "matlab-script",
            "environment": "cluster:ml",
            "script_path": "a.m",
            "matlab_path": "tests",
        },
        "machine": {
            "kind": "matlab-command",
            "environment": "lab:ml",
            "command": "disp(1)",
        },
        "machine-sys": {
            "kind": "matlab-command",
            "environment": "lab",
            "command": "disp(1)",
        },
        "in-image": {
            "kind": "matlab-script",
            "environment": "box",
            "script_path": "a.m",
            "matlab_path": "src",
        },
        "switch": {
            "kind": "matlab-script",
            "environment": "either",
            "script_path": "my scripts/a.m",
        },
    }
    dvc_stages = calkit.pipeline.to_dvc(
        ck_info={"environments": envs, "pipeline": {"stages": stages}}
    )
    # What's in dvc.yaml can't change without rerunning users' stages
    assert {name: s["cmd"] for name, s in dvc_stages.items()} == {
        # As before environments, MATLAB as a shell finds it
        "sys-script": (
            "matlab -noFigureWindows -batch "
            "\"addpath(genpath('src')); run('a.m');\""
        ),
        "sys-cmd": 'matlab -noFigureWindows -batch "disp(\\"x\\")"',
        # In an environment, what to run rather than how
        "env-script": "calkit matlab -e ml a.m",
        "env-path": ("calkit matlab -e ml -p tests --env-add-path ignore a.m"),
        "octave": 'calkit matlab -e oct -c "disp(\\"x\\")"',
        "docker": "calkit matlab -e dock --no-env-check a.m",
        "slurm": (
            "calkit scheduler batch --name slurm --environment cluster "
            "--dep a.m --dep .calkit/env-locks/ml.json "
            "--dep .calkit/env-locks/cluster --command -- "
            "calkit matlab -e ml -p tests a.m"
        ),
        "machine": (
            'calkit xenv -n lab --no-check -- calkit matlab -e ml -c "disp(1)"'
        ),
        "machine-sys": (
            "calkit xenv -n lab --no-check -- "
            'matlab -noFigureWindows -batch "disp(1)"'
        ),
        # Another kind of environment has to find MATLAB itself
        "in-image": (
            "calkit xenv -n box --no-check -- matlab -noFigureWindows -batch "
            "\"addpath(genpath('src')); run('a.m');\""
        ),
        "switch": 'calkit matlab -e either "my scripts/a.m"',
    }
    # A switch that may pick a MATLAB environment or another, whose commands
    # differ
    stage = {
        "kind": "matlab-script",
        "environment": "mixed",
        "script_path": "a.m",
    }
    with pytest.raises(ValueError, match="may run in MATLAB environments and"):
        calkit.pipeline.to_dvc(
            ck_info={
                "environments": envs,
                "pipeline": {"stages": {"s": stage}},
            }
        )
    # Combining folders with a MATLAB environment's, without one
    for env_name in ["_system", "box"]:
        stage = {
            "kind": "matlab-script",
            "environment": env_name,
            "script_path": "a.m",
            "env_add_path": "replace",
        }
        message = "sets 'env_add_path', but has no MATLAB environment"
        with pytest.raises(ValueError, match=message):
            calkit.pipeline.to_dvc(
                ck_info={
                    "environments": envs,
                    "pipeline": {"stages": {"s": stage}},
                }
            )


def test_to_dvc_from_matrix_outs():
    # Test that we can define inputs from matrix stage outputs
    ck_info = {
        "environments": {
            "py": {
                "kind": "venv",
                "path": "requirements.txt",
                "prefix": ".venv",
            },
            "something": {
                "kind": "conda",
                "path": "environment.yaml",
            },
        },
        "pipeline": {
            "stages": {
                "get-data": {
                    "kind": "python-script",
                    "environment": "something",
                    "script_path": "something/my-cool-script.py",
                    "iterate_over": [
                        {"arg_name": "var1", "values": [1, 2, 3]},
                        {"arg_name": "var2", "values": ["a", "b", "c"]},
                    ],
                    "outputs": [
                        "out-{var1}-{var2}.out",
                    ],
                },
                "process-data": {
                    "kind": "python-script",
                    "script_path": "something.py",
                    "environment": "py",
                    "inputs": [
                        {"from_stage_outputs": "get-data"},
                        "something.else.txt",
                    ],
                },
            }
        },
    }
    dvc_stages = calkit.pipeline.to_dvc(ck_info=ck_info, write=False)
    print(dvc_stages)
    for var1 in [1, 2, 3]:
        for var2 in ["a", "b", "c"]:
            assert (
                f"out-{var1}-{var2}.out" in dvc_stages["process-data"]["deps"]
            )
    assert "something.else.txt" in dvc_stages["process-data"]["deps"]
    # One item's outputs can be taken, named as it is to run it
    ck_info["pipeline"]["stages"]["process-data"]["inputs"] = [
        {"from_stage_outputs": "get-data@2-b"}
    ]
    dvc_stages = calkit.pipeline.to_dvc(ck_info=ck_info, write=False)
    outs = [d for d in dvc_stages["process-data"]["deps"] if "out-" in d]
    assert outs == ["out-2-b.out"]


def test_to_dvc_notebook_stage():
    # Test we can create a notebook stage properly, which involves a cleaning
    # stage to use as a DVC dependency
    nb_path = "something/my-cool-notebook.ipynb"
    ck_info = {
        "environments": {
            "something": {
                "kind": "conda",
                "path": "environment.yaml",
            },
        },
        "pipeline": {
            "stages": {
                "notebook-1": {
                    "kind": "jupyter-notebook",
                    "environment": "something",
                    "notebook_path": nb_path,
                    "outputs": [
                        "figures/fig1.png",
                    ],
                    "html_storage": "dvc",
                    "cleaned_ipynb_storage": "git",
                    "executed_ipynb_storage": None,
                },
            }
        },
    }
    dvc_stages = calkit.pipeline.to_dvc(ck_info=ck_info, write=False)
    print(dvc_stages)
    stage = dvc_stages["notebook-1"]
    assert "--to html" in stage["cmd"]
    found_html = False
    for out in stage["outs"]:
        if not isinstance(out, dict):
            continue
        p = list(out.keys())[0]
        if p.endswith(".html"):
            found_html = True
            assert out[p]["cache"]
    assert found_html
    # Test we can use parameters and iterations in notebook stages
    ck_info = {
        "environments": {
            "something": {
                "kind": "conda",
                "path": "environment.yaml",
            },
        },
        "parameters": {
            "param1": [{"range": {"start": 5, "stop": 23, "step": 2}}],
            "param2": ["s", "m", "l"],
            "param3": [
                {"range": {"start": 0.1, "stop": 1.1, "step": 0.11}},
                55,
                "something",
            ],
        },
        "pipeline": {
            "stages": {
                "notebook-1": {
                    "kind": "jupyter-notebook",
                    "environment": "something",
                    "notebook_path": nb_path,
                    "outputs": [
                        "figures/fig1.png",
                    ],
                    "html_storage": "dvc",
                    "cleaned_ipynb_storage": "git",
                    "executed_ipynb_storage": None,
                    "parameters": {
                        "param1": "{param1}",
                        "param2": "{param2}",
                        "param3": "{param3}",
                    },
                    "iterate_over": [
                        {
                            "arg_name": "param1",
                            "values": [{"parameter": "param1"}],
                        },
                        {
                            "arg_name": "param2",
                            "values": [{"parameter": "param2"}],
                        },
                        {
                            "arg_name": "param3",
                            "values": [{"parameter": "param3"}],
                        },
                    ],
                },
            }
        },
    }
    dvc_stages = calkit.pipeline.to_dvc(ck_info=ck_info, write=False)
    print(dvc_stages)
    stage = dvc_stages["notebook-1"]
    assert stage["cmd"].startswith("calkit nb execute")
    assert "--params-base64" in stage["cmd"]
    assert stage["matrix"]["param1"][0] == 5.0
    assert "m" in stage["matrix"]["param2"]
    assert "something" in stage["matrix"]["param3"]


def test_to_dvc_list_of_list_iteration():
    # Test that we can define iteration over a list of lists
    ck_info = {
        "environments": {
            "something": {
                "kind": "conda",
                "path": "environment.yaml",
            },
            "py": {
                "kind": "venv",
                "path": "requirements.txt",
                "prefix": ".venv",
            },
        },
        "pipeline": {
            "stages": {
                "get-data": {
                    "kind": "python-script",
                    "environment": "something",
                    "script_path": "something/my-cool-script.py",
                    "args": ["--a1={var1}", "--a2={var2}"],
                    "iterate_over": [
                        {
                            "arg_name": ["var1", "var2"],
                            "values": [[1, "a"], [2, "b"], [3, "c"]],
                        },
                    ],
                    "outputs": [
                        "out-{var1}-{var2}.out",
                        "out2-{var1}-{var2}.out",
                    ],
                },
                "process-data": {
                    "kind": "python-script",
                    "script_path": "something.py",
                    "environment": "py",
                    "inputs": [
                        {"from_stage_outputs": "get-data"},
                        "something.else.txt",
                    ],
                },
            }
        },
    }
    dvc_stages = calkit.pipeline.to_dvc(ck_info=ck_info, write=False)
    stage = dvc_stages["get-data"]
    assert "--a1=${item._arg0.var1} --a2=${item._arg0.var2}" in stage["cmd"]
    matrix = stage["matrix"]
    assert matrix == {
        "_arg0": [
            {"var1": 1, "var2": "a"},
            {"var1": 2, "var2": "b"},
            {"var1": 3, "var2": "c"},
        ]
    }
    assert stage["outs"] == [
        "out-${item._arg0.var1}-${item._arg0.var2}.out",
        "out2-${item._arg0.var1}-${item._arg0.var2}.out",
    ]
    print(dvc_stages)
    stage2 = dvc_stages["process-data"]
    assert "out-1-a.out" in stage2["deps"]
    assert "out2-2-b.out" in stage2["deps"]


def test_remove_stage(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    # Test that we can remove a stage from the pipeline
    ck_info = {
        "environments": {
            "py": {
                "kind": "venv",
                "path": "requirements.txt",
                "prefix": ".venv",
            }
        },
        "pipeline": {
            "stages": {
                "get-data": {
                    "kind": "python-script",
                    "environment": "py",
                    "script_path": "something/my-cool-script.py",
                    "outputs": [
                        "my-output.out",
                    ],
                },
                "process-data": {
                    "kind": "python-script",
                    "script_path": "something.py",
                    "environment": "py",
                    "inputs": ["my-input.txt"],
                },
            }
        },
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    subprocess.check_call(["calkit", "check", "pipeline", "-c"])
    with open("dvc.yaml", "r") as f:
        dvc_yaml = calkit.ryaml.load(f)
    assert "get-data" in dvc_yaml["stages"]
    assert "process-data" in dvc_yaml["stages"]
    # Now remove the get-data stage
    ck_info["pipeline"]["stages"].pop("get-data")
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    subprocess.check_call(["calkit", "check", "pipeline", "-c"])
    with open("dvc.yaml", "r") as f:
        dvc_yaml = calkit.ryaml.load(f)
    assert "get-data" not in dvc_yaml["stages"]
    assert "process-data" in dvc_yaml["stages"]


def test_to_dvc_unignores_dvc_lock(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    ck_info = {
        "environments": {
            "py": {
                "kind": "venv",
                "path": "requirements.txt",
                "prefix": ".venv",
            }
        },
        "pipeline": {
            "stages": {
                "get-data": {
                    "kind": "python-script",
                    "environment": "py",
                    "script_path": "script.py",
                    "outputs": ["out.txt"],
                }
            }
        },
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    # Git-ignore dvc.lock, which would otherwise make DVC fail with
    # FileIsGitIgnored when getting status or running the pipeline
    with open(".gitignore", "a") as f:
        f.write("\ndvc.lock\n")
    repo = git.Repo()
    assert repo.ignored("dvc.lock")
    calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    assert not repo.ignored("dvc.lock")


def test_to_dvc_removes_stage_output_dvc_files(tmp_dir, capsys):
    subprocess.check_call(["calkit", "init"])
    ck_info = {
        "pipeline": {
            "stages": {
                "make": {
                    "kind": "shell-command",
                    "environment": "_system",
                    "command": "echo hi > fig.png && echo yo > kept.png",
                    "outputs": ["fig.png", "kept.png"],
                }
            }
        }
    }
    # A figure added with DVC by hand before the stage that makes it was
    md5 = "a" * 32
    with open("fig.png.dvc", "w") as f:
        f.write(
            f"outs:\n- md5: {md5}\n  size: 3\n  hash: md5\n  path: fig.png\n"
        )
    with open("data.csv.dvc", "w") as f:
        f.write("outs:\n- path: data.csv\n")
    # One that doesn't list the output has no hash to move
    with open("kept.png.dvc", "w") as f:
        f.write(f"outs:\n- md5: {md5}\n  path: other.png\n")
    calkit.pipeline.to_dvc(ck_info=ck_info)
    assert os.path.isfile("fig.png.dvc")
    assert not os.path.isfile("dvc.lock")
    calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    assert not os.path.isfile("fig.png.dvc")
    assert os.path.isfile("data.csv.dvc")
    (locked,) = calkit.dvc.read_lock_stages()["make"]["outs"]
    assert (locked["path"], locked["md5"]) == ("fig.png", md5)
    assert os.path.isfile("kept.png.dvc")
    assert "Keeping kept.png.dvc" in capsys.readouterr().out


def test_to_dvc_skips_no_op_writes(tmp_dir):
    # Compiling to DVC happens on every `calkit status` (which the VS Code
    # extension polls continuously). Rewriting an unchanged dvc.yaml churns Git
    # across platforms (trivial reformatting) and wakes the extension's dvc.yaml
    # watcher into another status poll, an endless loop that keeps re-taking
    # DVC's lock. The write must be skipped unless the parsed content changes.
    subprocess.check_call(["calkit", "init"])
    ck_info = {
        "pipeline": {
            "stages": {
                "s1": {
                    "kind": "command",
                    "environment": "_system",
                    "command": "echo a > a.txt",
                    "outputs": ["a.txt"],
                }
            }
        },
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    # First compile creates dvc.yaml.
    calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    assert os.path.isfile("dvc.yaml")
    # Pin an old mtime; a no-op recompile of identical content must leave it.
    pinned = 1000000000.0
    os.utime("dvc.yaml", (pinned, pinned))
    calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    assert os.path.getmtime("dvc.yaml") == pinned
    # A semantically-equal but reformatted/commented file is also left as-is, so
    # trivial cross-platform reformatting doesn't churn the file in Git.
    with open("dvc.yaml") as f:
        original = f.read()
    with open("dvc.yaml", "w") as f:
        f.write("# hand-written comment\n" + original)
    with open("dvc.yaml") as f:
        reformatted = f.read()
    os.utime("dvc.yaml", (pinned, pinned))
    calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    with open("dvc.yaml") as f:
        assert f.read() == reformatted
    assert os.path.getmtime("dvc.yaml") == pinned
    # A real change, though, is written.
    ck_info["pipeline"]["stages"]["s1"]["command"] = "echo b > a.txt"
    calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    with open("dvc.yaml") as f:
        assert f.read() != reformatted
    # While it's being written, the file is still whole for anything reading
    # it, e.g., a run's DVC during an editor's status check
    repo = git.Repo()
    repo.git.add(A=True)
    repo.index.commit("Add pipeline")
    with open("dvc.yaml") as f:
        before = f.read()
    os.chmod("dvc.yaml", 0o640)
    seen = []
    orig_replace = os.replace

    def replace(src, dst):
        if os.path.basename(dst) == "dvc.yaml":
            with open(dst) as f:
                seen.append(f.read())
            # Where Git ignores it, so it can't be committed
            assert Path(src).parent == Path(".calkit/local").resolve()
            assert not repo.untracked_files
        orig_replace(src, dst)

    ck_info["pipeline"]["stages"]["s1"]["command"] = "echo c > a.txt"
    with mock.patch("os.replace", replace):
        calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    assert seen == [before]
    with open("dvc.yaml") as f:
        assert "echo c > a.txt" in f.read()
    assert not list(Path(".calkit/local").glob("*.tmp"))
    if sys.platform != "win32":
        assert os.stat("dvc.yaml").st_mode & 0o777 == 0o640
    # In a project a file can't be added to, it's written in place
    ck_info["pipeline"]["stages"]["s1"]["command"] = "echo d > a.txt"
    with mock.patch("tempfile.mkstemp", side_effect=PermissionError):
        calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    with open("dvc.yaml") as f:
        assert "echo d > a.txt" in f.read()
    # Windows refuses to replace a file another process is reading, so it's
    # tried again
    with open("dvc.yaml") as f:
        dvc_yaml = calkit.ryaml.load(f)
    n_calls = 0

    def replace_when_free(src, dst):
        nonlocal n_calls
        n_calls += 1
        if n_calls < 3:
            raise PermissionError
        orig_replace(src, dst)

    dvc_yaml["stages"]["s1"]["cmd"] = "echo w > a.txt"
    with (
        mock.patch("sys.platform", "win32"),
        mock.patch("time.sleep"),
        mock.patch("os.replace", replace_when_free),
    ):
        assert _dump_yaml_if_changed(dvc_yaml, "dvc.yaml")
    assert n_calls == 3
    with open("dvc.yaml") as f:
        assert "echo w > a.txt" in f.read()
    # Where it can't be moved into place, e.g., from another drive, it's
    # written in place
    dvc_yaml["stages"]["s1"]["cmd"] = "echo x > a.txt"
    with mock.patch("os.replace", side_effect=OSError):
        assert _dump_yaml_if_changed(dvc_yaml, "dvc.yaml")
    with open("dvc.yaml") as f:
        assert "echo x > a.txt" in f.read()
    assert not list(Path(".calkit/local").glob("*.tmp"))
    # One that can't be written to is left as it is
    if sys.platform != "win32" and os.geteuid() != 0:
        os.chmod("dvc.yaml", 0o440)
        dvc_yaml["stages"]["s1"]["cmd"] = "echo y > a.txt"
        with pytest.raises(PermissionError):
            _dump_yaml_if_changed(dvc_yaml, "dvc.yaml")
        with open("dvc.yaml") as f:
            assert "echo x > a.txt" in f.read()
        os.chmod("dvc.yaml", 0o640)
    # A link to it stays one, and what replaces the file it leads to is
    # written in this project
    os.makedirs("elsewhere")
    os.rename("dvc.yaml", "elsewhere/real-dvc.yaml")
    try:
        os.symlink("elsewhere/real-dvc.yaml", "dvc.yaml")
    except OSError:
        # Windows without the privilege to make links
        return
    ck_info["pipeline"]["stages"]["s1"]["command"] = "echo e > a.txt"
    calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    assert os.path.islink("dvc.yaml")
    with open("elsewhere/real-dvc.yaml") as f:
        assert "echo e > a.txt" in f.read()
    assert os.listdir("elsewhere") == ["real-dvc.yaml"]


def test_sbatch_stage_to_dvc(tmp_dir):
    """Cover the SLURM stage compilation paths.

    Scenarios in one test (per AGENTS.md guidance):
    - direct sbatch stage on a plain slurm env with options + outputs,
    - composite ``slurm-env:py1`` wrapping a python-script (default
      ``replace`` mode stays implicit),
    - composite ``slurm-env:r1`` wrapping an r-script,
    - composite ``slurm-env:py1`` wrapping a shell-command,
    - composite ``slurm-env:julia1`` wrapping a julia-script with
      stage-level setup and explicit ``env_default_*: ignore``,
    - composite ``slurm-env:julia1`` wrapping a jupyter-notebook,
    - env-level defaults are NOT baked into the compiled stage cmd
      (they are merged at submission by ``calkit scheduler batch``),
    - the env lock file is added as a dep on every stage that touches the
      slurm env.
    """
    envs = {
        "slurm-env": {
            "kind": "slurm",
            "default_setup": ["module purge", "module load julia/1.11"],
            "default_options": ["--account=foo"],
        },
        "julia1": {
            "kind": "julia",
            "julia": "1.11",
            "path": "Project.toml",
        },
        "py1": {"kind": "uv", "path": "pyproject.toml"},
        "r1": {"kind": "renv", "path": "DESCRIPTION"},
    }
    pipeline = {
        "stages": {
            "job1": {
                "kind": "sbatch",
                "script_path": "scripts/run_job.sh",
                "environment": "slurm-env",
                "args": ["something", "else"],
                "sbatch_options": ["--time=01:00:00", "--mem=4G"],
                "inputs": ["data/input.txt"],
                "outputs": [
                    {
                        "path": "data/output.txt",
                        "storage": "git",
                        "delete_before_run": False,
                    },
                    "data/output2.txt",
                ],
            },
            # python-script in a composite slurm env; default mode means
            # no --env-default-* flags are emitted.
            "py-job": {
                "kind": "python-script",
                "script_path": "scripts/run.py",
                "environment": "slurm-env:py1",
                "args": ["--flag", "value"],
                "inputs": ["data/input_py.txt"],
                "outputs": ["data/output_py.txt"],
            },
            # r-script in a composite slurm env.
            "r-job": {
                "kind": "r-script",
                "script_path": "scripts/run.R",
                "environment": "slurm-env:r1",
                "outputs": ["data/output_r.txt"],
            },
            # shell-command in a composite slurm env.
            "sh-cmd": {
                "kind": "shell-command",
                "command": "echo hi",
                "environment": "slurm-env:py1",
            },
            # julia-script with stage-level setup + opt-out of env defaults.
            "job2": {
                "kind": "julia-script",
                "script_path": "something.jl",
                "environment": "slurm-env:julia1",
                "inputs": ["data/input2.txt"],
                "outputs": ["data/output3.txt"],
                "scheduler": {
                    "setup": ["module load gcc/12"],
                    "env_default_options": "ignore",
                    "env_default_setup": "ignore",
                },
            },
            # Jupyter notebook in a composite slurm env.
            "notebook": {
                "kind": "jupyter-notebook",
                "notebook_path": "analysis.ipynb",
                "environment": "slurm-env:julia1",
                "html_storage": "dvc",
                "cleaned_ipynb_storage": None,
                "executed_ipynb_storage": "git",
                "inputs": ["data/input2.txt"],
                "outputs": ["data/notebook_output.txt"],
            },
        },
    }
    stages = calkit.pipeline.to_dvc(
        ck_info={
            "environments": envs,
            "pipeline": pipeline,
        },
        write=False,
    )
    slurm_lock = ".calkit/env-locks/slurm-env"
    stage = stages["job1"]
    print(stage)
    assert stage["cmd"] == (
        "calkit scheduler batch --name job1 "
        "--environment slurm-env "
        f"--dep data/input.txt --dep {slurm_lock} "
        "--out data/output2.txt "
        "--option --time=01:00:00 --option --mem=4G "
        "-- scripts/run_job.sh something else"
    )
    # Env-level default_setup / default_options are not baked into the
    # compiled cmd; the batch CLI applies them at submission.
    assert "module purge" not in stage["cmd"]
    assert "--account=foo" not in stage["cmd"]
    assert "scripts/run_job.sh" in stage["deps"]
    assert "data/input.txt" in stage["deps"]
    assert slurm_lock in stage["deps"]
    out = {"data/output.txt": {"cache": False, "persist": True}}
    assert out in stage["outs"]
    stage2 = stages["job2"]
    print(stage2)
    assert stage2["cmd"] == (
        "calkit scheduler batch --name job2 --env-default-options ignore "
        "--env-default-setup ignore "
        "--environment slurm-env "
        "--dep something.jl --dep data/input2.txt --dep Manifest.toml "
        f"--dep {slurm_lock} "
        "--out data/output3.txt "
        "--setup 'module load gcc/12' --command "
        '-- calkit xenv -n julia1 --no-check -- "something.jl"'
    )
    assert "something.jl" in stage2["deps"]
    assert "data/input2.txt" in stage2["deps"]
    assert slurm_lock in stage2["deps"]
    # Scheduler stages persist their outputs so DVC won't delete them before a
    # re-run (the batch CLI manages deletion itself).
    assert {"data/output3.txt": {"persist": True}} in stage2["outs"]
    # Even though the env defines default_setup, those entries don't end up
    # in the compiled stage cmd.
    assert "module purge" not in stage2["cmd"]
    assert "module load julia/1.11" not in stage2["cmd"]
    stage3 = stages["notebook"]
    print(stage3)
    assert stage3["cmd"] == (
        "calkit scheduler batch --name notebook "
        "--environment slurm-env "
        "--dep .calkit/notebooks/cleaned/analysis.ipynb "
        "--dep data/input2.txt --dep Manifest.toml "
        f"--dep {slurm_lock} "
        "--out data/notebook_output.txt "
        "--out .calkit/notebooks/executed/analysis.ipynb "
        "--out .calkit/notebooks/html/analysis.html "
        "--command -- calkit nb execute --environment julia1 --no-check "
        '--to html "analysis.ipynb"'
    )
    assert ".calkit/notebooks/cleaned/analysis.ipynb" in stage3["deps"]
    assert "data/input2.txt" in stage3["deps"]
    assert slurm_lock in stage3["deps"]
    assert {"data/notebook_output.txt": {"persist": True}} in stage3["outs"]
    py_stage = stages["py-job"]
    print(py_stage)
    assert py_stage["cmd"] == (
        "calkit scheduler batch --name py-job "
        "--environment slurm-env "
        "--dep scripts/run.py --dep data/input_py.txt --dep uv.lock "
        f"--dep {slurm_lock} "
        "--out data/output_py.txt "
        "--command -- calkit xenv -n py1 --no-check -- "
        "python scripts/run.py --flag value"
    )
    assert "scripts/run.py" in py_stage["deps"]
    assert "data/input_py.txt" in py_stage["deps"]
    assert "uv.lock" in py_stage["deps"]
    assert slurm_lock in py_stage["deps"]
    r_stage = stages["r-job"]
    print(r_stage)
    assert r_stage["cmd"] == (
        "calkit scheduler batch --name r-job "
        "--environment slurm-env "
        f"--dep scripts/run.R --dep renv.lock --dep {slurm_lock} "
        "--out data/output_r.txt "
        "--command -- calkit xenv -n r1 --no-check -- "
        "Rscript scripts/run.R"
    )
    assert "scripts/run.R" in r_stage["deps"]
    assert "renv.lock" in r_stage["deps"]
    assert slurm_lock in r_stage["deps"]
    sh_stage = stages["sh-cmd"]
    print(sh_stage)
    assert sh_stage["cmd"] == (
        "calkit scheduler batch --name sh-cmd "
        "--environment slurm-env "
        f"--dep uv.lock --dep {slurm_lock} "
        "--command -- calkit xenv -n py1 --no-check -- "
        'bash --noprofile --norc -c "echo hi"'
    )
    assert "uv.lock" in sh_stage["deps"]
    assert slurm_lock in sh_stage["deps"]


def test_stage_setup_is_not_a_scheduler_option(tmp_dir):
    # Covers stage-level 'setup' and its legacy spelling under 'scheduler'
    envs = {
        "gpu": {
            "kind": "system",
            "default_setup": ["source scripts/env.sh"],
        },
        "cluster": {"kind": "slurm", "default_setup": ["module purge"]},
        "py": {"kind": "uv", "path": "pyproject.toml"},
    }

    import json
    import subprocess

    # Compiling with write=True puts the resolved setup on disk, and that
    # path manages .gitignore, so it needs a repo
    subprocess.run(["git", "init", "-q", "."], check=True)

    def compile_stages(stages):
        return calkit.pipeline.to_dvc(
            ck_info={"environments": envs, "pipeline": {"stages": stages}},
            write=True,
        )

    def resolved(name):
        # The merged setup commands, as written beside the pipeline
        with open(os.path.join(".calkit", "stage-setup", f"{name}.json")) as f:
            return json.load(f)

    stages = compile_stages(
        {
            "build": {
                "kind": "shell-command",
                "command": "make",
                "environment": "gpu",
                "setup": ["module load cuda"],
            },
            "merged": {
                "kind": "shell-command",
                "command": "make check",
                "environment": "gpu",
                "setup": ["module load cuda"],
                "env_default_setup": "merge",
            },
            "plain": {
                "kind": "shell-command",
                "command": "make plain",
                "environment": "gpu",
            },
            # Each shell skips the user's startup files its own way, and a
            # POSIX sh, which reads none here, takes no options for it
            "posix": {
                "kind": "shell-command",
                "command": "make posix",
                "environment": "gpu",
                "shell": "sh",
            },
            "z": {
                "kind": "shell-command",
                "command": "make z",
                "environment": "gpu",
                "shell": "zsh",
            },
            "script": {
                "kind": "shell-script",
                "script_path": "run.sh",
                "environment": "gpu",
                "shell": "sh",
            },
            # Written the old way, under the scheduler block
            "legacy": {
                "kind": "shell-command",
                "command": "make legacy",
                "environment": "gpu",
                "scheduler": {"setup": ["module load gcc"]},
            },
        }
    )
    # A system env has no submission step, so the merge happens when the
    # pipeline compiles. The command names a file rather than carrying the
    # commands, since no one shell quoting survives both cmd.exe and a
    # POSIX shell, and DVC runs a stage's command through either.
    for name in ["build", "merged", "plain", "legacy"]:
        prefix = stages[name]["cmd"].split(" -- ")[0]
        assert "'" not in prefix and '"' not in prefix, name
        assert "--env-default-setup" not in stages[name]["cmd"], name
    assert stages["posix"]["cmd"].endswith(' -- sh -c "make posix"')
    assert stages["z"]["cmd"].endswith(' -- zsh -f -c "make z"')
    assert stages["script"]["cmd"].endswith(" -- sh run.sh")
    assert stages["build"]["cmd"].startswith(
        "calkit xenv -n gpu --no-check "
        "--setup-file .calkit/stage-setup/build.json --"
    )
    # The file is a dep, so editing either list still reruns the stage
    assert ".calkit/stage-setup/build.json" in stages["build"]["deps"]
    # What each stage actually runs, with the modes resolved
    assert resolved("build") == ["module load cuda"]
    assert resolved("merged") == ["source scripts/env.sh", "module load cuda"]
    # A stage with no setup of its own still gets the env's, under the
    # default 'replace'
    assert resolved("plain") == ["source scripts/env.sh"]
    # The legacy spelling is hoisted onto the stage on load
    assert resolved("legacy") == ["module load gcc"]
    # The even older 'slurm' block reaches the same place, and a scheduler
    # block that held nothing but setup is not written back as an empty
    # one, which would leave a reader wondering what belonged in it
    from calkit.models.pipeline import ShellScriptStage, StageSchedulerOptions

    loaded = ShellScriptStage.model_validate(
        {
            "kind": "shell-script",
            "name": "job",
            "script_path": "s.sh",
            "environment": "cluster",
            "slurm": {"setup": ["module load x"]},
        }
    )
    assert loaded.setup == ["module load x"]
    assert "scheduler" not in loaded.to_ck_dict()
    # A block with something else in it keeps that, and only sheds setup
    mixed = ShellScriptStage.model_validate(
        {
            "kind": "shell-script",
            "name": "job",
            "script_path": "s.sh",
            "environment": "cluster",
            "scheduler": {"setup": ["a"], "options": ["--time=1"]},
        }
    )
    assert mixed.to_ck_dict()["scheduler"] == {"options": ["--time=1"]}
    assert mixed.setup == ["a"]
    # Built in Python rather than parsed, the options are hoisted too:
    # nothing reads them where they were, so leaving them would drop them
    built = ShellScriptStage(
        kind="shell-script",
        name="job",
        script_path="s.sh",
        environment="cluster",
        scheduler=StageSchedulerOptions(setup=["module load x"]),
    )
    assert built.setup == ["module load x"]
    # A scheduler stage still gets its setup, wherever it was written
    sched = compile_stages(
        {
            "job": {
                "kind": "shell-script",
                "script_path": "scripts/job.sh",
                "environment": "cluster",
                "setup": ["module load julia"],
                "env_default_setup": "merge",
            },
        }
    )
    assert "--setup 'module load julia'" in sched["job"]["cmd"]
    assert "--env-default-setup merge" in sched["job"]["cmd"]
    # Both places at once is a mistake, not a precedence question
    with pytest.raises(ValueError, match="both on itself and under"):
        compile_stages(
            {
                "clash": {
                    "kind": "shell-command",
                    "command": "make",
                    "environment": "gpu",
                    "setup": ["a"],
                    "scheduler": {"setup": ["b"]},
                },
            }
        )
    # An env with nowhere to run setup says so rather than dropping it
    with pytest.raises(ValueError, match="no setup step to run them in"):
        compile_stages(
            {
                "nowhere": {
                    "kind": "shell-command",
                    "command": "make",
                    "environment": "py",
                    "setup": ["module load cuda"],
                },
            }
        )
    with pytest.raises(ValueError, match="built-in '_system' environment"):
        compile_stages(
            {
                "bare": {
                    "kind": "shell-command",
                    "command": "make",
                    "environment": "_system",
                    "setup": ["module load cuda"],
                },
            }
        )


def test_env_inputs_become_stage_inputs(tmp_dir):
    # Covers env-level 'inputs' and the 'deps' alias
    envs = {
        "gpu": {
            "kind": "system",
            "default_setup": ["source scripts/setup_env.sh"],
            "inputs": ["scripts/setup_env.sh"],
            "lock": ["os"],
        },
        "bare": {
            "kind": "system",
            "default_setup": ["source scripts/other_setup.sh"],
            "inputs": ["scripts/other_setup.sh"],
        },
        "cluster": {
            "kind": "slurm",
            "default_setup": ["source scripts/cluster_setup.sh"],
            # Spelled the Docker way, to check the alias is honored
            "deps": ["scripts/cluster_setup.sh"],
        },
        "img": {
            "kind": "docker",
            "image": "some-image",
            "deps": ["Dockerfile.extra"],
        },
        "py": {
            "kind": "uv-venv",
            "path": "requirements.txt",
            "inputs": ["pkg/setup.py"],
        },
    }
    pipeline = {
        "stages": {
            "in-venv": {
                "kind": "shell-command",
                "command": "make venv",
                "environment": "py",
            },
            "build": {
                "kind": "shell-command",
                "command": "make",
                "environment": "gpu",
                "outputs": ["data/built.txt"],
            },
            "test": {
                "kind": "shell-command",
                "command": "make test",
                "environment": "gpu",
            },
            "other": {
                "kind": "shell-command",
                "command": "make other",
                "environment": "bare",
            },
            "job": {
                "kind": "shell-script",
                "script_path": "scripts/run_job.sh",
                "environment": "cluster",
            },
            "containerized": {
                "kind": "shell-command",
                "command": "make in-image",
                "environment": "img",
            },
        },
    }
    stages = calkit.pipeline.to_dvc(
        ck_info={"environments": envs, "pipeline": pipeline}, write=False
    )
    for name in ["build", "test"]:
        assert "scripts/setup_env.sh" in stages[name]["deps"]
        assert ".calkit/env-locks/gpu/info.json" in stages[name]["deps"]
    # A stage in a different env doesn't pick up another env's setup
    assert "scripts/setup_env.sh" not in stages["other"]["deps"]
    # Nothing locked and no lock file, but the dep still lands
    assert "scripts/other_setup.sh" in stages["other"]["deps"]
    # A scheduler env passes its inputs along as --dep too, and reaches
    # them under the 'deps' alias
    assert "scripts/cluster_setup.sh" in stages["job"]["deps"]
    assert "--dep scripts/cluster_setup.sh" in stages["job"]["cmd"]
    # Docker deps are the image's, not the stage's
    assert "Dockerfile.extra" not in stages["containerized"]["deps"]
    # Any other kind's inputs are what it's built from, so stages depend
    # on them too
    assert "pkg/setup.py" in stages["in-venv"]["deps"]


def test_slurm_env_validation_rules(tmp_dir):
    """Cover the SLURM env-validation and plain-env shortcut rules.

    Scenarios:
    - language stage (python-script) on a plain slurm env errors and
      points users at composite-env syntax,
    - composite slurm:slurm env errors (no scheduler-in-scheduler),
    - shell-script on a plain slurm env compiles to a direct sbatch
      invocation with no inner xenv wrap,
    - shell-command on a plain slurm env wraps the command via
      ``--command -- bash -c``.
    """
    # Plain slurm env + a stage that needs an inner runtime should fail.
    with pytest.raises(ValueError, match="use a composite environment"):
        calkit.pipeline.to_dvc(
            ck_info={
                "environments": {"mycluster": {"kind": "slurm"}},
                "pipeline": {
                    "stages": {
                        "run": {
                            "kind": "python-script",
                            "script_path": "scripts/run.py",
                            "environment": "mycluster",
                        }
                    }
                },
            },
            write=False,
        )
    # Slurm-inside-slurm should fail.
    with pytest.raises(
        ValueError,
        match="inner environment must not be a job scheduler",
    ):
        calkit.pipeline.to_dvc(
            ck_info={
                "environments": {
                    "mycluster": {"kind": "slurm"},
                    "innercluster": {"kind": "slurm"},
                },
                "pipeline": {
                    "stages": {
                        "run": {
                            "kind": "julia-script",
                            "script_path": "scripts/run.jl",
                            "environment": "mycluster:innercluster",
                        }
                    }
                },
            },
            write=False,
        )
    # All non-language stage kinds compile on a plain slurm env:
    # shell-script (direct sbatch), shell-command (wrapped via bash -c),
    # and command (wrapped as-is via --command --).
    stages = calkit.pipeline.to_dvc(
        ck_info={
            "environments": {"mycluster": {"kind": "slurm"}},
            "pipeline": {
                "stages": {
                    "run-script": {
                        "kind": "shell-script",
                        "script_path": "scripts/run.sh",
                        "environment": "mycluster",
                        "args": ["a", "b"],
                    },
                    "run-shell-cmd": {
                        "kind": "shell-command",
                        "command": "echo hi",
                        "environment": "mycluster",
                    },
                    "run-cmd": {
                        "kind": "command",
                        "command": "mytool --flag",
                        "environment": "mycluster",
                    },
                }
            },
        },
        write=False,
    )
    assert stages["run-script"]["cmd"] == (
        "calkit scheduler batch --name run-script "
        "--environment mycluster "
        "--dep .calkit/env-locks/mycluster "
        "-- scripts/run.sh a b"
    )
    assert stages["run-shell-cmd"]["cmd"] == (
        "calkit scheduler batch --name run-shell-cmd "
        "--environment mycluster "
        "--dep .calkit/env-locks/mycluster "
        '--command -- bash --noprofile --norc -c "echo hi"'
    )
    assert stages["run-cmd"]["cmd"] == (
        "calkit scheduler batch --name run-cmd "
        "--environment mycluster "
        "--dep .calkit/env-locks/mycluster "
        "--command -- mytool --flag"
    )


def test_pbs_stage_to_dvc(tmp_dir):
    """Cover the PBS stage compilation paths.

    Scenarios in one test:
    - shell-script on a plain pbs env compiles to a direct ``calkit sched
      batch`` invocation with stage-level options and outputs,
    - shell-command on a plain pbs env wraps the command via
      ``--command --``,
    - composite ``pbs-env:py1`` wrapping a python-script (default mode
      stays implicit),
    - composite ``pbs-env:r1`` wrapping an r-script,
    - composite ``pbs-env:py1`` wrapping a shell-command,
    - composite ``pbs-env:julia1`` wrapping a julia-script with
      stage-level setup and explicit ``env_default_*: ignore``,
    - composite ``pbs-env:julia1`` wrapping a jupyter-notebook,
    - env-level defaults are NOT baked into the compiled stage cmd (the
      batch CLI applies them at submission),
    - the env lock file is added as a dep on every stage that touches the
      pbs env.
    """
    envs = {
        "pbs-env": {
            "kind": "pbs",
            "default_setup": ["module purge", "module load julia/1.11"],
            "default_options": ["-A", "myproj"],
        },
        "julia1": {
            "kind": "julia",
            "julia": "1.11",
            "path": "Project.toml",
        },
        "py1": {"kind": "uv", "path": "pyproject.toml"},
        "r1": {"kind": "renv", "path": "DESCRIPTION"},
    }
    pipeline = {
        "stages": {
            "job1": {
                "kind": "shell-script",
                "script_path": "scripts/run_job.sh",
                "environment": "pbs-env",
                "args": ["something", "else"],
                "inputs": ["data/input.txt"],
                "outputs": [
                    {
                        "path": "data/output.txt",
                        "storage": "git",
                        "delete_before_run": False,
                    },
                    "data/output2.txt",
                ],
                "scheduler": {"options": ["-l", "walltime=01:00:00"]},
            },
            "job-cmd": {
                "kind": "shell-command",
                "command": "echo hello",
                "environment": "pbs-env",
            },
            # python-script in a composite pbs env.
            "py-job": {
                "kind": "python-script",
                "script_path": "scripts/run.py",
                "environment": "pbs-env:py1",
                "args": ["--flag", "value"],
                "inputs": ["data/input_py.txt"],
                "outputs": ["data/output_py.txt"],
            },
            # r-script in a composite pbs env.
            "r-job": {
                "kind": "r-script",
                "script_path": "scripts/run.R",
                "environment": "pbs-env:r1",
                "outputs": ["data/output_r.txt"],
            },
            # shell-command in a composite pbs env (inner runtime gets
            # an xenv wrap).
            "sh-cmd-nested": {
                "kind": "shell-command",
                "command": "echo hi",
                "environment": "pbs-env:py1",
            },
            "job2": {
                "kind": "julia-script",
                "script_path": "something.jl",
                "environment": "pbs-env:julia1",
                "inputs": ["data/input2.txt"],
                "outputs": ["data/output3.txt"],
                "scheduler": {
                    "setup": ["module load gcc/12"],
                    "env_default_options": "ignore",
                    "env_default_setup": "ignore",
                },
            },
            "notebook": {
                "kind": "jupyter-notebook",
                "notebook_path": "analysis.ipynb",
                "environment": "pbs-env:julia1",
                "html_storage": "dvc",
                "cleaned_ipynb_storage": None,
                "executed_ipynb_storage": "git",
                "inputs": ["data/input2.txt"],
                "outputs": ["data/notebook_output.txt"],
            },
        },
    }
    stages = calkit.pipeline.to_dvc(
        ck_info={
            "environments": envs,
            "pipeline": pipeline,
        },
        write=False,
    )
    pbs_lock = ".calkit/env-locks/pbs-env"
    stage = stages["job1"]
    print(stage)
    assert stage["cmd"] == (
        "calkit scheduler batch --name job1 "
        "--environment pbs-env "
        f"--dep data/input.txt --dep {pbs_lock} "
        "--out data/output2.txt "
        "--option -l --option walltime=01:00:00 "
        "-- scripts/run_job.sh something else"
    )
    # Env defaults stay out of the compiled cmd.
    assert "module purge" not in stage["cmd"]
    assert "myproj" not in stage["cmd"]
    assert pbs_lock in stage["deps"]
    out = {"data/output.txt": {"cache": False, "persist": True}}
    assert out in stage["outs"]
    stage_cmd = stages["job-cmd"]
    print(stage_cmd)
    assert stage_cmd["cmd"] == (
        "calkit scheduler batch --name job-cmd "
        "--environment pbs-env "
        f"--dep {pbs_lock} "
        '--command -- bash --noprofile --norc -c "echo hello"'
    )
    assert pbs_lock in stage_cmd["deps"]
    stage2 = stages["job2"]
    print(stage2)
    assert stage2["cmd"] == (
        "calkit scheduler batch --name job2 --env-default-options ignore "
        "--env-default-setup ignore "
        "--environment pbs-env "
        "--dep something.jl --dep data/input2.txt --dep Manifest.toml "
        f"--dep {pbs_lock} "
        "--out data/output3.txt "
        "--setup 'module load gcc/12' --command "
        '-- calkit xenv -n julia1 --no-check -- "something.jl"'
    )
    assert pbs_lock in stage2["deps"]
    stage3 = stages["notebook"]
    print(stage3)
    assert stage3["cmd"] == (
        "calkit scheduler batch --name notebook "
        "--environment pbs-env "
        "--dep .calkit/notebooks/cleaned/analysis.ipynb "
        "--dep data/input2.txt --dep Manifest.toml "
        f"--dep {pbs_lock} "
        "--out data/notebook_output.txt "
        "--out .calkit/notebooks/executed/analysis.ipynb "
        "--out .calkit/notebooks/html/analysis.html "
        "--command -- calkit nb execute --environment julia1 --no-check "
        '--to html "analysis.ipynb"'
    )
    assert pbs_lock in stage3["deps"]
    py_stage = stages["py-job"]
    print(py_stage)
    assert py_stage["cmd"] == (
        "calkit scheduler batch --name py-job "
        "--environment pbs-env "
        "--dep scripts/run.py --dep data/input_py.txt --dep uv.lock "
        f"--dep {pbs_lock} "
        "--out data/output_py.txt "
        "--command -- calkit xenv -n py1 --no-check -- "
        "python scripts/run.py --flag value"
    )
    assert "scripts/run.py" in py_stage["deps"]
    assert "data/input_py.txt" in py_stage["deps"]
    assert "uv.lock" in py_stage["deps"]
    assert pbs_lock in py_stage["deps"]
    r_stage = stages["r-job"]
    print(r_stage)
    assert r_stage["cmd"] == (
        "calkit scheduler batch --name r-job "
        "--environment pbs-env "
        f"--dep scripts/run.R --dep renv.lock --dep {pbs_lock} "
        "--out data/output_r.txt "
        "--command -- calkit xenv -n r1 --no-check -- "
        "Rscript scripts/run.R"
    )
    assert "scripts/run.R" in r_stage["deps"]
    assert "renv.lock" in r_stage["deps"]
    assert pbs_lock in r_stage["deps"]
    sh_nested = stages["sh-cmd-nested"]
    print(sh_nested)
    assert sh_nested["cmd"] == (
        "calkit scheduler batch --name sh-cmd-nested "
        "--environment pbs-env "
        f"--dep uv.lock --dep {pbs_lock} "
        "--command -- calkit xenv -n py1 --no-check -- "
        'bash --noprofile --norc -c "echo hi"'
    )
    assert "uv.lock" in sh_nested["deps"]
    assert pbs_lock in sh_nested["deps"]


def test_pbs_env_validation_rules(tmp_dir):
    """Cover the PBS env-validation and plain-env shortcut rules.

    Mirrors ``test_slurm_env_validation_rules`` for PBS, plus the
    cross-scheduler case (pbs outer, slurm inner) which is also rejected.
    """
    with pytest.raises(ValueError, match="use a composite environment"):
        calkit.pipeline.to_dvc(
            ck_info={
                "environments": {"mycluster": {"kind": "pbs"}},
                "pipeline": {
                    "stages": {
                        "run": {
                            "kind": "python-script",
                            "script_path": "scripts/run.py",
                            "environment": "mycluster",
                        }
                    }
                },
            },
            write=False,
        )
    with pytest.raises(
        ValueError,
        match="inner environment must not be a job scheduler",
    ):
        calkit.pipeline.to_dvc(
            ck_info={
                "environments": {
                    "mycluster": {"kind": "pbs"},
                    "innercluster": {"kind": "pbs"},
                },
                "pipeline": {
                    "stages": {
                        "run": {
                            "kind": "julia-script",
                            "script_path": "scripts/run.jl",
                            "environment": "mycluster:innercluster",
                        }
                    }
                },
            },
            write=False,
        )
    # Mixing schedulers (pbs outer, slurm inner) should also fail.
    with pytest.raises(
        ValueError,
        match="inner environment must not be a job scheduler",
    ):
        calkit.pipeline.to_dvc(
            ck_info={
                "environments": {
                    "mypbs": {"kind": "pbs"},
                    "myslurm": {"kind": "slurm"},
                },
                "pipeline": {
                    "stages": {
                        "run": {
                            "kind": "julia-script",
                            "script_path": "scripts/run.jl",
                            "environment": "mypbs:myslurm",
                        }
                    }
                },
            },
            write=False,
        )
    # All non-language stage kinds compile on a plain pbs env:
    # shell-script (direct qsub), shell-command (wrapped via bash -c),
    # and command (wrapped as-is via --command --).
    stages = calkit.pipeline.to_dvc(
        ck_info={
            "environments": {"mycluster": {"kind": "pbs"}},
            "pipeline": {
                "stages": {
                    "run-script": {
                        "kind": "shell-script",
                        "script_path": "scripts/run.sh",
                        "environment": "mycluster",
                        "args": ["a", "b"],
                    },
                    "run-shell-cmd": {
                        "kind": "shell-command",
                        "command": "echo hi",
                        "environment": "mycluster",
                    },
                    "run-cmd": {
                        "kind": "command",
                        "command": "mytool --flag",
                        "environment": "mycluster",
                    },
                }
            },
        },
        write=False,
    )
    assert stages["run-script"]["cmd"] == (
        "calkit scheduler batch --name run-script "
        "--environment mycluster "
        "--dep .calkit/env-locks/mycluster "
        "-- scripts/run.sh a b"
    )
    assert stages["run-shell-cmd"]["cmd"] == (
        "calkit scheduler batch --name run-shell-cmd "
        "--environment mycluster "
        "--dep .calkit/env-locks/mycluster "
        '--command -- bash --noprofile --norc -c "echo hi"'
    )
    assert stages["run-cmd"]["cmd"] == (
        "calkit scheduler batch --name run-cmd "
        "--environment mycluster "
        "--dep .calkit/env-locks/mycluster "
        "--command -- mytool --flag"
    )


def test_generic_scheduler_key(tmp_dir):
    """The generic ``scheduler:`` key resolves to the env's scheduler kind.

    Scenarios:
    - ``scheduler:`` on a SLURM env compiles identically to ``slurm:``,
    - ``scheduler:`` on a PBS env compiles identically to ``pbs:``,
    - setting both ``scheduler:`` and ``slurm:`` (or ``pbs:``) is rejected
      at model validation time.
    """
    slurm_stages = calkit.pipeline.to_dvc(
        ck_info={
            "environments": {"mycluster": {"kind": "slurm"}},
            "pipeline": {
                "stages": {
                    "run": {
                        "kind": "shell-script",
                        "script_path": "scripts/run.sh",
                        "environment": "mycluster",
                        "scheduler": {"options": ["--time=01:00:00"]},
                    }
                }
            },
        },
        write=False,
    )
    assert "--option --time=01:00:00" in slurm_stages["run"]["cmd"]
    assert "calkit scheduler batch" in slurm_stages["run"]["cmd"]
    pbs_stages = calkit.pipeline.to_dvc(
        ck_info={
            "environments": {"mycluster": {"kind": "pbs"}},
            "pipeline": {
                "stages": {
                    "run": {
                        "kind": "shell-script",
                        "script_path": "scripts/run.sh",
                        "environment": "mycluster",
                        "scheduler": {"options": ["-l", "walltime=01:00:00"]},
                    }
                }
            },
        },
        write=False,
    )
    assert "--option -l --option walltime=01:00:00" in pbs_stages["run"]["cmd"]
    assert "calkit scheduler batch" in pbs_stages["run"]["cmd"]
    # Setting both scheduler: and slurm: should fail at parse time.
    with pytest.raises(
        ValueError, match="both 'slurm' and 'scheduler'|remove 'slurm'"
    ):
        calkit.pipeline.to_dvc(
            ck_info={
                "environments": {"mycluster": {"kind": "slurm"}},
                "pipeline": {
                    "stages": {
                        "run": {
                            "kind": "shell-script",
                            "script_path": "scripts/run.sh",
                            "environment": "mycluster",
                            "slurm": {"options": ["--time=01:00:00"]},
                            "scheduler": {"options": ["--time=02:00:00"]},
                        }
                    }
                },
            },
            write=False,
        )


def test_slurm_field_renamed_to_scheduler(tmp_dir):
    """Stages with a ``slurm:`` field get it renamed to ``scheduler:``
    in calkit.yaml silently when write=True.
    """
    subprocess.check_call(["calkit", "init"])
    ck_yaml = {
        "environments": {"mycluster": {"kind": "slurm"}},
        "pipeline": {
            "stages": {
                "run": {
                    "kind": "shell-script",
                    "script_path": "scripts/run.sh",
                    "environment": "mycluster",
                    "slurm": {"options": ["--time=01:00:00"]},
                }
            }
        },
    }
    with open("calkit.yaml", "w") as _f:
        calkit.ryaml.dump(ck_yaml, _f)
    calkit.pipeline.to_dvc(write=True)
    updated = calkit.load_calkit_info()
    stage = updated["pipeline"]["stages"]["run"]
    assert "slurm" not in stage
    assert "scheduler" in stage
    assert stage["scheduler"]["options"] == ["--time=01:00:00"]


def test_frozen_preserved_through_sbatch_conversion(tmp_dir):
    """A frozen legacy ``sbatch`` stage stays frozen after conversion."""
    subprocess.check_call(["calkit", "init"])
    ck_yaml = {
        "environments": {"mycluster": {"kind": "slurm"}},
        "pipeline": {
            "stages": {
                "run": {
                    "kind": "sbatch",
                    "script_path": "scripts/run.sh",
                    "environment": "mycluster",
                    "frozen": True,
                }
            }
        },
    }
    with open("calkit.yaml", "w") as _f:
        calkit.ryaml.dump(ck_yaml, _f)
    dvc_stages = calkit.pipeline.to_dvc(write=True)
    # The converted shell-script stage and the rewritten calkit.yaml entry
    # must both still be frozen, and DVC must not reproduce it
    assert dvc_stages["run"]["frozen"] is True
    updated = calkit.load_calkit_info()
    converted = updated["pipeline"]["stages"]["run"]
    assert converted["kind"] == "shell-script"
    assert converted["frozen"] is True


def test_gitignore_updated_when_stage_output_renamed(tmp_dir):
    """When a stage output path is renamed, stale .gitignore entries are
    replaced.

    Use the .gitignore contents for verification because case-only renames can
    still appear ignored on case-insensitive filesystems like the default macOS
    setup.
    """
    subprocess.check_call(["calkit", "init"])
    # Stage 1: initial calkit.yaml with output 'b_sparsity_plot.pdf' stored in DVC
    ck_info = {
        "pipeline": {
            "stages": {
                "plot": {
                    "kind": "command",
                    "environment": "_system",
                    "command": "touch b_sparsity_plot.pdf",
                    "outputs": [
                        {
                            "path": "b_sparsity_plot.pdf",
                            "storage": "dvc",
                        }
                    ],
                }
            }
        }
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    subprocess.check_call(["calkit", "run"])
    # Verify DVC has added the old output path to .gitignore
    repo = git.Repo(".")
    assert repo.ignored("b_sparsity_plot.pdf")
    with open(".gitignore") as f:
        lines = f.read().splitlines()
    assert "/b_sparsity_plot.pdf" in lines
    # Stage 2: rename output (capitalization change) to 'B_sparsity_plot.pdf'
    ck_info["pipeline"]["stages"]["plot"]["command"] = (
        "touch B_sparsity_plot.pdf"
    )
    ck_info["pipeline"]["stages"]["plot"]["outputs"] = [
        {"path": "B_sparsity_plot.pdf", "storage": "dvc"}
    ]
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    subprocess.check_call(["calkit", "run"])
    with open(".gitignore") as f:
        lines = f.read().splitlines()
    assert "/b_sparsity_plot.pdf" not in lines
    assert "/B_sparsity_plot.pdf" in lines
    assert repo.ignored("B_sparsity_plot.pdf")
    # An iterated stage's outputs are unignored item by item, not by template
    os.makedirs("out")
    with open("out/.gitignore", "w") as f:
        f.write("*.txt\n")
    ck_info["pipeline"]["stages"]["each"] = {
        "kind": "shell-command",
        "environment": "_system",
        "command": "touch out/{name}.txt",
        "outputs": [{"path": "out/{name}.txt", "storage": "git"}],
        "iterate_over": [{"arg_name": "name", "values": ["a", "b"]}],
    }
    calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    with open("out/.gitignore") as f:
        lines = f.read().splitlines()
    assert lines == ["*.txt", "!a.txt", "!b.txt"]
    # Including when renamed
    ck_info["pipeline"]["stages"]["each"]["outputs"][0]["path"] = (
        "out/{name}-x.txt"
    )
    calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    with open("out/.gitignore") as f:
        lines = f.read().splitlines()
    assert not [line for line in lines if "{" in line]
    assert "!a-x.txt" in lines and "!b-x.txt" in lines


def test_to_dvc_output_ignores(tmp_dir):
    def read(fname: str) -> str:
        if not os.path.isfile(fname):
            return ""
        with open(fname) as f:
            return f.read()

    subprocess.check_call(["calkit", "init"])
    with open(".dvcignore", "a") as f:
        f.write("# Mine\n*.tmp\n")
    ck_info = calkit.load_calkit_info()
    ck_info["pipeline"] = {
        "stages": {
            "a": {
                "kind": "shell-command",
                "environment": "_system",
                "command": "echo",
                "outputs": [
                    {"path": "results", "storage": "git", "ignore": ["*.log"]},
                    {"path": "data", "ignore": ["/cache/"]},
                    "other",
                ],
            },
        }
    }
    calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    begin = "# >>> calkit output ignores (managed by calkit) >>>"
    end = "# <<< calkit output ignores <<<"
    # DVC leaves out what either declares, and Git what one it stores does
    dvcignore = read(".dvcignore")
    assert "# Mine\n*.tmp\n" in dvcignore
    assert f"{begin}\n/results/**/*.log\n/data/cache/\n{end}" in dvcignore
    assert f"{begin}\n/results/**/*.log\n{end}" in read(".gitignore")
    # Rewritten in place, and emptied when nothing's ignored
    ck_info["pipeline"]["stages"]["a"]["outputs"][0]["ignore"] = ["x/"]
    calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    assert read(".dvcignore").count(begin) == 1
    assert "/results/**/x/" in read(".dvcignore")
    assert "*.log" not in read(".dvcignore")
    for out in ck_info["pipeline"]["stages"]["a"]["outputs"][:2]:
        del out["ignore"]
    calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    assert f"{begin}\n{end}" in read(".dvcignore")
    assert f"{begin}\n{end}" in read(".gitignore")
    # Not added where there's nothing to ignore, e.g., a subproject
    os.makedirs("sub")
    with open(os.path.join("sub", "calkit.yaml"), "w") as f:
        calkit.ryaml.dump(
            {
                "pipeline": {
                    "stages": {
                        "b": {
                            "kind": "shell-command",
                            "environment": "_system",
                            "command": "echo",
                            "outputs": ["out"],
                        }
                    }
                }
            },
            f,
        )
    ck_info["subprojects"] = [{"path": "sub"}]
    calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    assert begin not in read(os.path.join("sub", ".dvcignore"))
    # Nor without writing
    ck_info["pipeline"]["stages"]["a"]["outputs"][0]["ignore"] = ["*.log"]
    calkit.pipeline.to_dvc(ck_info=ck_info)
    assert "*.log" not in read(".dvcignore")


def test_gitignore_not_unignored_latex_pdf_output(tmp_dir):
    repo = git.Repo.init()
    subprocess.check_call(["calkit", "init"])
    os.makedirs("paper", exist_ok=True)
    with open("paper/.gitignore", "w") as f:
        f.write("/main.pdf\n")
    ck_info = {
        "environments": {
            "tex": {
                "kind": "conda",
                "path": "environment.yaml",
            }
        },
        "pipeline": {
            "stages": {
                "build-paper": {
                    "kind": "latex",
                    "environment": "tex",
                    "target_path": "paper/main.tex",
                    "force": True,
                    "inputs": [
                        "paper/references.bib",
                        "paper/aasjournal.bst",
                        "paper/aastex631.cls",
                        "paper/results.tex",
                        "paper/diagrams",
                        "paper/figures",
                    ],
                }
            }
        },
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    assert not os.path.exists(".gitignore")
    assert repo.ignored("paper/main.pdf")
    calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    assert not os.path.exists(".gitignore")
    with open("paper/.gitignore") as f:
        lines = f.read().splitlines()
    # The user's PDF ignore entry is preserved (not unignored on recompile)
    assert "/main.pdf" in lines
    assert repo.ignored("paper/main.pdf")
    # The managed aux-file block is added, but never ignores the PDF
    assert "# >>> calkit latex aux files (managed by calkit) >>>" in lines
    assert "*.aux" in lines
    assert "*.pdf" not in lines
    # Including what packages like endnotes and nomencl write
    assert repo.ignored("paper/main.ent")
    assert repo.ignored("paper/main.nlo")


def test_to_dvc_latex_component_deps(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    os.makedirs("paper/sections")
    with open("paper/main.tex", "w") as f:
        f.write(
            "\\documentclass{article}\n"
            "\\usepackage{calkit}\n"
            "\\begin{document}\n"
            "\\input{sections/results}\n"
            "\\input{sections/latin}\n"
            "\\ckfigure{figures/plot}\n"
            "\\ckfigure{figures/typo.png}\n"
            "\\ckfigure{figures/photo.png}\n"
            "\\ckvalue{data/summary.json}{n}\n"
            "\\ckvalue{../outside.json}{secret}\n"
            "\\includegraphics{figures/drawn}\n"
            "\\includegraphics{figures/exported.png}\n"
            "\\includegraphics{figures/rebuilt}\n"
            "\\newcommand{\\fig}[1]{\\includegraphics{figures/#1}}\n"
            "\\includegraphics{\\figdir/macro}\n"
            "\\includegraphics{figures/missing.jpeg}\n"
            "\\end{document}\n"
        )
    with open("paper/sections/results.tex", "w") as f:
        f.write("\\ckvalue[.2f]{results/metrics.json}{rmse}\n")
    # Not UTF-8, which mustn't stop the pipeline compiling
    with open("paper/sections/latin.tex", "wb") as fb:
        fb.write("Caf\u00e9\n".encode("latin-1"))
    # Another document in the same folder, using something else
    with open("paper/other.tex", "w") as f:
        f.write(
            "\\documentclass{article}\n\\usepackage{calkit}\n"
            "\\begin{document}\n"
            "\\ckvalue{results/other.json}{x}\n\\end{document}\n"
        )
    # A figure no stage makes, and one included plainly, beside the paper
    os.makedirs("figures")
    with open("figures/photo.png", "wb") as fb:
        fb.write(b"photo")
    os.makedirs("paper/figures")
    with open("paper/figures/drawn.png", "wb") as fb:
        fb.write(b"drawn")
    # Left over from before a stage made it as a PDF
    with open("paper/figures/rebuilt.png", "wb") as fb:
        fb.write(b"rebuilt")
    os.makedirs("results")
    for name, content in [
        ("metrics", '{"rmse": 0.123}'),
        ("other", '{"x": 1}'),
    ]:
        with open(f"results/{name}.json", "w") as f:
            f.write(content)
    # Components kept in other ways, in a document of their own
    os.makedirs("extra/plots")
    with open("extra/main.tex", "w") as f:
        f.write(
            "\\documentclass{article}\n\\usepackage{calkit}\n"
            "\\begin{document}\n"
            "\\ckfigure{maps/world}\n\\ckfigure{maps/typo.png}\n"
            "\\ckfigure{photos/cat}\n\\ckfigure{images/logo.png}\n"
            "\\ckfigure{figures/fit_1.5}\n\\ckfigure{figures/sweep-2}\n"
            "\\includegraphics{plots/a}\n"
            "\\end{document}\n"
        )
    os.makedirs("images")
    for path in ["images/logo.png", "images/logo.png.dvc", "photos.dvc"]:
        with open(path, "w") as f:
            f.write("x")
    for path in [
        "figures/fit_1.5.pdf",
        "figures/sweep-2.png",
        "extra/plots/a.png",
    ]:
        with open(path, "w") as f:
            f.write("x")
    # Tracked by DVC but not pulled
    os.makedirs("data")
    with open("data/summary.json.dvc", "w") as f:
        f.write("outs:\n- md5: abc\n  path: summary.json\n")
    ck_info = {
        "environments": {"tex": {"kind": "docker", "image": "texlive"}},
        "pipeline": {
            "stages": {
                # Makes the figure, which hasn't run yet
                "plot": {
                    "kind": "command",
                    "environment": "_system",
                    "command": "echo png > figures/plot.png",
                    "outputs": ["figures/plot.png"],
                },
                "build-paper": {
                    "kind": "latex",
                    "environment": "tex",
                    "target_path": "paper/main.tex",
                },
                # Exports a figure the paper includes plainly, which isn't
                # there until it runs
                "export": {
                    "kind": "command",
                    "environment": "_system",
                    "command": "echo png > paper/figures/exported.png",
                    "outputs": [
                        "paper/figures/exported.png",
                        "paper/figures/rebuilt.pdf",
                    ],
                },
                # Its outputs are a pattern matching most figure names
                "render": {
                    "kind": "command",
                    "environment": "_system",
                    "command": "echo {n} > paper/figures/{n}.pdf",
                    "outputs": ["paper/figures/{n}.pdf"],
                    "iterate_over": [{"arg_name": "n", "values": ["a", "b"]}],
                },
                "build-other": {
                    "kind": "latex",
                    "environment": "tex",
                    "target_path": "paper/other.tex",
                },
                "maps": {
                    "kind": "command",
                    "environment": "_system",
                    "command": "mkdir maps",
                    "outputs": ["maps"],
                },
                "sweep": {
                    "kind": "python-script",
                    "environment": "_system",
                    "script_path": "sweep.py",
                    "args": ["{n}"],
                    "outputs": ["figures/sweep-{n}.png"],
                    "iterate_over": [{"arg_name": "n", "values": [1, 2]}],
                },
                "plots": {
                    "kind": "command",
                    "environment": "_system",
                    "command": "mkdir -p extra/plots",
                    "outputs": ["extra/plots"],
                },
                "build-extra": {
                    "kind": "latex",
                    "environment": "tex",
                    "target_path": "extra/main.tex",
                    "inputs": [{"from_stage_outputs": "plots"}],
                },
                # Paths in a stage are relative to its wdir, while component
                # paths are relative to the project
                "build-paper-wdir": {
                    "kind": "latex",
                    "environment": "tex",
                    "wdir": "paper",
                    "target_path": "main.tex",
                    "inputs": ["figures/"],
                },
            }
        },
    }
    stages = calkit.pipeline.to_dvc(ck_info=ck_info, write=False)
    # The document depends on what it includes that's there, tracked by DVC,
    # or made by a stage, including through an input, so it builds after the
    # stages making them; a typo or something outside the project prints as
    # ?? rather than stopping the run
    deps = stages["build-paper"]["deps"]
    assert deps[0] == "paper/main.tex"
    assert {
        "results/metrics.json",
        "figures/plot.png",
        "data/summary.json",
    } <= set(deps)
    assert not any("typo" in d or "outside" in d for d in deps)
    # What it includes plainly is read just the same, whether it's there or
    # a stage makes it, and so is a file it inputs
    assert {
        "paper/figures/drawn.png",
        "paper/figures/exported.png",
        "paper/figures/rebuilt.pdf",
        "paper/sections/results.tex",
    } <= set(deps)
    # But not a macro's parameter, a name built from macros, an extension
    # added to one already there, or a file that's not there in place of
    # one that is, just since an iterated stage's outputs match them, though
    # one a stage declares wins as TeX would pick it
    assert not [
        d
        for d in deps
        if d.startswith("paper/figures/")
        and d
        not in [
            "paper/figures/drawn.png",
            "paper/figures/exported.png",
            "paper/figures/rebuilt.pdf",
        ]
    ]
    assert not any("#" in d or "macro" in d for d in deps)
    # And on the copies it reads, like a cleaned notebook, so a new value or
    # calkit.sty rebuilds it, except a figure a stage makes, which is copied
    # only after DVC checks the stage's dependencies are there
    assert {
        "paper/calkit.sty",
        "paper/_calkit/values.tex",
        "paper/_calkit/figures/photo.png",
    } <= set(deps)
    assert "paper/_calkit/figures/plot.png" not in deps
    assert "paper/_calkit" not in deps
    assert (
        "paper/_calkit/figures/photo.png"
        not in (stages["build-other"]["deps"])
    )
    # Documents in one folder depend only on what each includes
    assert "results/other.json" in stages["build-other"]["deps"]
    assert "results/other.json" not in deps
    assert "results/metrics.json" not in stages["build-other"]["deps"]
    # One in a folder a stage makes or DVC stores depends on the folder,
    # since which file it is, if any, isn't known until it's there, and only
    # a copy of a file kept in Git is there before the stage runs on any
    # clone, so a file stored with DVC is depended on itself
    deps = stages["build-extra"]["deps"]
    assert {"maps", "photos", "images/logo.png"} <= set(deps)
    assert not any(d.startswith(("maps/", "photos/")) for d in deps)
    assert "extra/_calkit/images/logo.png" not in deps
    # Nor is a file an iterated stage makes, once it's there
    assert "figures/sweep-2.png" in deps
    assert "extra/_calkit/figures/sweep-2.png" not in deps
    # A dot in a name isn't taken for an extension
    assert {"figures/fit_1.5.pdf", "extra/_calkit/figures/fit_1.5.pdf"} <= set(
        deps
    )
    # What's in a folder it reads from another stage is already covered
    assert "extra/plots" in deps
    assert "extra/plots/a.png" not in deps
    deps = stages["build-paper-wdir"]["deps"]
    assert {
        "../figures/plot.png",
        "../results/metrics.json",
        "_calkit/values.tex",
        "_calkit/figures/photo.png",
        "calkit.sty",
    } <= set(deps)
    # And so is what's in a folder it declares
    assert "figures/" in deps
    assert not any(d.startswith("figures/") and d != "figures/" for d in deps)
    # A document that doesn't load calkit.sty depends on no copies
    os.makedirs("plain")
    with open("plain/main.tex", "w") as f:
        f.write("\\documentclass{article}\n")
    ck_info["pipeline"]["stages"]["build-plain"] = {
        "kind": "latex",
        "environment": "tex",
        "target_path": "plain/main.tex",
    }
    stages = calkit.pipeline.to_dvc(ck_info=ck_info, write=False)
    assert not any(
        "_calkit" in d or d.endswith("calkit.sty")
        for d in stages["build-plain"]["deps"]
    )
    # Compiling for a run or check maps the components in, kept out of Git,
    # with one stage building each PDF, as DVC requires
    for name in [
        "build-paper-wdir",
        "maps",
        "sweep",
        "build-extra",
        "export",
        "render",
        "plots",
    ]:
        del ck_info["pipeline"]["stages"][name]
    del ck_info["pipeline"]["stages"]["build-plain"]
    with open("figures/plot.png", "wb") as fb:
        fb.write(b"png")
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    calkit.pipeline.to_dvc(write=True, preprocess_stages=True)
    with open("paper/_calkit/values.tex") as f:
        values = f.read()
    assert "{rmse}{n}{0.123}" in values
    assert "{results/other.json}{x}{n}{1}" in values
    assert "secret" not in values
    assert os.path.isfile("paper/_calkit/figures/plot.png")
    assert calkit.git.get_repo().ignored("paper/calkit.sty")
    os.makedirs(".calkit/env-locks", exist_ok=True)
    with open(".calkit/env-locks/tex", "w") as f:
        f.write("lock")
    for name in ["main", "other"]:
        with open(f"paper/{name}.pdf", "wb") as fb:
            fb.write(b"pdf")
    for path in ["data/summary.json.dvc", "images/logo.png.dvc", "photos.dvc"]:
        os.remove(path)
    calkit.pipeline.to_dvc(write=True)
    subprocess.check_call(
        ["dvc", "commit", "-f", "plot", "build-paper", "build-other"]
    )

    def stale() -> list[str]:
        status = calkit.pipeline.get_status(check_environments=False)
        assert not status.errors, status.errors
        # Nothing the stages read is Git-ignored
        assert not status.ignored_files_in_inputs
        return status.stale_stage_names

    assert stale() == []
    # Without the copies, as in a fresh clone, DVC alone sees the documents
    # as stale, but checking maps the copies in first, so they aren't
    shutil.rmtree("paper/_calkit")
    os.remove("paper/calkit.sty")
    out = subprocess.check_output(["dvc", "status", "--json"], text=True)
    assert "build-paper" in json.loads(out)
    assert stale() == []
    assert os.path.isfile("paper/_calkit/values.tex")
    # A new figure makes only the document including it stale
    with open("figures/photo.png", "wb") as fb:
        fb.write(b"new photo")
    assert stale() == ["build-paper"]
    subprocess.check_call(["dvc", "commit", "-f", "build-paper"])
    # A new value makes the document using it stale, and the other in its
    # folder, since they share values.tex
    with open("results/metrics.json", "w") as f:
        f.write('{"rmse": 0.456}')
    assert sorted(stale()) == ["build-other", "build-paper"]


def test_get_status(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    ck_info = {
        "environments": {
            "py": {
                "kind": "uv-venv",
                "path": "requirements.txt",
                "prefix": ".venv",
            }
        },
        "pipeline": {
            "stages": {
                "get-data": {
                    "kind": "python-script",
                    "environment": "py",
                    "script_path": "something/my-cool-script.py",
                    "outputs": [
                        "my-output.out",
                    ],
                }
            }
        },
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    with open("requirements.txt", "w") as f:
        f.write("requests\n")
    os.makedirs("something", exist_ok=True)
    with open("something/my-cool-script.py", "w") as f:
        f.write(
            "with open('my-output.out', 'w') as f:\n"
            "    f.write('Hello, world!')\n"
        )
    # Each step is reported as it starts, with each environment checked
    steps: list[str] = []
    status = calkit.pipeline.get_status(ck_info=ck_info, progress=steps.append)
    assert steps == [
        "Checking environments",
        "Checking environment 'py'",
        "Compiling pipeline",
        "Cleaning notebooks",
        "Finding stale stages",
    ]
    assert not status.failed_environment_checks
    assert status.is_stale
    assert "get-data" in status.stale_stage_names
    assert status.stale_stages["get-data"].stale_outputs == ["my-output.out"]
    assert status.stale_stages["get-data"].modified_outputs == []
    # Without checking environments, it says what their last checks did
    status = calkit.pipeline.get_status(
        ck_info=ck_info, check_environments=False
    )
    assert status.environment_checks == {}
    assert status.environment_states["py"]["success"]
    assert "get-data" in status.stale_stage_names
    # Run the pipeline and check that status updates to up-to-date
    subprocess.check_call(["calkit", "run"])
    status = calkit.pipeline.get_status(ck_info=ck_info)
    assert not status.failed_environment_checks
    assert not status.is_stale
    assert not status.stale_stage_names
    # Now manually modify the output and ensure we have a changed output, but
    # not a stale output
    with open("my-output.out", "w") as f:
        f.write("Goodbye, world!")
    status = calkit.pipeline.get_status(ck_info=ck_info)
    assert not status.failed_environment_checks
    assert status.is_stale
    assert status.stale_stages["get-data"].modified_outputs == [
        "my-output.out"
    ]
    assert status.stale_stages["get-data"].stale_outputs == []
    # Now change the output back to the original, but modify the script so we
    # can check we have stale outputs due to changed dependencies
    # TODO: Should we distinguish between a changed script and a changed input?
    # Technically in the stage definition there are no inputs
    with open("my-output.out", "w") as f:
        f.write("Hello, world!")
    with open("something/my-cool-script.py", "w") as f:
        f.write(
            "with open('my-output.out', 'w') as f:\n"
            "    f.write('Hello again, world!')\n"
        )
    status = calkit.pipeline.get_status(ck_info=ck_info)
    assert not status.failed_environment_checks
    assert status.is_stale
    assert status.stale_stages["get-data"].modified_inputs == [
        "something/my-cool-script.py"
    ]
    assert status.stale_stages["get-data"].stale_outputs == ["my-output.out"]
    assert status.stale_stages["get-data"].modified_outputs == []
    # Paths tracked where they shouldn't be are found only when asked for,
    # with the DVC index the status already built
    assert status.storage_problems is None
    subprocess.check_call(["git", "add", "-f", "my-output.out"])
    status = calkit.pipeline.get_status(
        ck_info=ck_info, with_storage_problems=True
    )
    assert status.storage_problems is not None
    assert [p["path"] for p in status.storage_problems] == ["my-output.out"]
    assert "storage_problems" not in status.model_dump()
    # Docker not running doesn't stop the status from being worked out; only
    # a Docker environment that has to be checked again fails
    ck_info["environments"]["d"] = {"kind": "docker", "image": "alpine"}
    ck_info["pipeline"]["stages"]["in-docker"] = {
        "kind": "command",
        "command": "echo hi",
        "environment": "d",
    }
    not_running = calkit.docker.DockerNotReadyError("not running")
    with (
        mock.patch("calkit.docker.ensure_ready", side_effect=not_running),
        mock.patch(
            "calkit.cli.check.check_environment", side_effect=not_running
        ),
    ):
        status = calkit.pipeline.get_status(ck_info=ck_info)
        assert not status.errors
        assert status.failed_environment_checks == ["d"]
        # Nor when it can't be started
        start_docker = mock.Mock(side_effect=not_running)
        status = calkit.pipeline.get_status(
            ck_info=ck_info, start_docker=start_docker
        )
        start_docker.assert_called_once()
        assert status.failed_environment_checks == ["d"]
    # Once it's started, its environment is checked as usual
    with (
        mock.patch(
            "calkit.docker.ensure_ready", side_effect=[not_running, None]
        ),
        mock.patch("calkit.cli.check.check_environment"),
    ):
        start_docker = mock.Mock()
        status = calkit.pipeline.get_status(
            ck_info=ck_info, start_docker=start_docker
        )
    start_docker.assert_called_once()
    assert not status.errors
    assert not status.failed_environment_checks


def test_get_status_with_edited_env_spec(tmp_dir, monkeypatch):
    import calkit.environments as envs

    def get_spec_paths(**kwargs) -> dict[str, list[str]]:
        status = calkit.pipeline.get_status(
            ck_info=ck_info, check_environments=False, **kwargs
        )
        return {
            name: [p for p in stage.modified_inputs if p.endswith(".yml")]
            for name, stage in status.stale_stages.items()
        }

    subprocess.check_call(["calkit", "init"])
    # A spec path is reported as the check reads it
    monkeypatch.setenv("SPECS", "specs")
    os.makedirs("specs")
    ck_info: dict = {"environments": {}, "pipeline": {"stages": {}}}
    for env_name in ["a", "b"]:
        env = {"kind": "conda", "path": f"$SPECS/{env_name}.yml"}
        ck_info["environments"][env_name] = env
        with open(os.path.join("specs", f"{env_name}.yml"), "w") as f:
            f.write("dependencies:\n  - python\n")
        lock_fpath = str(get_env_lock_fpath(env=env, env_name=env_name))
        os.makedirs(os.path.dirname(lock_fpath), exist_ok=True)
        with open(lock_fpath, "w") as f:
            f.write("locked\n")
        envs.write_env_spec_hash(
            lock_fpath, envs.env_spec_hash(f"specs/{env_name}.yml")
        )
    for stage_name, env_name, frozen in [
        ("uses-a", "a", False),
        ("uses-b", "b", False),
        ("frozen-on-a", "a", True),
    ]:
        ck_info["pipeline"]["stages"][stage_name] = {
            "kind": "command",
            "command": f"echo {stage_name}",
            "environment": env_name,
            "frozen": frozen,
        }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    assert get_spec_paths() == {"uses-a": [], "uses-b": []}
    # Only the stages using an edited env are stale for it, and not one
    # that's frozen, or not asked about
    with open(os.path.join("specs", "a.yml"), "a") as f:
        f.write("  - scipy\n")
    assert get_spec_paths() == {"uses-a": ["specs/a.yml"], "uses-b": []}
    assert get_spec_paths(targets=["uses-b"]) == {"uses-b": []}


def test_get_status_excludes_frozen_stage(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    ck_info = {
        "environments": {
            "py": {
                "kind": "uv-venv",
                "path": "requirements.txt",
                "prefix": ".venv",
            }
        },
        "pipeline": {
            "stages": {
                "get-data": {
                    "kind": "python-script",
                    "environment": "py",
                    "script_path": "something/my-cool-script.py",
                    "outputs": ["my-output.out"],
                    "frozen": True,
                }
            }
        },
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    with open("requirements.txt", "w") as f:
        f.write("requests\n")
    os.makedirs("something", exist_ok=True)
    with open("something/my-cool-script.py", "w") as f:
        f.write(
            "with open('my-output.out', 'w') as f:\n"
            "    f.write('Hello, world!')\n"
        )
    # The compiled DVC stage must carry frozen: true so DVC itself never
    # reproduces it (this is what actually prevents it from running)
    dvc_stages = calkit.pipeline.to_dvc(ck_info=ck_info)
    assert dvc_stages["get-data"]["frozen"] is True
    # A frozen stage is never reported as stale, even though it has never
    # been run and its outputs do not exist yet
    status = calkit.pipeline.get_status(ck_info=ck_info)
    assert not status.failed_environment_checks
    assert not status.is_stale
    assert "get-data" not in status.stale_stage_names
    # Modifying the script must not make the frozen stage stale either
    with open("something/my-cool-script.py", "w") as f:
        f.write(
            "with open('my-output.out', 'w') as f:\n    f.write('Changed!')\n"
        )
    status = calkit.pipeline.get_status(ck_info=ck_info)
    assert not status.is_stale
    assert "get-data" not in status.stale_stage_names


def test_get_status_includes_always_run_stage(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    ck_info = {
        "environments": {
            "py": {
                "kind": "uv-venv",
                "path": "requirements.txt",
                "prefix": ".venv",
            }
        },
        "pipeline": {
            "stages": {
                "ticker": {
                    "kind": "python-script",
                    "environment": "py",
                    "script_path": "something/my-cool-script.py",
                    "outputs": ["ticker.out"],
                    "always_run": True,
                },
                "normal": {
                    "kind": "python-script",
                    "environment": "py",
                    "script_path": "something/normal-script.py",
                    "outputs": ["normal.out"],
                },
            }
        },
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    with open("requirements.txt", "w") as f:
        f.write("requests\n")
    os.makedirs("something", exist_ok=True)
    with open("something/my-cool-script.py", "w") as f:
        f.write("open('ticker.out', 'w').write('tick')\n")
    with open("something/normal-script.py", "w") as f:
        f.write("open('normal.out', 'w').write('hi')\n")
    # The compiled DVC stage must carry always_changed: true so DVC's status
    # actually emits the "always changed" marker
    dvc_stages = calkit.pipeline.to_dvc(ck_info=ck_info)
    assert dvc_stages["ticker"]["always_changed"] is True
    # Initial status: outputs missing, both stages are stale for real reasons.
    # The always-run stage carries the always_run flag too.
    status = calkit.pipeline.get_status(ck_info=ck_info)
    assert status.is_stale
    assert "ticker" in status.stale_stages
    assert status.stale_stages["ticker"].always_run
    assert "normal" in status.stale_stage_names
    assert "ticker" in status.stale_stage_names
    # Run the pipeline so outputs exist and nothing is "really" stale
    subprocess.check_call(["calkit", "run"])
    status = calkit.pipeline.get_status(ck_info=ck_info)
    # The always-run stage must still be visible — that was the bug
    assert "ticker" in status.stale_stages
    assert status.stale_stages["ticker"].always_run
    assert status.stale_stages["ticker"].stale_outputs == []
    assert status.stale_stages["ticker"].modified_outputs == []
    assert status.stale_stages["ticker"].modified_inputs == []
    assert not status.stale_stages["ticker"].modified_command
    assert status.always_run_stage_names == ["ticker"]
    # A pipeline whose only "stale" stage is always_run must not be marked
    # stale — calkit update relies on is_stale to gate release publication
    assert not status.is_stale
    assert "ticker" not in status.stale_stage_names


def test_stale_stage_detects_always_changed_marker():
    stale_stage = calkit.pipeline.StaleStage.from_status_data(
        status_data=["always changed"],
        configured_outputs=["ticker.out"],
        declared_always_run=True,
    )
    assert stale_stage.always_run
    assert not stale_stage.modified_command
    assert stale_stage.stale_outputs == []
    assert stale_stage.modified_outputs == []
    assert stale_stage.modified_inputs == []


def test_stale_stage_always_changed_with_missing_output():
    # Mirrors DVC's actual output for an always_changed stage whose output
    # is missing from cache: ["always changed"] coexists with a change block.
    stale_stage = calkit.pipeline.StaleStage.from_status_data(
        status_data=[
            {"changed outs": {"ticker.out": "deleted"}},
            "always changed",
        ],
        configured_outputs=["ticker.out"],
        declared_always_run=True,
    )
    assert stale_stage.always_run
    assert stale_stage.stale_outputs == ["ticker.out"]


def test_stale_stage_detects_changed_command():
    stale_stage = calkit.pipeline.StaleStage.from_status_data(
        status_data=[{"changed command": "python src/new-script.py"}],
        configured_outputs=["my-output.out"],
    )
    assert stale_stage.modified_command
    assert stale_stage.stale_outputs == ["my-output.out"]
    assert stale_stage.modified_inputs == []
    assert stale_stage.modified_outputs == []


def test_stale_stage_path_prefix():
    # Isolated subproject paths are subproject-relative from DVC's perspective;
    # path_prefix makes them parent-relative for consistent status display.
    status_data = [
        {
            "changed deps": {"report/main.tex": "modified"},
            "changed outs": {"report/main.pdf": "not in cache"},
        }
    ]
    stale = calkit.pipeline.StaleStage.from_status_data(
        status_data=status_data,
        configured_outputs=["sub2/report/main.pdf"],
        path_prefix="sub2",
    )
    # All paths must be parent-relative
    assert stale.modified_inputs == ["sub2/report/main.tex"]
    assert all(p.startswith("sub2/") for p in stale.stale_outputs)
    # Cross-subproject dep via "../" should be normalized to parent-relative
    status_data_cross = [{"changed deps": {"../shared.txt": "modified"}}]
    stale_cross = calkit.pipeline.StaleStage.from_status_data(
        status_data=status_data_cross,
        configured_outputs=[],
        path_prefix="solver",
    )
    assert stale_cross.modified_inputs == ["shared.txt"]


def test_subproject_configured_outputs_posix_no_duplicate():
    # A non-isolated subproject stage's configured outputs are prefixed with
    # the subproject path. DVC reports those same outputs as repo-root-relative
    # posix paths. Building the configured path with the OS-native separator
    # produced, on Windows, a backslash variant ("sub\out.csv") that escaped
    # path dedup and showed up as a duplicate stale output alongside DVC's
    # posix path ("sub/out.csv"). The configured path must therefore be posix.
    from pathlib import PureWindowsPath

    # The exact construction get_status performs; as_posix() normalizes the
    # separator regardless of platform (PureWindowsPath stands in for Windows).
    configured_output = (
        PureWindowsPath("example-basic") / "data/raw/data.csv"
    ).as_posix()
    assert configured_output == "example-basic/data/raw/data.csv"
    # DVC flagged the stage via a changed command and reports the output as a
    # modified out using the same posix, repo-root-relative path.
    stale_stage = calkit.pipeline.StaleStage.from_status_data(
        status_data=[
            {"changed outs": {"example-basic/data/raw/data.csv": "modified"}},
            "changed command",
        ],
        configured_outputs=[configured_output],
    )
    # The configured output and the DVC-reported output are the same file, so
    # it must appear exactly once -- no separator-variant duplicate.
    assert stale_stage.stale_outputs == ["example-basic/data/raw/data.csv"]


def test_always_run_excludes_subproject_stages():
    # A subproject wrapper stage is marked always-changed purely as a
    # delegation mechanism, so it must not be advertised as an always-run
    # stage of the parent project. A genuine root always-run stage still is.
    status = calkit.pipeline.PipelineStatus(
        has_pipeline=True,
        stale_stages={
            "ticker": StaleStage(always_run=True),
            "example-basic (subproject)": StaleStage(
                always_run=True, is_subproject=True
            ),
        },
    )
    assert status.always_run_stage_names == ["ticker"]
    # The subproject wrapper isn't stale either (pure always-run delegation).
    assert "example-basic (subproject)" not in status.stale_stage_names
    assert not status.is_stale


def test_status_target_matches():
    ss = StaleStage(
        stale_outputs=["data/out.csv"],
        modified_inputs=["data/in.csv"],
    )
    # Root stage selected by its name, the dvc.yaml: form, but not by an
    # unrelated name.
    assert _status_target_matches("build", "build", "build", None, ss)
    assert _status_target_matches("dvc.yaml:build", "build", "build", None, ss)
    assert not _status_target_matches("other", "build", "build", None, ss)
    # A path target (one containing a separator, so it isn't mistaken for a
    # bare stage name) matches a stage with overlapping stale/modified paths.
    assert _status_target_matches("data/out.csv", "build", "build", None, ss)
    assert _status_target_matches("data/in.csv", "build", "build", None, ss)
    assert not _status_target_matches(
        "other/path.csv", "build", "build", None, ss
    )
    # Iterated/matrix stages use a name@param key — targeting the base name
    # (or its dvc.yaml: form) must select each iteration, matching how DVC
    # filtered matrix targets before status was filtered locally.
    assert _status_target_matches("sim", "sim@a", "sim@a", None, ss)
    assert _status_target_matches("dvc.yaml:sim", "sim@a", "sim@a", None, ss)
    assert _status_target_matches("sim@a", "sim@a", "sim@a", None, ss)
    # Subproject stages selected by sp:stage, the whole subproject, and the
    # matrix base name in either form.
    assert _status_target_matches("sp:run", "sp:run", "run", "sp", ss)
    assert _status_target_matches("sp", "sp:run", "run", "sp", ss)
    assert _status_target_matches("sp:sim", "sp:sim@a", "sim@a", "sp", ss)
    assert not _status_target_matches("sp:other", "sp:run", "run", "sp", ss)
    # DVC's native inline-subproject stage form (what translate_run_targets
    # emits for inline subprojects) must also select the stage.
    assert _status_target_matches("sp/dvc.yaml:run", "sp:run", "run", "sp", ss)
    assert _status_target_matches(
        "sp/dvc.yaml:sim", "sp:sim@a", "sim@a", "sp", ss
    )
    assert not _status_target_matches(
        "sp/dvc.yaml:other", "sp:run", "run", "sp", ss
    )


def test_status_target_matches_root_level_path(tmp_path, monkeypatch):
    # A root-level path target without any separator (e.g. ``out.csv`` or a
    # directory ``data``) must still be selectable when it exists on disk; a
    # separator-only heuristic would wrongly treat it as a bare stage name.
    monkeypatch.chdir(tmp_path)
    (tmp_path / "out.csv").write_text("x")
    (tmp_path / "data").mkdir()
    ss = StaleStage(
        stale_outputs=["out.csv"],
        modified_inputs=["data/in.csv"],
    )
    assert _status_target_matches("out.csv", "build", "build", None, ss)
    assert _status_target_matches("./out.csv", "build", "build", None, ss)
    # A directory target overlaps a modified input nested under it.
    assert _status_target_matches("data", "build", "build", None, ss)
    assert _status_target_matches("data/", "build", "build", None, ss)
    # A separator-less target that is neither a stage name nor an existing
    # path is not selected.
    assert not _status_target_matches("missing", "build", "build", None, ss)


def test_collapse_dvc_stages():
    def out_paths(stage):
        return {
            list(o.keys())[0] if isinstance(o, dict) else o
            for o in stage.get("outs", [])
        }

    # Basic case: internal deps are not surfaced; external ones are.
    stages = {
        "stage-a": {
            "cmd": "echo hi",
            "deps": ["../external.txt"],
            "outs": ["internal.txt"],
        },
        "stage-b": {
            "cmd": "echo hi",
            "deps": ["internal.txt"],
            "outs": [{"result.txt": {"cache": False}}],
        },
    }
    collapsed = collapse_dvc_stages(
        stages, cmd="calkit dvc repro", wdir="sub1", desc="wrapper"
    )
    assert collapsed["cmd"] == "calkit dvc repro"
    assert collapsed["wdir"] == "sub1"
    assert collapsed["desc"] == "wrapper"
    assert collapsed["deps"] == ["../external.txt"]
    assert out_paths(collapsed) == {"internal.txt", "result.txt"}
    # All outs are wrapped with cache:false persist:true.
    for o in collapsed["outs"]:
        assert isinstance(o, dict)
        assert list(o.values())[0] == {"cache": False, "persist": True}
    # Without optional args the keys are absent.
    minimal = collapse_dvc_stages(stages)
    assert "cmd" not in minimal
    assert "wdir" not in minimal
    assert "desc" not in minimal
    # Clean case: no always_changed when there is no folder-ancestor drop.
    assert "always_changed" not in collapsed
    assert "always_changed" not in minimal
    # Folder dep that contains output files: dep must be dropped and
    # always_changed set.  Mirrors the real-world scenario where a stage reads
    # ``pubs/JFM/figs`` (a pre-existing directory) while another stage writes
    # individual files into that same directory.
    stages2 = {
        "stage-a": {
            "cmd": "echo hi",
            "deps": ["../in.txt", "pubs/JFM/figs"],
            "outs": ["listing.txt"],
        },
        "stage-b": {
            "cmd": "echo hi",
            "deps": ["listing.txt"],
            "outs": ["pubs/JFM/figs/plot.pdf", "pubs/JFM/figs/other.pdf"],
        },
    }
    collapsed2 = collapse_dvc_stages(stages2)
    assert "pubs/JFM/figs" not in collapsed2["deps"]
    assert "../in.txt" in collapsed2["deps"]
    assert "pubs/JFM/figs/plot.pdf" in out_paths(collapsed2)
    assert "pubs/JFM/figs/other.pdf" in out_paths(collapsed2)
    assert collapsed2.get("always_changed") is True
    # Descendant case: dep is inside an output folder — this is a normal
    # internal drop and must NOT set always_changed.
    stages2b = {
        "stage-a": {
            "cmd": "echo hi",
            "deps": ["../in.txt"],
            "outs": ["data/"],
        },
        "stage-b": {
            "cmd": "echo hi",
            "deps": ["data/file.csv"],
            "outs": ["result.txt"],
        },
    }
    collapsed2b = collapse_dvc_stages(stages2b)
    assert "always_changed" not in collapsed2b
    # Exact-match aliasing: "./file.txt" and "file.txt" must not both appear.
    stages3 = {
        "stage-a": {
            "cmd": "echo hi",
            "deps": ["../in.txt"],
            "outs": ["file.txt"],
        },
        "stage-b": {
            "cmd": "echo hi",
            "deps": ["./file.txt"],
            "outs": ["out.txt"],
        },
    }
    collapsed3 = collapse_dvc_stages(stages3)
    all_paths3 = set(collapsed3["deps"]) | out_paths(collapsed3)
    # "file.txt" and "./file.txt" normalize to the same path; no duplicates.
    assert len([p for p in all_paths3 if p in ("file.txt", "./file.txt")]) <= 1
    # env-lock paths in deps are kept so the wrapper goes stale when a
    # subproject lock file changes.
    stages4 = {
        "stage-a": {
            "cmd": "echo hi",
            "deps": [".calkit/env-locks/main", "../external.txt"],
            "outs": ["output.txt"],
        },
    }
    collapsed4 = collapse_dvc_stages(stages4)
    assert ".calkit/env-locks/main" in collapsed4["deps"]
    # Matrix stage: template variables are expanded before deduplication.
    stages5 = {
        "stage-m": {
            "cmd": "echo ${item.n}",
            "matrix": {"n": [1, 2]},
            "deps": ["../shared.txt"],
            "outs": ["out_${item.n}.txt"],
        },
    }
    collapsed5 = collapse_dvc_stages(stages5)
    assert collapsed5["deps"] == ["../shared.txt"]
    assert out_paths(collapsed5) == {"out_1.txt", "out_2.txt"}


def test_wrapper_stage_no_dep_out_overlap(tmp_dir):
    """Wrapper stage deps and outs must never overlap.

    Covers:
    - Path normalization: ``./out.txt`` and ``out.txt`` are the same file;
      without normalization the set-subtraction misses this and both could
      appear in wrapper deps and outs simultaneously.
    - Defensive deduplication: even if normalization is bypassed, the
      explicit dedup pass keeps such paths only as deps.
    """
    subprocess.check_call(["git", "init"])
    subprocess.check_call(["git", "config", "user.email", "t@t.com"])
    subprocess.check_call(["git", "config", "user.name", "T"])
    os.makedirs("isolated")
    subprocess.check_call(["git", "init"], cwd="isolated")
    subprocess.check_call(
        ["git", "config", "user.email", "t@t.com"], cwd="isolated"
    )
    subprocess.check_call(["git", "config", "user.name", "T"], cwd="isolated")
    subprocess.check_call(["dvc", "init"], cwd="isolated")
    # Two stages: stage-a reads an external dep (with leading ./) and produces
    # internal.txt; stage-b reads internal.txt (no ./) and produces result.txt.
    # The leading "./" on the external dep is the normalization hazard.
    with open("isolated/calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "pipeline": {
                    "stages": {
                        "stage-a": {
                            "kind": "command",
                            "environment": "_system",
                            "command": "cat ../external.txt > internal.txt",
                            "inputs": ["../external.txt"],
                            "outputs": [
                                {"path": "internal.txt", "storage": "git"}
                            ],
                        },
                        "stage-b": {
                            "kind": "command",
                            "environment": "_system",
                            "command": "cat internal.txt > result.txt",
                            "inputs": ["internal.txt"],
                            "outputs": [
                                {"path": "result.txt", "storage": "git"}
                            ],
                        },
                    }
                }
            },
            f,
        )
    # Compile subproject pipeline first so it has a dvc.yaml
    calkit.pipeline.to_dvc(wdir="isolated", write=True, manage_gitignore=False)
    # Inject a "./"-prefixed dep into the compiled dvc.yaml to simulate the
    # path-aliasing scenario that caused the MDOcean/OpenFLASH error.
    with open("isolated/dvc.yaml") as f:
        isolated_dvc = calkit.ryaml.load(f)
    if "stage-b" in isolated_dvc.get("stages", {}):
        stage_b = isolated_dvc["stages"]["stage-b"]
        # Replace the plain dep with the ./-prefixed variant
        stage_b["deps"] = [
            "./" + d if d == "internal.txt" else d
            for d in stage_b.get("deps", [])
        ]
    with open("isolated/dvc.yaml", "w") as f:
        calkit.ryaml.dump(isolated_dvc, f)
    # Build parent pipeline referencing the isolated subproject
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {"subprojects": [{"path": "isolated"}]},
            f,
        )
    with open("external.txt", "w") as f:
        f.write("data")
    dvc_stages = calkit.pipeline.to_dvc(write=False, manage_gitignore=False)
    wrapper = dvc_stages.get("isolated", {})
    assert wrapper, "wrapper stage not generated"
    wrapper_dep_set = set(wrapper.get("deps", []))
    wrapper_out_paths = {
        list(o.keys())[0] if isinstance(o, dict) else o
        for o in wrapper.get("outs", [])
    }
    overlap = wrapper_dep_set & wrapper_out_paths
    assert not overlap, f"wrapper has dep/out overlap: {overlap}"
    # Tree-overlap case: a folder dep whose contents include output files.
    # stage-c reads an external folder ``figs`` and stage-d writes a file
    # inside it.  The wrapper must not list ``figs`` as a dep while also
    # listing ``figs/plot.pdf`` as an out.
    with open("isolated/calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "pipeline": {
                    "stages": {
                        "stage-c": {
                            "kind": "command",
                            "environment": "_system",
                            "command": "ls ../figs > listing.txt",
                            "inputs": ["../figs"],
                            "outputs": [
                                {"path": "listing.txt", "storage": "git"}
                            ],
                        },
                        "stage-d": {
                            "kind": "command",
                            "environment": "_system",
                            "command": "cp listing.txt figs/plot.pdf",
                            "inputs": ["listing.txt"],
                            "outputs": [
                                {"path": "figs/plot.pdf", "storage": "git"}
                            ],
                        },
                    }
                }
            },
            f,
        )
    os.makedirs("figs", exist_ok=True)
    calkit.pipeline.to_dvc(wdir="isolated", write=True, manage_gitignore=False)
    dvc_stages2 = calkit.pipeline.to_dvc(write=False, manage_gitignore=False)
    wrapper2 = dvc_stages2.get("isolated", {})
    assert wrapper2, "wrapper stage not generated"
    wrapper2_deps = wrapper2.get("deps", [])
    wrapper2_out_paths = {
        list(o.keys())[0] if isinstance(o, dict) else o
        for o in wrapper2.get("outs", [])
    }
    # ``../figs`` in the subproject is the external dep; after normalization
    # it becomes a parent-relative path.  No dep should tree-overlap any out.
    from calkit.pipeline.core import _paths_overlap

    for dep in wrapper2_deps:
        for out in wrapper2_out_paths:
            assert not _paths_overlap(dep, out), (
                f"wrapper dep '{dep}' tree-overlaps out '{out}'"
            )


def test_expand_dep_excluding_subprojects(tmp_dir):
    # Directory dep not containing any isolated subproject returns as-is
    os.makedirs("src")
    open("src/a.py", "w").close()
    result = _expand_dep_excluding_subprojects("src", [])
    assert result == ["src"]
    # Directory dep containing an isolated subproject is expanded to siblings
    os.makedirs("sim/modules/SubProj/.dvc")
    open("sim/modules/other.py", "w").close()
    open("sim/run.py", "w").close()
    result = _expand_dep_excluding_subprojects("sim", ["sim/modules/SubProj"])
    assert "sim/run.py" in result
    assert "sim/modules/other.py" in result
    # The isolated subproject itself must not appear in the expansion
    assert not any("SubProj" in r for r in result)
    # A dep that is not a directory returns as-is
    result = _expand_dep_excluding_subprojects(
        "sim/run.py", ["sim/modules/SubProj"]
    )
    assert result == ["sim/run.py"]


def test_translate_run_targets(tmp_dir):
    # Set up a parent project with one inline subproject and one isolated.
    subprocess.check_call(["git", "init"])
    os.makedirs("inline-sp/calkit", exist_ok=True)
    os.makedirs("isolated-sp/.dvc", exist_ok=True)
    # Each has an inline subproject of its own
    for sp in ["inline-sp", "isolated-sp"]:
        os.makedirs(f"{sp}/nested")
        with open(f"{sp}/nested/calkit.yaml", "w") as f:
            calkit.ryaml.dump({"name": "nested"}, f)
    with open("inline-sp/calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "subprojects": [{"path": "nested"}],
                "pipeline": {
                    "stages": {
                        "stage-a": {
                            "kind": "shell-command",
                            "command": "echo a",
                            "environment": "env",
                        },
                        "paper": {
                            "kind": "latex",
                            "environment": "env",
                            "target_path": "main.tex",
                            "diffs": ["v1"],
                        },
                        "report": {
                            "kind": "markdown",
                            "target_path": "report.md",
                        },
                    }
                },
            },
            f,
        )
    with open("inline-sp/report.md", "w") as f:
        f.write("```python calkit stage name=plot environment=env\n1\n```\n")
    with open("isolated-sp/calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "subprojects": [{"path": "nested"}],
                "pipeline": {
                    "stages": {
                        "stage-b": {
                            "kind": "shell-command",
                            "command": "echo b",
                            "environment": "env",
                        },
                        "paper": {
                            "kind": "latex",
                            "environment": "env",
                            "target_path": "main.tex",
                            "diffs": ["v1"],
                        },
                    }
                },
            },
            f,
        )
    ck_info = {
        "subprojects": [
            {"path": "inline-sp"},
            {"path": "isolated-sp"},
        ]
    }
    # Inline subproject: name → dvc.yaml path
    parent, isolated = calkit.pipeline.translate_run_targets(
        ["inline-sp"], ck_info=ck_info
    )
    assert parent == ["inline-sp/dvc.yaml"]
    assert isolated == []
    # Inline subproject: name:stage → dvc.yaml:stage
    parent, isolated = calkit.pipeline.translate_run_targets(
        ["inline-sp:stage-a"], ck_info=ck_info
    )
    assert parent == ["inline-sp/dvc.yaml:stage-a"]
    assert isolated == []
    # Isolated subproject: name → wrapper stage
    parent, isolated = calkit.pipeline.translate_run_targets(
        ["isolated-sp"], ck_info=ck_info
    )
    assert parent == ["isolated-sp"]
    assert isolated == []
    # Isolated subproject: name:stage → isolated_sp_targets
    parent, isolated = calkit.pipeline.translate_run_targets(
        ["isolated-sp:stage-b"], ck_info=ck_info
    )
    assert parent == []
    assert isolated == [("isolated-sp", "stage-b")]
    # A subproject's latex stage's diffs can be named all at once too
    parent, isolated = calkit.pipeline.translate_run_targets(
        ["inline-sp:paper.diffs", "isolated-sp:paper.diffs"], ck_info=ck_info
    )
    assert parent == ["inline-sp/dvc.yaml:paper-diff-v1"]
    assert isolated == [("isolated-sp", "paper-diff-v1")]
    # As can a subproject's markdown stage, read from its own directory
    parent, isolated = calkit.pipeline.translate_run_targets(
        ["inline-sp:report"], ck_info=ck_info
    )
    assert parent == ["inline-sp/dvc.yaml:report/plot"]
    # Unrecognized targets pass through unchanged
    parent, isolated = calkit.pipeline.translate_run_targets(
        ["my-parent-stage"], ck_info=ck_info
    )
    assert parent == ["my-parent-stage"]
    assert isolated == []
    # Mixed: inline stage + isolated stage + plain parent stage
    parent, isolated = calkit.pipeline.translate_run_targets(
        ["inline-sp:stage-a", "isolated-sp:stage-b", "my-parent-stage"],
        ck_info=ck_info,
    )
    assert parent == ["inline-sp/dvc.yaml:stage-a", "my-parent-stage"]
    assert isolated == [("isolated-sp", "stage-b")]
    # A nested subproject is named by its path, and run by the nearest
    # project with its own DVC repo
    parent, isolated = calkit.pipeline.translate_run_targets(
        ["inline-sp/nested:s", "inline-sp/nested", "isolated-sp/nested:s"],
        ck_info=ck_info,
    )
    assert parent == [
        "inline-sp/nested/dvc.yaml:s",
        "inline-sp/nested/dvc.yaml",
    ]
    assert isolated == [("isolated-sp", "nested/dvc.yaml:s")]
    # A nested one's directory name works too, unless it's ambiguous, as
    # here, where both subprojects have one called 'nested'
    with pytest.raises(
        ValueError, match="inline-sp/nested, isolated-sp/nested"
    ):
        calkit.pipeline.translate_run_targets(["nested:s"], ck_info=ck_info)
    os.rename("isolated-sp/nested", "isolated-sp/other")
    parent, isolated = calkit.pipeline.translate_run_targets(
        ["nested:s", "nested"], ck_info=ck_info
    )
    assert parent == [
        "inline-sp/nested/dvc.yaml:s",
        "inline-sp/nested/dvc.yaml",
    ]
    # But a bare name is this project's stage first
    ck_info["pipeline"] = {"stages": {"nested": {}}}
    parent, isolated = calkit.pipeline.translate_run_targets(
        ["nested"], ck_info=ck_info
    )
    assert parent == ["nested"]
    # An iterated stage finding paths stands for its items' stages
    ck_info["pipeline"] = {
        "stages": {
            "fit": {
                "kind": "python-script",
                "script_path": "fit.py",
                "detect_inputs": True,
                "iterate_over": [{"arg_name": "c", "values": ["a", "b c"]}],
            },
            "sweep": {
                "kind": "command",
                "command": "run {c}",
                "iterate_over": [{"arg_name": "c", "values": ["a"]}],
            },
        }
    }
    parent, _ = calkit.pipeline.translate_run_targets(
        ["fit", "fit@b c", "sweep@a"], ck_info=ck_info
    )
    assert parent == ["fit[a]", "fit[b c]", "fit[b c]", "sweep@a"]


def test_to_dvc_stage_outputs_across_folders(tmp_dir):
    stage = {"kind": "shell-command", "command": "x", "environment": "_system"}
    cases = {"iterate_over": [{"arg_name": "case", "values": ["a", "b"]}]}
    stages = calkit.pipeline.to_dvc(
        {
            "pipeline": {
                "stages": {
                    "sims": stage
                    | {"wdir": "sims", "outputs": ["raw/{case}.txt"]}
                    | cases,
                    "same": stage
                    | {
                        "wdir": "sims",
                        "inputs": [{"from_stage_outputs": "sims@a"}],
                    },
                    "other": stage
                    | {
                        "wdir": "post",
                        "inputs": [{"from_stage_outputs": "sims@a"}],
                    },
                    "top": stage
                    | {"inputs": [{"from_stage_outputs": "sims"}]},
                }
            }
        },
        write=False,
    )
    assert stages["same"]["deps"] == ["raw/a.txt"]
    assert stages["other"]["deps"] == ["../sims/raw/a.txt"]
    assert stages["top"]["deps"] == ["sims/raw/a.txt", "sims/raw/b.txt"]


def test_get_gated_stages_finding_paths(tmp_dir):
    def get_gated(blocked_by: dict | None = None, **stages: dict) -> set[str]:
        gated, errors = calkit.pipeline.get_gated_stages(
            {
                "pipeline": {
                    "stages": {
                        name: {
                            "kind": "shell-command",
                            "environment": "_system",
                        }
                        | stage
                        for name, stage in stages.items()
                    }
                }
            },
            interactive=False,
            blocked_by=blocked_by,
        )
        assert not errors
        return set(gated)

    iterate_over = [
        {"arg_name": "app", "values": ["git", "calkit-test-no-such-app"]}
    ]
    up = {
        "command": "up",
        "requirements": ["calkit-test-no-such-app"],
        "outputs": ["up.txt"],
    }
    each_up = {
        "command": "up {app}",
        "requirements": ["{app}"],
        "iterate_over": iterate_over,
        "outputs": ["up-{app}.txt"],
    }
    # A stage detecting what a skipped one makes, or reading a file listing
    # it, can't run either, nor can what comes after
    os.makedirs(".calkit/detected-inputs")
    with open(".calkit/detected-inputs/down.json", "w") as f:
        json.dump({"inputs": ["up.txt"]}, f)
    with open("list.txt", "w") as f:
        f.write("up.txt\n")
    last = {"command": "last", "inputs": ["down.txt"]}
    for down in [
        {"detect_inputs": True},
        {"inputs": [{"kind": "list-file", "path": "list.txt"}]},
    ]:
        down |= {"command": "down", "outputs": ["down.txt"]}
        assert get_gated(up=up, down=down, last=last) == {"up", "down", "last"}
    # Only the items taking a skipped item's outputs are, however it's
    # compiled, or all of them if the whole stage is skipped
    down = {
        "command": "down {app}",
        "iterate_over": iterate_over,
        "inputs": [{"from_stage_outputs": "up@{app}"}],
    }
    for detects in (False, True):
        each_up["detect_inputs"] = detects
        assert get_gated(up=each_up, down=down) == {
            "up@calkit-test-no-such-app",
            "down@calkit-test-no-such-app",
        }
        assert get_gated(
            up=each_up | {"requirements": up["requirements"]}, down=down
        ) == {"up", "down@git", "down@calkit-test-no-such-app"}
    # An item taking one that's already here can run, though the stage that
    # makes it is skipped as a whole, with paths relative to each stage's
    # folder, and each waits on what it needs
    os.makedirs("sub")
    with open("sub/up-git.txt", "w") as f:
        f.write("")
    each_up |= {"requirements": up["requirements"], "wdir": "sub"}
    taken = down
    detected = {
        "command": "down {app}",
        "iterate_over": iterate_over,
        "wdir": "sub",
        "detect_inputs": True,
    }
    os.makedirs("sub/.calkit/detected-inputs/down")
    for app in ["git", "calkit-test-no-such-app"]:
        path = f"sub/.calkit/detected-inputs/down/{app}.json"
        with open(path, "w") as f:
            json.dump({"inputs": [f"up-{app}.txt"]}, f)
    for detects in (False, True):
        each_up["detect_inputs"] = detects
        for down in (taken, detected):
            blocked_by: dict = {}
            gated = get_gated(blocked_by, up=each_up, down=down)
            assert gated == {"up", "down@calkit-test-no-such-app"}
            assert blocked_by == {"down@calkit-test-no-such-app": {"up"}}
    # What a skipped stage makes isn't known without the file listing it,
    # nor from its items if it has none, but what comes after still waits
    lists = {
        "command": "up",
        "outputs": [{"kind": "list-file", "path": "outs.txt"}],
    }
    lister = up | {"outputs": ["outs.txt"]}
    down = {"command": "down", "inputs": [{"from_stage_outputs": "up"}]}
    assert get_gated(lister=lister, up=lists, down=down) == {
        "lister",
        "up",
        "down",
    }
    empty = [{"arg_name": "app", "values": ["git"], "exclude": ["git"]}]
    assert get_gated(
        up=up | {"iterate_over": empty},
        down={"command": "down", "inputs": ["up.txt"]},
    ) == {"up", "down"}
    # What a stage runs is needed too, and one item can need another's
    script = {"kind": "shell-script", "script_path": "up.txt"}
    assert get_gated(up=up, down=script) == {"up", "down"}
    steps = [
        {"arg_name": ["old", "new"], "values": [[i, i + 1] for i in range(5)]}
    ]
    step = {
        "command": "step",
        "iterate_over": steps,
        "inputs": ["step-{old}.txt"],
        "outputs": ["step-{new}.txt"],
    }
    first = up | {"outputs": ["step-0.txt"]}
    assert len(get_gated(up=first, step=step)) == 6


def test_get_upstream_stages_by_project(tmp_dir):
    subprocess.check_call(["git", "init", "-q"])
    subprocess.check_call(["dvc", "init", "-q"])
    for name in ["a", "b"]:
        with open(f"{name}.txt", "w") as f:
            f.write("")
    # An isolated subproject, run whole by its wrapper stage
    os.makedirs("sub")
    subprocess.check_call(["git", "init", "-q"], cwd="sub")
    subprocess.check_call(["dvc", "init", "-q"], cwd="sub")
    with open("sub/calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "pipeline": {
                    "stages": {
                        "make": {
                            "kind": "command",
                            "environment": "_system",
                            "command": "echo sub > out.txt",
                            "outputs": [{"path": "out.txt", "storage": "git"}],
                        }
                    }
                }
            },
            f,
        )
    ck_info = {
        "subprojects": [{"path": "sub"}],
        "environments": {
            "py-a": {"kind": "uv-venv", "path": "a.txt", "prefix": ".venv-a"},
            "py-b": {"kind": "uv-venv", "path": "b.txt", "prefix": ".venv-b"},
        },
        "pipeline": {
            "stages": {
                "prep": {
                    "kind": "command",
                    "environment": "_system",
                    "command": "echo prep > prep.txt",
                    "outputs": [{"path": "prep.txt", "storage": "git"}],
                },
                "fit": {
                    "kind": "command",
                    "environment": "{env}",
                    "command": "cat prep.txt",
                    "inputs": ["prep.txt"],
                    "iterate_over": [
                        {"arg_name": "env", "values": ["py-a", "py-b"]}
                    ],
                },
                # Works in the subproject's folder without running it
                "in-sub": {
                    "kind": "command",
                    "environment": "_system",
                    "command": "cat out.txt",
                    "wdir": "sub",
                },
                "use-sub": {
                    "kind": "command",
                    "environment": "_system",
                    "command": "cat sub/out.txt",
                    "inputs": ["sub/out.txt"],
                },
            }
        },
    }
    calkit.save_calkit_info(ck_info)
    calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    # An iterated stage's item, not its siblings, so only its environment
    # is checked, with what it reads from
    upstream = calkit.pipeline.get_upstream_stages_by_project(
        ["fit@py-b"], ck_info=ck_info
    )
    assert upstream == {".": {"fit@py-b", "prep"}}
    names = calkit.environments.get_pipeline_env_names(
        ck_info=ck_info, targets=sorted(upstream["."] or [])
    )[0]
    assert names == ["py-b"]
    # As is one that compiles to a stage of its own. Detecting inputs takes
    # no environment, except for MATLAB code, which takes every item's.
    ck_info["pipeline"]["stages"]["found"] = ck_info["pipeline"]["stages"][
        "fit"
    ] | {"kind": "shell-command", "detect_inputs": True}
    calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    upstream = calkit.pipeline.get_upstream_stages_by_project(
        ["found@py-b"], ck_info=ck_info
    )
    assert upstream == {".": {"found[py-b]", "found/detect-inputs", "prep"}}
    for detect_inputs, targets, env_names in [
        (True, upstream["."], ["py-b"]),
        (True, ["found/detect-inputs"], []),
        (["post.m"], ["found/detect-inputs"], ["py-a", "py-b"]),
    ]:
        ck_info["pipeline"]["stages"]["found"]["detect_inputs"] = detect_inputs
        names = calkit.environments.get_pipeline_env_names(
            ck_info=ck_info, targets=sorted(targets or [])
        )[0]
        assert names == env_names
    del ck_info["pipeline"]["stages"]["found"]
    calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    # A stage working in an isolated subproject's folder doesn't run its
    # pipeline, but its wrapper does
    upstream = calkit.pipeline.get_upstream_stages_by_project(
        ["in-sub"], ck_info=ck_info
    )
    assert upstream == {".": {"in-sub"}}
    upstream = calkit.pipeline.get_upstream_stages_by_project(
        ["use-sub"], ck_info=ck_info
    )
    assert upstream == {".": {"use-sub", "sub"}, "sub": None}
    # Not known for a stage that isn't compiled
    assert (
        calkit.pipeline.get_upstream_stages_by_project(
            ["nope"], ck_info=ck_info
        )
        is None
    )


def test_get_concurrent_scheduler_stages():
    ck_info = {
        "environments": {
            "slurm": {"kind": "slurm"},
            "pbs": {"kind": "pbs"},
            "py": {"kind": "uv", "path": "pyproject.toml"},
        },
        "pipeline": {
            "stages": {
                # Eligible: iterate_over on a slurm env.
                "sweep": {
                    "kind": "shell-script",
                    "script_path": "r.sh",
                    "environment": "slurm",
                    "iterate_over": [{"arg_name": "x", "values": [1, 2, 3]}],
                },
                # Eligible: pbs as the outer half of a composite env.
                "sweep-pbs": {
                    "kind": "python-script",
                    "script_path": "r.py",
                    "environment": "pbs:py",
                    "iterate_over": [{"arg_name": "x", "values": [1, 2]}],
                },
                # Excluded: not iterated, so DVC runs it serially as usual.
                "single": {
                    "kind": "shell-script",
                    "script_path": "r.sh",
                    "environment": "slurm",
                },
                # Excluded: non-scheduler environment.
                "local-sweep": {
                    "kind": "python-script",
                    "script_path": "r.py",
                    "environment": "py",
                    "iterate_over": [{"arg_name": "x", "values": [1, 2]}],
                },
            }
        },
    }
    result = calkit.pipeline.get_concurrent_scheduler_stages(ck_info)
    assert sorted(result) == ["sweep", "sweep-pbs"]


def test_get_matrix_item_targets(tmp_dir):

    subprocess.check_call(["git", "init"])
    subprocess.check_call([sys.executable, "-m", "dvc", "init"])
    # 'work' is a scalar matrix depending on a shared upstream 'prep';
    # 'table' is a table-like matrix (dict values, as compiled from a list
    # arg_name), which DVC names by index (table@_arg00, ...).
    dvc_yaml = {
        "stages": {
            "prep": {
                "cmd": "echo shared > shared.txt",
                "outs": ["shared.txt"],
            },
            "work": {
                "matrix": {"arg": ["a", "b", "c"]},
                "cmd": "cat shared.txt > out-${item.arg}.txt",
                "deps": ["shared.txt"],
                "outs": ["out-${item.arg}.txt"],
            },
            "table": {
                "matrix": {
                    "_arg0": [
                        {"v1": 1, "v2": "a"},
                        {"v1": 2, "v2": "b"},
                    ]
                },
                "cmd": (
                    "echo ${item._arg0.v1} "
                    "> t-${item._arg0.v1}-${item._arg0.v2}.txt"
                ),
                "outs": ["t-${item._arg0.v1}-${item._arg0.v2}.txt"],
            },
        }
    }
    with open("dvc.yaml", "w") as f:
        calkit.ryaml.dump(dvc_yaml, f)
    # A single-file `.dvc` stage exposes a base `Stage` with no `name` attr;
    # the matrix lookup must skip it instead of raising AttributeError.
    with open("tracked.txt", "w") as f:
        f.write("tracked\n")
    subprocess.check_call([sys.executable, "-m", "dvc", "add", "tracked.txt"])
    items, upstreams = calkit.pipeline.get_matrix_item_targets("work")
    # Each iteration is addressable; the shared upstream is reported so the
    # caller can build it before fanning the items out concurrently. Results
    # come back in a deterministic (sorted) order.
    assert items == ["work@a", "work@b", "work@c"]
    assert upstreams == ["prep"]
    # Table-like (dict-valued) matrix items are still found via the stage@
    # prefix even though DVC names them by index.
    table_items, table_ups = calkit.pipeline.get_matrix_item_targets("table")
    assert table_items == ["table@_arg00", "table@_arg01"]
    assert table_ups == []
    # A stage with no matrix has no item targets.
    items2, _ = calkit.pipeline.get_matrix_item_targets("prep")
    assert items2 == []


def test_reproduce_targets_concurrently():
    import threading
    import time

    state = {"active": 0, "peak": 0}
    lock = threading.Lock()

    def fake(target: str) -> int:
        # Track peak simultaneous runners to confirm the worker bound holds.
        with lock:
            state["active"] += 1
            state["peak"] = max(state["peak"], state["active"])
        time.sleep(0.1)
        with lock:
            state["active"] -= 1
        # One target "fails" so we confirm return codes propagate per target.
        return 1 if target == "work@b" else 0

    targets = ["work@a", "work@b", "work@c", "work@d", "work@e"]
    results = calkit.pipeline.reproduce_targets_concurrently(
        targets, max_workers=2, run_one=fake
    )
    assert results == {
        "work@a": 0,
        "work@b": 1,
        "work@c": 0,
        "work@d": 0,
        "work@e": 0,
    }
    assert state["peak"] == 2


def test_warn_on_latexmkrc_out_dir_mismatch(tmp_dir):
    os.makedirs("paper")
    rc_path = "paper/.latexmkrc"
    stage = LatexStage(
        name="build-paper",
        environment="tex",
        target_path="paper/main.tex",
        latexmkrc_path=rc_path,
    )
    # latexmkrc redirects the PDF but output_dir is unset. $out_dir is
    # source-relative (latexmk -cd), so 'build' resolves to 'paper/build'
    # from the project root; the warning suggests that project-root value.
    with open(rc_path, "w") as f:
        f.write("$out_dir = 'build';\n$aux_dir = 'aux';\n")
    with pytest.warns(UserWarning, match=r"output_dir: paper/build"):
        _warn_on_latexmkrc_out_dir_mismatch(stage)
    # A bare source-relative value in output_dir is still flagged (it would be
    # interpreted as project-root 'build', not 'paper/build')
    stage.output_dir = "build"
    with pytest.warns(UserWarning, match=r"output_dir: paper/build"):
        _warn_on_latexmkrc_out_dir_mismatch(stage)
    # When output_dir matches the resolved project-root path, no warning
    stage.output_dir = "paper/build"
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        _warn_on_latexmkrc_out_dir_mismatch(stage)
    # $out_dir = '.' means "next to the source" == output_dir unset; a
    # non-None output_dir is flagged with advice to remove it
    stage.output_dir = "paper/build"
    with open(rc_path, "w") as f:
        f.write("$out_dir = '.';\n")
    with pytest.warns(UserWarning, match=r"remove output_dir"):
        _warn_on_latexmkrc_out_dir_mismatch(stage)
    # $out_dir = '.' with output_dir unset -> no warning
    stage.output_dir = None
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        _warn_on_latexmkrc_out_dir_mismatch(stage)
    # A computed (non-literal) $out_dir is left alone -> no warning
    with open(rc_path, "w") as f:
        f.write("$out_dir = $ENV{BUILD_DIR};\n")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        _warn_on_latexmkrc_out_dir_mismatch(stage)
    # No latexmkrc referenced -> no file read, no warning
    stage.latexmkrc_path = None
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        _warn_on_latexmkrc_out_dir_mismatch(stage)


def test_ensure_latex_aux_gitignore(tmp_dir):
    os.makedirs("paper")
    stage = LatexStage(
        name="build-paper",
        environment="tex",
        target_path="paper/main.tex",
    )
    # A pre-existing, unrelated .gitignore entry that must be preserved
    gitignore_path = os.path.join("paper", ".gitignore")
    with open(gitignore_path, "w") as f:
        f.write("figs/*.png\n")
    # The managed block is written to the document directory's .gitignore
    changed = _ensure_latex_aux_gitignore(stage)
    assert changed
    with open(gitignore_path) as f:
        contents = f.read()
    assert "figs/*.png" in contents
    assert "*.aux" in contents
    assert "*.fdb_latexmk" in contents
    assert "*.synctex.gz" in contents
    assert "*.log" in contents
    # The compiled PDF must never be ignored
    assert "*.pdf" not in contents
    assert "managed by calkit" in contents
    assert contents.count("# >>> calkit latex aux files") == 1
    # calkit.sty is only ignored for a document that loads it, which only
    # then gets one
    assert "/calkit.sty" not in contents
    stage._loads_calkit = True
    assert _ensure_latex_aux_gitignore(stage)
    with open(gitignore_path) as f:
        assert "/calkit.sty" in f.read()
    stage._loads_calkit = False
    assert _ensure_latex_aux_gitignore(stage)
    # Idempotent: re-running makes no change
    assert _ensure_latex_aux_gitignore(stage) is False
    # The globs are unanchored regardless of output_dir, so they catch aux
    # files in an output/aux subdirectory too; output_dir does not change the
    # written patterns (it is handled by pdf_path/the lint, not the gitignore)
    stage.output_dir = "paper/build"
    assert _ensure_latex_aux_gitignore(stage) is False
    with open(gitignore_path) as f:
        contents = f.read()
    assert "*.aux" in contents
    assert "*.pdf" not in contents
    # The block is not duplicated and the unrelated entry survives
    assert contents.count("# >>> calkit latex aux files") == 1
    assert "figs/*.png" in contents
    # An aux dir is ignored whole, since packages write files with any
    # extension, but not one outside the source directory
    stage.output_dir = None
    stage.aux_dir = "paper/aux"
    assert _ensure_latex_aux_gitignore(stage)
    with open(gitignore_path) as f:
        contents = f.read()
    assert "/aux/*\n" in contents
    assert "!/aux/*.pdf" not in contents
    # Unless the PDF goes there too
    stage.output_dir = "paper/aux"
    assert _ensure_latex_aux_gitignore(stage)
    with open(gitignore_path) as f:
        assert "!/aux/*.pdf" in f.read()
    # One outside it ignores itself, keeping anything else in its .gitignore
    stage.output_dir = None
    stage.aux_dir = "build/aux"
    os.makedirs("build/aux")
    with open("build/aux/.gitignore", "w") as f:
        f.write("mine\n")
    assert _ensure_latex_aux_gitignore(stage)
    with open(gitignore_path) as f:
        assert "aux/*" not in f.read()
    with open("build/aux/.gitignore") as f:
        contents = f.read()
    assert contents.startswith("mine\n")
    assert "\n*\n" in contents
    assert "!*.pdf" not in contents
    assert _ensure_latex_aux_gitignore(stage) is False
    # Including one above the source directory, created if need be
    for aux_dir, output_dir in [("aux", None), ("aux", "aux")]:
        stage.aux_dir = aux_dir
        stage.output_dir = output_dir
        assert _ensure_latex_aux_gitignore(stage)
        with open("aux/.gitignore") as f:
            contents = f.read()
        assert "\n*\n" in contents
        assert ("!*.pdf" in contents) == (output_dir is not None)
    # But not the project itself or one outside it
    stage.output_dir = None
    for aux_dir in [".", "build/../", "..", "../aux", "/aux", "C:\\aux"]:
        stage.aux_dir = aux_dir
        assert _ensure_latex_aux_gitignore(stage) is False
    assert not os.path.exists(".gitignore")
    assert not os.path.exists("../aux")
    # Nor the source directory itself
    stage.aux_dir = "paper"
    assert _ensure_latex_aux_gitignore(stage) is False
    # Windows separators name the same directory
    stage.aux_dir = "paper\\aux"
    assert _ensure_latex_aux_gitignore(stage)
    with open(gitignore_path) as f:
        assert "/aux/*\n" in f.read()
    # When the stage has a wdir, paths are relative to it, so the .gitignore
    # lands under <wdir>/<source dir>, not the project root
    os.makedirs("sub/doc")
    wdir_stage = LatexStage(
        name="build-sub",
        environment="tex",
        wdir="sub",
        target_path="doc/main.tex",
    )
    assert _ensure_latex_aux_gitignore(wdir_stage)
    assert not os.path.exists(os.path.join("doc", ".gitignore"))
    with open(os.path.join("sub", "doc", ".gitignore")) as f:
        assert "*.aux" in f.read()


def test_get_status_ignored_files_in_inputs(tmp_dir):
    # DVC hashes a directory input as a whole, .gitignore or not, so a stray
    # ignored file makes a stage stale here and up to date in CI (or vice
    # versa) with nothing showing in Git status (calkit#1036)
    subprocess.check_call(["calkit", "init"])
    os.makedirs("data")
    with open("data/tracked.txt", "w") as f:
        f.write("tracked")
    with open("data/ignored.txt", "w") as f:
        f.write("ignored")
    # Ignored by Git but also by DVC, so it never affects the hash
    with open("data/scratch.log", "w") as f:
        f.write("scratch")
    with open("data/.gitignore", "w") as f:
        f.write("ignored.txt\n*.log\n")
    with open(".dvcignore", "a") as f:
        f.write("*.log\n")
    # A directory input with nothing ignored inside
    os.makedirs("clean")
    with open("clean/a.txt", "w") as f:
        f.write("a")
    # DVC-tracked inputs are Git-ignored by design, as a whole directory or
    # a single file inside one
    os.makedirs("tracked_dir")
    with open("tracked_dir/model.bin", "w") as f:
        f.write("weights")
    subprocess.check_call([sys.executable, "-m", "dvc", "add", "tracked_dir"])
    os.makedirs("mixed_dir")
    with open("mixed_dir/big.bin", "w") as f:
        f.write("big")
    subprocess.check_call(
        [sys.executable, "-m", "dvc", "add", "mixed_dir/big.bin"]
    )
    # What Calkit copies a document's components into, ignored but written
    # on every machine, so nothing to warn about
    os.makedirs("paper/_calkit")
    with open("paper/_calkit/fig.png", "w") as f:
        f.write("png")
    with open("paper/_calkit/.gitignore", "w") as f:
        f.write("*\n")
    subprocess.check_call(["git", "add", "-A"])
    subprocess.check_call(["git", "commit", "-m", "Add data"])
    ck_info = {
        "pipeline": {
            "stages": {
                "process-data": {
                    "kind": "command",
                    "environment": "_system",
                    "command": "echo ok > out.txt",
                    "inputs": ["data"],
                    "outputs": ["out.txt"],
                },
                "process-clean": {
                    "kind": "command",
                    "environment": "_system",
                    "command": "echo ok > out2.txt",
                    "inputs": ["clean"],
                    "outputs": ["out2.txt"],
                },
                "process-tracked": {
                    "kind": "command",
                    "environment": "_system",
                    "command": "echo ok > out3.txt",
                    "inputs": ["tracked_dir", "mixed_dir"],
                    "outputs": ["out3.txt"],
                },
                "process-components": {
                    "kind": "command",
                    "environment": "_system",
                    "command": "echo ok > out4.txt",
                    "inputs": ["paper/_calkit"],
                    "outputs": ["out4.txt"],
                },
            }
        },
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    # Nothing has run, so everything is stale and DVC reports each input as
    # modified; the ignored file is called out on the input it lives in and
    # nowhere else
    status = calkit.pipeline.get_status()
    assert set(status.stale_stages) == {
        "process-data",
        "process-clean",
        "process-tracked",
        "process-components",
    }
    stale = status.stale_stages["process-data"]
    assert "data" in stale.modified_inputs
    assert stale.ignored_files_in_inputs == {"data": ["data/ignored.txt"]}
    assert not status.stale_stages["process-clean"].ignored_files_in_inputs
    assert not status.stale_stages["process-tracked"].ignored_files_in_inputs
    assert not status.stale_stages[
        "process-components"
    ].ignored_files_in_inputs
    assert status.ignored_files_in_inputs == {}
    # Once run, the pipeline is up to date, but the ignored file is still in
    # the hash, so a fresh checkout would see process-data as stale
    subprocess.check_call(["calkit", "run"])
    subprocess.check_call(["git", "add", "-A"])
    subprocess.check_call(["git", "commit", "-m", "Run pipeline"])
    status = calkit.pipeline.get_status()
    assert not status.stale_stages
    assert status.ignored_files_in_inputs == {
        "process-data": {"data": ["data/ignored.txt"]}
    }
    # Targets limit the report to the stages asked about
    status = calkit.pipeline.get_status(targets=["process-clean"])
    assert status.ignored_files_in_inputs == {}
    status = calkit.pipeline.get_status(targets=["data"])
    assert "process-data" in status.ignored_files_in_inputs
    # Editing the ignored file changes the directory hash with nothing to
    # show for it in Git status, which is exactly the case to explain
    with open("data/ignored.txt", "a") as f:
        f.write("more")
    status = calkit.pipeline.get_status()
    assert set(status.stale_stages) == {"process-data"}
    stale = status.stale_stages["process-data"]
    assert stale.ignored_files_in_inputs == {"data": ["data/ignored.txt"]}
    assert status.ignored_files_in_inputs == {}


def test_to_dvc_latex_diff_stages():
    ck_info = {
        "environments": {"tex": {"kind": "docker", "image": "texlive"}},
        "pipeline": {
            "stages": {
                "make-figs": {
                    "kind": "shell-command",
                    "environment": "_system",
                    "command": "echo hi",
                    "outputs": ["figs/plot.png"],
                },
                "paper": {
                    "kind": "latex",
                    "environment": "tex",
                    "target_path": "pubs/paper-1/main.tex",
                    "inputs": [{"from_stage_outputs": "make-figs"}],
                    "diffs": [["v1", "v2"], "main"],
                },
            }
        },
    }
    stages = calkit.pipeline.to_dvc(ck_info=ck_info, write=False)
    # Building the document and comparing revisions of it are separate
    # stages, so adding a comparison doesn't rebuild the paper
    assert set(stages) == {
        "make-figs",
        "paper",
        "paper-diff-v1-v2",
        "paper-diff-main",
    }
    assert stages["paper"]["outs"] == ["pubs/paper-1/main.pdf"]
    assert stages["paper-diff-v1-v2"]["outs"] == [
        ".calkit/latex-diffs/v1..v2/pubs/paper-1/main.pdf"
    ]
    # A diff reads another stage's outputs just like the build does
    assert "figs/plot.png" in stages["paper"]["deps"]
    assert "figs/plot.png" in stages["paper-diff-main"]["deps"]
    for name in ["paper-diff-main", "paper-diff-v1-v2"]:
        assert "--input figs/plot.png" in stages[name]["cmd"]
    # A latex stage's diffs can be run together by naming them after it
    targets, _ = calkit.pipeline.translate_run_targets(
        ["paper.diffs", "other"], ck_info=ck_info
    )
    assert targets == ["paper-diff-v1-v2", "paper-diff-main", "other"]
    targets, _ = calkit.pipeline.translate_run_targets(
        ["paper-diff-main"], ck_info=ck_info
    )
    assert targets == ["paper-diff-main"]
    ck_info["pipeline"]["stages"]["no-diffs"] = {
        "kind": "latex",
        "environment": "tex",
        "target_path": "other/main.tex",
    }
    with pytest.raises(ValueError, match="has no diffs"):
        calkit.pipeline.translate_run_targets(
            ["no-diffs.diffs"], ck_info=ck_info
        )
    del ck_info["pipeline"]["stages"]["no-diffs"]
    # A generated name that collides with one the user wrote is an error,
    # not something to work around: the name is addressable and is the
    # stage's identity in dvc.lock, so it can't be allowed to shift
    ck_info["pipeline"]["stages"]["paper-diff-v1-v2"] = {
        "kind": "shell-command",
        "environment": "_system",
        "command": "echo hi",
    }
    with pytest.raises(ValueError, match="already exists"):
        calkit.pipeline.to_dvc(ck_info=ck_info, write=False)


def test_revision_key(tmp_dir):
    import calkit.pipeline

    def commit(path: str, message: str) -> None:
        subprocess.check_call(["git", "-C", path, "add", "-A"])
        subprocess.check_call(
            [
                "git",
                "-C",
                path,
                "-c",
                "user.email=t@e.com",
                "-c",
                "user.name=T",
                "commit",
                "-qm",
                message,
            ]
        )

    # A key is bound to one repo. Caching it on wdir looked harmless until
    # you notice wdir is usually None, which made every project in a
    # process share whichever repo was compiled first.
    keys = {}
    cwd = os.getcwd()
    for name in ["one", "two"]:
        path = os.path.join(tmp_dir, name)
        os.makedirs(os.path.join(path, "paper"))
        subprocess.check_call(["git", "init", "-q", "-b", "main", path])
        with open(os.path.join(path, "paper", "main.tex"), "w") as f:
            f.write(name)
        commit(path, name)
        os.chdir(path)
        try:
            key = calkit.pipeline.core._revision_key(None, ["paper/"])
            assert key is not None
            keys[name] = key("HEAD")
        finally:
            os.chdir(cwd)
    assert keys["one"] != keys["two"]
    # A key names what's read rather than a commit, so a commit that leaves
    # that alone doesn't change it, including a .gitignore beside it
    one = os.path.join(tmp_dir, "one")
    os.chdir(one)
    try:
        key = calkit.pipeline.core._revision_key(None, ["paper/"])
        assert key is not None
        with open("other.txt", "w") as f:
            f.write("unrelated")
        with open("paper/.gitignore", "w") as f:
            f.write("*.aux\n")
        commit(one, "unrelated")
        assert key("HEAD") == keys["one"]
        with open("paper/main.tex", "a") as f:
            f.write(" edited")
        commit(one, "edit")
        assert key("HEAD") != keys["one"]
        # The same content reached by different commits, e.g., after a
        # rebase, has the same key
        subprocess.check_call(["git", "checkout", "-qb", "redo", "HEAD~2"])
        with open("paper/main.tex", "w") as f:
            f.write("one edited")
        commit(one, "same edit, different commit")
        assert key("HEAD") == key("main")
    finally:
        os.chdir(cwd)


def test_to_dvc_working_tree_latex_diff_staleness(tmp_dir):
    import calkit.pipeline

    def commit(message: str) -> None:
        subprocess.check_call(["git", "add", "-A"])
        subprocess.check_call(
            [
                "git",
                "-c",
                "user.email=t@e.com",
                "-c",
                "user.name=T",
                "commit",
                "-qm",
                message,
            ]
        )

    def status() -> dict:
        out = subprocess.check_output(
            ["calkit", "dvc", "status", "--json", stage], text=True
        )
        return json.loads(out)

    subprocess.check_call(["git", "init", "-q", "-b", "main", "."])
    subprocess.check_call(["calkit", "dvc", "init", "-q"])
    os.makedirs("paper/figs")
    with open("paper/main.tex", "w") as f:
        f.write("\\includegraphics{figs/plot}\n")
    with open("paper/figs/plot.png", "w") as f:
        f.write("old\n")
    subprocess.check_call(["calkit", "dvc", "add", "-q", "paper/figs"])
    commit("first")
    subprocess.check_call(["git", "tag", "v1"])
    ck_info = {
        "environments": {"tex": {"kind": "docker", "image": "texlive"}},
        "pipeline": {
            "stages": {
                "paper": {
                    "kind": "latex",
                    "environment": "tex",
                    "target_path": "paper/main.tex",
                    "inputs": ["paper/figs"],
                    "diffs": ["v1"],
                }
            }
        },
    }
    stage = "paper-diff-v1"
    calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    # Stands in for building the diff, recording what it read
    os.makedirs(".calkit/env-locks/tex")
    with open(".calkit/env-locks/tex/arm64.json", "w") as f:
        f.write("{}\n")
    out = ".calkit/latex-diffs/v1/paper/main.pdf"
    os.makedirs(os.path.dirname(out))
    with open(out, "w") as f:
        f.write("diff\n")
    subprocess.check_call(["calkit", "dvc", "commit", "-qf", stage])
    assert status() == {}
    # Committing what was checked changes nothing the diff reads, so it
    # stays current rather than needing a second commit
    commit("second")
    calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    assert status() == {}
    # A change to a DVC-tracked figure in the working tree makes it stale
    # before anything is committed, since the figures are dependencies
    with open("paper/figs/plot.png", "w") as f:
        f.write("new\n")
    subprocess.check_call(["calkit", "dvc", "add", "-q", "paper/figs"])
    calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    assert stage in status()
    subprocess.check_call(["calkit", "dvc", "commit", "-qf", stage])
    assert status() == {}
    # So does an edit to the document itself
    with open("paper/main.tex", "a") as f:
        f.write("More text\n")
    assert stage in status()


def test_to_dvc_unfilters_notebook_outputs(tmp_dir):
    # Notebook output storage is declared in the pipeline, so a filter
    # installed in the clone (nbstripout) must not overrule it by stripping
    # the outputs back out on the way into Git---that commits bytes that
    # disagree with what DVC hashed, with nothing showing as modified locally.
    repo = git.Repo.init()
    # Spelled with no quotes, spaces, or backslashes in any token: Git runs
    # filter commands through a shell---its bundled sh on Windows---which eats
    # the backslashes in a Windows interpreter path, leaving a command that
    # never runs. Marked required so that failure is a loud error instead of a
    # silent pass-through that looks like the content was never filtered.
    repo.git.config("filter.stripper.clean", "sed -e s/.*/stripped/")
    repo.git.config("filter.stripper.required", "true")
    attributes = Path(repo.git_dir) / "info" / "attributes"
    attributes.parent.mkdir(parents=True, exist_ok=True)
    attributes.write_text("*.ipynb filter=stripper\n")
    nb_path = "notebooks/my-notebook.ipynb"
    os.makedirs("notebooks")
    with open(nb_path, "w") as f:
        f.write("{}")
    ck_info = {
        "environments": {
            "py": {"kind": "uv-venv", "path": "requirements.txt"},
        },
        "pipeline": {
            "stages": {
                "notebook-1": {
                    "kind": "jupyter-notebook",
                    "environment": "py",
                    "notebook_path": nb_path,
                    "html_storage": "git",
                    "executed_ipynb_storage": "git",
                },
            }
        },
    }
    calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    executed_path = calkit.notebooks.get_executed_notebook_path(
        notebook_path=nb_path, to="notebook", as_posix=True
    )
    assert calkit.git.get_filter_driver(repo, executed_path) is None
    # Scoped to what the pipeline declares: the source notebook a user cleans
    # on purpose keeps its filter.
    assert calkit.git.get_filter_driver(repo, nb_path) == "stripper"


def test_to_dvc_markdown_stage(tmp_dir):
    # A markdown stage expands into one DVC stage per named block.
    import calkit
    from calkit.pipeline import to_dvc

    with open("README.md", "w") as f:
        f.write(
            "Prose about the example.\n\n"
            "```python calkit stage name=example environment=main "
            "outputs=[figures/area.png]\n"
            "import matplotlib\n"
            "```\n\n"
            "More prose, and an unannotated block that stays inert:\n\n"
            "```sh\n"
            "uv sync\n"
            "```\n\n"
            "```python calkit stage name=example\n"
            "print('done')\n"
            "```\n"
        )
    ck_info = {
        "environments": {
            "main": {"kind": "uv-venv", "path": "requirements.txt"}
        },
        "pipeline": {
            "stages": {
                "README.md": {"kind": "markdown", "target_path": "README.md"}
            }
        },
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    with open("requirements.txt", "w") as f:
        f.write("matplotlib\n")
    dvc_stages = to_dvc(ck_info=ck_info)
    assert list(dvc_stages) == ["README.md/example"]
    stage = dvc_stages["README.md/example"]
    script_path = ".calkit/markdown/README.md/example.py"
    assert script_path in stage["cmd"]
    assert script_path in stage["deps"]
    # The stage depends on its extracted script, not on the Markdown file,
    # so editing prose doesn't invalidate it
    assert "README.md" not in stage["deps"]
    assert stage["outs"] == ["figures/area.png"]
    # Blocks sharing a name concatenate in document order
    with open(script_path) as f:
        assert f.read() == "import matplotlib\n\nprint('done')\n"


def test_to_dvc_markdown_stage_errors(tmp_dir):
    import calkit
    from calkit.pipeline import to_dvc

    ck_info = {
        "environments": {},
        "pipeline": {
            "stages": {
                "README.md": {"kind": "markdown", "target_path": "README.md"}
            }
        },
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    with pytest.raises(ValueError, match="does not exist"):
        to_dvc(ck_info=ck_info)
    with open("README.md", "w") as f:
        f.write("Just prose.\n\n```python\nprint(1)\n```\n")
    with pytest.raises(ValueError, match="declares no stages"):
        to_dvc(ck_info=ck_info)


def test_to_dvc_markdown_scripts_are_gitignored(tmp_dir):
    # Extracted scripts are derived, so they're kept out of Git.
    #
    # Like cleaned notebooks, they're rewritten on every compile rather than
    # committed, so a stale copy can never be what runs.
    import git

    import calkit
    from calkit.pipeline import to_dvc

    repo = git.Repo.init()
    with open("README.md", "w") as f:
        f.write(
            "```python calkit stage name=example environment=main\n"
            "print('hi')\n"
            "```\n"
        )
    ck_info = {
        "environments": {
            "main": {"kind": "uv-venv", "path": "requirements.txt"}
        },
        "pipeline": {
            "stages": {
                "README.md": {"kind": "markdown", "target_path": "README.md"}
            }
        },
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    with open("requirements.txt", "w") as f:
        f.write("matplotlib\n")
    to_dvc(ck_info=ck_info, write=True)
    with open(".gitignore") as f:
        assert "/.calkit/markdown/" in f.read()
    assert repo.ignored(".calkit/markdown/README.md/example.py")


def test_to_dvc_iterated_outputs_gitignored(tmp_dir):
    import git

    import calkit
    from calkit.pipeline import to_dvc

    repo = git.Repo.init()
    ck_info = {
        "parameters": {"names": ["a", "b"]},
        "environments": {
            "main": {"kind": "uv-venv", "path": "requirements.txt"}
        },
        "pipeline": {
            "stages": {
                "figs": {
                    "kind": "jupyter-notebook",
                    "environment": "main",
                    "notebook_path": "figs/{name}.ipynb",
                    "iterate_over": [
                        {
                            "arg_name": "name",
                            "values": [{"parameter": "names"}],
                        }
                    ],
                    "executed_ipynb_storage": "git",
                    "html_storage": None,
                    "outputs": [
                        {"path": "results/{name}.json", "storage": None}
                    ],
                }
            }
        },
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    with open("requirements.txt", "w") as f:
        f.write("ipykernel\n")
    to_dvc(ck_info=ck_info, write=True)
    with open(".gitignore") as f:
        assert "{name}" not in f.read()
    for name in ["a", "b"]:
        assert repo.ignored(f"results/{name}.json")
        assert repo.ignored(f".calkit/notebooks/cleaned/figs/{name}.ipynb")
        assert not repo.ignored(
            f".calkit/notebooks/executed/figs/{name}.ipynb"
        )


def test_translate_run_targets_markdown(tmp_dir):
    # Naming a Markdown file runs every stage it declares.
    from calkit.pipeline import translate_run_targets

    with open("README.md", "w") as f:
        f.write(
            "```python calkit stage name=one environment=main\n"
            "pass\n```\n\n"
            "```python calkit stage name=two environment=main\n"
            "pass\n```\n"
        )
    ck_info = {
        "pipeline": {
            "stages": {
                "README.md": {"kind": "markdown", "target_path": "README.md"}
            }
        }
    }
    targets, isolated = translate_run_targets(["README.md"], ck_info=ck_info)
    assert targets == ["README.md/one", "README.md/two"]
    assert isolated == []
    # Naming one of the declared stages passes straight through
    targets, _ = translate_run_targets(["README.md/two"], ck_info=ck_info)
    assert targets == ["README.md/two"]
    # So does anything unrelated
    targets, _ = translate_run_targets(["other-stage"], ck_info=ck_info)
    assert targets == ["other-stage"]


def test_translate_run_targets_markdown_keyed_by_name(tmp_dir):
    # A markdown stage is addressed by its name like any other kind; the
    # file's path is not an alias for it
    from calkit.pipeline import translate_run_targets

    with open("guide.md", "w") as f:
        f.write(
            "```python calkit stage name=one environment=main\npass\n```\n"
        )
    ck_info = {
        "pipeline": {
            "stages": {"docs": {"kind": "markdown", "target_path": "guide.md"}}
        }
    }
    targets, _ = translate_run_targets(["docs"], ck_info=ck_info)
    assert targets == ["docs/one"]
    targets, _ = translate_run_targets(["guide.md"], ck_info=ck_info)
    assert targets == ["guide.md"]


def test_sync_markdown_writes_environments(tmp_dir):
    # Markdown environments must reach calkit.yaml to be usable.
    #
    # A stage's command runs `calkit xenv` as a subprocess, which reads
    # environments back off disk.
    import calkit
    from calkit.pipeline import sync_markdown

    with open("README.md", "w") as f:
        f.write(
            "<!-- calkit environment name=main python=3.12 -->\n"
            "- numpy\n\n"
            "```python calkit stage name=demo\npass\n```\n"
        )
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "pipeline": {
                    "stages": {
                        "README.md": {
                            "kind": "markdown",
                            "target_path": "README.md",
                        }
                    }
                }
            },
            f,
        )
    sync_markdown()
    written = calkit.load_calkit_info()
    assert written["environments"]["main"] == {
        "kind": "uv",
        "path": ".calkit/envs/main/pyproject.toml",
        # Recorded as data rather than a YAML comment, which a user could
        # delete without it ever being restored
        "description": (
            "Generated from README.md. Changes made here will be overwritten."
        ),
    }
    # uv.lock records only a requires-python floor, so the interpreter
    # would otherwise float; .python-version is what actually pins it
    with open(".calkit/envs/main/.python-version") as f:
        assert f.read() == "3.12\n"
    # The markdown stage itself stays; only the environment is written back
    assert list(written["pipeline"]["stages"]) == ["README.md"]
    # Running again changes nothing
    with open("calkit.yaml") as f:
        before = f.read()
    sync_markdown()
    with open("calkit.yaml") as f:
        assert f.read() == before


def test_to_dvc_markdown_ignores_only_the_installed_env(tmp_dir):
    # Specs and locks are committed; the installed environment is not.
    #
    # Recording environments in Git is how a Calkit project is reproducible,
    # so the spec, the lock and the interpreter pin all stay tracked. What
    # can't be committed is the virtualenv itself: it is large and holds
    # absolute paths from the machine that built it.
    import git

    import calkit
    from calkit.pipeline import to_dvc

    repo = git.Repo.init()
    with open("README.md", "w") as f:
        f.write(
            "<!-- calkit environment name=main python=3.13 -->\n- numpy\n\n"
            "```python calkit stage name=demo\npass\n```\n"
        )
    ck_info = {
        "pipeline": {
            "stages": {
                "README.md": {"kind": "markdown", "target_path": "README.md"}
            }
        }
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    to_dvc(ck_info=ck_info, write=True)
    assert repo.ignored(".calkit/envs/main/.venv/pyvenv.cfg")
    for tracked in [
        ".calkit/envs/main/pyproject.toml",
        ".calkit/envs/main/uv.lock",
        ".calkit/envs/main/.python-version",
    ]:
        assert not repo.ignored(tracked), tracked
    # Scripts extracted from the Markdown are regenerated on every compile,
    # so they stay out of Git the way cleaned notebooks do
    assert repo.ignored(".calkit/markdown/README.md/demo.py")


def test_to_dvc_uv_python_version_is_a_stage_input(tmp_dir):
    # A uv environment's interpreter pin has to invalidate its stages.
    #
    # `uv.lock` records only a `requires-python` floor, so without this
    # a changed pin would leave every stage in that environment looking up
    # to date.
    import calkit
    from calkit.pipeline import to_dvc

    os.makedirs(".calkit/envs/main")
    with open(".calkit/envs/main/pyproject.toml", "w") as f:
        f.write('[project]\nname = "main"\nrequires-python = ">=3.13"\n')
    with open(".calkit/envs/main/.python-version", "w") as f:
        f.write("3.13\n")
    with open("script.py", "w") as f:
        f.write("pass\n")
    ck_info = {
        "environments": {
            "main": {"kind": "uv", "path": ".calkit/envs/main/pyproject.toml"}
        },
        "pipeline": {
            "stages": {
                "s": {
                    "kind": "python-script",
                    "script_path": "script.py",
                    "environment": "main",
                }
            }
        },
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    deps = to_dvc(ck_info=ck_info)["s"]["deps"]
    assert ".calkit/envs/main/.python-version" in deps
    assert ".calkit/envs/main/uv.lock" in deps
    # An environment with no pin contributes nothing extra, rather than a
    # dependency on a file that isn't there
    os.remove(".calkit/envs/main/.python-version")
    deps = to_dvc(ck_info=ck_info)["s"]["deps"]
    assert ".calkit/envs/main/.python-version" not in deps


def test_to_dvc_package_source_ignores_bytecode(tmp_dir):
    # Running a stage writes bytecode into the package's source, which is
    # an input of every stage in the environment, so it has to be left out
    # of the hash or the stages look stale right after they run
    subprocess.check_call(["calkit", "init"])
    with open("pyproject.toml", "w") as f:
        f.write(
            '[project]\nname = "my-pkg"\nversion = "0"\n'
            'requires-python = ">=3.10"\ndependencies = []\n'
        )
    os.makedirs("src/my_pkg/sub/__pycache__")
    os.makedirs("src/my_pkg/__pycache__")
    for path in [
        "src/my_pkg/__init__.py",
        "src/my_pkg/sub/__init__.py",
        "src/my_pkg/__pycache__/__init__.cpython-312.pyc",
        "src/my_pkg/sub/__pycache__/__init__.cpython-312.pyc",
    ]:
        open(path, "w").close()
    ck_info = {
        "environments": {"main": {"kind": "uv", "path": "pyproject.toml"}},
        "pipeline": {
            "stages": {
                "s": {
                    "kind": "shell-command",
                    "command": "echo",
                    "environment": "main",
                    "outputs": ["out.txt"],
                }
            }
        },
    }
    stages = calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    assert "src/my_pkg" in stages["s"]["deps"]
    with open(".dvcignore") as f:
        dvcignore = f.read()
    assert (
        "# >>> calkit environment source ignores (managed by calkit) >>>\n"
        "/src/my_pkg/**/__pycache__/\n"
    ) in dvcignore
    dvc_repo = calkit.dvc.get_dvc_repo()
    for path, ignored in [
        ("src/my_pkg/__pycache__/__init__.cpython-312.pyc", True),
        ("src/my_pkg/sub/__pycache__/__init__.cpython-312.pyc", True),
        ("src/my_pkg/__init__.py", False),
    ]:
        full_path = os.path.abspath(path)
        assert dvc_repo.dvcignore.is_ignored_file(full_path) == ignored, path
    # Gone again once no environment installs the package
    ck_info["environments"]["main"]["path"] = ".calkit/envs/main/x.toml"
    os.makedirs(".calkit/envs/main")
    with open(".calkit/envs/main/x.toml", "w") as f:
        f.write('[project]\nname = "x"\nrequires-python = ">=3.10"\n')
    calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    with open(".dvcignore") as f:
        assert "__pycache__" not in f.read()


def test_sync_markdown_prunes_renamed_environments(tmp_dir):
    import calkit
    from calkit.pipeline import sync_markdown

    def _write_readme(env_name):
        with open("README.md", "w") as f:
            f.write(
                f"<!-- calkit environment name={env_name} -->\n- numpy\n\n"
                f"```python calkit stage name=demo environment={env_name}\n"
                "pass\n```\n"
            )

    _write_readme("main")
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "environments": {
                    "mine": {"kind": "uv-venv", "path": "requirements.txt"}
                },
                "pipeline": {
                    "stages": {
                        "README.md": {
                            "kind": "markdown",
                            "target_path": "README.md",
                        }
                    }
                },
            },
            f,
        )
    sync_markdown()
    assert set(calkit.load_calkit_info()["environments"]) == {"mine", "main"}
    # Renaming the environment in the Markdown must not leave the old
    # entry behind, while an environment the user wrote is never touched
    _write_readme("main2")
    sync_markdown()
    assert set(calkit.load_calkit_info()["environments"]) == {"mine", "main2"}


def test_check_all_in_pipeline_markdown_targets(tmp_dir, monkeypatch):
    import calkit
    import calkit.environments

    os.makedirs("docs")
    with open("docs/guide.md", "w") as f:
        f.write(
            "```python calkit stage name=example environment=nested\n"
            "pass\n```\n"
        )
    with open("README.md", "w") as f:
        f.write("```python calkit stage name=a environment=top\npass\n```\n")
    ck_info = {
        "environments": {
            "nested": {"kind": "uv-venv", "path": "nested.txt"},
            "top": {"kind": "uv-venv", "path": "top.txt"},
        },
        "pipeline": {
            "stages": {
                "docs/guide.md": {
                    "kind": "markdown",
                    "target_path": "docs/guide.md",
                },
                "README.md": {"kind": "markdown", "target_path": "README.md"},
            }
        },
    }
    import calkit.cli.check

    checked = []
    monkeypatch.setattr(
        calkit.cli.check,
        "check_environment",
        lambda name, verbose=False: checked.append(name),
    )
    # A Markdown stage whose own name contains the separator still
    # matches its stages as a whole
    calkit.environments.check_all_in_pipeline(
        ck_info=ck_info, targets=["docs/guide.md"], force=True
    )
    assert checked == ["nested"]
    checked.clear()
    calkit.environments.check_all_in_pipeline(
        ck_info=ck_info, targets=["README.md/a"], force=True
    )
    assert checked == ["top"]


def test_env_defaults_mode_choice_matches_the_model():
    # The models keep a Literal, since that is what puts the values inline
    # in the published JSON schema, and the CLI needs an Enum to render
    # them as choices. Held together here so there is no third place to
    # update when a mode is added.
    from typing import get_args

    from calkit.cli.core import EnvDefaultsModeChoice
    from calkit.models.pipeline import EnvDefaultsMode

    assert {m.value for m in EnvDefaultsModeChoice} == set(
        get_args(EnvDefaultsMode)
    )


def test_system_env_default_setup_reaches_the_stage(tmp_dir):
    # End to end: the environment's setup commands are merged in when the
    # pipeline compiles, so running the compiled command is what applies
    # them. Nothing reads 'default_setup' at run time any more, so this is
    # the path that has to work.
    import json
    import subprocess

    import calkit

    subprocess.run(["calkit", "init"], check=True, capture_output=True)
    with open("setup_env.sh", "w") as f:
        f.write("export CK_E2E=from-env\n")
    ck_info = {
        "environments": {
            "sys": {
                "kind": "system",
                "default_setup": ["source setup_env.sh"],
                "inputs": ["setup_env.sh"],
            }
        },
        "pipeline": {
            "stages": {
                "show": {
                    "kind": "shell-command",
                    "command": (
                        'python -c "import os; '
                        "open('out.txt','w').write(os.environ['CK_E2E'])\""
                    ),
                    "environment": "sys",
                    "outputs": ["out.txt"],
                }
            }
        },
    }
    calkit.save_calkit_info(ck_info)
    stages = calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    cmd = stages["show"]["cmd"]
    # The command names the resolved setup rather than carrying it, so
    # nothing in it needs shell quoting
    assert "--setup-file .calkit/stage-setup/show.json" in cmd
    with open(".calkit/stage-setup/show.json") as f:
        assert json.load(f) == ["source setup_env.sh"]
    # And running that command delivers it to the stage
    subprocess.run(cmd, shell=True, check=True)
    with open("out.txt") as f:
        assert f.read() == "from-env"
    # The env declares the file its setup reads, so the stage depends on
    # it -- and on the resolved setup itself
    assert "setup_env.sh" in stages["show"]["deps"]
    assert ".calkit/stage-setup/show.json" in stages["show"]["deps"]
    # Derived from calkit.yaml and rewritten by every compile, so it is
    # ignored rather than committed -- the same treatment as a cleaned
    # notebook. DVC still hashes it as a dep.
    with open(".gitignore") as f:
        assert "/.calkit/stage-setup/" in f.read()


def test_system_env_inputs_are_stage_deps(tmp_dir):
    # An environment's declared inputs become DVC deps of every stage using
    # it, so DVC hashes them itself and the env's lock file doesn't have to
    # carry copies. This has to hold even when the env has no lock file at
    # all, which is the case for one that only has setup commands -- those
    # go into the stage's command, so nothing else needs locking.
    import calkit

    with open("setup.sh", "w") as f:
        f.write("export X=1\n")
    envs = {
        "sys": {
            "kind": "system",
            "default_setup": ["source setup.sh"],
            "inputs": ["setup.sh"],
        },
        "sysl": {
            "kind": "system",
            "lock": ["os"],
            "inputs": ["setup.sh"],
        },
        "py": {"kind": "uv", "path": "pyproject.toml"},
    }
    with open("pyproject.toml", "w") as f:
        f.write(
            '[project]\nname = "p"\nversion = "0"\n'
            'requires-python = ">=3.10"\ndependencies = []\n'
        )
    stages = calkit.pipeline.to_dvc(
        ck_info={
            "environments": envs,
            "pipeline": {
                "stages": {
                    "plain": {
                        "kind": "shell-command",
                        "command": "echo a",
                        "environment": "sys",
                        "outputs": ["a.txt"],
                    },
                    "locked": {
                        "kind": "shell-command",
                        "command": "echo b",
                        "environment": "sysl",
                        "outputs": ["b.txt"],
                    },
                    "composite": {
                        "kind": "shell-command",
                        "command": "echo c",
                        "environment": "sys:py",
                        "outputs": ["c.txt"],
                    },
                }
            },
        },
        write=False,
    )
    # No lock file for an env that only has setup commands, but the file
    # its setup reads is still tracked
    assert "setup.sh" in stages["plain"]["deps"]
    assert not any("env-locks" in dep for dep in stages["plain"]["deps"])
    # Alongside the lock file when the env locks machine properties too
    assert "setup.sh" in stages["locked"]["deps"]
    assert ".calkit/env-locks/sysl/info.json" in stages["locked"]["deps"]
    # The outer half of a composite env contributes its inputs as well
    assert "setup.sh" in stages["composite"]["deps"]
    assert "uv.lock" in stages["composite"]["deps"]


def test_compiled_pipeline_is_platform_stable(tmp_dir):
    # dvc.yaml is committed and shared, so compiling on Windows and on
    # Unix has to produce the same thing. Two ways that can go wrong:
    # a path built with os.sep, and a generated dep written in text mode,
    # which turns LF into CRLF on Windows and changes its hash.
    import json
    import subprocess

    import calkit

    subprocess.run(["git", "init", "-q", "."], check=True)
    ck_info = {
        "environments": {
            "sys": {
                "kind": "system",
                # A locked property, so the env writes a lock file --- the
                # one thing under .calkit that is both committed and
                # hashed, and so the reason the rule is written at all
                "lock": ["os"],
                "default_setup": ["source scripts/env.sh"],
                "inputs": ["scripts/env.sh"],
            }
        },
        "pipeline": {
            "stages": {
                "build": {
                    "kind": "shell-command",
                    "command": "make",
                    "environment": "sys",
                    "outputs": ["out.txt"],
                }
            }
        },
    }
    stages = calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    # Nothing in the command or deps is spelled with a backslash
    assert "\\" not in stages["build"]["cmd"]
    for dep in stages["build"]["deps"]:
        assert "\\" not in dep, dep
    assert ".calkit/stage-setup/build.json" in stages["build"]["deps"]
    # The generated dep is byte-identical everywhere: LF only, so DVC's
    # hash of it doesn't depend on which machine compiled the pipeline
    with open(".calkit/stage-setup/build.json", "rb") as f:
        raw = f.read()
    assert b"\r" not in raw
    assert raw.endswith(b"\n")
    assert json.loads(raw) == ["source scripts/env.sh"]
    # Writing LF isn't enough for the generated files that are committed
    # and hashed by DVC: Git rewrites text files to CRLF on checkout when
    # core.autocrlf is on, which is the Git for Windows default. A
    # .gitattributes rule outranks that setting, so it holds whatever the
    # user configured.
    with open(".gitattributes") as f:
        assert "/.calkit/** text eol=lf" in f.read()
    # Extension-agnostic, because locks are .json, .yml and .txt depending
    # on the environment kind, and managed envs keep a uv.lock and a
    # .python-version under .calkit too
    os.makedirs(os.path.join(".calkit", "envs", "v"), exist_ok=True)
    for name in ["env-locks/sys/info.json", "envs/v/uv.lock"]:
        path = os.path.join(".calkit", *name.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        open(path, "a").close()
    attrs = subprocess.run(
        [
            "git",
            "check-attr",
            "eol",
            "--",
            ".calkit/env-locks/sys/info.json",
            ".calkit/envs/v/uv.lock",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert attrs.count("eol: lf") == 2, attrs
    # Recompiling replaces the managed block rather than stacking copies
    calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    with open(".gitattributes") as f:
        gitattributes = f.read()
    assert gitattributes.count("/.calkit/** text eol=lf") == 1
    # dvc.yaml is written with the line ending Git checks it out with, so
    # the compiled pipeline doesn't show as modified, e.g., an LF rule on
    # Windows, where Git for Windows defaults to core.autocrlf=true
    subprocess.run(["git", "config", "core.autocrlf", "true"], check=True)
    for eol in ["lf", "crlf"]:
        with open(".gitattributes", "w") as f:
            f.write(f"dvc.yaml text eol={eol}\n" + gitattributes)
        os.remove("dvc.yaml")
        calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
        with open("dvc.yaml", "rb") as f:
            raw = f.read()
        n_crlf = raw.count(b"\n") if eol == "crlf" else 0
        assert raw.count(b"\r\n") == n_crlf, eol


def test_get_stage_for_output_reads_map_paths_destinations():
    from typing import Any

    from calkit.pipeline import get_map_paths_source, get_stage_for_output

    ck_info: dict[str, Any] = {
        "pipeline": {
            "stages": {
                "copy": {
                    "kind": "map-paths",
                    "paths": [
                        {
                            "kind": "file-to-file",
                            "src": "figures/a.png",
                            "dest": "paper/figures/a.png",
                        },
                        {
                            "kind": "file-to-dir",
                            "src": "figures/b.png",
                            "dest": "paper/figures",
                        },
                        {
                            "kind": "dir-to-dir-merge",
                            "src": "shared",
                            "dest": "paper/shared",
                        },
                    ],
                },
                "plot": {
                    "kind": "python-script",
                    "script_path": "plot.py",
                    "environment": "py",
                    "outputs": ["figures/a.png"],
                },
            }
        }
    }
    assert get_stage_for_output("paper/figures/a.png", ck_info) == "copy"
    # file-to-dir writes dest/<name>, not dest
    assert get_stage_for_output("paper/figures/b.png", ck_info) == "copy"
    # A directory mapping produces everything it writes into
    assert get_stage_for_output("paper/shared/x/y.tex", ck_info) == "copy"
    assert get_stage_for_output("paper/shared", ck_info) == "copy"
    # The original is still the plotting stage's
    assert get_stage_for_output("figures/a.png", ck_info) == "plot"
    assert get_stage_for_output("paper/figures/nope.png", ck_info) is None
    # A copy leads back to its original, which is how a paper's figure is
    # traced to the stage that plotted it
    stages = ck_info["pipeline"]["stages"]
    for copy, original in [
        ("paper/figures/a.png", "figures/a.png"),
        ("paper/figures/b.png", "figures/b.png"),
        ("paper/shared/x/y.tex", "shared/x/y.tex"),
        ("paper/figures/nope.png", None),
    ]:
        assert get_map_paths_source(stages["copy"], copy) == original
    assert get_map_paths_source(stages["plot"], "figures/a.png") is None
    # Paths in a stage are relative to its wdir
    stages["copy"]["wdir"] = "sub"
    stages["plot"]["wdir"] = "analysis"
    assert get_stage_for_output("sub/paper/figures/a.png", ck_info) == "copy"
    assert (
        get_map_paths_source(stages["copy"], "sub/paper/figures/a.png")
        == "sub/figures/a.png"
    )
    assert get_stage_for_output("paper/figures/a.png", ck_info) is None
    assert get_stage_for_output("analysis/figures/a.png", ck_info) == "plot"
    # A merge into the project root doesn't claim every path
    stages["copy"]["wdir"] = None
    stages["copy"]["paths"][2]["dest"] = "."
    assert get_stage_for_output("data/raw.csv", ck_info) is None
    # A stage produces what's inside a directory it declares as an output,
    # relative to its wdir, with the path itself, then the innermost
    # directory, winning
    stages["trace"] = {
        "kind": "python-script",
        "script_path": "trace.py",
        "environment": "py",
        "wdir": "results",
        "outputs": ["trace", {"path": "trace/run-1/summary.md"}],
    }
    stages["runs"] = {
        "kind": "python-script",
        "script_path": "runs.py",
        "environment": "py",
        "outputs": [{"path": "results/trace/run-1"}],
    }
    stages["everything"] = {
        "kind": "python-script",
        "script_path": "all.py",
        "environment": "py",
        "outputs": ["."],
    }
    # An iterated stage produces what its output templates match, after a
    # stage declaring the path itself
    stages["fit"] = {
        "kind": "python-script",
        "script_path": "fit.py",
        "environment": "py",
        "wdir": "results",
        "outputs": [{"path": "trace/model-{adj}.json"}, "fit-${case}.csv"],
        "iterate_over": [{"arg_name": "adj", "values": ["a", "b"]}],
    }
    stages["fit-b"] = {
        "kind": "python-script",
        "script_path": "fit.py",
        "environment": "py",
        "outputs": ["results/trace/model-b.json"],
    }
    for path, stage in [
        ("results/trace/model-a.json", "fit"),
        ("results/trace/model-b.json", "fit-b"),
        ("results/fit-1.csv", "fit"),
        ("results/model-a.json", None),
        ("results/trace/model-.json", "trace"),
        ("results/trace", "trace"),
        ("results/trace/run-2/RESULTS.md", "trace"),
        ("results/trace/run-1/RESULTS.md", "runs"),
        ("results/trace/run-1/summary.md", "trace"),
        ("results/tracer.md", None),
        ("trace/run-2/RESULTS.md", None),
        ("analysis/figures/a.png", "plot"),
        # The project root doesn't claim every path
        ("data/raw.csv", None),
    ]:
        assert get_stage_for_output(path, ck_info) == stage, path
    # A pipeline can be null
    assert get_stage_for_output("figures/a.png", {"pipeline": None}) is None


def test_table_iteration_names(tmp_dir):
    subprocess.check_call(["git", "init", "-q"])
    subprocess.check_call(["dvc", "init", "-q"])

    def stage(values):
        return {
            "kind": "shell-command",
            "environment": "_system",
            "command": "echo {scenario}{sfx}-{seed} > s{scenario}-{seed}.txt",
            "iterate_over": [
                {"arg_name": ["scenario", "sfx"], "values": values},
                {"arg_name": "seed", "values": [1, 2]},
            ],
            "outputs": ["s{scenario}-{seed}.txt"],
        }

    ck_info = {
        "pipeline": {
            "stages": {
                "ev": stage([[1, ""], [3, "_mm"]]),
                "plain": {
                    "kind": "shell-command",
                    "environment": "_system",
                    "command": "echo {n} > n{n}.txt",
                    "iterate_over": [{"arg_name": "n", "values": [1, 2]}],
                    "outputs": ["n{n}.txt"],
                },
                "collect": {
                    "kind": "shell-command",
                    "environment": "_system",
                    "command": "cat s*.txt > all.txt",
                    "inputs": [{"from_stage_outputs": "ev"}],
                    "outputs": ["all.txt"],
                },
                "collect-one": {
                    "kind": "shell-command",
                    "environment": "_system",
                    "command": "cat s3-2.txt > one.txt",
                    "inputs": [{"from_stage_outputs": "ev@3-_mm-2"}],
                    "outputs": ["one.txt"],
                },
            }
        }
    }
    # An existing project ran its table items under their positions
    with open("dvc.lock", "w") as f:
        calkit.ryaml.dump(
            {
                "schema": "2.0",
                "stages": {
                    "ev@_arg00-1": {"cmd": "a"},
                    "ev@_arg01-2": {"cmd": "b"},
                    "plain@1": {"cmd": "c"},
                },
            },
            f,
        )
    stages = calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    # Callers still get the matrix form
    assert "matrix" in stages["ev"]
    with open("dvc.yaml") as f:
        written = calkit.ryaml.load(f)["stages"]
    # Written, a table row is named by its values, blanks left out
    assert list(written["ev"]["foreach"]) == [
        "1-1",
        "1-2",
        "3-_mm-1",
        "3-_mm-2",
    ]
    assert written["ev"]["foreach"]["3-_mm-2"] == {
        "scenario": 3,
        "sfx": "_mm",
        "seed": 2,
    }
    assert written["ev"]["do"]["outs"] == [
        "s${item.scenario}-${item.seed}.txt"
    ]
    # A stage without a table keeps DVC's own naming
    assert "matrix" in written["plain"]
    # What depends on the items still sees each one
    assert written["collect"]["deps"] == [
        "s1-1.txt",
        "s1-2.txt",
        "s3-1.txt",
        "s3-2.txt",
    ]
    # One can be taken by the name its values give it
    assert written["collect-one"]["deps"] == ["s3-2.txt"]
    # Lock entries follow, so what ran under the old names is still current
    with open("dvc.lock") as f:
        lock = calkit.ryaml.load(f)["stages"]
    assert list(lock) == ["ev@1-1", "ev@3-_mm-2", "plain@1"]
    assert lock["ev@3-_mm-2"] == {"cmd": "b"}
    names = subprocess.check_output(["dvc", "stage", "list", "--name-only"])
    assert "ev@3-_mm-2" in names.decode()
    # Items left out are listed, as the rest are named crossed, and a date
    # range's windows fill two args
    windows = {
        "kind": "shell-command",
        "environment": "_system",
        "command": "echo {site} {start} {end} > w{site}{start}.txt",
        "iterate_over": [
            {"arg_name": "site", "values": ["A", "B"]},
            {
                "arg_name": ["start", "end"],
                "values": [
                    {
                        "kind": "date-range",
                        "start": "2025-01-01",
                        "stop": "2025-02-01",
                        "step": "half-month",
                    }
                ],
                "exclude": [{"site": "B", "start": "2025-01-15"}],
            },
        ],
        "outputs": ["w{site}{start}.txt"],
    }
    ck_info["pipeline"]["stages"]["windows"] = windows
    stages = calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    assert len(stages["windows"]["matrix"]["_arg0"]) == 3
    with open("dvc.yaml") as f:
        written = calkit.ryaml.load(f)["stages"]["windows"]
    assert list(written["foreach"]) == [
        "A-2025-01-01-2025-01-15",
        "A-2025-01-15-2025-02-01",
        "B-2025-01-01-2025-01-15",
    ]
    assert written["do"]["outs"] == ["w${item.site}${item.start}.txt"]
    assert list(calkit.pipeline.get_iteration_items(windows)) == list(
        written["foreach"]
    )
    names = subprocess.check_output(["dvc", "stage", "list", "--name-only"])
    assert "windows@B-2025-01-01-2025-01-15" in names.decode()
    # Rows are named by their first values, which is what {site} is, and
    # can give each item's date range its own bounds
    ck_info["parameters"] = {
        "sites": [
            {"name": "A", "stop": "2025-02-01"},
            {"name": "B", "stop": "2025-01-15"},
        ]
    }
    windows["command"] = "echo {site.stop} > w{site}{start}.txt"
    windows["iterate_over"][0]["values"] = [{"parameter": "sites"}]
    windows["iterate_over"][1]["values"][0]["stop"] = "{site.stop}"
    windows["iterate_over"][1]["exclude"] = [
        {"site": "A", "start": "2025-01-15"}
    ]
    ck_info["pipeline"]["stages"]["collect-windows"] = {
        "kind": "shell-command",
        "environment": "_system",
        "command": "cat w*.txt > w.txt",
        "inputs": [{"from_stage_outputs": "windows"}],
        "outputs": ["w.txt"],
    }
    calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    with open("dvc.yaml") as f:
        written = calkit.ryaml.load(f)["stages"]
    assert written["windows"]["foreach"] == {
        "A-2025-01-01-2025-01-15": {
            "site": {"name": "A", "stop": "2025-02-01"},
            "start": "2025-01-01",
            "end": "2025-01-15",
        },
        "B-2025-01-01-2025-01-15": {
            "site": {"name": "B", "stop": "2025-01-15"},
            "start": "2025-01-01",
            "end": "2025-01-15",
        },
    }
    assert written["windows"]["do"]["outs"] == [
        "w${item.site.name}${item.start}.txt"
    ]
    assert "echo ${item.site.stop} >" in written["windows"]["do"]["cmd"]
    assert written["collect-windows"]["deps"] == [
        "wA2025-01-01.txt",
        "wB2025-01-01.txt",
    ]
    assert list(
        calkit.pipeline.get_iteration_items(windows, ck_info["parameters"])
    ) == list(written["windows"]["foreach"])
    # A row's keys can be any names
    _, refs = get_iteration_matrix(
        [
            StageIteration(
                arg_name="site",
                values=[{"name": "A", "_path": "p", "_keys": "k"}],
                exclude=[{"site": "B"}],
            )
        ]
    )
    assert "{site} {site._path} {site._keys}".format(**refs) == (
        "${item._arg0.site.name} ${item._arg0.site._path} "
        "${item._arg0.site._keys}"
    )
    # A key a row doesn't have is an error
    windows["command"] = "echo {site.lat}"
    with pytest.raises(ValueError, match="has no 'lat'"):
        calkit.pipeline.to_dvc(ck_info=ck_info, write=False)
    del ck_info["pipeline"]["stages"]["collect-windows"]
    del ck_info["pipeline"]["stages"]["windows"]
    # Rows that would share a name keep DVC's positional names
    del ck_info["pipeline"]["stages"]["collect-one"]
    ck_info["pipeline"]["stages"]["ev"] = stage([["a", ""], ["", "a"]])
    calkit.pipeline.to_dvc(ck_info=ck_info, write=True)
    with open("dvc.yaml") as f:
        assert "matrix" in calkit.ryaml.load(f)["stages"]["ev"]


def test_exclusions_keep_item_names(tmp_dir):
    from dvc.repo import Repo

    subprocess.check_call(["git", "init", "-q"])
    subprocess.check_call(["dvc", "init", "-q"])

    def dvc_items(iterate_over: list[dict]) -> dict[str, str]:
        # Each item DVC lists, by name, with the command it runs
        stage = {
            "kind": "shell-command",
            "environment": "_system",
            "command": "echo " + " ".join(f"{{{n}}}" for n in arg_names),
            "iterate_over": iterate_over,
        }
        calkit.pipeline.to_dvc(
            ck_info={"pipeline": {"stages": {"s": stage}}}, write=True
        )
        items = {s.addressing: s.cmd for s in Repo(".").index.stages}
        assert list(calkit.pipeline.get_iteration_items(stage)) == [
            name.removeprefix("s@") for name in items
        ]
        return items

    # Leaving items out, or not, renames none of the rest, including those
    # named with an empty value, or by position, since by value they'd be
    # ambiguous
    sites = [{"name": "A", "lat": 1}, {"name": "A", "lat": 2}]
    for first, arg_names in [
        ({"arg_name": "sfx", "values": ["", "x"]}, ["sfx", "n"]),
        (
            {"arg_name": ["a", "b"], "values": [["a", ""], ["", "a"]]},
            ["a", "b", "n"],
        ),
        (
            {"arg_name": ["a", "b"], "values": [["a", "b"], ["", "c"]]},
            ["a", "b", "n"],
        ),
        ({"arg_name": "site", "values": sites}, ["site", "n"]),
        # An argument may have any name, including one Calkit could use
        (
            {"arg_name": ["_name", "m"], "values": [["A", 1], ["A", 2]]},
            ["_name", "m", "n"],
        ),
    ]:
        n = {"arg_name": "n", "values": [1, 2]}
        everything = dvc_items([first, n])
        assert len(everything) == 4
        assert dvc_items([first, n | {"exclude": [3]}]) == everything
        left = dvc_items([first, n | {"exclude": [2]}])
        assert len(left) == len(everything) / 2
        assert left.items() <= everything.items()


def test_get_stage_items(tmp_dir):
    subprocess.check_call(["git", "init", "-q"])
    subprocess.check_call(["dvc", "init", "-q"])
    requirements = [
        "{engine}",
        {"kind": "setup", "check_command": "awk '{print $1}' {seed}.txt"},
    ]
    stages = {
        # Rows named by their values, by their positions when that would be
        # ambiguous, and a plain list
        "rows": {
            "kind": "shell-command",
            "environment": "_system",
            "command": "echo {engine} {seed}",
            "iterate_over": [
                {
                    "arg_name": ["engine", "n"],
                    "values": [["word", 1], ["", 2]],
                },
                {"arg_name": "seed", "values": [1, 2]},
            ],
            "requirements": requirements,
        },
        "ambiguous": {
            "kind": "shell-command",
            "environment": "_system",
            "command": "echo {engine}",
            "iterate_over": [
                {
                    "arg_name": ["engine", "x"],
                    "values": [["a", ""], ["", "a"]],
                },
                {"arg_name": "seed", "values": [1]},
            ],
            "requirements": requirements,
        },
        "plain": {
            "kind": "shell-command",
            "environment": "_system",
            "command": "echo {engine}",
            "iterate_over": [
                {"arg_name": "engine", "values": ["word", "libreoffice"]},
                {"arg_name": "seed", "values": [1]},
            ],
            "requirements": requirements,
        },
    }
    calkit.pipeline.to_dvc(
        ck_info={"pipeline": {"stages": stages}}, write=True
    )
    names = subprocess.check_output(
        ["dvc", "stage", "list", "--name-only"], text=True
    ).split()
    # Each item is keyed by the name DVC runs it under
    by_item = {}
    for name, stage in stages.items():
        by_item |= calkit.pipeline.get_stage_items(name, stage)
    assert sorted(by_item) == sorted(names)
    # Only the item's own names are filled in, leaving other braces
    assert by_item["plain@libreoffice-1"]["requirements"] == [
        "libreoffice",
        {"kind": "setup", "check_command": "awk '{print $1}' 1.txt"},
    ]
    assert by_item["rows@word-1-2"]["requirements"][0] == "word"
    # A row is filled in as its first value, or another by key
    engines = stages["plain"] | {
        "iterate_over": [
            {
                "arg_name": "engine",
                "values": [{"name": "word", "app": "Microsoft Word"}],
            }
        ],
        "requirements": ["{engine}", "{engine.app}", "{engine.os}", "{x.y}"],
    }
    assert calkit.pipeline.get_stage_items("e", engines)["e@word"][
        "requirements"
    ] == ["word", "Microsoft Word", "{engine.os}", "{x.y}"]
    engines["requirements"] = ["{engine.app}"]
    assert list(calkit.pipeline.get_stage_items("e", engines)) == ["e@word"]
    # The rest of the stage is left as it is
    assert by_item["plain@libreoffice-1"]["command"] == "echo {engine}"
    # So is an environment, unless it uses the values too
    assert by_item["plain@word-1"]["environment"] == "_system"
    in_env = stages["plain"] | {
        "environment": "cluster:{engine}",
        "requirements": ["git"],
    }
    assert {
        k: v["environment"]
        for k, v in calkit.pipeline.get_stage_items("e", in_env).items()
    } == {"e@word-1": "cluster:word", "e@libreoffice-1": "cluster:libreoffice"}
    # A stage that doesn't iterate, or whose environment and requirements
    # don't use its values, is one thing
    alone = {"requirements": ["{engine}"]}
    assert calkit.pipeline.get_stage_items("s", alone) == {"s": alone}
    unused = stages["plain"] | {"requirements": ["git"]}
    assert calkit.pipeline.get_stage_items("s", unused) == {"s": unused}
    # YAML reads an unquoted {engine} as a mapping, which is an error rather
    # than an app named 'engine'
    for unquoted in [
        {"requirements": [{"engine": None}]},
        {"requirements": [{"name": {"engine": None}}]},
        {
            "requirements": [
                {"kind": "setup", "check_command": {"engine": None}}
            ]
        },
        {"environment": {"engine": None}},
    ]:
        with pytest.raises(ValueError, match="quote it"):
            calkit.pipeline.get_stage_items(
                "plain", stages["plain"] | unquoted
            )


def test_iterated_environment(tmp_dir):
    subprocess.check_call(["git", "init", "-q"])
    subprocess.check_call(["dvc", "init", "-q"])
    for name in ["a", "b"]:
        with open(f"{name}.txt", "w") as f:
            f.write("")
    ck_info = {
        "environments": {
            "py-a": {"kind": "uv-venv", "path": "a.txt", "prefix": ".venv-a"},
            "py-b": {"kind": "uv-venv", "path": "b.txt", "prefix": ".venv-b"},
            "lab": {"kind": "system"},
        },
        "pipeline": {
            "stages": {
                "fit": {
                    "kind": "python-script",
                    "environment": "{env}",
                    "script_path": "fit.py",
                    "args": ["{env}"],
                    "iterate_over": [
                        {"arg_name": "env", "values": ["py-a", "py-b"]}
                    ],
                }
            }
        },
    }
    stage = calkit.pipeline.to_dvc(ck_info=ck_info)["fit"]
    # Each item runs in its own environment, and is rerun when it changes,
    # since its lock file is named after it
    assert stage["cmd"].startswith("calkit xenv -n ${item.env} --no-check")
    assert [d for d in stage["deps"] if "env-locks" in d] == [
        ".calkit/env-locks/${item.env}"
    ]
    # Otherwise, it's rerun when any of them changes
    for lock_fpaths, expected in [
        (
            {"py-a": ["locks/py-a.json"], "py-b": ["locks/py-b.json"]},
            ["locks/{env}.json"],
        ),
        (
            {"py-a": ["a.lock"], "py-b": ["b.lock"]},
            ["a.lock", "b.lock"],
        ),
    ]:
        pipeline = Pipeline.model_validate(ck_info["pipeline"])
        pipeline.stages["fit"]._item_environments = ["py-a", "py-b"]
        pipeline.ensure_env_lock_paths_are_inputs(lock_fpaths)
        assert pipeline.stages["fit"].inputs == expected
    # Inside a machine, only the runtime can depend on an item
    fit = ck_info["pipeline"]["stages"]["fit"]
    fit["environment"] = "lab:{env}"
    stage = calkit.pipeline.to_dvc(ck_info=ck_info)["fit"]
    assert "calkit xenv -n ${item.env} --no-check" in stage["cmd"]
    for environment, values, match in [
        ("{env}:py-a", ["lab"], "only the inner one can"),
        ("{env}", ["py-a", "lab"], "must be a runtime"),
        ("{env}", ["py-a", "py-c"], "'py-c', which is not defined"),
    ]:
        fit["environment"] = environment
        fit["iterate_over"][0]["values"] = values
        with pytest.raises(ValueError, match=match):
            calkit.pipeline.to_dvc(ck_info=ck_info)
    # Setup commands need a machine to run them in
    fit["environment"] = "{env}"
    fit["iterate_over"][0]["values"] = ["py-a", "py-b"]
    fit["setup"] = ["echo hi"]
    with pytest.raises(ValueError, match="'machine:{env}'"):
        calkit.pipeline.to_dvc(ck_info=ck_info)
    fit["environment"] = "lab:{env}"
    calkit.pipeline.to_dvc(ck_info=ck_info)
    del fit["setup"]
    # A legacy sbatch stage keeps its items' environments when converted
    ck_info["environments"]["cluster"] = {"kind": "slurm"}
    ck_info["pipeline"]["stages"]["job"] = {
        "kind": "sbatch",
        "script_path": "job.sh",
        "environment": "cluster:{env}",
        "iterate_over": [{"arg_name": "env", "values": ["py-a", "py-b"]}],
    }
    stage = calkit.pipeline.to_dvc(ck_info=ck_info)["job"]
    assert ".calkit/env-locks/${item.env}" in stage["deps"]
    del ck_info["pipeline"]["stages"]["job"]
    # Its environments are those its items use, less those skipped, and
    # only a named item's
    fit["environment"] = "{env}"
    env_names, _, _ = calkit.environments.get_pipeline_env_names(ck_info)
    assert env_names == ["py-a", "py-b"]
    env_names, _, _ = calkit.environments.get_pipeline_env_names(
        ck_info, skip_stages=["fit@py-b"]
    )
    assert env_names == ["py-a"]
    env_names, _, _ = calkit.environments.get_pipeline_env_names(
        ck_info, targets=["fit@py-b"]
    )
    assert env_names == ["py-b"]
    env_names, _, _ = calkit.environments.get_pipeline_env_names(
        ck_info, targets=["fit"]
    )
    assert env_names == ["py-a", "py-b"]
    # Nothing is gated for an environment it doesn't define
    gated, errors = calkit.pipeline.get_gated_stages(
        ck_info, interactive=False
    )
    assert gated == {} and errors == {}


def test_switch_env_compiles(tmp_dir):
    environments = {
        "cluster": {
            "kind": "switch",
            "switch": [
                {
                    "when": [{"app_exists": "sbatch"}],
                    "use": "slurm-env",
                },
                {"use": "here"},
            ],
        },
        "slurm-env": {"kind": "slurm"},
        "here": {"kind": "system", "default_setup": ["export A=1"]},
        "py": {"kind": "uv-venv", "path": "requirements.txt"},
        "py-a": {"kind": "uv-venv", "path": "a/requirements.txt"},
        "rt": {
            "kind": "switch",
            "switch": [
                {
                    "when": [{"os_is": "windows"}],
                    "use": "py-a",
                },
                {"use": "py"},
            ],
        },
    }
    subprocess.check_call(["calkit", "init"])
    with open("requirements.txt", "w") as f:
        f.write("idna\n")
    # A switch of machines compiles like a scheduler stage, resolving where
    # it runs, and stages depend on its lock directory, not its options'
    stages = calkit.pipeline.to_dvc(
        ck_info={
            "environments": environments,
            "pipeline": {
                "stages": {
                    "train": {
                        "kind": "python-script",
                        "script_path": "train.py",
                        "environment": "cluster:py",
                        "setup": ["export B=2"],
                    },
                    "plain": {
                        "kind": "shell-command",
                        "command": "echo hi",
                        "environment": "cluster",
                    },
                    "per-os": {
                        "kind": "python-script",
                        "script_path": "s.py",
                        "environment": "rt",
                    },
                }
            },
        },
        write=True,
    )
    train = stages["train"]
    assert train["cmd"].startswith("calkit scheduler batch --name train")
    assert "--environment cluster" in train["cmd"]
    # In a file, since a pick of this machine may run it through cmd.exe
    assert "--setup-file .calkit/stage-setup/train.json" in train["cmd"]
    assert "calkit xenv -n py --no-check --" in train["cmd"]
    assert ".calkit/env-locks/cluster" in train["deps"]
    assert ".calkit/env-locks/slurm-env" not in train["deps"]
    assert ".calkit/env-locks/py" in train["deps"]
    assert os.path.isfile(".calkit/env-locks/cluster/switch.json")
    assert any(
        ".calkit/scheduler/logs/train.out" in o
        for o in train["outs"]
        if isinstance(o, dict)
    )
    assert "--environment cluster" in stages["plain"]["cmd"]
    # A switch of runtimes is resolved by 'calkit xenv'
    per_os = stages["per-os"]
    assert per_os["cmd"].startswith("calkit xenv -n rt --no-check --")
    assert ".calkit/env-locks/rt" in per_os["deps"]
    assert ".calkit/env-locks/py" not in per_os["deps"]
    # ...and so can't wrap another env
    for env_name, match in [
        ("rt:py", "switch between runtimes"),
        ("cluster:here", "must not be a job scheduler"),
    ]:
        with pytest.raises(ValueError, match=match):
            calkit.pipeline.to_dvc(
                ck_info={
                    "environments": environments,
                    "pipeline": {
                        "stages": {
                            "s": {
                                "kind": "python-script",
                                "script_path": "s.py",
                                "environment": env_name,
                            }
                        }
                    },
                },
                write=False,
            )


def test_get_gated_stages(tmp_dir, monkeypatch, capsys):
    import calkit.install

    monkeypatch.delenv("CK_TEST_TOKEN", raising=False)
    monkeypatch.setattr(calkit, "get_machine_id", lambda: "ab-cd")
    # An app with an installer, which a check would offer to install
    monkeypatch.setitem(
        calkit.install.INSTALLERS,
        "calkit-test-no-such-app",
        calkit.install.INSTALLERS["uv"],
    )
    ck_info = {
        "environments": {
            "py": {
                "kind": "system",
                "requirements": [{"kind": "hostname", "matches": "*"}],
            },
            "cluster-only": {
                "kind": "system",
                "requirements": [
                    {"kind": "hostname", "matches": "*.calkit-test.invalid"}
                ],
            },
            "lab": {
                "kind": "system",
                "requirements": [{"kind": "env-var", "name": "CK_TEST_TOKEN"}],
            },
            "far": {
                "kind": "system",
                "host": "calkit-test.invalid",
                "requirements": ["git"],
            },
            "far-free": {"kind": "system", "host": "calkit-test.invalid"},
            "far-queue": {"kind": "slurm", "host": "calkit-test.invalid"},
            "by-id": {"kind": "system", "machine_id": "ef-01"},
            "needs-app": {
                "kind": "system",
                "requirements": ["calkit-test-no-such-app"],
            },
            "nowhere": {
                "kind": "switch",
                "switch": [
                    {
                        "when": [{"app_exists": "calkit-test-no-such-app"}],
                        "use": "lab",
                    }
                ],
            },
            "typo": {
                "kind": "switch",
                "switch": [
                    {
                        "when": [{"hostname_match": "x"}],
                        "use": "lab",
                    },
                    {"use": "far"},
                ],
            },
            "here": {"kind": "system"},
            "queue-here": {"kind": "slurm"},
            "pinned": {"kind": "system", "lock": ["hostname"]},
            "follows": {
                "kind": "system",
                "lock": ["hostname"],
                "relock": "auto",
            },
        },
        "pipeline": {
            "stages": {
                "ok": {
                    "kind": "shell-command",
                    "command": "true",
                    "environment": "py",
                },
                "needs-token": {
                    "kind": "shell-command",
                    "command": "true",
                    "environment": "_system",
                    "requirements": [
                        {"kind": "env-var", "name": "CK_TEST_TOKEN"}
                    ],
                },
                "on-cluster": {
                    "kind": "shell-command",
                    "command": "true",
                    "environment": "cluster-only",
                    "outputs": ["cluster.txt", "made"],
                },
                "uses-cluster": {
                    "kind": "shell-command",
                    "command": "true",
                    "environment": "here",
                    "inputs": ["cluster.txt"],
                    "outputs": [{"path": "used.txt"}],
                },
                "after-that": {
                    "kind": "shell-command",
                    "command": "true",
                    "environment": "here",
                    "inputs": [{"from_stage_outputs": "uses-cluster"}],
                },
                "uses-made": {
                    "kind": "shell-command",
                    "command": "true",
                    "environment": "here",
                    "inputs": ["made/x.txt"],
                },
                "queued": {
                    "kind": "shell-command",
                    "command": "true",
                    "environment": "queue-here",
                },
                "in-lab": {
                    "kind": "shell-command",
                    "command": "true",
                    "environment": "lab",
                },
                "far-away": {
                    "kind": "shell-command",
                    "command": "true",
                    "environment": "far",
                    "outputs": ["far.txt"],
                },
                "uses-far": {
                    "kind": "shell-command",
                    "command": "true",
                    "environment": "here",
                    "inputs": ["far.txt"],
                },
                "far-free": {
                    "kind": "shell-command",
                    "command": "true",
                    "environment": "far-free",
                },
                "far-queued": {
                    "kind": "shell-command",
                    "command": "true",
                    "environment": "far-queue",
                },
                "by-id": {
                    "kind": "shell-command",
                    "command": "true",
                    "environment": "by-id",
                },
                "no-app": {
                    "kind": "shell-command",
                    "command": "true",
                    "environment": "needs-app",
                },
                "no-pick": {
                    "kind": "shell-command",
                    "command": "true",
                    "environment": "nowhere",
                },
                "frozen": {
                    "kind": "shell-command",
                    "command": "true",
                    "environment": "lab",
                    "frozen": True,
                },
                "bad-switch": {
                    "kind": "shell-command",
                    "command": "true",
                    "environment": "typo",
                },
                "here-token": {
                    "kind": "shell-command",
                    "command": "true",
                    "environment": "here",
                    "requirements": [
                        {"kind": "env-var", "name": "CK_TEST_TOKEN"}
                    ],
                },
                "elsewhere": {
                    "kind": "shell-command",
                    "command": "true",
                    "environment": "pinned",
                },
                "anywhere": {
                    "kind": "shell-command",
                    "command": "true",
                    "environment": "follows",
                },
            }
        },
    }
    # Locked to another machine
    for name in ["pinned", "follows"]:
        lock_fpath = calkit.environments.get_env_lock_fpath(
            env=ck_info["environments"][name], env_name=name
        )
        assert lock_fpath is not None
        os.makedirs(os.path.dirname(lock_fpath), exist_ok=True)
        with open(lock_fpath, "w") as f:
            json.dump({"hostname": "calkit-test.invalid"}, f)
    # One of a skipped stage's outputs is already here, e.g., pulled
    os.makedirs("made")
    by_requirements: dict[str, list] = {}
    blocked_by: dict[str, set[str]] = {}
    machines: dict[str, tuple[str, dict]] = {}
    unreachable: set[str] = set()
    gated, errors = calkit.pipeline.get_gated_stages(
        ck_info,
        interactive=False,
        requirements_by_stage=by_requirements,
        blocked_by=blocked_by,
        machines_by_stage=machines,
        unreachable=unreachable,
    )
    no_sbatch = shutil.which("sbatch") is None
    assert set(gated) - {"queued"} == {
        "needs-token",
        "on-cluster",
        "uses-cluster",
        "after-that",
        "in-lab",
        "no-pick",
        "here-token",
        "elsewhere",
        "by-id",
        "no-app",
    }
    # A scheduler with no host is this machine's, which needs it installed
    if no_sbatch:
        assert "app 'sbatch' not found" in gated["queued"]
        assert "giving environment 'queue-here' a 'host'" in gated["queued"]
    # A stage needing an output a skipped stage hasn't made is skipped
    # too, as are those after it, but not one whose input is already here
    assert "'cluster.txt' from stage 'on-cluster'" in gated["uses-cluster"]
    assert "'used.txt' from stage 'uses-cluster'" in gated["after-that"]
    # A machine named by ID alone isn't one that can be reached, and one
    # with nothing to check isn't connected to
    assert "has no 'host' to reach it" in gated["by-id"]
    # Checks never print to stdout, which, e.g., 'status --json' writes to
    assert capsys.readouterr().out == ""
    # Something being wrong isn't the project saying the stage can't run
    assert set(errors) == {"far-away", "uses-far", "bad-switch"}
    assert "hostname_match" in errors["bad-switch"]
    assert "locked to another machine" in gated["elsewhere"]
    assert "update env -n pinned --lock" in gated["elsewhere"]
    # A stage's own requirement isn't one a host would help with
    assert "'host'" not in gated["here-token"]
    assert "CK_TEST_TOKEN" in gated["needs-token"]
    assert "*.calkit-test.invalid" in gated["on-cluster"]
    # A local system env that can't run here could from here with a host
    assert "giving environment 'lab' a 'host'" in gated["in-lab"]
    assert "can't reach host 'calkit-test.invalid'" in errors["far-away"]
    # Each stage on another machine is said to be, skipped or not, and a
    # cluster with nothing to check isn't connected to until it's needed
    assert {k: v[0] for k, v in machines.items()} == {
        "far-away": "far",
        "far-free": "far-free",
        "far-queued": "far-queue",
    }
    # Of those, the ones skipped because their machine couldn't be reached
    # are said to be
    assert unreachable == {"far-away"}
    # Which can be found without checking anything
    assert calkit.pipeline.get_stage_machines(ck_info) == machines
    assert "picks no environment" in gated["no-pick"]
    # Those skipped for requirements are kept with them, to be offered, and
    # say where that's done, unless it's the machine itself that's wrong
    assert set(by_requirements) - {"queued"} == {
        "needs-token",
        "on-cluster",
        "in-lab",
        "here-token",
        "no-app",
    }
    assert by_requirements["in-lab"] == [
        {"kind": "env-var", "name": "CK_TEST_TOKEN"}
    ]
    assert "see 'calkit check reqs'" in gated["needs-token"]
    assert "see 'calkit check reqs'" in gated["no-app"]
    assert "calkit check reqs" not in gated["on-cluster"]
    # As are those skipped for what they're waiting on
    assert blocked_by == {
        "uses-cluster": {"on-cluster"},
        "after-that": {"uses-cluster"},
        "uses-far": {"far-away"},
    }
    # One locked to another machine isn't offered its requirements, since
    # meeting them wouldn't let it run, and what each waits on is known
    # once every skipped stage is, including one offered its requirements
    token = {"kind": "env-var", "name": "CK_TEST_TOKEN"}

    def make_stage(env: str, **kwargs: object) -> dict:
        return (
            {"kind": "shell-command", "command": "true"}
            | {"environment": env}
            | kwargs
        )

    by_requirements, blocked_by = {}, {}
    gated, errors = calkit.pipeline.get_gated_stages(
        {
            "environments": ck_info["environments"],
            "pipeline": {
                "stages": {
                    "pinned-token": make_stage("pinned", requirements=[token]),
                    "lab-maker": make_stage("lab", outputs=["lab.txt"]),
                    "needs-two": make_stage(
                        "here", inputs=["lab.txt", "late.txt"]
                    ),
                    "token-after": make_stage(
                        "here", requirements=[token], inputs=["lab.txt"]
                    ),
                    "late": make_stage(
                        "here", inputs=["lab.txt"], outputs=["late.txt"]
                    ),
                }
            },
        },
        interactive=False,
        requirements_by_stage=by_requirements,
        blocked_by=blocked_by,
    )
    assert set(gated) == {
        "pinned-token",
        "lab-maker",
        "needs-two",
        "token-after",
        "late",
    }
    assert "CK_TEST_TOKEN" in gated["pinned-token"]
    assert set(by_requirements) == {"lab-maker", "token-after"}
    assert blocked_by == {
        "needs-two": {"lab-maker", "late"},
        "token-after": {"lab-maker"},
        "late": {"lab-maker"},
    }
    # An iterated stage skipped as a whole, since its requirements don't
    # depend on its items' values, would make each item's outputs
    cases = {"iterate_over": [{"arg_name": "case", "values": ["a", "b"]}]}
    blocked_by = {}
    os.makedirs("raw/a")
    gated, errors = calkit.pipeline.get_gated_stages(
        {
            "environments": ck_info["environments"],
            "pipeline": {
                "stages": {
                    "sims": make_stage(
                        "lab",
                        outputs=["raw/{case}", {"path": "made/{case}"}],
                        **cases,
                    ),
                    "all-of-it": make_stage(
                        "here", inputs=[{"from_stage_outputs": "sims"}]
                    ),
                    "one-case": make_stage("here", inputs=["raw/b/u.csv"]),
                    "each-case": make_stage(
                        "here",
                        inputs=["raw/{case}"],
                        outputs=["out/{case}"],
                        **cases,
                    ),
                    "each-case-after": make_stage(
                        "here",
                        inputs=["out/{case}"],
                        outputs=["after/{case}"],
                        **cases,
                    ),
                    "no-case": make_stage("here", inputs=["raw/c"]),
                }
            },
        },
        interactive=False,
        blocked_by=blocked_by,
    )
    # Each item of one after it waits only on what that item needs, so one
    # whose input is already here can run
    assert set(gated) == {
        "sims",
        "all-of-it",
        "one-case",
        "each-case@b",
        "each-case-after@b",
    }
    assert "'raw/b' from stage 'sims'" in gated["one-case"]
    assert "'out/b' from stage 'each-case@b'" in gated["each-case-after@b"]
    assert blocked_by == {
        "all-of-it": {"sims"},
        "one-case": {"sims"},
        "each-case@b": {"sims"},
        "each-case-after@b": {"each-case@b"},
    }
    assert errors == {}
    # One all of whose items wait on the same stages is gated as a whole.
    # Paths are relative to each stage's working directory. One offered its
    # own requirements waits on what its items need too.
    os.makedirs("study/here")
    for case in ["a", "b"]:
        with open(f"study/here/{case}", "w") as f:
            f.write(case)
    blocked_by, unmet = {}, {}
    gated, errors = calkit.pipeline.get_gated_stages(
        {
            "environments": ck_info["environments"],
            "pipeline": {
                "stages": {
                    "sims": make_stage(
                        "lab",
                        wdir="study",
                        outputs=["here/{case}", "gone/{case}"],
                        **cases,
                    ),
                    "made": make_stage(
                        "here", wdir="study", inputs=["here/{case}"], **cases
                    ),
                    "unmade": make_stage(
                        "here",
                        inputs=["study/gone/{case}"],
                        outputs=["next/{case}"],
                        **cases,
                    ),
                    "after": make_stage(
                        "here", inputs=["next/{case}"], **cases
                    ),
                    "elsewhere": make_stage(
                        "here", inputs=["gone/{case}"], **cases
                    ),
                    "offered": make_stage(
                        "lab", inputs=["study/gone/{case}"], **cases
                    ),
                }
            },
        },
        interactive=False,
        blocked_by=blocked_by,
        requirements_by_stage=unmet,
    )
    assert set(gated) == {"sims", "unmade", "after", "offered"}
    assert set(unmet) == {"sims", "offered"}
    assert blocked_by == {
        "unmade": {"sims"},
        "after": {"unmade"},
        "offered": {"sims"},
    }
    # Each stage's items are only worked out once, since there can be many
    n_calls = 0
    get_iteration_items = calkit.pipeline.core.get_iteration_items

    def count_calls(*args, **kwargs):
        nonlocal n_calls
        n_calls += 1
        return get_iteration_items(*args, **kwargs)

    monkeypatch.setattr(
        calkit.pipeline.core, "get_iteration_items", count_calls
    )
    many = {"iterate_over": [{"arg_name": "i", "values": list(range(50))}]}
    gated, _ = calkit.pipeline.get_gated_stages(
        {
            "environments": ck_info["environments"],
            "pipeline": {
                "stages": {
                    "sims": make_stage("lab", outputs=["gone/{i}"], **many),
                    "each": make_stage(
                        "here", inputs=["gone/{i}", "study/here/a"], **many
                    ),
                }
            },
        },
        interactive=False,
    )
    assert set(gated) == {"sims", "each"}
    assert n_calls <= 2
    # Meeting the requirement lets the stages run
    monkeypatch.setenv("CK_TEST_TOKEN", "x")
    monkeypatch.setenv("CALKIT_MOCK_SCHEDULER", "1")
    gated, errors = calkit.pipeline.get_gated_stages(
        ck_info,
        stage_names=["needs-token", "in-lab", "queued"],
        interactive=False,
    )
    assert gated == {} and errors == {}
    # A manual step can't run with nobody here to do it, but can when
    # someone is
    ck_info["pipeline"]["stages"]["by-hand"] = {
        "kind": "manual-step",
        "message": "Export made/by-hand.png",
        "outputs": ["made/by-hand.png"],
    }
    gated, errors = calkit.pipeline.get_gated_stages(
        ck_info, stage_names=["by-hand"], interactive=False, manual=False
    )
    assert gated == {"by-hand": "needs a manual step: Export made/by-hand.png"}
    gated, errors = calkit.pipeline.get_gated_stages(
        ck_info, stage_names=["by-hand"], interactive=False
    )
    assert gated == {} and errors == {}
    # An export needs its app installed where it runs
    from calkit.export import GIMP, INKSCAPE, LIBREOFFICE, POWERPOINT

    ck_info["pipeline"]["stages"]["drawn"] = {
        "kind": "inkscape-export",
        "source_path": "made/drawn.svg",
        "outputs": ["made/drawn.png"],
    }
    ck_info["pipeline"]["stages"]["photo"] = {
        "kind": "gimp-export",
        "source_path": "made/photo.xcf",
        "outputs": ["made/photo.png"],
    }
    ck_info["pipeline"]["stages"]["slide"] = {
        "kind": "pptx-export",
        "source_path": "made/setup.pptx",
        "outputs": [{"path": "made/setup.pdf", "slide": 1}],
    }
    monkeypatch.setattr(INKSCAPE, "executables", ["calkit-no-inkscape"])
    monkeypatch.setattr(GIMP, "executables", ["calkit-no-gimp"])
    monkeypatch.setattr(LIBREOFFICE, "executables", ["calkit-no-soffice"])
    monkeypatch.setattr(POWERPOINT, "locate", None)
    by_requirements: dict[str, list] = {}
    gated, errors = calkit.pipeline.get_gated_stages(
        ck_info,
        stage_names=["drawn", "photo", "slide"],
        interactive=False,
        system_info={},
        requirements_by_stage=by_requirements,
    )
    # Its kind implying the app, it's offered, while one that could use
    # either of two apps is skipped
    assert gated == {
        "slide": (
            "needs LibreOffice or PowerPoint installed to export "
            "made/setup.pptx"
        ),
    }
    hint = calkit.pipeline.REQUIREMENTS_FIX_HINT
    assert errors == {
        "drawn": (
            "inkscape-export stages need inkscape, which isn't installed; "
            f"{hint}"
        ),
        "photo": f"gimp-export stages need gimp, which isn't installed; {hint}",
    }
    assert by_requirements == {"drawn": ["inkscape"], "photo": ["gimp"]}
    # Typst from this machine is offered too, but not when an environment
    # provides it
    path_before = os.environ["PATH"]
    monkeypatch.setenv("PATH", os.getcwd())
    ck_info["pipeline"]["stages"]["paper"] = {
        "kind": "typst",
        "environment": "_system",
        "target_path": "paper.typ",
    }
    ck_info["pipeline"]["stages"]["paper-env"] = {
        "kind": "typst",
        "environment": "my-pixi",
        "target_path": "paper.typ",
    }
    ck_info.setdefault("environments", {})["my-pixi"] = {
        "kind": "pixi",
        "path": "pixi.toml",
    }
    by_requirements = {}
    gated, errors = calkit.pipeline.get_gated_stages(
        ck_info,
        stage_names=["paper", "paper-env"],
        interactive=False,
        system_info={},
        requirements_by_stage=by_requirements,
    )
    assert errors["paper"] == (
        f"typst stages need typst, which isn't installed; {hint}"
    )
    assert by_requirements["paper"] == ["typst"]
    assert "typst" not in by_requirements.get("paper-env", [])
    monkeypatch.setenv("PATH", path_before)
    monkeypatch.setattr(INKSCAPE, "executables", [sys.executable])
    gated, errors = calkit.pipeline.get_gated_stages(
        ck_info, stage_names=["drawn"], interactive=False
    )
    assert gated == {} and errors == {}
    # Requirements filled in with an item's values skip only that item
    ck_info["pipeline"]["stages"]["engines"] = {
        "kind": "shell-command",
        "command": "echo {engine}",
        "iterate_over": [
            {"arg_name": "engine", "values": ["git", "calkit-no-such-app"]}
        ],
        "requirements": ["{engine}"],
    }
    gated, errors = calkit.pipeline.get_gated_stages(
        ck_info, stage_names=["engines"], interactive=False
    )
    assert gated == {
        "engines@calkit-no-such-app": (
            "app 'calkit-no-such-app' not found on this machine; see "
            "'calkit check reqs'"
        )
    }
    assert errors == {}
    # What needs a skipped item's output is skipped too, whether it names
    # the path or the stage, but not what needs another item's
    stages = ck_info["pipeline"]["stages"]
    stages["engines"]["outputs"] = ["made/{engine}.txt"]
    for name, needs in [
        ("uses-path", "made/calkit-no-such-app.txt"),
        ("uses-stage", {"from_stage_outputs": "engines"}),
        (
            "uses-item",
            {"from_stage_outputs": "engines@calkit-no-such-app"},
        ),
        ("uses-other", "made/git.txt"),
        ("uses-other-item", {"from_stage_outputs": "engines@git"}),
    ]:
        stages[name] = {
            "kind": "shell-command",
            "command": "ls made",
            "inputs": [needs],
        }
    names = [
        "engines",
        "uses-path",
        "uses-stage",
        "uses-item",
        "uses-other",
        "uses-other-item",
    ]
    gated, errors = calkit.pipeline.get_gated_stages(
        ck_info, stage_names=names, interactive=False
    )
    assert set(gated) == {
        "engines@calkit-no-such-app",
        "uses-path",
        "uses-stage",
        "uses-item",
    }
    assert "'made/calkit-no-such-app.txt'" in gated["uses-stage"]
    # Naming an item, e.g., to retry it, checks only that item
    for item, expected in [
        ("engines@calkit-no-such-app", {"engines@calkit-no-such-app"}),
        ("engines@git", set()),
    ]:
        gated, errors = calkit.pipeline.get_gated_stages(
            ck_info, stage_names=[item], interactive=False
        )
        assert set(gated) == expected
    # A script's own environment failing to lock gates only stages running it
    for name, wdir in [("inline", None), ("inline-wdir", "sub")]:
        stages[name] = {"kind": "python-script", "script_path": "plot.py"}
        if wdir is not None:
            stages[name]["wdir"] = wdir
    stages["inline-other"] = {
        "kind": "python-script",
        "script_path": "other.py",
        "environment": None,
    }
    gated, errors = calkit.pipeline.get_gated_stages(
        ck_info,
        stage_names=["inline", "inline-wdir", "inline-other"],
        interactive=False,
        failed_environments={os.path.join("sub", "plot.py"): "failed"},
    )
    assert gated == {"inline-wdir": "failed"}
    # A Mermaid diagram needs the font it names, found by its family, or
    # as declared, from where it can be installed
    import calkit.fonts
    from calkit.core import _normalize_requirement

    monkeypatch.setattr(
        calkit.fonts, "get_installed_families", lambda: {"Ck Sans"}
    )
    os.makedirs("figs", exist_ok=True)
    for name, family in [("a", "Ck Serif"), ("b", "Ck Sans"), ("c", None)]:
        with open(f"figs/{name}.mmd", "w") as f:
            if family is not None:
                f.write(f"---\nconfig:\n  fontFamily: {family}\n---\n")
            f.write("flowchart LR\n  A --> B\n")
    stages = {
        name: {
            "kind": "mermaid-export",
            "environment": "mermaid",
            "source_path": f"figs/{name}.mmd",
            "outputs": [f"figs/{name}.pdf"],
        }
        for name in "abc"
    }
    mermaid_info: dict[str, Any] = {
        "environments": {"mermaid": {"kind": "npm", "path": "package.json"}},
        "pipeline": {"stages": stages},
    }
    by_requirements = {}
    gated, _ = calkit.pipeline.get_gated_stages(
        mermaid_info, interactive=False, requirements_by_stage=by_requirements
    )
    assert set(gated) == {"a"}
    assert "font 'Ck Serif' is not installed" in gated["a"]
    assert {"kind": "font", "name": "Ck Serif"} in by_requirements["a"]
    font_req = {"kind": "font", "name": "ck serif", "path": "fonts/*.ttf"}
    mermaid_info["requirements"] = [font_req]
    by_requirements = {}
    gated, _ = calkit.pipeline.get_gated_stages(
        mermaid_info, interactive=False, requirements_by_stage=by_requirements
    )
    assert set(gated) == {"a"}
    assert _normalize_requirement(font_req) in by_requirements["a"]
    # Not again if the stage requires it, nor for an item's diagram, which
    # isn't known yet
    get = calkit.pipeline.get_implied_font_requirements
    assert get(stages["a"] | {"requirements": [font_req]}, []) == []
    assert get(stages["a"] | {"source_path": "figs/{name}.mmd"}, []) == []
    assert get(stages["a"] | {"kind": "inkscape-export"}, []) == []


def test_get_gated_stages_for_apps_environments_are_built_with(
    tmp_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import calkit.conda
    import calkit.core

    monkeypatch.setattr(calkit.conda, "find_conda_exe", lambda: None)
    monkeypatch.setattr(calkit.conda, "find_mamba_exe", lambda: None)
    # Each of these is here unless hidden, whatever this machine has
    hidden = {"pixi", "julia", "juliaup"}
    check_dep_exists = calkit.core.check_dep_exists

    def fake_check_dep_exists(name: str, *args: Any, **kwargs: Any) -> bool:
        if name in (
            "pixi",
            "julia",
            "juliaup",
            "uv",
            "word",
            "inkscape",
            "docker",
        ):
            return name not in hidden
        return check_dep_exists(name, *args, **kwargs)

    monkeypatch.setattr(calkit.core, "check_dep_exists", fake_check_dep_exists)
    monkeypatch.delenv("CK_TEST_TOKEN", raising=False)
    token = {"kind": "env-var", "name": "CK_TEST_TOKEN"}

    def make_stage(env: str, **kwargs: object) -> dict:
        return (
            {"kind": "shell-command", "command": "true"}
            | {"environment": env}
            | kwargs
        )

    ck_info: dict = {
        "environments": {
            "py": {"kind": "conda", "path": "environment.yml"},
            "uv-env": {"kind": "uv-venv", "path": "requirements.txt"},
            "px": {"kind": "pixi", "path": "pixi.toml"},
            "jl": {"kind": "julia", "path": "Project.toml", "julia": "1.11"},
            "pinned": {"kind": "system", "lock": ["hostname"]},
            "far": {"kind": "system", "host": "calkit-test.invalid"},
        },
        "pipeline": {
            "stages": {
                "py-stage": make_stage("py", outputs=["py.txt"]),
                "after": make_stage(
                    "_system", inputs=[{"from_stage_outputs": "py-stage"}]
                ),
                "uv-stage": make_stage("uv-env"),
                "pixi-stage": make_stage("px"),
                "julia-stage": make_stage("jl"),
                # Declared by the name of the same installer
                "juliaup-stage": make_stage("jl", requirements=["juliaup"]),
                "token-stage": make_stage("py", requirements=[token]),
                "pinned-py": make_stage("pinned:py"),
                "far-py": make_stage("far:py"),
                # Run here in its inner env, though its outer is far
                "far-nb": make_stage(
                    "far:py", kind="jupyter-notebook", notebook_path="n.ipynb"
                ),
            }
        },
    }
    lock_fpath = calkit.environments.get_env_lock_fpath(
        env=ck_info["environments"]["pinned"], env_name="pinned"
    )
    assert lock_fpath is not None
    os.makedirs(os.path.dirname(lock_fpath), exist_ok=True)
    with open(lock_fpath, "w") as f:
        json.dump({"hostname": "calkit-test.invalid"}, f)
    by_requirements: dict[str, list] = {}
    blocked_by: dict[str, set[str]] = {}
    checked: dict[str, str | None] = {}
    gated, errors = calkit.pipeline.get_gated_stages(
        ck_info,
        interactive=False,
        system_info={},
        requirements_by_stage=by_requirements,
        blocked_by=blocked_by,
        checked=checked,
    )
    assert "App 'conda' is not installed" in capsys.readouterr().err
    # Lacking the app an environment is built with is something wrong, not
    # the project saying the stage can't run here, but it's offered the same
    assert set(errors) == {
        "py-stage",
        "after",
        "pixi-stage",
        "julia-stage",
        "far-nb",
    }
    hint = calkit.pipeline.REQUIREMENTS_FIX_HINT
    assert errors["py-stage"] == (
        f"environment 'py' is built with conda, which isn't installed; {hint}"
    )
    assert errors["pixi-stage"].startswith(
        "environment 'px' is built with pixi, which isn't installed"
    )
    assert errors["julia-stage"].startswith(
        "environment 'jl' is built with julia, which isn't installed"
    )
    assert blocked_by == {"after": {"py-stage"}}
    # One the project says can't run here is still skipped for that, and
    # offered the app too, but not one locked to another machine, nor is
    # one on another machine held up by this one
    assert set(gated) == {"token-stage", "juliaup-stage", "pinned-py"}
    assert "CK_TEST_TOKEN" in gated["token-stage"]
    assert "juliaup" in gated["juliaup-stage"]
    assert "locked to another machine" in gated["pinned-py"]
    assert by_requirements == {
        "py-stage": ["conda"],
        "pixi-stage": ["pixi"],
        "julia-stage": ["julia"],
        "juliaup-stage": ["juliaup"],
        "token-stage": [token, "conda"],
        "far-nb": ["conda"],
    }
    # Checking again with what was checked, e.g., to retry reaching a
    # machine, doesn't check or print it again
    again = calkit.pipeline.get_gated_stages(
        ck_info,
        stage_names=set(errors),
        interactive=False,
        system_info={},
        checked=checked,
    )
    assert again == ({}, errors)
    assert capsys.readouterr().err == ""
    # One declared where the stage runs is checked instead, as declared, but
    # not one declared for another stage or another machine
    conda = {"name": "conda", "version_spec": ">=1"}
    ck_info["pipeline"]["stages"]["token-stage"]["requirements"] = [conda]
    ck_info["environments"]["far"]["requirements"] = ["conda"]
    by_requirements = {}
    gated, errors = calkit.pipeline.get_gated_stages(
        ck_info,
        stage_names=["py-stage", "token-stage"],
        interactive=False,
        system_info={},
        requirements_by_stage=by_requirements,
    )
    assert set(gated) == {"token-stage"} and set(errors) == {"py-stage"}
    assert by_requirements == {"token-stage": [conda], "py-stage": ["conda"]}
    del ck_info["environments"]["far"]["requirements"]
    # A script's own environment needs uv
    with open("script.py", "w") as f:
        f.write("# /// script\n# requires-python = '>=3.10'\n# ///\n")
    ck_info["pipeline"]["stages"]["script"] = {
        "kind": "python-script",
        "script_path": "script.py",
    }
    hidden.add("uv")
    gated, errors = calkit.pipeline.get_gated_stages(
        ck_info, stage_names=["script"], interactive=False, system_info={}
    )
    assert gated == {} and errors == {
        "script": (
            "environment 'script.py' is built with uv, which isn't "
            f"installed; {hint}"
        )
    }
    # So can a stage's kind, whatever environment it's in, even another
    # machine, since it runs here anyway, including one Calkit exports with
    ck_info["pipeline"]["stages"]["doc"] = {
        "kind": "word-to-pdf",
        "word_doc_path": "a.docx",
        "environment": "far",
    }
    ck_info["pipeline"]["stages"]["fig"] = {
        "kind": "inkscape-export",
        "source_path": "fig.svg",
        "output_path": "fig.pdf",
    }
    hidden.update(["word", "inkscape"])
    by_requirements = {}
    gated, errors = calkit.pipeline.get_gated_stages(
        ck_info,
        stage_names=["doc", "fig"],
        interactive=False,
        system_info={},
        requirements_by_stage=by_requirements,
    )
    assert gated == {} and errors == {
        "doc": f"word-to-pdf stages need word, which isn't installed; {hint}",
        "fig": (
            "inkscape-export stages need inkscape, which isn't installed; "
            f"{hint}"
        ),
    }
    assert by_requirements == {"doc": ["word"], "fig": ["inkscape"]}
    # An app that exports runs in the stage's environment instead, if it's
    # in one, even inside another machine's, so only what the environment
    # is built with is needed
    ck_info["environments"]["img"] = {"kind": "docker", "image": "inkscape"}
    fig = ck_info["pipeline"]["stages"]["fig"]

    def get_fig_cmd() -> str:
        compiled = fig | {"outputs": [fig["output_path"]]}
        del compiled["output_path"]
        dvc_stages = calkit.pipeline.to_dvc(
            ck_info={
                "environments": ck_info["environments"],
                "pipeline": {"stages": {"fig": compiled}},
            },
            write=False,
        )
        return str(dvc_stages["fig"]["cmd"])

    for env_name in ["img", "far:img"]:
        fig["environment"] = env_name
        gated, errors = calkit.pipeline.get_gated_stages(
            ck_info, stage_names=["fig"], interactive=False, system_info={}
        )
        assert gated == {} and errors == {}
        assert get_fig_cmd() == (
            "calkit export inkscape fig.svg -o fig.pdf --env img"
        )
    hidden.add("docker")
    gated, errors = calkit.pipeline.get_gated_stages(
        ck_info, stage_names=["fig"], interactive=False, system_info={}
    )
    assert gated == {} and errors == {
        "fig": (
            "environment 'img' is built with docker, which isn't "
            f"installed; {hint}"
        )
    }
    # One that depends on an item's values is each item's
    fig["environment"] = "far:{env}"
    fig["iterate_over"] = [{"arg_name": "env", "values": ["img", "uv-env"]}]
    assert get_fig_cmd() == (
        'calkit export inkscape fig.svg -o fig.pdf --env "${item.env}"'
    )
    del fig["iterate_over"]
    # A machine alone has no app of its own, so it's still the system's
    fig["environment"] = "far"
    gated, errors = calkit.pipeline.get_gated_stages(
        ck_info, stage_names=["fig"], interactive=False, system_info={}
    )
    assert "inkscape-export stages need inkscape" in errors["fig"]
    assert get_fig_cmd() == "calkit export inkscape fig.svg -o fig.pdf"
    del fig["environment"]
    # Once they're here, nothing's skipped for them
    hidden.clear()
    monkeypatch.setattr(calkit.conda, "find_conda_exe", lambda: sys.executable)
    del ck_info["pipeline"]["stages"]["token-stage"]
    gated, errors = calkit.pipeline.get_gated_stages(
        ck_info, interactive=False, system_info={}
    )
    assert set(gated) == {"pinned-py"} and errors == {}


def test_shell_command_runs_from_a_file_when_the_shell_would_expand_it(
    tmp_dir,
):
    subprocess.check_call(["calkit", "init"])
    stages = calkit.pipeline.to_dvc(
        ck_info={
            "pipeline": {
                "stages": {
                    "plain": {
                        "kind": "shell-command",
                        "command": "echo hi > a.txt",
                        "environment": "_system",
                    },
                    "var": {
                        "kind": "shell-command",
                        "command": 'X=1; echo "$X" `date` > b.txt',
                        "environment": "_system",
                    },
                }
            }
        },
        write=True,
    )
    # Nothing to expand, so nothing changes
    assert (
        stages["plain"]["cmd"]
        == 'bash --noprofile --norc -c "echo hi > a.txt"'
    )
    # Otherwise the command is read only by the shell meant to run it
    assert stages["var"]["cmd"] == (
        "bash --noprofile --norc .calkit/stage-commands/var.sh"
    )
    assert ".calkit/stage-commands/var.sh" in stages["var"]["deps"]
    with open(".calkit/stage-commands/var.sh") as f:
        assert f.read() == 'X=1; echo "$X" `date` > b.txt\n'
    with open(".gitattributes") as f:
        assert ".calkit" in f.read()
    subprocess.run(stages["var"]["cmd"], shell=True, check=True)
    with open("b.txt") as f:
        assert f.read().startswith("1 ")
    # A stage with a working directory reaches the file from there, names
    # that sanitize alike get their own files, and a file no stage needs
    # any more is removed
    os.makedirs("sub")
    stages = calkit.pipeline.to_dvc(
        ck_info={
            "pipeline": {
                "stages": {
                    "in-sub": {
                        "kind": "shell-command",
                        "command": 'echo "$HOME" > home.txt',
                        "environment": "_system",
                        "wdir": "sub",
                    },
                    "a b": {
                        "kind": "shell-command",
                        "command": "echo $A",
                        "environment": "_system",
                    },
                    "a_b": {
                        "kind": "shell-command",
                        "command": "echo $B",
                        "environment": "_system",
                    },
                }
            }
        },
        write=True,
    )
    assert stages["in-sub"]["cmd"] == (
        "bash --noprofile --norc ../.calkit/stage-commands/in-sub.sh"
    )
    assert "../.calkit/stage-commands/in-sub.sh" in stages["in-sub"]["deps"]
    subprocess.run(stages["in-sub"]["cmd"], shell=True, check=True, cwd="sub")
    assert os.path.isfile(os.path.join("sub", "home.txt"))
    assert stages["a b"]["cmd"] != stages["a_b"]["cmd"]
    assert sorted(os.listdir(".calkit/stage-commands")) == sorted(
        [
            "in-sub.sh",
            "a_b.sh",
            os.path.basename(stages["a b"]["cmd"].split()[-1]),
        ]
    )


TABLE = "kernel,registers_baseline,registers_mod\nset_microphysics,255,153\n"


def test_artifact_status_at_ref(tmp_dir):
    repo = git.Repo.init()
    os.makedirs("results", exist_ok=True)
    # The script ends in a newline, which is the case that matters: read
    # with 'git show' its trailing byte is dropped and its hash never
    # matches what DVC recorded
    files = {
        "scripts/export.py": "print('hi')\n",
        "results/kernels.csv": TABLE,
        "results/intermediate.csv": "a,b\n1,2\n",
    }
    os.makedirs("scripts", exist_ok=True)
    for path, text in files.items():
        with open(path, "w") as f:
            f.write(text)

    def md5(text):
        return hashlib.md5(text.encode()).hexdigest()

    lock = {
        "stages": {
            "make-intermediate": {
                "cmd": "python scripts/make.py",
                "outs": [
                    {
                        "path": "results/intermediate.csv",
                        "md5": md5(files["results/intermediate.csv"]),
                    }
                ],
            },
            "export": {
                "cmd": "python scripts/export.py",
                "deps": [
                    {
                        "path": "scripts/export.py",
                        "md5": md5(files["scripts/export.py"]),
                    },
                    {
                        "path": "results/intermediate.csv",
                        "md5": md5(files["results/intermediate.csv"]),
                    },
                    {"path": "env", "md5": "abc123.dir"},
                ],
                "outs": [
                    {
                        "path": "results/kernels.csv",
                        "md5": md5(files["results/kernels.csv"]),
                    }
                ],
            },
        }
    }
    pipeline = {
        "stages": {
            "export": {"cmd": "python scripts/export.py"},
            "make-intermediate": {"cmd": "python scripts/make.py"},
        }
    }
    with open("dvc.lock", "w") as f:
        calkit.ryaml.dump(lock, f)
    with open("dvc.yaml", "w") as f:
        calkit.ryaml.dump(pipeline, f)
    repo.git.add(all=True)
    repo.git.commit("-m", "Up to date")
    state = calkit.pipeline.artifact_status_at_ref(
        "results/kernels.csv", "HEAD"
    )
    assert state["status"] == "up to date"
    assert state["stages"] == ["export"]
    # The directory hash is the one thing that couldn't be checked
    assert state["unverifiable"] == 1
    # Editing an input without re-running the stage is what stale means
    with open("scripts/export.py", "w") as f:
        f.write("print('bye')\n")
    repo.git.add(all=True)
    repo.git.commit("-m", "Change the script")
    state = calkit.pipeline.artifact_status_at_ref(
        "results/kernels.csv", "HEAD"
    )
    assert state["status"] == "stale"
    assert any("export.py changed" in r for r in state["reasons"])
    # So is redefining the stage, even with every input untouched
    repo.git.checkout("HEAD~1", "--", "scripts/export.py")
    pipeline["stages"]["export"]["cmd"] = "python scripts/export.py --new"
    with open("dvc.yaml", "w") as f:
        calkit.ryaml.dump(pipeline, f)
    repo.git.add(all=True)
    repo.git.commit("-m", "Redefine the stage")
    state = calkit.pipeline.artifact_status_at_ref(
        "results/kernels.csv", "HEAD"
    )
    assert state["status"] == "stale"
    assert any("different command" in r for r in state["reasons"])
    # A table no stage writes isn't the pipeline's to be stale
    state = calkit.pipeline.artifact_status_at_ref(
        "results/intermediate.csv", "HEAD~2"
    )
    assert state["status"] == "up to date"
    state = calkit.pipeline.artifact_status_at_ref("notes.csv", "HEAD")
    assert state["status"] == "not from the pipeline"
    # Part of a file is worked out from the file at that commit
    with open("config.yaml", "w") as f:
        f.write("a: 1\nb: 1\n")
    get_part = calkit.file_parts.read_source(b"a: 1\n", "config.yaml")
    lock["stages"]["part"] = {
        "cmd": "x",
        "deps": [
            {
                "path": calkit.file_parts.get_path("config.yaml", "a"),
                "md5": calkit.file_parts.get_md5(get_part, "a"),
            }
        ],
        "outs": [{"path": "part.csv", "md5": md5("1\n")}],
    }
    with open("dvc.lock", "w") as f:
        calkit.ryaml.dump(lock, f)
    reasons = {
        "a: 1\nb: 2\n": [],
        "a: 2\nb: 2\n": ["part: config.yaml (a) changed after it ran"],
        "b: 2\n": ["part: config.yaml (a) changed after it ran"],
    }
    for text, expected in reasons.items():
        with open("config.yaml", "w") as f:
            f.write(text)
        repo.git.add(all=True)
        repo.git.commit("-m", "Edit the config")
        state = calkit.pipeline.artifact_status_at_ref("part.csv", "HEAD")
        assert state["reasons"] == expected
        assert state["unverifiable"] == 0
    # A path two stages record as an output is current if it matches
    # either of them, since only one of them is its producer here
    pipeline["stages"]["export"]["cmd"] = "python scripts/export.py"
    with open("dvc.yaml", "w") as f:
        calkit.ryaml.dump(pipeline, f)
    lock["stages"]["copy"] = {
        "cmd": "cp results/intermediate.csv results/copy.csv",
        "outs": [{"path": "results/intermediate.csv", "md5": md5("other")}],
    }
    with open("dvc.lock", "w") as f:
        calkit.ryaml.dump(lock, f)
    repo.git.add(all=True)
    repo.git.commit("-m", "Add a second producer")
    state = calkit.pipeline.artifact_status_at_ref(
        "results/kernels.csv", "HEAD"
    )
    assert state["status"] == "up to date"
    # DVC hashing a CRLF checkout of what Git holds with LF, as on Windows,
    # isn't a change
    lock["stages"]["export"]["deps"][0]["md5"] = md5(
        files["scripts/export.py"].replace("\n", "\r\n")
    )
    with open("dvc.lock", "w") as f:
        calkit.ryaml.dump(lock, f)
    repo.git.add(all=True)
    repo.git.commit("-m", "Record a CRLF hash")
    state = calkit.pipeline.artifact_status_at_ref(
        "results/kernels.csv", "HEAD"
    )
    assert state["status"] == "up to date"


def test_read_artifact_at_ref(tmp_dir):
    repo = git.Repo.init()
    os.makedirs("results", exist_ok=True)
    with open("results/kernels.csv", "w") as f:
        f.write(TABLE)
    repo.git.add(all=True)
    repo.git.commit("-m", "Add the table")
    with open("results/kernels.csv", "a") as f:
        f.write("new_kernel,1,1,1.0\n")
    assert calkit.pipeline.read_artifact_at_ref(
        "results/kernels.csv", "HEAD"
    ) == (TABLE.encode())
    # A DVC-tracked table isn't in Git, so it's read from the cache by the
    # hash dvc.lock recorded at that ref
    cached = "a,b\n9,9\n"
    md5 = hashlib.md5(cached.encode()).hexdigest()
    lock = {
        "stages": {
            "export": {
                "cmd": "echo hi",
                "outs": [{"path": "results/big.csv", "md5": md5}],
            }
        }
    }
    with open("dvc.lock", "w") as f:
        calkit.ryaml.dump(lock, f)
    repo.git.add(all=True)
    repo.git.commit("-m", "Track a table with DVC")
    with pytest.raises(FileNotFoundError, match="local"):
        calkit.pipeline.read_artifact_at_ref("results/big.csv", "HEAD")
    obj = os.path.join(".dvc", "cache", "files", "md5", md5[:2])
    os.makedirs(obj, exist_ok=True)
    with open(os.path.join(obj, md5[2:]), "wb") as f:
        f.write(cached.encode())
    assert calkit.pipeline.read_artifact_at_ref("results/big.csv", "HEAD") == (
        cached.encode()
    )
    with pytest.raises(FileNotFoundError, match="neither in Git"):
        calkit.pipeline.read_artifact_at_ref("results/absent.csv", "HEAD")


def test_artifact_status_at_ref_agrees_with_dvc(tmp_dir):
    import git

    repo = git.Repo.init()
    repo.git.config("user.email", "test@example.com")
    repo.git.config("user.name", "Test")
    subprocess.check_call(["calkit", "init"])
    os.makedirs("scripts", exist_ok=True)
    with open("scripts/make.py", "w") as f:
        f.write(
            "with open('results.csv', 'w') as f:\n"
            "    f.write('kernel,registers\\nmicrophysics,255\\n')\n"
        )
    # A stage with its own wdir, whose dvc.lock paths are relative to it,
    # and whose output is in DVC's cache rather than Git
    os.makedirs("analysis", exist_ok=True)
    with open("analysis/make.py", "w") as f:
        f.write("with open('out.csv', 'wb') as f:\n    f.write(b'a\\n1\\n')\n")
    ck_info = {
        "pipeline": {
            "stages": {
                "make": {
                    "kind": "shell-command",
                    "command": "python scripts/make.py",
                    "environment": "_system",
                    "inputs": ["scripts/make.py"],
                    "outputs": [{"path": "results.csv", "storage": "git"}],
                },
                "analyze": {
                    "kind": "shell-command",
                    "command": "python make.py",
                    "environment": "_system",
                    "wdir": "analysis",
                    "inputs": ["make.py"],
                    "outputs": ["out.csv"],
                },
            }
        }
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    subprocess.check_call(["calkit", "run"])
    repo.git.add(all=True)
    repo.git.commit("-m", "Run the pipeline")

    def live():
        return calkit.pipeline.annotate_artifacts(
            [{"path": "results.csv"}], status=True
        )[0]["status"]

    # The reconstruction from dvc.lock has to agree with what DVC says by
    # hashing the working tree, or it isn't measuring staleness
    at_ref = calkit.pipeline.artifact_status_at_ref("results.csv", "HEAD")
    assert live() == "up to date"
    assert at_ref["status"] == "up to date"
    assert at_ref["stages"] == ["make"]
    at_ref = calkit.pipeline.artifact_status_at_ref("analysis/out.csv", "HEAD")
    assert at_ref["status"] == "up to date"
    assert at_ref["stages"] == ["analyze"]
    assert at_ref["unverifiable"] == 0
    assert calkit.pipeline.read_artifact_at_ref(
        "analysis/out.csv", "HEAD"
    ) == (b"a\n1\n")
    # Committing an input edit without re-running is stale either way
    with open("scripts/make.py", "a") as f:
        f.write("# touch\n")
    repo.git.add(all=True)
    repo.git.commit("-m", "Edit the script without rerunning")
    at_ref = calkit.pipeline.artifact_status_at_ref("results.csv", "HEAD")
    assert live() == "stale"
    assert at_ref["status"] == "stale"
    assert any("make.py changed" in r for r in at_ref["reasons"])
    # The earlier commit still reads as it did when it was made
    assert (
        calkit.pipeline.artifact_status_at_ref("results.csv", "HEAD~1")[
            "status"
        ]
        == "up to date"
    )


def test_composed_env_locks_are_stage_deps(tmp_dir):
    import calkit

    with open("pyproject.toml", "w") as f:
        f.write(
            '[project]\nname = "p"\nversion = "0"\n'
            'requires-python = ">=3.10"\ndependencies = []\n'
        )
    stages = calkit.pipeline.to_dvc(
        ck_info={
            "environments": {
                "tex": {"kind": "texlive"},
                "py": {
                    "kind": "uv",
                    "path": "pyproject.toml",
                    "with": ["tex"],
                },
            },
            "pipeline": {
                "stages": {
                    "fig": {
                        "kind": "shell-command",
                        "command": "echo a",
                        "environment": "py",
                        "outputs": ["a.txt"],
                    },
                }
            },
        },
        write=False,
    )
    assert "uv.lock" in stages["fig"]["deps"]
    assert ".calkit/env-locks/tex.json" in stages["fig"]["deps"]
    # As are those of the environments a switch picks from
    stages = calkit.pipeline.to_dvc(
        ck_info={
            "environments": {
                "tex": {"kind": "texlive"},
                "py": {
                    "kind": "uv",
                    "path": "pyproject.toml",
                    "with": ["tex"],
                },
                "sw": {"kind": "switch", "switch": [{"use": "py"}]},
            },
            "pipeline": {
                "stages": {
                    "fig": {
                        "kind": "shell-command",
                        "command": "echo a",
                        "environment": "sw",
                        "outputs": ["a.txt"],
                    },
                }
            },
        },
        write=False,
    )
    assert ".calkit/env-locks/tex.json" in stages["fig"]["deps"]
    # One that can't be composed is reported
    with pytest.raises(ValueError, match="isn't defined"):
        calkit.pipeline.to_dvc(
            ck_info={
                "environments": {
                    "py": {
                        "kind": "uv",
                        "path": "pyproject.toml",
                        "with": ["x"],
                    }
                },
                "pipeline": {
                    "stages": {
                        "fig": {
                            "kind": "shell-command",
                            "command": "echo a",
                            "environment": "py",
                        },
                    }
                },
            },
            write=False,
        )


def test_get_figure_paths_with_origins(tmp_dir):
    ck_info = {
        "pipeline": {
            "stages": {
                "plot": {
                    "kind": "python-script",
                    "script_path": "plot.py",
                    "environment": "_system",
                    "outputs": [
                        "plot.png",
                        {"path": "results/r.json"},
                        "frames/frame-{n}.png",
                    ],
                },
                "export": {
                    "kind": "manual-step",
                    "message": "Export it",
                    "outputs": [{"path": "paper/exported.png"}],
                },
                "paper": {
                    "kind": "latex",
                    "target_path": "paper/main.tex",
                    "outputs": ["paper/main.pdf"],
                },
                "copy": {
                    "kind": "map-paths",
                    "paths": [
                        {
                            "kind": "file-to-file",
                            "src": "plot.png",
                            "dest": "paper/plot.png",
                        }
                    ],
                },
                "fit": {
                    "kind": "jupyter-notebook",
                    "notebook_path": "fit.ipynb",
                    "environment": "py",
                    "wdir": "nbs",
                    "cell_outputs": [
                        {
                            "kind": "value",
                            "cell_id": "a",
                            "variable_name": "k",
                        },
                        {
                            "kind": "figure",
                            "cell_id": "b",
                            "output_path": "figs/fit.pdf",
                        },
                        {
                            "kind": "table",
                            "cell_id": "c",
                            "variable_name": "df",
                            "output_path": "t.tex",
                        },
                    ],
                },
            }
        },
        "publications": [{"path": "paper/main.pdf"}],
        "misc": [
            {"path": "paper/drawn.png", "created_by": [{"name": "Pat"}]},
            {"path": "paper/plot.png", "created_by": [{"name": "Pat"}]},
            {"path": "notes.png"},
            {"path": "data/runs", "created_by": [{"name": "Pat"}]},
        ],
    }
    assert calkit.pipeline.get_figure_paths_with_origins(ck_info) == [
        "plot.png",
        "paper/exported.png",
        "nbs/figs/fit.pdf",
        "paper/drawn.png",
    ]
    # What a notebook's cells are marked to make is the stage's output too
    fit = ck_info["pipeline"]["stages"]["fit"]
    assert calkit.pipeline.get_cell_output_paths(fit) == [
        "nbs/.calkit/notebooks/outputs/fit.ipynb/values.json",
        "nbs/figs/fit.pdf",
        "nbs/t.tex",
    ]
    by_output = calkit.pipeline.stages_by_output(ck_info=ck_info)
    assert by_output["nbs/t.tex"] == ["fit"]
    assert by_output[
        "nbs/.calkit/notebooks/outputs/fit.ipynb/values.json"
    ] == ["fit"]
    # Named for the parameters the pipeline fills in from the project's
    templated = fit | {"parameters": {"t": "{temp}"}}
    assert calkit.pipeline.get_cell_output_paths(
        templated, {"parameters": {"temp": 25}}
    )[0] == ("nbs/.calkit/notebooks/outputs/fit.ipynb/t-25/values.json")
    assert (
        calkit.pipeline.get_cell_output_paths(
            ck_info["pipeline"]["stages"]["plot"]
        )
        == []
    )
    # Listed among the project's figures, after those detected by folder
    subprocess.check_call(["git", "init", "-q"])
    os.makedirs("figures")
    for path in ["figures/a.png", "plot.png", "notes.png"]:
        with open(path, "w") as f:
            f.write("png")
    listed = calkit.pipeline.list_artifacts("figures", ck_info=ck_info)
    assert [f["path"] for f in listed] == [
        "figures/a.png",
        "plot.png",
        "paper/exported.png",
        "nbs/figs/fit.pdf",
        "paper/drawn.png",
    ]


def test_get_lock_stage_for_output():
    from calkit.pipeline import get_lock_stage_for_output

    dvc_lock = {
        "stages": {
            "train": {"outs": [{"path": "model.pkl", "md5": "def"}]},
            "plot": {"outs": [{"path": "figures", "md5": "abc123.dir"}]},
            "file": {"outs": [{"path": "figures/test.png", "md5": "f"}]},
        }
    }
    # An output itself, or a folder it's in, with an exact match winning
    assert get_lock_stage_for_output("model.pkl", dvc_lock) == "train"
    assert get_lock_stage_for_output("figures/sub/a.png", dvc_lock) == "plot"
    assert get_lock_stage_for_output("figures/test.png", dvc_lock) == "file"
    assert get_lock_stage_for_output("other/x.png", dvc_lock) is None
    # dvc.lock keeps entries that are no longer stages, e.g., a bare name
    # from before a stage became a matrix, which only count with nothing
    # current producing the path
    dvc_lock = {
        "stages": {
            "plot": {"outs": [{"path": "figures/a.png"}]},
            "plot@_arg00-9": {"outs": [{"path": "figures/a.png"}]},
            "plot@_arg00": {"outs": [{"path": "figures/a.png"}]},
            "render": {"outs": [{"path": "figures/sub"}]},
            "render@_arg00": {"outs": [{"path": "figures/sub"}]},
            "orphan": {"outs": [{"path": "figures/gone.png"}]},
        }
    }
    current = {"plot@_arg00", "render@_arg00"}
    for path, stage in [
        ("figures/a.png", "plot@_arg00"),
        ("figures/sub/deep.png", "render@_arg00"),
        ("figures/gone.png", "orphan"),
    ]:
        assert (
            get_lock_stage_for_output(path, dvc_lock, valid_stages=current)
            == stage
        )


def test_get_stage_to_add():
    ck_info = {
        "pipeline": {
            "stages": {
                "fit": {
                    "kind": "python-script",
                    "script_path": "fit.py",
                    "environment": "_system",
                    "outputs": ["results/fit.json"],
                },
            }
        }
    }
    stage = {
        "kind": "manual-step",
        "message": "Export it",
        "outputs": ["./figures/Setup Diagram.png"],
    }
    # Named after its first output, with one in Git kept there
    name, added = calkit.pipeline.get_stage_to_add(
        stage, ck_info, is_tracked=lambda path: True
    )
    assert name == "setup-diagram"
    assert added["outputs"] == [
        {"path": "figures/Setup Diagram.png", "storage": "git"}
    ]
    # So does one given as a mapping, e.g., a slide's, unless it says
    slides = {
        "kind": "pptx-export",
        "source_path": "figures/setup.pptx",
        "outputs": [{"path": "paper/setup.png", "slide": 1}],
    }
    _, added = calkit.pipeline.get_stage_to_add(
        slides, ck_info, is_tracked=lambda path: True
    )
    assert added["outputs"] == [
        {"path": "paper/setup.png", "slide": 1, "storage": "git"}
    ]
    _, added = calkit.pipeline.get_stage_to_add(
        slides
        | {
            "outputs": [
                {"path": "paper/setup.png", "slide": 1, "storage": "dvc"}
            ]
        },
        ck_info,
        is_tracked=lambda path: True,
    )
    assert added["outputs"][0]["storage"] == "dvc"
    # A taken name gets a number
    name, _ = calkit.pipeline.get_stage_to_add(stage, ck_info, name="fit")
    assert name == "fit-2"
    for bad, error in [
        ({"outputs": ["results/fit.json"]}, "made by stage 'fit'"),
        ({"outputs": ["../x.png"]}, "Invalid output path"),
        ({"kind": "nope"}, "Invalid stage"),
    ]:
        with pytest.raises(ValueError, match=error):
            calkit.pipeline.get_stage_to_add(stage | bad, ck_info)
    with pytest.raises(ValueError, match="Invalid stage name"):
        calkit.pipeline.get_stage_to_add(stage, ck_info, name="-x")


def test_to_dvc_warns_on_system_env(tmp_dir, capsys):
    # Code that imports packages gets whatever this machine has, but a
    # shell command, MATLAB, or Calkit's own stages are fine there
    ck_info = {
        "environments": {"py": {"kind": "uv", "path": "pyproject.toml"}},
        "pipeline": {
            "stages": {
                "plot": {
                    "kind": "python-script",
                    "script_path": "plot.py",
                    "environment": "_system",
                },
                "fit": {
                    "kind": "r-script",
                    "script_path": "fit.R",
                    "environment": "_system",
                },
                "explore": {
                    "kind": "jupyter-notebook",
                    "notebook_path": "explore.ipynb",
                    "environment": "_system",
                },
                "in-env": {
                    "kind": "python-script",
                    "script_path": "plot.py",
                    "environment": "py",
                },
                "copy": {
                    "kind": "shell-command",
                    "command": "cp a b",
                    "environment": "_system",
                },
                "sim": {
                    "kind": "matlab-script",
                    "script_path": "sim.m",
                    "environment": "_system",
                },
            }
        },
    }
    calkit.pipeline.to_dvc(ck_info=ck_info, write=False)
    out, err = capsys.readouterr()
    assert "_system" not in out
    warned = [
        line.split("'")[1] for line in err.splitlines() if "_system" in line
    ]
    assert warned == ["plot", "fit", "explore"]
    assert "calkit new uv-env" in err
    assert "calkit new renv" in err


def test_find_document_stages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from calkit.pipeline import find_document_stages

    monkeypatch.chdir(tmp_path)
    calkit.save_calkit_info(
        {
            "pipeline": {
                "stages": {
                    "paper": {
                        "kind": "latex",
                        "environment": "tex",
                        "target_path": "paper/main.tex",
                        "output_dir": "build",
                    },
                    "thesis": {
                        "kind": "latex",
                        "environment": "tex",
                        "wdir": "thesis",
                        "target_path": "main.tex",
                    },
                    "pub": {
                        "kind": "quarto",
                        "environment": "py",
                        "target_path": "site/index.qmd",
                    },
                    "nb": {
                        "kind": "jupyter-notebook",
                        "environment": "py",
                        "notebook_path": "nb.ipynb",
                    },
                    "plot": {
                        "kind": "python-script",
                        "environment": "py",
                        "script_path": "plot.py",
                    },
                    "typ": {
                        "kind": "typst",
                        "environment": "_system",
                        "target_path": "notes/notes.typ",
                        "output_path": "build/notes.pdf",
                    },
                    # Its PDF beside it, by default
                    "memo": {
                        "kind": "typst",
                        "environment": "_system",
                        "target_path": "memo.typ",
                    },
                }
            }
        }
    )
    for d in ["paper", "thesis", "site", "build", "elsewhere", "notes"]:
        os.makedirs(d)
    # A document or a latex stage's PDF, from anywhere in the project,
    # under the stage's wdir
    for cwd, path, kinds, inside, expected in [
        (".", "paper/main.tex", None, False, ["paper"]),
        ("paper", "main.tex", None, False, ["paper"]),
        ("paper", "../build/main.pdf", None, False, ["paper"]),
        (".", "thesis/main.tex", None, False, ["thesis"]),
        ("thesis", "main.pdf", None, False, ["thesis"]),
        (".", "main.tex", None, False, []),
        (".", "nb.ipynb", None, False, ["nb"]),
        (".", "nb.ipynb", ["quarto"], False, []),
        ("site", ".", ["quarto"], True, ["pub"]),
        (".", "build", ["latex"], True, []),
        (".", ".", ["quarto", "latex"], True, ["paper", "thesis", "pub"]),
        (".", "plot.py", None, False, []),
        (".", "notes/notes.typ", ["typst"], False, ["typ"]),
        ("build", "notes.pdf", ["typst"], False, ["typ"]),
        (".", "notes", ["typst"], True, ["typ"]),
        (".", "memo.pdf", ["typst"], False, ["memo"]),
        (".", "other.typ", ["typst"], False, []),
    ]:
        monkeypatch.chdir(os.path.join(tmp_path, cwd))
        project_dir, ck_info, found = find_document_stages(
            path, **({"kinds": kinds} if kinds else {}), inside=inside
        )
        assert project_dir is not None
        assert os.path.samefile(project_dir, tmp_path), (cwd, path)
        assert "pipeline" in ck_info
        assert [name for name, _ in found] == expected, (cwd, path)
    # Outside a project there's none
    monkeypatch.chdir(tmp_path)
    os.remove("calkit.yaml")
    assert find_document_stages("paper/main.tex") == (None, {}, [])


def test_get_unmet_run_requirements():
    ck_info = {
        "environments": {
            "docs": {"kind": "system", "requirements": ["pandoc>=3.8"]},
            "fast": {"kind": "system", "requirements": ["julia>=1.10"]},
            "slow": {"kind": "system"},
            "pick": {
                "kind": "switch",
                "switch": [{"use": "fast"}, {"use": "slow"}],
            },
        },
        "pipeline": {
            "stages": {
                "export": {
                    "kind": "shell-command",
                    "command": "echo",
                    "environment": "docs",
                    "requirements": ["libreoffice", "pandoc"],
                },
                "sim": {
                    "kind": "shell-command",
                    "command": "echo",
                    "environment": "pick",
                    "iterate_over": [{"arg_name": "n", "values": [1, 2]}],
                },
                "frozen": {
                    "kind": "shell-command",
                    "command": "echo",
                    "environment": "docs",
                    "frozen": True,
                },
                "old": {
                    "kind": "shell-command",
                    "command": "echo",
                    "environment": "docs",
                },
                "tool": {
                    "kind": "shell-command",
                    "command": "echo",
                    "environment": "_system",
                    "requirements": ["calkit>=0.40"],
                },
                "sim-matlab": {
                    "kind": "shell-command",
                    "command": "matlab -batch sim",
                    "environment": "_system",
                    "requirements": [{"kind": "matlab", "release": "r2025B"}],
                },
            }
        },
    }
    envs = ck_info["environments"]
    stages = ck_info["pipeline"]["stages"]
    # A stage's own requirements and its environments', each once, with
    # those of the option a switch picked
    assert calkit.pipeline.get_stage_requirements(stages["export"], envs) == [
        {"name": "libreoffice", "kind": "app"},
        {"name": "pandoc", "kind": "app"},
        {"name": "pandoc", "kind": "app", "version_spec": ">=3.8"},
    ]
    assert calkit.pipeline.get_stage_requirements(
        stages["sim"], envs, picks={"pick": "fast"}
    ) == [{"name": "julia", "kind": "app", "version_spec": ">=1.10"}]
    assert (
        calkit.pipeline.get_stage_requirements(
            stages["sim"], envs, picks={"pick": "slow"}
        )
        == []
    )
    stage_runs = {
        "export": {
            "environment": "docs",
            "requirements": {
                "apps": {"libreoffice": "25.8.1.1", "pandoc": "3.1"}
            },
        },
        # Judged by the option its run picked
        "sim@1": {
            "environment": {"name": "pick", "switch": "fast"},
            "requirements": {"apps": {"julia": "1.9.4"}},
        },
        "sim@2": {
            "environment": {"name": "pick", "switch": "slow"},
            "requirements": {},
        },
        "frozen": {"requirements": {"apps": {"pandoc": "3.1"}}},
        # From before runs recorded what they found
        "old": {"environment": "docs"},
        # Calkit is judged by the version every run records
        "tool": {"environment": "_system", "calkit_version": "0.39.2"},
        # MATLAB by the release its run found
        "sim-matlab": {"requirements": {"matlab": {"release": "R2024b"}}},
        # No longer in the pipeline
        "gone": {"requirements": {"apps": {"pandoc": "3.1"}}},
    }
    assert calkit.pipeline.get_unmet_run_requirements(ck_info, stage_runs) == {
        "export": ["pandoc 3.1 (needs >=3.8)"],
        "sim@1": ["julia 1.9.4 (needs >=1.10)"],
        "tool": ["calkit 0.39.2 (needs >=0.40)"],
        "sim-matlab": ["MATLAB R2024b (needs R2025b)"],
    }
    stage_runs["tool"]["calkit_version"] = "0.40.1.dev3"
    stage_runs["sim-matlab"]["requirements"]["matlab"]["release"] = "R2025b"
    # Any version in the range will do, and one that can't be read isn't
    # judged
    stage_runs["export"]["requirements"]["apps"]["pandoc"] = "3.14"
    stage_runs["sim@1"]["requirements"]["apps"]["julia"] = "found"
    assert (
        calkit.pipeline.get_unmet_run_requirements(ck_info, stage_runs) == {}
    )
    # As is any MATLAB release allowed
    matlab_req = ck_info["pipeline"]["stages"]["sim-matlab"]["requirements"][0]
    matlab_req["release"] = ">=R2025a,<R2026a"
    assert (
        calkit.pipeline.get_unmet_run_requirements(ck_info, stage_runs) == {}
    )
    matlab_req["release"] = ["R2024a", ">=R2026a"]
    assert calkit.pipeline.get_unmet_run_requirements(ck_info, stage_runs) == {
        "sim-matlab": ["MATLAB R2025b (needs R2024a or >=R2026a)"]
    }
    # An item is judged by its own values, however its stage compiles, and
    # detecting inputs isn't by what running the stage needs
    for detect_inputs, run_name in [
        (False, "each@pandoc"),
        (True, "each[pandoc]"),
    ]:
        each = {
            "kind": "shell-command",
            "command": "echo",
            "environment": "_system",
            "requirements": ["{app}>=3.8"],
            "iterate_over": [{"arg_name": "app", "values": ["pandoc", "git"]}],
            "detect_inputs": detect_inputs,
        }
        assert calkit.pipeline.get_unmet_run_requirements(
            {"pipeline": {"stages": {"each": each}}},
            {
                run_name: {"requirements": {"apps": {"pandoc": "3.1"}}},
                "each/detect-inputs": {"calkit_version": "0.40.0"},
            },
        ) == {run_name: ["pandoc 3.1 (needs >=3.8)"]}
    # Status shows them as a reason, making the outputs stale
    stale = calkit.pipeline.StaleStage.from_status_data(
        [{"unmet requirements": ["pandoc 3.1 (needs >=3.8)"]}],
        configured_outputs=["out.docx"],
    )
    assert stale.unmet_requirements == ["pandoc 3.1 (needs >=3.8)"]
    assert stale.stale_outputs == ["out.docx"]
    status = calkit.pipeline.PipelineStatus(
        has_pipeline=True, stale_stages={"export": stale}
    )
    assert status.is_stale
    assert status.stale_stage_names == ["export"]


def test_fold_generated_stale_stages(tmp_dir):
    from calkit.pipeline import StaleStage, fold_generated_stale_stages

    # Generated stages are named for their stage, and an item's for its item
    parse = calkit.pipeline.parse_generated_stage_name
    shown = calkit.pipeline.get_shown_stage_name
    for name, parsed, shown_name in [
        ("fit", None, "fit"),
        ("fit@a", None, "fit@a"),
        ("doc.md/fig", None, "doc.md/fig"),
        ("fit/detect-inputs", ("fit", None), "fit"),
        ("doc.md/fig/detect-inputs", ("doc.md/fig", None), "doc.md/fig"),
        ("fit[a b]", ("fit", "a b"), "fit@a b"),
        ("fit[x/y[1]]", ("fit", "x/y[1]"), "fit@x/y[1]"),
        ("sub:fit[c]", ("sub:fit", "c"), "sub:fit@c"),
        (
            "sub/dvc.yaml:fit/detect-inputs",
            ("sub/dvc.yaml:fit", None),
            "sub/dvc.yaml:fit",
        ),
        ("/detect-inputs", None, "/detect-inputs"),
        ("[a]", None, "[a]"),
        ("fit[]", None, "fit[]"),
        # Items of DVC's own iterated stages, whatever their values end with
        ("fit@T[K]", None, "fit@T[K]"),
        ("sub:fit@T[K]", None, "sub:fit@T[K]"),
        ("fit@a/detect-inputs", None, "fit@a/detect-inputs"),
    ]:
        assert parse(name) == parsed, name
        assert shown(name) == shown_name, name
    assert calkit.pipeline.get_calkit_stage_name("fit[a]") == "fit"
    assert calkit.pipeline.get_calkit_stage_name("fit/detect-inputs") == "fit"
    assert calkit.pipeline.get_item_stage_name("fit", "a b") == "fit[a b]"
    # DVC's stages are found from the names they're shown as
    dvc_names = ["fit/detect-inputs", "fit[a]", "fit[b]", "m@a", "s:fit[a]"]
    for name, found in [
        ("fit", ["fit[a]", "fit[b]"]),
        ("fit@a", ["fit[a]"]),
        ("fit[a]", ["fit[a]"]),
        ("fit@c", []),
        ("m@a", ["m@a"]),
        ("m", []),
        ("s:fit", ["s:fit[a]"]),
    ]:
        assert calkit.pipeline.find_dvc_stage_names(name, dvc_names) == found
    stage = {
        "kind": "python-script",
        "script_path": "run.py",
        "detect_inputs": True,
        "iterate_over": [{"arg_name": "case", "values": ["a b", "c"]}],
    }
    ck_infos: dict = {
        None: {"pipeline": {"stages": {"fit": stage, "one": {}}}},
        "sub": {"pipeline": {"stages": {"fit": stage}}},
    }
    for sp in (".", "sub"):
        os.makedirs(f"{sp}/.calkit/detected-inputs/fit", exist_ok=True)
        for name, found in (("a b", ["mod_a.py"]), ("c", ["mod_c.py"])):
            path = f"{sp}/.calkit/detected-inputs/fit/{name}.json"
            with open(path, "w") as f:
                json.dump({"inputs": found}, f)

    def fold(stale: dict) -> dict:
        folded = fold_generated_stale_stages(
            {k: StaleStage(**v) for k, v in stale.items()}, ck_infos
        )
        return {
            k: v.model_dump(exclude_defaults=True) for k, v in folded.items()
        }

    # A detection stage's change goes to the items reading it, without its
    # own outputs
    detected = {
        "modified_inputs": ["mod_c.py"],
        "stale_outputs": [".calkit/detected-inputs/fit/c.json"],
    }
    assert fold({"fit/detect-inputs": detected}) == {
        "fit@c": {"modified_inputs": ["mod_c.py"]}
    }
    # Or every item when none reads it, e.g., the script itself, and an
    # item's own stage is the item, without what detection wrote
    assert fold(
        {
            "fit/detect-inputs": {"modified_inputs": ["run.py"]},
            "fit[c]": {
                "modified_inputs": [
                    "run.py",
                    ".calkit/detected-inputs/fit/c.json",
                ],
                "modified_command": True,
            },
        }
    ) == {
        "fit@c": {"modified_inputs": ["run.py"], "modified_command": True},
        "fit@a b": {"modified_inputs": ["run.py"]},
    }
    # One for a stage not iterated goes to the stage, and detection's
    # changed command isn't the stage's
    assert fold(
        {
            "one/detect-inputs": {
                "modified_inputs": ["lib.py"],
                "modified_command": True,
            },
            "one": {"modified_outputs": ["out.txt"]},
        }
    ) == {
        "one": {"modified_outputs": ["out.txt"], "modified_inputs": ["lib.py"]}
    }
    # In a subproject, whose paths are shown from this project
    assert fold(
        {"sub:fit/detect-inputs": {"modified_inputs": ["sub/mod_a.py"]}}
    ) == {"sub:fit@a b": {"modified_inputs": ["sub/mod_a.py"]}}
    # Or to the item that was missing one that's there now
    with open(".calkit/detected-inputs/fit/c.json", "w") as f:
        json.dump({"inputs": [], "missing": ["new.csv"]}, f)
    changed = {"fit/detect-inputs": {"modified_command": True}}
    assert set(fold(changed)) == {"fit@a b", "fit@c"}
    with open("new.csv", "w") as f:
        f.write("")
    assert set(fold(changed)) == {"fit@c"}


def test_expand_found_paths(tmp_dir):
    expand = calkit.pipeline.expand_found_paths
    ck_info = {
        "environments": {"ml": {"kind": "matlab", "release": "R2025b"}},
        "pipeline": {
            "stages": {
                "sim": {
                    "kind": "matlab-command",
                    "command": "run_sim",
                    "environment": "ml",
                    "detect_inputs": True,
                    "inputs": ["config.json", "src/a.m"],
                },
            }
        },
    }
    # None detected yet: the file it's written to is an output, and
    # detection depends on the environment's paths
    expanded = expand(ck_info)
    stages = expanded["pipeline"]["stages"]
    assert list(stages) == ["sim/detect-inputs", "sim"]
    detect = stages["sim/detect-inputs"]
    assert detect["kind"] == "command"
    assert detect["command"].startswith(
        "calkit detect stage-inputs sim --key "
    )
    assert detect["inputs"] == [".calkit/env-locks/ml.json"]
    assert detect["outputs"] == [
        {"path": ".calkit/detected-inputs/sim.json", "storage": "git"}
    ]
    assert stages["sim"]["inputs"] == [
        "config.json",
        "src/a.m",
        ".calkit/detected-inputs/sim.json",
    ]
    # The input isn't modified, and expanding again is a name collision
    assert "sim/detect-inputs" not in ck_info["pipeline"]["stages"]
    with pytest.raises(ValueError, match="'sim/detect-inputs', which already"):
        expand(expanded)
    # What was detected last time is depended on by both, each once
    os.makedirs(".calkit/detected-inputs")
    os.makedirs("src")
    for fname in ["a.m", "b.m", "gone.m", "a.py", "b.py"]:
        with open(os.path.join("src", fname), "w") as f:
            f.write("")
    with open("lib.py", "w") as f:
        f.write("")
    with open(".calkit/detected-inputs/sim.json", "w") as f:
        json.dump({"inputs": ["src/a.m", "src/b.m", "src/gone.m"]}, f)
    # One that's gone is left out, so detection isn't stuck waiting for it,
    # unless a stage makes it, which may not have run yet
    os.remove("src/gone.m")
    stages = expand(ck_info)["pipeline"]["stages"]
    assert list(stages) == ["sim/detect-inputs", "sim"]
    assert stages["sim/detect-inputs"]["inputs"] == [
        ".calkit/env-locks/ml.json",
        "src/a.m",
        "src/b.m",
    ]
    assert stages["sim"]["inputs"][-2:] == [
        ".calkit/detected-inputs/sim.json",
        "src/b.m",
    ]
    # It being gone detects again, which DVC wouldn't for a missing input
    assert stages["sim/detect-inputs"]["command"] != detect["command"]
    # One written by hand isn't added again, however it's written
    dotted = json.loads(json.dumps(ck_info))
    dotted["pipeline"]["stages"]["sim"]["inputs"] = ["./src/b.m"]
    assert expand(dotted)["pipeline"]["stages"]["sim"]["inputs"] == [
        "./src/b.m",
        ".calkit/detected-inputs/sim.json",
        "src/a.m",
    ]
    made = json.loads(json.dumps(ck_info))
    made["pipeline"]["stages"]["gen"] = {
        "kind": "command",
        "command": "make-gone",
        "outputs": ["src/gone.m"],
    }
    made_stages = expand(made)["pipeline"]["stages"]
    assert made_stages["sim/detect-inputs"]["inputs"][-1] == "src/gone.m"
    assert made_stages["sim/detect-inputs"]["command"] == detect["command"]
    assert made_stages["sim"]["inputs"][-1] == "src/gone.m"
    # Or a subproject's does, or it's kept with DVC and only needs pulling
    with open("src/gone.m.dvc", "w") as f:
        f.write("outs:\n- path: gone.m\n")
    assert expand(ck_info)["pipeline"]["stages"]["sim"]["inputs"][-1] == (
        "src/gone.m"
    )
    os.remove("src/gone.m.dvc")
    os.makedirs("src/calkit-sub")
    with open("src/calkit-sub/calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {"pipeline": {"stages": {"gen": {"outputs": ["../gone.m"]}}}}, f
        )
    in_sub = ck_info | {"subprojects": [{"path": "src/calkit-sub"}]}
    assert expand(in_sub)["pipeline"]["stages"]["sim"]["inputs"][-1] == (
        "src/gone.m"
    )
    shutil.rmtree("src/calkit-sub")
    # One missing when detection ran detects again once it's there
    with open(".calkit/detected-inputs/sim.json", "w") as f:
        json.dump({"inputs": [], "missing": ["src/gone.m"]}, f)
    missing = expand(ck_info)["pipeline"]["stages"]
    assert missing["sim/detect-inputs"]["command"] == detect["command"]
    assert "src/gone.m" not in missing["sim"]["inputs"]
    with open("src/gone.m", "w") as f:
        f.write("")
    appeared = expand(ck_info)["pipeline"]["stages"]
    assert appeared["sim/detect-inputs"]["command"] != detect["command"]
    os.remove("src/gone.m")
    # A frozen stage's detection is frozen too, or left out if it never ran
    frozen = json.loads(json.dumps(ck_info))
    frozen["pipeline"]["stages"]["sim"]["frozen"] = True
    assert expand(frozen)["pipeline"]["stages"]["sim/detect-inputs"]["frozen"]
    os.remove(".calkit/detected-inputs/sim.json")
    assert list(expand(frozen)["pipeline"]["stages"]) == ["sim"]
    # Detection reruns when what it runs changes, or the paths it runs with
    for change in [
        {"command": "run_sim(2)"},
        {"matlab_path": "lib"},
        {"env_add_path": "ignore"},
    ]:
        changed = expand(
            {
                "environments": ck_info["environments"],
                "pipeline": {
                    "stages": {
                        "sim": ck_info["pipeline"]["stages"]["sim"] | change
                    }
                },
            }
        )
        assert (
            changed["pipeline"]["stages"]["sim/detect-inputs"]["command"]
            != stages["sim/detect-inputs"]["command"]
        )
    # A stage's paths are relative to its folder, which detection runs in
    # too, with what it found written there
    os.makedirs("analysis/.calkit/detected-inputs")
    with open("analysis/helper.py", "w") as f:
        f.write("")
    with open("analysis/.calkit/detected-inputs/run.json", "w") as f:
        json.dump({"inputs": ["helper.py", "../lib.py", "nope.py"]}, f)
    in_wdir = expand(
        {
            "environments": ck_info["environments"],
            "pipeline": {
                "stages": {
                    "run": {
                        "kind": "matlab-script",
                        "script_path": "run.m",
                        "wdir": "analysis",
                        "environment": "ml",
                        "detect_inputs": True,
                    }
                }
            },
        }
    )["pipeline"]["stages"]
    assert in_wdir["run/detect-inputs"]["wdir"] == "analysis"
    assert in_wdir["run/detect-inputs"]["inputs"] == [
        "run.m",
        "../.calkit/env-locks/ml.json",
        "helper.py",
        "../lib.py",
    ]
    assert in_wdir["run"]["inputs"] == [
        ".calkit/detected-inputs/run.json",
        "helper.py",
        "../lib.py",
    ]
    # Or from files named, which detection depends on
    several = expand(
        {
            "pipeline": {
                "stages": {
                    "post": {
                        "kind": "shell-command",
                        "command": "./mymatlab post",
                        "detect_inputs": ["src/base.m", "src/post.m"],
                    }
                }
            }
        }
    )
    post_detect = several["pipeline"]["stages"]["post/detect-inputs"]
    assert post_detect["inputs"] == ["src/base.m", "src/post.m"]
    # An iterated stage's items are each detected into a file of their own
    # and compile to stages of their own, each depending on its file and
    # what's in it, with what any found depended on by detection
    os.makedirs(".calkit/detected-inputs/fit")
    with open(".calkit/detected-inputs/fit/a-1.json", "w") as f:
        json.dump({"inputs": ["lib.py"]}, f)
    iterated = expand(
        {
            "parameters": {"models": ["a", "b"]},
            "pipeline": {
                "stages": {
                    "fit": {
                        "kind": "python-script",
                        "script_path": "src/{model}.py",
                        "detect_inputs": True,
                        "inputs": ["data.csv"],
                        "iterate_over": [
                            {
                                "arg_name": "model",
                                "values": [{"parameter": "models"}],
                            },
                            {"arg_name": "seed", "values": [1]},
                        ],
                    }
                }
            },
        }
    )
    fit_stages = iterated["pipeline"]["stages"]
    assert list(fit_stages) == ["fit/detect-inputs", "fit[a-1]", "fit[b-1]"]
    assert fit_stages["fit/detect-inputs"]["inputs"] == [
        "src/a.py",
        "src/b.py",
        "lib.py",
    ]
    assert [o["path"] for o in fit_stages["fit/detect-inputs"]["outputs"]] == [
        ".calkit/detected-inputs/fit/a-1.json",
        ".calkit/detected-inputs/fit/b-1.json",
    ]
    assert fit_stages["fit[a-1]"]["script_path"] == "src/a.py"
    assert "iterate_over" not in fit_stages["fit[a-1]"]
    assert fit_stages["fit[a-1]"]["inputs"] == [
        "data.csv",
        ".calkit/detected-inputs/fit/a-1.json",
        "lib.py",
    ]
    assert fit_stages["fit[b-1]"]["inputs"] == [
        "data.csv",
        ".calkit/detected-inputs/fit/b-1.json",
    ]
    # Each item has its own file, though its values start or are spelled
    # alike
    for values, names in [
        (
            [{"site": "A", "n": 1}, {"site": "A", "n": 2}],
            ["_arg00", "_arg01"],
        ),
        (["B", "b", "c"], ["B-df7e70e5", "b-3e23e816", "c"]),
    ]:
        units = calkit.pipeline.get_detect_units(
            "fit",
            {
                "command": "run {row}",
                "iterate_over": [{"arg_name": "row", "values": values}],
            },
        )
        assert list(units) == [
            f".calkit/detected-inputs/fit/{name}.json" for name in names
        ]
    # Inputs and outputs listed in files are the stage's own, with the
    # files, written as they would be in the stage
    os.makedirs("cases/a")
    os.makedirs("cases/b")
    with open("cases/a/inputs.json", "w") as f:
        json.dump(["data-a.csv", {"path": "shared.csv"}], f)
    with open("cases/b/inputs.json", "w") as f:
        json.dump(["data-b.csv"], f)
    with open("cases/a/outputs.yaml", "w") as f:
        f.write("- figs/a.png\n- path: tables/a.csv\n  storage: git\n")
    with open("cases/b/outputs.yaml", "w") as f:
        f.write("")
    with open("cases/more.txt", "w") as f:
        f.write("shared.csv\n\ndata-b.csv\n")

    def list_file(path: str) -> dict:
        return {"kind": "list-file", "path": path}

    listed = expand(
        {
            "pipeline": {
                "stages": {
                    "one": {
                        "kind": "command",
                        "command": "run a",
                        "inputs": [
                            "data-a.csv",
                            list_file("cases/a/inputs.json"),
                        ],
                        "outputs": [
                            "results/a.json",
                            list_file("cases/a/outputs.yaml"),
                        ],
                    },
                    "two": {
                        "kind": "command",
                        "command": "run",
                        "inputs": [list_file("more.txt")],
                        "wdir": "cases",
                    },
                }
            }
        }
    )
    assert list(listed["pipeline"]["stages"]) == ["one", "two"]
    assert listed["pipeline"]["stages"]["one"]["inputs"] == [
        "data-a.csv",
        list_file("cases/a/inputs.json"),
        "cases/a/inputs.json",
        "cases/a/outputs.yaml",
        "shared.csv",
    ]
    assert listed["pipeline"]["stages"]["one"]["outputs"] == [
        "results/a.json",
        list_file("cases/a/outputs.yaml"),
        "figs/a.png",
        {"path": "tables/a.csv", "storage": "git"},
    ]
    assert listed["pipeline"]["stages"]["two"]["inputs"] == [
        list_file("more.txt"),
        "more.txt",
        "shared.csv",
        "data-b.csv",
    ]
    # An iterated stage's items can have different ones, which a DVC matrix
    # can't give them, so each compiles to a stage of its own
    each = {
        "kind": "command",
        "command": "run {case}",
        "iterate_over": [{"arg_name": "case", "values": ["a", "b"]}],
        "inputs": [list_file("cases/{case}/inputs.json")],
        "outputs": [
            "results/{case}.json",
            list_file("cases/{case}/outputs.yaml"),
        ],
    }
    listed_stages = expand({"pipeline": {"stages": {"each": each}}})[
        "pipeline"
    ]["stages"]
    assert listed_stages == {
        "each[a]": {
            "kind": "command",
            "command": "run a",
            "inputs": [
                list_file("cases/a/inputs.json"),
                "cases/a/inputs.json",
                "cases/a/outputs.yaml",
                "data-a.csv",
                "shared.csv",
            ],
            "outputs": [
                "results/a.json",
                list_file("cases/a/outputs.yaml"),
                "figs/a.png",
                {"path": "tables/a.csv", "storage": "git"},
            ],
        },
        "each[b]": {
            "kind": "command",
            "command": "run b",
            "inputs": [
                list_file("cases/b/inputs.json"),
                "cases/b/inputs.json",
                "cases/b/outputs.yaml",
                "data-b.csv",
            ],
            "outputs": ["results/b.json", list_file("cases/b/outputs.yaml")],
        },
    }
    # What a file lists another stage can read before it's made
    assert "figs/a.png" in calkit.pipeline.get_made_paths(
        {"pipeline": {"stages": {"each": each}}}
    )
    # A stage taking the stage's outputs takes the listed ones too, and can
    # take one item's, named as it is to run it
    takers = {
        name: {
            "kind": "command",
            "command": "echo",
            "environment": "_system",
            "inputs": [{"from_stage_outputs": source}],
        }
        for name, source in [
            ("take-all", "each"),
            ("take-a", "each@a"),
            ("take-b", "each@b"),
        ]
    }
    run_each = each | {"environment": "_system"}
    taken = calkit.pipeline.to_dvc(
        ck_info={"pipeline": {"stages": {"each": run_each} | takers}}
    )
    assert taken["take-all"]["deps"] == [
        "results/a.json",
        "figs/a.png",
        "tables/a.csv",
        "results/b.json",
    ]
    assert taken["take-a"]["deps"] == [
        "results/a.json",
        "figs/a.png",
        "tables/a.csv",
    ]
    assert taken["take-b"]["deps"] == ["results/b.json"]
    for source, match in [
        ("each@c", "stage 'each' has no item 'c'"),
        ("none", "'none', which isn't a stage"),
    ]:
        takers["take-a"]["inputs"] = [{"from_stage_outputs": source}]
        with pytest.raises(ValueError, match=match):
            calkit.pipeline.to_dvc(
                ck_info={"pipeline": {"stages": {"each": run_each} | takers}}
            )
    # An iterated stage's items can each take the one with their own values,
    # which a matrix can't, whether or not they find anything else, and be
    # taken from the same way
    chain: dict[str, dict] = {
        "first": {
            "kind": "command",
            "command": "first {case}",
            "environment": "_system",
            "iterate_over": each["iterate_over"],
            "outputs": ["first/{case}.txt"],
        },
        "each": run_each,
    }
    for name, inputs in [
        ("next", ["first@{case}", "each@{case}"]),
        ("last", ["next@{case}"]),
    ]:
        chain[name] = {
            "kind": "command",
            "command": name + " {case}",
            "environment": "_system",
            "iterate_over": each["iterate_over"],
            "inputs": [{"from_stage_outputs": i} for i in inputs],
            "outputs": [name + "/{case}.txt"],
        }
    chained = calkit.pipeline.to_dvc(ck_info={"pipeline": {"stages": chain}})
    assert "matrix" in chained["first"]
    assert chained["next[a]"]["deps"] == [
        "first/a.txt",
        "results/a.json",
        "figs/a.png",
        "tables/a.csv",
    ]
    assert chained["next[b]"]["deps"] == ["first/b.txt", "results/b.json"]
    assert chained["last[a]"]["deps"] == ["next/a.txt"]
    assert chained["last[b]"]["deps"] == ["next/b.txt"]
    chain["last"]["inputs"] = [{"from_stage_outputs": "next"}]
    chained = calkit.pipeline.to_dvc(ck_info={"pipeline": {"stages": chain}})
    assert "matrix" in chained["last"]
    assert chained["last"]["deps"] == ["next/a.txt", "next/b.txt"]
    # An item of a matrix is only taken by a name no other has
    same = {
        "kind": "command",
        "command": "run {a} {b}",
        "environment": "_system",
        "iterate_over": [
            {"arg_name": "a", "values": ["x", "x-1"]},
            {"arg_name": "b", "values": ["1-2", 2]},
        ],
        "outputs": ["out-{a}/{b}.txt"],
    }
    take = takers["take-a"] | {
        "inputs": [{"from_stage_outputs": "same@x-1-2"}]
    }
    with pytest.raises(ValueError, match="more than one item of stage 'same'"):
        calkit.pipeline.to_dvc(
            ck_info={"pipeline": {"stages": {"same": same, "take": take}}}
        )
    # Rows of named values and items left out are followed too
    rows = run_each | {
        "command": "run {case} {case.scale} {n}",
        "iterate_over": [
            {
                "arg_name": "case",
                "values": [
                    {"name": "a", "scale": 1.5},
                    {"name": "b", "scale": 2},
                ],
            },
            {
                "arg_name": "n",
                "values": [1, 2],
                "exclude": [{"case": "b", "n": 1}],
            },
        ],
        "outputs": [
            "results/{case}-{n}.json",
            list_file("cases/{case}/outputs.yaml"),
        ],
    }
    take = takers["take-a"] | {"inputs": [{"from_stage_outputs": "rows@a-2"}]}
    rows_dvc = calkit.pipeline.to_dvc(
        ck_info={"pipeline": {"stages": {"rows": rows, "take": take}}}
    )
    assert [n for n in rows_dvc if n.startswith("rows")] == [
        "rows[a-1]",
        "rows[a-2]",
        "rows[b-2]",
    ]
    assert "run a 1.5 2" in rows_dvc["rows[a-2]"]["cmd"]
    assert rows_dvc["take"]["deps"] == [
        "results/a-2.json",
        "figs/a.png",
        "tables/a.csv",
    ]
    # Detected inputs another stage makes are waited on by the item, not
    # detection, and none the stage makes itself are its inputs
    os.makedirs(".calkit/detected-inputs/each")
    for case, found in [
        (
            "a",
            [
                "data-a.csv",
                "interim/a.csv",
                "shared.csv",
                "results/a.json",
                "figs/a.png",
            ],
        ),
        ("b", ["data-b.csv"]),
    ]:
        with open(f".calkit/detected-inputs/each/{case}.json", "w") as f:
            json.dump({"inputs": found}, f)
    for fname in ["data-a.csv", "data-b.csv", "shared.csv"]:
        with open(fname, "w") as f:
            f.write("")
    prep = {"kind": "command", "command": "prep", "outputs": ["interim/"]}
    detecting = each | {"kind": "shell-command", "detect_inputs": True}
    made_stages = expand(
        {"pipeline": {"stages": {"prep": prep, "each": detecting}}}
    )["pipeline"]["stages"]
    assert list(made_stages) == [
        "prep",
        "each/detect-inputs",
        "each[a]",
        "each[b]",
    ]
    assert made_stages["each/detect-inputs"]["inputs"] == [
        "data-a.csv",
        "shared.csv",
        "data-b.csv",
    ]
    assert made_stages["each[a]"]["inputs"] == [
        list_file("cases/a/inputs.json"),
        "cases/a/inputs.json",
        "cases/a/outputs.yaml",
        "data-a.csv",
        "shared.csv",
        ".calkit/detected-inputs/each/a.json",
        "interim/a.csv",
    ]
    # A list that isn't one, or isn't there, is said, as are stage names
    # that would collide or not be told apart from their items'
    with open("cases/bad.json", "w") as f:
        json.dump({"inputs": ["x"]}, f)
    for stages, message in [
        (
            {"s": {"inputs": [list_file("cases/bad.json")]}},
            "must hold a list of paths",
        ),
        (
            {"s": {"inputs": [list_file("cases/a/inputs.csv")]}},
            "since its extension isn't one of .json",
        ),
        (
            {"s": {"outputs": [list_file("cases/none.json")]}},
            "which doesn't exist",
        ),
        (
            {"s": {"detect_inputs": ["p.tex"]}},
            "since its extension isn't one of",
        ),
        (
            {
                "s": each
                | {"iterate_over": [{"arg_name": "case", "values": ["a:b"]}]}
            },
            "since its name has ':' or '@'",
        ),
        (
            {"s": each, "s[a]": {}},
            "compiles to a stage named 's\\[a\\]', which already exists",
        ),
    ]:
        with pytest.raises(ValueError, match=message):
            expand(
                {
                    "pipeline": {
                        "stages": {
                            name: {"kind": "command", "command": "x"} | stage
                            for name, stage in stages.items()
                        }
                    }
                }
            )
    # A kind that can't detect its inputs is said when compiling
    with pytest.raises(Exception, match="detect_inputs"):
        calkit.pipeline.to_dvc(
            ck_info={
                "pipeline": {
                    "stages": {
                        "s": {
                            "kind": "latex",
                            "target_path": "p.tex",
                            "detect_inputs": True,
                        }
                    }
                }
            }
        )


def test_file_part_inputs(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    get_path = calkit.file_parts.get_path
    os.makedirs("code")
    with open("config.yaml", "w") as f:
        f.write("turbine: {tilt: 6}\ncases: {a: 1, b: 2}\nplot: {dpi: 100}\n")
    with open("code/helpers.py", "w") as f:
        f.write("SCALE = 2\ndef load():\n    return SCALE\nOTHER = 1\n")
    gain = "% calkit fragment name=gain\ngain = {};\n% /calkit fragment\n"
    with open("code/run.m", "w") as f:
        f.write("% Run\ntilt = 6;\nyaw = 0;\n" + gain.format(1))
    for case in ["a", "b"]:
        with open(f"code/{case}.json", "w") as f:
            f.write('{"u": 1}')
    ck_info = {
        "parameters": {"dt": 0.1, "unused": 1},
        "pipeline": {
            "stages": {
                "sim": {
                    "kind": "shell-command",
                    "command": "echo {case} > {case}.txt",
                    "environment": "_system",
                    "wdir": "code",
                    "iterate_over": [
                        {"arg_name": "case", "values": ["a", "b"]}
                    ],
                    "inputs": [
                        {
                            "kind": "file-part",
                            "path": "../config.yaml",
                            "key": ["turbine.tilt", "cases.{case}"],
                        },
                        {
                            "kind": "python-object",
                            "path": "helpers.py",
                            "name": "load",
                        },
                        {"kind": "file-part", "path": "{case}.json"},
                        {"kind": "file-part", "path": "run.m", "lines": 2},
                        {"kind": "fragment", "path": "run.m", "name": "gain"},
                        {
                            "kind": "file-part",
                            "path": "../calkit.yaml",
                            "key": "parameters.dt",
                        },
                    ],
                    "outputs": [{"path": "{case}.txt", "storage": "git"}],
                },
                "make-config": {
                    "kind": "shell-command",
                    "command": "echo 'a: 1' > made.yaml",
                    "environment": "_system",
                    "outputs": [{"path": "made.yaml", "storage": "git"}],
                },
                "use-made": {
                    "kind": "shell-command",
                    "command": "cp made.yaml used.yaml",
                    "environment": "_system",
                    "inputs": [
                        {"kind": "file-part", "path": "made.yaml", "key": "a"}
                    ],
                    "outputs": [{"path": "used.yaml", "storage": "git"}],
                },
            }
        },
    }

    def write_ck_info() -> None:
        with open("calkit.yaml", "w") as f:
            calkit.ryaml.dump(ck_info, f)

    def get_stale() -> dict[str, list[str]]:
        status = calkit.pipeline.get_status()
        assert status.errors == []
        return {
            name: calkit.file_parts.describe(stage.modified_inputs)
            for name, stage in status.stale_stages.items()
        }

    write_ck_info()
    subprocess.check_call(["calkit", "run"])
    with open("dvc.yaml") as f:
        stages = calkit.ryaml.load(f)["stages"]
    assert set(stages["sim"]["deps"]) == {
        "../" + get_path("config.yaml", "turbine.tilt"),
        "../"
        + get_path("config.yaml", "cases.").replace(
            ".json", "${item.case}.json"
        ),
        "../" + get_path("code/helpers.py", "load"),
        "../" + get_path("code/X.json", "*").replace("X", "${item.case}"),
        "../" + get_path("calkit.yaml", "*key:parameters.dt"),
        "../" + get_path("code/run.m", "*lines:2"),
        "../" + get_path("code/run.m", "*fragment:gain"),
    }
    # One another stage makes is depended on whole, since it's made later
    assert stages["use-made"]["deps"] == ["made.yaml"]
    assert get_stale() == {}
    # Comments, formatting, and parts no stage uses don't matter
    with open("config.yaml", "w") as f:
        f.write(
            "# Settings\nturbine:\n  tilt: 6 # deg\n"
            "cases:\n  a: 1\n  b: 2\nplot: {dpi: 300}\n"
        )
    with open("code/helpers.py", "w") as f:
        f.write(
            "OTHER = 2\nSCALE = 2  # m\n\n\ndef load():\n"
            '    """Load it."""\n    return SCALE\n'
        )
    with open("code/run.m", "w") as f:
        f.write("% Run it\ntilt = 6;\nyaw = 5;\n% New\n\n" + gain.format(1))
    ck_info["parameters"]["unused"] = 2
    write_ck_info()
    assert get_stale() == {}
    # One item's part only matters to that item
    with open("config.yaml", "w") as f:
        f.write("turbine: {tilt: 6}\ncases: {a: 1, b: 3}\n")
    assert get_stale() == {"sim@b": ["config.yaml (cases.b)"]}
    # What's shared, and what a function uses, matters to all of them
    with open("config.yaml", "w") as f:
        f.write("turbine: {tilt: 0}\ncases: {a: 1, b: 2}\n")
    with open("code/helpers.py", "w") as f:
        f.write("SCALE = 3\ndef load():\n    return SCALE\n")
    with open("code/run.m", "w") as f:
        f.write("% Run it\ntilt = 0;\nyaw = 5;\n" + gain.format(2))
    ck_info["parameters"]["dt"] = 0.2
    write_ck_info()
    changed = [
        "config.yaml (turbine.tilt)",
        "code/helpers.py (load)",
        "calkit.yaml (parameters.dt)",
        "code/run.m (line 2; fragment=gain)",
    ]
    stale = get_stale()
    assert set(stale) == {"sim@a", "sim@b"}
    assert sorted(stale["sim@a"]) == sorted(changed)
    subprocess.check_call(["calkit", "run"])
    assert get_stale() == {}
    # What made a result leads back to the files, not their parts
    with open("dvc.lock") as f:
        dvc_lock = calkit.ryaml.load(f)
    deps, _ = calkit.pipeline.get_stage_inputs_and_outputs(
        {"stages": stages}, dvc_lock
    )["sim@a"]
    assert {
        "config.yaml",
        "code/helpers.py",
        "code/a.json",
        "code/run.m",
    } <= set(deps)
    # A missing file is a missing input, and a missing key is an error that
    # says what's wrong
    os.rename("code/a.json", "code/gone.json")
    assert get_stale() == {"sim@a": ["code/a.json"]}
    os.rename("code/gone.json", "code/a.json")
    with open("config.yaml", "w") as f:
        f.write("turbine: {}\n")
    status = calkit.pipeline.get_status()
    assert (
        "config.yaml doesn't have key 'turbine.tilt', for stage 'sim'"
        in status.errors[0]
    )
    with open("config.yaml", "w") as f:
        f.write("turbine: {tilt: 0}\ncases: {a: 1, b: 2}\n")
    inputs = ck_info["pipeline"]["stages"]["sim"]["inputs"]
    inputs[5]["key"] = "parameters.nope"
    with pytest.raises(ValueError, match="calkit.yaml doesn't have key"):
        calkit.pipeline.to_dvc(ck_info, write=True)
    # A value written differently in a path can't name a part in DVC's
    # matrix, so the stage depends on the file, or one for each item
    stage = {
        "kind": "shell-command",
        "command": "true",
        "environment": "_system",
        "iterate_over": [{"arg_name": "case", "values": ["a b"]}],
        "inputs": [
            {"kind": "file-part", "path": "config.yaml", "key": "{case}"},
            {"kind": "file-part", "path": "{case}.yaml", "key": "x"},
        ],
    }
    stages = calkit.pipeline.to_dvc(
        {"pipeline": {"stages": {"s": stage}}}, write=False
    )
    assert stages["s"]["deps"] == ["config.yaml", "${item.case}.yaml"]
    # Only files that have keys can be taken part of that way, and a
    # Python file's objects are their own kind of input
    for inputs, message in [
        (
            [{"kind": "file-part", "path": "x.csv", "key": "a"}],
            "can't take a key of x.csv",
        ),
        (
            [{"kind": "file-part", "path": "m.py", "key": "f"}],
            "use a 'python-object' input",
        ),
        (
            [{"kind": "file-part", "path": "a.yaml", "key": "*x"}],
            "can't start with",
        ),
        (
            [{"kind": "file-part", "path": "a.m", "key": "a", "lines": 1}],
            "a key or lines, not both",
        ),
        ([{"kind": "file-part", "path": "a.m", "lines": "3-1"}], "lines"),
        ([{"kind": "file-part", "path": "a.m", "lines": []}], "empty"),
        (
            [{"kind": "file-part", "path": "calkit.yaml", "lines": 1}],
            "not lines",
        ),
        (
            [{"kind": "python-object", "path": "m.yaml", "name": "f"}],
            "isn't a Python file",
        ),
        (
            [{"kind": "python-object", "path": "m.py", "name": "a.b"}],
            "isn't a Python name",
        ),
        ([{"kind": "python-object", "path": "m.py", "name": []}], "empty"),
        ([{"kind": "fragment", "path": "a.m", "name": ""}], "empty"),
        ([{"kind": "fragment", "path": "a.m", "name": []}], "empty"),
        ([{"kind": "fragment", "path": "a.m"}], "name"),
    ]:
        stage["inputs"] = inputs
        with pytest.raises(ValueError, match=message):
            calkit.pipeline.to_dvc(
                {"pipeline": {"stages": {"s": stage}}}, write=False
            )
    stage["inputs"] = [
        {"kind": "python-object", "path": "{case}.py", "name": "f_{case}"},
        {"kind": "file-part", "path": "notes.txt", "lines": ["1-2", 5]},
        {"kind": "fragment", "path": "run.m", "name": "fit-{case}"},
    ]
    stage["iterate_over"] = [{"arg_name": "case", "values": ["a"]}]
    stages = calkit.pipeline.to_dvc(
        {"pipeline": {"stages": {"s": stage}}}, write=False
    )
    assert stages["s"]["deps"] == [
        get_path("X.py", "f_X").replace("X", "${item.case}"),
        get_path("notes.txt", "*lines:1-2"),
        get_path("notes.txt", "*lines:5"),
        get_path("run.m", "*fragment:fit-X").replace("X", "${item.case}"),
    ]
    # Neither can one whose path would be too long for file systems, nor two
    # that only differ by case, which are the same file on some
    del stage["iterate_over"]
    stage["inputs"] = [
        {"kind": "file-part", "path": "a.yaml", "key": ["t", "T", "u"]},
        {"kind": "file-part", "path": "b.yaml", "key": ["k" * 300]},
    ]
    stages = calkit.pipeline.to_dvc(
        {"pipeline": {"stages": {"s": stage}}}, write=False
    )
    assert stages["s"]["deps"] == [
        "a.yaml",
        get_path("a.yaml", "u"),
        "b.yaml",
    ]
    stage["inputs"] = [{"kind": "file-part", "path": "a.yaml", "key": []}]
    with pytest.raises(ValueError, match="key can't be empty"):
        calkit.pipeline.to_dvc(
            {"pipeline": {"stages": {"s": stage}}}, write=False
        )


def test_file_part_inputs_made_elsewhere(tmp_dir):
    git.Repo.init()
    for folder in ["sub", "other", "raw", "loose"]:
        os.makedirs(folder)

    def get_stage(*paths: str, **kwargs) -> dict:
        return {
            "kind": "shell-command",
            "command": "true",
            "environment": "_system",
            "inputs": [
                {"kind": "file-part", "path": path, "key": "a"}
                for path in paths
            ],
        } | kwargs

    infos = {
        ".": {
            "subprojects": [{"path": "sub"}, {"path": "other"}],
            "pipeline": {
                "stages": {
                    "use": get_stage(
                        "sub/made.json",
                        "sub/x-1.json",
                        "sub/folder/a.json",
                        "sub/own.json",
                        "hand.json",
                        "raw/out-3.json",
                    ),
                    "make": get_stage(outputs=["top.json"]),
                }
            },
        },
        "sub": {
            "pipeline": {
                "stages": {
                    "make": get_stage(outputs=["made.json", "folder"]),
                    "each": get_stage(
                        outputs=["x-{n}.json"],
                        iterate_over=[{"arg_name": "n", "values": [1, 2]}],
                    ),
                    "use": get_stage(
                        "../top.json", "../other/o.json", "own.json"
                    ),
                }
            }
        },
        "other": {
            "pipeline": {"stages": {"make": get_stage(outputs=["o.json"])}}
        },
    }
    for folder, info in infos.items():
        with open(f"{folder}/calkit.yaml", "w") as f:
            calkit.ryaml.dump(info, f)
    # Written by hand, one in a folder that isn't a Calkit project
    with open("dvc.yaml", "w") as f:
        f.write("stages:\n  hand: {cmd: 'true', outs: [hand.json]}\n")
    with open("raw/dvc.yaml", "w") as f:
        f.write(
            "stages:\n  each:\n    matrix: {n: [3]}\n    cmd: 'true'\n"
            "    outs: ['out-${item.n}.json': {cache: false}]\n"
        )
    # What a project makes is depended on whole, from any other, so DVC
    # knows which has to run first
    part = calkit.file_parts.get_path
    for path in ["sub/own.json", "sub/unmade.json"]:
        with open(path, "w") as f:
            f.write('{"a": 1}')
    for _ in range(2):
        stages = calkit.pipeline.to_dvc(write=True)
        assert stages["use"]["deps"] == [
            "sub/made.json",
            "sub/x-1.json",
            "sub/folder/a.json",
            part("sub/own.json", "a"),
            "hand.json",
            "raw/out-3.json",
        ]
        with open("sub/dvc.yaml") as f:
            sub_stages = calkit.ryaml.load(f)["stages"]
        assert sub_stages["use"]["deps"] == [
            "../top.json",
            "../other/o.json",
            part("own.json", "a"),
        ]
    # Nothing outside a Git repo, or with a project that isn't valid, is
    # an error here
    with open("other/calkit.yaml", "w") as f:
        f.write("pipeline: {stages: {bad: {kind: nope}}}\n")
    is_output = calkit.pipeline.get_other_output_check("sub")
    assert is_output("../top.json")
    assert not is_output("../sub/own.json")


def test_file_part_inputs_with_found_paths(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    get_path = calkit.file_parts.get_path
    helper = {"kind": "python-object", "path": "helpers.py", "name": "f"}
    fragment = {"kind": "fragment", "path": "other.py", "name": "x"}
    parts = {
        case: {"kind": "file-part", "path": "config.yaml", "key": case}
        for case in ["a", "b"]
    }
    for path, text in [
        ("run.py", "import helpers\nimport other\n"),
        ("helpers.py", "def f():\n    return 1\n"),
        ("other.py", "# calkit fragment name=x\nX = 1\n# /calkit fragment\n"),
        ("config.yaml", "a: 1\nb: 2\n"),
        ("a.json", json.dumps([parts["a"], helper, fragment, "listed.csv"])),
        ("b.json", json.dumps([parts["b"], "./helpers.py"])),
        ("listed.csv", ""),
    ]:
        with open(path, "w") as f:
            f.write(text)
    os.makedirs(".calkit/detected-inputs/fit")
    for case in ["a", "b"]:
        with open(f".calkit/detected-inputs/fit/{case}.json", "w") as f:
            json.dump({"inputs": ["config.yaml", "helpers.py", "other.py"]}, f)
    ck_info = {
        "pipeline": {
            "stages": {
                "fit": {
                    "kind": "python-script",
                    "script_path": "run.py",
                    "environment": "_system",
                    "detect_inputs": True,
                    "iterate_over": [
                        {"arg_name": "case", "values": ["a", "b"]}
                    ],
                    "inputs": [
                        helper,
                        {"kind": "list-file", "path": "{case}.json"},
                    ],
                }
            }
        }
    }
    stages = calkit.pipeline.to_dvc(ck_info, write=True)
    # Detecting that a stage reads a file doesn't make it depend on all of
    # it when it says which part it uses, itself or in a list
    helper_part = get_path("helpers.py", "f")
    assert sorted(stages["fit[a]"]["deps"]) == sorted(
        [
            "run.py",
            "a.json",
            ".calkit/detected-inputs/fit/a.json",
            helper_part,
            get_path("config.yaml", "a"),
            "listed.csv",
            get_path("other.py", "*fragment:x"),
        ]
    )
    # But listing all of the file does
    assert sorted(stages["fit[b]"]["deps"]) == sorted(
        [
            "run.py",
            "b.json",
            ".calkit/detected-inputs/fit/b.json",
            helper_part,
            get_path("config.yaml", "b"),
            "./helpers.py",
            "other.py",
        ]
    )
    for path in [helper_part, get_path("config.yaml", "b")]:
        assert os.path.isfile(path)
    # What's detected from is still the whole file
    assert "helpers.py" in stages["fit/detect-inputs"]["deps"]
