"""Tests for ``calkit.composites``."""

import os
import shutil
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import calkit

TEST_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "test")


def make_project(path: Path) -> None:
    """A project with a deck, exported to a PDF a paper shows, and a
    Quarto report, all showing a stage's figure and value.
    """
    for folder in ["slides", "paper", "figures", "results", "notes"]:
        os.makedirs(path / folder, exist_ok=True)
    shutil.copy(
        os.path.join(TEST_DIR, "components.pptx"), path / "slides/talk.pptx"
    )
    shutil.copy(
        os.path.join(TEST_DIR, "components.pptx"), path / "notes/linked.pptx"
    )
    shutil.copy(
        os.path.join(TEST_DIR, "slides.pptx"), path / "notes/plain.pptx"
    )
    (path / "figures/plot.png").write_bytes(b"png")
    (path / "results/stats.json").write_text('{"gain": 0.123}')
    (path / "slides/talk.pdf").write_bytes(b"pdf")
    (path / "paper/main.tex").write_text(
        "\\documentclass{article}\n\\usepackage{calkit}\n"
        "\\begin{document}\n"
        "Gain \\ckvalue[.2f]{results/stats.json}{gain}.\n"
        "\\ckfigure{slides/talk.pdf}\n"
        "\\end{document}\n"
    )
    (path / "report.qmd").write_text(
        "Gain {{< ckvalue results/stats.json gain .1f >}}.\n\n"
        '::: {.ckfigure src="figures/plot.png"}\n:::\n'
    )
    with open(path / "calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "pipeline": {
                    "stages": {
                        "stats": {
                            "kind": "python-script",
                            "script_path": "stats.py",
                            "environment": "py",
                            "outputs": [
                                "figures/plot.png",
                                "results/stats.json",
                                "results/cases.csv",
                            ],
                        },
                        "export-talk": {
                            "kind": "pptx-export",
                            "source_path": "slides/talk.pptx",
                            "environment": "lo",
                            "outputs": ["slides/talk.pdf"],
                        },
                        "build-paper": {
                            "kind": "latex",
                            "target_path": "paper/main.tex",
                            "environment": "tex",
                        },
                    }
                },
            },
            f,
        )
    subprocess.run(["git", "init", "-q"], cwd=path, check=True)
    subprocess.run(["git", "add", "notes"], cwd=path, check=True)


def test_get_components(tmp_path: Path) -> None:
    from calkit.composites import Component, get_components

    make_project(tmp_path)
    assert get_components("slides/talk.pptx", str(tmp_path)) == [
        Component("figure", "figures/plot.png"),
        Component("value", "results/stats.json", "gain", "+.2f"),
        Component("table", "results/cases.csv"),
    ]
    assert get_components("paper/main.tex", str(tmp_path)) == [
        Component("value", "results/stats.json", "gain", ".2f"),
        Component("figure", "slides/talk.pdf"),
    ]
    assert get_components("report.qmd", str(tmp_path)) == [
        Component("value", "results/stats.json", "gain", ".1f"),
        Component("figure", "figures/plot.png"),
    ]
    assert get_components("notes/plain.pptx", str(tmp_path)) == []
    with pytest.raises(FileNotFoundError, match="doesn't exist"):
        get_components("missing.pptx", str(tmp_path))
    with pytest.raises(ValueError, match="isn't a PowerPoint"):
        get_components("results/stats.json", str(tmp_path))


def test_list_composites(tmp_path: Path) -> None:
    from calkit.composites import list_composites

    make_project(tmp_path)
    with open(tmp_path / "dvc.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "stages": {
                    "export-talk": {
                        "cmd": "x",
                        "deps": ["slides/talk.pptx"],
                        "outs": [{"slides/talk.pdf": {"cache": False}}],
                    },
                    "build-paper": {
                        "cmd": "x",
                        "deps": ["paper/main.tex"],
                        "outs": [{"paper/main.pdf": {"cache": False}}],
                    },
                }
            },
            f,
        )
    # A tracked deck with no links isn't one
    assert [c.to_dict() for c in list_composites(str(tmp_path))] == [
        {
            "path": "notes/linked.pptx",
            "format": "powerpoint",
            "components": 3,
            "stage": None,
            "outputs": [],
        },
        {
            "path": "paper/main.tex",
            "format": "latex",
            "components": 2,
            "stage": "build-paper",
            "outputs": ["paper/main.pdf"],
        },
        {
            "path": "slides/talk.pptx",
            "format": "powerpoint",
            "components": 3,
            "stage": "export-talk",
            "outputs": ["slides/talk.pdf"],
        },
    ]


def test_describe_composite(tmp_path: Path) -> None:
    from calkit.composites import describe_composite

    make_project(tmp_path)
    status = MagicMock(errors=[], stale_stage_names=["stats"])
    with patch("calkit.pipeline.get_status", return_value=status) as get:
        tree = describe_composite("paper/main.tex", str(tmp_path))
    assert get.call_args.kwargs["targets"] == [
        "build-paper",
        "export-talk",
        "stats",
    ]
    assert tree["stage"] == "build-paper"
    assert tree["up_to_date"] is True
    value, figure = tree["components"]
    assert value["path"] == "results/stats.json"
    assert value["stage"] == "stats"
    assert value["up_to_date"] is False
    assert figure["stage"] == "export-talk"
    # The PDF is expanded into the deck it's exported from
    nested = figure["composite"]
    assert nested["path"] == "slides/talk.pptx"
    assert nested["outputs"] == []
    assert [c["path"] for c in nested["components"]] == [
        "figures/plot.png",
        "results/stats.json",
        "results/cases.csv",
    ]
    assert all(c["up_to_date"] is False for c in nested["components"])
    status.errors = ["broken"]
    with patch("calkit.pipeline.get_status", return_value=status):
        with pytest.raises(RuntimeError, match="broken"):
            describe_composite("paper/main.tex", str(tmp_path))
