"""Tests for ``calkit.connections``."""

import os
from pathlib import Path


def test_get_graph():
    from calkit.connections import get_component_kind, get_graph

    assert get_component_kind("latex") == "document"
    assert get_component_kind("jupyter-notebook") == "notebook"
    assert get_component_kind("r-script") == "script"
    assert get_component_kind("pptx-export") == "export"
    assert get_component_kind("shell-command") == "command"
    ck_info = {
        "pipeline": {
            "stages": {
                "fit": {
                    "kind": "python-script",
                    "script_path": "fit.py",
                    "environment": "py",
                    "outputs": [
                        {"path": "results/fit.json", "storage": "git"},
                        {"path": "figures", "storage": "dvc"},
                    ],
                },
                "copy": {
                    "kind": "map-paths",
                    "paths": [
                        {
                            "src": "figures",
                            "dest": "paper/figures",
                            "kind": "dir-to-dir-merge",
                        }
                    ],
                },
                "paper": {"kind": "latex", "target_path": "paper/main.tex"},
                "slides": {
                    "kind": "pptx-export",
                    "source_path": "talk/talk.pptx",
                },
            }
        },
        "publications": [{"path": "paper/main.pdf", "stage": "paper"}],
        "presentations": [{"path": "talk/talk.pdf", "stage": "slides"}],
        "datasets": [
            {"path": "data/raw.csv", "created_by": [{"name": "Someone"}]}
        ],
        "figures": [
            {
                "path": "paper/photo.png",
                "imported_from": {"url": "https://example.com/photo.png"},
            },
            {
                "path": "paper/logo.jpg",
                "imported_from": {"description": "overleaf.com"},
            },
        ],
        "overleaf_sync": {"paper": {"url": "https://overleaf.com/project/1"}},
        "questions": [
            "Does it scale?",
            {
                "question": "How fast does it fade?",
                "answer": "At {rate} per second.",
                "evidence": [
                    {"kind": "result", "path": "results/fit.json"},
                    {"kind": "figure", "path": "figures/decay.png"},
                    {"kind": "figure", "path": "nowhere.png"},
                ],
            },
        ],
        "environments": {
            "py": {
                "kind": "docker",
                "image": "ghcr.io/someone/py:1",
                "path": "Dockerfile",
            },
            "unused": {"kind": "slurm"},
        },
    }
    stage_paths = {
        "fit": (
            ["fit.py", "data/raw.csv", "data/log.csv", ".calkit/env-locks/py"],
            ["figures", "results/fit.json"],
        ),
        "copy": (["figures"], ["paper/figures"]),
        "paper": (
            ["paper/main.tex", "paper/figures", "calkit.yaml"],
            ["paper/main.pdf"],
        ),
        "slides": (["talk/talk.pptx"], ["talk/talk.pdf"]),
    }
    graph = get_graph(
        ck_info=ck_info,
        stage_paths=stage_paths,
        shown={
            "paper": [
                {"path": "results/fit.json", "kind": "value", "key": "rate"},
                {"path": "paper/figures/decay.png"},
                {"path": "paper/photo.png"},
                {"path": "paper/logo.jpg"},
                {"path": "paper/setup.png"},
                {"path": "paper/intro.tex"},
            ]
        },
        gap_paths={"paper/setup.png", "data/log.csv"},
        answers=[None, "At 0.42 per second."],
        git_url="git@github.com:someone/project.git",
        dvc_remotes={
            "calkit": "ck://someone/project",
            "bucket": "s3://bucket/project",
        },
        hub_url="https://calkit.io",
        overleaf_statuses={
            "paper": {
                "path": "paper",
                "n_files_to_push": 1,
                "files_to_push": ["paper/main.tex"],
            }
        },
        typed_numbers={
            "retyped": [
                {
                    "value": "0.42",
                    "source": "results/fit.json:rate",
                    "file": "paper/main.tex",
                    "line": 12,
                    "column": 4,
                    "context": "a rate of 0.42",
                }
            ],
            "unattributed": [
                {
                    "value": "25",
                    "file": "paper/main.tex",
                    "line": 3,
                    "column": 9,
                    "context": "at 25 C",
                }
            ],
        },
    )
    nodes = {node["id"]: node for node in graph["nodes"]}
    edges = {(edge["source"], edge["target"]) for edge in graph["edges"]}
    # Every stage but the one that only copies is a component, named for
    # its source, and for what it's published or presented as
    components = {
        id: (n["kind"], n["label"], n.get("system"))
        for id, n in nodes.items()
        if n["role"] == "component"
    }
    assert components == {
        "stage:fit": ("script", "fit.py", None),
        "stage:paper": ("publication", "main.tex", None),
        "stage:slides": ("presentation", "talk.pptx", "powerpoint"),
    }
    # The Overleaf project holds a copy of the paper, with what's waiting
    # to be pushed to it
    systems = {system["id"]: system for system in graph["systems"]}
    assert systems["overleaf:paper"] == {
        "id": "overleaf:paper",
        "kind": "overleaf",
        "role": "copy",
        "path": "paper",
        "url": "https://overleaf.com/project/1",
        "components": ["stage:paper"],
        "commands": [
            "calkit save -am '<message>' --overleaf",
            "calkit overleaf sync",
        ],
        "n_files_to_push": 1,
        "files_to_push": ["paper/main.tex"],
    }
    # Where the project's files and environments go, and what sends them:
    # everything to the hub, which passes it on to GitHub and storage that
    # isn't its own
    assert [
        (s["id"], s["kind"], s["label"], s.get("via"))
        for s in graph["systems"][1:]
    ] == [
        ("hub", "calkit-hub", "someone/project", None),
        ("git", "github", "someone/project", "hub"),
        ("dvc:bucket", "dvc", "s3://bucket/project", "hub"),
        ("docker:ghcr.io", "docker-registry", "ghcr.io", None),
    ]
    assert systems["hub"]["url"] == "https://calkit.io/someone/project"
    assert systems["hub"]["storages"] == ["git", "dvc"]
    assert systems["git"]["url"] == "https://github.com/someone/project"
    assert systems["dvc:bucket"]["commands"][-1] == "calkit dvc push"
    assert systems["docker:ghcr.io"]["environments"] == ["env:py"]
    assert (
        "calkit push --no-git --no-dvc"
        in (systems["docker:ghcr.io"]["commands"])
    )
    # Outputs that say where they're kept, including inside a folder
    assert nodes["results/fit.json#rate"]["storage"] == "git"
    # Questions say what the project is for, tied to the nodes that are
    # their evidence, where those are in the project
    assert graph["questions"] == [
        {
            "id": "question:0",
            "question": "Does it scale?",
            "hypothesis": None,
            "answer": None,
            "answered": False,
            "n_evidence": 0,
            "evidence": [],
        },
        {
            "id": "question:1",
            "question": "How fast does it fade?",
            "hypothesis": None,
            "answer": "At 0.42 per second.",
            "answered": True,
            "n_evidence": 3,
            "evidence": ["results/fit.json", "figures/decay.png"],
        },
    ]
    assert nodes["results/fit.json"]["parent"] == "stage:fit"
    # Only environments something runs in are listed
    assert graph["environments"] == [
        {
            "id": "env:py",
            "name": "py",
            "kind": "docker",
            "remote": False,
            "components": ["stage:fit"],
        }
    ]
    # What a script reads: data someone created, and data with no origin
    assert nodes["data/raw.csv"]["origin"] == "created"
    assert "missing" not in nodes["data/raw.csv"]
    assert nodes["data/log.csv"]["role"] == "source"
    assert nodes["data/log.csv"]["missing"] is True
    assert ("data/raw.csv", "stage:fit") in edges
    assert ("data/log.csv", "stage:fit") in edges
    # A copied figure is followed back to the one the script made, which
    # stands in for the folder it's in
    made = nodes["figures/decay.png"]
    assert (made["role"], made["kind"], made["parent"]) == (
        "output",
        "figure",
        "stage:fit",
    )
    assert "figures" not in nodes
    assert (
        "figures/decay.png",
        "stage:paper:paper/figures/decay.png",
    ) in edges
    # A cited value is its own output of the stage that makes its file
    assert nodes["results/fit.json#rate"]["kind"] == "value"
    assert (
        "results/fit.json#rate",
        "stage:paper:results/fit.json#rate",
    ) in edges
    # An imported figure is a source, and one with no origin is missing
    # where it's shown, with nothing connected to it
    assert nodes["paper/photo.png"]["origin"] == "imported"
    assert ("paper/photo.png", "stage:paper:paper/photo.png") in edges
    assert "unchecked" not in nodes["paper/photo.png"]
    # One imported from somewhere only described has an origin, but one
    # nobody can check
    logo = nodes["paper/logo.jpg"]
    assert (logo["origin"], logo["unchecked"]) == ("imported", True)
    assert logo["origin_description"] == "overleaf.com"
    assert "missing" not in logo
    assert "missing" not in nodes["stage:paper:paper/logo.jpg"]
    setup = nodes["stage:paper:paper/setup.png"]
    assert setup["missing"] is True
    assert "paper/setup.png" not in nodes
    assert not any(target == setup["id"] for _, target in edges)
    # What the authors wrote isn't a part with an origin
    assert not any("intro.tex" in id for id in nodes)
    # A typed value the project computes is missing a connection, and any
    # other number is only listed
    retyped = nodes["stage:paper:paper/main.tex:12:4"]
    assert (retyped["kind"], retyped["missing"]) == ("value", True)
    assert retyped["suggested_source"] == "results/fit.json:rate"
    typed = nodes["stage:paper:paper/main.tex:3:9"]
    assert typed["kind"] == "typed-number"
    assert "missing" not in typed
    # A document at the top of the project is in the Overleaf project its
    # folder syncs with, an output that isn't stored is kept nowhere, and
    # only storage that isn't the hub's is its own
    graph = get_graph(
        ck_info={
            "pipeline": {
                "stages": {
                    "main": {
                        "kind": "latex",
                        "target_path": "main.tex",
                        "outputs": [{"path": "main.log", "storage": None}],
                    }
                }
            },
            "overleaf_sync": {".": {"url": "https://overleaf.com/project/2"}},
        },
        stage_paths={
            "main": (["main.tex"], ["main.pdf", "main.log"]),
            "by-hand": (["plot.sh"], ["figures/a.png"]),
            "_check-env": ([], [".calkit/env-locks/py"]),
        },
        shown={"main": [{"path": "figures/a.png"}]},
        gap_paths=set(),
        dvc_remotes={
            "calkit": "ck://someone/project",
            "calkit-s3": "s3://calkit-lab/dvc-store",
        },
    )
    assert [s["id"] for s in graph["systems"]] == [
        "overleaf:.",
        "hub",
        "dvc:calkit-s3",
    ]
    assert graph["systems"][0]["components"] == ["stage:main"]
    assert not any("storage" in node for node in graph["nodes"])
    # A stage only dvc.yaml has still makes what it makes, but not one of
    # Calkit's own
    by_id = {node["id"]: node for node in graph["nodes"]}
    assert by_id["stage:by-hand"]["kind"] == "command"
    assert by_id["figures/a.png"]["parent"] == "stage:by-hand"
    assert "stage:_check-env" not in by_id
    # Stages compiling made for one that detects its inputs and iterates
    # are folded into it, wired to and from it
    graph = get_graph(
        ck_info={
            "pipeline": {
                "stages": {
                    "run": {"kind": "python-script", "script_path": "run.py"},
                    "plot": {
                        "kind": "python-script",
                        "script_path": "plot.py",
                    },
                }
            }
        },
        stage_paths={
            "run/detect-inputs": (
                ["run.py", "src/helper.py"],
                [".calkit/detected-inputs/run/a.json"],
            ),
            "run[a]": (
                [
                    ".calkit/detected-inputs/run/a.json",
                    "run.py",
                    "data/made.csv",
                ],
                ["out/a/list.json", "out/a/fig.png"],
            ),
            "run[b]": (
                [".calkit/detected-inputs/run/b.json", "run.py"],
                ["out/b/fig.png"],
            ),
            "plot": (["plot.py", "out/a/fig.png"], ["data/made.csv"]),
        },
        shown={},
        gap_paths={"src/helper.py"},
    )
    by_id = {node["id"]: node for node in graph["nodes"]}
    edges = {(edge["source"], edge["target"]) for edge in graph["edges"]}
    assert sorted(n for n in by_id if n.startswith("stage:")) == [
        "stage:plot",
        "stage:run",
    ]
    assert ("src/helper.py", "stage:run") in edges
    assert ("data/made.csv", "stage:run") in edges
    assert by_id["out/a/fig.png"]["parent"] == "stage:run"
    assert by_id["out/b/fig.png"]["parent"] == "stage:run"
    assert ("out/a/fig.png", "stage:plot") in edges
    assert ("out/a/list.json", "stage:run") not in edges
    # A project with no pipeline has nothing to show
    assert get_graph({}, {}, {}, set()) == {
        "nodes": [],
        "edges": [],
        "environments": [],
        "questions": [],
        "systems": [],
    }


def test_get_project_graph(tmp_path: Path) -> None:
    import shutil
    import subprocess

    import calkit
    from calkit.connections import get_project_graph

    test_dir = os.path.join(os.path.dirname(__file__), "..", "..", "test")
    # Decks with links, and ones with none
    for name, paths in {
        "components.pptx": [
            "talk/talk.pptx",
            "slides/listed.pptx",
            "notes/tracked.pptx",
            "archive/old.pptx",
            "slides/built.pptx",
            "sub/deck.pptx",
        ],
        "slides.pptx": ["slides/empty.pptx", "notes/plain.pptx"],
    }.items():
        for path in paths:
            os.makedirs(tmp_path / os.path.dirname(path), exist_ok=True)
            shutil.copy(os.path.join(test_dir, name), tmp_path / path)
    with open(tmp_path / "archive.dvc", "w") as f:
        f.write("outs:\n- path: archive\n  md5: a.dir\n")
    with open(tmp_path / "calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "pipeline": {
                    "stages": {
                        "stats": {
                            "kind": "python-script",
                            "script_path": "stats.py",
                        },
                        "export-talk": {
                            "kind": "pptx-export",
                            "source_path": "talk/talk.pptx",
                            "outputs": ["talk/talk.pdf"],
                        },
                    }
                },
                "subprojects": [{"path": "sub"}],
                "presentations": [
                    {"path": "talk/talk.pdf", "stage": "export-talk"},
                    {"path": "slides/listed.pptx"},
                    {"path": "slides/empty.pptx"},
                    {"path": "slides/gone.pptx"},
                ],
            },
            f,
        )
    with open(tmp_path / "dvc.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "stages": {
                    "stats": {
                        "cmd": "python stats.py",
                        "deps": ["stats.py"],
                        "outs": ["results/stats.json", "figures/plot.png"],
                    },
                    "export-talk": {
                        "cmd": "calkit office pptx-export talk/talk.pptx",
                        "deps": [
                            "talk/talk.pptx",
                            "figures/plot.png",
                            "results/stats.json",
                        ],
                        "outs": ["talk/talk.pdf"],
                    },
                    "build-deck": {
                        "cmd": "python build_deck.py",
                        "deps": ["build_deck.py"],
                        "outs": [{"slides/built.pptx": {"cache": False}}],
                    },
                }
            },
            f,
        )
    subprocess.check_call(["git", "init", "-q"], cwd=tmp_path)
    subprocess.check_call(
        ["git", "add", "notes", "slides", "sub", "archive.dvc"], cwd=tmp_path
    )
    graph = get_project_graph(wdir=str(tmp_path))
    nodes = {node["id"]: node for node in graph["nodes"]}
    edges = {(edge["source"], edge["target"]) for edge in graph["edges"]}
    # An exported deck shows what it's linked to, each with its kind and
    # key, and a link to a file nothing makes is missing
    parts = {
        id: (n["kind"], n.get("key"), n.get("missing"))
        for id, n in nodes.items()
        if n.get("parent") == "stage:export-talk" and n["role"] == "input"
    }
    assert parts == {
        "stage:export-talk:figures/plot.png": ("figure", None, None),
        "stage:export-talk:results/stats.json#gain": ("value", "gain", None),
        "stage:export-talk:results/cases.csv": ("table", None, True),
    }
    assert (
        "results/stats.json#gain",
        "stage:export-talk:results/stats.json#gain",
    ) in edges
    assert ("figures/plot.png", "stage:export-talk:figures/plot.png") in edges
    # Decks no stage exports are edited in PowerPoint and show the same,
    # whether listed, tracked in Git, or in a folder DVC tracks
    decks = {
        id: (n["kind"], n["label"], n["system"], n.get("stage"))
        for id, n in nodes.items()
        if id.startswith("deck:") and n["role"] == "component"
    }
    assert decks == {
        "deck:slides/listed.pptx": (
            "presentation",
            "listed.pptx",
            "powerpoint",
            None,
        ),
        "deck:slides/empty.pptx": (
            "presentation",
            "empty.pptx",
            "powerpoint",
            None,
        ),
        "deck:notes/tracked.pptx": (
            "presentation",
            "tracked.pptx",
            "powerpoint",
            None,
        ),
        "deck:archive/old.pptx": (
            "presentation",
            "old.pptx",
            "powerpoint",
            None,
        ),
        "deck:slides/built.pptx": (
            "presentation",
            "built.pptx",
            "powerpoint",
            None,
        ),
    }
    # One a stage makes is wired to it
    assert nodes["slides/built.pptx"]["parent"] == "stage:build-deck"
    assert ("slides/built.pptx", "deck:slides/built.pptx") in edges
    assert not any(
        target == "deck:archive/old.pptx" and not source.startswith("deck:")
        for source, target in edges
    )
    for deck_id in ("deck:slides/listed.pptx", "deck:notes/tracked.pptx"):
        assert (
            "results/stats.json#gain",
            f"{deck_id}:results/stats.json#gain",
        ) in edges
        assert ("figures/plot.png", f"{deck_id}:figures/plot.png") in edges
        assert nodes[f"{deck_id}:results/cases.csv"]["missing"] is True
    # A listed deck with no links shows nothing, and an unlisted one isn't
    # shown at all
    assert not any(
        n.get("parent") == "deck:slides/empty.pptx" for n in graph["nodes"]
    )
    assert "deck:notes/plain.pptx" not in nodes
    # Neither is one that isn't on this machine, the exported deck, nor one
    # in a subproject, which has its own graph
    assert "deck:sub/deck.pptx" not in nodes
    assert "deck:slides/gone.pptx" not in nodes
    assert "deck:talk/talk.pptx" not in nodes
    # Asking again reads what decks link to from the cache
    assert get_project_graph(wdir=str(tmp_path)) == graph
