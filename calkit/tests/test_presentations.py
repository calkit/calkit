import json

import pytest

import calkit.presentations as pr


def test_tags(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    # Links name a path, and for a value, its key and format, as a URI
    assert pr.get_figure_tag("figures/./a.png") == "calkit:figures/a.png"
    tag = pr.get_value_tag("results/wake.json", "mean_deficit", ".2f")
    assert tag == "calkit:results/wake.json?key=mean_deficit&format=.2f"
    assert pr.get_value_tag("r.json", "x", "+.2f") == (
        "calkit:r.json?key=x&format=%2B.2f"
    )
    assert pr.get_figure_tag("figures/a b.png") == "calkit:figures/a%20b.png"
    # The kind follows from the link, and the path stays in the project
    assert pr.get_component(tag) == pr.Component(
        "value", "results/wake.json", "mean_deficit", ".2f"
    )
    assert pr.get_component(tag).tag == tag
    assert pr.get_component("calkit:./t.TSV") == pr.Component("table", "t.TSV")
    assert pr.get_component("calkit:figures/a.png").kind == "figure"
    assert pr.get_component("calkit:a/../b.png").path == "b.png"
    assert (
        pr.get_component("calkit:figures/a%20b.png").path == "figures/a b.png"
    )
    # A template's characters are encoded, and settings a version doesn't
    # know are kept in order
    template = "calkit:r.json?key=x&format=%7Bvalue%3A.1f%7D+m%2Fs&rows=3"
    c = pr.get_component(template)
    assert (c.format, c.options) == ("{value:.1f} m/s", (("rows", "3"),))
    assert c.tag == template
    assert pr.get_component("calkit:r.json?rows=3&format=.1f&key=x").tag == (
        "calkit:r.json?key=x&format=.1f&rows=3"
    )
    # A declared result is named instead of a path
    named = "calkit:?name=wake&key=mean_deficit"
    c = pr.get_component(named, {"wake": "results/wake.json"})
    assert (c.kind, c.path, c.name, c.tag) == (
        "value",
        "results/wake.json",
        "wake",
        named,
    )
    with pytest.raises(ValueError, match="no result is named"):
        pr.get_component(named)
    for bad in [
        "Photo of the tank",
        "calkit:",
        "calkit:../secret.csv",
        "calkit:a/../../b.png",
        "calkit:/etc/passwd?key=x",
        "calkit:C:/x.png",
        "calkit:..",
        "calkit:results/wake.json#mean_deficit:.2f",
        "calkit://calkit/other/results/wake.json?key=x",
        "calkit:?name=wake",
        "calkit:r.json?name=wake&key=x",
    ]:
        with pytest.raises(ValueError):
            pr.get_component(bad, {"wake": "results/wake.json"})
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
