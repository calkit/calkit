"""Tests for ``calkit.typst``."""

import json
import random
import re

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
        # Not a comment, but a URL, which Typst links
        ("include", "a b.txt", None, None, 10),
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
    assert not calkit.typst.imports_library('#import "@preview/x/calkit.typ"')
    assert calkit.typst.get_library_paths(
        '#import "/calkit.typ": *', "paper/paper.typ"
    ) == ["calkit.typ"]
    # Where each file importing the library looks for it
    assert calkit.typst.get_library_paths(text, "paper/paper.typ") == [
        "paper/calkit.typ"
    ]
    assert calkit.typst.get_library_paths(
        '#import "../calkit.typ": *\n#import "/lib/calkit.typ": ckvalue\n'
        '// #import "old/calkit.typ": *\n',
        "paper/ch/one.typ",
    ) == ["paper/calkit.typ", "lib/calkit.typ"]
    # Typst's own reads, where the path is written out
    assert calkit.typst.extract_read_paths(
        '#image("fig.png", width: 50%)\n'
        '#let data = csv("/results/fits.csv")\n'
        '#json("../shared/m.json") #yaml(name) #myimage("no.png")\n'
        '// #image("old.png")\n'
        '#bibliography(("refs.bib", "/more.yml"))\n'
        '#read("../../outside.txt")\n',
        "paper/paper.typ",
    ) == [
        "paper/fig.png",
        "results/fits.csv",
        "shared/m.json",
        "paper/refs.bib",
        "more.yml",
    ]
    # Nothing outside the project, e.g., a drive or another machine's share,
    # which Windows would reach
    outside = [
        calkit.typst.Component("figure", src, None, None, 1)
        for src in ["/C:/Users/x.png", "\\\\host\\share\\x.png", "../x.png"]
    ]
    assert [calkit.typst.get_component_path(c) for c in outside] == [None] * 3
    assert (
        calkit.typst.get_library_paths(
            '#import "/C:/Users/me/calkit.typ": *', "paper.typ"
        )
        == []
    )
    # Unclosed calls take no longer than closed ones, rather than each
    # scanning to the end
    import time

    start = time.perf_counter()
    found = calkit.typst.extract_components('#ckvalue("a", "b"' * 20000)
    assert len(found) == 20000
    assert time.perf_counter() - start < 5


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
    assert calkit.typst.write_library("paper/calkit.typ", wdir=str(tmp_path))
    fpath = tmp_path / "paper" / "calkit.typ"
    content = calkit.typst.get_library_text()
    assert fpath.read_text() == content
    # Saying which Calkit wrote it
    assert content.startswith("// Written by Calkit 0.")
    # Left alone when it's already right
    mtime = fpath.stat().st_mtime_ns
    assert calkit.typst.write_library("paper/calkit.typ", wdir=str(tmp_path))
    assert fpath.stat().st_mtime_ns == mtime
    # An older one Calkit wrote is brought up to date
    fpath.write_text("// Written by Calkit; old\n")
    assert calkit.typst.write_library("paper/calkit.typ", wdir=str(tmp_path))
    assert fpath.read_text() == calkit.typst.get_library_text()
    # But one a newer Calkit wrote is kept, with a warning, so no one is
    # held back by a collaborator's older version
    newer = re.sub("Calkit [^;]+", "Calkit 99.0.0", content, count=1)
    newer += "#let new = 1\n"
    fpath.write_text(newer)
    with pytest.warns(UserWarning, match="newer Calkit"):
        assert calkit.typst.write_library(
            "paper/calkit.typ", wdir=str(tmp_path)
        )
    assert fpath.read_text() == newer
    # And one differing only in the version that wrote it is left alone
    same = re.sub("Calkit [^;]+", "Calkit 0.0.1", content, count=1)
    fpath.write_text(same)
    assert calkit.typst.write_library("paper/calkit.typ", wdir=str(tmp_path))
    assert fpath.read_text() == same
    # Someone's own isn't replaced, nor is anything through a link
    fpath.write_text("#let mine = 1\n")
    assert not calkit.typst.write_library(
        "paper/calkit.typ", wdir=str(tmp_path)
    )
    assert fpath.read_text() == "#let mine = 1\n"
    (tmp_path / "target.typ").write_text("x")
    (tmp_path / "linked").mkdir()
    (tmp_path / "linked" / "calkit.typ").symlink_to(tmp_path / "target.typ")
    assert not calkit.typst.write_library(
        "linked/calkit.typ", wdir=str(tmp_path)
    )
    assert (tmp_path / "target.typ").read_text() == "x"
    # Or through a linked folder
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    (tmp_path / "lib").symlink_to(outside)
    assert not calkit.typst.write_library("lib/calkit.typ", wdir=str(tmp_path))
    assert not (outside / "calkit.typ").exists()


def test_library(tmp_path):
    typst = pytest.importorskip("typst")
    calkit.typst.write_library("calkit.typ", wdir=str(tmp_path))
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
        # The rest of Python's mini-language
        (1.5, "10.2f"),
        (1.5, "<8"),
        (1.5, "*^9.1f"),
        (-1.5, "=+10.2f"),
        (1.5, "08.3f"),
        (-1234.5, "012,.1f"),
        (1.5, " .2f"),
        (-0.0001, "z.2f"),
        (255, "x"),
        (255, "#010X"),
        (1234567, "_b"),
        (12345678, "n"),
        (3.5, "n"),
        (100.0, ".2"),
        (1.0, ".2"),
        (0.5, ".1"),
        (1.0, "#.0f"),
        (1.0, "#g"),
        ("ab", ">5"),
        ("ab", "05"),
        ("abcdef", ".3s"),
        (True, ">6"),
        (True, ".2f"),
        (False, "d"),
        (1234.5, "010,.2r"),
        (1234.5, ">10.2r"),
        (1.0, "{{x}} {value:.1f}"),
        (1.5, "{0:.2f} and {value!s:>6}"),
        ("ab", "{value!r}"),
        (None, "{value}"),
        ([1, 2], ""),
        # What Python can't format
        (1.5, "d"),
        (1e300, "d"),
        (1, ".2d"),
        (1.5, "x"),
        ("ab", "+"),
        (1.5, "{} and {}"),
        (1.5, "{x}"),
        (1.5, "a } b"),
    ]
    # As Typst literals, since Typst reads some JSON numbers off by one in
    # the last place

    def to_typst(v) -> str:
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, str):
            return json.dumps(v)
        if v is None:
            return "none"
        if isinstance(v, list):
            return "(" + ", ".join(to_typst(x) for x in v) + ",)"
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
        fmt = (
            spec
            if "{" in spec or "}" in spec
            else ("{:" + spec + "}" if spec else None)
        )
        # What Python can't format, which stops the document compiling
        try:
            expected = format_value(v, fmt)
        except (ValueError, TypeError, KeyError, IndexError):
            expected = None
        assert text == expected, (v, spec)


def test_document(tmp_path):
    typst = pytest.importorskip("typst")
    calkit.typst.write_library("paper/calkit.typ", wdir=str(tmp_path))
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
        '{"fit": {"rms": 0.012345, "coeffs": [1.5, 2.25]}, "n": 1200, '
        '"x": -943.3050469559873, "sweep": {"back_off_1.50_k": {"n": 3}}, '
        '"none": null}'
    )
    (tmp_path / "results" / "metrics.yaml").write_text("speed: 3.4567\n")
    # Ragged, with a quoted field across lines
    (tmp_path / "results" / "fits.csv").write_text(
        '\ufeffrun,k\na,1,extra\n"b\nc",2\nc\n',
        encoding="utf-8",
    )
    (tmp_path / "figures").mkdir()
    (tmp_path / "figures" / "fit.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"/>'
    )
    (tmp_path / "paper" / "paper.typ").write_text(
        '#import "calkit.typ": *\n'
        '#ckfigure("figures/fit.svg", caption: [The fit.]) <fig-fit>\n'
        '#cktable("results/fits.csv", caption: [Fits.], rows: 2) <tbl-fits>\n'
        '#cktable("results/fits.csv", rows: none)\n'
        "#metadata((\n"
        '  ckvalue("results/m.json", "fit.rms", format: ".3f"),\n'
        '  ckvalue("results/m.json", "fit.coeffs.-1"),\n'
        '  ckvalue("results/m.json", "n", format: ",d"),\n'
        '  ckvalue("metrics", "speed", format: ".2r"),\n'
        '  ckvalue("results/m.json", "missing"),\n'
        '  ckvalue("rms", format: ".2f"),\n'
        '  ckvalue("n", format: ",d"),\n'
        # Exactly as JSON has it, which Typst's own JSON reader gets wrong
        '  ckvalue("results/m.json", "x"),\n'
        # A key with dots, as resolve_key finds it
        '  ckvalue("results/m.json", "sweep.back_off_1.50_k.n"),\n'
        '  ckvalue("results/m.json", "none"),\n'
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
    assert got == [
        "0.012",
        "2.25",
        "1,200",
        "3.5",
        "??",
        "0.01",
        "1,200",
        "-943.3050469559873",
        "3",
        "null",
    ]
    # A value that can't be formatted, e.g., with an unknown code, stops it
    # compiling, saying why, as a Quarto document's stops rendering
    bad = tmp_path / "paper" / "bad.typ"
    bad.write_text(
        '#import "calkit.typ": *\n#ckvalue("results/m.json", "n", format: ".2q")\n'
    )
    with pytest.raises(
        Exception, match="Can't format 'n' in 'results/m.json'"
    ):
        typst.compile(str(bad), root=str(tmp_path))
    # The ragged table's header and 2 rows, filled out to its widest
    tables = json.loads(
        typst.query(
            str(tmp_path / "paper" / "paper.typ"), "table", root=str(tmp_path)
        )
    )
    assert len(tables[0]["columns"]) == 3
    assert len(tables[0]["children"]) == 1 + 2 * 3
    # Or all of them, and a note says when it's cut short
    assert len(tables[1]["children"]) == 1 + 3 * 3
    notes = json.loads(
        typst.query(
            str(tmp_path / "paper" / "paper.typ"), "emph", root=str(tmp_path)
        )
    )
    assert [n["body"]["text"] for n in notes] == [
        "First 2 rows of results/fits.csv",
        "First row of results/fits.csv",
    ]
    figures = typst.query(
        str(tmp_path / "paper" / "paper.typ"), "figure", root=str(tmp_path)
    )
    assert [f["kind"] for f in json.loads(figures)] == [
        "image",
        "table",
        "table",
        "image",
        "table",
    ]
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
    assert got == ["??", "??", "??", "3.5"] + ["??"] * 6
    # As the typst stage says it
    got = json.loads(
        typst.query(
            str(tmp_path / "paper" / "paper.typ"),
            "<out>",
            field="value",
            one=True,
            root=str(tmp_path),
            sys_inputs={"calkit-missing": "figures/fit.svg:results/m.json"},
        )
    )
    assert got == ["??", "??", "??", "3.5"] + ["??"] * 6
