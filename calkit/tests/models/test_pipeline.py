"""Tests for ``calkit.models.pipeline``."""

import base64
import datetime
import json
import os
import re
import subprocess
import sys

import pytest
from pydantic import ValidationError

from calkit.models.io import PathOutput
from calkit.models.pipeline import (
    GimpExportStage,
    GoogleDocsExportStage,
    GoogleDrawingsExportStage,
    GoogleSheetsExportStage,
    GoogleSlidesExportStage,
    InkscapeExportStage,
    JsonToLatexStage,
    JuliaCommandStage,
    JuliaScriptStage,
    JupyterNotebookStage,
    LatexStage,
    ManualStepStage,
    MapPathsStage,
    MarimoHtmlWasmStage,
    MarkdownStage,
    MatlabCommandStage,
    MatlabScriptStage,
    MermaidExportStage,
    MystStage,
    NotebookCellOutput,
    Pipeline,
    PptxExportStage,
    PythonScriptStage,
    QuartoStage,
    ReferencesCheckStage,
    ShellScriptStage,
    StageIteration,
    TypstStage,
    WordToPdfStage,
    quote_arg,
    quote_literal_arg,
)


def test_pythonscriptstage():
    s = PythonScriptStage.model_validate(
        dict(
            name="something",
            kind="python-script",
            script_path="scripts/my-script.py",
            environment="py1",
            inputs=["data/raw.csv"],
            outputs=[
                "data/processed.csv",
                dict(path="data/something.csv", storage="git"),
            ],
        )
    )
    sd = s.to_dvc()
    assert sd["cmd"] == (
        "calkit xenv -n py1 --no-check -- python scripts/my-script.py"
    )
    assert "scripts/my-script.py" in sd["deps"]
    s.always_run = True
    sd = s.to_dvc()
    assert sd["always_changed"]
    assert sd["outs"][0] == "data/processed.csv"
    assert sd["outs"][1] == {
        "data/something.csv": dict(cache=False, persist=False)
    }


def test_pythonscriptstage_inline_environment(tmp_dir):
    # No environment, or a null one, runs the script's own with uv
    for extra in [{}, {"environment": None}]:
        s = PythonScriptStage.model_validate(
            dict(
                name="plot",
                kind="python-script",
                script_path="scripts/plot.py",
                args=["--n 3", "a b"],
                inputs=["data.csv"],
            )
            | extra
        )
        assert s.environment == "_inline"
        assert "environment" not in s.to_ck_dict()
        sd = s.to_dvc()
        assert sd["cmd"] == (
            'uv run --locked --script scripts/plot.py --n 3 "a b"'
        )
        assert sd["deps"] == [
            "scripts/plot.py",
            "scripts/plot.py.lock",
            "data.csv",
        ]
    # The .python-version uv picks the interpreter with, nearest first, up
    # to the project, as seen from the stage's wdir
    os.makedirs("sub/scripts")
    for pv_dirs, wdir, expected in [
        ([], None, None),
        ([""], None, ".python-version"),
        ([""], "sub", "../.python-version"),
        (["", "sub/scripts"], "sub", "scripts/.python-version"),
    ]:
        for d in pv_dirs:
            with open(os.path.join(d, ".python-version"), "w") as f:
                f.write("3.12\n")
        s = PythonScriptStage(
            name="plot", script_path="scripts/plot.py", wdir=wdir
        )
        s.preprocess(None, is_output=lambda p: False)
        deps = s.to_dvc()["deps"]
        assert (expected in deps) is (expected is not None)
        assert len(deps) == 2 + (expected is not None)
    # A script another stage makes has no lock until that runs
    with pytest.raises(ValueError, match="which another stage makes"):
        s.preprocess(None, is_output=lambda p: p == "sub/scripts/plot.py")
    # Nothing runs setup commands for it
    pipeline = Pipeline.model_validate(
        dict(
            stages=dict(
                plot=dict(
                    kind="python-script",
                    script_path="scripts/plot.py",
                    setup=["echo hi"],
                )
            )
        )
    )
    with pytest.raises(ValueError, match="the environment its script"):
        pipeline.set_stage_scheduler_options(environments={})
    # Nor submits it as a job
    pipeline = Pipeline.model_validate(
        dict(
            stages=dict(
                plot=dict(
                    kind="python-script",
                    script_path="scripts/plot.py",
                    scheduler=dict(options=["--time=1:00"]),
                )
            )
        )
    )
    with pytest.raises(ValueError, match="'scheduler' options"):
        pipeline.set_stage_scheduler_options(environments={})
    # Null is allowed by the published schema, which doesn't show the
    # internal default
    schema = PythonScriptStage.model_json_schema()["properties"]["environment"]
    assert {"type": "null"} in schema["anyOf"]
    assert "default" not in schema
    # An environment named is used as before
    s = PythonScriptStage(
        name="plot", script_path="scripts/plot.py", environment="py1"
    )
    assert s.to_dvc()["deps"] == ["scripts/plot.py"]


def test_quote_arg():
    # One argument with a space is quoted for both cmd.exe and POSIX shells
    assert quote_arg("2026-06-09 12:00:00") == '"2026-06-09 12:00:00"'
    assert quote_arg(r"C:\My Data\\") == r'"C:\My Data\\\\"'
    # Args that compiled to these before keep doing so
    assert quote_arg("--model={var}") == "--model={var}"
    assert quote_arg("$HOME") == "$HOME"
    assert quote_arg("") == ""
    assert quote_arg('--date="{date}"') == '--date="{date}"'
    assert quote_arg("'a b'") == "'a b'"
    assert quote_arg("--theta {theta}") == "--theta {theta}"
    # Each stage kind with script args passes them through it
    s = PythonScriptStage(
        name="sample",
        environment="py1",
        script_path="scripts/x.py",
        args=["--before", "2026-06-09 12:00:00", "--theta 5"],
    )
    assert s.to_dvc()["cmd"] == (
        "calkit xenv -n py1 --no-check -- python scripts/x.py "
        '--before "2026-06-09 12:00:00" --theta 5'
    )
    s = ShellScriptStage(
        name="sample",
        kind="shell-script",
        environment="_system",
        script_path="scripts/x.sh",
        args=["a b"],
    )
    assert s.to_dvc()["cmd"].endswith('scripts/x.sh "a b"')


def test_wordtopdfstage():
    s = WordToPdfStage(
        name="none",
        word_doc_path="my word doc.docx",
    )
    sd = s.to_dvc()
    assert sd["cmd"] == (
        'calkit office word-to-pdf "my word doc.docx" -o "my word doc.pdf"'
    )


def test_google_export_stages():
    url = "https://docs.google.com/presentation/d/1AbCdEfGhIjKlMnOpQrStUv/edit"
    s = GoogleSlidesExportStage(
        name="export-poster",
        url=url,
        inputs=["figures/rates.png", "data/rates.csv"],
        outputs=["poster/poster.pdf", "poster/poster.pptx"],
    )
    sd = s.to_dvc()
    # Only the images among its inputs are put in it, and the rest may hold
    # values or tables it shows
    assert sd["cmd"] == (
        f"calkit export google-slides {url} -o poster/poster.pdf "
        "-o poster/poster.pptx --figure figures/rates.png "
        "--input data/rates.csv"
    )
    # Editing the presentation or an input puts it out of date
    assert sd["deps"] == [
        "figures/rates.png",
        "data/rates.csv",
        ".calkit/google/1AbCdEfGhIjKlMnOpQrStUv.json",
    ]
    # Outputs are kept while it runs, so an unchanged export can be kept,
    # and what it shows is recorded in Git
    components_path = ".calkit/google/1AbCdEfGhIjKlMnOpQrStUv-components.json"
    assert sd["outs"] == [
        {"poster/poster.pdf": {"persist": True}},
        {"poster/poster.pptx": {"persist": True}},
        {components_path: {"cache": False, "persist": True}},
    ]
    s2 = GoogleSlidesExportStage(
        url=url, outputs=[{"path": "poster.pdf", "storage": "git"}]
    )
    assert s2.dvc_outs[0] == {"poster.pdf": {"cache": False, "persist": True}}
    assert s.to_ck_dict() == {
        "kind": "google-slides-export",
        "name": "export-poster",
        "url": url,
        "inputs": ["figures/rates.png", "data/rates.csv"],
        "outputs": ["poster/poster.pdf", "poster/poster.pptx"],
    }
    # Run from a wdir, it still records the edit under the project
    s = GoogleSlidesExportStage(url=url, outputs=["poster.pdf"], wdir="poster")
    edit_time_path = "../.calkit/google/1AbCdEfGhIjKlMnOpQrStUv.json"
    assert s.dvc_deps == [edit_time_path]
    assert s.dvc_cmd.endswith(
        f"--edit-time-path {edit_time_path} --components-path "
        "../.calkit/google/1AbCdEfGhIjKlMnOpQrStUv-components.json"
    )
    # Slides exported as figures are outputs with their slides
    s = GoogleSlidesExportStage(
        name="export-figures",
        url=url,
        inputs=["figures/rates.png"],
        outputs=[
            {"path": "figures/setup.pdf", "slide": "g2c3_0_12"},
            {"path": "figures/setup.png", "slide": "p"},
        ],
    )
    sd = s.to_dvc()
    # Only exporting slides, it doesn't record what the presentation shows,
    # so other stages exporting slides of it, or all of it, can
    assert sd["outs"] == [
        {"figures/setup.pdf": {"cache": True, "persist": True}},
        {"figures/setup.png": {"cache": True, "persist": True}},
    ]
    assert sd["cmd"] == (
        f"calkit export google-slides {url} --slide figures/setup.pdf=g2c3_0_12 "
        "--slide figures/setup.png=p --figure figures/rates.png"
    )
    # A drawing, document, or spreadsheet is only exported, and records no
    # components
    drawing_url = (
        "https://docs.google.com/drawings/d/1DrAwInGiDdDdDdDdDdDdD/edit"
    )
    s = GoogleDrawingsExportStage(
        url=drawing_url,
        inputs=["figures/rates.png"],
        outputs=["docs/img/overview.png", "docs/img/overview.svg"],
    )
    assert s.dvc_cmd == (
        f"calkit export google-drawings {drawing_url} -o docs/img/overview.png "
        "-o docs/img/overview.svg"
    )
    assert s.dvc_deps == [
        "figures/rates.png",
        ".calkit/google/1DrAwInGiDdDdDdDdDdDdD.json",
    ]
    assert len(s.dvc_outs) == 2
    sheet_url = (
        "https://docs.google.com/spreadsheets/d/1ShEeTsSsSsSsSsSsSsSsS/edit"
    )
    assert GoogleSheetsExportStage(url=sheet_url, outputs=["data/cases.csv"])
    doc_url = "https://docs.google.com/document/d/1DoCuMeNtTtTtTtTtTtTtT/edit"
    assert GoogleDocsExportStage(url=doc_url, outputs=["notes.md"])
    # Each kind takes only its own app's files, and only a presentation's
    # outputs can be slides
    for cls, kwargs, match in [
        (GoogleDrawingsExportStage, dict(url=url), "'google-slides-export'"),
        (
            GoogleSlidesExportStage,
            dict(url=drawing_url, outputs=["d.png"]),
            "Google Drawings URL, so it's exported by a "
            "'google-drawings-export'",
        ),
        (
            GoogleDrawingsExportStage,
            dict(url=drawing_url, outputs=[{"path": "f.png", "slide": "p"}]),
            "valid string",
        ),
        (GoogleDocsExportStage, dict(url=doc_url, outputs=["d.png"]), "can't"),
    ]:
        with pytest.raises(ValidationError, match=match):
            cls(**({"outputs": ["p.pdf"]} | kwargs))
    for kwargs, match in [
        (dict(url="https://example.com"), "Not a Google Slides"),
        (dict(outputs=[{"path": "f.svg", "slide": "p"}]), ".pdf or .png"),
        (
            dict(inputs=["f.png"], outputs=[{"path": "f.png", "slide": "p"}]),
            "both put in",
        ),
        (dict(outputs=[]), "needs an output"),
        (dict(outputs=["p.docx"]), "outputs must be .pdf, .pptx"),
    ]:
        with pytest.raises(ValidationError, match=match):
            GoogleSlidesExportStage(
                **({"url": url, "outputs": ["p.pdf"]} | kwargs)
            )
    # The command names the file by its plain URL, however it was copied,
    # and quotes paths so cmd.exe reads them too
    s = GoogleSlidesExportStage(
        url=f"{url}?usp=sharing", outputs=["my talk.pdf"]
    )
    assert s.dvc_cmd.startswith(
        f'calkit export google-slides {url} -o "my talk.pdf"'
    )
    # Only one stage may export a presentation whole, since it records what
    # the presentation shows, but others may export figures from its slides
    slide = {"path": "f.png", "slide": "p"}
    stages = {
        "a": {
            "kind": "google-slides-export",
            "url": url,
            "outputs": ["a.pdf"],
        },
        "b": {"kind": "google-slides-export", "url": url, "outputs": [slide]},
    }
    Pipeline.model_validate({"stages": stages})
    stages["c"] = stages["a"] | {"outputs": ["c.pdf", slide]}
    with pytest.raises(ValidationError, match="'a' and 'c' both export"):
        Pipeline.model_validate({"stages": stages})


def test_manualstage():
    s = ManualStepStage(
        message="In Photoshop, export figures/wake.png",
        inputs=["figures/src/wake diagram.psd", "fonts/brand.otf"],
        outputs=[
            "figures/wake.png",
            {"path": "paper/wake.png", "storage": "git"},
        ],
    )
    sd = s.to_dvc()
    # What the person writes is checked
    assert sd["cmd"] == (
        "calkit manual-step --message 'In Photoshop, export "
        "figures/wake.png' --output figures/wake.png --output paper/wake.png"
    )
    assert sd["deps"] == ["figures/src/wake diagram.psd", "fonts/brand.otf"]
    # Outputs are kept while it runs, since the person replaces them
    assert sd["outs"] == [
        {"figures/wake.png": {"persist": True}},
        {"paper/wake.png": {"cache": False, "persist": True}},
    ]
    assert s.environment == "_system"
    # A file it opens is opened with the app named, since the default app
    # for it differs between machines
    s = ManualStepStage(
        message="Export figures/wake.png",
        open={"app": "Inkscape", "path": "figures/src/wake diagram.svg"},
    )
    assert s.to_dvc()["cmd"] == (
        "calkit manual-step --message 'Export figures/wake.png' --app "
        "Inkscape --open 'figures/src/wake diagram.svg'"
    )
    s = ManualStepStage(message="Count fish", open={"app": "FishCounter"})
    assert s.to_dvc()["cmd"].endswith("--app FishCounter")
    with pytest.raises(ValidationError, match="app"):
        ManualStepStage(message="Export it", open={"path": "wake.svg"})


def test_appexportstage(tmp_path):
    s = InkscapeExportStage(
        source_path="figures/src/setup.svg",
        outputs=[{"path": "paper/setup.png", "storage": "git"}],
        dpi=150,
    )
    sd = s.to_dvc()
    # The command names the app it needs
    assert sd["cmd"] == (
        "calkit export inkscape figures/src/setup.svg -o paper/setup.png "
        "--dpi 150"
    )
    assert sd["deps"] == ["figures/src/setup.svg"]
    assert sd["outs"] == [
        {"paper/setup.png": {"cache": False, "persist": False}}
    ]
    s = GimpExportStage(
        source_path="figures/src/photo.xcf", outputs=["paper/photo.tif"]
    )
    assert s.to_dvc()["cmd"] == (
        "calkit export gimp figures/src/photo.xcf -o paper/photo.tif"
    )
    # Quoted for cmd.exe too, which DVC runs commands with on Windows
    gimp_stage = GimpExportStage(
        source_path="my photo.xcf", outputs=["my photo.png"]
    )
    assert gimp_stage.dvc_cmd == (
        'calkit export gimp "my photo.xcf" -o "my photo.png"'
    )
    s = InkscapeExportStage(source_path="a b.svg", outputs=["a b.pdf"])
    assert s.dvc_cmd == 'calkit export inkscape "a b.svg" -o "a b.pdf"'
    # One cmd.exe can't be given unchanged is still quoted for sh
    s = InkscapeExportStage(source_path="cost-$5.svg", outputs=["c.pdf"])
    assert s.dvc_cmd == "calkit export inkscape 'cost-$5.svg' -o c.pdf"
    slide = PptxExportStage.model_validate(
        dict(
            source_path="figures/src/lab setup.pptx",
            outputs=[{"path": "paper/setup.pdf", "slide": 2}],
        )
    )
    assert slide.to_dvc()["cmd"] == (
        'calkit export pptx "figures/src/lab setup.pptx" -o 2=paper/setup.pdf'
    )
    # A file per slide, each its own output, a PDF of several, and the
    # environment that says which app exports them
    slides = PptxExportStage.model_validate(
        dict(
            source_path="setup.pptx",
            outputs=[
                {"path": "figs/panel a.png", "slide": 5, "storage": "git"},
                {"path": "figs/b.png", "slide": 3},
                {"path": "figs/both.pdf", "slide": [7, 3, 7]},
            ],
            dpi=150,
            trim=False,
            environment="libreoffice",
        )
    )
    sd = slides.to_dvc()
    assert sd["cmd"] == (
        'calkit export pptx setup.pptx -o "5=figs/panel a.png" '
        "-o 3=figs/b.png -o 7,3=figs/both.pdf --dpi 150 --no-trim "
        "--env libreoffice"
    )
    assert sd["outs"] == [
        {"figs/panel a.png": {"cache": False, "persist": False}},
        {"figs/b.png": {"cache": True, "persist": False}},
        {"figs/both.pdf": {"cache": True, "persist": False}},
    ]
    # Every slide into one PDF
    deck = PptxExportStage(source_path="talk.pptx", outputs=["talk.pdf"])
    assert deck.to_dvc()["cmd"] == "calkit export pptx talk.pptx -o talk.pdf"
    # What its shapes are linked to are inputs, where they're kept, and are
    # named from the project wherever it runs
    import shutil

    (tmp_path / "talk").mkdir()
    shutil.copy(
        os.path.join(
            os.path.dirname(__file__),
            "..",
            "..",
            "..",
            "test",
            "components.pptx",
        ),
        tmp_path / "talk" / "talk.pptx",
    )
    (tmp_path / "figures").mkdir()
    (tmp_path / "figures" / "plot.png").write_bytes(b"")
    (tmp_path / "results.dvc").write_text("")
    deck = PptxExportStage(
        source_path="talk.pptx", outputs=["talk.pdf"], wdir="talk"
    )
    deck.preprocess(str(tmp_path), is_output=lambda p: False)
    assert deck.to_dvc()["deps"] == [
        "talk.pptx",
        "../figures/plot.png",
        "../results",
    ]
    assert deck.to_dvc()["cmd"] == (
        "calkit export pptx talk.pptx -o talk.pdf --project-dir .."
    )
    # One neither kept nor made by a stage is left for the export to report
    (tmp_path / "results.dvc").unlink()
    deck.preprocess(
        str(tmp_path), is_output=lambda p: p == "results/cases.csv"
    )
    assert deck.to_dvc()["deps"] == [
        "talk.pptx",
        "../figures/plot.png",
        "../results/cases.csv",
    ]
    # The command reads a system environment itself, so it's only run
    # through it when there's another machine to reach, setup to run, or a
    # lock to check
    import calkit.pipeline

    envs = {
        "libreoffice": {"kind": "system", "requirements": ["libreoffice"]},
        "lab": {
            "kind": "system",
            "host": "lab",
            "requirements": ["powerpoint"],
        },
        "prep": {
            "kind": "system",
            "requirements": ["libreoffice"],
            "default_setup": ["echo hi"],
        },
        "pinned": {
            "kind": "system",
            "requirements": ["libreoffice"],
            "lock": ["os"],
        },
    }
    stages = {
        name: {
            "kind": "pptx-export",
            "source_path": "setup.pptx",
            "outputs": ["setup.pdf"],
            "environment": name,
        }
        for name in envs
    }
    cmds = {
        name: stage["cmd"]
        for name, stage in calkit.pipeline.to_dvc(
            ck_info={"environments": envs, "pipeline": {"stages": stages}}
        ).items()
    }
    assert cmds["libreoffice"] == (
        "calkit export pptx setup.pptx -o setup.pdf --env libreoffice"
    )
    for name in ["lab", "prep", "pinned"]:
        assert cmds[name].startswith(f"calkit xenv -n {name} --no-check ")
        assert cmds[name].endswith(
            f"-- calkit export pptx setup.pptx -o setup.pdf --env {name}"
        )
    # A diagram is drawn in its environment, which with its config is an
    # input
    diagram = MermaidExportStage(
        source_path="figs/flow.mmd",
        outputs=["figs/flow.pdf"],
        environment="mermaid",
        config_path="figs/mermaid.json",
    )
    sd = diagram.to_dvc()
    assert sd["cmd"] == (
        "calkit export mermaid figs/flow.mmd -o figs/flow.pdf --env mermaid "
        "--config figs/mermaid.json"
    )
    assert sd["deps"] == ["figs/flow.mmd", "figs/mermaid.json"]
    # Quoted for cmd.exe too, and dispatched to another machine, where it
    # draws in the inner environment
    remote = Pipeline.model_validate(
        {
            "stages": {
                "diagram": {
                    "kind": "mermaid-export",
                    "source_path": "figs/my flow.mmd",
                    "outputs": ["figs/flow.png"],
                    "environment": "cluster:mermaid",
                }
            }
        }
    )
    remote.set_stage_scheduler_options(
        {
            "cluster": {"kind": "system", "host": "box.example.org"},
            "mermaid": {"kind": "npm", "path": "package.json"},
        }
    )
    assert remote.stages["diagram"].dvc_cmd == (
        "calkit xenv -n cluster --no-check -- calkit export mermaid "
        '"figs/my flow.mmd" -o figs/flow.png --env mermaid'
    )
    # What an app doesn't export from, or to, is refused, as is a stage
    # with other than one output
    for model, bad, error in [
        (InkscapeExportStage, dict(source_path="a.psd"), "from an SVG"),
        (InkscapeExportStage, dict(outputs=["a.jpg"]), "not 'a.jpg'"),
        (InkscapeExportStage, dict(outputs=[]), "needs an output"),
        (InkscapeExportStage, dict(outputs=None), "needs an output"),
        (InkscapeExportStage, dict(outputs=["a.png", "b.png"]), "at most 1"),
        (GimpExportStage, dict(source_path="a.svg"), "from an XCF"),
        (
            MermaidExportStage,
            dict(source_path="a.svg", environment="m"),
            "from a .mmd",
        ),
        (
            MermaidExportStage,
            dict(source_path="a.mmd", outputs=["a.jpg"], environment="m"),
            "not 'a.jpg'",
        ),
        (GimpExportStage, dict(source_path="a.xcf", dpi=72), "dpi"),
        (PptxExportStage, dict(source_path="a.key"), "PowerPoint file"),
        (
            PptxExportStage,
            dict(
                source_path="a.pptx", outputs=[{"path": "a.pdf", "slide": 0}]
            ),
            "numbered from 1",
        ),
        (
            PptxExportStage,
            dict(
                source_path="a.pptx",
                outputs=[{"path": "a.png", "slide": [1, 2]}],
            ),
            "'a.png' can show one slide",
        ),
        (PptxExportStage, dict(source_path="a.pptx"), "can show one slide"),
        (
            PptxExportStage,
            dict(source_path="a.pptx", outputs=[]),
            "needs an output",
        ),
    ]:
        with pytest.raises(ValidationError, match=error):
            model(**{"source_path": "a.svg", "outputs": ["a.png"], **bad})
    # The output is never implied, since nothing else says what format,
    # including for an iterated stage, whose paths are templates
    iterated = dict(
        kind="inkscape-export",
        source_path="{name}.svg",
        iterate_over=[dict(arg_name="name", values=["figs/a", "b"])],
    )
    with pytest.raises(ValidationError, match="needs an output"):
        Pipeline.model_validate(dict(stages={"svg2pdf": iterated}))
    pipeline = Pipeline.model_validate(
        dict(stages={"svg2pdf": iterated | dict(outputs=["{name}.pdf"])})
    )
    assert pipeline.stages["svg2pdf"].dvc_outs == ["{name}.pdf"]
    assert pipeline.stages["svg2pdf"].dvc_cmd == (
        'calkit export inkscape "{name}.svg" -o "{name}.pdf"'
    )


def test_latexstage(tmp_path):
    s = LatexStage(
        name="something", environment="tex", target_path="my-paper.tex"
    )
    assert s.dvc_cmd.startswith("calkit latex build")
    assert " -e tex " in s.dvc_cmd
    assert " --verbose " not in s.dvc_cmd
    s.verbose = True
    assert " --verbose " in s.dvc_cmd
    assert "my-paper.tex" in s.dvc_deps
    assert "my-paper.pdf" in s.dvc_outs
    s = LatexStage(
        name="something",
        environment="tex",
        target_path="my-paper.tex",
        latexmkrc_path="test/latexmkrc",
    )
    assert "test/latexmkrc" in s.dvc_deps
    assert "-r test/latexmkrc" in s.dvc_cmd
    # Test with pdf_storage set to "git"
    s = LatexStage(
        name="something",
        environment="tex",
        target_path="my-paper.tex",
        pdf_storage="git",
    )
    assert s.dvc_outs == [{"my-paper.pdf": {"cache": False}}]
    # Test we don't change the user's preference if they put the PDF as an
    # output
    s = LatexStage(
        name="something",
        environment="tex",
        target_path="my-paper.tex",
        pdf_storage="git",
        outputs=["my-paper.pdf"],
    )
    assert s.dvc_outs == ["my-paper.pdf"]
    # With no output_dir, the PDF sits next to the source
    s = LatexStage(
        name="something",
        environment="tex",
        target_path="paper/my-paper.tex",
    )
    assert s.pdf_path == "paper/my-paper.pdf"
    assert "paper/my-paper.pdf" in s.dvc_outs
    # output_dir is relative to the project root (like every other Calkit path
    # field), so the PDF lands in <output_dir>/<stem>.pdf
    s = LatexStage(
        name="something",
        environment="tex",
        target_path="paper/my-paper.tex",
        output_dir="paper/build",
    )
    assert s.pdf_path == "paper/build/my-paper.pdf"
    assert "paper/build/my-paper.pdf" in s.dvc_outs
    # The source path's .pdf is not assumed when output_dir is set
    assert "paper/my-paper.pdf" not in s.dvc_outs
    # output_dir is respected for git-stored PDFs too
    s = LatexStage(
        name="something",
        environment="tex",
        target_path="paper/my-paper.tex",
        output_dir="paper/build",
        pdf_storage="git",
    )
    assert s.dvc_outs == [{"paper/build/my-paper.pdf": {"cache": False}}]
    # A trailing-slash / redundant "." segment normalizes cleanly
    s = LatexStage(
        name="something",
        environment="tex",
        target_path="my-paper.tex",
        output_dir="./build/",
    )
    assert s.pdf_path == "build/my-paper.pdf"
    # Without a latexmkrc, output_dir/aux_dir drive latexmk via the build CLI
    s = LatexStage(
        name="something",
        environment="tex",
        target_path="paper/my-paper.tex",
        output_dir="paper/build",
        aux_dir="paper/aux",
    )
    assert "--output-dir paper/build" in s.dvc_cmd
    assert "--aux-dir paper/aux" in s.dvc_cmd
    # With a latexmkrc, it stays authoritative -- Calkit does not pass the dir
    # flags (a CLI -outdir would override the rc's $out_dir)
    s = LatexStage(
        name="something",
        environment="tex",
        target_path="paper/my-paper.tex",
        output_dir="paper/build",
        aux_dir="paper/aux",
        latexmkrc_path="paper/.latexmkrc",
    )
    assert "--output-dir" not in s.dvc_cmd
    assert "--aux-dir" not in s.dvc_cmd
    assert "-r paper/.latexmkrc" in s.dvc_cmd
    # Extra latexmk_args are passed straight through to latexmk
    s = LatexStage(
        name="something",
        environment="tex",
        target_path="my-paper.tex",
        latexmk_args=["-pdflua", "-shell-escape"],
    )
    assert "--latexmk-arg -pdflua" in s.dvc_cmd
    assert "--latexmk-arg -shell-escape" in s.dvc_cmd
    # A latexmk_args entry that sets a Calkit-managed directory is a conflict
    with pytest.raises(ValidationError):
        LatexStage(
            name="something",
            environment="tex",
            target_path="my-paper.tex",
            output_dir="build",
            latexmk_args=["-outdir=other"],
        )
    # The same flag is allowed when the field is unset (escape hatch)
    s = LatexStage(
        name="something",
        environment="tex",
        target_path="my-paper.tex",
        latexmk_args=["-outdir=other"],
    )
    assert "--latexmk-arg -outdir=other" in s.dvc_cmd
    # Paths/args with spaces are shell-quoted in the compiled command
    s = LatexStage(
        name="something",
        environment="tex",
        target_path="my paper.tex",
    )
    assert "'my paper.tex'" in s.dvc_cmd
    # The deps of a document loading calkit.sty come in the same order on a
    # fresh clone as after its component copies are written beside it
    (tmp_path / "paper").mkdir()
    (tmp_path / "paper" / "main.tex").write_text(
        "\\documentclass{article}\n\\usepackage{calkit}\n"
        "\\begin{document}\n\\bibliography{references}\n"
        "\\end{document}\n"
    )
    (tmp_path / "paper" / "references.bib").write_text("")
    all_deps = []
    for write_files in [False, True, False]:
        s = LatexStage(
            name="paper", environment="tex", target_path="paper/main.tex"
        )
        s.preprocess(
            str(tmp_path), is_output=lambda p: False, write_files=write_files
        )
        all_deps.append(s.dvc_deps)
    assert (tmp_path / "paper" / "calkit.sty").is_file()
    expected = [
        "paper/main.tex",
        "paper/references.bib",
        "paper/calkit.sty",
        "paper/_calkit/values.tex",
    ]
    assert all_deps == [expected] * 3


def test_typststage(tmp_path):
    (tmp_path / "calkit.yaml").write_text(
        "results:\n  - name: metrics\n    path: results/metrics.json\n"
    )
    (tmp_path / "paper" / "chapters").mkdir(parents=True)
    (tmp_path / "paper" / "paper.typ").write_text(
        '#import "calkit.typ": *\n'
        '#include "chapters/intro.typ"\n'
        '#ckvalue("metrics", "rms", format: ".3f")\n'
        '#ckfigure("figures/fit.png") <fig-fit>\n'
        '#cktable("results/missing.csv")\n'
        '#ckfigure("sweeps/a.png")\n'
        '#image("logo.png")\n'
        '#bibliography("refs.bib")\n'
    )
    # A chapter importing the library from its own folder, with what it
    # shows, and what it reads itself
    (tmp_path / "paper" / "chapters" / "intro.typ").write_text(
        '#import "calkit.typ": ckfigure\n'
        '#ckfigure("figures/intro.png")\n'
        '#let d = csv("/data/raw.csv")\n'
    )
    (tmp_path / "paper" / "logo.png").write_bytes(b"")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "raw.csv").write_text("a\n1\n")
    (tmp_path / "data" / "raw.csv.dvc").write_text("")
    (tmp_path / "results").mkdir()
    (tmp_path / "results" / "metrics.json").write_text('{"rms": 1}')
    # Someone's own calkit.typ is theirs, so it's read, not replaced
    (tmp_path / "paper" / "chapters" / "calkit.typ").write_text("#let x = 1")
    s = TypstStage(
        name="paper",
        environment="typst",
        target_path="paper/paper.typ",
        output_path="build/paper.pdf",
    )
    # A figure another stage makes, or in a folder it makes that isn't
    # there yet, is read, but a file nothing makes is missing
    s.preprocess(
        str(tmp_path),
        is_output=lambda p: (
            p in ("figures/fit.png", "figures/intro.png") or p == "sweeps"
        ),
        write_files=True,
    )
    assert (tmp_path / "paper" / "calkit.typ").is_file()
    assert (tmp_path / "paper" / "chapters" / "calkit.typ").read_text() == (
        "#let x = 1"
    )
    # Typst doesn't make the PDF's folder
    assert (tmp_path / "build").is_dir()
    sd = s.to_dvc()
    assert sd["cmd"] == (
        "calkit xenv -n typst --no-check -- typst compile --root . "
        "--input calkit-missing=results/missing.csv "
        "paper/paper.typ build/paper.pdf"
    )
    assert sd["deps"] == [
        "paper/paper.typ",
        "results/metrics.json",
        "figures/fit.png",
        "sweeps",
        "figures/intro.png",
        "paper/logo.png",
        "data/raw.csv",
        "paper/chapters/intro.typ",
        "paper/calkit.typ",
        "paper/chapters/calkit.typ",
    ]
    assert sd["outs"] == ["build/paper.pdf"]
    # The same on a clone without what's kept elsewhere, and without the
    # library written
    (tmp_path / "paper" / "calkit.typ").unlink()
    (tmp_path / "data" / "raw.csv").unlink()
    s.preprocess(
        str(tmp_path),
        is_output=lambda p: (
            p in ("figures/fit.png", "figures/intro.png") or p == "sweeps"
        ),
    )
    assert s.to_dvc() == sd
    # From a working directory, the root is the project
    s = TypstStage(
        name="paper",
        environment="_system",
        target_path="paper.typ",
        wdir="paper",
        output_path="out/paper.pdf",
        output_storage="git",
        args=["--input", "draft=true"],
    )
    (tmp_path / "results" / "missing.csv").write_text("a\n")
    s.preprocess(str(tmp_path), is_output=lambda p: p in ("figures", "sweeps"))
    assert s.dvc_cmd.endswith(
        "typst compile --root .. --input draft=true paper.typ out/paper.pdf"
    )
    assert "../results/metrics.json" in s.dvc_deps
    assert "calkit.typ" in s.dvc_deps
    assert s.dvc_outs == [{"out/paper.pdf": {"cache": False}}]
    # A path with spaces is quoted, and one a shell would change is left out
    s._missing_paths = ["a b.png", "c$d.png"]
    assert '--input "calkit-missing=a b.png" paper.typ' in s.dvc_cmd
    # Only PDF output for now, though the name leaves room for others
    with pytest.raises(ValidationError):
        TypstStage(
            environment="_system", target_path="a.typ", output_path="a.png"
        )


def test_quartostage(tmp_path):
    s = QuartoStage(
        name="render-report",
        environment="analysis",
        target_path="report/report.qmd",
        inputs=["report/results.json", "figures"],
        outputs=["report/report.html"],
    )
    sd = s.to_dvc()
    # Calkit renders it, checking Quarto comes from the environment and
    # resolving the document's values first
    assert sd["cmd"] == (
        "calkit quarto render -e analysis --no-check report/report.qmd"
    )
    assert "report/report.qmd" in sd["deps"]
    assert "report/results.json" in sd["deps"]
    assert "figures" in sd["deps"]
    # Plain string outputs are DVC-cached by default
    assert "report/report.html" in sd["outs"]
    # The format and extra args are passed through to the CLI
    s = QuartoStage(
        name="render-report",
        environment="analysis",
        target_path="report/report.qmd",
        to="pdf",
        args=["--no-clean"],
        # A PathOutput can be used to store with Git instead
        outputs=[PathOutput(path="report/report.pdf", storage="git")],
    )
    assert s.dvc_cmd.endswith("report/report.qmd --to pdf -- --no-clean")
    assert s.dvc_outs == [
        {"report/report.pdf": {"cache": False, "persist": False}}
    ]
    # Outside any environment, it renders with what's on this machine
    s = QuartoStage(
        name="render-report",
        environment="_system",
        target_path="report/report.qmd",
        outputs=["report/report.html"],
    )
    assert s.dvc_cmd == (
        "calkit quarto render -e _system --no-check report/report.qmd"
    )
    # A stage listing Quarto as a requirement says one installed on the
    # machine is expected
    s = QuartoStage(
        name="render-report",
        environment="_system",
        target_path="report/report.qmd",
        requirements=["quarto>=1.8"],
    )
    assert s.dvc_cmd == (
        "calkit quarto render -e _system --no-check --allow-machine-quarto "
        "report/report.qmd"
    )
    # A notebook rendered with --execute gets its outputs written back, so
    # it's depended on stripped of them, from wherever the stage runs
    s = QuartoStage(
        name="nb",
        environment="analysis",
        target_path="index.ipynb",
        args=["--execute"],
        wdir="pub",
    )
    assert (
        s.cleaned_notebook_path == ".calkit/notebooks/cleaned/pub/index.ipynb"
    )
    assert s.dvc_deps[0] == "../.calkit/notebooks/cleaned/pub/index.ipynb"
    assert s.notebook_outputs == [
        PathOutput(path=s.cleaned_notebook_path, storage=None)
    ]
    assert s.dvc_cmd.endswith("index.ipynb -- --execute")
    # Rendered without executing, it shows the outputs saved in it, so
    # those are depended on
    s = QuartoStage(
        name="nb", environment="analysis", target_path="index.ipynb"
    )
    assert s.dvc_deps[0] == "index.ipynb"
    assert s.notebook_outputs == []
    # Args are quoted so sh and cmd.exe on Windows both read them the same
    s = QuartoStage(
        name="nb",
        environment="analysis",
        target_path="my report.qmd",
        args=["-M", "title:My Paper", "-P", "n:{n}"],
    )
    assert s.dvc_cmd.endswith(
        '"my report.qmd" -- -M "title:My Paper" -P n:{n}'
    )
    # The files its ckvalue shortcodes read are inputs, if they exist or a
    # stage makes them, with the extension that reads them written beside it
    (tmp_path / "calkit.yaml").write_text(
        "results:\n  - name: metrics\n    path: results/metrics.json\n"
    )
    (tmp_path / "report").mkdir()
    (tmp_path / "report" / "report.qmd").write_text(
        "RMS {{< ckvalue metrics rms .2f >}}, n "
        "{{< ckvalue path=data/n.json key=n >}}, and an escaped "
        "{{</* ckvalue other.json x */>}}, and a typo "
        "{{< ckvalue missing.json x >}}.\n"
    )
    s = QuartoStage(
        name="report",
        environment="analysis",
        target_path="report/report.qmd",
    )
    s.preprocess(
        str(tmp_path),
        lambda p: p in ("results/metrics.json", "data/n.json"),
        write_files=True,
    )
    assert s.dvc_deps[0] == "report/report.qmd"
    assert s.dvc_deps[-2:] == ["results/metrics.json", "data/n.json"]
    assert "missing.json" not in s.dvc_deps
    assert s.dvc_outs == []
    assert (tmp_path / "report/_extensions/calkit/calkit.lua").is_file()
    # In a Quarto project, it goes at its root, with inputs seen from the
    # stage's wdir
    (tmp_path / "_quarto.yml").write_text("project:\n  type: website\n")
    s = QuartoStage(
        name="report",
        environment="analysis",
        target_path="report.qmd",
        wdir="report",
    )
    s.preprocess(
        str(tmp_path),
        lambda p: p in ("results/metrics.json", "data/n.json"),
        write_files=True,
    )
    assert s.dvc_deps[-2:] == ["../results/metrics.json", "../data/n.json"]
    assert (tmp_path / "_extensions/calkit/calkit.lua").is_file()
    # The files its components show are inputs too, whether or not where
    # they came from is shown, except what it makes itself, which can't be
    # both
    (tmp_path / "figures").mkdir()
    (tmp_path / "figures" / "plot.svg").write_text("<svg/>")
    (tmp_path / "report" / "report.qmd").write_text(
        '::: {.ckfigure src="figures/plot.svg"}\n:::\n'
        "::: {.ckfigure src=report/own/fig.svg}\n:::\n"
        "::: {.cktable src=report/own.csv}\n:::\n"
        "::: {.ckinclude src=data/n.json provenance=false}\n:::\n"
        "::: {.ckfigure src=gone.png}\n:::\n"
        "::: {.ckfigure}\n:::\n"
    )
    s.outputs = ["own", "own.csv"]
    s.preprocess(
        str(tmp_path),
        lambda p: p in ("report/own/fig.svg", "report/own.csv", "data/n.json"),
        write_files=True,
    )
    assert s.dvc_deps == [
        "report.qmd",
        "../figures/plot.svg",
        "../data/n.json",
    ]
    s.outputs = []
    # One that shows nothing has nothing extra
    (tmp_path / "report" / "report.qmd").write_text("No values.\n")
    s.preprocess(str(tmp_path), lambda p: False, write_files=True)
    assert s.dvc_deps == ["report.qmd"]
    # A notebook's components are in its Markdown cells, not its code
    nb = {
        "cells": [
            {
                "cell_type": "markdown",
                "source": ['::: {.ckfigure src="figures/plot.svg"}\n', ":::"],
            },
            {
                "cell_type": "code",
                "source": '"::: {.ckfigure src=data/n.json}"',
            },
        ]
    }
    (tmp_path / "nb.ipynb").write_text(json.dumps(nb))
    nb_stage = QuartoStage(
        name="nb", environment="analysis", target_path="nb.ipynb"
    )
    nb_stage.preprocess(
        str(tmp_path), lambda p: p == "data/n.json", write_files=True
    )
    assert nb_stage.dvc_deps == ["nb.ipynb", "figures/plot.svg"]
    # The notebooks it embeds cells' outputs from are inputs too, and one
    # another stage executes makes it wait for that stage through one of
    # its outputs, since the notebook itself isn't one, and is depended on
    # without its outputs, which Git can strip
    (tmp_path / "_quarto.yml").unlink()
    (tmp_path / "analysis.ipynb").write_text("{}")
    (tmp_path / "report" / "report.qmd").write_text(
        "{{< embed ../analysis.ipynb#fig-decay >}}\n\n"
        "{{< embed '/analysis.ipynb#tbl-fit' >}}\n\n"
        "{{< embed missing.ipynb#fig-x >}}\n"
    )
    pipeline = Pipeline(
        stages={
            "analysis": QuartoStage(
                name="analysis",
                environment="analysis",
                target_path="analysis.ipynb",
                args=["--execute"],
                outputs=["analysis.html"],
            ),
            "report": QuartoStage(
                name="report",
                environment="analysis",
                target_path="report.qmd",
                wdir="report",
            ),
        }
    )
    pipeline.preprocess_stages(str(tmp_path))
    assert pipeline.stages["report"].dvc_deps == [
        "report.qmd",
        "../.calkit/notebooks/cleaned/analysis.ipynb",
        "../analysis.html",
    ]
    # One rendered without executing has nothing to wait for
    pipeline.stages["analysis"].args = []
    pipeline.preprocess_stages(str(tmp_path))
    assert pipeline.stages["report"].dvc_deps == [
        "report.qmd",
        "../analysis.ipynb",
    ]


def test_myststage(tmp_path, monkeypatch):
    from calkit.models.pipeline import Pipeline

    # A project in a folder, showing a figure another stage makes, a
    # results value, an included file, and a file it builds itself, plus a
    # page showing nothing
    site = tmp_path / "site"
    (site / "_build").mkdir(parents=True)
    (site / "myst.yml").write_text("version: 1\nproject: {}\nsite: {}\n")
    (site / "index.md").write_text(
        ":::{ckfigure} figures/plot.svg\nThe plot.\n:::\n\n"
        ":::{ckfigure} site/_build/logo.png\n:::\n\n"
        "The slope is {ckvalue}`results/fit.json slope .2f`.\n\n"
        "```{include} parts/intro.md\n```\n"
    )
    (site / "page.md").write_text("A page.\n")
    (site / "parts").mkdir()
    (site / "parts" / "intro.md").write_text("Hi.\n")
    (tmp_path / "results").mkdir()
    (tmp_path / "results" / "fit.json").write_text('{"slope": 1}')
    (tmp_path / "calkit.yaml").write_text("{}\n")
    plot = {
        "kind": "python-script",
        "environment": "py",
        "script_path": "plot.py",
        "outputs": ["figures/plot.svg"],
    }
    # Its folder, its myst.yml, or with a wdir, a document in it alone,
    # building what its arguments say, unless its outputs say otherwise
    for stage, cmd, expected, outs in [
        (
            {"target_path": "site", "outputs": ["site/_build/site"]},
            "calkit myst build -e py --no-check site -- --site --ci",
            [
                "site/myst.yml",
                "site/index.md",
                "site/page.md",
                "site/parts/intro.md",
                "figures/plot.svg",
                "results/fit.json",
            ],
            ["site/_build/site"],
        ),
        (
            {"target_path": "site/myst.yml"},
            "calkit myst build -e py --no-check site/myst.yml -- --site --ci",
            ["site/myst.yml", "site/index.md", "site/page.md"],
            ["site/_build/site"],
        ),
        (
            {"wdir": "site", "target_path": "index.md", "args": ["--md"]},
            "calkit myst build -e py --no-check index.md -- --md",
            ["myst.yml", "index.md", "../figures/plot.svg"],
            ["_build/exports/index.md"],
        ),
    ]:
        pipeline = Pipeline.model_validate(
            {
                "stages": {
                    "plot": plot,
                    "site": {
                        "kind": "myst",
                        "environment": "py",
                        "args": ["--site", "--ci"],
                        **stage,
                    },
                }
            }
        )
        s = pipeline.stages["site"]
        assert isinstance(s, MystStage)
        assert s.dvc_cmd == cmd
        # What it shows are inputs once compiled, except what it builds,
        # and the plugin is written
        pipeline.preprocess_stages(str(tmp_path), write_files=True)
        deps = s.dvc_deps
        for dep in expected:
            assert dep in deps, (stage, dep)
        assert not any("_build" in d for d in deps), stage
        assert s.dvc_out_paths == outs, stage
        assert ("site/page.md" in deps or "page.md" in deps) == (
            "index.md" not in stage["target_path"]
        )
    assert (site / "_plugins" / "calkit.mjs").is_file()
    # What it builds can be kept in Git instead, or not at all
    s.output_storage = "git"
    assert s.dvc_outs == [{"_build/exports/index.md": {"cache": False}}]
    assert [(o.path, o.storage) for o in s.build_outputs] == [
        ("site/_build/exports/index.md", "git")
    ]
    s.output_storage = None
    assert s.dvc_outs == []
    # Another stage sees what a MyST stage builds as an output when
    # compiling, before the MyST stage itself is preprocessed
    pipeline = Pipeline.model_validate(
        {
            "stages": {
                "site": {
                    "kind": "myst",
                    "environment": "py",
                    "target_path": "site",
                    "args": ["--site"],
                },
                "zip": {
                    "kind": "command",
                    "environment": "_system",
                    "command": "zip -r site.zip site/_build/site",
                    "inputs": ["site/_build/site"],
                    "outputs": ["site.zip"],
                },
            }
        }
    )
    seen = []
    zip_stage = pipeline.stages["zip"]
    original = type(zip_stage).preprocess

    def record(self, project_dir, is_output, **kwargs):
        seen.append(is_output("site/_build/site"))
        return original(self, project_dir, is_output, **kwargs)

    monkeypatch.setattr(type(zip_stage), "preprocess", record)
    pipeline.preprocess_stages(str(tmp_path))
    assert seen == [True]
    # Outside a MyST project it finds nothing, and MyST from this machine
    # is allowed if the stage requires it
    s = MystStage(
        environment="_system",
        target_path="results",
        requirements=["myst"],
    )
    s.preprocess(str(tmp_path), lambda p: False)
    assert s.dvc_deps == super(MystStage, s).dvc_deps
    assert s.dvc_cmd == (
        "calkit myst build -e _system --no-check --allow-machine-myst results"
    )


def test_jupyternotebookstage():
    def dvc_outs_to_str_list(dvc_stage) -> list[str]:
        outs = []
        for out in dvc_stage["outs"]:
            if isinstance(out, dict):
                outs.append(list(out.keys())[0])
            else:
                outs.append(out)
        return outs

    s = JupyterNotebookStage(
        name="whatever",
        environment="main",
        notebook_path="something.ipynb",
        inputs=["file.txt"],
        html_storage="git",
    )
    dvc_stage = s.to_dvc()
    outs = dvc_outs_to_str_list(dvc_stage)
    assert s.html_path in outs
    assert s.executed_notebook_path in outs
    assert "html" in dvc_stage["cmd"]
    assert "file.txt" in dvc_stage["deps"]
    s = JupyterNotebookStage(
        name="notebook1",
        environment="main",
        notebook_path="something.ipynb",
        inputs=["file.txt"],
        html_storage=None,
    )
    dvc_stage = s.to_dvc()
    outs = dvc_outs_to_str_list(dvc_stage)
    assert s.html_path not in outs
    assert s.executed_notebook_path in outs
    assert "html" not in dvc_stage["cmd"]
    # Test with parameters
    s = JupyterNotebookStage(
        name="notebook2",
        environment="main",
        notebook_path="something.ipynb",
        inputs=["file.txt"],
        html_storage=None,
        parameters={"param1": "value1", "param2": "value2"},
    )
    dvc_stage = s.to_dvc()
    outs = dvc_outs_to_str_list(dvc_stage)
    assert s.html_path not in outs
    assert s.executed_notebook_path in outs
    assert "html" not in dvc_stage["cmd"]
    assert (
        " --params-base64 "
        '"eyJwYXJhbTEiOiAidmFsdWUxIiwgInBhcmFtMiI6ICJ2YWx1ZTIifQ==" '
    ) in dvc_stage["cmd"]
    # Cell outputs are passed to the command and are outputs of the stage,
    # with values saved together in Git
    s = JupyterNotebookStage(
        name="fit",
        environment="main",
        notebook_path="nbs/fit.ipynb",
        html_storage=None,
        cell_outputs=[
            {"kind": "value", "cell_id": "3f9a1c2e", "variable_name": "k_25"},
            {"kind": "value", "variable_name": "rates"},
            {
                "kind": "figure",
                "cell_id": "8b77d0aa",
                "variable_name": "fig",
                "output_path": "figures/fit.pdf",
            },
            {
                "kind": "figure",
                "cell_id": "8b77d0aa",
                "output_path": "f/shown.svg",
            },
            {
                "kind": "table",
                "cell_id": "1d2e4c0b",
                "variable_name": "df",
                "output_path": "tables/rates.tex",
                "format": ".3f",
            },
        ],
    )
    dvc_stage = s.to_dvc()
    assert (
        s.values_path == ".calkit/notebooks/outputs/nbs/fit.ipynb/values.json"
    )
    assert dvc_stage["cmd"] == (
        "calkit nb execute --environment main --no-check "
        '--output "kind=value,cell_id=3f9a1c2e,variable_name=k_25" '
        '--output "kind=value,variable_name=rates" '
        '--output "kind=figure,cell_id=8b77d0aa,variable_name=fig,'
        'output_path=figures/fit.pdf" '
        '--output "kind=figure,cell_id=8b77d0aa,output_path=f/shown.svg" '
        '--output "kind=table,cell_id=1d2e4c0b,variable_name=df,'
        'output_path=tables/rates.tex,format=.3f" "nbs/fit.ipynb"'
    )
    assert {s.values_path: {"cache": False}} in dvc_stage["outs"]
    assert {"figures/fit.pdf": {"cache": True}} in dvc_stage["outs"]
    assert {"f/shown.svg": {"cache": False}} in dvc_stage["outs"]
    assert {"tables/rates.tex": {"cache": False}} in dvc_stage["outs"]
    assert s.values_path in [o.path for o in s.notebook_outputs]
    for out in s.cell_outputs:
        assert NotebookCellOutput.from_arg(out.to_arg()) == out
    # Without values, there's no values file
    s = JupyterNotebookStage(
        environment="main",
        notebook_path="fit.ipynb",
        cell_outputs=[
            {
                "kind": "figure",
                "cell_id": "a",
                "output_path": "f.png",
                "storage": "git",
            },
        ],
    )
    assert [o.path for o in s.cell_output_paths] == ["f.png"]
    assert {"f.png": {"cache": False}} in s.to_dvc()["outs"]
    # Paths are kept as a document cites them
    typed = NotebookCellOutput(
        kind="figure", cell_id="a", output_path=r".\figs\fit.pdf"
    )
    assert typed.output_path == "figs/fit.pdf"
    # A percent format has one %, which no shell expands
    pct = NotebookCellOutput(
        kind="table",
        cell_id="a",
        variable_name="d",
        output_path="t.tex",
        format=".1%",
    )
    assert NotebookCellOutput.from_arg(pct.to_arg()) == pct
    # A table without a variable is the result its cell shows
    shown = NotebookCellOutput(kind="table", cell_id="a", output_path="t.tex")
    assert NotebookCellOutput.from_arg(shown.to_arg()) == shown
    # What can't be saved
    figure = {"kind": "figure", "cell_id": "a"}
    table = {"kind": "table", "cell_id": "a", "variable_name": "d"}
    bad_outputs = [
        ({}, "Field required"),
        ({"kind": "plot", "variable_name": "a"}, "Input should be"),
        ({"kind": "value"}, "Name the variable"),
        ({"kind": "value", "variable_name": "not a name"}, "isn't a variable"),
        (
            {"kind": "value", "variable_name": "a", "output_path": "a.json"},
            "don't apply",
        ),
        ({"kind": "value", "cell_id": "a b", "variable_name": "a"}, "cell ID"),
        ({"kind": "value", "variable_name": "a", "figure": "f.png"}, "Extra"),
        (figure, "A figure needs an 'output_path'"),
        (figure | {"output_path": "f.gif"}, "not '.gif'"),
        ({"kind": "figure", "output_path": "f.png"}, "Name the cell"),
        (figure | {"output_path": os.path.abspath("f.png")}, "relative"),
        (figure | {"output_path": "f,g.png"}, "comma"),
        (figure | {"output_path": "$HOME/f.png"}, "can't include $"),
        (figure | {"output_path": "100%.png"}, "can't include %"),
        (
            table | {"output_path": "t.tex", "format": '">8'},
            "can't include \"",
        ),
        (figure | {"output_path": "f.png", "format": ".2f"}, "only applies"),
        (
            {"kind": "table", "output_path": "t.tex"},
            "Name the cell that shows t.tex",
        ),
        (table | {"output_path": "t.xlsx"}, "not '.xlsx'"),
        (table | {"output_path": "t.tex", "format": "q"}, "format"),
        (table | {"output_path": "t.tex", "format": ",.2f"}, "'_'"),
    ]
    for fields, message in bad_outputs:
        with pytest.raises(ValidationError, match=re.escape(message)):
            NotebookCellOutput.model_validate(
                {k: v for k, v in fields.items() if v is not None}
            )
    for fields, message in [
        ({"variable_name": "b c"}, "isn't a variable"),
        ({}, "Name the variable"),
        ({"variable_names": ["a", "b"]}, "Extra inputs"),
    ]:
        with pytest.raises(ValidationError, match=message):
            NotebookCellOutput.model_validate({"kind": "value"} | fields)
    # Figures added before they defaulted to Git stay in DVC
    for path, storage, stored_with in [
        ("f.png", None, "dvc"),
        ("f.pdf", None, "dvc"),
        ("f.svg", None, "git"),
        ("f.png", "git", "git"),
    ]:
        assert (
            NotebookCellOutput(
                kind="figure", cell_id="a", output_path=path, storage=storage
            ).stored_with
            == stored_with
        )
    with pytest.raises(ValueError, match="give it as"):
        NotebookCellOutput.from_arg("value")
    with pytest.raises(ValueError, match="given twice"):
        NotebookCellOutput.from_arg("kind=value,kind=value")
    value = {"kind": "value", "variable_name": "a"}
    bad_stages = [
        ([value, value | {"cell_id": "x"}], {}, "more than once"),
        (
            [
                figure | {"output_path": "f.png"},
                figure | {"cell_id": "y", "output_path": "f.png"},
            ],
            {},
            "more than one cell",
        ),
        ([figure | {"output_path": "f.png"}], {"outputs": ["f.png"]}, "too"),
        ([value], {"language": "julia"}, "only saved from Python"),
    ]
    for cell_outputs, extra, message in bad_stages:
        with pytest.raises(ValidationError, match=message):
            JupyterNotebookStage(
                environment="main",
                notebook_path="fit.ipynb",
                cell_outputs=cell_outputs,
                **extra,
            )


def test_stageiteration(monkeypatch, tmp_path):
    StageIteration(
        arg_name="param1",
        values=[1, 2, 3],
    )
    with pytest.raises(ValidationError):
        StageIteration(arg_name=["param1", "param2"], values=[1, 2, 3])
    i = StageIteration(arg_name=["param1", "param2"], values=[[1, 2], [3, 4]])
    i.values
    exp_vals = i.expand_values(params={})
    assert exp_vals == [{"param1": 1, "param2": 2}, {"param1": 3, "param2": 4}]
    # Date ranges expand to their periods' names
    monkeypatch.setenv("CALKIT_NOW", "2026-11-10T08:00:00Z")
    quarters = {"kind": "date-range", "start": "2026Q3", "step": "1 quarter"}
    i = StageIteration(arg_name="q", values=[quarters])
    assert i.expand_values(params={}) == ["2026Q3", "2026Q4"]
    assert i.state_storage is None
    # Numeric ranges can be written with a kind or nested, as before
    for r in [
        {"kind": "range", "start": 0, "stop": 2},
        {"range": {"start": 0, "stop": 2}},
    ]:
        i = StageIteration(arg_name="n", values=[r, 5])
        assert i.expand_values(params={}) == [0, 1, 5]
    # Every item depends on its period's directory, so none can lack one
    stateful = quarters | {"state_storage": "git"}
    for values in [
        [stateful, "2027Q1"],
        [stateful, {"kind": "date-range", "start": "2027Q1"}],
    ]:
        with pytest.raises(ValidationError, match="same state_storage"):
            StageIteration(arg_name="q", values=values)
    # Ranges sharing a period would give two items the same name
    march = {"kind": "date-range", "start": "2026-03-01", "stop": "2026-03-10"}
    for other in [
        march | {"start": "2026-03-20", "stop": "2026-04-02"},
        march | {"start": "2025-12", "stop": "today"},
    ]:
        with pytest.raises(ValidationError, match="overlap"):
            StageIteration(arg_name="m", values=[march, other])
    StageIteration(
        arg_name="m",
        values=[
            march,
            march | {"start": "2026-04", "stop": "today"},
            march | {"step": "1 day"},
        ],
    )
    # Days and half-months are named alike, so can't both have a period
    # starting on the same day
    days = march | {"step": "1 day"}
    halves = march | {"step": "half-month"}
    for values in [
        [days, halves],
        [halves, days | {"start": "2026-02-20"}],
        [
            halves | {"stop": "today"},
            days | {"start": "2026-03-15", "stop": "2026-03-20"},
        ],
        [
            days | {"stop": "today"},
            halves | {"start": "2027-01-10", "stop": "2027-02"},
        ],
    ]:
        with pytest.raises(ValidationError, match="overlap"):
            StageIteration(arg_name="m", values=values)
    for values in [
        [halves, days | {"start": "2026-03-02", "stop": "2026-03-03"}],
        [
            halves | {"stop": "today"},
            days | {"start": "2026-03-16", "stop": "2026-03-20"},
        ],
        [
            march | {"step": "2 days", "stop": "2026-03-02"},
            march | {"step": "3 days", "stop": "2026-03-02"},
        ],
    ]:
        StageIteration(arg_name="m", values=values)
    with pytest.raises(ValidationError):
        StageIteration(arg_name=["q", "x"], values=[stateful])
    # With two arg names, a date range gives each period's window, as can
    # a list, and YAML's dates are read as their text
    halves = {
        "kind": "date-range",
        "start": datetime.date(2025, 1, 1),
        "stop": "2025-02-01",
        "step": "half-month",
    }
    i = StageIteration(
        arg_name=["start", "end"],
        values=[halves, [datetime.date(2025, 4, 1), "2025-08-01"]],
        exclude=[{"start": datetime.date(2025, 1, 15)}],
    )
    assert i.expand_values(params={}) == [
        {"start": "2025-01-01", "end": "2025-01-15"},
        {"start": "2025-01-15", "end": "2025-02-01"},
        {"start": "2025-04-01", "end": "2025-08-01"},
    ]
    assert i.exclusions == [{"start": "2025-01-15"}]
    # Windows are named by their bounds, so ranges can share a period
    early = halves | {"start": "2025-01-01", "stop": "2025-01-10"}
    late = halves | {"start": "2025-01-10", "stop": "2025-01-15"}
    with pytest.raises(ValidationError, match="overlap"):
        StageIteration(arg_name="start", values=[early, late])
    i = StageIteration(arg_name=["start", "end"], values=[early, late])
    assert i.expand_values(params={}) == [
        {"start": "2025-01-01", "end": "2025-01-10"},
        {"start": "2025-01-10", "end": "2025-01-15"},
    ]
    assert StageIteration(
        arg_name="n", values=[1, 2], exclude=[2]
    ).exclusions == [{"n": 2}]
    for arg_name, values, exclude in [
        (["start", "mid", "end"], [halves], None),
        (["start", "end"], [quarters | {"state_storage": "git"}], None),
        (["start", "end"], [halves], ["2025-01-15"]),
    ]:
        with pytest.raises(ValidationError):
            StageIteration(arg_name=arg_name, values=values, exclude=exclude)
    # Values can be rows, inline or from a project parameter, YAML's dates
    # read as their text, while a range is still a range
    sites = [
        {"name": "A", "stop": datetime.date(2025, 2, 1)},
        {"name": "B", "stop": "2025-01-15"},
    ]
    i = StageIteration(arg_name="site", values=sites)
    rows = [{"name": "A", "stop": "2025-02-01"}, sites[1]]
    assert i.expand_values(params={}) == rows
    params = {"sites": sites + [{"kind": "range", "start": 0, "stop": 1}]}
    i = StageIteration(arg_name="site", values=[{"parameter": "sites"}])
    with pytest.raises(ValueError, match="must all be rows"):
        i.expand_values(params=params)
    assert i.expand_values(params={"sites": sites}) == rows
    for values in [
        [sites[0], {"stop": "2025-01-15", "name": "B"}],
        [sites[0], {"name": "B"}],
        [sites[0], "C"],
    ]:
        with pytest.raises(ValueError, match="must all be rows"):
            StageIteration(arg_name="site", values=values).expand_values({})
    with pytest.raises(ValidationError):
        StageIteration(arg_name="site", values=[{"name": "A", "kind": "x"}])
    with pytest.raises(ValidationError):
        StageIteration(arg_name=["site", "x"], values=sites)
    # A date range can use an earlier iteration's values, filled in per item
    per_site = halves | {"stop": "{site.stop}"}
    i = StageIteration(arg_name=["start", "end"], values=[per_site])
    assert i.used_arg_names == {"site"}
    assert i.expand_values(params={}, item={"site": rows[1]}) == [
        {"start": "2025-01-01", "end": "2025-01-15"}
    ]
    for iterate_over in [
        [{"arg_name": ["start", "end"], "values": [per_site]}],
        [
            {"arg_name": ["start", "end"], "values": [per_site]},
            {"arg_name": "site", "values": sites},
        ],
    ]:
        with pytest.raises(ValidationError, match="no iteration before"):
            PythonScriptStage(
                kind="python-script",
                script_path="fetch.py",
                environment="py",
                iterate_over=iterate_over,
            )
    # An exclusion can name the stage's other args, but no others
    with pytest.raises(ValidationError, match="doesn't iterate over"):
        PythonScriptStage(
            kind="python-script",
            script_path="fetch.py",
            environment="py",
            iterate_over=[
                {"arg_name": "site", "values": ["A", "B"]},
                {
                    "arg_name": ["start", "end"],
                    "values": [halves],
                    "exclude": [{"site": "B", "stat": "2025-01-15"}],
                },
            ],
        )
    with pytest.raises(ValidationError, match="Only one iteration"):
        PythonScriptStage(
            kind="python-script",
            script_path="fetch.py",
            environment="py",
            iterate_over=[
                {"arg_name": "q", "values": [stateful]},
                {"arg_name": "r", "values": [stateful]},
            ],
        )
    stage = PythonScriptStage(
        name="fetch",
        kind="python-script",
        script_path="fetch.py",
        environment="py",
        iterate_over=[
            {"arg_name": "q", "values": [stateful]},
            {"arg_name": "turbine", "values": [1, 2]},
        ],
    )
    assert ".calkit/date-ranges/fetch/{q}" in stage.dvc_deps
    # Each period's window is written, and rewritten only when it changes
    wdir = str(tmp_path)
    StageIteration(arg_name="q", values=[stateful]).write_date_range_state(
        "fetch", wdir=wdir
    )
    root = tmp_path / ".calkit" / "date-ranges" / "fetch"
    open_q = root / "2026Q4" / "period.json"
    assert json.loads(open_q.read_text())["through"] == "2026-11-09"
    closed_q = root / "2026Q3" / "period.json"
    mtime = closed_q.stat().st_mtime_ns
    monkeypatch.setenv("CALKIT_NOW", "2026-11-11T08:00:00Z")
    i = StageIteration(arg_name="q", values=[stateful])
    i.write_date_range_state("fetch", wdir=wdir)
    assert json.loads(open_q.read_text())["through"] == "2026-11-10"
    assert closed_q.stat().st_mtime_ns == mtime
    # A closed period already checked isn't read again, unless the range
    # changes or its file is gone
    closed_q.write_text("edited\n")
    i = StageIteration(arg_name="q", values=[stateful])
    i.write_date_range_state("fetch", wdir=wdir)
    assert closed_q.read_text() == "edited\n"
    closed_q.unlink()
    i = StageIteration(arg_name="q", values=[stateful])
    i.write_date_range_state("fetch", wdir=wdir)
    assert json.loads(closed_q.read_text())["start"] == "2026-07-01"
    closed_q.write_text("edited\n")
    clipped = stateful | {"start": "2026-08-15"}
    i = StageIteration(arg_name="q", values=[clipped])
    i.write_date_range_state("fetch", wdir=wdir)
    assert json.loads(closed_q.read_text())["start"] == "2026-08-15"
    # The open period becomes closed when it ends, and is then rewritten
    monkeypatch.setenv("CALKIT_NOW", "2027-01-02T08:00:00Z")
    i = StageIteration(arg_name="q", values=[stateful])
    i.write_date_range_state("fetch", wdir=wdir)
    assert json.loads(open_q.read_text())["through"] == "2026-12-31"
    monkeypatch.setenv("CALKIT_NOW", "2026-11-11T08:00:00Z")
    # A period no longer iterated over loses its window but keeps what
    # something else wrote there
    (root / "2026Q3" / "listing.json").write_text("{}")
    later = quarters | {"start": "2026Q4", "state_storage": "git"}
    i = StageIteration(arg_name="q", values=[later])
    i.write_date_range_state("fetch", wdir=wdir)
    assert sorted(p.name for p in (root / "2026Q3").iterdir()) == [
        "listing.json"
    ]
    # A range with no full day yet has no periods, and so writes none
    (root / "2026Q3" / "listing.json").unlink()
    i = StageIteration(arg_name="q", values=[later | {"start": "2026-12-01"}])
    assert i.expand_values(params={}) == []
    i.write_date_range_state("fetch", wdir=wdir)
    assert sorted(p.name for p in root.iterdir()) == ["2026Q3"]
    # Local state is kept out of version control
    local = later | {"state_storage": "local"}
    StageIteration(arg_name="q", values=[local]).write_date_range_state(
        "fetch", wdir=wdir
    )
    assert (tmp_path / ".calkit/local/date-ranges/fetch/2026Q4").is_dir()
    assert (tmp_path / ".calkit/local/.gitignore").read_text() == "*\n"
    # The pipeline removes the state of stages that were renamed, deleted,
    # or no longer keep any, but not what else was written there
    git_root = tmp_path / ".calkit" / "date-ranges"
    for name in ["fetch", "old/pdf"]:
        (git_root / name / "2026Q4").mkdir(parents=True, exist_ok=True)
        (git_root / name / "2026Q4" / "period.json").write_text("{}")
    (git_root / "fetch" / "2026Q4" / "listing.json").write_text("{}")
    stages = {
        "fetch": {
            "kind": "python-script",
            "script_path": "fetch.py",
            "environment": "py",
            "iterate_over": [{"arg_name": "q", "values": [local]}],
        },
        "new": {
            "kind": "python-script",
            "script_path": "new.py",
            "environment": "py",
            "iterate_over": [{"arg_name": "q", "values": [later]}],
        },
    }
    Pipeline.model_validate({"stages": stages}).write_date_range_state(
        wdir=wdir
    )
    assert sorted(
        p.relative_to(git_root).as_posix() for p in git_root.rglob("*.json")
    ) == ["fetch/2026Q4/listing.json", "new/2026Q4/period.json"]
    assert not (git_root / "old").exists()
    assert (tmp_path / ".calkit/local/date-ranges/fetch/2026Q4").is_dir()


def test_juliacommandstage():
    s = JuliaCommandStage(name="a", environment="j1", command='println("sup")')
    sd = s.to_dvc()
    print(sd)
    assert sd["cmd"] == (
        'calkit xenv -n j1 --no-check -- -e "println(\\"sup\\")"'
    )


def test_juliascriptstage():
    s = JuliaScriptStage(
        name="script1",
        environment="julia-env",
        script_path="scripts/my_script.jl",
        args=["arg1", "arg2"],
    )
    sd = s.to_dvc()
    print(sd)
    assert sd["cmd"] == (
        'calkit xenv -n julia-env --no-check -- "scripts/my_script.jl" arg1 arg2'
    )


def test_matlabcommandstage():
    s = MatlabCommandStage(
        name="b", environment="m1", command='disp("Hello, MATLAB!");'
    )
    sd = s.to_dvc()
    print(sd)
    assert sd["cmd"] == (
        'calkit matlab -e m1 -c "disp(\\"Hello, MATLAB!\\");"'
    )
    s = MatlabCommandStage(
        name="c", environment="_system", command='disp("Hello, MATLAB!");'
    )
    sd = s.to_dvc()
    print(sd)
    assert sd["cmd"] == (
        'matlab -noFigureWindows -batch "disp(\\"Hello, MATLAB!\\");"'
    )
    # A named system environment on its own is the machine's own MATLAB,
    # so the stage starts it, as it does for _system
    s = MatlabCommandStage(name="d", environment="lab", command="disp(1);")
    s._system_env = "lab"
    assert s.to_dvc()["cmd"] == (
        "calkit xenv -n lab --no-check -- matlab -noFigureWindows -batch "
        '"disp(1);"'
    )
    # Wrapping a MATLAB environment, that environment starts MATLAB
    s = MatlabCommandStage(name="e", environment="lab:m1", command="disp(1);")
    s._system_env = "lab"
    assert s.to_dvc()["cmd"] == (
        'calkit xenv -n lab --no-check -- calkit matlab -e m1 -c "disp(1);"'
    )


def test_matlabscriptstage():
    s = MatlabScriptStage(
        name="a",
        kind="matlab-script",
        environment="_system",
        script_path="scripts/my_script.m",
        matlab_path="scripts",
    )
    sd = s.to_dvc()
    print(sd)
    assert sd["cmd"] == (
        "matlab -noFigureWindows -batch \"addpath(genpath('scripts')); "
        "run('scripts/my_script.m');\""
    )
    # Several folders, each with its subfolders, added last first, since each
    # goes on top, so the first listed wins, as in an environment
    s.matlab_path = ["scripts", "lib"]
    assert s.to_dvc()["cmd"] == (
        "matlab -noFigureWindows -batch \"addpath(genpath('lib')); "
        "addpath(genpath('scripts')); run('scripts/my_script.m');\""
    )
    # In an environment, with how they combine with its own only if not
    # the default
    s = MatlabScriptStage(
        name="b",
        kind="matlab-script",
        environment="ml",
        script_path="scripts/my_script.m",
        matlab_path=["tests", "my lib"],
        env_add_path="replace",
    )
    assert s.to_dvc()["cmd"] == (
        'calkit matlab -e ml -p tests -p "my lib" '
        "--env-add-path replace scripts/my_script.m"
    )
    s = MatlabScriptStage(
        name="b", kind="matlab-script", environment="ml", script_path="a.m"
    )
    assert s.to_dvc()["cmd"] == "calkit matlab -e ml a.m"
    # A path with a space or a quote is one argument, on every platform
    s = MatlabScriptStage(
        name="b",
        kind="matlab-script",
        environment="ml",
        script_path="my scripts/it's.m",
        matlab_path=["it's lib"],
    )
    assert s.to_dvc()["cmd"] == (
        'calkit matlab -e ml -p "it\'s lib" "my scripts/it\'s.m"'
    )
    with pytest.raises(ValidationError):
        s = MatlabScriptStage(
            name="b",
            kind="matlab-script",
            environment="_system",
            script_path="scripts/my_script.m",
            matlab_path="/some/abs/path",
        )
    # Ensure we can't use a relative path outside the project folder
    with pytest.raises(ValidationError):
        s = MatlabScriptStage(
            name="b",
            kind="matlab-script",
            environment="_system",
            script_path="scripts/my_script.m",
            matlab_path="../up/a/dir",
        )


def test_sbatchstage():
    """Cover ``SBatchStage`` model behavior and conversion to shell-script.

    Scenarios:
    - parsing an sbatch stage and converting via convert_sbatch_stages(),
    - the converted stage emits ``calkit scheduler batch``,
    - sbatch_options land in scheduler.options,
    - stage-level setup commands survive the conversion,
    - non-default env_default_* modes survive the conversion.
    """
    from calkit.models.pipeline import Pipeline, ShellScriptStage

    # Build a minimal Pipeline with one sbatch stage and convert it.
    pipeline = Pipeline.model_validate(
        {
            "stages": {
                "job1": {
                    "kind": "sbatch",
                    "script_path": "scripts/run_job.sh",
                    "environment": "slurm-env",
                    "args": ["something", "else"],
                    "sbatch_options": ["--time=01:00:00", "--mem=4G"],
                    "inputs": ["data/input.txt"],
                    "outputs": ["data/output.txt"],
                }
            }
        }
    )
    converted = pipeline.convert_sbatch_stages()
    assert "job1" in converted
    stage = pipeline.stages["job1"]
    assert isinstance(stage, ShellScriptStage)
    assert stage.scheduler is not None
    assert stage.scheduler.options == ["--time=01:00:00", "--mem=4G"]
    # Set the CLI alias as compilation would (default is already "scheduler").
    sd = stage.to_dvc()
    print(sd)
    assert sd["cmd"] == (
        "calkit scheduler batch --name job1 "
        "--environment slurm-env "
        "--dep data/input.txt --out data/output.txt "
        "--option --time=01:00:00 --option --mem=4G "
        "-- scripts/run_job.sh something else"
    )
    assert "--env-default-options" not in sd["cmd"]
    assert "--env-default-setup" not in sd["cmd"]
    assert "scripts/run_job.sh" in sd["deps"]
    assert "data/input.txt" in sd["deps"]
    # Stage-level setup commands survive conversion.
    pipeline2 = Pipeline.model_validate(
        {
            "stages": {
                "job-setup": {
                    "kind": "sbatch",
                    "script_path": "scripts/run_job.sh",
                    "environment": "slurm-env",
                    "scheduler": {
                        "setup": ["module purge", "module load python/3.11"],
                    },
                }
            }
        }
    )
    pipeline2.convert_sbatch_stages()
    sd2 = pipeline2.stages["job-setup"].to_dvc()
    assert "--setup 'module purge'" in sd2["cmd"]
    assert "--setup 'module load python/3.11'" in sd2["cmd"]
    # Non-default env_default_* modes survive.
    pipeline3 = Pipeline.model_validate(
        {
            "stages": {
                "job-opts": {
                    "kind": "sbatch",
                    "script_path": "scripts/run_job.sh",
                    "environment": "slurm-env",
                    "scheduler": {"env_default_options": "merge"},
                },
                "job-setup-ignore": {
                    "kind": "sbatch",
                    "script_path": "scripts/run_job.sh",
                    "environment": "slurm-env",
                    "scheduler": {"env_default_setup": "ignore"},
                },
            }
        }
    )
    pipeline3.convert_sbatch_stages()
    sd_opts = pipeline3.stages["job-opts"].to_dvc()
    assert "--env-default-options merge" in sd_opts["cmd"]
    assert "--env-default-setup" not in sd_opts["cmd"]
    sd_setup = pipeline3.stages["job-setup-ignore"].to_dvc()
    assert "--env-default-options" not in sd_setup["cmd"]
    assert "--env-default-setup ignore" in sd_setup["cmd"]


def test_mappathsstage():
    s = MapPathsStage(
        name="map1",
        paths=[
            dict(
                kind="file-to-file",
                src="data/input.txt",
                dest="data/output.txt",
            ),  # type: ignore
        ],
    )
    sd = s.to_dvc()
    print(sd)
    assert sd["cmd"] == (
        'calkit map-paths --file-to-file "data/input.txt->data/output.txt"'
    )
    assert "data/input.txt" in sd["deps"]
    assert {"data/output.txt": {"cache": False, "persist": True}} in sd["outs"]


def test_jsontolatexstage():
    s = JsonToLatexStage(
        name="json2latex",
        inputs=["data/results.json", "more.json"],
        outputs=["paper/results.tex", "paper/results2.tex"],
        command_name="theresults",
        format={"result1": "{value1:.2f}", "result2": "{value2}"},
    )
    sd = s.to_dvc()
    print(sd)
    assert sd["cmd"] == (
        "calkit latex from-json data/results.json more.json "
        "--output paper/results.tex --output paper/results2.tex "
        '--command theresults --format "result1={value1:.2f}" '
        '--format "result2={value2}"'
    )
    # Each arg reaches the program unchanged through the shell DVC uses,
    # which is cmd.exe on Windows
    s2 = JsonToLatexStage(
        name="json2latex",
        inputs=["my results/a(1).json", "b&c.json"],
        outputs=["paper/results.tex"],
        keys=["cases.a;b"],
        format={
            "pct": "{a * 100:.1f} %",
            "padded": "{x:>10}|{y:^8}",
            "escaped": "{a:.1f}\\%",
            "cost": "{c:.2f} $/kWh, €{d}",
            "quoted": 'say "{a}" `now`\\\\',
        },
    )
    script = "import sys, json; print(json.dumps(sys.argv[1:]))"
    cmd = s2.to_dvc()["cmd"].replace(
        "calkit latex from-json",
        f'{quote_literal_arg(sys.executable)} -c "{script}"',
    )
    assert "$" not in cmd
    out = subprocess.run(
        cmd, shell=True, capture_output=True, text=True, check=True
    )
    assert json.loads(out.stdout) == [
        "my results/a(1).json",
        "b&c.json",
        "--output",
        "paper/results.tex",
        "--key",
        "cases.a;b",
        "--format",
        "pct={a * 100:.1f} %",
        "--format",
        "padded={x:>10}|{y:^8}",
        "--format",
        "escaped={a:.1f}\\%",
        "--format-base64",
        "cost=" + base64.b64encode("{c:.2f} $/kWh, €{d}".encode()).decode(),
        "--format-base64",
        "quoted=" + base64.b64encode(b'say "{a}" `now`\\\\').decode(),
    ]
    # What one shell or the other would change is refused, not passed on
    for kwargs in [
        dict(keys=["$HOME"]),
        dict(format={"$q": "{a}"}),
        dict(format={"a=b": "{a} $"}),
        dict(format={"": "{a}"}),
        dict(inputs=["a`b`.json"]),
        dict(inputs=["a\\\\b.json"]),
    ]:
        with pytest.raises(ValidationError):
            JsonToLatexStage.model_validate(
                {
                    "name": "j",
                    "inputs": ["a.json"],
                    "outputs": ["out.tex"],
                    **kwargs,
                }
            )
    # A bad name is quoted alone, not in the encoded arg it would have joined
    with pytest.raises(ValidationError, match=r"'\$q' can't"):
        JsonToLatexStage(
            name="j", inputs=["a.json"], outputs=["o.tex"], format={"$q": "$"}
        )
    dvc_outs = s.dvc_outs
    assert {
        "paper/results.tex": {"cache": False, "persist": False}
    } in dvc_outs


def test_to_ck_dict() -> None:
    # Fields left at their defaults should not be serialized, so calkit.yaml
    # stays free of null and empty entries
    s = LatexStage(
        kind="latex",
        environment="tex",
        target_path="paper/paper.tex",
        outputs=["paper/paper.pdf"],
    )
    d = s.to_ck_dict()
    assert d == dict(
        kind="latex",
        environment="tex",
        target_path="paper/paper.tex",
        outputs=["paper/paper.pdf"],
    )
    # The kind discriminator is kept even though it has a default
    assert list(d)[0] == "kind"
    # Round-trip produces an equivalent stage
    assert LatexStage.model_validate(d) == s
    # Non-default values are kept, including in nested models
    s2 = PythonScriptStage(
        kind="python-script",
        environment="py",
        script_path="scripts/run.py",
        outputs=[PathOutput(path="out.csv", storage="git")],
        always_run=True,
    )
    d2 = s2.to_ck_dict()
    assert d2["always_run"] is True
    assert d2["outputs"] == [dict(path="out.csv", storage="git")]
    assert PythonScriptStage.model_validate(d2) == s2


def test_latex_stage_diffs():
    stage = LatexStage(
        name="paper-1",
        kind="latex",
        environment="tex",
        target_path="pubs/paper-1/main.tex",
        inputs=["figures/fig1.png"],
        diffs=[["v1", "v2"], "main"],
    )
    # A bare revision is named for HEAD, which is what the working tree it's
    # compared with becomes once committed
    assert stage.diff_pairs == [("v1", "v2"), ("main", "HEAD")]
    # Building the document and comparing revisions of it have different
    # inputs, so they are separate DVC stages: adding a comparison
    # shouldn't rebuild the paper, and chaining them with && assumes a
    # shell not everyone has
    assert stage.dvc_cmd == (
        "calkit latex build -e tex --no-check pubs/paper-1/main.tex"
    )
    assert stage.dvc_outs == ["pubs/paper-1/main.pdf"]
    fake = {
        "v1": "aaa1111",
        "v2": "bbb2222",
        "main": "ccc3333",
        "HEAD": "ddd4",
    }
    extra = stage.extra_dvc_stages(revision_key=fake.get)
    assert list(extra) == ["paper-1-diff-v1-v2", "paper-1-diff-main"]
    # Each revision's key goes into the command, so DVC sees when what
    # either end contains changes, while the revisions stay as written
    assert extra["paper-1-diff-v1-v2"]["cmd"] == (
        "calkit latex diff -e tex --no-check --from v1 --to v2 "
        "--revision-key aaa1111..bbb2222 --input figures/fig1.png "
        "--output-dir .calkit/latex-diffs/v1..v2 pubs/paper-1/main.tex"
    )
    # A bare revision is compared with the working tree, like any other
    # stage reads it, so there's no --to and only its own key
    assert extra["paper-1-diff-main"]["cmd"] == (
        "calkit latex diff -e tex --no-check --from main "
        "--revision-key ccc3333 --input figures/fig1.png "
        "--output-dir .calkit/latex-diffs/main pubs/paper-1/main.tex"
    )
    # HEAD is what a comparison runs up to unless it says otherwise, so
    # naming it would only add noise
    assert extra["paper-1-diff-main"]["outs"] == [
        ".calkit/latex-diffs/main/pubs/paper-1/main.pdf"
    ]
    # The command names the exact commits, so nothing has to run
    # unconditionally. A comparison up to HEAD still depends on the
    # document's files, since a DVC-tracked figure's content isn't in Git
    # and only the dependency catches a change to it.
    assert not any("always_changed" in st for st in extra.values())
    assert extra["paper-1-diff-v1-v2"]["deps"] == []
    assert extra["paper-1-diff-main"]["deps"] == [
        "pubs/paper-1/main.tex",
        "figures/fig1.png",
    ]
    # Without keys the command holds only names, so a moving end has nothing
    # DVC could notice
    unresolved = stage.extra_dvc_stages()
    assert unresolved["paper-1-diff-main"]["always_changed"] is True
    assert "always_changed" not in unresolved["paper-1-diff-v1-v2"]
    # Storage is chosen for diffs the same way it is for the document
    git_stored = LatexStage(
        name="paper-1",
        kind="latex",
        environment="tex",
        target_path="pubs/paper-1/main.tex",
        diffs=[["v1", "v2"]],
        diff_pdf_storage="git",
    )
    assert git_stored.extra_dvc_stages()["paper-1-diff-v1-v2"]["outs"] == [
        {".calkit/latex-diffs/v1..v2/pubs/paper-1/main.pdf": {"cache": False}}
    ]
    # A diff is built the way the document is, with its own latexdiff
    # options, and fetches each revision's copy of the stage's inputs
    configured = LatexStage(
        name="paper-1",
        kind="latex",
        environment="tex",
        target_path="pubs/paper-1/main.tex",
        latexmkrc_path="pubs/paper-1/.latexmkrc",
        latexmk_args=["-shell-escape"],
        latexdiff_args=["--graphics-markup=both"],
        inputs=["pubs/paper-1/figs/"],
        diffs=[["v1", "v2"]],
        keep_diff_tex=True,
    )
    assert configured.extra_dvc_stages()["paper-1-diff-v1-v2"]["cmd"] == (
        "calkit latex diff -e tex --no-check --from v1 --to v2 "
        "-r pubs/paper-1/.latexmkrc --latexmk-arg -shell-escape "
        "--latexdiff-arg --graphics-markup=both --keep-tex "
        "--input pubs/paper-1/figs/ "
        "--output-dir .calkit/latex-diffs/v1..v2 pubs/paper-1/main.tex"
    )
    # Paths only known once the pipeline is compiled, e.g., another stage's
    # outputs, are fetched and depended on like any other input
    with_outputs = stage.extra_dvc_stages(extra_inputs=["figures/fig2.png"])
    main_diff = with_outputs["paper-1-diff-main"]
    assert "--input figures/fig2.png" in main_diff["cmd"]
    assert "figures/fig2.png" in main_diff["deps"]
    assert with_outputs["paper-1-diff-v1-v2"]["deps"] == []
    # A filter's script is passed along and depended on, and runs in an
    # environment only if one is named
    filtered = LatexStage(
        name="paper-1",
        kind="latex",
        environment="tex",
        target_path="pubs/paper-1/main.tex",
        diffs=[["v1", "v2"]],
        diff_filter={
            "kind": "python-script",
            "script_path": "scripts/filter.py",
            "args": ["--quiet"],
        },
    )
    filtered_diff = filtered.extra_dvc_stages()["paper-1-diff-v1-v2"]
    assert (
        "--filter-script scripts/filter.py --filter-arg --quiet"
        in filtered_diff["cmd"]
    )
    assert "--filter-env" not in filtered_diff["cmd"]
    assert filtered_diff["deps"] == ["scripts/filter.py"]
    assert filtered.diff_filter is not None
    filtered.diff_filter.environment = "py"
    filtered_diff = filtered.extra_dvc_stages()["paper-1-diff-v1-v2"]
    assert "--filter-env py" in filtered_diff["cmd"]
    with pytest.raises(ValidationError):
        LatexStage(
            name="paper-1",
            kind="latex",
            environment="tex",
            target_path="pubs/paper-1/main.tex",
            diff_filter="python3 scripts/filter.py",
        )
    for bad in [[["v1"]], [["v1", "v2", "v3"]], [["v1", ""]], [["v1", "v1"]]]:
        with pytest.raises(ValidationError):
            LatexStage(
                name="paper-1",
                kind="latex",
                environment="tex",
                target_path="pubs/paper-1/main.tex",
                diffs=bad,
            )


def test_marimohtmlwasmstage():
    s = MarimoHtmlWasmStage(
        name="build-app",
        environment="py",
        notebook_path="notebook.py",
        layout_path="layouts/notebook.grid.json",
        show_code=True,
        include_paths=[
            "processed/all-simulated.csv",
            "figures/naca0012-aoa-*-umag.png",
        ],
        output_dir="app",
    )
    sd = s.to_dvc()
    # We dispatch into the environment ourselves rather than wrapping in
    # xenv, since the assembly step runs outside it
    assert sd["cmd"] == (
        "calkit nb export-marimo-wasm --environment py --no-check --show-code "
        "--layout layouts/notebook.grid.json "
        "--include processed/all-simulated.csv "
        "--include 'figures/naca0012-aoa-*-umag.png' -o app notebook.py"
    )
    # The notebook and layout are deps, and a glob is reduced to its longest
    # non-glob parent so ordering holds before the files exist
    assert "notebook.py" in sd["deps"]
    assert "layouts/notebook.grid.json" in sd["deps"]
    assert "processed/all-simulated.csv" in sd["deps"]
    assert "figures" in sd["deps"]
    assert "figures/naca0012-aoa-*-umag.png" not in sd["deps"]
    # The app is DVC-cached by default, since it's far too big for Git
    assert sd["outs"] == [{"app": {"cache": True}}]
    assert s.app_outputs == [PathOutput(path="app", storage="dvc")]
    # Defaults stay off the command line
    s = MarimoHtmlWasmStage(
        name="build-app",
        environment="py",
        notebook_path="notebook.py",
        output_dir="app",
    )
    assert s.dvc_cmd == (
        "calkit nb export-marimo-wasm --environment py --no-check -o app notebook.py"
    )
    assert s.dvc_deps == ["notebook.py"]
    # Storage is selectable, since a tiny app may belong in Git
    s = MarimoHtmlWasmStage(
        name="build-app",
        environment="py",
        notebook_path="notebook.py",
        output_dir="app",
        output_storage="git",
    )
    assert s.dvc_outs == [{"app": {"cache": False}}]
    # An editable app always shows its code, so asking for both is a mistake
    with pytest.raises(ValidationError):
        MarimoHtmlWasmStage(
            name="build-app",
            environment="py",
            notebook_path="notebook.py",
            mode="edit",
            show_code=True,
            output_dir="app",
        )
    # Writing out a default explicitly asks for nothing we can't do, so it's
    # accepted; this is also what a round trip through model_dump produces
    s = MarimoHtmlWasmStage(
        name="build-app",
        environment="py",
        notebook_path="notebook.py",
        output_dir="app",
        mode="run",
        show_code=False,
    )
    assert MarimoHtmlWasmStage.model_validate(s.model_dump()).mode == "run"
    # Validation runs the notebook, doubling the stage's runtime, so it can
    # be turned off for one that's already executed elsewhere
    s = MarimoHtmlWasmStage(
        name="build-app",
        environment="py",
        notebook_path="notebook.py",
        output_dir="app",
        validate_notebook=False,
    )
    assert " --no-validate" in s.dvc_cmd


def test_mappathsstage_rejects_paths_outside_the_project():
    # A legitimate mapping is unaffected
    s = MapPathsStage(
        name="copy-figures",
        paths=[
            dict(kind="dir-to-dir-replace", src="figures", dest="paper/figs")
        ],
    )
    assert s.paths[0].src == "figures"
    # dir-to-dir-replace deletes its destination, and map-paths is the one
    # stage kind the hub runs itself, so a '../' escape would let a project
    # delete or read outside its own directory
    for bad in [
        dict(kind="dir-to-dir-replace", src="figures", dest="../../victim"),
        dict(kind="dir-to-dir-merge", src="../../secrets", dest="paper/figs"),
        dict(kind="file-to-file", src="/etc/passwd", dest="paper/leak.tex"),
        dict(kind="file-to-dir", src="results.tex", dest="/tmp/exfil"),
    ]:
        with pytest.raises(ValidationError):
            MapPathsStage(name="copy-figures", paths=[bad])


def test_stage_rejects_wdir_outside_the_project():
    # A subdirectory of the project is the point of the field
    s = PythonScriptStage(
        name="run",
        environment="py",
        script_path="run.py",
        wdir="sub",
    )
    assert s.wdir == "sub"
    assert s.to_dvc()["wdir"] == "sub"
    # Unset stays unset rather than defaulting to something
    assert (
        PythonScriptStage(
            name="run", environment="py", script_path="run.py"
        ).wdir
        is None
    )
    # wdir becomes the DVC stage's working directory and is joined with the
    # stage's other paths, so an absolute or escaping value would run the
    # pipeline outside the project
    for bad in ["/etc", "../..", "../sibling", "sub/../../.."]:
        with pytest.raises(ValidationError):
            PythonScriptStage(
                name="run",
                environment="py",
                script_path="run.py",
                wdir=bad,
            )


def test_stage_paths_reject_empty_and_project_root():
    # An empty or blank path is Path('.'), which would otherwise pass every
    # check and silently mean the project root
    for bad in ["", "   "]:
        with pytest.raises(ValidationError):
            PythonScriptStage(name="run", environment="py", script_path=bad)
        with pytest.raises(ValidationError):
            PythonScriptStage(
                name="run", environment="py", script_path="run.py", wdir=bad
            )
    # A path that walks back out and in again is collapsed, so it can't
    # reach a caller still spelled the way it was written
    s = PythonScriptStage(
        name="run",
        environment="py",
        script_path="sub/../run.py",
        wdir="sub/nested/..",
    )
    assert s.script_path == "run.py"
    assert s.wdir == "sub"
    # dir-to-dir-replace deletes its destination before copying, so the
    # project root is never a valid target, however it's spelled
    for bad in ["", ".", "sub/..", "a/../b/.."]:
        with pytest.raises(ValidationError):
            MapPathsStage(
                name="copy",
                paths=[dict(kind="dir-to-dir-replace", src="figs", dest=bad)],
            )
    # The other kinds only copy into their destination, so the project root
    # is a fine target for them
    s = MapPathsStage(
        name="copy",
        paths=[
            dict(kind="file-to-dir", src="sub/README.md", dest="."),
            dict(kind="dir-to-dir-merge", src="figs", dest="."),
        ],
    )
    assert [p.dest for p in s.paths] == [".", "."]


def test_object_inputs_survive_round_trips():
    # An output copied verbatim into another stage's inputs arrives as an
    # object. Its extra keys are kept, so rewriting a stage back to
    # calkit.yaml doesn't quietly drop them.
    stage = PythonScriptStage.model_validate(
        {
            "kind": "python-script",
            "environment": "main",
            "script_path": "s.py",
            "inputs": [{"path": "data.csv", "storage": "dvc"}],
        }
    )
    dumped = stage.inputs[0].model_dump()
    assert dumped == {"path": "data.csv", "storage": "dvc"}
    # Only the path is a dependency, wherever it happens to be stored
    assert stage.dvc_deps == ["s.py", "data.csv"]


def test_json_to_latex_cmd_uses_paths_not_objects():
    # The command interpolates input paths, so an object input has to be
    # unwrapped rather than rendered as its repr
    stage = JsonToLatexStage.model_validate(
        {
            "kind": "json-to-latex",
            "inputs": [
                "a.json",
                {"path": "b.json", "storage": "dvc"},
                {"from_stage_outputs": "compute"},
            ],
            "outputs": ["out.tex"],
        }
    )
    cmd = stage.dvc_cmd
    assert cmd.startswith("calkit latex from-json a.json b.json --output")
    assert "PathInput" not in cmd
    assert "from_stage_outputs" not in cmd
    # A schedule's period file is a dependency, but not data to read
    stage = JsonToLatexStage.model_validate(
        {
            "kind": "json-to-latex",
            "inputs": ["a.json", {"kind": "schedule", "period": "1 day"}],
            "outputs": ["out.tex"],
        }
    )
    period_file = ".calkit/local/current-periods/1-day-utc.txt"
    assert period_file in stage.to_dvc()["deps"]
    assert "current-periods" not in stage.dvc_cmd
    assert " a.json " in stage.dvc_cmd


def test_system_env_can_wrap_a_runtime():
    # A system env says which machine to run on, so it composes with an
    # inner runtime the same way a scheduler env does
    pipeline = Pipeline.model_validate(
        {
            "stages": {
                "sim": {
                    "kind": "python-script",
                    "environment": "cluster:py",
                    "script_path": "s.py",
                    "inputs": ["data/in.csv"],
                    "outputs": ["results/out.csv"],
                },
                "build": {
                    "kind": "shell-command",
                    "environment": "cluster",
                    "command": "make",
                    "outputs": ["build"],
                },
            }
        }
    )
    envs = {
        "cluster": {
            "kind": "system",
            "host": "box.example.org",
            "user": "me",
            "wdir": "/home/me/proj",
        },
        "py": {"kind": "uv", "path": "pyproject.toml"},
        "other": {"kind": "system", "host": "box2.example.org"},
    }
    pipeline.set_stage_scheduler_options(envs)
    # Dispatch to the machine, then activate the runtime there. The
    # command says nothing about which files move: that is worked out from
    # the snapshot and from what the workspace reports it produced, so it
    # cannot fall out of step with the pipeline the way a list threaded
    # through the command would.
    assert pipeline.stages["sim"].xenv_cmd == (
        "calkit xenv -n cluster --no-check -- calkit xenv -n py --no-check --"
    )
    # On its own it just runs the stage on that machine
    assert pipeline.stages["build"].xenv_cmd == (
        "calkit xenv -n cluster --no-check --"
    )
    # A stage that runs here says nothing about transfers
    local = Pipeline.model_validate(
        {
            "stages": {
                "here": {
                    "kind": "python-script",
                    "environment": "py",
                    "script_path": "s.py",
                    "outputs": ["out.csv"],
                }
            }
        }
    )
    local.set_stage_scheduler_options(envs)
    assert local.stages["here"].xenv_cmd == ("calkit xenv -n py --no-check --")
    # The inner env has to be a runtime: another machine or a scheduler
    # would mean two answers to where the stage runs
    for inner in ["other", "sched"]:
        bad = Pipeline.model_validate(
            {
                "stages": {
                    "sim": {
                        "kind": "python-script",
                        "environment": f"cluster:{inner}",
                        "script_path": "s.py",
                    }
                }
            }
        )
        with pytest.raises(ValueError, match="must be a runtime"):
            bad.set_stage_scheduler_options(
                envs | {"sched": {"kind": "slurm", "host": "hpc.edu"}}
            )


def test_dvc_deps_are_unique_per_stage():
    # A generated dvc.yaml lists each dependency once. A stage that names the
    # same path twice otherwise reaches DVC as a duplicate, which it warns
    # about on every run
    def assert_unique(deps: list[str]) -> None:
        assert len(deps) == len(set(deps)), f"duplicates in {deps}"

    # The target is also a common input, e.g. a bib or a figure the document
    # reads, so it arrives as both target_path and an input
    latex = LatexStage(
        name="paper",
        environment="tex",
        target_path="main.tex",
        inputs=["main.tex", "figures/plot.png"],
    )
    assert_unique(latex.dvc_deps)
    # One source copied to two destinations is one dependency, not two
    mapped = MapPathsStage(
        name="copy",
        paths=[
            dict(kind="file-to-file", src="paper/main.tex", dest="out/a.tex"),
            dict(kind="file-to-file", src="paper/main.tex", dest="out/b.tex"),
        ],
    )
    assert_unique(mapped.dvc_deps)
    # The compiled stage is what reaches dvc.yaml
    for stage in [latex, mapped]:
        assert_unique(stage.to_dvc()["deps"])


def test_to_dvc_deps_have_no_duplicates():
    # A script named as its own input reaches the generated stage twice:
    # once through the script_path override and once through inputs
    for stage in [
        PythonScriptStage(
            name="run",
            environment="py",
            script_path="run.py",
            inputs=["run.py", "data/in.csv"],
        ),
        ShellScriptStage(
            name="shell",
            kind="shell-script",
            environment="_system",
            script_path="run.sh",
            inputs=["run.sh"],
        ),
        WordToPdfStage(
            name="doc",
            environment="tex",
            word_doc_path="document.docx",
            inputs=["document.docx"],
        ),
    ]:
        deps = stage.to_dvc()["deps"]
        assert len(deps) == len(set(deps)), f"duplicates in {deps}"


def test_markdownstage():
    # The file's blocks become their own stages with their own outputs, so
    # the stage standing in for them has none, e.g., when the hub lists
    # what each stage produces without expanding Markdown first
    s = MarkdownStage(
        target_path="docs/main.md",
        pdf={"output_path": "docs/main.pdf", "environment": "tex"},
    )
    assert s.outputs is None
    assert s.dvc_outs == []
    assert s.dvc_out_paths == []


def test_references_check_stage(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "paper").mkdir()
    (tmp_path / "paper" / "main.tex").write_text(
        "\\input{results}\n\\input{intro}\n\\bibliography{refs}\n"
        "\\includegraphics{fig}\n"
    )
    (tmp_path / "paper" / "intro.tex").write_text("\\cite{a}\n")
    (tmp_path / "paper" / "refs.bib").write_text("")
    (tmp_path / "paper" / "fig.png").write_text("")
    (tmp_path / "calkit.yaml").write_text(
        "references:\n  - path: declared.bib\n"
    )
    # No environment or output needed: it runs where Calkit is, the report
    # goes beside other generated files, stored with Git, and the
    # responses it's based on beside it, in DVC, kept between runs
    stage = ReferencesCheckStage(
        kind="references-check", target_path="paper/main.tex"
    )
    assert stage.environment == "_system"
    report = ".calkit/reference-checks/paper/main.tex.json"
    responses = ".calkit/reference-checks/paper/main.tex.responses.json"
    assert stage.dvc_cmd == (
        f"calkit check references paper/main.tex --output {report}"
        f" --responses {responses}"
    )
    assert stage.dvc_outs == [
        {report: dict(cache=False, persist=False)},
        {responses: dict(cache=True, persist=True)},
    ]
    # A file a stage generates is an input before it's first made, so the
    # check runs after that stage, and the bibliography the document names
    # is used instead of the declared one, while a figure isn't an input
    stage.preprocess(
        str(tmp_path), is_output=lambda p: p == "paper/results.tex"
    )
    assert stage.dvc_deps == [
        "paper/main.tex",
        "paper/intro.tex",
        "paper/refs.bib",
        "paper/results.tex",
    ]
    # So it reads nothing from calkit.yaml
    declared = {"description": "A paper", "references": ["declared.bib"]}
    assert stage.get_file_parts(declared) == []
    # A file \import brings in is read, so it's an input too
    (tmp_path / "paper" / "sections").mkdir()
    (tmp_path / "paper" / "sections" / "methods.tex").write_text("\\cite{b}\n")
    (tmp_path / "paper" / "main.tex").write_text(
        "\\import{sections/}{methods}\n\\bibliography{refs}\n"
    )
    stage.preprocess(str(tmp_path), is_output=lambda p: False)
    assert "paper/sections/methods.tex" in stage.dvc_deps
    # A document naming no bibliography falls back to the declared ones, so
    # it depends on which those are, rather than all of calkit.yaml
    (tmp_path / "paper" / "main.tex").write_text("\\cite{a}\n")
    stage.preprocess(str(tmp_path), is_output=lambda p: False)
    assert stage.dvc_deps == ["paper/main.tex", "declared.bib"]
    part = ".calkit/local/file-parts/calkit.yaml/reference-collections.json"
    assert stage.get_file_parts(declared) == [part]
    stage._file_parts = stage.get_file_parts(declared)
    assert stage.dvc_deps == ["paper/main.tex", part, "declared.bib"]
    # A PDF depends on the source a stage builds it from, and a .bib on
    # nothing else
    (tmp_path / "calkit.yaml").write_text(
        "pipeline:\n"
        "  stages:\n"
        "    paper:\n"
        "      kind: latex\n"
        "      target_path: paper/main.tex\n"
        "      environment: tex\n"
        "references:\n"
        "  - path: declared.bib\n"
    )
    pdf = ReferencesCheckStage(
        kind="references-check", target_path="paper/main.pdf"
    )
    pdf.preprocess(str(tmp_path), is_output=lambda p: False)
    assert pdf.dvc_deps == [
        "paper/main.pdf",
        "paper/main.tex",
        "declared.bib",
    ]
    bib = ReferencesCheckStage(
        kind="references-check", target_path="paper/refs.bib"
    )
    bib.preprocess(str(tmp_path), is_output=lambda p: False)
    assert bib.dvc_deps == ["paper/refs.bib"]
    # A declared output is where the report goes, with the responses
    # beside it, and declaring theirs too sets how they're stored
    custom = ReferencesCheckStage(
        kind="references-check",
        target_path="a b.tex",
        offline=True,
        outputs=[
            "checks/refs.json",
            PathOutput(
                path="checks/refs.responses.json",
                storage="git",
                delete_before_run=False,
            ),
        ],
    )
    assert custom.dvc_cmd == (
        "calkit check references 'a b.tex' --output checks/refs.json"
        " --responses checks/refs.responses.json --offline"
    )
    assert custom.dvc_outs == [
        {"checks/refs.json": dict(cache=False, persist=False)},
        {"checks/refs.responses.json": dict(cache=False, persist=True)},
    ]
    # A named environment, e.g., a remote one, runs the check there
    remote = ReferencesCheckStage(
        kind="references-check", target_path="a.tex", environment="py"
    )
    assert remote.dvc_cmd.startswith(
        "calkit xenv -n py --no-check -- calkit check references a.tex"
    )
    # What the check writes is derived, not added to what's declared
    assert stage.outputs == []
    assert [out.path for out in stage.check_outputs] == [report, responses]
    assert custom.check_outputs == []


def test_get_document_paths():
    from calkit.models.pipeline import get_document_paths

    for stage, expected in [
        (
            {"kind": "latex", "target_path": "paper/main.tex", "wdir": "w"},
            ("w/paper/main.tex", "w/paper/main.pdf"),
        ),
        (
            {"kind": "latex", "target_path": "a.tex", "output_dir": "build"},
            ("a.tex", "build/a.pdf"),
        ),
        ({"kind": "typst", "target_path": "t.typ"}, ("t.typ", "t.pdf")),
        (
            {"kind": "typst", "target_path": "t.typ", "output_path": "o.pdf"},
            ("t.typ", "o.pdf"),
        ),
        (
            {"kind": "word-to-pdf", "word_doc_path": "d.docx"},
            ("d.docx", "d.pdf"),
        ),
        # Quarto and MyST build no one file, and Markdown only with a PDF
        ({"kind": "quarto", "target_path": "q.qmd"}, ("q.qmd", None)),
        ({"kind": "myst", "target_path": "m.md"}, ("m.md", None)),
        ({"kind": "markdown", "target_path": "R.md"}, ("R.md", None)),
        (
            {
                "kind": "markdown",
                "target_path": "R.md",
                "pdf": {"environment": "t"},
            },
            ("R.md", "R.pdf"),
        ),
        # Not a document, or not a stage
        ({"kind": "python-script", "script_path": "x.py"}, (None, None)),
        ({"kind": "latex"}, (None, None)),
        ("latex", (None, None)),
    ]:
        assert get_document_paths(stage) == expected, stage


def test_htcondor_stages() -> None:
    envs: dict[str, dict] = {
        "osp": {"kind": "htcondor"},
        "cluster": {"kind": "slurm"},
        "py": {"kind": "uv", "path": "pyproject.toml"},
        "ml": {"kind": "matlab", "version": "R2024b"},
        "any": {"kind": "switch", "switch": [{"use": "osp"}]},
    }
    base = {
        "kind": "python-script",
        "script_path": "run.py",
        "environment": "osp:py",
        "outputs": [
            "out.txt",
            {"path": "state.txt", "delete_before_run": False},
        ],
        "scheduler": {"options": ['+JobDurationCategory="Long"']},
    }

    def get_cmd(**changes) -> str:
        pipeline = Pipeline.model_validate({"stages": {"s": base | changes}})
        pipeline.set_stage_scheduler_options(environments=envs)
        return pipeline.stages["s"].to_dvc()["cmd"]

    # Outputs that are kept are sent too, and options can have quotes
    for env_name in ["osp:py", "any:py"]:
        cmd = get_cmd(environment=env_name)
        assert "--out out.txt" in cmd and "--keep-out state.txt" in cmd
        assert "--option '+JobDurationCategory=\"Long\"'" in cmd
    # Other schedulers' commands are as they were
    options = {"options": ["--mem=1G"]}
    cmd = get_cmd(environment="cluster:py", scheduler=options)
    assert "--keep-out" not in cmd and "--option --mem=1G" in cmd
    for changes, match in [
        ({"wdir": "sub"}, "sets 'wdir'"),
        ({"environment": "osp:ml"}, "of kind 'matlab'"),
        ({"environment": "any:ml"}, "of kind 'matlab'"),
        (
            {"kind": "jupyter-notebook", "notebook_path": "a.ipynb"},
            "only stages of kind",
        ),
    ]:
        changed = {k: v for k, v in base.items() if k != "script_path"}
        with pytest.raises(ValueError, match=match):
            if "kind" in changes:
                pipeline = Pipeline.model_validate(
                    {"stages": {"s": changed | changes}}
                )
                pipeline.set_stage_scheduler_options(environments=envs)
            else:
                get_cmd(**changes)
