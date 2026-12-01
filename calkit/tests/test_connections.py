"""Tests for ``calkit.connections``."""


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
                "fit": {"kind": "python-script", "script_path": "fit.py"},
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
            }
        ],
        "overleaf_sync": {"paper": {"url": "https://overleaf.com/project/1"}},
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
                {"path": "paper/setup.png"},
                {"path": "paper/intro.tex"},
            ]
        },
        gap_paths={"paper/setup.png", "data/log.csv"},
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
    # The Overleaf project holds a copy of the paper
    assert graph["systems"] == [
        {
            "id": "overleaf:paper",
            "kind": "overleaf",
            "path": "paper",
            "url": "https://overleaf.com/project/1",
            "components": ["stage:paper"],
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
    # A project with no pipeline has nothing to show
    assert get_graph({}, {}, {}, set()) == {
        "nodes": [],
        "edges": [],
        "systems": [],
    }
