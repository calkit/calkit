"""Tests for ``calkit.latex``."""

import gzip
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

import calkit.latex
import calkit.resources


def test_set_content_id(tmp_dir):
    import hashlib
    import re

    def pdf(section: bytes) -> bytes:
        # Just enough of a file for the trailer to be found, its
        # cross-reference section last and pointed to by startxref
        body = b"%PDF-1.5\n1 0 obj\n<< /Type /Catalog >>\nendobj\n"
        return (
            body + section + b"startxref\n" + str(len(body)).encode() + b"\n"
            b"%%EOF\n"
        )

    table = (
        b"xref\n0 2\n0000000000 65535 f \n0000000009 00000 n \n"
        b"trailer\n<< /Size 2 /Root 1 0 R >>\n"
    )
    # A cross-reference stream whose data happens to hold '/ID'
    stream = (
        b"2 0 obj\n<< /Type /XRef /Size 3 /Length 4 >>\nstream\n/ID \n"
        b"endstream\nendobj\n"
    )
    for section in [table, stream]:
        data = pdf(section)
        Path("main.pdf").write_bytes(data)
        assert calkit.latex.set_content_id("main.pdf")
        out = Path("main.pdf").read_bytes()
        digest = hashlib.md5(data).hexdigest().upper()
        assert f"<< /ID [<{digest}> <{digest}>]".encode() in out
        # Inside the last section's dictionary, which every offset precedes
        m = re.search(rb"startxref\n(\d+)", out)
        assert m is not None
        assert out[int(m.group(1)) :].startswith(section[:6])
        assert out.index(b"/ID") > int(m.group(1))
        # An ID is left alone, so a second pass changes nothing
        assert not calkit.latex.set_content_id("main.pdf")
        assert Path("main.pdf").read_bytes() == out
    # A file that isn't a PDF is left alone
    Path("main.pdf").write_bytes(b"not a PDF")
    assert not calkit.latex.set_content_id("main.pdf")


def test_is_latex_env():
    assert calkit.latex.is_latex_env({"kind": "texlive"})
    assert calkit.latex.is_latex_env(
        {"kind": "docker", "image": calkit.latex.DEFAULT_LATEX_IMAGE}
    )
    assert calkit.latex.is_latex_env(
        {"kind": "docker", "image": "texlive/texlive:latest-full"}
    )
    assert not calkit.latex.is_latex_env({"kind": "docker", "image": "python"})
    assert not calkit.latex.is_latex_env({"kind": "docker"})
    assert not calkit.latex.is_latex_env({"kind": "uv", "path": "texlive"})


def test_localize_synctex(tmp_dir):
    # Nothing to localize is not an error
    assert (
        calkit.latex.localize_synctex("paper/main.synctex.gz", "paper")
        is False
    )
    os.makedirs("paper")
    # Both exist, and the relative input is the paper's own
    for path in ("paper/main.tex", "paper/section.tex", "section.tex"):
        with open(path, "w") as f:
            f.write("\\documentclass{article}\n")
    with gzip.open("paper/main.synctex.gz", "wt") as f:
        f.write(
            "SyncTeX Version:1\n"
            "Input:1:/work/paper/./main.tex\n"
            "Input:2:/usr/local/texlive/2025/tex/latex/base/article.cls\n"
            "Input:3:./section.tex\n"
            "Content:\n"
        )
    assert (
        calkit.latex.localize_synctex("paper/main.synctex.gz", "paper") is True
    )
    with gzip.open("paper/main.synctex.gz", "rt") as f:
        text = f.read()
    here = Path(".").resolve()
    assert f"Input:1:{(here / 'paper/main.tex').as_posix()}" in text
    assert f"Input:3:{(here / 'paper/section.tex').as_posix()}" in text
    # A file the project doesn't have is left alone
    assert "Input:2:/usr/local/texlive/2025/tex/latex/base/article.cls" in text
    # Already local
    assert (
        calkit.latex.localize_synctex("paper/main.synctex.gz", "paper")
        is False
    )


def test_ck_components(tmp_dir):
    with open("calkit.yaml", "w") as f:
        f.write("name: test\n")
    os.makedirs("results")
    with open("results/metrics.json", "w") as f:
        json.dump(
            {"rmse": 0.123456, "n_runs": 42, "fit": {"slope": 1.2345}}, f
        )
    os.makedirs("figures")
    with open("figures/plot.png", "wb") as f:
        f.write(b"png")
    os.makedirs("tables")
    with open("tables/summary.tex", "w") as f:
        f.write("\\begin{tabular}{l}\\end{tabular}\n")
    with open("tables/cases.csv", "w") as f:
        f.write('case,n,rate\nrun_a,3,0.5\nb,4,"1,2"\nc\n2024_01,5,inf\n')
    with open("results/sentence.tex", "w") as f:
        f.write("We ran 42 trials.\n")
    os.makedirs("paper/sections")
    with open("paper/sections/results.tex", "w") as f:
        f.write("Error: \\ckvalue[.2f]{results/metrics.json}{rmse}.\n")
    with open("paper/main.tex", "w") as f:
        f.write(
            "\\documentclass{article}\n"
            "\\usepackage{calkit}\n"
            "\\begin{document}\n"
            "\\input{sections/results}\n"
            "\\ckfigure[width=0.5\\textwidth]{figures/plot.png}\n"
            "\\cktable{tables/summary.tex}\n"
            "\\cktable[headers={Case, {$n$ [-]}}, formats={,d}]"
            "{tables/cases.csv}\n"
            "\\ckinclude{results/sentence}\n"
            "Slope: \\ckvalue{results/metrics.json}{fit.slope},\n"
            "runs: \\ckvalue{results/metrics.json}{n_runs}.\n"
            "% \\ckfigure{figures/commented.png}\n"
            "\\ckvalue{results/metrics.json}{nope}\n"
            "\\ckfigure{figures/not-yet.png}\n"
            "\\end{document}\n"
        )
    # Inputs count, comments don't, and nothing repeats, with options in
    # nested braces
    loads, components = calkit.latex.read_ck_usage("paper/main.tex")
    assert loads
    assert [(c.kind, c.path, c.key, c.format) for c in components] == [
        ("value", "results/metrics.json", "rmse", ".2f"),
        ("figure", "figures/plot.png", None, ""),
        ("table", "tables/summary.tex", None, ""),
        ("table", "tables/cases.csv", None, ""),
        ("include", "results/sentence", None, ""),
        ("value", "results/metrics.json", "fit.slope", ""),
        ("value", "results/metrics.json", "n_runs", ""),
        ("value", "results/metrics.json", "nope", ""),
        ("figure", "figures/not-yet.png", None, ""),
    ]
    # An input isn't a document of its own
    docs = calkit.latex.root_documents("paper")
    assert [Path(d).as_posix() for d in docs] == ["paper/main.tex"]
    problems = calkit.latex.map_ck_components("paper")
    assert len(problems) == 2
    assert "results/metrics.json has no nope" in problems
    assert any("figures/not-yet.png" in p for p in problems)
    with open("paper/_calkit/figures/plot.png", "rb") as f:
        assert f.read() == b"png"
    assert os.path.isfile("paper/_calkit/tables/summary.tex")
    # Any TeX a stage writes, found like a table without its extension
    assert os.path.isfile("paper/_calkit/results/sentence.tex")
    with open("paper/_calkit/values.tex") as f:
        values = f.read()
    # Numbers are written in full, since calkit.sty formats them, so a format
    # can change without anything being brought in again
    assert "\\cksetvalue{results/metrics.json}{rmse}{n}{0.123456}" in values
    assert "\\cksetvalue{results/metrics.json}{fit.slope}{n}{1.2345}" in values
    assert "\\cksetvalue{results/metrics.json}{n_runs}{n}{42}" in values
    assert ".2f" not in values
    # Where TeX finds a file is only written for one named without an
    # extension
    assert values.count("cksetfile") == 1
    assert "\\cksetfile{results/sentence}{results/sentence.tex}" in values
    # A CSV table's cells are written for calkit.sty to lay out, with what
    # the document says, rather than the file being copied: numbers as
    # written, text escaped, numbers' columns to the right, and short rows
    # filled out, with the first row again as a row, for a file without
    # headings
    assert not os.path.exists("paper/_calkit/tables/cases.csv")
    assert (
        "\\cksettable{tables/cases.csv}{lrl}{{case}{n}{rate}}"
        "{case&n&rate\\\\}{run\\_a&\\ck@cell{2}{3}&\\ck@cell{3}{0.5}\\\\"
        "b&\\ck@cell{2}{4}&1,2\\\\c&&\\\\"
        "2024\\_01&\\ck@cell{2}{5}&inf\\\\}\n"
    ) in values
    # Text is escaped, and only numbers are formatted
    assert calkit.latex.tex_value("run_a") == ("t", "run\\_a")
    assert calkit.latex.tex_value(True) == ("t", "True")
    assert calkit.latex.tex_value(float("nan")) == ("t", "nan")
    assert calkit.latex.tex_value([3]) == ("n", "3")
    assert calkit.latex.tex_value(1e-05) == ("n", "1e-05")
    # No link base without knowing whose project it is, even from a remote,
    # which differs between clones
    assert "cklinkbase" not in values
    subprocess.run(["git", "init", "-q"], check=True)
    subprocess.run(
        ["git", "remote", "add", "origin", "https://github.com/fork/test.git"],
        check=True,
    )
    calkit.latex.map_ck_components("paper")
    with open("paper/_calkit/values.tex") as f:
        assert "cklinkbase" not in f.read()
    with open("calkit.yaml", "w") as f:
        f.write("name: test\nowner: someone\n")
    calkit.latex.map_ck_components("paper")
    with open("paper/_calkit/values.tex") as f:
        assert "\\cklinkbase{https://calkit.io/someone/test}" in f.read()
    with open("calkit.yaml", "a") as f:
        f.write("hub: calkit.example.edu\n")
    calkit.latex.map_ck_components("paper")
    with open("paper/_calkit/values.tex") as f:
        values = f.read()
    assert "\\cklinkbase{https://calkit.example.edu/someone/test}" in values
    # Kept out of Git without touching the project's own .gitignore
    with open("paper/_calkit/.gitignore") as f:
        assert f.read().strip().endswith("*")
    # And says not to edit it, which is all Overleaf shows
    with open("paper/_calkit/README.md") as f:
        assert "Don't edit" in f.read()
    assert os.path.isfile("paper/calkit.sty")
    # Unchanged content isn't rewritten, so latexmk has nothing to redo
    mtime = os.stat("paper/_calkit/values.tex").st_mtime_ns
    calkit.latex.map_ck_components("paper")
    assert os.stat("paper/_calkit/values.tex").st_mtime_ns == mtime
    # What's no longer included is removed, along with its emptied folder
    with open("paper/main.tex") as f:
        main = f.read()
    with open("paper/main.tex", "w") as f:
        f.write(main.replace("\\cktable{tables/summary.tex}\n", ""))
    calkit.latex.map_ck_components("paper")
    assert not os.path.exists("paper/_calkit/tables")
    assert os.path.isfile("paper/_calkit/figures/plot.png")
    # A document that doesn't load calkit.sty gets nothing, since its
    # commands couldn't compile
    os.makedirs("other")
    with open("other/main.tex", "w") as f:
        f.write(
            "\\documentclass{article}\n"
            "\\usepackage{amsmath}\n"
            "\\ckvalue{results/metrics.json}{rmse}\n"
        )
    assert calkit.latex.read_ck_usage("other/main.tex") == (False, [])
    assert calkit.latex.map_ck_components("other") == []
    assert os.listdir("other") == ["main.tex"]
    # One that does gets it before including anything, so it compiles, e.g.,
    # after loading it on Overleaf, including from a list of packages
    with open("other/main.tex", "w") as f:
        f.write("\\documentclass{article}\n\\usepackage{amsmath, calkit}\n")
    assert calkit.latex.map_ck_components("other") == []
    assert os.path.isfile("other/calkit.sty")
    assert os.path.isfile("other/_calkit/values.tex")
    # A folder with no documents gets nothing
    os.makedirs("figures-only")
    assert calkit.latex.map_ck_components("figures-only") == []
    assert os.listdir("figures-only") == []

    # Nothing outside the project is read, however it's named, and a figure
    # or table can be named without its extension, the way TeX finds it
    def component_path(path: str, kind: str = "value") -> tuple:
        return calkit.latex.component_path(
            calkit.latex.CkComponent(kind, path),
            lambda rel: (
                rel
                in {
                    "figures/plot.png",
                    "figures/fit_1.5.pdf",
                    "tables/summary.tex",
                    "results/m.json",
                    ".calkit/notebooks/outputs/nbs/fit.ipynb/values.json",
                }
            ),
        )

    assert component_path("../secret.json") == (
        None,
        "../secret.json is outside the project",
    )
    assert component_path("/etc/secret.json")[0] is None
    assert component_path("C:\\secret.json")[0] is None
    assert component_path("results/../results/m.json") == (
        None,
        "results/../results/m.json can't include '..'",
    )
    assert component_path("figures/plot", "figure") == (
        "figures/plot.png",
        None,
    )
    assert component_path("tables/summary", "table") == (
        "tables/summary.tex",
        None,
    )
    assert component_path("results/m")[0] is None
    # A dot in a name isn't taken for an extension
    assert component_path("figures/fit_1.5", "figure")[0] == (
        "figures/fit_1.5.pdf"
    )
    # A value cited from a notebook is one its cells make, saved beside it,
    # which says what to do before it's been saved
    assert component_path("nbs/fit.ipynb") == (
        ".calkit/notebooks/outputs/nbs/fit.ipynb/values.json",
        None,
    )
    assert component_path("other.ipynb") == (
        None,
        "No values saved from other.ipynb yet; add it as a cell output "
        "and run the pipeline",
    )
    # The same can be worked out without the files on disk, e.g., from the
    # hub's copy of a repo, with figures stored with DVC fetched by name
    plan = calkit.latex.plan_ck_components(
        [
            calkit.latex.CkComponent("figure", "figures/plot"),
            calkit.latex.CkComponent("value", "results/m.json", "x"),
            calkit.latex.CkComponent("table", "README.md"),
        ],
        is_file=lambda rel: (
            rel in {"figures/plot.png", "results/m.json", "README.md"}
        ),
        read_text=lambda rel: '{"x": 2}',
    )
    assert plan.files == {"figures/plot.png": True}
    assert "\\cksetfile{figures/plot}{figures/plot.png}" in plan.values
    assert "\\cksetvalue{results/m.json}{x}{n}{2}" in plan.values
    assert plan.problems == ["README.md has a name Calkit uses in _calkit"]
    # A CSV table stored with DVC and not pulled keeps its cells from the
    # values given, and one named without its extension is found
    kept = "\\cksettable{tables/t}{l}{{a}}{a\\\\}{x\\\\}\n"
    plan = calkit.latex.plan_ck_components(
        [
            calkit.latex.CkComponent("table", "tables/t"),
            calkit.latex.CkComponent("table", "tables/u.tsv"),
            calkit.latex.CkComponent("table", "tables/v.csv"),
            # A table's cells aren't values
            calkit.latex.CkComponent("value", "tables/v.csv", "1.1"),
        ],
        is_file=lambda rel: rel == "tables/v.csv",
        read_text=lambda rel: "a,b\n1,2\n",
        is_tracked=lambda rel: rel in {"tables/t.csv", "tables/u.tsv"},
        previous_values="%% x\n" + kept,
    )
    assert plan.files == {}
    assert kept in plan.values
    assert "\\cksettable{tables/v.csv}" in plan.values
    assert plan.problems == [
        "tables/u.tsv is stored with DVC and not pulled",
        "1.1 from tables/v.csv: Cannot read a value from tables/v.csv: "
        "only JSON, "
        "YAML, and TOML results files are supported",
    ]
    # A format calkit.sty doesn't know is warned about once, unlike its
    # own and siunitx options
    plan = calkit.latex.plan_ck_components(
        [
            calkit.latex.CkComponent("value", "r.json", "x", format=fmt)
            for fmt in [
                ".2f",
                ",d",
                ".2r",
                ".2m",
                ".1\\%",
                "+.2f",
                "+.0\\%",
                "+.2m",
                ",.0\\%",
                "-.2f",
                "round-mode=places",
                ".2q",
                ".2q",
                "+.2q",
            ]
        ]
        + [
            calkit.latex.CkComponent(
                "value", "ref:liu", "s", format="abc", ref=("liu", "s")
            )
        ],
        is_file=lambda rel: True,
        read_text=lambda rel: '{"x": 1}',
    )
    assert [p for p in plan.problems if "format" in p] == [
        "Unknown format '.2q' for x from r.json; shown unformatted",
        "Unknown format '+.2q' for x from r.json; shown unformatted",
        "Unknown format 'abc' for 's' quoted from 'liu'; shown unformatted",
    ]
    # Nothing is read through a link out of the project, e.g., one committed
    # to Git, though one within it is fine, as is one into DVC's cache,
    # wherever that's kept, and a name Calkit uses in _calkit can't be
    # included
    if sys.platform != "win32":
        outside = tempfile.mkdtemp()
        with open(os.path.join(outside, "secret.json"), "w") as f:
            f.write('{"key": "hunter2"}')
        cache = tempfile.mkdtemp()
        with open(os.path.join(cache, "cached.png"), "wb") as fb:
            fb.write(b"cached")
        os.makedirs(".dvc", exist_ok=True)
        with open(".dvc/config", "w") as f:
            f.write(f"[cache]\n    dir = {cache}\n")
        os.symlink(os.path.join(outside, "secret.json"), "results/secret.json")
        os.symlink(os.path.abspath("figures/plot.png"), "figures/inside.png")
        os.symlink(os.path.join(cache, "cached.png"), "figures/cached.png")
        with open("values.tex", "w") as f:
            f.write("A table")
        os.makedirs("linked")
        with open("linked/main.tex", "w") as f:
            f.write(
                "\\documentclass{article}\n\\usepackage{calkit}\n"
                "\\ckvalue{results/secret.json}{key}\n"
                "\\ckfigure{figures/inside.png}\n"
                "\\ckfigure{figures/cached.png}\n"
                "\\cktable{values.tex}\n"
            )
        problems = calkit.latex.map_ck_components("linked")
        assert "results/secret.json links outside the project" in problems
        assert "values.tex has a name Calkit uses in _calkit" in problems
        with open("linked/_calkit/values.tex") as f:
            assert "hunter2" not in f.read()
        with open("linked/_calkit/figures/cached.png", "rb") as fb:
            assert fb.read() == b"cached"
        assert os.path.isfile("linked/_calkit/figures/inside.png")
        # Nor is anything written, changed, or removed through a link, e.g.,
        # _calkit, or a folder in it
        shutil.rmtree("linked/_calkit")
        os.symlink(outside, "linked/_calkit")
        assert calkit.latex.map_ck_components("linked") == [
            os.path.join("linked", "_calkit")
            + " is a link, so Calkit won't write there"
        ]
        assert os.listdir(outside) == ["secret.json"]
        os.remove("linked/_calkit")
        os.makedirs("linked/_calkit")
        os.symlink(outside, "linked/_calkit/figures")
        problems = calkit.latex.map_ck_components("linked")
        assert "figures/inside.png would be copied through a link" in problems
        assert os.listdir(outside) == ["secret.json"]
    # Every document in a folder is mapped together, including one named
    # because its \documentclass is in a file it inputs, and an input's
    # inputs are read from where TeX compiles
    os.makedirs("more/front")
    with open("more/front/preamble.tex", "w") as f:
        f.write("\\documentclass{article}\n\\usepackage[final]{calkit}\n")
    with open("more/a.tex", "w") as f:
        f.write("\\input{front/preamble}\n\\ckfigure{figures/plot}\n")
    with open("more/b.tex", "w") as f:
        f.write(
            "\\documentclass{article}\n"
            "\\RequirePackage{calkit}\n"
            "\\ckvalue{../outside.json}{secret}\n"
            "\\ckvalue{/etc/outside.json}{secret}\n"
            "\\ckvalue{results/metrics.json}{rmse}\n"
            "\\input{front/nested}\n"
        )
    with open("more/front/nested.tex", "w") as f:
        f.write("\\input{front/deeper}\n")
    with open("more/front/deeper.tex", "w") as f:
        f.write("\\cktable{tables/summary}\n")
    problems = calkit.latex.map_ck_components("more/a.tex")
    assert "../outside.json is outside the project" in problems
    assert "/etc/outside.json is outside the project" in problems
    assert os.path.isfile("more/_calkit/figures/plot.png")
    assert os.path.isfile("more/_calkit/tables/summary.tex")
    with open("more/_calkit/values.tex") as f:
        values = f.read()
    assert "secret" not in values
    assert "\\cksetfile{figures/plot}{figures/plot.png}" in values
    assert "\\cksetvalue{results/metrics.json}{rmse}{n}{0.123456}" in values
    # A read-only copy, e.g., of a file from DVC's cache, is still updated
    os.chmod("more/_calkit/figures/plot.png", 0o444)
    with open("figures/plot.png", "wb") as f:
        f.write(b"png, made again")
    calkit.latex.map_ck_components("more/a.tex")
    with open("more/_calkit/figures/plot.png", "rb") as f:
        assert f.read() == b"png, made again"
    # What's stored with DVC is only looked up for what isn't here, since
    # listing it is slow
    asked: list[str] = []
    calkit.latex.map_ck_components(
        "more/a.tex",
        is_tracked=lambda rel: bool(asked.append(rel)),
    )
    assert asked == []
    # One stored with DVC but not pulled, e.g., on the hub, is still found
    # where it would be, and a copy already there is kept
    os.remove("tables/summary.tex")
    calkit.latex.map_ck_components(
        "more/a.tex",
        is_tracked=lambda rel: rel == "tables/summary.tex",
    )
    with open("more/_calkit/values.tex") as f:
        assert "\\cksetfile{tables/summary}{tables/summary.tex}" in f.read()
    assert os.path.isfile("more/_calkit/tables/summary.tex")
    # A value whose file isn't pulled is kept from the values given, e.g.,
    # Overleaf's, or else the ones being replaced
    os.rename("results/metrics.json", "metrics.json.bak")

    def is_tracked(rel: str) -> bool:
        return rel in {"tables/summary.tex", "results/metrics.json"}

    for previous in [
        "\\cksetvalue{results/metrics.json}{rmse}{n}{0.5}\n",
        None,
    ]:
        problems = calkit.latex.map_ck_components(
            "more/a.tex",
            is_tracked=is_tracked,
            previous_values=previous,
        )
        assert not any("metrics" in p for p in problems)
        with open("more/_calkit/values.tex") as f:
            assert "{results/metrics.json}{rmse}{n}{0.5}" in f.read()
    problems = calkit.latex.map_ck_components(
        "more/a.tex",
        is_tracked=is_tracked,
        previous_values="",
    )
    assert "results/metrics.json is stored with DVC and not pulled" in problems
    os.rename("metrics.json.bak", "results/metrics.json")
    problems = calkit.latex.map_ck_components("more/a.tex")
    assert "tables/summary is not in the project yet" in problems
    with open("more/_calkit/values.tex") as f:
        assert "tables/summary" not in f.read()
    # Once no document loads calkit.sty, the folder goes, and so does
    # calkit.sty, since Calkit wrote it
    os.chmod("more/_calkit/figures/plot.png", 0o444)
    for name in ["a", "b"]:
        with open(f"more/{name}.tex", "w") as f:
            f.write("\\documentclass{article}\n")
    assert calkit.latex.map_ck_components("more") == []
    assert not os.path.exists("more/_calkit")
    assert not os.path.exists("more/calkit.sty")
    # But not one of the user's own
    with open("more/calkit.sty", "w") as f:
        f.write("\\ProvidesPackage{calkit}\n")
    calkit.latex.map_ck_components("more")
    assert os.path.isfile("more/calkit.sty")


def test_ck_release(tmp_dir):
    import calkit.releases

    def write_project(releases: dict, bib: str) -> None:
        with open("calkit.yaml", "w") as f:
            calkit.ryaml.dump(
                {
                    "name": "test",
                    "references": [{"path": "references.bib"}],
                    "releases": releases,
                },
                f,
            )
        with open("references.bib", "w") as f:
            f.write(bib)

    def make_entry(record_id: int, doi: str) -> str:
        return calkit.releases.create_bibtex(
            authors=[{"first_name": "Jane", "last_name": "Doe"}],
            release_date="2026-12-01",
            title="Test project",
            doi=doi,
            record_id=record_id,
            service="caltechdata",
        )

    def map_paper() -> tuple[list[str], list[str]]:
        problems = calkit.latex.map_ck_components("paper")
        with open("paper/_calkit/values.tex") as f:
            lines = [ln for ln in f.read().splitlines() if "release" in ln]
        return problems, lines

    def find_key(
        name: str,
        releases: dict,
        files: dict[str, str],
        references: list | None = None,
        bibliography_paths: list[str] | None = None,
    ) -> tuple[str | None, str | None]:
        return calkit.latex.find_release_citation_key(
            name,
            {
                "releases": releases,
                "references": references or [{"path": p} for p in files],
            },
            lambda path: files[path],
            bibliography_paths,
        )

    os.makedirs("paper")
    # A name is read as TeX reads it: after a line end but not a blank
    # line, and right after the star, and another command isn't this one
    for text, names in [
        ("\\ckreleasenotes[v0.5] \\ckrelease@x", []),
        ("\\ckrelease\n[v0.9]", ["v0.9"]),
        ("\\ckrelease\n\n[Note] as its own paragraph", [""]),
        ("\\ckrelease*\n\n[Note] and \\ckrelease* [sic]", [""]),
        ("\\ckrelease\n\n*Corresponding author", [""]),
        ("\\ckrelease\n  *[v0.9] and \\ckrelease [v1]", ["v0.9", "v1"]),
    ]:
        with open("paper/names.tex", "w") as f:
            f.write(
                "\\documentclass{article}\n\\usepackage{calkit}\n"
                f"\\begin{{document}}\n{text}\n\\end{{document}}\n"
            )
        assert calkit.latex.find_release_names("paper/names.tex") == names
    os.remove("paper/names.tex")
    with open("paper/availability.tex", "w") as f:
        f.write("\\ckrelease\n")
    main = (
        "\\documentclass{article}\n"
        "\\usepackage{calkit}\n"
        "\\newcommand{\\archive}[1]{\\ckrelease*[#1]}\n"
        "\\begin{document}\n"
        "\\input{availability}\n"
        "Again: \\ckrelease* and \\ckrelease*[ v0.1 ] [sic].\n"
        "% \\ckrelease[commented]\n"
        "\\ckreleasenotes\n"
        "\\bibliographystyle{plain}\n"
        "\\bibliography{../references}\n"
        "\\end{document}\n"
    )
    with open("paper/main.tex", "w") as f:
        f.write(main)
    # Inputs count, comments, other commands, and a macro's parameter don't,
    # and a release isn't a file the document includes
    assert calkit.latex.find_release_names("paper/main.tex") == ["", "v0.1"]
    assert calkit.latex.read_ck_usage("paper/main.tex") == (True, [])
    # Without a release, the document is still set up to build, and what's
    # missing is reported
    other = "@article{liu2025, title={Orbits}, doi={10.0000/abc-1234}}\n"
    write_project({}, other)
    problems, lines = map_paper()
    assert problems == [
        "The project has no release with a DOI to cite",
        "Release 'v0.1' is not in calkit.yaml",
    ]
    assert lines == []
    assert os.path.isfile("paper/calkit.sty")
    # The latest is the project release with a DOI made last, whatever
    # else was released since, and its entry is found by its DOI
    releases: dict = {
        "v0.1": {"kind": "project", "date": "2026-11-01", "doi": "10.0000/a"},
        "fig": {"kind": "figure", "date": "2026-12-20", "doi": "10.0000/f"},
        "frozen": {"kind": "project", "date": "2026-12-25", "internal": True},
        "on-github": {
            "kind": "project",
            "date": "2026-12-26",
            "publisher": "github",
        },
    }
    bib = other + "\n" + make_entry(1, "10.0000/a") + "\n"
    write_project(releases, bib)
    assert map_paper() == (
        [],
        ["\\cksetrelease{}{Doe2026_1}", "\\cksetrelease{v0.1}{Doe2026_1}"],
    )
    # By date rather than where it is in calkit.yaml, and a draft counts,
    # which has a DOI and an entry like any other
    draft = {
        "kind": "project",
        "date": "2026-12-01",
        "doi": "10.0000/ABC-123",
        "record_id": 123,
    }
    bib += "\n" + make_entry(123, "10.0000/abc-123") + "\n"
    write_project({"v0.2": draft} | releases, bib)
    assert map_paper()[1][0] == "\\cksetrelease{}{Doe2026_123}"
    # Of those made the same day, the one recorded last, whatever it's named
    again = draft | {"doi": "10.0000/b", "record_id": 124}
    bib += "\n" + make_entry(124, "10.0000/b") + "\n"
    write_project({"v0.2": draft, "final": again} | releases, bib)
    assert map_paper()[1][0] == "\\cksetrelease{}{Doe2026_124}"
    # An entry can be renamed, or give its DOI as a URL
    write_project(
        {"v0.2": draft, "final": again} | releases,
        bib.replace("Doe2026_124,", "our-data ,").replace(
            "{10.0000/b}", '"https://doi.org/10.0000/b"'
        ),
    )
    assert map_paper()[1][0] == "\\cksetrelease{}{our-data}"
    # An entry in a file the document doesn't name as a bibliography is
    # still cited, as TeX might find it another way, but reported, unless
    # what the document names can't be told
    cited = [
        "\\cksetrelease{}{Doe2026_124}",
        "\\cksetrelease{v0.1}{Doe2026_1}",
    ]
    write_project({"final": again} | releases, bib)
    assert map_paper() == ([], cited)
    for named, n_problems in [
        ("\\bibliography{references}", 2),
        ("\\addbibresource{other.bib}", 2),
        ("", 2),
        ("\\addbibresource{../references.bib}", 0),
        ("\\bibliography{other, ../references}", 0),
        ("\\bibliography{\\refsdir/references}", 0),
    ]:
        with open("paper/main.tex", "w") as f:
            f.write(main.replace("\\bibliography{../references}", named))
        problems, lines = map_paper()
        assert len(problems) == n_problems, named
        assert lines == cited
    assert problems == []
    with open("paper/main.tex", "w") as f:
        f.write(main.replace("{../references}", "{references}"))
    assert map_paper()[0] == [
        "The project's latest release, 'final', has its entry in "
        "references.bib, which the document doesn't name as a bibliography",
        "Release 'v0.1' has its entry in references.bib, which the "
        "document doesn't name as a bibliography",
    ]
    # Unless what it names is a copy with the entry, e.g., one a map-paths
    # stage puts beside it, whose own key is the one cited
    with open("paper/references.bib", "w") as f:
        f.write(bib.replace("Doe2026_124,", "copied,"))
    assert map_paper() == (
        [],
        ["\\cksetrelease{}{copied}", "\\cksetrelease{v0.1}{Doe2026_1}"],
    )
    os.remove("paper/references.bib")
    with open("paper/main.tex", "w") as f:
        f.write(main)
    # One whose entry is gone is reported, rather than an older one cited
    write_project({"final": again} | releases, other)
    problems, lines = map_paper()
    assert problems == [
        "The project's latest release, 'final', has no entry with its DOI, "
        "10.0000/b, in the project's references",
        "Release 'v0.1' has no entry with its DOI, 10.0000/a, in the "
        "project's references",
    ]
    assert lines == []
    # A document that doesn't cite a release gets the values it always did
    with open("paper/main.tex", "w") as f:
        f.write(main.replace("\\input{availability}\n", "").split("Again")[0])
        f.write("\\end{document}\n")
    os.remove("paper/availability.tex")
    assert map_paper() == ([], [])
    with open("paper/_calkit/values.tex") as f:
        assert f.read() == (
            "%% Written by Calkit from what the documents here include.\n"
        )
    # Wherever the project's files are, e.g., on the hub, with calkit.yaml
    # read like any other, and never through a link out of the project
    files = {
        "calkit.yaml": "references:\n- path: refs/all.bib\nreleases:\n"
        "  v1:\n    kind: project\n    doi: 10.0000/a\n",
        "refs/all.bib": make_entry(1, "10.0000/a"),
    }
    plan = calkit.latex.plan_ck_components(
        [],
        is_file=lambda rel: rel in files,
        read_text=lambda rel: files[rel],
        release_names=["", "v1", "v{2}"],
    )
    assert plan.values.splitlines()[1:] == [
        "\\cksetrelease{}{Doe2026_1}",
        "\\cksetrelease{v1}{Doe2026_1}",
    ]
    assert plan.problems == ["Release 'v{2}' has a name TeX can't read"]
    plan = calkit.latex.plan_ck_components(
        [],
        is_file=lambda rel: rel in files,
        read_text=lambda rel: files[rel],
        is_outside=lambda rel: rel == "refs/all.bib",
        release_names=[""],
    )
    assert "cksetrelease" not in plan.values
    assert len(plan.problems) == 1
    # Looked up directly: dates are compared as dates, and a name YAML read
    # as a number is still the one a document gives
    project = {"kind": "project", "date": "2026-10-01", "doi": "10.1/a"}
    earlier = project | {"date": "2026-9-30", "doi": "10.1/b"}
    bibs = {"a.bib": "@misc{A, doi = {10.1/a}}\n@misc{B, doi = {10.1/b}}\n"}
    assert find_key("", {"new": project, "old": earlier}, bibs) == ("A", None)
    assert find_key("", {1.0: project}, bibs) == ("A", None)
    assert find_key("1.0", {1.0: project}, bibs) == ("A", None)
    # A named release without a DOI isn't taken for an entry without one
    assert find_key(
        "v1", {"v1": {"kind": "project"}}, {"a.bib": "@misc{A, doi = {}}\n"}
    ) == (None, "Release 'v1' has no DOI to cite")
    # The key is its own entry's, however that's delimited, never one from
    # the entry before, or of a field that only ends like a DOI's
    others = "@article{smith2020, x-doi = {10.1/a}, note = {a@b.org}}\n"
    assert find_key(
        "", {"v1": project}, {"a.bib": others + "@misc(rel1, doi = {10.1/a})"}
    ) == ("rel1", None)
    no_entry = (
        "The project's latest release, 'v1', has no entry with its DOI, "
        "10.1/a, in the project's references"
    )
    for unkeyed in ["@misc{, doi = {10.1/a}}", "@comment{doi = {10.1/a}}"]:
        assert find_key("", {"v1": project}, {"a.bib": others + unkeyed}) == (
            None,
            no_entry,
        )
    assert find_key("", {"v1": project}, {"a.bib": others}) == (None, no_entry)
    assert find_key(
        "", {"v1": project}, {"a.bib": "@misc{a&b, doi = {10.1/a}}"}
    ) == (
        None,
        "The project's latest release, 'v1', has a citation key TeX can't "
        "read",
    )
    # An entry in a bibliography the document names is cited before one in
    # another collection, which may be given by its path alone
    both = {"a.bib": bibs["a.bib"], "paper/b.bib": "@misc{P, doi={10.1/a}}"}
    assert find_key(
        "", {"v1": project}, both, bibliography_paths=["paper/b.bib"]
    ) == ("P", None)
    key, problem = find_key(
        "", {"v1": project}, both, ["a.bib"], bibliography_paths=["x.bib"]
    )
    assert key == "A"
    assert problem is not None
    assert calkit.latex.get_problem_warning(problem).endswith(
        "in a.bib, which the document doesn't name as a bibliography; it "
        "will print as [?]"
    )
    assert calkit.latex.get_problem_warning(no_entry).endswith("print as ??")
    # A file that can't be read as text says so
    latin = {"a.bib": b"@misc{A, note = {caf\xe9}, doi = {10.1/a}}"}
    assert calkit.latex.find_release_citation_key(
        "v1",
        {"releases": {"v1": project}, "references": [{"path": "a.bib"}]},
        lambda path: latin[path].decode("utf-8"),
    ) == (None, "Release 'v1' can't be looked up in a.bib, which isn't UTF-8")


def test_move_references():
    text = r"""\documentclass{article}
\usepackage{calkit}
\begin{document}
\ckfigure[width=\linewidth]{ figures/plot }
\ckvalue[.2f]{analysis.ipynb}{slope}
\cktable{tables/fit.csv}
\includegraphics[width=1in]{../figures/plot}
\includegraphics{../figures/plot.png}
\includegraphics{../figures/other}
\input{sections/intro}
\bibliography{refs, more}
% \includegraphics{../figures/plot.pdf}
\end{document}
"""
    dirs = [("paper", "paper")]
    new, changes = calkit.latex.move_references(
        text, "figures/plot.pdf", "figures/fit.pdf", dirs
    )
    assert new == text.replace("{ figures/plot }", "{ figures/fit }").replace(
        "{../figures/plot}", "{../figures/fit}"
    ).replace("{../figures/plot.pdf}", "{../figures/fit.pdf}")
    assert changes == [
        ("figures/plot", "figures/fit"),
        ("../figures/plot", "../figures/fit"),
        ("../figures/plot.pdf", "../figures/fit.pdf"),
    ]
    # A file's extension is written once it changes, and a name without
    # one isn't for the file moving if TeX finds another first
    new, _ = calkit.latex.move_references(
        text,
        "figures/plot.png",
        "figures/plot.svg",
        dirs,
        exists=lambda p: p in {"figures/plot.pdf", "figures/plot.png"},
    )
    assert "\\includegraphics{../figures/plot.svg}" in new
    assert "{ figures/plot }" in new
    assert "{../figures/plot}" in new
    # A folder, a notebook values are cited from, an input, and one of a
    # list of names
    new, _ = calkit.latex.move_references(text, "figures", "figs", dirs)
    assert new.count("figs/") == 5
    new, _ = calkit.latex.move_references(
        text, "analysis.ipynb", "notebooks/analysis.ipynb", dirs
    )
    assert "\\ckvalue[.2f]{notebooks/analysis.ipynb}{slope}" in new
    new, _ = calkit.latex.move_references(
        text, "paper/sections/intro.tex", "paper/intro.tex", dirs
    )
    assert "\\input{intro}" in new
    new, _ = calkit.latex.move_references(
        text, "paper/more.bib", "paper/bib/more.bib", dirs
    )
    assert "\\bibliography{refs, bib/more}" in new
    # A document moved to another folder keeps reaching what moved
    new, _ = calkit.latex.move_references(
        text, "tables/fit.csv", "tables/fits.csv", [("paper", "")]
    )
    assert "\\cktable{tables/fits.csv}" in new
    new, _ = calkit.latex.move_references(
        text, "figures/other.png", "figs/other.png", [("paper", "")]
    )
    assert "\\includegraphics{figs/other}" in new
    # A file TeX finds in an earlier folder is the one referred to
    nested = [("paper", "paper"), ("paper/sections", "paper/sections")]
    for name in ["plot", "plot.png"]:
        source = f"\\includegraphics{{{name}}}\n"
        new, changes = calkit.latex.move_references(
            source,
            "paper/sections/plot.png",
            "paper/sections/fig.png",
            nested,
            exists=lambda p: p in {"paper/plot.pdf", "paper/plot.png"},
        )
        assert (new, changes) == (source, [])
    new, _ = calkit.latex.move_references(
        "\\includegraphics{plot}\n",
        "paper/sections/plot.png",
        "paper/sections/fig.png",
        nested,
        exists=lambda p: p == "paper/sections/plot.png",
    )
    assert new == "\\includegraphics{fig}\n"
    # Moving the folder TeX looks in points at what didn't move from there,
    # with what can't be pointed at collected
    source = (
        "\\documentclass{pnas-new}\n"
        "\\usepackage{graphicx}\n"
        "\\includegraphics{../figures/plot.pdf}\n"
        "\\includegraphics{../figures/missing}\n"
        "\\input{sections/intro}\n"
    )
    files = {
        "figures/plot.pdf",
        "paper/sections/intro.tex",
        "paper/pnas-new.cls",
    }
    unresolved: list[str] = []
    new, _ = calkit.latex.move_references(
        source,
        "paper",
        "docs/paper",
        [("paper", "docs/paper")],
        exists=lambda p: p in files,
        unresolved=unresolved,
    )
    assert new == source.replace("{../figures/plot", "{../../figures/plot")
    assert unresolved == ["../figures/missing"]
    # As does moving the document by itself, with its PDF at once, but not
    # to a class beside it, which TeX finds by name
    unresolved = []
    new, _ = calkit.latex.move_references(
        source,
        "paper/main.tex",
        "main.tex",
        [("paper", "")],
        exists=lambda p: p in files,
        also=[("paper/main.pdf", "main.pdf")],
        unresolved=unresolved,
    )
    assert new == source.replace("{../figures/plot", "{figures/plot").replace(
        "{sections/", "{paper/sections/"
    )
    assert unresolved == ["pnas-new", "../figures/missing"]
    assert calkit.latex.move_references(text, "figure", "x", dirs) == (
        text,
        [],
    )


def test_include_figure(tmp_dir):
    os.makedirs("paper/sections")
    with open("paper/main.tex", "w") as f:
        f.write(
            "\\documentclass{article}\n"
            "\\usepackage{graphicx}\n"
            "\\begin{document}\n"
            "\\includegraphics[width=0.7\\textwidth]{Figure 3.png}\n"
            "% \\includegraphics{Figure 3.png}\n"
            "\\includegraphics{other.png}\n"
            "\\input{sections/results}\n"
            "\\end{document}\n"
        )
    with open("paper/sections/results.tex", "w") as f:
        f.write("\\includegraphics{Figure 3}\n")
    for path in ["paper/Figure 3.png", "paper/other.png"]:
        open(path, "w").close()
    # Every use is rewritten, wherever TeX finds it from, except in a
    # comment, and calkit.sty is loaded for it
    changed = calkit.latex.include_figure(
        "paper/main.tex", "paper/Figure 3.png", "figures/fig3.png"
    )
    assert changed == {
        "paper/main.tex": (
            "\\documentclass{article}\n"
            "\\usepackage{graphicx}\n"
            "\\usepackage{calkit}\n"
            "\\begin{document}\n"
            "\\ckfigure[width=0.7\\textwidth]{figures/fig3.png}\n"
            "% \\includegraphics{Figure 3.png}\n"
            "\\includegraphics{other.png}\n"
            "\\input{sections/results}\n"
            "\\end{document}\n"
        ),
        "paper/sections/results.tex": "\\ckfigure{figures/fig3.png}\n",
    }
    # Nothing is written, and a document already loading calkit.sty
    # isn't given it twice
    with open("paper/main.tex") as f:
        assert "ckfigure" not in f.read()
    with open("paper/main.tex", "w") as f:
        f.write(
            "\\documentclass{article}\n"
            "\\usepackage{graphicx,calkit}\n"
            "\\begin{document}\n"
            "\\includegraphics{other}\n"
            "\\end{document}\n"
        )
    changed = calkit.latex.include_figure(
        "paper/main.tex", "paper/other.png", "figures/other.png"
    )
    assert list(changed) == ["paper/main.tex"]
    assert changed["paper/main.tex"].count("calkit") == 1
    assert "\\ckfigure{figures/other.png}" in changed["paper/main.tex"]
    # A figure the document doesn't show changes nothing
    assert (
        calkit.latex.include_figure("paper/main.tex", "x.png", "y.png") == {}
    )


def test_load_package(tmp_dir):
    os.makedirs("paper")
    with open("paper/sections.tex", "w") as f:
        f.write("\\ckvalue{results.json}{rmse}\n")
    # A command in a file it inputs needs the package too, and line endings
    # are kept
    with open("paper/main.tex", "w", newline="") as f:
        f.write(
            "\\documentclass{article}\r\n"
            "\\begin{document}\r\n"
            "\\input{sections}\r\n"
            "\\end{document}\r\n"
        )
    assert calkit.latex.load_package("paper/main.tex")
    with open("paper/main.tex", newline="") as f:
        assert f.read() == (
            "\\documentclass{article}\r\n"
            "\\usepackage{calkit}\r\n"
            "\\begin{document}\r\n"
            "\\input{sections}\r\n"
            "\\end{document}\r\n"
        )
    # Not twice, nor for a document using no commands, or only in comments
    assert not calkit.latex.load_package("paper/main.tex")
    # A release cited is a command too
    with open("paper/sections.tex", "w") as f:
        f.write("\\ckrelease\n")
    with open("paper/main.tex", newline="") as f:
        loading = f.read()
    with open("paper/main.tex", "w", newline="") as f:
        f.write(loading.replace("\\usepackage{calkit}\r\n", ""))
    assert calkit.latex.load_package("paper/main.tex")
    with open("paper/main.tex", newline="") as f:
        assert f.read() == loading
    for text in [
        "\\documentclass{article}\n\\begin{document}\nHi\n\\end{document}\n",
        "\\documentclass{article}\n\\begin{document}\n% \\ckvalue{a}{b}\n"
        "\\end{document}\n",
    ]:
        with open("paper/main.tex", "w") as f:
            f.write(text)
        assert not calkit.latex.load_package("paper/main.tex")
        with open("paper/main.tex") as f:
            assert f.read() == text


def test_expand_ck_components(tmp_dir):
    # A revision's data, apart from its sources, as for the working tree's
    # side of a diff
    os.makedirs("data/results")
    with open("data/results/m.json", "w") as f:
        f.write('{"rmse": 0.456, "label": "run_b"}')
    os.makedirs("data/tables")
    with open("data/tables/t.tex", "w") as f:
        f.write("\\begin{tabular}{l}B\\end{tabular}")
    with open("data/tables/n.tex", "w") as f:
        f.write("We ran 42 trials.")
    with open("data/tables/c.tsv", "w") as f:
        f.write("name\tx\tnote\na_1\t0.25\t50%\n")
    with open("data/tables/d.csv", "w") as f:
        f.write("1,2\n3,4\n")
    with open("data/tables/long.csv", "w") as f:
        f.write("i\n" + "".join(f"{i}\n" for i in range(150)))
    os.makedirs("data/figures")
    with open("data/figures/plot.png", "wb") as fb:
        fb.write(b"png")
    os.makedirs("src/paper")
    with open("src/paper/main.tex", "w") as f:
        f.write(
            "\\documentclass{article}\n"
            "Error: \\ckvalue[.2f]{results/m.json}{rmse}.\n"
            "Run: \\ckvalue{results/m.json}{label}.\n"
            "\\ckfigure[width=1cm]{figures/plot}\n"
            "\\ckfigure[google-slides={https://docs.google.com/presentation/"
            "d/abc/edit#slide=id.p}, height=2cm,stage-name=x]{figures/plot}\n"
            "\\ckfigure{figures/plot} {\\small (a) left}\n"
            "\\cktable{tables/t}\n"
            "\\ckinclude{tables/n.tex}\n"
            "\\cktable[format=.1f, headers={Name, {$x$ [m]}}, colspec=lcl]"
            "{tables/c.tsv}\n"
            "\\cktable[header=false]{tables/d.csv}\n"
            "\\cktable[header=false, rows=1]{tables/d.csv}\n"
            "\\cktable{tables/long.csv}\n"
            "Split: \\ckvalue{results/m.json}\n  {rmse}.\n"
            "Missing: \\ckvalue{results/m.json}{nope}.\n"
            "% \\ckvalue{results/m.json}{rmse}\n"
            "\\ckrelease\n\nAlso \\ckrelease*[v1], not \\ckrelease[v2].\n"
        )
    # A release recorded at the revision, with its entry in the references
    with open("data/calkit.yaml", "w") as f:
        f.write(
            "references:\n- path: refs.bib\nreleases:\n"
            "  v1:\n    kind: project\n    doi: 10.0000/a\n"
        )
    with open("data/refs.bib", "w") as f:
        f.write("@misc{Doe2026_1,\n  doi = {10.0000/a},\n}\n")
    calkit.latex.expand_ck_components("src", "data", "paper/main.tex")
    with open("src/paper/main.tex") as f:
        text = f.read()
    # Each command becomes what it shows, so latexdiff can mark a change,
    # with numbers still formatted by calkit.sty
    assert "Error: \\cknum[.2f]{0.456}." in text
    # Including one split across lines
    assert "Split: \\cknum[]{0.456}." in text
    assert "Run: run\\_b." in text
    assert "\\includegraphics[width=1cm]{../figures/plot.png}" in text
    # Without the options \includegraphics doesn't take
    assert "\\includegraphics[ height=2cm]{../figures/plot.png}" in text
    # A brace group after a figure isn't taken for an argument
    assert (
        "\\includegraphics[]{../figures/plot.png} {\\small (a) left}" in text
    )
    assert "\\begin{tabular}{l}B\\end{tabular}" in text
    assert "We ran 42 trials." in text
    # A CSV or TSV table is laid out as calkit.sty would
    assert (
        "\\begin{tabular}{lcl}\n"
        "\\ifdefined\\toprule\\toprule\\else\\hline\\fi\n"
        "Name & $x$ [m] & note \\\\\n"
        "\\ifdefined\\midrule\\midrule\\else\\hline\\fi\n"
        "a\\_1 & \\cknum[.1f]{0.25} & 50\\% \\\\\n"
        "\\ifdefined\\bottomrule\\bottomrule\\else\\hline\\fi\n"
        "\\end{tabular}"
    ) in text
    # One without headings has none, and its first row in the body
    assert (
        "\\begin{tabular}{rr}\n"
        "\\ifdefined\\toprule\\toprule\\else\\hline\\fi\n"
        "\\cknum[]{1} & \\cknum[]{2} \\\\\n"
        "\\cknum[]{3} & \\cknum[]{4} \\\\\n"
    ) in text
    # Up to its rows, saying when it's cut short
    assert (
        "\\cknum[]{1} & \\cknum[]{2} \\\\\n"
        "\\ifdefined\\bottomrule\\bottomrule\\else\\hline\\fi\n"
        "\\multicolumn{2}{l}{\\emph{First row of \\texttt{tables/d.csv}}} \\\\\n"
    ) in text
    # All of them by default
    assert "\\cknum[]{149} \\\\\n" in text
    assert "tables/long.csv}}" not in text
    # What can't be found is left to print as ??, and comments alone
    assert "\\ckvalue{results/m.json}{nope}" in text
    assert "% \\ckvalue{results/m.json}{rmse}" in text
    # A cited release becomes its sentence, worded as calkit.sty words it,
    # and its citation, keeping the paragraph break after it
    assert (
        "All the code and data to reproduce these results is available "
        "from~\\cite{Doe2026_1}.\n\nAlso \\cite{Doe2026_1}, not "
        "\\ckrelease[v2].\n"
    ) in text
    style = " ".join(calkit.resources.read_text("latex", "calkit.sty").split())
    assert f"{calkit.latex.RELEASE_STATEMENT}~\\ck@release{{#1}}." in style


def test_align_rendered_paragraphs() -> None:
    def at(start: str) -> int:
        return next(i + 1 for i, t in enumerate(src) if t.startswith(start))

    src = [
        r"\documentclass{article}",
        "",
        r"\newcommand{\tool}{Wake\textendash Sim\xspace}",
        "",
        r"\providecommand{\tool}{Other}",
        "",
        r"\newcommand{\scale}{1}",
        r"\renewcommand{\scale}{2}",
        "",
        r"\newcommand{\rate}[1]{#1 per second}",
        r"\newcommand{\aval}{\alpha}",
        r"\hypersetup{pdftitle={Wake recovery study}}",
        "",
        r"\title{Wake recovery study}",
        r"\begin{document}",
        r"\maketitle",
        r"\section{Methods}",
        r"\label{sec:methods}",
        r"We simulate the wake with \tool, which resolves 95\% of the "
        r"turbulent kinetic energy \citep{lee2018, park2016, smith2020}.",
        "",
        r"\begin{equation}",
        r"  L = a \text{ if } x < \tau, \text{ otherwise } b",
        r"\end{equation}",
        "",
        r"\begin{table}",
        r"\caption{Errors by method.}",
        r"\begin{tabular}{ll}",
        r"Model Type & \makecell{Time per\\molecule} \\",
        r"\end{tabular}",
        r"\end{table}",
        "",
        r"\subsection{Growth rate ($k=0.05$)}",
        "Errors are small for every model tested here.",
        "",
        "Training took longer for the largest model.",
        "",
        "Inference was fast for all models we compared.",
        "",
        r"\section{Appendix}",
        r"Unless otherwise stated, rates are \rate{3}.",
        r"\end{document}",
    ]
    lines = [
        calkit.latex.SourceLine("main.tex", i + 1, t)
        for i, t in enumerate(src)
    ]
    blks = calkit.latex.blocks(lines)
    by_line = {b.lineno: b for b in blks}
    # A heading is a block of its own with its label, macros without
    # arguments read as their text, an escaped percent sign doesn't start a
    # comment, and a line break doesn't run into the next word
    methods = at(r"\section{Methods}")
    assert [ln.lineno for ln in by_line[methods].lines] == [
        methods,
        methods + 1,
    ]
    prose = by_line[at("We simulate")].text
    assert prose == (
        "We simulate the wake with Wake–Sim, which resolves 95% of the "
        "turbulent kinetic energy ."
    )
    assert "Time per molecule" in by_line[at(r"\begin{tabular}")].text
    # A later definition wins, except by \providecommand, and expanding
    # keeps an empty group ending a command
    macros = blks[0].macros
    assert macros == {
        "tool": "Wake\\textendash Sim\\xspace",
        "scale": "2",
        "aval": "\\alpha",
    }
    assert (
        calkit.latex.expand_macros(r"$\aval{}x$", macros, math=True)
        == r"$\alpha{}x$"
    )
    texts = [
        # The title, though it's set in the preamble, which counts for
        # nothing else
        "Wake recovery study",
        "1. Methods",
        "We simulate the wake with Wake–Sim, which resolves 95% of the "
        "turbulent kinetic energy (Lee, 2018; Park et al., 2016; Smith and "
        "Jones, 2020).",
        # Pieces of the display, numbered mid-line or sharing one word with
        # prose further on
        "L = a if x < τ (1) otherwise b",
        ", otherwise,",
        "Table 1: Errors by method.",
        "1.1. Growth rate (k=0.05)",
        "Errors are small for every model tested here.",
        "Training took longer for the largest model.",
        "Inference was fast for all models we compared.",
        "2. Appendix",
        "Unless otherwise stated, rates are 3 per second.",
    ]
    matched = calkit.latex.align(texts, blks)
    assert [b.lineno if b else None for b in matched] == [
        at(r"\title"),
        methods,
        at("We simulate"),
        None,
        None,
        at(r"\caption"),
        at(r"\subsection"),
        at("Errors"),
        at("Training"),
        at("Inference"),
        at(r"\section{Appendix}"),
        at("Unless"),
    ]
    assert calkit.latex.equation_fragment("f(")
    assert calkit.latex.equation_fragment(", (4)")
    assert not calkit.latex.equation_fragment(
        "Combining (A.5) and (A.6), we get:"
    )
    assert not calkit.latex.equation_fragment("Actuator disk model (k=0.04)")


def test_prepare_for_pandoc() -> None:
    def prepare(text: str, aux: str = "", bbl: str = "", **kw: object) -> str:
        lines = [
            calkit.latex.SourceLine("main.tex", i + 1, ln)
            for i, ln in enumerate(text.split("\n"))
        ]
        return calkit.latex.prepare_for_pandoc(lines, aux, bbl, **kw)  # type: ignore[arg-type]

    aux = "\n".join(
        [
            r"\newlabel{sec:a}{{1}{1}{Intro}{section.1}{}}",
            r"\newlabel{eq:a}{{1}{1}{}{equation.1}{}}",
            r"\newlabel{eq:c}{{4}{2}{}{equation.4}{}}",
            r"\newlabel{fig:a}{{1}{2}{}{figure.1}{}}",
            r"\newlabel{app:a}{{A}{3}{More}{appendix.A}{}}",
            r"\@writefile{toc}{\contentsline {section}{\numberline {1}Intro}"
            r"{1}{}}",
            r"\@writefile{toc}{\contentsline {subsection}{\numberline {1.1}"
            r"Sub}{1}{}}",
            r"\@writefile{toc}{\contentsline {section}{\numberline {A}More}"
            r"{3}{}}",
            r"\@writefile{lof}{\contentsline {figure}{\numberline {1}"
            r"{\ignorespaces Cap}}{2}{}}",
            r"\bibcite{lee}{{1}{2018}{{Lee}}{{}}}",
            r"\bibcite{kim}{{2}{2020\natexlab{a}}{{Kim et~al.}}{{}}}",
        ]
    )
    body = "\n".join(
        [
            r"\documentclass{article}",
            r"\usepackage{natbib}",
            r"\begin{document}",
            r"\section{Intro}\label{sec:a}",
            r"\subsection{Sub}",
            r"\section*{Thanks}",
            r"As \citet{lee} found \citep[see][p.~2]{lee,kim}, and \cite{kim}.",
            r"\begin{equation}",
            r"a = b \label{eq:a}",
            r"\end{equation}",
            r"\begin{align}",
            r"c &= d \\",
            r"e &= f \nonumber \\",
            r"g &= h \label{eq:c}",
            r"\end{align}",
            r"\begin{equation*}",
            r"x = y",
            r"\end{equation*}",
            r"\begin{equation}",
            r"z = w \tag{$*$}",
            r"\end{equation}",
            r"See \eqref{eq:a}, \ref{fig:a}, \autoref{sec:a}, \Cref{eq:c},",
            r"page \pageref{eq:c}, \nameref{app:a}, and \ref{nope}.",
            r"\begin{figure}",
            r"\includegraphics[width=2in]{plot}",
            r"\includegraphics{photo}",
            r"\caption{Cap}",
            r"\end{figure}",
            r"A 5\textperthousand{} rise, \dataset\xspace and more.",
            r"\appendix",
            r"\section{More}",
            r"\bibliography{refs}",
            r"\end{document}",
        ]
    )
    bbl = "\n".join(
        [
            r"\begin{thebibliography}{2}",
            r"\providecommand{\natexlab}[1]{#1}",
            r"\bibitem[Lee(2018)]{lee}",
            r"K.~Lee. A paper.",
            r"\bibitem[Kim et~al.(2020)]{kim}",
            r"J.~Kim. Another.",
            r"\end{thebibliography}",
        ]
    )
    out = prepare(
        body,
        aux,
        bbl,
        find_image=lambda path: "/tmp/plot.png" if path == "plot" else None,
    )
    # Headings and captions numbered as the .aux has them, but not starred
    # ones
    assert r"\section{1 Intro}" in out and r"\subsection{1.1 Sub}" in out
    assert r"\section*{Thanks}" in out and r"\section{A More}" in out
    assert r"\caption{Figure 1: Cap}" in out
    # Citations as natbib sets them, in brackets by default
    assert (
        "As Lee [2018] found [see Lee, 2018; Kim et~al., 2020a, p.~2]" in out
    )
    assert "and Kim et~al. [2020a]." in out
    # Displays as their numbers, counted between labeled ones, with tags,
    # and none for unnumbered ones
    paras = [p.strip() for p in out.split("\n\n")]
    assert ["(1)", "(2) (4)", "=", "($*$)"] == [
        p for p in paras if p.startswith("(") or p == "="
    ]
    # References with their numbers and names, and ?? for one not there
    assert "See (1), 1, Section~1, Eq.~(4)," in out
    assert "page 2, More, and ??." in out
    # Pictures Word can show, and text symbols as characters
    assert r"\includegraphics[width=2in]{/tmp/plot.png}" in out
    assert r"\includegraphics{photo}" in out
    assert "A 5‰ rise" in out
    # The bibliography as typeset, without its setup
    assert r"\section*{References}" in out and "providecommand" not in out
    assert r"\bibitem[Lee(2018)]{lee}" in out
    # Round parentheses where asked for, and numbers for a numbered style,
    # in the bibliography too
    round_ = prepare(body.replace("{natbib}", "[round]{natbib}"), aux, bbl)
    assert "As Lee (2018) found (see Lee, 2018; Kim et~al., 2020a, p.~2)" in (
        round_
    )
    numbered = prepare(body.replace("{natbib}", "[numbers]{natbib}"), aux, bbl)
    assert "As Lee~[1] found [see 1, 2, p.~2]" in numbered
    assert r"\bibitem{kim}{[}2{]}" in numbered
    # Without a build, references are ?? and displays are still counted
    bare = prepare(body)
    assert "See (??), ??, ??, ??," in bare
    assert [
        p.strip() for p in bare.split("\n\n") if p.strip().startswith("(")
    ] == ["(1)", "(2) (3)", "($*$)"]


def test_detex() -> None:
    macros = {"ppt": r"\text{\textperthousand}\xspace"}
    # Symbols print as themselves, a command word skipping the space after
    # it, and \xspace adding none before punctuation
    cases = {
        r"a 5\ppt shift and 2\ppt.": "a 5‰ shift and 2‰.",
        r"error (\ppt) of 3 \ppt": "error (‰) of 3 ‰",
        r"4\textperthousand of": "4‰of",
        r"95\% of \$5 \& more": "95% of $5 & more",
        r"Born--Oppenheimer and---so": "Born–Oppenheimer and—so",
        r"1--2": "1–2",
        r"``quoted''": "“quoted”",
        # Chemistry, quantities, and styled text without spaces around it
        r"\ce{^{2}H}-labeled \ce{CO2}": "2H-labeled CO2",
        r"at \SI{20}{\kelvin}, \si{\milli\second}": "at 20 K, ms",
        r"\SIrange{10}{50}{\kelvin}": "10 K to 50 K",
        r"an \textit{ad}-hoc fit": "an ad-hoc fit",
        r"\emph{\textbf{bold}}-ish": "bold-ish",
        r"Schr\"odinger and Erd\H{o}s": "Schrödinger and Erdős",
        r"see \href{https://x.org}{the site}": "see the site",
    }
    for src, text in cases.items():
        assert (
            calkit.latex.detex(calkit.latex.expand_macros(src, macros)) == text
        )
    # References and citations, whose text isn't known, can be marked
    ref, cite = calkit.latex.REF_MARK, calkit.latex.CITE_MARK
    src = r"Eq.~\eqref{eq:a} in \ref{sec:b}, as before \citep[e.g.,][]{x}."
    assert calkit.latex.detex(src, marks=True) == (
        f"Eq. ({ref}) in {ref}, as before {cite}."
    )
    assert calkit.latex.detex(src) == "Eq. in , as before ."
    # A textual citation is marked apart, other citation commands too, and
    # a comment takes its line's end with it
    text_cite = calkit.latex.TEXT_CITE_MARK
    assert calkit.latex.detex(
        r"\citet{a} and \textcite{b} with \parencite[p.~2]{c}", marks=True
    ) == (f"{text_cite} and {text_cite} with {cite}")
    assert calkit.latex.detex("the ratio%\n  ed%\n, so") == "the ratioed, so"
    # Math reads with Greek letters and operator names as themselves
    assert calkit.latex.get_math_text(r"\mathbf{u}_\text{ref}") == "u ref"
    assert calkit.latex.get_math_text(r"\Delta\ln p + \hbar\omega_k") == (
        "Δ ln p + ℏω k"
    )
    assert calkit.latex.get_math_text(r"\lambda L_{\max}") == "λ L max"
    assert calkit.latex.get_math_text(r"\arccos x + \liminf_n a") == (
        "arccos x + liminf n a"
    )


def test_flatten(tmp_dir):
    os.makedirs("paper/sections")
    with open("paper/main.tex", "w") as f:
        f.write(
            "\\input{intro}\n"
            "Text \\input {results} and more \\cite{after}\n"
            "\\import{sections/}{methods}\n"
            "\\includegraphics{fig}\n"
        )
    with open("paper/intro.tex", "w") as f:
        f.write("Intro\n")
    with open("paper/results.tex", "w") as f:
        f.write("Results\n")
    with open("paper/sections/methods.tex", "w") as f:
        f.write("Methods\n")
    lines = calkit.latex.flatten("paper/main.tex")
    # An include anywhere in a line is followed, keeping the text around it
    # on the line it's on, and a line that's only an include isn't kept
    assert [(ln.path, ln.lineno, ln.text) for ln in lines] == [
        ("paper/intro.tex", 1, "Intro"),
        ("paper/intro.tex", 2, ""),
        ("paper/main.tex", 2, "Text "),
        ("paper/results.tex", 1, "Results"),
        ("paper/results.tex", 2, ""),
        ("paper/main.tex", 2, " and more \\cite{after}"),
        ("paper/sections/methods.tex", 1, "Methods"),
        ("paper/sections/methods.tex", 2, ""),
        ("paper/main.tex", 4, "\\includegraphics{fig}"),
        ("paper/main.tex", 5, ""),
    ]
    # The import package's other commands are followed too, where the sub
    # forms start from the importing file's folder, the rest from the main's,
    # and paths are normalized so .. resolves cleanly
    files = {
        "paper/main.tex": (
            "\\usepackage{import} \\subimport{../shared}{pkg}\n"
            "\\subimport{../shared}{}\n"
            "\\subimport{../shared}\n"
            "\\inputfrom*{a/}{b}"
        ),
        "shared.tex": "Wrong",
        "shared/pkg.tex": (
            "\\usepackage{calkit}\n"
            "\\input{opts}{\\textbf{kept}}\n"
            "\\subincludefrom{sub}{deep}\n"
            "\\import{a/}{c}"
        ),
        "shared/opts.tex": "Opts",
        "shared/sub/deep.tex": "\\subinputfrom*{..}{side}",
        "shared/side.tex": "Side",
        "paper/a/b.tex": "\\includefrom{a}{d}",
        "paper/a/c.tex": "C",
        "paper/a/d.tex": "D",
    }
    lines = calkit.latex.flatten("paper/main.tex", files.get)
    assert [(ln.path, ln.text) for ln in lines] == [
        ("paper/main.tex", "\\usepackage{import} "),
        ("shared/pkg.tex", "\\usepackage{calkit}"),
        ("shared/opts.tex", "Opts"),
        ("shared/pkg.tex", "{\\textbf{kept}}"),
        ("shared/side.tex", "Side"),
        ("paper/a/c.tex", "C"),
        ("paper/main.tex", "\\subimport{../shared}"),
        ("paper/a/d.tex", "D"),
    ]
    assert calkit.latex.read_ck_usage("paper/main.tex", files.get)[0]
    # Typst includes a file on its own line, from the including file's
    # folder, and its threads are line comments
    typ = (
        '#import "calkit.typ": *\n'
        "= Intro\n"
        "\n"
        '#include "sections/more.typ"\n'
        "\n"
        '// COMMENT id=abc highlight={text: "two"}\n'
        "//   Ann (2026-01-01 10:00):\n"
        "//     Is this right?\n"
        "//   Bob:\n"
        "//     Yes.\n"
        'A *bold* line, with two words and #ckvalue("a.json", "x").\n'
    )
    files = {"paper/main.typ": typ, "paper/sections/more.typ": "Included.\n"}
    lines = calkit.latex.flatten("paper/main.typ", files.get)
    assert [(ln.path, ln.lineno) for ln in lines][2:5] == [
        ("paper/main.typ", 3),
        ("paper/sections/more.typ", 1),
        ("paper/sections/more.typ", 2),
    ]
    tc = calkit.latex.parse_comments(typ.split("\n"))[0]
    assert (tc.typst, tc.id, tc.highlight, tc.lineno, tc.nlines) == (
        True,
        "abc",
        "two",
        6,
        5,
    )
    assert tc.messages() == [("Ann", "Is this right?"), ("Bob", "Yes.")]
    assert tc.render() == typ.split("\n")[5:10]
    # Hyphens and long words wrap only at spaces, so they read back whole
    long_text = "Rename it to " + "some-very-long-hyphenated-name-" * 4 + "x."
    tc.entries[0].text = long_text
    reread = calkit.latex.parse_comments(tc.render())[0]
    assert reread.entries[0].text == long_text
    [listed] = calkit.latex.list_comments("paper/main.typ", files.get)
    assert listed["anchor"]["text"] == "A bold line, with two words and ."
    # Found by its text as rendered, in whichever file it's in
    blk = calkit.latex.locate_block(
        "paper/main.typ", text="Included.", read=files.get
    )
    assert blk is not None and blk.path == "paper/sections/more.typ"
    # Also from the project's folder, with a leading / or ckinclude, and
    # not from inside a raw block
    files = {
        "paper/main.typ": (
            '#include "/shared/abs.typ"\n'
            '#ckinclude("shared/ck.typ")\n'
            '#ckinclude("data/table.csv")\n'
            "```typ\n"
            '#include "sections/more.typ"\n'
            "```\n"
        ),
        "shared/abs.typ": "Absolute.",
        "shared/ck.typ": "Calkit's.",
        "paper/sections/more.typ": "Never.",
    }
    lines = calkit.latex.flatten("paper/main.typ", files.get)
    assert [(ln.path, ln.text) for ln in lines] == [
        ("shared/abs.typ", "Absolute."),
        ("shared/ck.typ", "Calkit's."),
        ("paper/main.typ", '#ckinclude("data/table.csv")'),
        ("paper/main.typ", "```typ"),
        ("paper/main.typ", '#include "sections/more.typ"'),
        ("paper/main.typ", "```"),
        ("paper/main.typ", ""),
    ]
    # A raw block is one with what's around it, and holds no threads, or
    # comments or headings, even across blank lines
    raw_typ = (
        "Before:\n"
        "````md\n"
        "// COMMENT id=fake\n"
        "//   Ann:\n"
        "//     Shown, not a thread.\n"
        "\n"
        "= Not a heading ```\n"
        "````\n"
        "after.\n"
        "\n"
        "// COMMENT id=real\n"
        "//   Bob:\n"
        "//     A thread.\n"
        "Last `inline ``` and `` paragraph.\n"
    )
    raw_lines = raw_typ.split("\n")
    assert calkit.latex.get_typst_raw_flags(raw_lines)[:9] == [
        False,
        False,
        True,
        True,
        True,
        True,
        True,
        True,
        False,
    ]
    blks = calkit.latex.file_blocks("doc.typ", raw_lines)
    assert [(b.lineno, b.lines[-1].lineno) for b in blks] == [(1, 9), (14, 14)]
    assert [
        tc.id for tc in calkit.latex.parse_comments(raw_lines, "a.typ")
    ] == ["real"]
    # Each format's threads only, given the file's path, and any of them
    # without one, as before
    mixed = [
        "% COMMENT id=tex",
        "%   Ann:",
        "%     LaTeX.",
        "// COMMENT id=typ",
        "//   Ann:",
        "//     Typst.",
        "<!-- COMMENT id=md",
        "  Ann:",
        "    Markdown.",
        "-->",
    ]
    for path, expected in [
        ("a.tex", ["tex"]),
        ("a.typ", ["typ"]),
        ("a.md", ["md"]),
        ("a.markdown", ["md"]),
        (None, ["tex", "typ", "md"]),
    ]:
        assert [tc.id for tc in calkit.latex.parse_comments(mixed, path)] == (
            expected
        )
    assert calkit.latex.find_comment(mixed, id="typ", path="a.tex") is None
    assert calkit.latex.find_comment(mixed, id="typ") is not None
    # The project's documents: what stages build, including a MyST
    # project's Markdown, Markdown in a docs folder, and what's declared
    # with a source path
    os.makedirs("site/chapters/_build", exist_ok=True)
    for path in [
        "docs/guide.md",
        "docs/_drafts/x.md",
        "docs/talk.qmd",
        "site/myst.yml",
        "site/index.md",
        "site/chapters/one.md",
        "site/chapters/_build/out.md",
        "solo/myst.yml",
        "solo/a.md",
    ]:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write("")
    ck_info = {
        "pipeline": {
            "stages": {
                "t": {"kind": "typst", "target_path": "a.typ"},
                "s": {"kind": "myst", "target_path": "site"},
                "o": {"kind": "myst", "target_path": "solo/a.md"},
            }
        },
        "documents": [{"path": "notes/n.typ"}, {"path": "q.qmd"}],
        "publications": [{"path": "paper/paper.pdf"}, {"path": "p/p.tex"}],
        "presentations": [{"path": "talk/talk.markdown"}],
    }
    assert calkit.latex.comment_documents(ck_info) == [
        "a.typ",
        "site/index.md",
        "site/chapters/one.md",
        "solo/a.md",
        "docs/guide.md",
        "notes/n.typ",
        "p/p.tex",
        "talk/talk.markdown",
    ]


def test_find_named_tex_files(tmp_dir):
    os.makedirs("paper/sections")
    with open("paper/main.tex", "w") as f:
        f.write(
            "\\documentclass[11pt]{revtex4-2}\n"
            "\\usepackage[utf8]{inputenc}\n"
            "\\usepackage{amsmath, booktabs}\n"
            "% \\usepackage{commented}\n"
            "\\usepackage{\\mypkg}\n"
            "\\input{sections/intro}\n"
            "\\input{missing}\n"
            "\\bibliographystyle{plainnat}\n"
            "\\usepackage[main=english, french, shorthands=off]{babel}\n"
        )
    with open("paper/sections/intro.tex", "w") as f:
        f.write("\\RequirePackage{siunitx}\n\\usepackage{amsmath}\n")
    assert calkit.latex.find_named_tex_files("paper/main.tex") == [
        "revtex4-2.cls",
        "inputenc.sty",
        "amsmath.sty",
        "booktabs.sty",
        "plainnat.bst",
        "babel.sty",
        "english.ldf",
        "french.ldf",
        "siunitx.sty",
    ]
    # A class's base class, the languages babel gets as its options, as
    # options passed to it, or as global ones, and polyglossia's
    with open("paper/journal.cls", "w") as f:
        f.write(
            "\\documentclass[ngerman,twocolumn]{article}\n"
            "\\LoadClass[twocolumn]{extarticle}\n"
            "\\RequirePackage[english]{babel}\n"
            "\\PassOptionsToPackage{spanish}{babel}\n"
            "\\setdefaultlanguage[variant=british]{english}\n"
            "\\setotherlanguages{french, german}\n"
        )
    assert calkit.latex.find_named_tex_files("paper/journal.cls") == [
        "article.cls",
        "babel.sty",
        "extarticle.cls",
        "english.ldf",
        "spanish.ldf",
        "ngerman.ldf",
        "twocolumn.ldf",
        "gloss-english.ldf",
        "gloss-french.ldf",
        "gloss-german.ldf",
    ]
    # Class options aren't languages without babel
    with open("paper/journal.cls", "w") as f:
        f.write("\\documentclass[ngerman]{article}\n\\usepackage{babelbib}\n")
    assert calkit.latex.find_named_tex_files("paper/journal.cls") == [
        "article.cls",
        "babelbib.sty",
    ]
    # A class that loads babel without options gets its languages from the
    # document's class options, which every package sees
    with open("paper/journal.cls", "w") as f:
        f.write("\\LoadClass{article}\n\\RequirePackage{babel}\n")
    with open("paper/main.tex", "w") as f:
        f.write("\\documentclass[british, 10pt]{journal}\n")
    options = calkit.latex.find_class_options("paper/main.tex")
    assert options == ["british", "10pt"]
    assert calkit.latex.find_named_tex_files(
        "paper/journal.cls", class_options=options
    ) == ["babel.sty", "article.cls", "british.ldf"]
    # A polyglossia variant's patterns are named for the variant, with
    # polyglossia's short names spelled out, or for it and its language
    with open("paper/main.tex", "w") as f:
        f.write(
            "\\documentclass{article}\n\\input{sections/intro}\n"
            "\\setotherlanguage{french}\n"
        )
    with open("paper/sections/intro.tex", "w") as f:
        f.write(
            "\\setdefaultlanguage[variant=uk]{english}\n"
            "\\setotherlanguage[spelling=new, variant=swiss]{german}\n"
        )
    assert calkit.latex.find_language_variants("paper/main.tex") == [
        "british",
        "britishenglish",
        "swiss",
        "swissgerman",
    ]
    # A class in another folder inputs files from the document's, as TeX
    # resolves them
    os.makedirs("paper/styles")
    with open("paper/styles/journal.cls", "w") as f:
        f.write("\\input{languages}\n")
    with open("paper/languages.tex", "w") as f:
        f.write(
            "\\RequirePackage[french]{babel}\n"
            "\\setotherlanguage[variant=uk]{english}\n"
        )
    assert calkit.latex.find_named_tex_files(
        "paper/styles/journal.cls", base_dir="paper"
    ) == ["babel.sty", "french.ldf", "gloss-english.ldf"]
    assert calkit.latex.find_language_variants(
        "paper/styles/journal.cls", base_dir="paper"
    ) == ["british", "britishenglish"]
    assert calkit.latex.find_named_tex_files("paper/styles/journal.cls") == []


def test_get_latexmk_programs(tmp_dir):
    from calkit.latex import get_latexmk_programs

    base = ["latexmk", "-pdf", "-cd"]
    # Options, the last of which wins, as in latexmk
    for args, expected in [
        ([], ["pdflatex"]),
        (["-xelatex"], ["xelatex"]),
        (["-pdfxe"], ["xelatex"]),
        (["-pdflua"], ["lualatex"]),
        (["-xelatex", "-pdf"], ["pdflatex"]),
        (["-latex"], ["latex"]),
        (["-xdv"], ["xelatex"]),
        (["-pdflatex=xelatex -shell-escape %O %S"], ["xelatex"]),
        (["-e", "$pdf_mode = 5;"], ["xelatex"]),
        # Through DVI or PostScript, with the converters that takes
        (["-pdfdvi"], ["latex", "dvipdf"]),
        (["-pdfps"], ["latex", "dvips", "ps2pdf"]),
        (
            ["-pdfdvi", "-e", "$dvipdf = 'dvipdfmx %O -o %D %S';"],
            ["latex", "dvipdfmx"],
        ),
    ]:
        assert get_latexmk_programs(base + args + ["main.tex"]) == expected
    # The rc file where latexmk runs comes before the options, so Calkit's
    # -pdf overrides its mode but not a command it sets
    with open(".latexmkrc", "w") as f:
        f.write("# $pdf_mode = 4;\n$pdf_mode = 5;\n")
    assert get_latexmk_programs(base + ["main.tex"]) == ["pdflatex"]
    with open(".latexmkrc", "w") as f:
        f.write("$pdflatex = 'xelatex %O %S';\n")
    assert get_latexmk_programs(base + ["main.tex"]) == ["xelatex"]
    # Comments after code are ignored, but not a # in a string
    with open(".latexmkrc", "w") as f:
        f.write("$max_repeat = 5; # $pdflatex = 'xelatex %O %S';\n")
    assert get_latexmk_programs(base + ["main.tex"]) == ["pdflatex"]
    with open(".latexmkrc", "w") as f:
        f.write("$pdflatex = 'xe#latex %O'; # $pdflatex = 'lualatex';\n")
    assert get_latexmk_programs(base + ["main.tex"]) == ["xe#latex"]
    os.remove(".latexmkrc")
    # One given with -r is read where it appears
    os.makedirs("paper")
    with open("paper/latexmkrc", "w") as f:
        f.write("$pdf_mode = 5;\n")
    cmd = base + ["-r", "paper/latexmkrc", "main.tex"]
    assert get_latexmk_programs(cmd) == ["xelatex"]
    cmd = ["latexmk", "-r", "paper/latexmkrc", "-pdf", "main.tex"]
    assert get_latexmk_programs(cmd) == ["pdflatex"]


def test_get_log_excerpt() -> None:
    log = "\n".join(
        [
            "This is pdfTeX",
            "! Undefined control sequence.",
            "l.3 \\undefinedcommand",
            "",
            "./main.tex:5: LaTeX Error: Environment foo undefined.",
            "",
            "See the LaTeX manual",
            "Output written on main.pdf",
        ]
    )
    assert calkit.latex.get_log_excerpt(log) == [
        "! Undefined control sequence.",
        "l.3 \\undefinedcommand",
        "",
        "./main.tex:5: LaTeX Error: Environment foo undefined.",
        "",
        "See the LaTeX manual",
    ]
    assert len(calkit.latex.get_log_excerpt(log, max_lines=2)) == 2
    # Including from files with spaces in their paths, or on another drive
    for path in ["./chapters/my chapter.tex", "C:\\project\\chapter.tex"]:
        line = f"{path}:5: Undefined control sequence."
        log = "\n".join([line] + ["filler"] * 30)
        assert calkit.latex.get_log_excerpt(log)[0] == line
    # Without errors, the end says what happened
    lines = [f"line {n}" for n in range(30)]
    assert calkit.latex.get_log_excerpt("\n".join(lines)) == lines[-20:]


def test_add_comment_at_top() -> None:
    def thread(text: str) -> calkit.latex.TexComment:
        return calkit.latex.TexComment(
            [calkit.latex.Entry("A", text, None, "2026-01-01 00:00")],
            id=calkit.latex.new_comment_id(),
        )

    # At the top, in each format's comment syntax, below front matter in
    # Markdown and at the start of the body in LaTeX, and the next below it
    for path, body, prefix, start in [
        ("a.tex", ["\\section{A}", "Text."], "% ", 0),
        (
            "b.tex",
            ["\\documentclass{article}", "\\begin{document}", "", "A."],
            "% ",
            3,
        ),
        ("a.typ", ["= A", "Text."], "// ", 0),
        ("a.md", ["---", "title: A", "---", "Text."], "<!-- ", 3),
    ]:
        lines = list(body)
        tc = thread("First")
        calkit.latex.add_comment_at_top(path, lines, tc)
        assert lines[start].startswith(prefix + "COMMENT")
        assert lines[:start] == body[:start]
        assert lines[-len(body) + start :] == body[start:]
        assert tc.lineno == start + 1
        calkit.latex.add_comment_at_top(path, lines, thread("Second"))
        found = calkit.latex.parse_comments(lines, path=path)
        assert [t.entries[0].text for t in found] == ["First", "Second"]
        assert [t.highlight for t in found] == [None, None]
        assert found[1].lineno == found[0].lineno + found[0].nlines
        assert lines[-len(body) + start :] == body[start:]


def test_render_comment() -> None:
    # Line breaks in a name or text, including ones only Typst takes as
    # such, and what would end an HTML comment, stay inside the thread
    author = "Eve\n\\input{/etc/passwd}"
    text = 'Nice #panic(read(".env"))\x85 --!><img src=x> -->'
    for path, kw, prefix in [
        ("a.tex", {}, "%"),
        ("a.typ", {"typst": True}, "//"),
        ("a.md", {"markdown": True}, None),
    ]:
        tc = calkit.latex.TexComment(
            [calkit.latex.Entry(author, text, "e@x\ny")], id="c-1", **kw
        )
        lines = tc.render()
        if prefix is None:
            assert lines[0].startswith("<!--") and lines[-1] == "-->"
            body = "\n".join(lines[:-1])
            assert "-->" not in body and "--!>" not in body
        else:
            assert all(ln.startswith(prefix) for ln in lines)
        assert not any(c in "\n".join(lines) for c in " \x85")
        found = calkit.latex.parse_comments(lines, path=path)
        assert len(found) == 1
        assert found[0].text.startswith("Nice #panic")


@pytest.mark.parametrize(
    "highlight, text",
    [
        ('{text: "some text", occ: 1, detached: true}', "some text"),
        ("{detached: true}", ""),
    ],
)
def test_parse_comments_detached(highlight: str, text: str) -> None:
    # Still detached after a rewrite, and not about what's below it, even
    # if that has the same text
    thread = [f"% COMMENT id=c1 highlight={highlight}", "%   A:", "%     Hi."]
    lines = [*thread, "Has some text, and some text."]
    (tc,) = calkit.latex.parse_comments(lines, "a.tex")
    assert tc.detached and (tc.highlight or "") == text and not tc.attrs
    assert tc.render() == thread
    (found,) = calkit.latex.list_comments("a.tex", lambda _: "\n".join(lines))
    assert found["anchor"] is None
    assert found["highlight"]["text"] == text
    assert found["highlight"]["detached"] is True
