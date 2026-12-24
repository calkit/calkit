import json

import pytest

import calkit.presentations as pr


def test_tags(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    # Links name the kind, a path, and for a value, its key and format, as
    # a URI
    assert pr.get_figure_tag("figures/./a.png") == (
        "calkit:figures/a.png?kind=figure"
    )
    assert pr.get_figure_tag("r/t.csv") == "calkit:r/t.csv?kind=table"
    tag = pr.get_value_tag("results/wake.json", "mean_deficit", ".2f")
    assert tag == (
        "calkit:results/wake.json?kind=value&key=mean_deficit&format=.2f"
    )
    assert pr.get_value_tag("r.json", "x", "+.2f") == (
        "calkit:r.json?kind=value&key=x&format=%2B.2f"
    )
    assert pr.get_figure_tag("figures/a b.png") == (
        "calkit:figures/a%20b.png?kind=figure"
    )
    assert pr.get_component(tag) == pr.Component(
        "value", "results/wake.json", "mean_deficit", ".2f"
    )
    assert pr.get_component(tag).tag == tag
    assert pr.get_component("calkit:./t.TSV?kind=table") == pr.Component(
        "table", "t.TSV"
    )
    assert pr.get_component("calkit:a/../b.png?kind=figure").path == "b.png"
    assert (
        pr.get_component("calkit:figures/a%20b.png?kind=figure").path
        == "figures/a b.png"
    )
    # A template's characters are encoded, and settings a version doesn't
    # know are kept in order
    template = (
        "calkit:r.json?kind=value&key=x&format=%7Bvalue%3A.1f%7D+m%2Fs&rows=3"
    )
    c = pr.get_component(template)
    assert (c.format, c.options) == ("{value:.1f} m/s", (("rows", "3"),))
    assert c.tag == template
    assert pr.get_component(
        "calkit:r.json?rows=3&format=.1f&key=x&kind=value"
    ).tag == ("calkit:r.json?kind=value&key=x&format=.1f&rows=3")
    # A named component is linked by its name rather than its path, and a
    # named value needs no key
    names = {
        "result": {"wake": ("results/wake.json", None)},
        "value": {"u": ("results/wake.json", "case.u")},
    }
    named = "calkit:?kind=result&name=wake"
    c = pr.get_component(named, names)
    assert (c.kind, c.path, c.key, c.name, c.tag) == (
        "result",
        "results/wake.json",
        None,
        "wake",
        named,
    )
    with pytest.raises(ValueError, match="no result is named"):
        pr.get_component(named)
    # Names are unique within a kind, so a result's isn't values'
    with pytest.raises(
        ValueError, match="no values is named 'wake', but a result is"
    ):
        pr.get_component("calkit:?kind=values&name=wake", names)
    c = pr.get_component("calkit:?kind=value&name=u&format=.1f", names)
    assert (c.path, c.key, c.format) == ("results/wake.json", "case.u", ".1f")
    assert c.tag == "calkit:?kind=value&name=u&format=.1f"
    # A key picks what's in a named result, which can itself be part of a
    # file, and only the link's part of the key is written back
    names["result"]["best"] = ("sweep.json", "runs.best")
    for named, path, key in [
        (
            "calkit:?kind=result&name=wake&key=case.u&format=.1f",
            "results/wake.json",
            "case.u",
        ),
        ("calkit:?kind=result&name=best", "sweep.json", "runs.best"),
        ("calkit:?kind=result&name=best&key=x", "sweep.json", "runs.best.x"),
    ]:
        c = pr.get_component(named, names)
        assert (c.path, c.key, c.tag) == (path, key, named)
    # Values are also linked by their file's path, with a key picking those
    # nested in it
    c = pr.get_component("calkit:results/wake.json?kind=values&key=case")
    assert (c.kind, c.path, c.key) == ("values", "results/wake.json", "case")
    # A link names its project's hub, owner, and name, and is only read as
    # one to the project holding the deck if that's what it's called, or
    # was called
    here = pr.ProjectRef("calkit.io", "alice", "wake")
    absolute = pr.get_figure_tag("figures/a.png", here)
    assert absolute == (
        "calkit://calkit.io/alice/wake/figures/a.png?kind=figure"
    )
    c = pr.get_component(absolute, local=[here])
    assert (c.kind, c.path, c.project) == ("figure", "figures/a.png", here)
    assert c.tag == absolute
    assert (
        pr.get_component(
            "calkit://Calkit.IO/alice/wake/figures/a.png?kind=figure",
            local=[here],
        )
        == c
    )
    with pytest.raises(ValueError, match="another project"):
        pr.get_component(absolute)
    with pytest.raises(ValueError, match="another project"):
        pr.get_component(
            absolute, local=[pr.ProjectRef("calkit.io", "bob", "wake")]
        )
    named = "calkit://calkit.io/alice/wake?kind=result&name=wake"
    c = pr.get_component(named, names, [here])
    assert (c.path, c.name, c.project, c.tag) == (
        "results/wake.json",
        "wake",
        here,
        named,
    )
    assert pr.parse_project_uri(here.uri) == here
    for bad_uri in [None, "", "calkit://calkit.io/alice", "calkit:alice/w"]:
        assert pr.parse_project_uri(bad_uri) is None
    for bad in [
        "Photo of the tank",
        "calkit:",
        "calkit:figures/a.png",
        "calkit:figures/a.png?kind=plot",
        "calkit:r.json?kind=figure&key=x",
        "calkit:r.json?kind=value",
        "calkit:../secret.csv?kind=table",
        "calkit:a/../../b.png?kind=figure",
        "calkit:/etc/passwd?kind=value&key=x",
        "calkit:C:/x.png?kind=figure",
        "calkit:..?kind=figure",
        "calkit:results/wake.json#mean_deficit:.2f",
        "calkit://calkit.io/alice?kind=figure",
        "calkit://calkit.io/alice/wake/../b.png?kind=figure",
        # Never both a name and a path
        "calkit:r.json?kind=values&name=wake",
        "calkit:a.png?kind=figure&name=a",
        # A named value has its own key
        "calkit:?kind=value&name=u&key=x",
        "calkit:?kind=values",
        "calkit:?kind=figure&key=x",
        "calkit:r.json?kind=values&format=.2f",
        "calkit:?kind=result",
        "calkit:r.json?kind=result&name=wake",
        "calkit:?kind=parameters",
    ]:
        with pytest.raises(ValueError):
            pr.get_component(bad, names, [here])
    assert pr.get_project_ref() is None
    (tmp_path / "calkit.yaml").write_text("owner: alice\nname: wake\n")
    assert pr.get_project_ref() == here
    (tmp_path / "calkit.yaml").write_text(
        "owner: alice\nname: wake\nhub: http://localhost:8000/\n"
    )
    assert pr.get_project_ref() == pr.ProjectRef(
        "localhost:8000", "alice", "wake"
    )
    (tmp_path / "calkit.yaml").unlink()
    # Values are read and formatted as \ckvalue does
    (tmp_path / "results").mkdir()
    (tmp_path / "results/wake.json").write_text(
        json.dumps({"mean_deficit": 0.12345, "case": {"name": "A", "n": 3}})
    )
    assert pr.get_value_text("results/wake.json", "mean_deficit", ".2f") == (
        "0.12"
    )
    assert pr.get_value_text("results/wake.json", "mean_deficit", ".2r") == (
        "0.12"
    )
    # Scientific notation as text, since slides don't read Markdown math
    assert pr.get_value_text("results/wake.json", "mean_deficit", ".1m") == (
        "1.2 × 10⁻¹"
    )
    assert pr.get_value_text("results/wake.json", "case.name", ".2f") == "A"
    assert pr.get_value_text("results/wake.json", "case.n") == "3"
    assert pr.get_value_text(
        "results/wake.json", "mean_deficit", "{value:.1f} m/s"
    ) == ("0.1 m/s")
    with pytest.raises(KeyError):
        pr.get_value_text("results/wake.json", "missing")
    with pytest.raises(ValueError, match="is a set of values"):
        pr.get_value_text("results/wake.json", "case")
    # Values show each key beside its value, a nested one's keys joined to
    # its own
    assert pr.get_values_rows("results/wake.json") == [
        ["mean_deficit", "0.12345"],
        ["case.name", "A"],
        ["case.n", "3"],
    ]
    assert pr.get_values_rows("results/wake.json", "case") == [
        ["name", "A"],
        ["n", "3"],
    ]
    with pytest.raises(ValueError, match="is a single value"):
        pr.get_values_rows("results/wake.json", "case.n")
    c = pr.get_component("calkit:results/wake.json?kind=values&key=case")
    assert pr.get_rows(c) == [["name", "A"], ["n", "3"]]
    c = pr.get_component("calkit:results/wake.json?kind=result&key=case")
    assert pr.get_rows(c) == [["name", "A"], ["n", "3"]]
    c = pr.get_component("calkit:results/wake.json?kind=value&key=case.n")
    assert pr.get_text(c) == "3"
    # A result can also be a single value, shown as text with a format, or
    # one picked by a key, or the only one in its file
    (tmp_path / "rmse.json").write_text("0.12345")
    for tag, text in [
        ("calkit:results/wake.json?kind=result&key=case.n", "3"),
        ("calkit:rmse.json?kind=result&format=.2f", "0.12"),
    ]:
        assert pr.get_text(pr.get_component(tag)) == text
    for tag in [
        "calkit:results/wake.json?kind=result",
        "calkit:results/wake.json?kind=result&key=case",
    ]:
        with pytest.raises(ValueError, match="is a set of values"):
            pr.get_text(pr.get_component(tag))
    with pytest.raises(ValueError, match="only for a single value"):
        pr.get_rows(
            pr.get_component("calkit:results/wake.json?kind=result&format=.2f")
        )
    # A list's items are separated by commas
    (tmp_path / "results/list.json").write_text(json.dumps({"a": [1, 2.5]}))
    assert pr.get_value_text("results/list.json", "a") == "1, 2.5"
    (tmp_path / "t.csv").write_text("a,b\n1,2\n3,4\n")
    assert pr.get_table_rows("t.csv") == [["a", "b"], ["1", "2"], ["3", "4"]]
    with pytest.raises(ValueError, match="CSV or TSV"):
        pr.get_table_rows("t.xlsx")
    # One of only blank lines has no table
    (tmp_path / "blank.csv").write_text("\n\n")
    with pytest.raises(ValueError, match="is empty"):
        pr.get_table_rows("blank.csv")
    # A result with a key is part of its file, and a stage's outputs name
    # results and values, where one naming values isn't a result unless it
    # says so
    (tmp_path / "calkit.yaml").write_text(
        "figures:\n  - {path: figures/fit.png, name: fit}\n"
        "tables:\n  - {path: data/cal.csv, name: cal}\n"
        "results:\n"
        "  - {path: data/params.json, key: n, name: n-points}\n"
        "  - {path: results/all.json, name: everything}\n"
        "pipeline:\n  stages:\n    fit:\n      kind: python-script\n"
        "      wdir: sub\n      outputs:\n        - figures/plain.png\n"
        "        - path: fit.json\n          kind: result\n"
        "          name: fit-results\n          values:\n"
        "            - {name: fit-slope, key: fit.slope}\n"
        "        - path: other.json\n          name: other\n"
        "          values:\n            - {name: other-x, key: x}\n"
    )
    assert pr.get_names(str(tmp_path)) == {
        "figure": {"fit": ("figures/fit.png", None)},
        "table": {"cal": ("data/cal.csv", None)},
        "value": {
            "fit-slope": ("sub/fit.json", "fit.slope"),
            "other-x": ("sub/other.json", "x"),
        },
        "result": {
            "n-points": ("data/params.json", "n"),
            "everything": ("results/all.json", None),
            "fit-results": ("sub/fit.json", None),
        },
    }
    (tmp_path / "calkit.yaml").write_text("results: [\n")
    assert pr.get_names(str(tmp_path)) == {}


def test_alt_text_and_inline_values():
    a = pr.get_figure_tag("a.png")
    # Only the title holds a link, so the description stays for people
    assert pr.read_tag(f" {a} ") == a
    assert pr.read_tag("A plot") is None
    assert pr.read_tag(None) is None
    tag = pr.get_value_tag("a.json", "k")
    assert pr.get_marker(tag) == "{{" + tag + "}}"
    # Values in sentences are found where they were, nearest first
    value = pr.InlineValue(tag, "0.45", 9)
    assert pr.read_inline_values(pr.write_inline_values([value])) == [value]
    assert (
        pr.read_inline_values('[{"tag": "x", "text": "1", "start": 0}]') == []
    )
    assert pr.read_inline_values("not json") == []
    assert pr.locate_inline_value("0.45 and 0.45", value) == 9
    assert pr.locate_inline_value("xx 0.45 and", value) == 3
    assert pr.locate_inline_value("0.46", value) is None
