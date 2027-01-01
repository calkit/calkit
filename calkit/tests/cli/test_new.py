"""Tests for ``cli.new``."""

import io
import json
import os
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from unittest import mock

import git
import pytest
import typer
from typer.testing import CliRunner

import calkit
import calkit.environments.texlive
import calkit.latex
import calkit.schema
from calkit.cli.main.core import app
from calkit.environments import get_env_lock_fpath

runner = CliRunner()


def test_new_foreach_stage(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    subprocess.check_call(
        [
            "calkit",
            "new",
            "foreach-stage",
            "-n",
            "stage1",
            "--cmd",
            "echo {var} > {var}.txt",
            "--out",
            "{var}.txt",
            "one",
            "two",
            "three",
        ]
    )
    subprocess.check_call(["calkit", "run"])
    assert os.path.isfile("one.txt")
    # Add another stage that depends on one of these outputs
    subprocess.check_call(
        [
            "calkit",
            "new",
            "foreach-stage",
            "-n",
            "stage2",
            "--cmd",
            "cat {var}.txt > {var}-2.txt",
            "--out",
            "{var}-2.txt",
            "--dep",
            "{var}.txt",
            "one",
            "two",
            "three",
        ]
    )
    subprocess.check_call(["calkit", "run"])
    assert os.path.isfile("two-2.txt")


def test_new_figure(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    subprocess.check_call(
        [
            "calkit",
            "new",
            "figure",
            "--title",
            "This is a cool figure",
            "--description",
            "This is a cool description",
            "myfigure.png",
        ]
    )
    ck_info = calkit.load_calkit_info()
    assert "myfigure.png" in [fig["path"] for fig in ck_info["figures"]]
    # Check that we won't overwrite a figure
    with pytest.raises(subprocess.CalledProcessError):
        subprocess.check_call(
            [
                "calkit",
                "new",
                "figure",
                "--title",
                "This is a cool figure",
                "--description",
                "This is a cool description",
                "myfigure.png",
            ]
        )
    # Check that we can create a stage
    subprocess.check_call(
        [
            "calkit",
            "new",
            "figure",
            "--title",
            "This is a cool figure 2",
            "--description",
            "This is the description.",
            "myfigure2.png",
            "--stage",
            "create-figure",
            "--cmd",
            "python plot.py",
            "--dep",
            "plot.py",
            "--dep",
            "data.csv",
        ]
    )
    pipeline = calkit.dvc.read_pipeline()
    stage = pipeline["stages"]["create-figure"]
    assert stage["cmd"] == "python plot.py"
    assert set(stage["deps"]) == set(["plot.py", "data.csv"])
    assert stage["outs"] == ["myfigure2.png"]
    # Test that we can use outs from stage
    subprocess.check_call(
        [
            "calkit",
            "new",
            "figure",
            "myfigure3.png",
            "--title",
            "This is a cool figure 3",
            "--description",
            "This is the description.",
            "--stage",
            "create-figure3",
            "--cmd",
            "python plot.py",
            "--deps-from-stage-outs",
            "create-figure",
        ]
    )
    pipeline = calkit.dvc.read_pipeline()
    assert pipeline["stages"]["create-figure3"]["deps"] == ["myfigure2.png"]
    # A figure drawn by hand names who drew it, and what they used
    subprocess.check_call(
        [
            "calkit",
            "new",
            "figure",
            "schematic.png",
            "--title",
            "Schematic",
            "--description",
            "Drawn by hand.",
            "--created-by-email",
            "me@x.edu",
            "--created-with-ai",
            "Claude Opus 5",
        ]
    )
    ck_info = calkit.load_calkit_info()
    fig = [f for f in ck_info["figures"] if f["path"] == "schematic.png"][0]
    assert fig["created_by"] == {
        "email": "me@x.edu",
        "with_ai": "Claude Opus 5",
    }
    with pytest.raises(subprocess.CalledProcessError):
        subprocess.check_call(
            [
                "calkit",
                "new",
                "figure",
                "bad.png",
                "--title",
                "Bad",
                "--description",
                "Bad.",
                "--created-by-orcid",
                "0000-0002-1825-0098",
            ]
        )


def test_new_dataset(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    # A dataset someone collected names them, and the ORCID is normalized
    # and checked on the way in rather than at the next validation
    subprocess.check_call(
        [
            "calkit",
            "new",
            "dataset",
            "data/raw.csv",
            "--title",
            "Raw data",
            "--description",
            "Measured by hand.",
            "--created-by-email",
            "me@x.edu",
            "--created-by-orcid",
            "0000-0002-1825-0097",
        ]
    )
    ck_info = calkit.load_calkit_info()
    ds = ck_info["datasets"][0]
    assert ds["path"] == "data/raw.csv"
    assert ds["created_by"] == {
        "email": "me@x.edu",
        "orcid": "https://orcid.org/0000-0002-1825-0097",
    }
    assert "with_ai" not in ds["created_by"]
    # The disclosure goes on the person, as a list when there are several
    subprocess.check_call(
        [
            "calkit",
            "new",
            "dataset",
            "data/transcribed.csv",
            "--title",
            "Transcribed",
            "--description",
            "Transcribed from sheets.",
            "--created-by-orcid",
            "0000-0002-1694-233X",
            "--created-with-ai",
            "Claude Opus 5",
            "--created-with-ai",
            "Copilot",
        ]
    )
    ck_info = calkit.load_calkit_info()
    assert ck_info["datasets"][1]["created_by"] == {
        "orcid": "https://orcid.org/0000-0002-1694-233X",
        "with_ai": ["Claude Opus 5", "Copilot"],
    }
    # A mistyped ORCID, or a tool with nobody to answer for it, is refused
    for bad_opts in [
        [
            "--created-by-email",
            "me@x.edu",
            "--created-by-orcid",
            "0000-0002-1825-009X",
        ],
        ["--created-with-ai", "Claude Opus 5"],
        ["--created-by-email", "not-an-email"],
    ]:
        with pytest.raises(subprocess.CalledProcessError):
            subprocess.check_call(
                [
                    "calkit",
                    "new",
                    "dataset",
                    "data/bad.csv",
                    "--title",
                    "Bad",
                    "--description",
                    "Bad.",
                ]
                + bad_opts
            )
    ck_info = calkit.load_calkit_info()
    assert "data/bad.csv" not in [d["path"] for d in ck_info["datasets"]]
    # Without any of the flags nothing is written, as before
    subprocess.check_call(
        [
            "calkit",
            "new",
            "dataset",
            "data/plain.csv",
            "--title",
            "Plain",
            "--description",
            "Plain.",
        ]
    )
    ck_info = calkit.load_calkit_info()
    assert "created_by" not in ck_info["datasets"][2]


def test_new_result(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    subprocess.check_call(
        [
            "calkit",
            "new",
            "result",
            "results/metrics.json",
            "--title",
            "Key metrics",
        ]
    )
    ck_info = calkit.load_calkit_info()
    # Calkit init writes the schema modeline into an otherwise empty file,
    # and declaring something must not wipe it out
    with open("calkit.yaml") as f:
        assert f.read().startswith(calkit.schema.MODELINE)
    assert ck_info["results"][0]["path"] == "results/metrics.json"
    assert ck_info["results"][0]["title"] == "Key metrics"
    # Won't overwrite without -f
    with pytest.raises(subprocess.CalledProcessError):
        subprocess.check_call(
            [
                "calkit",
                "new",
                "result",
                "results/metrics.json",
                "--title",
                "Key metrics",
            ]
        )
    # Several results can share a file, each naming a value inside it, since
    # a result is identified by its path and key together
    for key in ["mean", "std"]:
        subprocess.check_call(
            ["calkit", "new", "result", "results/metrics.json", "--key", key]
        )
    ck_info = calkit.load_calkit_info()
    by_key = {r.get("key"): r for r in ck_info["results"]}
    assert by_key["mean"]["path"] == "results/metrics.json"
    assert by_key["std"]["path"] == "results/metrics.json"
    # Re-declaring the same path and key is what counts as a duplicate
    with pytest.raises(subprocess.CalledProcessError):
        subprocess.check_call(
            ["calkit", "new", "result", "results/metrics.json", "--key", "std"]
        )
    # A name can be attached for referring to the result later
    subprocess.check_call(
        [
            "calkit",
            "new",
            "result",
            "results/metrics.json",
            "--key",
            "metrics.rmse",
            "--name",
            "error",
        ]
    )
    ck_info = calkit.load_calkit_info()
    by_key = {r.get("key"): r for r in ck_info["results"]}
    assert by_key["metrics.rmse"]["name"] == "error"


def test_new_presentation(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    subprocess.check_call(
        [
            "calkit",
            "new",
            "presentation",
            "slides/talk.pdf",
            "--title",
            "Kickoff",
            "--stage",
            "build-slides",
        ]
    )
    ck_info = calkit.load_calkit_info()
    pres = ck_info["presentations"]
    assert pres[0]["path"] == "slides/talk.pdf"
    assert pres[0]["stage"] == "build-slides"
    # A template starts its source, with a stage that builds it, and gives
    # its kind, in a folder given or at the path given
    res = runner.invoke(
        app,
        ["new", "pres", "beamer", "--title", "Talk", "-t", "latex/beamer"],
    )
    assert res.exit_code == 0, res.output
    res = runner.invoke(
        app,
        ["new", "pres", "p/p.typ", "--title", "P", "-t", "typst/poster"],
    )
    assert res.exit_code == 0, res.output
    ck_info = calkit.load_calkit_info()
    assert ck_info["presentations"][1:] == [
        # Declared by the PDF its stage builds, as it'd be exported
        {
            "path": "beamer/slides.pdf",
            "title": "Talk",
            "kind": "slides",
            "stage": "beamer",
        },
        {"path": "p/p.pdf", "title": "P", "kind": "poster", "stage": "p"},
    ]
    assert "\\documentclass{beamer}" in open("beamer/slides.tex").read()
    assert os.path.isfile("p/calkit.typ")
    assert ck_info["pipeline"]["stages"]["p"]["kind"] == "typst"
    # Not one for a publication, or the wrong kind
    for args, message in [
        (["x", "-t", "latex/article"], "not for a presentation"),
        (["x", "-t", "latex/beamer", "--kind", "poster"], "not poster"),
        (["x.pdf", "-e", "_system"], "only applies when creating"),
    ]:
        res = runner.invoke(app, ["new", "pres", *args, "--title", "T"])
        assert res.exit_code != 0, args
        assert message in res.output, res.output
    assert not os.path.exists("x")


def test_new_document(tmp_dir):
    def new_document(*args: str, command: str = "document"):
        return runner.invoke(app, ["new", command, *args])

    repo = git.Repo.init()
    repo.git.config(["user.email", "test@example.com"])
    repo.git.config(["user.name", "Calkit Test"])
    with open("calkit.yaml", "w") as f:
        f.write(
            "name: docs\n"
            "publications:\n"
            "  - path: old/paper.pdf\n"
            "    kind: journal-article\n"
        )
    repo.git.add(["-A"])
    repo.git.commit(["-m", "Start"])
    # LaTeX, with the title escaped, folders created, a stage named for its
    # folder, in a new TeX Live environment, and committed
    res = new_document(
        "drafts/main.tex", "--title", "50% of R&D", "--description", "Notes"
    )
    assert res.exit_code == 0, res.output
    with open("drafts/main.tex") as f:
        tex = f.read()
    assert "\\documentclass{article}" in tex
    assert "\\title{50\\% of R\\&D}" in tex
    assert "\\maketitle" in tex
    assert tex.rstrip().endswith("\\end{document}")
    # Declared by the PDF its stage builds, as it'd be exported
    assert calkit.load_calkit_info()["documents"] == [
        {
            "path": "drafts/main.pdf",
            "title": "50% of R&D",
            "description": "Notes",
            "stage": "drafts",
        }
    ]
    assert calkit.load_calkit_info()["pipeline"]["stages"]["drafts"] == {
        "kind": "latex",
        "environment": "tex",
        "target_path": "drafts/main.tex",
    }
    assert calkit.load_calkit_info()["environments"]["tex"] == (
        calkit.environments.texlive.DEFAULT_ENVIRONMENT
    )
    assert repo.head.commit.message.strip() == "Add document drafts/main.tex"
    assert not repo.is_dirty(untracked_files=True)
    # Quarto gets YAML front matter with the title quoted
    res = new_document("talk/talk.qmd", "--title", 'Results: a "first" look')
    assert res.exit_code == 0, res.output
    with open("talk/talk.qmd") as f:
        assert f.read() == '---\ntitle: "Results: a \\"first\\" look"\n---\n\n'
    # Typst gets Calkit's library beside it, committed with it
    res = new_document("paper/paper.typ", "--title", 'A "Typst" paper')
    assert res.exit_code == 0, res.output
    with open("paper/paper.typ") as f:
        assert f.read() == (
            '#import "calkit.typ": *\n\n'
            '#set document(title: "A \\"Typst\\" paper")\n\n'
            '#align(center, text(17pt, weight: "bold", '
            '"A \\"Typst\\" paper"))\n\n'
            "Start writing here.\n"
        )
    assert os.path.isfile("paper/calkit.typ")
    assert not repo.is_dirty(untracked_files=True)
    # MyST gets front matter, and plain Markdown a heading
    res = new_document("notes/myst.md", "--title", "MyST doc", "--myst")
    assert res.exit_code == 0, res.output
    with open("notes/myst.md") as f:
        assert f.read() == '---\ntitle: "MyST doc"\n---\n\n'
    res = new_document("notes/plain.md", "--title", "Plain", "--no-commit")
    assert res.exit_code == 0, res.output
    with open("notes/plain.md") as f:
        assert f.read() == "# Plain\n"
    assert repo.is_dirty(untracked_files=True)
    assert repo.head.commit.message.strip() == "Add document notes/myst.md"
    # Only the one with a description is declared, since the others are
    # found by the stages building them or, in notes/, their folder, which
    # gives neither Markdown document a stage, MyST having no myst.yml
    ck_info = calkit.load_calkit_info()
    assert [d["path"] for d in ck_info["documents"]] == ["drafts/main.pdf"]
    assert {
        name: s["target_path"]
        for name, s in ck_info["pipeline"]["stages"].items()
    } == {
        "drafts": "drafts/main.tex",
        "talk": "talk/talk.qmd",
        "paper": "paper/paper.typ",
    }
    # Refusals: unknown extension, --myst on a non-Markdown file, a path
    # already declared anywhere, an existing file, and a path outside
    for args, message in [
        (["notes/doc.docx"], "Unknown document format"),
        (["notes/doc.tex", "--myst"], "--myst only applies"),
        (["drafts/main.tex", "-f"], "already declared as a document"),
        (["talk/talk.qmd", "-f"], "already built by stage 'talk'"),
        (["notes/README"], "Unknown document format"),
        (["../outside.md"], "inside the project"),
    ]:
        res = new_document(*args, "--title", "T")
        assert res.exit_code != 0
        assert message in res.output
    os.makedirs("paper", exist_ok=True)
    with open("paper/paper.tex", "w") as f:
        f.write("keep")
    res = new_document("paper/paper.tex", "--title", "T")
    assert res.exit_code != 0
    assert "already exists" in res.output
    with open("paper/paper.tex") as f:
        assert f.read() == "keep"
    # Overwriting replaces the file
    res = new_document("paper/paper.tex", "--title", "T", "--overwrite")
    assert res.exit_code == 0, res.output
    with open("paper/paper.tex") as f:
        assert "\\title{T}" in f.read()
    # Its folder's name taken, its stage's is numbered
    stages = calkit.load_calkit_info()["pipeline"]["stages"]
    assert stages["paper-2"]["target_path"] == "paper/paper.tex"
    # So is a path declared as a publication or presentation
    with open("calkit.yaml") as f:
        ck_yaml = f.read()
    with open("calkit.yaml", "w") as f:
        f.write(
            ck_yaml
            + "presentations:\n  - path: slides/slides.qmd\n    kind: slides\n"
        )
    res = new_document("slides/slides.qmd", "--title", "T")
    assert res.exit_code != 0
    assert "already declared as a presentation" in res.output
    # A kind declares it a publication or presentation, and a template of
    # its format brings its files, with its document at the path given
    res = new_document(
        "jfm/main.tex",
        "--title",
        "Flow & drag",
        "--kind",
        "journal-article",
        "--template",
        "latex/jfm",
        command="publication",
    )
    assert res.exit_code == 0, res.output
    with open("jfm/main.tex") as f:
        assert "\\title{Flow \\& drag}" in f.read()
    assert sorted(os.listdir("jfm")) == sorted(
        ["main.tex", "jfm.bst", "jfm.cls", "lineno-FLM.sty", "upmath.sty"]
    )
    res = new_document(
        "ieee/paper.typ", "--title", "Drag", "--template", "typst/ieee"
    )
    assert res.exit_code == 0, res.output
    with open("ieee/paper.typ") as f:
        typ = f.read()
    assert '  title: "Drag",\n' in typ
    assert '#import "calkit.typ": *' in typ
    assert os.path.isfile("ieee/calkit.typ")
    res = new_document(
        "deck/deck.qmd", "--title", "Talk", "--kind", "slides", command="pres"
    )
    assert res.exit_code == 0, res.output
    ck_info = calkit.load_calkit_info()
    assert ck_info["publications"][-1] == {
        "path": "jfm/main.pdf",
        "title": "Flow & drag",
        "kind": "journal-article",
        "stage": "jfm",
    }
    assert ck_info["presentations"][-1] == {
        "path": "deck/deck.qmd",
        "title": "Talk",
        "kind": "slides",
        "stage": "deck",
    }
    assert ck_info["documents"][-1]["path"] == "drafts/main.pdf"
    assert ck_info["pipeline"]["stages"]["ieee"]["target_path"] == (
        "ieee/paper.typ"
    )
    assert not [
        p
        for p in repo.untracked_files
        if p.startswith(("jfm/", "ieee/", "deck/"))
    ]
    for args, message in [
        (["x/x.qmd", "--template", "latex/jfm"], "No .qmd template"),
        (["x/x.typ", "--template", "latex/jfm"], "No .typ template"),
        (["x/x.tex", "--template", "latex/nope"], "No .tex template"),
        (["x/calkit.typ"], "Calkit's Typst library"),
        (["x/x.md", "--stage", "x"], "Plain Markdown has no stage"),
        (["x/x.md", "--myst", "--stage", "x"], "needs a myst.yml"),
        (["x/x.typ", "--stage", "x", "-e", "nope"], "'nope' does not exist"),
        (["x/x.typ", "-e", "nope"], "'nope' does not exist"),
        (["x/x.typ", "--stage", "x", "--no-stage"], "only one of"),
        # Building into a PDF already declared
        (["old/paper.typ"], "old/paper.pdf is already declared"),
    ]:
        res = new_document(*args, "--title", "T")
        assert res.exit_code != 0
        assert message in res.output
    # A kind is given by creating a publication or presentation, which
    # checks it against the template
    for command, args, message in [
        ("document", ["x/x.tex", "--kind", "slides"], "--kind"),
        ("pub", ["x/x.tex", "--kind", "novel"], "Unknown publication kind"),
        (
            "pub",
            ["x/x.tex", "--kind", "journal-article", "-t", "latex/beamer"],
            "is for slides, not journal-article",
        ),
        (
            "pres",
            ["x/x.typ", "--kind", "poster", "--template", "typst/slides"],
            "not poster",
        ),
        ("pres", ["x/x.typ"], "--kind is required"),
        ("pres", ["x/x.pdf", "--myst"], "--myst only"),
        ("pub", ["x/x.pdf", "--kind", "report", "--myst"], "--myst only"),
    ]:
        res = new_document(*args, "--title", "T", command=command)
        assert res.exit_code != 0, args
        # Without colors, which split an option's name on CI
        output = re.sub(r"\x1b\[[0-9;]*m", "", res.output)
        assert message in output, output
    assert not os.path.exists("x")
    # Nothing is written through a symlink out of the project, or into Git's
    # folder
    outside = tempfile.mkdtemp()
    os.symlink(outside, "linked")
    os.makedirs("typ-dir")
    os.symlink(os.path.join(outside, "calkit.typ"), "typ-dir/calkit.typ")
    os.makedirs("tpl")
    os.symlink(os.path.join(outside, "jfm.cls"), "tpl/jfm.cls")
    for args, message in [
        (["linked/doc.md"], "outside the project"),
        (["linked/paper.typ"], "outside the project"),
        (["typ-dir/paper.typ"], "outside the project"),
        (["tpl/main.tex", "--template", "latex/jfm"], "outside the project"),
        ([".git/doc.md"], "inside the project"),
    ]:
        res = new_document(*args, "--title", "T")
        assert res.exit_code != 0, args
        assert message in res.output
    assert os.listdir(outside) == []
    assert not os.path.exists("tpl/main.tex")
    # Slides and posters start from their format's starter, and a title
    # that isn't ASCII is written as UTF-8 everywhere
    res = new_document(
        "beam/talk.tex", "--title", "Café", "--kind", "slides", command="pres"
    )
    assert res.exit_code == 0, res.output
    with open("beam/talk.tex", encoding="utf-8") as f:
        tex = f.read()
    assert "\\documentclass{beamer}" in tex and "\\title{Café}" in tex
    res = new_document(
        "tslides/s.typ", "--title", "Café", "--kind", "slides", command="pres"
    )
    assert res.exit_code == 0, res.output
    with open("tslides/s.typ", encoding="utf-8") as f:
        typ = f.read()
    assert 'paper: "presentation-16-9"' in typ and '"Café"' in typ
    assert os.path.isfile("tslides/calkit.typ")
    with open("deck/deck.qmd", encoding="utf-8") as f:
        assert "format: revealjs\n" in f.read()
    res = new_document(
        "poster/poster.tex",
        "--title",
        "P",
        "--kind",
        "poster",
        "--template",
        "latex/beamerposter",
        command="pres",
    )
    assert res.exit_code == 0, res.output
    with open("calkit.yaml", encoding="utf-8") as f:
        assert "title: Café" in f.read()
    # An existing source, with no template, is only declared, as before
    # documents could be created, kept as it is
    os.makedirs("mine")
    for name in ["mine.tex", "talk.typ"]:
        with open(f"mine/{name}", "w") as f:
            f.write("Mine.\n")
    for command, args in [
        (
            "pub",
            ["mine/mine.tex", "--kind", "journal-article", "--stage", "mine"],
        ),
        ("pres", ["mine/talk.typ"]),
    ]:
        res = new_document(*args, "--title", "M", command=command)
        assert res.exit_code == 0, res.output
    ck_info = calkit.load_calkit_info()
    assert {
        "path": "mine/mine.tex",
        "kind": "journal-article",
        "title": "M",
        "stage": "mine",
    } in ck_info["publications"]
    assert {"path": "mine/talk.typ", "title": "M"} in [
        {k: v for k, v in p.items() if v is not None}
        for p in ck_info["presentations"]
    ]
    assert "mine" not in ck_info["pipeline"]["stages"]
    for name in ["mine.tex", "talk.typ"]:
        with open(f"mine/{name}") as f:
            assert f.read() == "Mine.\n"
    # With a stage that builds it, in this machine's environment by
    # default, which the document's entry names
    res = new_document(
        "built/paper.typ", "--title", "Built", "--stage", "built-paper"
    )
    assert res.exit_code == 0, res.output
    ck_info = calkit.load_calkit_info()
    assert ck_info["pipeline"]["stages"]["built-paper"] == {
        "kind": "typst",
        "environment": "_system",
        "target_path": "built/paper.typ",
    }
    assert ck_info["documents"][-1]["path"] == "drafts/main.pdf"
    res = new_document(
        "built/talk.qmd", "--title", "T", "--stage", "built-paper"
    )
    assert res.exit_code != 0
    assert "already exists" in res.output
    os.makedirs("site", exist_ok=True)
    with open("site/myst.yml", "w") as f:
        f.write("version: 1\n")
    res = new_document(
        "site/index.md", "--title", "Site", "--myst", "--stage", "site"
    )
    assert res.exit_code == 0, res.output
    assert calkit.load_calkit_info()["pipeline"]["stages"]["site"] == {
        "kind": "myst",
        "environment": "_system",
        "target_path": "site/index.md",
    }
    # .markdown is Markdown too
    res = new_document("notes/other.markdown", "--title", "Other")
    assert res.exit_code == 0, res.output
    with open("notes/other.markdown") as f:
        assert f.read() == "# Other\n"
    # One nothing else would find is declared
    res = new_document("loose/plain.md", "--title", "Loose")
    assert res.exit_code == 0, res.output
    assert calkit.load_calkit_info()["documents"][-1] == {
        "path": "loose/plain.md",
        "title": "Loose",
    }


def test_new_publication(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    subprocess.check_call(
        [
            "calkit",
            "new",
            "publication",
            "my-paper",
            "--template",
            "latex/article",
            "--kind",
            "journal-article",
            "--title",
            "This is a cool title",
            "--description",
            "This is a cool description.",
            "--stage",
            "build-latex-article",
            "--environment",
            "my-latex-env",
        ]
    )
    ck_info = calkit.load_calkit_info()
    print(ck_info)
    assert (
        ck_info["environments"]["my-latex-env"]
        == calkit.environments.texlive.DEFAULT_ENVIRONMENT
    )
    assert ck_info["publications"][0]["path"] == "my-paper/paper.pdf"
    stage = ck_info["pipeline"]["stages"]["build-latex-article"]
    assert stage["kind"] == "latex"
    assert stage["environment"] == "my-latex-env"
    assert stage["target_path"] == "my-paper/paper.tex"
    assert stage["outputs"] == ["my-paper/paper.pdf"]
    # A duplicate path fails cleanly rather than partially applying
    result = subprocess.run(
        [
            "calkit",
            "new",
            "publication",
            "my-paper",
            "--template",
            "latex/article",
            "--kind",
            "journal-article",
            "--title",
            "Again",
            "--stage",
            "build-latex-article",
            "--environment",
            "my-latex-env",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "already exists" in result.stderr
    # The description is optional and stays out of calkit.yaml when absent
    subprocess.check_call(
        [
            "calkit",
            "new",
            "publication",
            "my-paper-2",
            "--template",
            "latex/article",
            "--kind",
            "journal-article",
            "--title",
            "No description",
            "--stage",
            "build-latex-article-2",
            "--environment",
            "my-latex-env",
        ]
    )
    ck_info = calkit.load_calkit_info()
    pub2 = ck_info["publications"][1]
    assert pub2["path"] == "my-paper-2/paper.pdf"
    assert "description" not in pub2
    # A template that brings its own class and style files declares them as
    # stage inputs, else editing them wouldn't rebuild the paper and the
    # in-browser preview couldn't compile it at all
    subprocess.check_call(
        [
            "calkit",
            "new",
            "publication",
            "jfm-paper",
            "--template",
            "latex/jfm",
            "--kind",
            "journal-article",
            "--title",
            "A JFM paper",
            "--stage",
            "build-jfm-paper",
            "--environment",
            "my-latex-env",
        ]
    )
    ck_info = calkit.load_calkit_info()
    stage = ck_info["pipeline"]["stages"]["build-jfm-paper"]
    assert stage["inputs"] == [
        "jfm-paper/jfm.bst",
        "jfm-paper/jfm.cls",
        "jfm-paper/lineno-FLM.sty",
        "jfm-paper/upmath.sty",
    ]
    # The article template needs nothing beyond its own .tex
    article_stage = ck_info["pipeline"]["stages"]["build-latex-article"]
    assert article_stage.get("inputs", []) == []
    # The PNAS template brings its class, article type style, and
    # bibliography, and its environment gets the TeX Live packages the class
    # loads that a build may not detect
    subprocess.check_call(
        [
            "calkit",
            "new",
            "publication",
            "pnas-paper",
            "--template",
            "latex/pnas",
            "--kind",
            "journal-article",
            "--title",
            "A PNAS paper",
            "--stage",
            "build-pnas-paper",
            "--environment",
            "pnas-tex",
            "--dep",
            "figures/fig.pdf",
        ]
    )
    for fname in [
        "pnas-new.cls",
        "pnasresearcharticle.sty",
        "pnas-new.bst",
        "jabbrv.sty",
        "jabbrv-ltwa-all.ldf",
        "jabbrv-ltwa-en.ldf",
        "references.bib",
        ".gitignore",
    ]:
        assert os.path.isfile(os.path.join("pnas-paper", fname))
    with open("pnas-paper/paper.tex") as f:
        pnas_tex = f.read()
    assert "\\title{A PNAS paper}\n" in pnas_tex
    assert "\\setboolean{displaywatermark}{false}" in pnas_tex
    ck_info = calkit.load_calkit_info()
    assert ck_info["environments"]["pnas-tex"]["packages"] == [
        "babel-english",
        "helvetic",
        "ragged2e",
        "dvips",
    ]
    assert ck_info["publications"][-1]["path"] == "pnas-paper/paper.pdf"
    stage = ck_info["pipeline"]["stages"]["build-pnas-paper"]
    assert stage["environment"] == "pnas-tex"
    assert stage["inputs"] == [
        "figures/fig.pdf",
        "pnas-paper/jabbrv-ltwa-all.ldf",
        "pnas-paper/jabbrv-ltwa-en.ldf",
        "pnas-paper/jabbrv.sty",
        "pnas-paper/pnas-new.bst",
        "pnas-paper/pnas-new.cls",
        "pnas-paper/pnasresearcharticle.sty",
        "pnas-paper/references.bib",
    ]
    assert "pnas-paper/paper.tex" in subprocess.check_output(
        ["git", "ls-files", "pnas-paper"], text=True
    )


@pytest.mark.needs("npm", "bun")
def test_new_js_env(tmp_dir, monkeypatch):
    subprocess.check_call(["calkit", "init"])
    ck_info = calkit.load_calkit_info()
    ck_info["environments"] = {"py": {"kind": "uv", "path": "pyproject.toml"}}
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    subprocess.check_call(
        [
            "calkit",
            "new",
            "npm-env",
            "-n",
            "js",
            "--description",
            "For diagrams.",
            "semver@7.6.3",
        ]
    )
    # In the project directory, where scripts anywhere find its packages,
    # though another environment is defined
    env = calkit.load_calkit_info()["environments"]["js"]
    assert env == {
        "kind": "npm",
        "path": "package.json",
        "description": "For diagrams.",
    }
    with open("package.json") as f:
        assert json.load(f)["dependencies"] == {"semver": "^7.6.3"}
    repo = git.Repo()
    assert {"package.json", "package-lock.json"} <= set(
        repo.git.ls_files().split()
    )
    # node_modules is left out of Git without the project ignoring it
    assert os.path.isdir("node_modules/semver")
    assert not repo.is_dirty(untracked_files=True)
    assert not repo.ignored("package.json")
    # Another goes in its own folder, as does one with no packages
    subprocess.check_call(
        ["calkit", "new", "bun-env", "-n", "bun-js", "semver@7.6.3"]
    )
    env = calkit.load_calkit_info()["environments"]["bun-js"]
    assert env == {"kind": "bun", "path": ".calkit/envs/bun-js/package.json"}
    assert os.path.isfile(".calkit/envs/bun-js/bun.lock")
    assert ".calkit/envs/bun-js/bun.lock" in repo.git.ls_files().split()
    assert not repo.is_dirty(untracked_files=True)
    subprocess.check_call(["calkit", "new", "npm-env", "-n", "empty"])
    with open(".calkit/envs/empty/package.json") as f:
        assert json.load(f) == {"name": "empty", "private": True}
    # npm makes no node_modules for it, but it's installed, so it isn't
    # checked again
    assert os.path.isdir(".calkit/envs/empty/node_modules")
    for n in range(2):
        res = subprocess.run(
            ["calkit", "xenv", "-n", "empty", "-v", "--", "node", "-e", "0"],
            capture_output=True,
            text=True,
        )
        assert res.returncode == 0, res.stderr
    assert "install" not in res.stdout + res.stderr
    # Packages added without a check are left out of Git too
    subprocess.check_call(
        ["calkit", "new", "npm-env", "-n", "nc", "--path", "nc/package.json"]
        + ["--no-check", "semver@7.6.3"]
    )
    assert os.path.isfile("nc/node_modules/.gitignore")
    assert not repo.is_dirty(untracked_files=True)
    # Only a package.json, and one no other environment uses
    for args, msg in [
        (["-n", "x", "--path", "x/requirements.txt"], "must be a"),
        (["-n", "x", "--path", "x/my-package.json"], "must be a"),
        (["-n", "x", "--path", "package.json"], "already uses"),
        (["-n", "js"], "already exists"),
    ]:
        res = subprocess.run(
            ["calkit", "new", "npm-env"] + args, capture_output=True, text=True
        )
        assert res.returncode != 0
        assert msg in res.stderr + res.stdout
    # Its package manager is offered before anything is written
    from calkit.cli.main.core import app

    offered = []
    monkeypatch.setattr(
        "calkit.install.add_installed_to_path", lambda app: False
    )
    monkeypatch.setattr(
        "calkit.install.prompt_and_install",
        lambda app, interactive: offered.append(app),
    )
    cli_res = CliRunner().invoke(app, ["new", "bun-env", "-n", "b2", "semver"])
    assert cli_res.exit_code != 0
    assert "bun isn't installed" in cli_res.output
    assert offered == ["bun"]
    assert not os.path.exists(".calkit/envs/b2")
    assert "b2" not in calkit.load_calkit_info()["environments"]


def test_new_scheduler_env(tmp_dir, tmp_path, monkeypatch):
    import calkit.core
    import calkit.workspace as ws

    subprocess.check_call(["calkit", "init"])
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    config_path = home / ".ssh" / "config"
    # SSH is faked: a check passes once a connection has been opened, and
    # an entry shares connections once written
    opened: list[list[str]] = []
    real_run = subprocess.run

    def run(argv, *args, **kwargs):
        if argv[0] != "ssh":
            return real_run(argv, *args, **kwargs)
        if "BatchMode=yes" not in argv:
            opened.append(argv)
            return subprocess.CompletedProcess(argv, 0)
        if opened:
            return subprocess.CompletedProcess(argv, 0)
        raise subprocess.CalledProcessError(
            255, argv, stderr=b"Permission denied (keyboard-interactive)."
        )

    def ssh_config(argv, **kwargs):
        shared = config_path.is_file() and "ControlMaster" in (
            config_path.read_text()
        )
        return f"user pete\ncontrolmaster {'auto' if shared else 'false'}\n".encode()

    monkeypatch.setattr(ws.subprocess, "run", run)
    monkeypatch.setattr(ws.subprocess, "check_output", ssh_config)
    monkeypatch.setattr(calkit.core, "is_tty", lambda: False)
    # This machine's scheduler isn't connected to, nor is one when asked
    # not to
    for kind, args in [
        ("slurm-env", ["-n", "local"]),
        ("pbs-env", ["-n", "skipped", "--host", "c2", "--no-check-host"]),
    ]:
        res = runner.invoke(app, ["new", kind, "--no-commit"] + args)
        assert res.exit_code == 0, res.output
    assert "Can't reach" not in res.output
    # Without a terminal, one that can't be reached is still added, with a
    # warning saying what to write and run
    res = runner.invoke(
        app,
        ["new", "slurm-env", "-n", "cluster", "--host", "c1"]
        + ["--no-commit"],
    )
    assert res.exit_code == 0, res.output
    assert "Can't reach host 'c1' yet" in res.output
    assert "Host c1" in res.output and "ControlMaster auto" in res.output
    assert "HostName <address>" in res.output
    assert "ssh c1" in res.output
    assert calkit.load_calkit_info()["environments"]["cluster"] == {
        "kind": "slurm",
        "host": "c1",
    }
    assert not config_path.exists() and opened == []
    # On a terminal, an entry sharing connections is offered, then opening
    # one, and the check passes after
    monkeypatch.setattr(calkit.core, "is_tty", lambda: True)
    answers = iter(["y", "login.example.edu", "me", "y", "y"])
    monkeypatch.setattr("builtins.input", lambda *a: next(answers))
    res = runner.invoke(
        app, ["new", "pbs-env", "-n", "c2", "--host", "c2", "--no-commit"]
    )
    assert res.exit_code == 0, res.output
    assert "Connected to 'c2'" in res.output
    assert "ssh c2" in res.output
    assert opened == [["ssh", "c2", "true"]]
    written = config_path.read_text()
    assert "Host c2\n    HostName login.example.edu\n    User me\n" in written
    assert "ControlPath ~/.ssh/cm-%C" in written
    if sys.platform != "win32":
        assert oct(config_path.stat().st_mode)[-3:] == "600"
    # An existing entry is left alone, and once connected nothing is asked
    monkeypatch.setattr(
        "builtins.input", lambda *a: pytest.fail("asked again")
    )
    res = runner.invoke(
        app,
        ["new", "pbs-env", "-n", "c2", "--host", "c2", "-f", "--no-commit"],
    )
    assert res.exit_code == 0, res.output
    assert config_path.read_text() == written


def test_new_uv_env(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    subprocess.check_call(
        [
            "calkit",
            "new",
            "uv-env",
            "--name",
            "my-uv-env",
            "--python",
            "3.13",
            "--description",
            "For analysis.",
            "requests==2.32.3",
        ]
    )
    ck_info = calkit.load_calkit_info()
    env = ck_info["environments"]["my-uv-env"]
    assert env == {
        "kind": "uv",
        "path": "pyproject.toml",
        "description": "For analysis.",
    }
    # The interpreter is pinned, not just floored, and an exact version
    # given for a package is kept rather than resolved to the latest
    with open(".python-version") as f:
        assert f.read().strip() == "3.13"
    with open("pyproject.toml") as f:
        pyproject = f.read()
    assert 'requires-python = ">=3.13"' in pyproject
    assert '"requests==2.32.3"' in pyproject
    assert ".python-version" in git.Repo().git.ls_files().split()
    # Test one in a subdirectory when another env already exists, and one
    # that comes before another top-level key, which keeps its blank line
    with open("calkit.yaml", "a") as f:
        f.write("\npipeline:\n  stages: {}\n")
    subprocess.check_call(
        [
            "calkit",
            "new",
            "uv-env",
            "--name",
            "main",
            "--path",
            ".calkit/envs/main/pyproject.toml",
            "--python",
            "3.13",
            "requests",
        ]
    )
    ck_info = calkit.load_calkit_info()
    env = ck_info["environments"]["main"]
    assert env["path"] == ".calkit/envs/main/pyproject.toml"
    with open(".calkit/envs/main/.python-version") as f:
        assert f.read().strip() == "3.13"
    with open("calkit.yaml") as f:
        ck_txt = f.read()
    assert (
        "    description: For analysis.\n"
        "  main:\n"
        "    kind: uv\n"
        "    path: .calkit/envs/main/pyproject.toml\n"
        "\npipeline:\n"
    ) in ck_txt
    # An existing interpreter pin is kept
    os.makedirs(".calkit/envs/other")
    with open(".calkit/envs/other/.python-version", "w") as f:
        f.write("3.12.0\n")
    subprocess.check_call(
        [
            "calkit",
            "new",
            "uv-env",
            "--name",
            "other",
            "--path",
            ".calkit/envs/other/pyproject.toml",
            "--python",
            "3.12",
            "--no-check",
        ]
    )
    with open(".calkit/envs/other/.python-version") as f:
        assert f.read() == "3.12.0\n"
    assert ".calkit/envs/other/.python-version" not in (
        git.Repo().git.ls_files().split()
    )
    # One that disagrees with --python is refused before anything is written
    os.makedirs(".calkit/envs/mismatch")
    with open(".calkit/envs/mismatch/.python-version", "w") as f:
        f.write("3.12\n")
    res = subprocess.run(
        ["calkit", "new", "uv-env", "--name", "mismatch", "--path"]
        + [".calkit/envs/mismatch/pyproject.toml", "--python", "3.13"],
        capture_output=True,
        text=True,
    )
    assert res.returncode != 0
    assert "already pins Python '3.12'" in res.stdout + res.stderr
    assert not os.path.isfile(".calkit/envs/mismatch/pyproject.toml")
    assert "mismatch" not in calkit.load_calkit_info()["environments"]
    # A pin the project ignores isn't committed, whether written here or
    # already there
    with open(".gitignore", "a") as f:
        f.write("\n.python-version\n")
    os.makedirs(".calkit/envs/ignored1")
    with open(".calkit/envs/ignored1/.python-version", "w") as f:
        f.write("3.12\n")
    for i, python_args in enumerate([["--python", "3.12"], []]):
        subprocess.check_call(
            ["calkit", "new", "uv-env", "--name", f"ignored{i}", "--path"]
            + [f".calkit/envs/ignored{i}/pyproject.toml", "--no-check"]
            + python_args
        )
        repo = git.Repo()
        assert os.path.isfile(f".calkit/envs/ignored{i}/.python-version")
        assert f"ignored{i}" in calkit.load_calkit_info()["environments"]
        assert f".calkit/envs/ignored{i}/pyproject.toml" in (
            repo.git.ls_files().split()
        )
        assert not repo.is_dirty(path="calkit.yaml")


@pytest.mark.xdist_group("texlive")
def test_new_texlive_env(tmp_dir, texlive_user_home, monkeypatch):
    monkeypatch.setenv("CALKIT_USER_HOME", texlive_user_home)
    from calkit.environments import texlive

    subprocess.check_call(["calkit", "init"])
    # Locked, installed, and committed with its lock
    subprocess.check_call(["calkit", "new", "texlive-env", "booktabs"])
    env = calkit.load_calkit_info()["environments"]["tex"]
    # The release is written out, so a new default doesn't move it
    assert env == {
        "kind": "texlive",
        "release": texlive.DEFAULT_RELEASE,
        "packages": ["booktabs"],
    }
    repo = git.Repo()
    assert repo.head.commit.message.strip() == "Add TeX Live environment tex"
    assert ".calkit/env-locks/tex.json" in repo.git.ls_files().split()
    # A name already taken is refused unless overwriting it
    cmd = ["calkit", "new", "texlive-env", "--no-check", "--release", "2024"]
    assert subprocess.run(cmd, capture_output=True).returncode != 0
    subprocess.check_call(cmd + ["-f", "--pandoc", "3.12"])
    env = calkit.load_calkit_info()["environments"]["tex"]
    assert env == {"kind": "texlive", "release": 2024, "pandoc": "3.12"}


def test_new_matlab_env(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    # The release is written as MathWorks does
    cmd = ["calkit", "new", "matlab-env", "--no-check", "-r", "r2025B"]
    subprocess.check_call(
        cmd
        + ["chebfun", "cvx@2.2.2", "-p", "Optimization Toolbox"]
        + ["--add-path", "src"]
    )
    env = calkit.load_calkit_info()["environments"]["matlab"]
    assert env == {
        "kind": "matlab",
        "release": "R2025b",
        "products": ["Optimization Toolbox"],
        "add_path": ["src"],
        "packages": ["chebfun", "cvx@2.2.2"],
    }
    repo = git.Repo()
    assert repo.head.commit.message.strip() == "Add MATLAB environment matlab"
    # A name already taken is refused unless overwriting it, and a release
    # that isn't one is said
    assert subprocess.run(cmd, capture_output=True).returncode != 0
    out = subprocess.run(
        cmd[:-1] + ["2025b", "-f"], capture_output=True, text=True
    )
    assert out.returncode != 0 and "isn't a MATLAB release" in out.stderr


def test_new_octave_env(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    cmd = ["calkit", "new", "octave-env", "--no-check", "--octave", "10.3.0"]
    subprocess.check_call(cmd + ["signal", "control@4.3.0"])
    env = calkit.load_calkit_info()["environments"]["octave"]
    assert env == {
        "kind": "octave",
        "octave": "10.3.0",
        "packages": ["signal", "control@4.3.0"],
    }
    repo = git.Repo()
    assert repo.head.commit.message.strip() == "Add Octave environment octave"
    assert subprocess.run(cmd, capture_output=True).returncode != 0


def test_new_uv_venv(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    subprocess.check_call(
        [
            "calkit",
            "new",
            "uv-venv",
            "-n",
            "my-uv-venv",
            "pandas>=2.0",
            "matplotlib",
        ]
    )
    ck_info = calkit.load_calkit_info_object()
    envs = ck_info.environments
    env = envs["my-uv-venv"]
    assert isinstance(env, calkit.models.environments.UvVenvEnvironment)
    assert env.path == "requirements.txt"
    # No prefix is pinned by default; it is resolved on the fly to .venv
    assert env.prefix is None
    assert env.kind == "uv-venv"
    subprocess.check_call(
        [
            "calkit",
            "new",
            "uv-venv",
            "-n",
            "my-uv-venv2",
            "--path",
            "requirements-2.txt",
            "--prefix",
            ".venv2",
            "pandas>=2.0",
            "matplotlib",
        ]
    )
    ck_info = calkit.load_calkit_info_object()
    envs = ck_info.environments
    env = envs["my-uv-venv2"]
    assert isinstance(env, calkit.models.environments.UvVenvEnvironment)
    assert env.path == "requirements-2.txt"
    assert env.prefix == ".venv2"
    assert env.kind == "uv-venv"


def test_new_conda_env(tmp_dir):
    with open("environment.yml", "w") as f:
        calkit.ryaml.dump(
            {
                "dependencies": ["python", "requests"],
                "name": "whatever",
                "channels": ["conda-forge"],
            },
            f,
        )
    subprocess.check_call(
        ["calkit", "new", "project", ".", "--name", "test", "--title", "Test"]
    )
    subprocess.check_call(
        [
            "calkit",
            "new",
            "conda-env",
            "--path",
            "environment.yml",
            "--name",
            "e1",
            "--no-check",
        ]
    )
    with open("environment.yml") as f:
        env = calkit.ryaml.load(f)
    assert env["name"] == "test.e1"
    assert env["dependencies"] == ["python", "requests"]


def test_new_project(tmp_dir):
    subprocess.check_call(
        ["calkit", "new", "project", ".", "--title", "My new project"]
    )
    repo = git.Repo()
    assert repo.git.ls_files("calkit.yaml")
    assert repo.git.ls_files("README.md")
    assert repo.git.ls_files(".devcontainer")
    ck_info = calkit.load_calkit_info()
    assert ck_info["title"] == "My new project"


def test_new_project_existing_repo(tmp_dir):
    subprocess.check_call(["git", "init"])
    subprocess.check_call(
        [
            "git",
            "remote",
            "add",
            "origin",
            "https://github.com/someone/somerepo.git",
        ]
    )
    subprocess.check_call(
        ["calkit", "new", "project", ".", "--title", "My new project"]
    )
    repo = git.Repo()
    assert repo.git.ls_files("calkit.yaml")
    assert repo.git.ls_files("README.md")
    assert repo.git.ls_files(".devcontainer")
    ck_info = calkit.load_calkit_info()
    assert ck_info["title"] == "My new project"


def test_new_project_existing_files(tmp_dir):
    subprocess.check_call(["touch", "some-existing-file.txt"])
    subprocess.check_call(
        ["calkit", "new", "project", ".", "--title", "My new project"]
    )
    repo = git.Repo()
    assert "some-existing-file.txt" in repo.untracked_files
    assert repo.git.ls_files("calkit.yaml")
    assert repo.git.ls_files("README.md")
    assert not repo.git.ls_files("some-other-file.txt")
    assert repo.git.ls_files(".devcontainer")
    ck_info = calkit.load_calkit_info()
    assert ck_info["title"] == "My new project"


def test_new_project_cloud(tmp_dir, monkeypatch, httpserver):
    # Respond to unexpected requests with a 404 instead of the default 500,
    # since the hub client retries 5xx responses with exponential backoff,
    # which would make a missing expectation take minutes to fail
    httpserver.no_handler_status_code = 404
    monkeypatch.setenv(
        "CALKIT_HUB_API_BASE_URL", httpserver.url_for("").rstrip("/")
    )
    monkeypatch.setenv("CALKIT_TEST_TOKEN", "test-token")
    project_resp = {
        "id": "00000000-0000-0000-0000-000000000001",
        "owner_account_id": "00000000-0000-0000-0000-000000000002",
        "owner_account_name": "test-user",
        "owner_account_display_name": "Test User",
        "owner_account_type": "user",
        "name": "my-project",
        "title": "My Project",
        "description": None,
        "is_public": False,
        "git_repo_url": "https://github.com/test-user/my-project",
        "created": "2024-01-01T00:00:00",
        "updated": "2024-01-01T00:00:00",
        "latest_git_rev": None,
        "status": None,
        "status_updated": None,
        "status_message": None,
        "current_user_access": "owner",
    }
    # Test `new project .` in an existing git repo with a remote
    httpserver.expect_ordered_request(
        "/projects", method="POST"
    ).respond_with_json(project_resp)
    subprocess.check_call(["git", "init"])
    subprocess.check_call(["git", "config", "user.name", "Test User"])
    subprocess.check_call(["git", "config", "user.email", "test@example.com"])
    subprocess.check_call(
        [
            "git",
            "remote",
            "add",
            "origin",
            "https://github.com/test-user/my-project.git",
        ]
    )
    subprocess.check_call(
        [
            "calkit",
            "new",
            "project",
            ".",
            "--title",
            "My Project",
            "--cloud",
        ]
    )
    ck_info = calkit.load_calkit_info()
    assert ck_info["title"] == "My Project"
    assert ck_info["owner"] == "test-user"
    assert ck_info["name"] == "my-project"
    assert ck_info["git_repo_url"] == "https://github.com/test-user/my-project"
    repo = git.Repo()
    assert repo.remotes.origin.url == "https://github.com/test-user/my-project"
    assert not repo.is_dirty(untracked_files=True)
    # Git gets GitHub credentials from the hub
    helpers = repo.git.config(
        "--local", "--get-all", calkit.git.GITHUB_CREDENTIAL_KEY
    ).split("\n")
    assert helpers[-1].endswith(" hub git-credential")
    # In a folder of the repo, creating on the hub would nest a second repo,
    # so it says to connect the folder's project instead, asking nothing
    result = subprocess.run(
        ["calkit", "new", "project", "sub", "--title", "Sub", "--cloud"],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "calkit update hub" in result.stderr + result.stdout
    assert not os.path.exists("sub")
    # Test 403: remote owner is an org not in Calkit hub; error should
    # surface the detected org name and a helpful hint
    httpserver.expect_ordered_request(
        "/projects", method="POST"
    ).respond_with_json(
        {
            "detail": (
                "Can only create projects for yourself or organizations "
                "you belong to"
            )
        },
        status=403,
    )
    result = subprocess.run(
        [
            "calkit",
            "new",
            "project",
            ".",
            "--title",
            "My Project",
            "--cloud",
            "--overwrite",
            "--git-url",
            "https://github.com/some-org/some-project",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "some-org" in result.stderr
    assert "organization exists on the hub" in result.stderr
    # Without the GitHub App, the error says where to install it
    httpserver.expect_ordered_request(
        "/projects", method="POST"
    ).respond_with_json(
        {"detail": "Calkit GitHub App not enabled for this account or repo."},
        status=422,
    )
    result = subprocess.run(
        ["calkit", "new", "project", ".", "--title", "My Project", "--cloud"],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "settings?tab=connected-accounts" in result.stderr
    # Test that a non-'origin' remote name is handled correctly
    httpserver.expect_ordered_request(
        "/projects", method="POST"
    ).respond_with_json(project_resp)
    # Configuring the DVC remote looks up the project on the hub, since
    # there's no remote named 'origin' from which to detect the Git repo URL
    httpserver.expect_ordered_request(
        "/projects/test-user/my-project", method="GET"
    ).respond_with_json(project_resp)
    subprocess.check_call(["git", "remote", "rename", "origin", "upstream"])
    subprocess.check_call(
        [
            "calkit",
            "new",
            "project",
            ".",
            "--title",
            "My Project",
            "--cloud",
            "--overwrite",
        ]
    )
    repo = git.Repo()
    assert (
        repo.remotes.upstream.url == "https://github.com/test-user/my-project"
    )


def test_new_python_script_stage(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    with open("script.py", "w") as f:
        f.write("print('Hello, world!')")
    subprocess.check_call(
        [
            "calkit",
            "new",
            "uv-venv",
            "--name",
            "py",
            "--python",
            "3.13",
            "requests",
            "--no-check",
        ]
    )
    subprocess.check_call(
        [
            "calkit",
            "new",
            "python-script-stage",
            "--name",
            "run-script",
            "--script-path",
            "script.py",
            "--environment",
            "py",
            "--output",
            "output.txt",
        ]
    )
    subprocess.check_call(["calkit", "check", "pipeline", "--compile"])
    pipeline = calkit.dvc.read_pipeline()
    assert pipeline["stages"]["run-script"]["cmd"] == (
        "calkit xenv -n py --no-check -- python script.py"
    )
    env_lock_fpath = get_env_lock_fpath(
        calkit.load_calkit_info()["environments"]["py"], "py", for_dvc=True
    )
    assert set(pipeline["stages"]["run-script"]["deps"]) == set(
        ["script.py", env_lock_fpath]
    )
    assert pipeline["stages"]["run-script"]["outs"] == ["output.txt"]
    subprocess.check_call(
        [
            "calkit",
            "new",
            "python-script-stage",
            "--name",
            "run-script-2",
            "--script-path",
            "script2.py",
            "--arg",
            "{name}",
            "--environment",
            "py",
            "--output",
            "output-{name}.txt",
            "--iter",
            "name",
            "bob,joe,sally",
        ]
    )
    subprocess.check_call(["calkit", "check", "pipeline", "--compile"])
    pipeline = calkit.dvc.read_pipeline()
    assert pipeline["stages"]["run-script-2"]["cmd"] == (
        "calkit xenv -n py --no-check -- python script2.py ${item.name}"
    )
    assert pipeline["stages"]["run-script-2"]["outs"] == [
        "output-${item.name}.txt"
    ]
    assert pipeline["stages"]["run-script-2"]["matrix"]["name"] == [
        "bob",
        "joe",
        "sally",
    ]


def test_new_document_stages(tmp_dir):
    def new(*args: str):
        return runner.invoke(app, ["new", *args, "--no-commit"])

    repo = git.Repo.init()
    repo.git.config(["user.email", "test@example.com"])
    repo.git.config(["user.name", "Calkit Test"])
    with open("calkit.yaml", "w") as f:
        f.write(
            "environments:\n  py:\n    kind: uv\n    path: pyproject.toml\n"
        )
    os.makedirs("site", exist_ok=True)
    with open("site/myst.yml", "w") as f:
        f.write("version: 1\n")
    # This machine's environment needs no definition
    res = new(
        "typst-stage",
        "-n",
        "paper",
        "-e",
        "_system",
        "--target",
        "paper/paper.typ",
        "--pdf",
        "build/paper.pdf",
        "--typst-arg",
        "--input",
        "--typst-arg",
        "draft=true",
    )
    assert res.exit_code == 0, res.output
    res = new(
        "quarto-stage",
        "-n",
        "report",
        "-e",
        "py",
        "--target",
        "report.qmd",
        "--to",
        "pdf",
    )
    assert res.exit_code == 0, res.output
    res = new(
        "myst-stage",
        "-n",
        "site",
        "-e",
        "_system",
        "--target",
        "site",
        "--myst-arg",
        "--html",
    )
    assert res.exit_code == 0, res.output
    stages = calkit.load_calkit_info()["pipeline"]["stages"]
    assert stages == {
        "paper": {
            "kind": "typst",
            "environment": "_system",
            "target_path": "paper/paper.typ",
            "output_path": "build/paper.pdf",
            "args": ["--input", "draft=true"],
        },
        "report": {
            "kind": "quarto",
            "environment": "py",
            "target_path": "report.qmd",
            "to": "pdf",
        },
        "site": {
            "kind": "myst",
            "environment": "_system",
            "target_path": "site",
            "args": ["--html"],
        },
    }
    # Refused without a myst.yml, or an environment that isn't defined
    res = new("myst-stage", "-n", "x", "-e", "_system", "--target", "notes")
    assert res.exit_code != 0 and "no myst.yml" in res.output
    res = new("typst-stage", "-n", "x", "-e", "nope", "--target", "x.typ")
    assert res.exit_code != 0 and "nope does not exist" in res.output
    # A Markdown file's PDF builds in a TeX Live environment with pandoc:
    # a new one when the project has none, else the project's, given pandoc
    from calkit.environments.texlive import (
        DEFAULT_PANDOC_VERSION,
        DEFAULT_RELEASE,
    )

    res = new("markdown-stage", "-n", "notes", "--target", "notes.md")
    assert res.exit_code == 0, res.output
    res = new(
        "markdown-stage",
        "-n",
        "readme",
        "--target",
        "README.md",
        "--pdf",
        "--pdf-path",
        "build/README.pdf",
    )
    assert res.exit_code == 0, res.output
    ck_info = calkit.load_calkit_info()
    assert ck_info["environments"]["tex"] == {
        "kind": "texlive",
        "release": DEFAULT_RELEASE,
        "description": "TeX Live, installed by Calkit.",
        "pandoc": DEFAULT_PANDOC_VERSION,
    }
    assert ck_info["pipeline"]["stages"]["notes"] == {
        "kind": "markdown",
        "target_path": "notes.md",
    }
    assert ck_info["pipeline"]["stages"]["readme"] == {
        "kind": "markdown",
        "target_path": "README.md",
        "pdf": {"environment": "tex", "output_path": "build/README.pdf"},
    }
    del ck_info["environments"]["tex"]["pandoc"]
    calkit.save_calkit_info(ck_info)
    res = new("markdown-stage", "-n", "n2", "--target", "n2.md", "--pdf")
    assert res.exit_code == 0, res.output
    ck_info = calkit.load_calkit_info()
    assert ck_info["environments"]["tex"]["pandoc"] == DEFAULT_PANDOC_VERSION
    assert ck_info["pipeline"]["stages"]["n2"]["pdf"] == {"environment": "tex"}
    # Saying which stages rerun for it
    assert "its stages will rerun once: readme" in res.output
    # Refused, leaving calkit.yaml as it was
    with open("calkit.yaml") as f:
        before = f.read()
    for args, message in [
        (["-n", "readme", "--target", "x.md", "--pdf"], "already exists"),
        (["-n", "x", "--target", "x.md", "--pdf-env", "tex"], "need --pdf"),
        (["-n", "x", "--target", "x.md", "--pdf", "--pdf-env", "no"], "no "),
    ]:
        res = new("markdown-stage", *args)
        assert res.exit_code != 0 and message in res.output, res.output
    with open("calkit.yaml") as f:
        assert f.read() == before


def test_new_latex_stage(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    with open("paper.tex", "w") as f:
        f.write("Hello, world!")
    subprocess.check_call(
        [
            "calkit",
            "new",
            "docker-env",
            "--name",
            "tex",
            "--image",
            "texlive/texlive:latest-full",
            "--no-check",
        ]
    )
    subprocess.check_call(
        [
            "calkit",
            "new",
            "latex-stage",
            "--name",
            "build-paper",
            "--target",
            "paper.tex",
            "--environment",
            "tex",
            "--output",
            "paper.pdf",
        ]
    )
    subprocess.check_call(["calkit", "check", "pipeline", "--compile"])
    pipeline = calkit.dvc.read_pipeline()
    assert pipeline["stages"]["build-paper"]["cmd"] == (
        "calkit latex build -e tex --no-check paper.tex"
    )
    ck_info = calkit.load_calkit_info()
    env = ck_info["environments"]["tex"]
    env_lock_fpath = get_env_lock_fpath(env, "tex", for_dvc=True)
    assert set(pipeline["stages"]["build-paper"]["deps"]) == set(
        ["paper.tex", env_lock_fpath]
    )
    assert pipeline["stages"]["build-paper"]["outs"] == ["paper.pdf"]
    # A document's class, bibliography, and figures become deps automatically,
    # since LaTeX resolves those itself and the pipeline can't see them
    os.makedirs("figures", exist_ok=True)
    with open("figures/fig.png", "wb") as f:
        f.write(b"not really a PNG")
    # A DVC-tracked figure is only a pointer file until it's pulled, but it's
    # still an input
    with open("figures/dvc-fig.png.dvc", "w") as f:
        f.write("outs:\n  - path: dvc-fig.png\n")
    with open("refs.bib", "w") as f:
        f.write("@article{a, title={A}}\n")
    with open("myclass.cls", "w") as f:
        f.write("\\usepackage{mystyle}\n")
    with open("mystyle.sty", "w") as f:
        f.write("% nothing\n")
    # What Calkit writes beside a document for calkit.sty isn't an input
    os.makedirs("_calkit", exist_ok=True)
    with open("calkit.sty", "w") as f:
        f.write("% nothing\n")
    with open("_calkit/values.tex", "w") as f:
        f.write("% nothing\n")
    with open("paper2.tex", "w") as f:
        f.write(
            "\\documentclass{myclass}\n"
            "\\usepackage{graphicx}\n"
            "\\usepackage{calkit}\n"
            "\\input{_calkit/values}\n"
            "% \\includegraphics{figures/commented}\n"
            "\\bibliography{refs}\n"
            "\\includegraphics[width=0.5\\textwidth]{figures/fig}\n"
            "\\includegraphics{figures/dvc-fig.png}\n"
        )
    subprocess.check_call(
        [
            "calkit",
            "new",
            "latex-stage",
            "--name",
            "build-paper-2",
            "--target",
            "paper2.tex",
            "--environment",
            "tex",
            "--output",
            "paper2.pdf",
        ]
    )
    ck_info = calkit.load_calkit_info()
    # graphicx lives in TeX Live, not the project, so it isn't an input
    assert ck_info["pipeline"]["stages"]["build-paper-2"]["inputs"] == [
        "figures/dvc-fig.png",
        "figures/fig.png",
        "myclass.cls",
        "mystyle.sty",
        "refs.bib",
    ]
    # Detection can be turned off, and explicit inputs are always kept
    subprocess.check_call(
        [
            "calkit",
            "new",
            "latex-stage",
            "--name",
            "build-paper-3",
            "--target",
            "paper2.tex",
            "--environment",
            "tex",
            "--output",
            "paper3.pdf",
            "--input",
            "refs.bib",
            "--no-detect-inputs",
        ]
    )
    ck_info = calkit.load_calkit_info()
    assert ck_info["pipeline"]["stages"]["build-paper-3"]["inputs"] == [
        "refs.bib"
    ]
    # output_dir / aux_dir / extra latexmk args flow through to the command
    subprocess.check_call(
        [
            "calkit",
            "new",
            "latex-stage",
            "--name",
            "build-paper-out",
            "--target",
            "paper.tex",
            "--environment",
            "tex",
            "--output-dir",
            "build",
            "--aux-dir",
            "aux",
            "--latexmk-arg",
            "-shell-escape",
        ]
    )
    ck_info = calkit.load_calkit_info()
    stage = ck_info["pipeline"]["stages"]["build-paper-out"]
    assert stage["output_dir"] == "build"
    assert stage["aux_dir"] == "aux"
    assert stage["latexmk_args"] == ["-shell-escape"]
    subprocess.check_call(["calkit", "check", "pipeline", "--compile"])
    pipeline = calkit.dvc.read_pipeline()
    cmd = pipeline["stages"]["build-paper-out"]["cmd"]
    assert "--output-dir build" in cmd
    assert "--aux-dir aux" in cmd
    assert "--latexmk-arg -shell-escape" in cmd


def test_new_matlab_script_stage(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    os.makedirs("scripts")
    with open("scripts/script.m", "w") as f:
        f.write("disp('Hello, world!')")
    subprocess.check_call(
        [
            "calkit",
            "new",
            "docker-env",
            "--name",
            "matlab1",
            "--image",
            "mathworks/matlab:latest",
            "--no-check",
        ]
    )
    subprocess.check_call(
        [
            "calkit",
            "new",
            "matlab-script-stage",
            "--name",
            "run-script1",
            "-e",
            "matlab1",
            "--script-path",
            "scripts/script.m",
            "--output",
            "results/output.txt",
            "--output",
            "results/output2.txt",
        ]
    )
    subprocess.check_call(["calkit", "check", "pipeline", "--compile"])
    pipeline = calkit.dvc.read_pipeline()
    # The image's MATLAB, found by name
    assert pipeline["stages"]["run-script1"]["cmd"] == (
        "calkit xenv -n matlab1 --no-check -- matlab -noFigureWindows -batch "
        "\"run('scripts/script.m');\""
    )
    env_lock_fpath = get_env_lock_fpath(
        calkit.load_calkit_info()["environments"]["matlab1"],
        "matlab1",
        for_dvc=True,
    )
    assert set(pipeline["stages"]["run-script1"]["deps"]) == set(
        ["scripts/script.m", env_lock_fpath]
    )
    assert pipeline["stages"]["run-script1"]["outs"] == [
        "results/output.txt",
        "results/output2.txt",
    ]


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="TODO: Julia env init fails on Windows GHA runners (Pkg stdlib missing)",
)
@pytest.mark.needs("juliaup")
def test_new_julia_env(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    # Note we use Example, the registry's trivial test package, since nothing
    # here depends on which package is installed, and heavier ones cost tens
    # of seconds each to download and precompile
    subprocess.check_call(
        ["calkit", "new", "julia-env", "--name", "j1", "Example"]
    )
    assert os.path.isfile("Project.toml")
    assert os.path.isfile("Manifest.toml")
    subprocess.check_call(
        [
            "calkit",
            "new",
            "julia-env",
            "--name",
            "j2",
            "--julia",
            "1.10",
            "Example",
            "--path",
            "envs/my-env/Project.toml",
        ]
    )
    assert os.path.isfile("envs/my-env/Project.toml")
    assert os.path.isfile("envs/my-env/Manifest.toml")
    # Test we can create an empty env with just a Project.toml
    subprocess.check_call(
        [
            "calkit",
            "new",
            "julia-env",
            "--name",
            "j3",
            "--julia",
            "1.10",
            "--path",
            "envs/empty/Project.toml",
        ]
    )
    assert os.path.isfile("envs/empty/Project.toml")
    assert not os.path.isfile("envs/empty/Manifest.toml")


def test_new_nix_env_stages_flake(tmp_dir):
    # ``nix flake lock`` refuses to see untracked files inside a Git
    # repo. ``calkit new nix-env`` must stage the freshly written
    # flake.nix before invoking the lock step, even when ``--no-check``
    # skips the lock itself -- we verify staging happens by checking
    # that the auto-commit captured flake.nix.
    subprocess.check_call(["calkit", "init"])
    subprocess.check_call(
        ["calkit", "new", "nix-env", "--name", "main", "python3", "--no-check"]
    )
    assert os.path.isfile("flake.nix")
    repo = git.Repo(".")
    head_files = [item.path for item in repo.head.commit.tree.traverse()]  # type: ignore
    assert "flake.nix" in head_files
    assert "calkit.yaml" in head_files


def test_new_release(tmp_dir, monkeypatch, httpserver):
    # Set up a mock Zenodo API so the test doesn't depend on the real sandbox
    record_id = "test-record-abc123"
    # A new version of a record gets its own ID, which the client must switch
    # to; only the draft endpoints below are shared between the two
    version_record_id = "test-record-def456"
    any_record_id = f"(?:{record_id}|{version_record_id})"
    doi = "10.5072/zenodo.test123"
    version_doi = "10.5072/zenodo.test456"
    # Point the Zenodo base URL at the local mock server and provide a dummy
    # token so no real credentials are needed.  Both env vars are inherited
    # by every subprocess started by this test.
    monkeypatch.setenv(
        "CALKIT_INVENIO_BASE_URL_ZENODO",
        httpserver.url_for("").rstrip("/"),
    )
    monkeypatch.setenv("ZENODO_TOKEN", "test-token")
    # POST /records – create a new draft record
    httpserver.expect_request(
        re.compile(r"^/records$"), method="POST"
    ).respond_with_json({"id": record_id, "pids": {}})
    # POST /records/{id}/draft/files – initiate a file upload slot
    httpserver.expect_request(
        re.compile(rf"^/records/{any_record_id}/draft/files$"), method="POST"
    ).respond_with_json({"entries": []})
    # PUT /records/{id}/draft/files/{filename}/content – stream file bytes
    httpserver.expect_request(
        re.compile(rf"^/records/{any_record_id}/draft/files/.+/content$"),
        method="PUT",
    ).respond_with_data("", status=200)
    # POST /records/{id}/draft/files/{filename}/commit – finalise upload
    httpserver.expect_request(
        re.compile(rf"^/records/{any_record_id}/draft/files/.+/commit$"),
        method="POST",
    ).respond_with_json({"key": "file", "status": "completed"})
    # POST /records/{id}/draft/pids/doi – reserve a DOI for a draft
    for rid, reserved in [(record_id, doi), (version_record_id, version_doi)]:
        httpserver.expect_request(
            re.compile(rf"^/records/{rid}/draft/pids/doi$"), method="POST"
        ).respond_with_json({"pids": {"doi": {"identifier": reserved}}})
    # GET /records/{id}/draft/files – list files already in the draft
    # (used by --reupload to decide which files to delete first)
    httpserver.expect_request(
        re.compile(rf"^/records/{any_record_id}/draft/files$"), method="GET"
    ).respond_with_json({"entries": []})
    # POST /records/{id}/draft/actions/publish – publish the draft
    httpserver.expect_request(
        re.compile(rf"^/records/{record_id}/draft/actions/publish$"),
        method="POST",
    ).respond_with_json(
        {"id": record_id, "pids": {"doi": {"identifier": doi}}}
    )
    # POST /records/{id}/versions – create a new version of a record, and
    # PUT /records/{new_id}/draft – set that new version's metadata; the draft
    # is only mocked under the new ID, so a client that failed to switch to it
    # would get no response here
    httpserver.expect_request(
        re.compile(rf"^/records/{record_id}/versions$"), method="POST"
    ).respond_with_json({"id": version_record_id, "pids": {}})
    httpserver.expect_request(
        re.compile(rf"^/records/{version_record_id}/draft$"), method="PUT"
    ).respond_with_json({"id": version_record_id, "pids": {}})
    # GET /records/{id} – fetch the published record for post-test assertions
    httpserver.expect_request(
        re.compile(rf"^/records/{record_id}$"), method="GET"
    ).respond_with_json(
        {
            "metadata": {
                "license": {"id": "cc-by-4.0"},
                "related_identifiers": [
                    {"identifier": ("https://github.com/calkit/test-project")}
                ],
            }
        }
    )
    # GET /records/{new_id} – a draft isn't served as a published record, and
    # DELETE /records/{new_id}/draft – delete it
    httpserver.expect_request(
        re.compile(rf"^/records/{version_record_id}$"), method="GET"
    ).respond_with_json({"message": "Not registered"}, status=404)
    httpserver.expect_request(
        re.compile(rf"^/records/{version_record_id}/draft$"), method="DELETE"
    ).respond_with_data("", status=204)
    subprocess.check_call(
        [
            "calkit",
            "new",
            "project",
            ".",
            "--title",
            "Test project",
            "--name",
            "test-project",
        ]
    )
    subprocess.check_call(
        [
            "git",
            "remote",
            "add",
            "origin",
            "https://github.com/calkit/test-project.git",
        ]
    )
    # TODO: Add project description?
    # Add authors to CITATION.cff (the single source of truth for authors)
    authors = [
        {
            "first_name": "Alice",
            "last_name": "Smith",
            "affiliation": "SomeU",
            "orcid": "0000-0001-2345-6789",
        },
        {
            "first_name": "Bob",
            "last_name": "Jones",
            "affiliation": None,
            "orcid": None,
        },
    ]
    calkit.releases.set_cff_authors(authors)
    # Add a default license
    subprocess.check_call(
        [
            "calkit",
            "update",
            "license",
            "--copyright-holder",
            "Some Person",
        ]
    )
    subprocess.check_call(
        [
            "calkit",
            "new",
            "release",
            "--name",
            "v0.1.0",
            "--description",
            "First release.",
            "--draft",
            "--no-github",
            "--verbose",
        ]
    )
    ck_info = calkit.load_calkit_info()
    assert "v0.1.0" in ck_info["releases"]
    release = ck_info["releases"]["v0.1.0"]
    assert release["doi"] is not None
    # Issue #874: the creating Calkit version is recorded on the release
    assert release["calkit_version"] == calkit.__version__
    # Regression test for issue #931: the README must not be emptied, the
    # committed README must match the working tree (otherwise it shows up as a
    # spurious unstaged change), and the DOI badge must link to doi.org rather
    # than the DataCite staging host (which 502s)
    repo = git.Repo()
    readme_working = (tmp_dir / "README.md").read_text()
    assert readme_working.strip()
    readme_committed = repo.git.show("HEAD:README.md")
    assert readme_committed.strip() == readme_working.strip()
    badge_link = f"](https://doi.org/{release['doi']})"
    assert badge_link in readme_working
    assert "datacite.org" not in readme_working
    # The release BibTeX entry should be added to references.bib
    references = (tmp_dir / "references.bib").read_text()
    assert release["doi"] in references
    # TODO: Test that the GitHub link is in the related works
    # Test that we can update this release
    # Side note: This is revealing some design weirdness where we're grouping
    # functionality under verbs and not the type of resource they act on
    # This leads to a more English-like CLI, but we may want to organize the
    # logic by resource type
    subprocess.check_call(
        ["calkit", "update", "release", "--name", "v0.1.0", "--reupload"]
    )
    # TODO: Check that the files were actually updated, not just that there
    # were not errors
    # TODO: Check that the git rev of the release was updated
    # Test publishing the release
    subprocess.check_call(
        [
            "calkit",
            "update",
            "release",
            "--latest",
            "--publish",
            "--no-github",
            "--no-push-tags",
        ]
    )
    # Check Git tags for the release name
    git_tags = git.Repo().tags
    assert "v0.1.0" in [tag.name for tag in git_tags]
    # Check the license is correct
    record_id = release["record_id"]
    record = calkit.invenio.get(f"/records/{record_id}")
    metadata = record["metadata"]
    print(metadata)
    assert metadata["license"] == {"id": "cc-by-4.0"}
    related = metadata["related_identifiers"]
    assert related[0]["identifier"] == "https://github.com/calkit/test-project"
    # Issue #1582: SPDX IDs are case-insensitive, but the InvenioRDM license
    # vocabulary rejects anything but the lowercase form, so release again
    # with the licenses spelled in uppercase to check they are normalized
    subprocess.check_call(
        [
            "calkit",
            "new",
            "release",
            "--name",
            "v0.2.0",
            "--license",
            "MIT",
            "--license",
            "CC-BY-4.0",
            "--draft",
            "--no-github",
        ]
    )
    # Every set of metadata sent to the service should have carried both
    # licenses as separate lowercase rights entries, rather than collapsing
    # them into one: the first release detected them from the LICENSE file,
    # the second took them from the uppercase --license options
    rights_sent = [
        body["metadata"]["rights"]
        for request, _ in httpserver.log
        if (body := request.get_json(silent=True)) and "metadata" in body
    ]
    expected_rights = [{"id": "mit"}, {"id": "cc-by-4.0"}]
    assert len(rights_sent) >= 2
    assert rights_sent == [expected_rights] * len(rights_sent)
    # The draft can be deleted, which leaves the project citing the release
    # before it; the published one can't
    assert version_doi in (tmp_dir / "README.md").read_text()
    subprocess.check_call(["calkit", "rm", "release", "v0.2.0"])
    assert list(calkit.load_calkit_info()["releases"]) == ["v0.1.0"]
    references = (tmp_dir / "references.bib").read_text()
    assert doi in references
    assert version_doi not in references
    readme = (tmp_dir / "README.md").read_text()
    assert badge_link in readme
    assert version_doi not in readme
    with open("CITATION.cff") as f:
        cff = calkit.ryaml.load(f)
    assert cff["version"] == "v0.1.0"
    assert [i["value"] for i in cff["identifiers"]] == [doi]
    assert not os.path.exists(".calkit/releases/v0.2.0")
    assert not repo.git.status(["--porcelain"])
    result = subprocess.run(["calkit", "rm", "release", "v0.1.0"])
    assert result.returncode != 0
    assert list(calkit.load_calkit_info()["releases"]) == ["v0.1.0"]
    # A file of no kind Calkit can tell is archived with none, titled for
    # the project and its path
    with open("notes.txt", "w") as f:
        f.write("hello\n")
    subprocess.check_call(["git", "add", "notes.txt"])
    subprocess.check_call(["git", "commit", "-m", "Add notes"])
    httpserver.clear_log()
    subprocess.check_call(
        [
            "calkit",
            "new",
            "release",
            "notes.txt",
            "--name",
            "notes-v1",
            "--draft",
            "--no-github",
        ]
    )
    assert calkit.load_calkit_info()["releases"]["notes-v1"]["kind"] is None
    metadata_sent = [
        body["metadata"]
        for request, _ in httpserver.log
        if (body := request.get_json(silent=True)) and "metadata" in body
    ]
    assert metadata_sent[0]["resource_type"] == {"id": "other"}
    assert metadata_sent[0]["title"].endswith(": notes.txt")
    # Given a kind, it's declared as one in calkit.yaml and archived as one,
    # and a title given for the record is used and kept
    httpserver.clear_log()
    subprocess.check_call(
        [
            "calkit",
            "new",
            "release",
            "notes.txt",
            "--kind",
            "dataset",
            "--name",
            "notes-v2",
            "--title",
            "Field notes",
            "--draft",
            "--no-github",
        ]
    )
    ck_info = calkit.load_calkit_info()
    assert ck_info["releases"]["notes-v2"]["kind"] == "dataset"
    assert ck_info["releases"]["notes-v2"]["title"] == "Field notes"
    assert {"path": "notes.txt"} in ck_info["datasets"]
    metadata_sent = [
        body["metadata"]
        for request, _ in httpserver.log
        if (body := request.get_json(silent=True)) and "metadata" in body
    ]
    assert metadata_sent[0]["resource_type"] == {"id": "dataset"}
    assert metadata_sent[0]["title"] == "Field notes"
    # In a project that declares no references, the entry goes to the one
    # file its documents read, e.g., beside a paper linked from Overleaf,
    # which is declared, so the paper can cite the release
    ck_info.pop("references")
    ck_info["overleaf_sync"] = {
        "paper": {"url": "https://www.overleaf.com/project/abc123"}
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    os.makedirs("paper")
    with open("paper/main.tex", "w") as f:
        f.write(
            "\\documentclass{article}\n\\begin{document}\nHi\n"
            "\\bibliography{references}\n\\end{document}\n"
        )
    paper_entry = "@article{liu2025, title={Orbits}}\n"
    with open("paper/references.bib", "w") as f:
        f.write(paper_entry)
    root_references = (tmp_dir / "references.bib").read_text()
    subprocess.check_call(["git", "add", "calkit.yaml", "paper"])
    subprocess.check_call(["git", "commit", "-m", "Link paper"])
    release_cmd = ["calkit", "new", "release", "notes.txt", "--name"]
    release_opts = ["--kind", "dataset", "--draft", "--no-github"]
    out = subprocess.check_output(
        release_cmd + ["notes-v3", "--dry-run"] + release_opts, text=True
    )
    assert "Would write updated references to paper/references.bib" in out
    assert (tmp_dir / "paper" / "references.bib").read_text() == paper_entry
    assert "references" not in calkit.load_calkit_info()
    subprocess.check_call(release_cmd + ["notes-v3"] + release_opts)
    ck_info = calkit.load_calkit_info()
    assert ck_info["references"] == [{"path": "paper/references.bib"}]
    paper_references = (tmp_dir / "paper" / "references.bib").read_text()
    assert paper_references.startswith(paper_entry)
    assert ck_info["releases"]["notes-v3"]["doi"] in paper_references
    assert (tmp_dir / "references.bib").read_text() == root_references
    assert not repo.git.status(["--porcelain"])
    # Documents reading different files don't say where it goes, so it
    # goes where it always has
    ck_info.pop("references")
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    with open("paper/talk.tex", "w") as f:
        f.write(
            "\\documentclass{article}\n\\begin{document}\nHi\n"
            "\\bibliography{talk}\n\\end{document}\n"
        )
    with open("paper/talk.bib", "w") as f:
        f.write(paper_entry)
    subprocess.check_call(["git", "add", "calkit.yaml", "paper"])
    subprocess.check_call(["git", "commit", "-m", "Add talk"])
    out = subprocess.check_output(
        release_cmd + ["notes-v4", "--dry-run"] + release_opts, text=True
    )
    assert "Would write updated references to references.bib" in out


def test_new_internal_release(tmp_dir):
    subprocess.check_call(
        [
            "calkit",
            "new",
            "project",
            ".",
            "--title",
            "Test project",
            "--name",
            "test-project",
        ]
    )
    # Create a presentation (single file), a dataset (folder), and register
    # them in calkit.yaml so their release kinds can be detected
    os.makedirs("slides", exist_ok=True)
    with open("slides/slides.pdf", "wb") as f:
        f.write(b"%PDF-1.4 fake slides\n")
    os.makedirs("data/raw", exist_ok=True)
    with open("data/raw/values.csv", "w") as f:
        f.write("a,b\n1,2\n")
    ck_info = calkit.load_calkit_info()
    ck_info["presentations"] = [
        {"path": "slides/slides.pdf", "title": "Slides"}
    ]
    ck_info["datasets"] = [{"path": "data/raw", "title": "Raw data"}]
    calkit.save_calkit_info(ck_info)
    subprocess.check_call(["git", "add", "-A"])
    subprocess.check_call(["git", "commit", "-m", "Add artifacts"])
    # Internal release of a single file: stored as-is with a self-describing
    # name, with the kind inferred from calkit.yaml
    subprocess.check_call(
        [
            "calkit",
            "new",
            "release",
            "slides/slides.pdf",
            "--internal",
            "--to",
            "none",
            "--name",
            "slides-v0",
            "--desc",
            "First version sent for review.",
            "--no-push",
        ]
    )
    ck_info = calkit.load_calkit_info()
    assert "slides-v0" in ck_info["releases"]
    release = ck_info["releases"]["slides-v0"]
    assert release["internal"] is True
    assert release["kind"] == "presentation"
    assert release["doi"] is None
    assert release["calkit_version"] == calkit.__version__
    assert release["description"] == "First version sent for review."
    assert (
        release["stored_path"]
        == ".calkit/releases/slides-v0/test-project-slides-v0.pdf"
    )
    assert os.path.isfile(release["stored_path"])
    assert "slides-v0" in [t.name for t in git.Repo().tags]
    # Internal release of a folder: zipped with a self-describing name
    subprocess.check_call(
        [
            "calkit",
            "new",
            "release",
            "data/raw",
            "--internal",
            "--name",
            "raw-data-v1",
            "--no-push",
        ]
    )
    release = calkit.load_calkit_info()["releases"]["raw-data-v1"]
    assert release["kind"] == "dataset"
    assert (
        release["stored_path"]
        == ".calkit/releases/raw-data-v1/test-project-raw-data-v1.zip"
    )
    assert os.path.isfile(release["stored_path"])
    # Internal release of the whole project: zipped archive
    subprocess.check_call(
        [
            "calkit",
            "new",
            "release",
            ".",
            "--internal",
            "--name",
            "v2",
            "--no-push",
        ]
    )
    release = calkit.load_calkit_info()["releases"]["v2"]
    assert release["kind"] == "project"
    assert release["stored_path"] == ".calkit/releases/v2/test-project-v2.zip"
    assert os.path.isfile(release["stored_path"])
    # An undeclared file whose path matches a known pattern has its kind
    # auto-detected (a PNG under figures/ is a figure)
    os.makedirs("figures", exist_ok=True)
    with open("figures/plot.png", "wb") as f:
        f.write(b"\x89PNG\r\n fake\n")
    subprocess.check_call(["git", "add", "figures/plot.png"])
    subprocess.check_call(["git", "commit", "-m", "Add figure"])
    subprocess.check_call(
        [
            "calkit",
            "new",
            "release",
            "figures/plot.png",
            "--internal",
            "--name",
            "v3",
            "--no-push",
        ]
    )
    release = calkit.load_calkit_info()["releases"]["v3"]
    assert release["kind"] == "figure"
    assert release["stored_path"] == ".calkit/releases/v3/test-project-v3.png"
    # A path of no kind Calkit can tell is released with none
    with open("notes.txt", "w") as f:
        f.write("hello\n")
    subprocess.check_call(["git", "add", "notes.txt"])
    subprocess.check_call(["git", "commit", "-m", "Add notes"])
    subprocess.check_call(
        [
            "calkit",
            "new",
            "release",
            "notes.txt",
            "--internal",
            "--name",
            "v4",
            "--no-push",
        ]
    )
    release = calkit.load_calkit_info()["releases"]["v4"]
    assert release["kind"] is None
    assert release["stored_path"] == ".calkit/releases/v4/test-project-v4.txt"
    # ...unless --kind gives one
    subprocess.check_call(
        [
            "calkit",
            "new",
            "release",
            "notes.txt",
            "--internal",
            "--kind",
            "dataset",
            "--name",
            "v5",
            "--no-push",
        ]
    )
    ck_info = calkit.load_calkit_info()
    release = ck_info["releases"]["v5"]
    assert release["kind"] == "dataset"
    # Given a kind the project didn't declare it as, the path is declared
    assert {"path": "notes.txt"} in ck_info["datasets"]
    assert release["stored_path"] == ".calkit/releases/v5/test-project-v5.txt"
    # Listing releases must not warn about publication status for internal
    # releases, which have no publisher or record ID
    result = subprocess.run(
        ["calkit", "list", "releases"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "v0" in result.stdout
    assert "Cannot tell if release" not in result.stderr


def test_new_github_release(kit_project, monkeypatch, httpserver, tmp_path):
    import shutil
    import stat

    import calkit.dvc.zip
    import calkit.kits

    def get_requests(method: str) -> list:
        return [req for req, _ in httpserver.log if req.method == method]

    def get_remote_refs() -> str:
        return subprocess.check_output(
            ["git", "ls-remote", remote_dir], text=True
        )

    def release(*args: str):
        return runner.invoke(app, ["new", "release", "--to", "github", *args])

    def check_archive(zip_path: str, **kwargs) -> None:
        with zipfile.ZipFile(zip_path) as zipf:
            checked.append(zipf.namelist())

    def remove_dir(dir_path: str) -> None:
        # DVC's cache is read-only, which Windows won't delete
        for root, _, file_names in os.walk(dir_path):
            for file_name in file_names:
                os.chmod(os.path.join(root, file_name), stat.S_IWRITE)
        shutil.rmtree(dir_path)

    # A local repo stands in for the one on GitHub
    remote_dir = str(tmp_path / "remote.git")
    github_url = "https://github.com/test-owner/test-project"
    for cmd in [
        ["git", "init", "-q", "--bare", remote_dir],
        ["git", "remote", "set-url", "origin", github_url],
        ["git", "config", f"url.{remote_dir}.insteadOf", github_url],
    ]:
        subprocess.check_call(cmd)
    monkeypatch.setenv(
        "CALKIT_GITHUB_API_URL", httpserver.url_for("").rstrip("/")
    )
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    checked: list[list[str]] = []
    monkeypatch.setattr(
        calkit.releases, "check_project_release_archive", check_archive
    )
    releases_path = "/repos/test-owner/test-project/releases"
    httpserver.expect_request(releases_path, method="POST").respond_with_json(
        {
            "id": 7,
            "upload_url": httpserver.url_for("/upload") + "{?name,label}",
        }
    )
    httpserver.expect_request(
        f"{releases_path}/7", method="PATCH"
    ).respond_with_json({"html_url": f"{github_url}/releases/tag/some-tag"})
    httpserver.expect_request(
        f"{releases_path}/7", method="DELETE"
    ).respond_with_data("", status=204)
    upload = httpserver.expect_request("/upload", method="POST")
    upload.respond_with_json({"state": "uploaded"}, status=201)
    # Only a GitHub release takes several paths or is marked latest; it
    # can't skip the push, and a kit or pipeline goes with one path
    two_figures = ["figures/fig.pdf", "figures/fig.svg"]
    for args, message in (
        (
            ["--to", "zenodo", "-n", "v0", "scripts/make.py", "figures"],
            "takes more than one path",
        ),
        (["-n", "v0", "--no-push", "scripts/make.py"], "drop --no-push"),
        (
            ["--internal", "-n", "v0", "--github-latest", "scripts/make.py"],
            "only applies with --to github",
        ),
        (["-n", "v0", "--kit", *two_figures], "take one path"),
        (["-n", "v0", "--pipeline", *two_figures], "take one path"),
    ):
        res = release(*args)
        assert res.exit_code != 0
        assert message in " ".join((res.stdout + res.stderr).split())
    assert not httpserver.log
    # A dry run doesn't tag, push, upload, or record anything
    res = release(
        "-n", "v0", "--dry-run", "--kind", "dataset", "scripts/make.py"
    )
    assert res.exit_code == 0, res.stdout
    assert not httpserver.log
    assert not git.Repo().tags
    assert not git.Repo().is_dirty()
    assert "releases" not in calkit.load_calkit_info()
    # A file is uploaded as it is and a folder zipped, to a draft that's
    # published once both are there, without becoming the repo's latest
    res = release(
        "-n", "review/1", "--desc", "For review.", "scripts/make.py", "figures"
    )
    assert res.exit_code == 0, res.stdout
    created = get_requests("POST")[0]
    assert created.json == {
        "tag_name": "review/1",
        "name": "review/1",
        "body": "For review.",
        "draft": True,
    }
    uploads = get_requests("POST")[1:]
    assert [req.args["name"] for req in uploads] == ["make.py", "figures.zip"]
    with open("scripts/make.py", "rb") as f:
        assert uploads[0].data == f.read()
    assert uploads[0].headers["Authorization"] == "Bearer test-token"
    with zipfile.ZipFile(io.BytesIO(uploads[1].data)) as zipf:
        assert "figures/fig.pdf" in zipf.namelist()
    assert get_requests("PATCH")[0].json == {
        "draft": False,
        "make_latest": "false",
    }
    assert not get_requests("DELETE")
    ck_info = calkit.load_calkit_info()
    recorded = ck_info["releases"]["review/1"]
    # Several paths are of no one kind, and are recorded as a list
    assert recorded["kind"] is None
    assert recorded["path"] == ["scripts/make.py", "figures"]
    assert recorded["publisher"] == "github"
    assert recorded["url"] == f"{github_url}/releases/tag/some-tag"
    assert recorded["doi"] is None
    # Nothing to cite, so no reference or citation file
    assert "references" not in ck_info
    assert not os.path.exists("CITATION.cff")
    # The tag and the commit recording the release are both pushed
    repo = git.Repo()
    assert "refs/tags/review/1" in get_remote_refs()
    assert repo.head.commit.hexsha in get_remote_refs()
    assert not repo.is_dirty()
    # A file of no kind Calkit knows is released with none, and a release
    # can be marked as the repo's latest
    httpserver.clear_log()
    res = release("-n", "v1", "--github-latest", "scripts/make.py")
    assert res.exit_code == 0, res.stdout
    assert get_requests("PATCH")[0].json == {
        "draft": False,
        "make_latest": "true",
    }
    recorded = calkit.load_calkit_info()["releases"]["v1"]
    assert recorded["kind"] is None
    assert recorded["path"] == "scripts/make.py"
    # Nothing titles it, so it's titled with its name on GitHub, and no
    # title is recorded
    assert get_requests("POST")[0].json["name"] == "v1"
    assert recorded["title"] is None
    # A file can go up carrying its kit
    httpserver.clear_log()
    res = release(
        "-n", "v2", "--kit", "--title", "Figure draft", "figures/fig.pdf"
    )
    assert res.exit_code == 0, res.stdout
    # A given title is used on GitHub and recorded
    assert get_requests("POST")[0].json["name"] == "Figure draft"
    assert calkit.load_calkit_info()["releases"]["v2"]["title"] == (
        "Figure draft"
    )
    uploads = get_requests("POST")[1:]
    assert [req.args["name"] for req in uploads] == ["fig.pdf"]
    with open(tmp_path / "fig.pdf", "wb") as f:
        f.write(uploads[0].data)
    assert calkit.kits.read(str(tmp_path / "fig.pdf")) is not None
    assert calkit.kits.read("figures/fig.pdf") is None
    assert calkit.load_calkit_info()["releases"]["v2"]["kind"] == "figure"
    # Or beside an archive of what builds it, checked before it's uploaded
    httpserver.clear_log()
    res = release("-n", "v3", "--pipeline", "figures/fig.pdf")
    assert res.exit_code == 0, res.stdout
    uploads = get_requests("POST")[1:]
    assert [req.args["name"] for req in uploads] == [
        "fig.pdf",
        "kit-test-v3.zip",
    ]
    assert len(checked) == 1
    assert {"calkit.yaml", "scripts/make.py"} <= set(checked[0])
    with zipfile.ZipFile(io.BytesIO(uploads[1].data)) as zipf:
        assert zipf.namelist() == checked[0]
    assert calkit.load_calkit_info()["releases"]["v3"]["includes_pipeline"]
    # A project release is one zip, and the repo's latest unless told not
    httpserver.clear_log()
    res = release("-n", "v3.1", ".")
    assert res.exit_code == 0, res.stdout
    uploads = get_requests("POST")[1:]
    assert [req.args["name"] for req in uploads] == ["kit-test-v3.1.zip"]
    assert get_requests("PATCH")[0].json["make_latest"] == "true"
    # What's released has a title, so GitHub shows it with the name
    assert get_requests("POST")[0].json["name"] == "Kit test v3.1"
    assert calkit.load_calkit_info()["releases"]["v3.1"]["kind"] == "project"
    httpserver.clear_log()
    res = release("-n", "v3.2", "--no-github-latest", "--kind", "dataset", ".")
    assert res.exit_code == 0, res.stdout
    assert get_requests("PATCH")[0].json["make_latest"] == "false"
    # Several paths can be given a kind, but which one is of that kind
    # can't be told, so none is declared as one, and neither is the project
    res = release(
        "-n", "v4", "--kind", "dataset", "scripts/make.py", "figures"
    )
    assert res.exit_code == 0, res.stdout
    ck_info = calkit.load_calkit_info()
    assert ck_info["releases"]["v4"]["kind"] == "dataset"
    assert "datasets" not in ck_info
    # What's released, and what checking its stage reads, is fetched from
    # the project's storage if it's recorded for this commit but not on this
    # machine. Nothing else is touched, e.g., a zipped folder whose zip
    # isn't here.
    httpserver.clear_log()
    os.makedirs("small")
    with open("small/a.txt", "w") as f:
        f.write("a")
    for cmd in [
        [sys.executable, "-m", "calkit", "add", "--to", "dvc-zip", "small"],
        ["dvc", "remote", "add", "-d", "local", str(tmp_path / "dvc-remote")],
        ["dvc", "push", "-q"],
        ["git", "commit", "-qam", "Add small files and DVC remote"],
    ]:
        subprocess.check_call(cmd)
    small_zip_path = calkit.dvc.zip.get_zip_path("small")
    with open("data/raw.csv", "rb") as f:
        raw_data = f.read()
    with open("figures/fig.pdf", "rb") as f:
        fig_data = f.read()
    with open("small/unsynced.txt", "w") as f:
        f.write("Not zipped yet")
    for missing_path in ["data/raw.csv", small_zip_path]:
        os.remove(missing_path)
    for missing_dir in ["figures", ".dvc/cache"]:
        remove_dir(missing_dir)
    res = release("-n", "v4.1", "figures/fig.pdf")
    assert res.exit_code == 0, res.stdout + res.stderr
    assert "Fetching files" in res.stdout
    assert get_requests("POST")[1].data == fig_data
    with open("data/raw.csv", "rb") as f:
        assert f.read() == raw_data
    assert len(os.listdir("figures")) == 4
    assert sorted(os.listdir("small")) == ["a.txt", "unsynced.txt"]
    assert not os.path.exists(small_zip_path)
    # So is a file in a released folder, and a zipped folder, with
    # everything else the whole pipeline's check reads when no stage makes
    # what's released
    httpserver.clear_log()
    os.remove("data/raw.csv")
    for missing_dir in ["small", "figures", ".dvc/cache"]:
        remove_dir(missing_dir)
    res = release("-n", "v4.2", "data", "small")
    assert res.exit_code == 0, res.stdout + res.stderr
    assert len(os.listdir("figures")) == 4
    uploads = get_requests("POST")[1:]
    assert [req.args["name"] for req in uploads] == ["data.zip", "small.zip"]
    for upload_req, member in zip(uploads, ["data/raw.csv", "small/a.txt"]):
        with zipfile.ZipFile(io.BytesIO(upload_req.data)) as zipf:
            assert member in zipf.namelist()
    # One that isn't in the project's storage stops the release
    httpserver.clear_log()
    os.remove("data/raw.csv")
    remove_dir(".dvc/cache")
    assert os.listdir("small") == ["a.txt"]
    shutil.move(str(tmp_path / "dvc-remote"), str(tmp_path / "dvc-remote-off"))
    res = release("-n", "v4.3", "data/raw.csv")
    assert res.exit_code != 0
    assert "Couldn't fetch" in res.stdout + res.stderr
    assert not httpserver.log
    shutil.move(str(tmp_path / "dvc-remote-off"), str(tmp_path / "dvc-remote"))
    subprocess.check_call(["dvc", "pull", "-q"])
    # If a file fails to upload, the draft, the tag, and the record all go,
    # and the path it was given a kind for isn't declared
    httpserver.clear_log()
    upload.respond_with_json({"message": "Too big"}, status=422)
    res = release("-n", "v5", "--kind", "dataset", "scripts/make.py")
    assert res.exit_code != 0
    assert "Failed to upload make.py" in res.stdout + res.stderr
    assert len(get_requests("DELETE")) == 1
    assert not get_requests("PATCH")
    assert "v5" not in [t.name for t in git.Repo().tags]
    assert "v5" not in get_remote_refs()
    ck_info = calkit.load_calkit_info()
    assert "v5" not in ck_info["releases"]
    assert "datasets" not in ck_info
    upload.respond_with_json({"state": "uploaded"}, status=201)
    # A tag someone else put on the remote stops the release, and is left
    # there
    httpserver.clear_log()
    head_sha = git.Repo().head.commit.hexsha
    subprocess.check_call(
        ["git", "--git-dir", remote_dir, "tag", "v6", head_sha]
    )
    res = release("-n", "v6", "scripts/make.py")
    assert res.exit_code != 0
    assert not httpserver.log
    assert "refs/tags/v6" in get_remote_refs()
    assert "v6" not in [t.name for t in git.Repo().tags]
    # If the branch can't be pushed, e.g., it's behind or protected, the
    # release is still published and recorded here, with a warning, and
    # only its own tag goes up
    subprocess.check_call(["git", "commit", "--allow-empty", "-m", "Other"])
    branch = git.Repo().active_branch.name
    subprocess.check_call(["git", "push", "-q", "origin", branch])
    subprocess.check_call(["git", "reset", "-q", "--hard", "HEAD~1"])
    subprocess.check_call(["git", "tag", "private-backup"])
    res = release("-n", "v7", "scripts/make.py")
    assert res.exit_code == 0, res.stdout
    assert "couldn't push" in res.stdout + res.stderr
    assert get_requests("PATCH")[0].json["draft"] is False
    assert "v7" in calkit.load_calkit_info()["releases"]
    assert "refs/tags/v7" in get_remote_refs()
    assert "private-backup" not in get_remote_refs()
    assert git.Repo().head.commit.hexsha not in get_remote_refs()


def test_new_release_publish_empty_pids(tmp_dir, monkeypatch, httpserver):
    """Regression test for issue #927.

    Zenodo's publish action returns 202 and its body may come back with an
    empty ``pids`` payload, so the DOI cannot be read from the publish
    response. We must not assume ``pids.doi.identifier`` is present: instead we
    reserve the DOI on the draft beforehand and recover the minted DOI by
    polling ``GET /records/{id}``. This mocks exactly that shape so a
    regression back to ``resp["pids"]["doi"]["identifier"]`` would fail here.
    """
    record_id = "test-record-empty-pids"
    reserved_doi = "10.5072/zenodo.reserved999"
    monkeypatch.setenv(
        "CALKIT_INVENIO_BASE_URL_ZENODO",
        httpserver.url_for("").rstrip("/"),
    )
    monkeypatch.setenv("ZENODO_TOKEN", "test-token")
    # Create draft
    httpserver.expect_request(
        re.compile(r"^/records$"), method="POST"
    ).respond_with_json({"id": record_id, "pids": {}})
    # File upload slot + content + commit
    httpserver.expect_request(
        re.compile(rf"^/records/{record_id}/draft/files$"), method="POST"
    ).respond_with_json({"entries": []})
    httpserver.expect_request(
        re.compile(rf"^/records/{record_id}/draft/files/.+/content$"),
        method="PUT",
    ).respond_with_data("", status=200)
    httpserver.expect_request(
        re.compile(rf"^/records/{record_id}/draft/files/.+/commit$"),
        method="POST",
    ).respond_with_json({"key": "file", "status": "completed"})
    # Reserve a DOI on the draft – this is where the identifier actually comes
    # from in the #927 scenario
    httpserver.expect_request(
        re.compile(rf"^/records/{record_id}/draft/pids/doi$"), method="POST"
    ).respond_with_json({"pids": {"doi": {"identifier": reserved_doi}}})
    # Publish returns an EMPTY pids payload (the bug scenario)
    httpserver.expect_request(
        re.compile(rf"^/records/{record_id}/draft/actions/publish$"),
        method="POST",
    ).respond_with_json({"id": record_id, "pids": {}})
    # The published record echoes the minted DOI, recovered by the poll
    httpserver.expect_request(
        re.compile(rf"^/records/{record_id}$"), method="GET"
    ).respond_with_json(
        {"id": record_id, "pids": {"doi": {"identifier": reserved_doi}}}
    )
    subprocess.check_call(
        [
            "calkit",
            "new",
            "project",
            ".",
            "--title",
            "Test project",
            "--name",
            "test-project",
        ]
    )
    subprocess.check_call(
        [
            "git",
            "remote",
            "add",
            "origin",
            "https://github.com/calkit/test-project.git",
        ]
    )
    calkit.releases.set_cff_authors(
        [{"first_name": "Alice", "last_name": "Smith", "affiliation": "SomeU"}]
    )
    subprocess.check_call(
        ["calkit", "update", "license", "--copyright-holder", "Some Person"]
    )
    # One-shot publish (no --draft) so the new.py publish/poll path runs
    subprocess.check_call(
        [
            "calkit",
            "new",
            "release",
            "--name",
            "v0.1.0",
            "--description",
            "First release.",
            "--no-github",
            "--no-push",
            "--verbose",
        ]
    )
    release = calkit.load_calkit_info()["releases"]["v0.1.0"]
    # Despite the empty pids in the publish response, the DOI is recovered
    assert release["doi"] == reserved_doi
    assert release["url"] == f"https://doi.org/{reserved_doi}"


def _setup_zenodo_sandbox_project(monkeypatch):
    """Shared setup for the live Zenodo sandbox tests.

    Skips unless the test is explicitly opted into via
    ``CALKIT_TEST_ZENODO_SANDBOX=1`` (so it never runs in CI -- GitHub Actions
    doesn't set that variable) and a sandbox token is available. Resolves the
    token (allowing it to live in a local ``.env``), points the client at the
    sandbox, and creates a project with authors and a license ready to be
    released. Must be called from within a ``tmp_dir`` test.
    """
    if os.getenv("CALKIT_TEST_ZENODO_SANDBOX") != "1":
        pytest.skip(
            "Live Zenodo sandbox test; set CALKIT_TEST_ZENODO_SANDBOX=1 "
            "(and provide a sandbox ZENODO_TOKEN) to run it"
        )
    # Allow the token to live in a local .env file (the usual way calkit
    # resolves credentials). The calkit subprocesses run in tmp_dir, outside
    # the repo, so their own load_dotenv() won't find it -- we load it here and
    # export it below so they inherit it.
    import dotenv

    dotenv.load_dotenv()
    token = (
        os.getenv("ZENODO_TOKEN")
        or os.getenv("CALKIT_TEST_ZENODO_TOKEN")
        or os.getenv("CALKIT_ZENODO_TOKEN")
    )
    if not token:
        pytest.skip(
            "No sandbox Zenodo token found; set ZENODO_TOKEN (or "
            "CALKIT_TEST_ZENODO_TOKEN) to a sandbox.zenodo.org token"
        )
    # Export the token as ZENODO_TOKEN so every calkit subprocess picks it up,
    # and make sure nothing forces us onto the production base URL.
    monkeypatch.setenv("ZENODO_TOKEN", token)
    monkeypatch.delenv("CALKIT_USE_PROD_FOR_TESTS", raising=False)
    monkeypatch.delenv("CALKIT_INVENIO_BASE_URL_ZENODO", raising=False)
    # Sanity check: in the test env we should be pointed at the sandbox
    assert (
        calkit.invenio.get_base_url("zenodo")
        == "https://sandbox.zenodo.org/api"
    )
    subprocess.check_call(
        [
            "calkit",
            "new",
            "project",
            ".",
            "--title",
            "Test project",
            "--name",
            "test-project",
        ]
    )
    subprocess.check_call(
        [
            "git",
            "remote",
            "add",
            "origin",
            "https://github.com/calkit/test-project.git",
        ]
    )
    calkit.releases.set_cff_authors(
        [
            {
                "first_name": "Alice",
                "last_name": "Smith",
                "affiliation": "SomeU",
                "orcid": "0000-0001-2345-6789",
            },
            {
                "first_name": "Bob",
                "last_name": "Jones",
                "affiliation": None,
                "orcid": None,
            },
        ]
    )
    subprocess.check_call(
        ["calkit", "update", "license", "--copyright-holder", "Some Person"]
    )


def test_new_release_zenodo_sandbox(tmp_dir, monkeypatch):
    """Live integration test against the real Zenodo sandbox API.

    Unlike ``test_new_release`` (which mocks the Invenio API), this exercises
    the full release flow against ``sandbox.zenodo.org`` so we can catch
    regressions the mock can't -- e.g. metadata our client builds that the
    real API rejects. It is deliberately gated behind
    ``CALKIT_TEST_ZENODO_SANDBOX=1`` so it never runs in CI (GitHub Actions
    does not set that variable); it's only for occasional manual local
    verification.

    Requirements to run locally::

        CALKIT_TEST_ZENODO_SANDBOX=1
        ZENODO_TOKEN=<a sandbox.zenodo.org personal access token with the
                      deposit:write and deposit:actions scopes>

    The test only ever creates (and then deletes) a *draft* record -- it never
    publishes, because a published sandbox record cannot be removed via the
    API and would litter the account.
    """
    from requests.exceptions import HTTPError

    _setup_zenodo_sandbox_project(monkeypatch)
    record_id = None
    try:
        subprocess.check_call(
            [
                "calkit",
                "new",
                "release",
                "--name",
                "v0.1.0",
                "--description",
                "First release.",
                "--draft",
                "--no-github",
                "--verbose",
            ]
        )
        ck_info = calkit.load_calkit_info()
        assert "v0.1.0" in ck_info["releases"]
        release = ck_info["releases"]["v0.1.0"]
        record_id = release["record_id"]
        assert record_id is not None
        # A DOI should have been reserved for the draft
        assert release["doi"] is not None
        # The draft really exists on the sandbox with the metadata we sent;
        # fetching it confirms our client and the real API agree on shape
        draft = calkit.invenio.get(f"/records/{record_id}/draft")
        metadata = draft["metadata"]
        assert metadata["title"] == "Test project"
        # NOTE: our client POSTs the InvenioRDM metadata schema (creators with
        # person_or_org/given_name/family_name), but the Zenodo draft GET
        # endpoint echoes back the *legacy* Zenodo serialization, where each
        # creator is a "Last, First" name string. Asserting on the real shape
        # here is the whole point of this test -- the mock can't reveal it.
        creators = metadata["creators"]
        assert creators[0]["name"] == "Smith, Alice"
        assert creators[0]["affiliation"] == "SomeU"
        assert creators[1]["name"] == "Jones, Bob"
        # License and the GitHub related-identifier round-trip correctly
        assert metadata["license"]["id"] == "cc-by-4.0"
        related = metadata["related_identifiers"]
        assert (
            related[0]["identifier"]
            == "https://github.com/calkit/test-project"
        )
        # Reuploading the draft should also succeed against the real API
        subprocess.check_call(
            ["calkit", "update", "release", "--name", "v0.1.0", "--reupload"]
        )
        # So should deleting it, which asks the real API whether the record
        # was published
        subprocess.check_call(["calkit", "rm", "release", "v0.1.0"])
        assert "v0.1.0" not in calkit.load_calkit_info().get("releases", {})
        with pytest.raises(HTTPError):
            calkit.invenio.get(f"/records/{record_id}/draft")
        record_id = None
    finally:
        # Always clean up the draft so we don't accumulate records on the
        # sandbox, even if an assertion above failed.
        if record_id is not None:
            try:
                calkit.invenio.delete(
                    f"/records/{record_id}/draft", as_json=False
                )
            except Exception as e:
                print(f"Warning: failed to clean up sandbox draft: {e}")


def test_new_release_zenodo_sandbox_publish(tmp_dir, monkeypatch):
    """Live test of the full *publish* path against the Zenodo sandbox.

    This is the companion to ``test_new_release_zenodo_sandbox``: instead of a
    draft, it runs a one-shot ``new release`` (no ``--draft``), which is the
    only path that exercises the DOI-minting logic this branch hardens --
    reserving a DOI on the draft, publishing, and then (because the publish
    action returns 202 and may not echo the DOI immediately) retrying a fetch
    of the published record and pulling the DOI out with
    ``invenio.extract_doi``.

    Same opt-in gate as the draft test (``CALKIT_TEST_ZENODO_SANDBOX=1``), so
    it never runs in CI. WARNING: unlike the draft test, this PUBLISHES a real
    sandbox record, which cannot be deleted via the API, so each run leaves one
    behind on the sandbox account. It is intentionally separate so the draft
    test can stay self-cleaning.
    """
    _setup_zenodo_sandbox_project(monkeypatch)
    # No --draft: reserve + publish + mint DOI in one shot. --no-push skips the
    # git push and GitHub release entirely.
    subprocess.check_call(
        [
            "calkit",
            "new",
            "release",
            "--name",
            "v0.1.0",
            "--description",
            "First release.",
            "--no-github",
            "--no-push",
            "--verbose",
        ]
    )
    ck_info = calkit.load_calkit_info()
    assert "v0.1.0" in ck_info["releases"]
    release = ck_info["releases"]["v0.1.0"]
    record_id = release["record_id"]
    assert record_id is not None
    # The minted DOI should have been resolved and saved (this is exactly what
    # the publish-path fix is about)
    doi = release["doi"]
    assert doi is not None
    assert doi.startswith("10.")
    print(f"Published sandbox record {record_id} with DOI {doi}")
    # The published record really exists and exposes the same DOI via the API,
    # confirming extract_doi agrees with the real published record
    record = calkit.invenio.get(f"/records/{record_id}")
    assert calkit.invenio.extract_doi(record) == doi
    # A Git tag for the release should have been created locally
    assert "v0.1.0" in [tag.name for tag in git.Repo().tags]


def test_new_release_is_runnable(tmp_dir, monkeypatch):
    # Provide a dummy Zenodo token so `new_release` can pass its early
    # token-validation step even in dry-run mode.
    monkeypatch.setenv("ZENODO_TOKEN", "test-token")
    subprocess.check_call(["calkit", "init"])
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "title": "Test project",
                "name": "test-project",
                "owner": "test-user",
                "git_repo_url": "https://github.com/test-user/test-project",
                "environments": {
                    "main": {
                        "kind": "uv-venv",
                        "path": "requirements.txt",
                        "prefix": ".venv",
                        "python": "3.13",
                    }
                },
                "pipeline": {
                    "stages": {
                        "get-data": {
                            "kind": "python-script",
                            "script_path": "get_data.py",
                            "environment": "main",
                            "outputs": ["results"],
                        }
                    }
                },
            },
            f,
        )
    # Authors live in CITATION.cff, the single source of truth
    calkit.releases.set_cff_authors(
        [
            {
                "first_name": "Alice",
                "last_name": "Smith",
                "affiliation": "SomeU",
                "orcid": "0000-0001-2345-6789",
            }
        ]
    )
    with open("requirements.txt", "w") as f:
        f.write("requests\n")
    with open("get_data.py", "w") as f:
        f.write("print('running running running')\n")
        f.write("import os\n")
        f.write("os.makedirs('results', exist_ok=True)\n")
        f.write("with open('results/data.txt', 'w') as f:\n")
        f.write("    f.write('hello world')\n")
    # Add a license
    subprocess.check_call(
        [
            "calkit",
            "update",
            "license",
            "-c",
            "Some Person",
        ]
    )
    out = subprocess.check_output(["calkit", "run"], text=True)
    assert "running running running" in out
    repo = git.Repo()
    repo.git.add(
        [
            "calkit.yaml",
            "dvc.yaml",
            "dvc.lock",
            "requirements.txt",
            "get_data.py",
        ]
    )
    repo.git.commit("-m", "Add pipeline for release test")
    # Run the pipeline again and make sure it's up to date
    out = subprocess.check_output(["calkit", "run"], text=True)
    assert "running running running" not in out
    out = subprocess.check_output(
        [
            "calkit",
            "new",
            "release",
            "--name",
            "v0.1.0",
            "--dry-run",
            "--description",
            "First release.",
            "--draft",
            "--no-github",
        ],
        text=True,
    )
    print(out)
    assert "running running running" not in out


def test_new_release_license_and_cff_authors(tmp_dir, monkeypatch):
    # Covers two edge cases via a dry-run release: detecting a standard
    # (non-Calkit) MIT license (regression for issue 919) and reading authors
    # from a CITATION.cff file when none are defined in calkit.yaml.
    monkeypatch.setenv("ZENODO_TOKEN", "test-token")
    subprocess.check_call(["calkit", "init"])
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "title": "Test project",
                "name": "test-project",
                "owner": "test-user",
                "git_repo_url": "https://github.com/test-user/test-project",
                "environments": {
                    "main": {
                        "kind": "uv-venv",
                        "path": "requirements.txt",
                        "prefix": ".venv",
                        "python": "3.13",
                    }
                },
                "pipeline": {
                    "stages": {
                        "get-data": {
                            "kind": "python-script",
                            "script_path": "get_data.py",
                            "environment": "main",
                            "outputs": ["results"],
                        }
                    }
                },
            },
            f,
        )
    with open("requirements.txt", "w") as f:
        f.write("requests\n")
    with open("get_data.py", "w") as f:
        f.write("import os\n")
        f.write("os.makedirs('results', exist_ok=True)\n")
        f.write("open('results/data.txt', 'w').write('hello world')\n")
    # Write a standard MIT license, which says "MIT License" (not "The MIT
    # License") and previously failed to be detected
    with open("LICENSE", "w") as f:
        f.write(
            "MIT License\n\nCopyright (c) 2026 Alice Smith\n\n"
            "Permission is hereby granted, free of charge, to any person "
            "obtaining a copy of this software and associated documentation "
            'files (the "Software"), to deal in the Software without '
            "restriction.\n"
        )
    # Declare authors only in CITATION.cff, not calkit.yaml
    with open("CITATION.cff", "w") as f:
        calkit.ryaml.dump(
            {
                "cff-version": "1.2.0",
                "title": "Test project",
                "authors": [
                    {
                        "family-names": "Smith",
                        "given-names": "Alice",
                        "orcid": "https://orcid.org/0000-0001-2345-6789",
                    }
                ],
            },
            f,
        )
    subprocess.check_call(["calkit", "run"])
    repo = git.Repo()
    repo.git.add(
        [
            "calkit.yaml",
            "dvc.yaml",
            "dvc.lock",
            "requirements.txt",
            "get_data.py",
            "LICENSE",
            "CITATION.cff",
        ]
    )
    repo.git.commit("-m", "Add pipeline for release test")
    out = subprocess.check_output(
        [
            "calkit",
            "new",
            "release",
            "--name",
            "v0.1.0",
            "--dry-run",
            "--draft",
            "--no-github",
        ],
        text=True,
    )
    print(out)
    assert "Detected license(s): mit" in out
    assert "Read 1 author(s) from CITATION.cff" in out


def test_parse_template():
    from functools import partial

    from calkit.cli.new import _parse_template as parse

    _parse_template = partial(parse, hub_url="https://calkit.io")
    gh = "https://github.com/"
    # Shorthand, or the hub URL with or without its scheme, names a hub
    # project, whose Git URL is looked up later
    for t in [
        "calkit/example-basic",
        "https://calkit.io/calkit/example-basic",
        "calkit.io/calkit/example-basic",
    ]:
        assert _parse_template(t) == ("calkit/example-basic", None, None)
    assert _parse_template("owner/project/dir") == (
        "owner/project/dir",
        None,
        "dir",
    )
    # URLs work on any host, HTTPS or SSH, with or without .git, and may
    # name a directory inside the repo so one repo can hold several
    # self-contained examples
    assert _parse_template(gh + "calkit/calkit/examples/latex-word") == (
        "calkit/calkit/examples/latex-word",
        gh + "calkit/calkit",
        "examples/latex-word",
    )
    assert _parse_template("https://gitlab.com/owner/repo.git") == (
        "owner/repo",
        "https://gitlab.com/owner/repo",
        None,
    )
    assert _parse_template("git@codeberg.org:owner/repo.git/dir") == (
        "owner/repo/dir",
        "git@codeberg.org:owner/repo",
        "dir",
    )
    # Other schemes have no owner/repo convention, so they're used as is
    url = "file:///tmp/x/examples/demo"
    assert _parse_template(url) == (url, url, None)
    with pytest.raises(typer.Exit):
        _parse_template("just-a-name")


def test_new_project_from_a_known_template_skips_the_hub(tmp_dir, monkeypatch):
    # A template this package knows needs no hub to resolve. The repo URL is in
    # the registry, so `calkit new project --from calkit/example-r` works
    # without being logged in, or online to anything but the repo host.
    import calkit.hub
    from calkit.cli.new import _parse_template

    asked: list[str] = []

    def fake_get(path, *args, **kwargs):
        asked.append(path)
        raise AssertionError(f"should not have asked the hub for {path}")

    monkeypatch.setattr(calkit.hub, "get", fake_get)
    # The resolution the CLI does before cloning: parse, then look the
    # project up. A known one comes back from the registry.
    name, url, subdir = _parse_template(
        "calkit/example-r", calkit.hub.get_hub_url()
    )
    assert (name, url, subdir) == ("calkit/example-r", None, None)
    known = calkit.templates.find_template(name, kind="project")
    assert known is not None
    assert known.git_repo_url == "https://github.com/calkit/example-r"
    assert asked == []
    # One of Calkit's own examples is a folder of its repo, which is what
    # gets copied
    known = calkit.templates.find_project_template("calkit/example-quarto")
    assert known is not None
    assert (known.git_repo_url, known.subdir) == (
        "https://github.com/calkit/calkit",
        "examples/quarto",
    )
    # Something unregistered still has to be asked about, which is the
    # path that keeps any other project usable as a template
    assert calkit.templates.find_template(
        "someone/theirs", kind="project"
    ) is (None)


def test_new_project_from_a_template_drops_its_owner_and_hub(tmp_dir):
    tpl = os.path.abspath("tpl")
    os.makedirs(tpl)
    with open(os.path.join(tpl, "calkit.yaml"), "w") as f:
        f.write(
            "owner: someone\nname: example-thing\ntitle: Example\n"
            "hub: https://calkit.io\n"
        )
    for args in [
        ["init", "-q"],
        ["config", "user.email", "test@test.com"],
        ["config", "user.name", "Test"],
        ["add", "-A"],
        ["commit", "-q", "-m", "Init"],
    ]:
        subprocess.check_call(["git", *args], cwd=tpl)
    subprocess.check_call(
        [
            "calkit",
            "new",
            "project",
            "mine",
            "--from",
            f"file://{tpl}",
            "--title",
            "Mine",
        ]
    )
    ck_info = calkit.load_calkit_info(wdir="mine")
    assert ck_info["name"] == "mine"
    assert ck_info["title"] == "Mine"
    assert "owner" not in ck_info
    assert "hub" not in ck_info
    assert ck_info["derived_from"]["project"] == f"file://{tpl}"


def test_release_with_pipeline(tmp_dir):
    ck_info = {
        "title": "Test Project",
        "description": "Test",
        "environments": {
            "used": {"kind": "uv-venv", "path": "requirements.txt"},
            "unused": {"kind": "uv-venv", "path": "other-requirements.txt"},
        },
        "publications": [
            {
                "path": "out2.txt",
                "kind": "journal-article",
                "title": "Test Publication",
            }
        ],
        "pipeline": {
            "stages": {
                "upstream": {
                    "kind": "command",
                    "command": "echo '1' > out1.txt",
                    "environment": "_system",
                    "outputs": ["out1.txt"],
                },
                "target": {
                    "kind": "command",
                    "command": "cat out1.txt > out2.txt",
                    "environment": "used",
                    "inputs": ["out1.txt"],
                    "outputs": ["out2.txt"],
                },
                "unrelated": {
                    "kind": "command",
                    "command": "echo '3' > out3.txt",
                    "environment": "unused",
                    "outputs": ["out3.txt"],
                },
            }
        },
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    with open("requirements.txt", "w") as f:
        f.write("")
    with open("other-requirements.txt", "w") as f:
        f.write("")
    subprocess.check_call(["git", "init"])
    subprocess.check_call(["git", "config", "user.email", "test@test.com"])
    subprocess.check_call(["git", "config", "user.name", "Test"])
    subprocess.check_call(["dvc", "init"])
    subprocess.check_call(["dvc", "config", "core.analytics", "false"])
    with open("dvc.yaml", "w") as f:
        calkit.ryaml.dump(
            {"stages": calkit.pipeline.to_dvc(ck_info=ck_info)}, f
        )
    # Run through calkit rather than DVC directly so the environments get
    # built and locked, which the generated stages depend on
    subprocess.check_call([sys.executable, "-m", "calkit", "run"])
    subprocess.check_call(["git", "add", "."])
    subprocess.check_call(["git", "commit", "-m", "init"])

    class MockStatus:
        errors = []
        failed_environment_checks = []
        stale_stage_names = []
        is_stale = False

    original_get_status = calkit.pipeline.get_status
    original_check = calkit.releases.check_project_release_archive
    calkit.pipeline.get_status = lambda *args, **kwargs: MockStatus()
    checked = []
    calkit.releases.check_project_release_archive = lambda zip_path, **kwargs: (
        checked.append(zip_path)
    )
    try:
        # Without --pipeline, a single-file release stores just that file
        res = runner.invoke(
            app,
            [
                "new",
                "release",
                "-n",
                "plain",
                "--internal",
                "--no-push",
                "out2.txt",
            ],
        )
        assert res.exit_code == 0, res.stdout
        stored = os.listdir(".calkit/releases/plain")
        assert any(f.endswith(".txt") for f in stored)
        assert not any(f.endswith(".zip") for f in stored)
        assert not checked
        # With --pipeline, it becomes an archive holding the artifact plus
        # what builds it, and the archive gets run before being released
        res = runner.invoke(
            app,
            [
                "new",
                "release",
                "-n",
                "v1",
                "--internal",
                "--no-push",
                "--pipeline",
                "out2.txt",
            ],
        )
        assert res.exit_code == 0, res.stdout
        zip_names = [
            f for f in os.listdir(".calkit/releases/v1") if f.endswith(".zip")
        ]
        assert len(zip_names) == 1
        zip_path = os.path.join(".calkit/releases/v1", zip_names[0])
        assert checked == [zip_path]
        # Only the archive's copy of the project is pruned, not the project
        stages = calkit.load_calkit_info()["pipeline"]["stages"]
        assert set(stages) == {"upstream", "target", "unrelated"}
        assert set(calkit.load_calkit_info()["environments"]) == {
            "used",
            "unused",
        }
        # --pipeline on a project release is redundant, not an error
        res = runner.invoke(
            app,
            [
                "new",
                "release",
                "-n",
                "v2",
                "--internal",
                "--no-push",
                "--dry-run",
                "--pipeline",
                ".",
            ],
        )
        assert res.exit_code == 0, res.stdout
        assert "already include the pipeline" in res.stdout
    finally:
        calkit.pipeline.get_status = original_get_status
        calkit.releases.check_project_release_archive = original_check

    with zipfile.ZipFile(zip_path) as z:
        names = z.namelist()
        assert "calkit.yaml" in names
        assert "dvc.yaml" in names
        assert "dvc.lock" in names
        assert "requirements.txt" in names
        # The target and its upstream are needed to rebuild it
        assert "out1.txt" in names
        assert "out2.txt" in names
        # The unrelated stage's output and environment are not
        assert "out3.txt" not in names
        assert "other-requirements.txt" not in names
        dvc_yaml = calkit.ryaml.load(z.read("dvc.yaml").decode())
        assert set(dvc_yaml["stages"]) == {"upstream", "target"}
        dvc_lock = calkit.ryaml.load(z.read("dvc.lock").decode())
        assert set(dvc_lock["stages"]) == {"upstream", "target"}
        ck_yaml = calkit.ryaml.load(z.read("calkit.yaml").decode())
        assert set(ck_yaml["pipeline"]["stages"]) == {"upstream", "target"}
        assert set(ck_yaml["environments"]) == {"used"}
        # The release record notes that it carries its own pipeline
        assert ck_yaml["releases"]["plain"]["includes_pipeline"] is False
        # The archive says what produced it, pointing back at the project
        # release, without disturbing the project's own README
        note = z.read("CALKIT-RELEASE.md").decode()
        assert f"Calkit v{calkit.__version__}" in note
        assert "from project release v1" in note
        assert "Git rev:" in note
        assert "README.md" not in names or z.read("README.md") != note


def test_release_detached_head(tmp_dir):
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump({"title": "Test", "description": "Test"}, f)
    with open("out.txt", "w") as f:
        f.write("hi\n")
    subprocess.check_call(["git", "init"])
    subprocess.check_call(["git", "config", "user.email", "test@test.com"])
    subprocess.check_call(["git", "config", "user.name", "Test"])
    subprocess.check_call(["dvc", "init"])
    subprocess.check_call(["dvc", "config", "core.analytics", "false"])
    subprocess.check_call(["git", "add", "."])
    subprocess.check_call(["git", "commit", "-m", "init"])
    subprocess.check_call(["git", "checkout", "--detach", "HEAD"])
    # A release that would push has no branch to push from, and says so
    # before anything gets uploaded
    res = runner.invoke(
        app,
        ["new", "release", "-n", "v1", "--internal", "--kind", "dataset", "."],
    )
    assert res.exit_code != 0
    assert "HEAD is detached" in res.stdout + str(res.stderr)
    # Nothing was written for the release before bailing out
    assert not os.path.exists(".calkit/releases/v1")
    # Skipping the commit means there's nothing to push, so it goes ahead,
    # even though that leaves the release unrecorded in the repo
    res = runner.invoke(
        app,
        [
            "new",
            "release",
            "-n",
            "v1",
            "--internal",
            "--kind",
            "dataset",
            "--no-commit",
            ".",
        ],
    )
    assert res.exit_code == 0, res.stdout


def test_release_checks_requirements_first(
    tmp_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ck_info = {
        "title": "Test",
        "description": "Test",
        "requirements": [
            {"kind": "app", "name": "calkit-test-missing-app"},
        ],
        "publications": [
            {"path": "out.txt", "kind": "journal-article", "title": "Out"}
        ],
        "pipeline": {
            "stages": {
                "make": {
                    "kind": "command",
                    "command": "echo hi > out.txt",
                    "outputs": ["out.txt"],
                }
            }
        },
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    with open("out.txt", "w") as f:
        f.write("hi\n")
    subprocess.check_call(["git", "init"])
    subprocess.check_call(["git", "config", "user.email", "test@test.com"])
    subprocess.check_call(["git", "config", "user.name", "Test"])
    subprocess.check_call(["dvc", "init"])
    subprocess.check_call(["dvc", "config", "core.analytics", "false"])
    subprocess.check_call(["git", "add", "."])
    subprocess.check_call(["git", "commit", "-m", "init"])
    monkeypatch.setenv("ZENODO_TOKEN", "test-token")
    zip_paths = mock.Mock()
    get_status = mock.Mock(
        return_value=mock.Mock(
            errors=[],
            failed_environment_checks=[],
            stale_stage_names=[],
            is_stale=False,
        )
    )
    monkeypatch.setattr(calkit.releases, "zip_paths", zip_paths)
    monkeypatch.setattr(calkit.pipeline, "get_status", get_status)
    # Releases that get checked by running their pipeline stop on an unmet
    # requirement before checking environments or archiving anything
    for args in [
        ["-n", "v1", "--to", "zenodo", "--no-push", "."],
        ["-n", "v1", "--to", "zenodo", "--no-push", "--dry-run", "."],
        ["-n", "v1", "--internal", "--no-push", "--pipeline", "out.txt"],
    ]:
        res = runner.invoke(app, ["new", "release"] + args)
        assert res.exit_code != 0
        output = res.stdout + str(res.stderr)
        assert "Project requirements aren't met" in output
        assert "app 'calkit-test-missing-app' not found" in output
        zip_paths.assert_not_called()
        get_status.assert_not_called()
    # A subproject's requirements are the host's too
    ck_info["requirements"] = []
    ck_info["subprojects"] = [{"path": "sub"}]
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    os.makedirs("sub")
    with open("sub/calkit.yaml", "w") as f:
        calkit.ryaml.dump({"requirements": ["calkit-test-missing-app"]}, f)
    res = runner.invoke(
        app, ["new", "release", "-n", "v1", "--to", "zenodo", "--no-push", "."]
    )
    assert res.exit_code != 0
    assert "subproject 'sub': app 'calkit-test-missing-app'" in (
        res.stdout + str(res.stderr)
    )
    zip_paths.assert_not_called()
    get_status.assert_not_called()
    # A release that isn't checked by running it doesn't need them met
    res = runner.invoke(
        app,
        ["new", "release", "-n", "v2", "--internal", "--no-push", "out.txt"],
    )
    assert res.exit_code == 0, res.stdout
    assert "Checking project requirements" not in res.stdout
    get_status.assert_called_once()
    zip_paths.assert_not_called()
    # Nor does a project archive with no pipeline, which isn't run either
    get_status.reset_mock()
    no_pipeline = {
        k: v
        for k, v in ck_info.items()
        if k not in ["pipeline", "subprojects"]
    }
    no_pipeline["requirements"] = [
        {"kind": "app", "name": "calkit-test-missing-app"}
    ]
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(no_pipeline, f)
    assert not os.path.isfile("dvc.yaml")
    res = runner.invoke(
        app,
        ["new", "release", "-n", "v3", "--to", "zenodo", "--dry-run", "."],
    )
    assert "Checking project requirements" not in res.stdout, res.stdout
    get_status.assert_called_once()
    # A variable the project sets in calkit.yaml meets a requirement for
    # it, as it does for 'calkit run'. Set and removed through monkeypatch
    # so the value the release sets doesn't outlive this test.
    get_status.reset_mock()
    var = "CALKIT_TEST_RELEASE_VAR"
    monkeypatch.setenv(var, "")
    monkeypatch.delenv(var)
    ck_info["subprojects"] = []
    ck_info["requirements"] = [{"kind": "env-var", "name": var}]
    ck_info["env_vars"] = {var: "from-yaml"}
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    res = runner.invoke(
        app,
        ["new", "release", "-n", "v4", "--to", "zenodo", "--dry-run", "."],
    )
    output = res.stdout + str(res.stderr)
    assert "Checking project requirements" in output
    assert "Project requirements aren't met" not in output, output
    get_status.assert_called_once()


def test_new_workspace(tmp_dir):
    def git_out(*args: str, input: str | None = None) -> str:
        return subprocess.run(
            ["git", *args],
            input=input,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    def cache_dir(path: str) -> str:
        # Normalized, since Git gives paths on Windows with forward slashes
        with open(os.path.join(path, ".dvc", "config.local")) as f:
            for line in f:
                if line.strip().startswith("dir ="):
                    return os.path.normpath(line.split("=", 1)[1].strip())
        return ""

    subprocess.check_call(["calkit", "init"])
    with open("data.csv", "w") as f:
        f.write("a,b\n")
    subprocess.check_call(["calkit", "dvc", "add", "-q", "data.csv"])
    subprocess.check_call(["git", "add", "-A"])
    subprocess.check_call(["git", "commit", "-qm", "Add data"])
    # A remote's settings, e.g., its auth, live in the local config
    with open(".dvc/config.local", "a") as f:
        f.write("[core]\n    autostage = true\n")
    root = os.getcwd()
    # It's a worktree beside this one on a new branch, using this one's DVC
    # cache, so its data is there without pulling
    subprocess.check_call(["calkit", "new", "workspace", "fix/axes"])
    path = f"{root}-fix-axes"
    repo = git.Repo(path)
    assert repo.active_branch.name == "fix/axes"
    assert os.path.normpath(
        repo.git.rev_parse("--git-common-dir")
    ) == os.path.join(root, ".git")
    with open(os.path.join(path, "data.csv")) as f:
        assert f.read() == "a,b\n"
    local_config = open(os.path.join(path, ".dvc", "config.local")).read()
    assert "autostage = true" in local_config
    assert cache_dir(path) == os.path.join(root, ".dvc", "cache")
    assert not os.path.exists(os.path.join(path, ".dvc", "cache"))
    # One made from a worktree made some other way, without the main
    # checkout's cache, is still named after it and uses its cache
    manual = os.path.join(os.path.dirname(root), "manual")
    git.Repo(root).git.worktree("add", "-b", "manual", manual)
    subprocess.check_call(
        ["calkit", "new", "workspace", "from-manual"], cwd=manual
    )
    path = f"{root}-from-manual"
    with open(os.path.join(path, "data.csv")) as f:
        assert f.read() == "a,b\n"
    local_config = open(os.path.join(path, ".dvc", "config.local")).read()
    assert "autostage = true" in local_config
    assert cache_dir(path) == os.path.join(root, ".dvc", "cache")
    # An existing branch is checked out rather than created, and a path
    # that's taken is refused
    git.Repo(root).git.branch("other")
    other = os.path.join(os.path.dirname(root), "elsewhere")
    subprocess.check_call(
        ["calkit", "new", "workspace", "other", "--path", other]
    )
    assert git.Repo(other).active_branch.name == "other"
    result = subprocess.run(
        ["calkit", "new", "workspace", "third", "--path", other],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0 and "already exists" in result.stderr
    # What to start from is never taken as an option
    flagged = os.path.join(os.path.dirname(root), "flagged")
    result = subprocess.run(
        [
            "calkit",
            "new",
            "workspace",
            "flagged",
            "--path",
            flagged,
            "--from=--quiet",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0 and not os.path.exists(flagged)
    # A branch from before DVC was set up gets no DVC config
    blob = git_out("hash-object", "-w", "--stdin", input="hi\n")
    # NUL-terminated, since text mode on Windows would make the name end in \r
    tree = git_out("mktree", "-z", input=f"100644 blob {blob}\tREADME.md\0")
    git_out("branch", "before-dvc", git_out("commit-tree", tree, "-m", "Old"))
    old = os.path.join(os.path.dirname(root), "old")
    subprocess.check_call(
        ["calkit", "new", "workspace", "before-dvc", "--path", old]
    )
    assert not os.path.exists(os.path.join(old, ".dvc"))
    # Nor does one whose .dvc is a link, which could point anywhere
    target = os.path.join(os.path.dirname(root), "linked-target")
    os.mkdir(target)
    link_blob = git_out(
        "hash-object", "-w", "--stdin", input="../linked-target"
    )
    tree = git_out("mktree", "-z", input=f"120000 blob {link_blob}\t.dvc\0")
    git_out("branch", "linked", git_out("commit-tree", tree, "-m", "Link"))
    subprocess.check_call(
        [
            "calkit",
            "new",
            "workspace",
            "linked",
            "--path",
            os.path.join(os.path.dirname(root), "linked"),
        ]
    )
    assert os.listdir(target) == []
    # A branch only on a remote tracks it, preferring origin's, rather than
    # starting over from here
    parent = os.path.dirname(root)
    head = git_out("rev-parse", "HEAD")
    feat = git_out("commit-tree", "HEAD^{tree}", "-p", head, "-m", "Feat")
    up_feat = git_out("commit-tree", "HEAD^{tree}", "-p", head, "-m", "Up")
    for name, sha in [("origin", feat), ("upstream", up_feat)]:
        url = os.path.join(parent, f"{name}.git")
        git_out("init", "-q", "--bare", url)
        git_out("remote", "add", name, url)
        git_out("push", "-q", name, f"{sha}:refs/heads/feat")
        git_out("push", "-q", name, f"{sha}:refs/heads/{name}-only")
        git_out("fetch", "-q", name)
    for branch, sha, upstream in [
        ("feat", feat, "origin/feat"),
        ("upstream-only", up_feat, "upstream/upstream-only"),
    ]:
        dest = os.path.join(parent, f"ws-{branch}")
        subprocess.check_call(
            ["calkit", "new", "workspace", branch, "--path", dest]
        )
        ws = git.Repo(dest)
        assert ws.head.commit.hexsha == sha
        tracking = ws.active_branch.tracking_branch()
        assert tracking is not None and tracking.name == upstream
    # Unless told where to start from
    dest = os.path.join(parent, "ws-origin-only")
    subprocess.check_call(
        [
            "calkit",
            "new",
            "workspace",
            "origin-only",
            "--path",
            dest,
            "--from",
            head,
        ]
    )
    ws = git.Repo(dest)
    assert ws.head.commit.hexsha == head
    assert ws.active_branch.tracking_branch() is None
    # In a submodule, it goes beside the submodule's checkout, not inside
    # the superproject's .git
    sub_src = os.path.join(parent, "sub-src")
    git_out("init", "-q", sub_src)
    git_out("-C", sub_src, "commit", "-q", "--allow-empty", "-m", "Init")
    git_out(
        "-c", "protocol.file.allow=always", "submodule", "add", "-q", sub_src
    )
    sub = os.path.join(root, "sub-src")
    subprocess.check_call(["calkit", "new", "workspace", "s1"], cwd=sub)
    assert git.Repo(f"{sub}-s1").active_branch.name == "s1"
    # Also from one of its workspaces
    subprocess.check_call(
        ["calkit", "new", "workspace", "s2"], cwd=f"{sub}-s1"
    )
    assert git.Repo(f"{sub}-s2").active_branch.name == "s2"
    assert not os.path.exists(os.path.join(root, ".git", "modules-s1"))


def test_new_comment(tmp_dir):
    def ck(*args: str) -> str:
        return subprocess.run(
            ["calkit", *args], capture_output=True, text=True, check=True
        ).stdout.strip()

    with open("main.tex", "w") as f:
        f.write("First paragraph.\n\nSecond paragraph.\n")
    with open("note.md", "w") as f:
        f.write("# Note\n\nSome text.\n")
    # A thread goes above the paragraph, in each language's own comments
    id_ = ck(
        "new", "comment", "main.tex", "-l", "3", "-m", "Why?", "--author", "A"
    )
    with open("main.tex") as f:
        lines = f.read().split("\n")
    assert lines[2] == f"% COMMENT id={id_}"
    assert lines[3].startswith("%   A (")
    assert lines[4:6] == ["%     Why?", "Second paragraph."]
    added = json.loads(
        ck(
            "new",
            "comment",
            "note.md",
            "-l",
            "3",
            "-m",
            "Hm.",
            "--highlight",
            "Some",
            "--author",
            "B",
            "--json",
        )
    )
    assert added["anchor"]["text"] == "Some text."
    assert added["highlight"] == {"text": "Some", "occ": 0}
    with open("note.md") as f:
        assert f.read().startswith(
            f'# Note\n\n<!-- COMMENT id={added["id"]} highlight={{text: "Some"}}\n'
        )
    # In Typst, as line comments, below its setup
    with open("paper.typ", "w") as f:
        f.write('#import "calkit.typ": *\n= Intro\nSome *bold* text.\n')
    added = json.loads(
        ck(
            "new",
            "comment",
            "paper.typ",
            "-l",
            "1",
            "-m",
            "Hm.",
            "--author",
            "B",
            "--json",
        )
    )
    # Where it is with the thread above it
    assert added["anchor"] == {"line": 5, "end_line": 5, "text": "Intro"}
    with open("paper.typ") as f:
        assert f.read().split("\n")[1:5] == [
            f"// COMMENT id={added['id']}",
            "//   B (" + added["messages"][0]["date"] + "):",
            "//     Hm.",
            "= Intro",
        ]
    # Front matter is left whole, with threads only below it
    with open("fm.md", "w") as f:
        f.write("---\ntitle: T\n---\n\nText.\n")
    ck("new", "comment", "fm.md", "-l", "5", "-m", "Hm.", "--author", "B")
    with open("fm.md") as f:
        assert f.read().startswith("---\ntitle: T\n---\n\n<!-- COMMENT ")
    # Including with text right below it, and a MyST directive is one block
    with open("fm2.md", "w") as f:
        f.write("---\ntitle: T\n---\nText.\n\n:::{note}\nA.\n\nB.\n:::\n")
    for line in ["4", "9"]:
        ck(
            "new",
            "comment",
            "fm2.md",
            "-l",
            line,
            "-m",
            "Hm.",
            "--author",
            "B",
        )
    with open("fm2.md") as f:
        lines = f.read().split("\n")
    assert lines[3].startswith("<!-- COMMENT ")
    assert lines[9].startswith("<!-- COMMENT ")
    assert lines[13] == ":::{note}"
    # A line is needed, except for a PDF
    for args in [
        ["new", "comment", "main.tex", "-m", "Overall.", "--author", "C"],
        ["new", "comment", "main.tex", "-m", "x", "--highlight", "First"],
        ["new", "comment", "fm.md", "-l", "2", "-m", "x", "--author", "A"],
        ["new", "comment", "main.tex", "-l", "99", "-m", "x", "--author", "A"],
        [
            "new",
            "comment",
            "missing.md",
            "-l",
            "1",
            "-m",
            "x",
            "--author",
            "A",
        ],
    ]:
        res = subprocess.run(["calkit", *args], capture_output=True)
        assert res.returncode != 0, args
    # A highlight's column says which time it appears in its paragraph,
    # counted across lines with spacing ignored
    for name, comment in [
        ("col.tex", "% COMMENT"),
        ("col.md", "<!-- COMMENT"),
        ("col.typ", "// COMMENT"),
    ]:
        with open(name, "w") as f:
            f.write("Intro.\n\nA wake and a\nwake, then a wake.\n")
        added = json.loads(
            ck(
                "new",
                "comment",
                name,
                "-l",
                "4",
                "--column",
                "11",
                "-m",
                "Hm.",
                "--highlight",
                "a wake",
                "--author",
                "B",
                "--json",
            )
        )
        assert added["highlight"] == {"text": "a wake", "occ": 1}, name
        with open(name) as f:
            assert f.read().split("\n")[2].startswith(comment), name
    # In Quarto, among the places on the line a highlight can go, and
    # dropped where it can't, e.g., in code
    # Listing Calkit's filter already, so a comment doesn't add front matter
    with open("col.qmd", "w") as f:
        f.write(
            "---\nfilters:\n  - calkit\n---\n"
            "Use `wake` and wake, or wake.\n\n```\nwake\n```\n"
        )
    added = json.loads(
        ck(
            "new",
            "comment",
            "col.qmd",
            "-l",
            "5",
            "--column",
            "24",
            "-m",
            "Hm.",
            "--highlight",
            "wake",
            "--author",
            "B",
            "--json",
        )
    )
    with open("col.qmd") as f:
        text = f.read()
    assert text.split("\n")[4].startswith("Use `wake` and wake, or [!! wake]")
    line = text.split("\n")[4]
    assert line[added["column"] : added["end_column"]].startswith("[!! wake]")
    assert line[added["end_column"] :] == "."
    added = json.loads(
        ck(
            "new",
            "comment",
            "col.qmd",
            "-l",
            "5",
            "--column",
            "5",
            "-m",
            "Code?",
            "--highlight",
            "wake",
            "--author",
            "B",
            "--json",
        )
    )
    assert added["highlight"] is None
    # A comment on a PDF goes in its review file, made and listed if it's
    # not, and is listed and deleted through the PDF
    os.makedirs("paper")
    with open("paper/manuscript.pdf", "wb") as f:
        f.write(b"%PDF")
    with open("calkit.yaml", "w") as f:
        f.write("name: review\n")
    assert (
        ck(
            "new",
            "comment",
            "paper/manuscript.pdf",
            "--section",
            "major",
            "-m",
            "The data isn't available.",
        )
        == "paper/review.md:3"
    )
    added = json.loads(
        ck(
            "new",
            "comment",
            "paper/manuscript.pdf",
            "--page",
            "3",
            "-l",
            "120",
            "--highlight",
            "Reynolds number",
            "-m",
            "Which length is it based on?",
            "--section",
            "minor",
            "--json",
        )
    )
    assert (added["id"], added["page"], added["pdf_line"]) == ("2", 3, 120)
    assert (added["number"], added["section"]) == (1, "Minor comments")
    with open("paper/review.md") as f:
        assert f.read() == (
            "## Major comments\n\n1. The data isn't available.\n\n"
            "## Minor comments\n\n"
            '1. Page 3, line 120 ("Reynolds number"): Which length is it based on?\n'
        )
    listed = json.loads(
        ck("list", "comments", "paper/manuscript.pdf", "--json")
    )
    assert [c["id"] for c in listed] == ["1", "2"]
    ck("delete", "comment", "paper/manuscript.pdf", "--id", "1")
    with open("paper/review.md") as f:
        assert f.read() == (
            "## Major comments\n\n## Minor comments\n\n"
            '1. Page 3, line 120 ("Reynolds number"): Which length is it based on?\n'
        )
    with open("calkit.yaml") as f:
        assert "    reviews:\n      - path: paper/review.md" in f.read()
    res = subprocess.run(
        ["calkit", "delete", "comment", "paper/manuscript.pdf", "--id", "x"],
        capture_output=True,
    )
    assert res.returncode != 0
    # Where on the page needs the page, rather than being dropped
    for args in [["-l", "5"], ["--highlight", "Reynolds"]]:
        res = subprocess.run(
            ["calkit", "new", "comment", "paper/manuscript.pdf", "-m", "A"]
            + args,
            capture_output=True,
        )
        assert res.returncode != 0, args


def test_new_release_kit(kit_project):
    import calkit.kits

    # Uncommitted changes are refused, as 'new kit' does, since a calkit
    # records the commit it came from
    with open(".dvcignore", "a") as f:
        f.write("something\n")
    res = runner.invoke(
        app,
        [
            "new",
            "release",
            "-n",
            "v0",
            "--internal",
            "--no-push",
            "--kit",
            "figures/fig.svg",
        ],
    )
    assert res.exit_code != 0
    assert "Uncommitted changes" in res.stdout + res.stderr
    subprocess.check_call(["git", "checkout", "--", ".dvcignore"])
    # A release can carry a calkit, but not of the whole project, and not
    # with --pipeline as well
    res = runner.invoke(
        app,
        [
            "new",
            "release",
            "-n",
            "v1",
            "--internal",
            "--no-push",
            "--kit",
            "figures/fig.svg",
        ],
    )
    assert res.exit_code == 0, res.stdout
    stored = [
        os.path.join(".calkit/releases/v1", f)
        for f in os.listdir(".calkit/releases/v1")
        if f.endswith(".svg")
    ]
    assert len(stored) == 1
    kit = calkit.kits.read(stored[0])
    assert kit is not None
    assert kit.artifact_unchanged
    for args in [
        ["--kit", "."],
        ["--kit", "--pipeline", "figures/fig.svg"],
        ["--kit", "data/raw.csv"],
        ["--kit", "figures"],
        ["--kit", "figures/missing.png"],
    ]:
        res = runner.invoke(
            app,
            ["new", "release", "-n", "v2", "--internal", "--no-push", *args],
        )
        assert res.exit_code != 0


def test_new_kit(kit_project, monkeypatch, tmp_path):
    import hashlib

    import calkit.kits

    remote = tmp_path / "remote.git"
    subprocess.check_call(["git", "init", "-q", "--bare", str(remote)])
    subprocess.check_call(["git", "remote", "set-url", "origin", str(remote)])
    head_sha = git.Repo().head.commit.hexsha
    # Written beside where it's run, leaving the original alone
    res = runner.invoke(app, ["new", "kit", "figures/fig.png"])
    assert res.exit_code == 0, res.stdout
    assert "Wrote fig.calkit.png (calkit:" in res.stdout
    kit = calkit.kits.read("fig.calkit.png")
    assert kit is not None
    assert kit.manifest.source.up_to_date
    assert calkit.kits.read("figures/fig.png") is None
    # It's recorded as a tag at its commit, pushed with that commit, without
    # changing the project's files
    assert "Recorded as tag kit/figures/fig.png/" in res.stdout
    records = calkit.kits.get_records()
    assert len(records) == 1
    assert records[0]["artifact_path"] == "figures/fig.png"
    assert records[0]["commit_sha"] == head_sha
    assert records[0]["calkit_sha256"] == hashlib.sha256(kit.kit).hexdigest()
    tag_name = records[0]["name"]
    assert git.Repo().commit(tag_name).hexsha == head_sha
    assert not git.Repo().is_dirty()
    remote_tags = subprocess.check_output(
        ["git", "ls-remote", "--tags", str(remote)], text=True
    )
    assert f"refs/tags/{tag_name}" in remote_tags
    res = runner.invoke(app, ["new", "kit", "figures/fig.svg", "--no-record"])
    assert res.exit_code == 0, res.stdout
    assert len(calkit.kits.get_records()) == 1
    # Changes elsewhere in the project, even to calkit.yaml, don't stop a
    # calkit being created and recorded, but changes to what's in it do
    ck_info = calkit.load_calkit_info()
    ck_info["title"] = "New title"
    ck_info["pipeline"]["stages"]["other"] = {
        "kind": "command",
        "environment": "_system",
        "command": "echo hi > other.txt",
        "outputs": ["other.txt"],
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    with open("notes.md", "w") as f:
        f.write("Notes\n")
    subprocess.check_call(["git", "add", "notes.md"])
    res = runner.invoke(app, ["new", "kit", "figures/fig.svg"])
    assert res.exit_code == 0, res.stdout
    assert "Recorded as tag kit/figures/fig.svg/" in res.stdout
    kit = calkit.kits.read("fig.calkit.svg")
    assert kit is not None
    assert kit.manifest.source.uncommitted_paths == []
    with open(".dvcignore", "a") as f:
        f.write("# changed\n")
    res = runner.invoke(app, ["new", "kit", "figures/fig.svg"])
    assert res.exit_code != 0
    assert "Uncommitted changes: .dvcignore" in res.stdout + str(res.stderr)
    subprocess.check_call(
        ["git", "checkout", "calkit.yaml", "dvc.yaml", ".dvcignore"]
    )
    subprocess.check_call(["git", "rm", "-q", "--cached", "notes.md"])
    # Data that doesn't fit is left out and reported
    res = runner.invoke(
        app,
        [
            "new",
            "kit",
            "figures/fig.pdf",
            "-o",
            "small.pdf",
            "--max-size",
            "1KB",
        ],
    )
    assert res.exit_code == 0, res.stdout
    assert "Left out 4 files" in res.stdout
    res = runner.invoke(
        app, ["new", "kit", "figures/fig.pdf", "--max-size", "big"]
    )
    assert res.exit_code != 0
    assert "Invalid size" in res.stdout + str(res.stderr)
    # An out-of-date pipeline needs --force, and the calkit says so
    with open("data/raw.csv", "a") as f:
        f.write("1,1\n")
    args = ["new", "kit", "figures/fig.png", "-o", "a.png"]
    res = runner.invoke(app, args)
    assert res.exit_code != 0
    assert "Out of date: make" in res.stdout + str(res.stderr)
    res = runner.invoke(app, [*args, "--force"])
    assert res.exit_code == 0, res.stdout
    kit = calkit.kits.read("a.png")
    assert kit is not None
    assert not kit.manifest.source.up_to_date
    assert "isn't recorded" in res.stdout + str(res.stderr)
    # Only the calkits created normally are recorded
    paths = [r["artifact_path"] for r in calkit.kits.get_records()]
    assert sorted(paths) == [
        "figures/fig.pdf",
        "figures/fig.png",
        "figures/fig.svg",
    ]
    subprocess.check_call(["dvc", "checkout", "-q", "--force", "data/raw.csv"])
    # Copied to the clipboard as a file
    copied = []
    monkeypatch.setattr(
        "calkit.kits.copy_to_clipboard", lambda path: copied.append(path)
    )
    res = runner.invoke(
        app, ["new", "kit", "figures/fig.svg", "--to-clipboard"]
    )
    assert res.exit_code == 0, res.stdout
    assert "Couldn't record" not in res.stdout + str(res.stderr)
    assert "Recorded as tag kit/figures/fig.svg/" in res.stdout
    assert copied == ["fig.calkit.svg"]
    assert "Copied fig.calkit.svg to clipboard" in res.stdout
    # Modifying the DVC-tracked artifact itself marks it uncommitted so
    # --force leaves it unrecorded
    with open("figures/fig.png", "ab") as f:
        f.write(b"x")
    res = runner.invoke(
        app, ["new", "kit", "figures/fig.png", "-o", "mod.png", "--force"]
    )
    assert res.exit_code == 0, res.stdout
    mod_kit = calkit.kits.read("mod.png")
    assert mod_kit is not None
    assert "figures/fig.png" in mod_kit.manifest.source.uncommitted_paths
    assert "isn't recorded" in res.stdout + str(res.stderr)
    subprocess.check_call(
        ["dvc", "checkout", "-q", "--force", "figures/fig.png"]
    )
    # Only what a stage makes can carry a calkit
    res = runner.invoke(app, ["new", "kit", "scripts/make.py"])
    assert res.exit_code != 0
    assert "No pipeline stage makes" in res.stdout + str(res.stderr)


def test_new_subproject(tmp_dir):
    def new_subproject(*args: str):
        return runner.invoke(app, ["new", "subproject", *args])

    repo = git.Repo.init()
    repo.git.config(["user.email", "test@example.com"])
    repo.git.config(["user.name", "Calkit Test"])
    with open("calkit.yaml", "w") as f:
        f.write("name: parent\ntitle: Parent\n")
    os.makedirs("existing")
    with open(os.path.join("existing", "calkit.yaml"), "w") as f:
        f.write("# Kept as written\nname: keep-me\ntitle: Kept\n")
    repo.git.add(["-A"])
    repo.git.commit(["-m", "Start"])
    # A new folder gets a calkit.yaml named for it, and is listed and
    # committed, with nothing else
    res = new_subproject("studies/sub_1/")
    assert res.exit_code == 0, res.output
    sub_info = calkit.load_calkit_info(wdir="studies/sub_1")
    assert sub_info["name"] == "sub-1"
    assert sub_info["title"] == "Sub 1"
    assert "hub" not in sub_info
    with open("studies/sub_1/calkit.yaml") as f:
        assert f.readline().startswith("# yaml-language-server")
    assert calkit.load_calkit_info()["subprojects"] == [
        {"path": "studies/sub_1"}
    ]
    assert repo.head.commit.message.strip() == "Add subproject studies/sub_1"
    assert not repo.is_dirty(untracked_files=True)
    # Listing it twice, or a folder outside the project, is refused
    for path in ["studies/sub_1", "../outside", "."]:
        res = new_subproject(path)
        assert res.exit_code != 0, path
    # A folder that already holds a project keeps its calkit.yaml, apart
    # from what's given, and the description goes in the listing too
    res = new_subproject("existing", "-d", "Already here", "--no-commit")
    assert res.exit_code == 0, res.output
    with open(os.path.join("existing", "calkit.yaml")) as f:
        text = f.read()
    assert "# Kept as written" in text
    sub_info = calkit.load_calkit_info(wdir="existing")
    assert sub_info["name"] == "keep-me"
    assert sub_info["description"] == "Already here"
    assert calkit.load_calkit_info()["subprojects"][-1] == {
        "path": "existing",
        "description": "Already here",
    }
    assert repo.head.commit.message.strip() == "Add subproject studies/sub_1"
    assert repo.is_dirty()
    # Run outside a project, there's nothing to add it to
    os.chdir("studies")
    res = new_subproject("other")
    assert res.exit_code != 0
    assert "No calkit.yaml here" in res.output
    # From a project in a folder of the repo, its files are committed, and
    # a name too short for a hub has to be given
    repo.git.commit(["-am", "Keep existing"])
    os.chdir("sub_1")
    res = new_subproject("ab")
    assert res.exit_code != 0
    assert "--name" in res.output
    assert not os.path.exists("ab")
    res = new_subproject("ab", "--name", "abc")
    assert res.exit_code == 0, res.output
    assert repo.head.commit.message.strip() == "Add subproject ab"
    assert sorted(
        repo.git.show("--name-only", "--format=", "HEAD").split()
    ) == ["studies/sub_1/ab/calkit.yaml", "studies/sub_1/calkit.yaml"]
    assert not repo.is_dirty(untracked_files=True)
