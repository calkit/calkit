import pytest

import calkit.entities
from calkit.entities import Entity


def test_get_entities():
    ck_info = {
        "figures": [
            {"path": "figures/fit.png", "name": "fit"},
            {"path": "figures/raw.png"},
        ],
        "results": [
            {"path": "results/fit.json", "name": "fit-results"},
            {"path": "results/fit.json", "key": "r2", "name": "r2"},
        ],
        "pipeline": {
            "stages": {
                "plot": {
                    "kind": "python-script",
                    "wdir": "analysis",
                    "outputs": [
                        "figures/unnamed.png",
                        {
                            "path": "../figures/fit.png",
                            "kind": "figure",
                            "name": "fit",
                        },
                        {
                            "path": "out/fit.json",
                            "kind": "result",
                            "name": "fit-out",
                            "title": "Line fit",
                            "values": [{"name": "slope", "key": "fit.slope"}],
                        },
                        {
                            "path": "out/sweep.json",
                            "values": [{"name": "best", "key": "best.x"}],
                        },
                    ],
                }
            }
        },
    }
    entities = calkit.entities.get_entities(ck_info)
    # Declared in a section and on an output, at one path, is one entity
    assert entities["figure"] == {
        "fit": Entity("figure", "fit", "figures/fit.png", None, "figures")
    }
    # A result is declared, in results, with a key for part of its file,
    # or by its output's kind, and outputs are relative to wdir
    assert {
        n: (e.path, e.key, e.title) for n, e in entities["result"].items()
    } == {
        "fit-results": ("results/fit.json", None, None),
        "r2": ("results/fit.json", "r2", None),
        "fit-out": ("analysis/out/fit.json", None, "Line fit"),
    }
    # Naming an output's values doesn't make it a result
    assert {n: (e.path, e.key) for n, e in entities["value"].items()} == {
        "slope": ("analysis/out/fit.json", "fit.slope"),
        "best": ("analysis/out/sweep.json", "best.x"),
    }
    # A document shows a value, or a result with a key, by its name alone
    assert calkit.entities.get_value(entities, "slope").key == "fit.slope"
    assert calkit.entities.get_value(entities, "r2").key == "r2"
    assert calkit.entities.get_value(entities, "fit-results") is None
    assert calkit.entities.get_path(ck_info, "figure", "fit") == (
        "figures/fit.png"
    )
    assert calkit.entities.get_path(ck_info, "value", "nope") is None
    assert calkit.entities.get_entities({}) == {}
    # One name for two things of a kind is ambiguous, but not across kinds
    with pytest.raises(ValueError, match="Two figures are named 'fit'"):
        calkit.entities.get_entities(
            {
                "figures": [
                    {"path": "a.png", "name": "fit"},
                    {"path": "b.png", "name": "fit"},
                ]
            }
        )
    both = calkit.entities.get_entities(
        {
            "figures": [{"path": "a.png", "name": "fit"}],
            "tables": [{"path": "a.csv", "name": "fit"}],
        }
    )
    assert both["figure"]["fit"].path == "a.png"
    assert both["table"]["fit"].path == "a.csv"
    # A name with / or . would read as a path
    for bad in ("fit.v2", "figs/fit", "-fit"):
        with pytest.raises(ValueError, match="can't be a name"):
            calkit.entities.get_entities(
                {"figures": [{"path": "a.png", "name": bad}]}
            )
    # One thing with two names, or a result and a value sharing one, would
    # be ambiguous too
    with pytest.raises(ValueError, match="named both 'fit-plot'"):
        calkit.entities.get_entities(
            {
                "figures": [{"path": "a.png", "name": "fit-plot"}],
                "pipeline": {
                    "stages": {
                        "s": {
                            "outputs": [
                                {
                                    "path": "a.png",
                                    "kind": "figure",
                                    "name": "fit",
                                }
                            ]
                        }
                    }
                },
            }
        )
    with pytest.raises(ValueError, match="names both a result"):
        calkit.entities.get_entities(
            {
                "results": [{"path": "a.json", "name": "fit"}],
                "pipeline": {
                    "stages": {
                        "s": {
                            "outputs": [
                                {
                                    "path": "b.json",
                                    "values": [{"name": "fit", "key": "k"}],
                                }
                            ]
                        }
                    }
                },
            }
        )
    # Names results gave before they were checked are left out, not errors
    assert (
        calkit.entities.get_entities(
            {
                "results": [
                    {"path": "a.json", "name": "summary", "key": "a"},
                    {"path": "a.json", "name": "summary", "key": "b"},
                    {"path": "b.json", "name": "Mean drag"},
                ]
            }
        )
        == {}
    )
    # As is calkit.yaml that isn't what its schema says
    assert (
        calkit.entities.get_entities({"pipeline": ["x"], "results": "nope"})
        == {}
    )
    assert (
        calkit.entities.get_entities(
            {
                "pipeline": {
                    "stages": {
                        "s": {
                            "wdir": 3,
                            "outputs": [
                                {
                                    "path": "a.png",
                                    "kind": "figure",
                                    "name": "a",
                                }
                            ],
                        }
                    }
                }
            }
        )["figure"]["a"].path
        == "a.png"
    )
