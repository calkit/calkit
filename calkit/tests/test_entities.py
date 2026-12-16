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
                            "name": "fit-out",
                            "values": [{"name": "slope", "key": "fit.slope"}],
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
    assert entities["result"]["fit-results"].path == "results/fit.json"
    # An output naming values is a result without saying so
    assert entities["result"]["fit-out"].path == "analysis/out/fit.json"
    # A result with a key names a value, and outputs are relative to wdir
    assert {n: (e.path, e.key) for n, e in entities["value"].items()} == {
        "r2": ("results/fit.json", "r2"),
        "slope": ("analysis/out/fit.json", "fit.slope"),
    }
    assert calkit.entities.get_path(ck_info, "figure", "fit") == (
        "figures/fit.png"
    )
    assert calkit.entities.get_value(ck_info, "nope") is None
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
