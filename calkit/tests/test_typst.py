"""Tests for ``calkit.typst``."""

import json
import random

import pytest

import calkit.entities
import calkit.typst
from calkit.markdown import format_value


def test_extract_components():
    text = (
        '#import "calkit.typ": *\n'
        '// #ckvalue("results/old.json", "x")\n'
        'The RMS is #ckvalue("results/m.json", "fit.rms", format: ".3f")'
        ' and #ckvalue("metrics", "n").\n'
        '/* #ckfigure("figures/old.png") */\n'
        '#ckfigure("figures/fit.png", caption: [The fit.]) <fig-fit>\n'
        '#cktable("results/fits.csv", rows: 5)\n'
        '#ckinclude("notes/summary.typ")\n'
        '#ckrefval("smith2020", "g")\n'
        '#ckvalue("fit.ipynb", "k")\n'
        'See https://example.com #ckinclude("a b.txt")\n'
        # Across lines, and a format only from its own call
        '#ckfigure(\n  "figures/sine.png",\n  caption: [A (sine).],\n)\n'
        '#ckvalue("a.json", "x") #ckvalue("b.json", "y", format: ".1f")\n'
    )
    found = calkit.typst.extract_components(text)
    assert [(c.kind, c.source, c.key, c.format, c.line) for c in found] == [
        ("value", "results/m.json", "fit.rms", ".3f", 3),
        ("value", "metrics", "n", None, 3),
        ("figure", "figures/fit.png", None, None, 5),
        ("table", "results/fits.csv", None, None, 6),
        ("include", "notes/summary.typ", None, None, 7),
        ("refval", "smith2020", "g", None, 8),
        ("value", "fit.ipynb", "k", None, 9),
        ("figure", "figures/sine.png", None, None, 11),
        ("value", "a.json", "x", None, 15),
        ("value", "b.json", "y", ".1f", 15),
    ]
    found = found[:7]
    results = {"metrics": "results/metrics.yaml"}
    paths = [calkit.typst.get_component_path(c, results) for c in found]
    assert paths == [
        "results/m.json",
        "results/metrics.yaml",
        "figures/fit.png",
        "results/fits.csv",
        "notes/summary.typ",
        ".calkit/local/file-parts/calkit.yaml/reference-values/smith2020.json",
        ".calkit/notebooks/outputs/fit.ipynb/values.json",
    ]
    # A figure or table by the name calkit.yaml gives it
    named = calkit.typst.Component("figure", "fit", None, None, 1)
    entities = calkit.entities.get_entities(
        {"figures": [{"name": "fit", "path": "figures/fit.png"}]}
    )
    assert calkit.typst.get_component_path(named, None, entities) == (
        "figures/fit.png"
    )
    assert calkit.typst.get_component_path(named) == "fit"
    assert calkit.typst.imports_library(text)
    assert not calkit.typst.imports_library('#import "other.typ": *')
    assert calkit.typst.imports_library('#import "../calkit.typ": ckvalue')


def test_extract_loaded_paths(tmp_path):
    (tmp_path / "paper").mkdir()
    (tmp_path / "paper" / "intro.typ").write_text('#include "parts/a.typ"\n')
    (tmp_path / "paper" / "parts").mkdir()
    (tmp_path / "paper" / "parts" / "a.typ").write_text("Hi")
    text = (
        '#import "calkit.typ": *\n'
        '#import "@preview/cetz:0.3.0"\n'
        '#include "intro.typ"\n'
        '#import "/style.typ": template\n'
    )
    assert calkit.typst.extract_loaded_paths(
        text, "paper/paper.typ", wdir=str(tmp_path)
    ) == ["paper/intro.typ", "paper/parts/a.typ", "style.typ"]
    # Or read with what's given, e.g., from a Git tree, rather than from the
    # folder the process runs in, never outside the project
    files = {
        "paper/intro.typ": '#include "parts/b.typ"\n',
        "paper/parts/b.typ": '#include "/c.typ"\n#include "../../../x.typ"\n',
    }
    assert calkit.typst.extract_loaded_paths(
        text, "paper/paper.typ", read=files.get
    ) == ["paper/intro.typ", "paper/parts/b.typ", "c.typ", "style.typ"]


def test_write_library(tmp_path):
    calkit.typst.write_library("paper/paper.typ", wdir=str(tmp_path))
    fpath = tmp_path / "paper" / "calkit.typ"
    assert fpath.read_text() == calkit.typst.get_library_text()
    # Left alone when it's already right
    mtime = fpath.stat().st_mtime_ns
    calkit.typst.write_library("paper/paper.typ", wdir=str(tmp_path))
    assert fpath.stat().st_mtime_ns == mtime


def test_library(tmp_path):
    typst = pytest.importorskip("typst")
    calkit.typst.write_library("test.typ", wdir=str(tmp_path))
    # Values formatted as Python formats them, for the specs Calkit takes
    rng = random.Random(0)
    values: list = [
        0,
        1,
        -1,
        7,
        123456789,
        -42,
        0.0,
        -0.0,
        1.5,
        2.5,
        2.675,
        4.35,
        0.125,
        1.005,
        0.1 + 0.2,
        1e20,
        1e-7,
        1e16,
        123456789.0,
        1e23,
        9.995,
        0.0001234,
        99999.5,
        0.5,
        12345.6789,
    ]
    values += [rng.uniform(-1000, 1000) for _ in range(40)]
    values += [10 ** rng.uniform(-8, 12) for _ in range(40)]
    values += [
        round(rng.uniform(0, 100), rng.randint(0, 4)) for _ in range(40)
    ]
    specs = [
        "",
        ".0f",
        ".1f",
        ".2f",
        ".3f",
        ".6f",
        "+.2f",
        ",.2f",
        "_.1f",
        ".0e",
        ".2e",
        ".4E",
        ".3g",
        ".6g",
        ".1g",
        ".1%",
        ".0%",
        ".2r",
        ".3r",
        ".1r",
        ",",
        "+",
    ]
    cases = []
    for v in values:
        for spec in specs:
            cases.append((v, spec))
    for v in [0, 1, -1, 7, 123456789, -42]:
        cases += [(v, "d"), (v, ",d"), (v, "+d")]
    cases += [
        ("text", ""),
        ("text", "s"),
        (True, ""),
        (3.14159, "{value:.1f} m/s"),
    ]
    # As Typst literals, since Typst reads some JSON numbers off by one in
    # the last place

    def to_typst(v) -> str:
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, str):
            return json.dumps(v)
        return repr(v)

    items = ", ".join(f"({to_typst(v)}, {json.dumps(s)})" for v, s in cases)
    (tmp_path / "test.typ").write_text(
        '#import "calkit.typ": *\n'
        f"#metadata(({items},).map(c => _format_value(..c))) <out>\n"
    )
    got = typst.query(
        str(tmp_path / "test.typ"),
        "<out>",
        field="value",
        one=True,
        root=str(tmp_path),
    )
    got = json.loads(got)
    for (v, spec), text in zip(cases, got):
        fmt = spec if "{" in spec else ("{:" + spec + "}" if spec else None)
        assert text == format_value(v, fmt), (v, spec)


def test_document(tmp_path):
    typst = pytest.importorskip("typst")
    calkit.typst.write_library("paper/paper.typ", wdir=str(tmp_path))
    (tmp_path / "calkit.yaml").write_text(
        "results:\n  - name: metrics\n    path: results/metrics.yaml\n"
        "  - name: rms\n    path: results/m.json\n    key: fit.rms\n"
        "figures:\n  - name: fit\n    path: figures/fit.svg\n"
        "pipeline:\n  stages:\n    s:\n      outputs:\n"
        "        - path: results/fits.csv\n          kind: table\n"
        "          name: fits\n"
        "        - path: results/m.json\n          values:\n"
        "            - name: n\n              key: n\n"
    )
    (tmp_path / "results").mkdir()
    (tmp_path / "results" / "m.json").write_text(
        '{"fit": {"rms": 0.012345, "coeffs": [1.5, 2.25]}, "n": 1200}'
    )
    (tmp_path / "results" / "metrics.yaml").write_text("speed: 3.4567\n")
    (tmp_path / "results" / "fits.csv").write_text("run,k\na,1\nb,2\nc,3\n")
    (tmp_path / "figures").mkdir()
    (tmp_path / "figures" / "fit.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"/>'
    )
    (tmp_path / "paper" / "paper.typ").write_text(
        '#import "calkit.typ": *\n'
        '#ckfigure("figures/fit.svg", caption: [The fit.]) <fig-fit>\n'
        '#cktable("results/fits.csv", caption: [Fits.], rows: 2) <tbl-fits>\n'
        "#metadata((\n"
        '  ckvalue("results/m.json", "fit.rms", format: ".3f"),\n'
        '  ckvalue("results/m.json", "fit.coeffs.-1"),\n'
        '  ckvalue("results/m.json", "n", format: ",d"),\n'
        '  ckvalue("metrics", "speed", format: ".2r"),\n'
        '  ckvalue("results/m.json", "missing"),\n'
        '  ckvalue("rms", format: ".2f"),\n'
        '  ckvalue("n", format: ",d"),\n'
        ")) <out>\n"
        "@fig-fit and @tbl-fits\n"
        '#ckfigure("fit") <fig-named>\n'
        '#cktable("fits", rows: 1) <tbl-named>\n'
    )
    got = json.loads(
        typst.query(
            str(tmp_path / "paper" / "paper.typ"),
            "<out>",
            field="value",
            one=True,
            root=str(tmp_path),
        )
    )
    assert got == ["0.012", "2.25", "1,200", "3.5", "??", "0.01", "1,200"]
    figures = typst.query(
        str(tmp_path / "paper" / "paper.typ"), "figure", root=str(tmp_path)
    )
    assert [f["kind"] for f in json.loads(figures)] == ["image", "table"] * 2
    # In the hub's editor, a component links to where it came from
    svg = typst.compile(
        str(tmp_path / "paper" / "paper.typ"),
        format="svg",
        root=str(tmp_path),
        sys_inputs={"calkit-preview": "1"},
    )
    svg = svg[0] if isinstance(svg, list) else svg
    assert b"calkit:figures/fit.svg" in svg
    # What the project doesn't have yet shows as missing, as the editor says
    (tmp_path / "figures" / "fit.svg").unlink()
    (tmp_path / "results" / "m.json").unlink()
    got = json.loads(
        typst.query(
            str(tmp_path / "paper" / "paper.typ"),
            "<out>",
            field="value",
            one=True,
            root=str(tmp_path),
            sys_inputs={
                "calkit-missing": json.dumps(
                    ["figures/fit.svg", "results/m.json"]
                )
            },
        )
    )
    assert got == ["??", "??", "??", "3.5", "??", "??", "??"]
