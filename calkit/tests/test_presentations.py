import json

import pytest

import calkit.presentations as pr


def test_tags(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    # Tags name a path, and for a value, its key and format
    assert pr.get_figure_tag("figures/./a.png") == "calkit:figures/a.png"
    tag = pr.get_value_tag("results/wake.json", "mean_deficit", ".2f")
    assert tag == "calkit:results/wake.json#mean_deficit:.2f"
    assert pr.get_tag_parts(tag) == (
        "results/wake.json",
        "mean_deficit",
        ".2f",
    )
    assert pr.get_tag_parts("calkit:results/wake.json#a.b") == (
        "results/wake.json",
        "a.b",
        None,
    )
    assert pr.get_tag_parts("calkit:t.csv") == ("t.csv", None, None)
    with pytest.raises(ValueError):
        pr.get_tag_parts("Photo of the tank")
    # The kind follows from the tag, and the path stays in the project
    assert pr.get_component(tag) == pr.Component(
        "value", "results/wake.json", "mean_deficit", ".2f"
    )
    assert pr.get_component(tag).tag == tag
    assert pr.get_component("calkit:./t.TSV") == pr.Component("table", "t.TSV")
    assert pr.get_component("calkit:figures/a.png").kind == "figure"
    assert pr.get_component("calkit:a/../b.png").path == "b.png"
    for bad in [
        "calkit:",
        "calkit:../secret.csv",
        "calkit:a/../../b.png",
        "calkit:/etc/passwd#x",
        "calkit:C:/x.png",
        "calkit:..",
    ]:
        with pytest.raises(ValueError):
            pr.get_component(bad)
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
    a, b, c = (pr.get_figure_tag(f"{n}.png") for n in "abc")
    # The description's first line wins over a title, which can be stale
    assert pr.read_tag(a, f"{b}\nA plot") == b
    assert pr.read_tag(a, "A plot") == a
    assert pr.read_tag(None, "A plot") is None
    assert pr.set_tag_in_description(f"{a}\nA plot", c) == f"{c}\nA plot"
    assert pr.set_tag_in_description(None, c) == c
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
