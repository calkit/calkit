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
    c = pr.get_component("calkit:?kind=value&name=u&format=.1f", names)
    assert (c.path, c.key, c.format) == ("results/wake.json", "case.u", ".1f")
    assert c.tag == "calkit:?kind=value&name=u&format=.1f"
    # A result is also linked by its file's path, with a key picking one
    # nested in it
    c = pr.get_component("calkit:results/wake.json?kind=result&key=case")
    assert (c.kind, c.path, c.key) == ("result", "results/wake.json", "case")
    # Parameters are calkit.yaml's, so they're named, and one may be scoped
    # to a notebook stage
    c = pr.get_component("calkit:?kind=parameter&name=n&stage=fit")
    assert (c.kind, c.path, c.name, c.stage) == ("parameter", "", "n", "fit")
    assert c.tag == "calkit:?kind=parameter&name=n&stage=fit"
    assert pr.get_component("calkit:?kind=parameters").tag == (
        "calkit:?kind=parameters"
    )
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
        "calkit:r.json?kind=result&name=wake",
        "calkit:a.png?kind=figure&name=a",
        # A named value has its own key
        "calkit:?kind=value&name=u&key=x",
        "calkit:?kind=result",
        "calkit:?kind=figure&key=x",
        "calkit:r.json?kind=result&format=.2f",
        "calkit:r.json?kind=table&stage=fit",
        "calkit:?kind=parameter",
        "calkit:p.yaml?kind=parameter&name=n",
        "calkit:?kind=parameters&name=n",
        "calkit:?kind=parameter&name=n&key=x",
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
    with pytest.raises(ValueError, match="link it as a result"):
        pr.get_value_text("results/wake.json", "case")
    # A result shows each key beside its value, a nested one's keys joined
    # to its own
    assert pr.get_result_rows("results/wake.json") == [
        ["mean_deficit", "0.12345"],
        ["case.name", "A"],
        ["case.n", "3"],
    ]
    assert pr.get_result_rows("results/wake.json", "case") == [
        ["name", "A"],
        ["n", "3"],
    ]
    with pytest.raises(ValueError, match="link it as a value"):
        pr.get_result_rows("results/wake.json", "case.n")
    # Parameters come from calkit.yaml, with ranges expanded, and a notebook
    # stage's filled in from the project's
    (tmp_path / "calkit.yaml").write_text(
        """
parameters:
  n: 3
  speeds:
    - kind: range
      start: 0
      stop: 6
      step: 2
    - 10
pipeline:
  stages:
    fit:
      kind: jupyter-notebook
      notebook_path: fit.ipynb
      parameters:
        n_runs: "{n}"
        label: fast
    plot:
      kind: python-script
      script_path: plot.py
"""
    )
    rows = pr.get_rows(pr.get_component("calkit:?kind=parameters"))
    assert rows == [["n", "3"], ["speeds", "0, 2, 4, 10"]]
    text = pr.get_text(pr.get_component("calkit:?kind=parameter&name=n"))
    assert text == "3"
    scoped = pr.get_component("calkit:?kind=parameters&stage=fit")
    assert pr.get_rows(scoped) == [["n_runs", "3"], ["label", "fast"]]
    for tag, match in [
        ("calkit:?kind=parameter&name=m", "no parameter 'm'"),
        ("calkit:?kind=parameter&name=n&stage=plot", "no parameters of"),
        ("calkit:?kind=parameter&name=n&stage=nope", "no stage 'nope'"),
    ]:
        with pytest.raises(ValueError, match=match):
            pr.get_text(pr.get_component(tag))
    c = pr.get_component("calkit:results/wake.json?kind=result&key=case")
    assert pr.get_rows(c) == [["name", "A"], ["n", "3"]]
    c = pr.get_component("calkit:results/wake.json?kind=value&key=case.n")
    assert pr.get_text(c) == "3"
    (tmp_path / "t.csv").write_text("a,b\n1,2\n3,4\n")
    assert pr.get_table_rows("t.csv") == [["a", "b"], ["1", "2"], ["3", "4"]]
    with pytest.raises(ValueError, match="CSV or TSV"):
        pr.get_table_rows("t.xlsx")
    # One of only blank lines has no table
    (tmp_path / "blank.csv").write_text("\n\n")
    with pytest.raises(ValueError, match="is empty"):
        pr.get_table_rows("blank.csv")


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
