import subprocess
import sys
from typing import Any

import pytest

import calkit.export
from calkit.models.pipeline import (
    InkscapeExportStage,
    ManualStepStage,
    Pipeline,
)


def test_export_stage():
    # Every app that exports has its own stage kind, except slides, which
    # either of two apps exports
    kinds = [e.kind for e in calkit.export.exporters()]
    assert kinds == [
        "inkscape-export",
        "gimp-export",
        "pptx-export",
        "pptx-export",
    ]
    for source, output, app, kind in [
        # An app that can, does it as the pipeline runs
        ("figs/setup.svg", "paper/setup.png", None, "inkscape-export"),
        ("figs/setup.svg", "paper/setup.pdf", "inkscape", "inkscape-export"),
        ("figs/photo.xcf", "paper/photo.png", "GIMP", "gimp-export"),
        ("figs/setup.pptx", "paper/setup.pdf", None, "pptx-export"),
        # including when it's named for the app the source is made in
        ("figs/setup.pptx", "paper/setup.png", "PowerPoint", "pptx-export"),
        ("figs/setup.pptm", "paper/setup.png", "LibreOffice", "pptx-export"),
        # One that can't is a manual step
        ("figs/photo.psd", "paper/photo.png", "Photoshop", "manual-step"),
        ("figs/setup.svg", "paper/setup.jpg", None, "manual-step"),
        ("figs/setup.pptx", "paper/setup.svg", "PowerPoint", "manual-step"),
        ("figs/setup.key", "paper/setup.pdf", "Keynote", "manual-step"),
        # The old binary format can't be prepared for cropping
        ("figs/setup.ppt", "paper/setup.pdf", None, "manual-step"),
        # and so is one the person exports with another app
        ("figs/setup.svg", "paper/setup.png", "Illustrator", "manual-step"),
        ("figs/notes", "paper/notes.png", None, "manual-step"),
    ]:
        stage = calkit.export.export_stage(source, output, app=app)
        assert stage["kind"] == kind, (source, output, app)
        # A deck's starts at its first slide
        expected: list = [output]
        if kind == "pptx-export":
            expected = [{"path": output, "slide": 1}]
        assert stage["outputs"] == expected
        # What it makes is a stage calkit.yaml can have
        Pipeline.model_validate({"stages": {"export": stage}})
    assert calkit.export.export_stage(
        "figs/photo.psd", "paper/photo.png", app=" Photoshop "
    ) == {
        "kind": "manual-step",
        "message": "In Photoshop, export paper/photo.png from figs/photo.psd",
        "inputs": ["figs/photo.psd"],
        "outputs": ["paper/photo.png"],
        "open": {"app": "Photoshop", "path": "figs/photo.psd"},
    }
    assert calkit.export.export_stage("a.psd", "b.png") == {
        "kind": "manual-step",
        "message": "Export b.png from a.psd",
        "inputs": ["a.psd"],
        "outputs": ["b.png"],
    }
    # Named after what it makes
    for output, name in [
        ("paper/Setup Final.png", "export-setup-final"),
        ("paper/__.png", "export-figure"),
        ("fig", "export-fig"),
    ]:
        assert calkit.export.export_stage_name(output) == name


@pytest.mark.skipif(sys.platform == "win32", reason="Fake app is a script")
def test_exporter_here(tmp_path, monkeypatch):
    inkscape = calkit.export.INKSCAPE
    # Found where its installer puts it, and asked its version
    fake = tmp_path / "inkscape"
    fake.write_text(
        f"#!{sys.executable}\nprint('Inkscape 1.3.2 (091e20e, 2023-11-25)')\n"
    )
    fake.chmod(0o755)
    monkeypatch.setattr(
        inkscape,
        "executables",
        ["calkit-test-no-such-inkscape", str(fake)],
    )
    assert inkscape.find_executable() == str(fake)
    assert inkscape.version() == "1.3.2"
    # and what a run of its stage records
    stage = InkscapeExportStage(source_path="a.svg", outputs=["a.png"])
    assert stage.get_app_versions() == {"inkscape": "1.3.2"}
    # A stage that runs no such app records nothing more
    assert ManualStepStage(message="Do it").get_app_versions() == {}
    # Not installed
    monkeypatch.setattr(
        inkscape, "executables", ["calkit-test-no-such-inkscape"]
    )
    assert inkscape.find_executable() is None
    assert inkscape.version() is None
    assert stage.get_app_versions() == {"inkscape": None}
    # In an environment, it's the one there, whatever machine the stage
    # also names, but in a machine alone it's still the system's
    monkeypatch.chdir(tmp_path)
    (tmp_path / "calkit.yaml").write_text(
        "environments:\n"
        "  img: {kind: docker, image: inkscape}\n"
        "  here: {kind: system}\n"
    )
    cmds = []

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        cmds.append(cmd)
        return subprocess.CompletedProcess(
            cmd, 0, stdout="Inkscape 1.4.2 (ebf0e940d0, 2025-05-08)\n"
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    for env_name in ["img", "here:img"]:
        stage = InkscapeExportStage(
            source_path="a.svg", outputs=["a.png"], environment=env_name
        )
        assert stage.get_app_versions() == {"inkscape": "1.4.2"}
    assert (
        cmds
        == [
            ["calkit", "xenv", "-n", "img", "--no-check", "--"]
            + ["inkscape", "--version"]
        ]
        * 2
    )
    stage = InkscapeExportStage(
        source_path="a.svg", outputs=["a.png"], environment="here"
    )
    assert stage.get_app_versions() == {"inkscape": None}
    assert len(cmds) == 2
    # An app that can't run in one has no version there, nor does one whose
    # version command fails, whatever it prints
    assert calkit.export.POWERPOINT.version(env_name="img") is None
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, **kwargs: subprocess.CompletedProcess(
            cmd, 1, stdout="Inkscape 1.4.2\n"
        ),
    )
    assert inkscape.version(env_name="img") is None


def test_get_slide_environment() -> None:
    image = calkit.export.LIBREOFFICE_IMAGE
    new = {"kind": "docker", "image": f"{image}:0.1.0"}
    for envs, expected in [
        # Added the first time
        ({}, ("libreoffice", new)),
        # and reused after, by whatever name, at whatever release
        (
            {"py": {"kind": "uv"}, "lo": {"kind": "docker", "image": image}},
            ("lo", None),
        ),
        (
            {"x": {"kind": "docker", "image": f"{image}@sha256:ab"}},
            ("x", None),
        ),
        # without taking a name that's taken
        (
            {
                "libreoffice": {"kind": "system"},
                "libreoffice-2": {"kind": "docker", "image": "other"},
            },
            ("libreoffice-3", new),
        ),
    ]:
        assert (
            calkit.export.get_slide_environment({"environments": envs})
            == expected
        )


def test_get_local_slide_environment(monkeypatch) -> None:
    def installed(*names: str) -> None:
        monkeypatch.setattr(
            calkit.export.Exporter,
            "find_executable",
            lambda self: f"/bin/{self.name}" if self.name in names else None,
        )

    # PowerPoint first, then LibreOffice, then Calkit's image in Docker
    installed("powerpoint", "libreoffice")
    assert calkit.export.get_local_slide_environment({}) == (
        "powerpoint",
        {"kind": "system", "requirements": ["powerpoint"]},
    )
    installed("libreoffice")
    assert calkit.export.get_local_slide_environment({}) == (
        "libreoffice",
        {"kind": "system", "requirements": ["libreoffice"]},
    )
    installed()
    name, env = calkit.export.get_local_slide_environment({})
    assert env is not None and env["kind"] == "docker"
    # One the project has already is used, and a taken name isn't
    installed("powerpoint")
    envs = {
        "slides": {"kind": "system", "requirements": ["powerpoint"]},
    }
    assert calkit.export.get_local_slide_environment(
        {"environments": envs}
    ) == ("slides", None)
    envs = {"powerpoint": {"kind": "uv", "path": "pyproject.toml"}}
    assert (
        calkit.export.get_local_slide_environment({"environments": envs})[0]
        == "powerpoint-2"
    )


def test_get_mermaid_font_family(tmp_path) -> None:
    diagram = tmp_path / "flow.mmd"
    config = tmp_path / "mermaid.json"
    get = calkit.export.get_mermaid_font_family
    # The first family the diagram's frontmatter lists, unless it lets the
    # browser pick
    for front, family in [
        (
            "themeVariables:\n    fontFamily: '\"Charis SIL\", serif'",
            "Charis SIL",
        ),
        ("fontFamily: Charis SIL, serif", "Charis SIL"),
        ("fontFamily: \"'Libertinus Serif'\"", "Libertinus Serif"),
        ("fontFamily: serif", None),
        ("theme: base", None),
    ]:
        diagram.write_text(
            f"---\nconfig:\n  {front}\n---\nflowchart LR\n  A --> B\n"
        )
        assert get(str(diagram)) == family
    # Or else its config file's
    config.write_text('{"themeVariables": {"fontFamily": "Charis SIL"}}')
    assert get(str(diagram), str(config)) == "Charis SIL"
    diagram.write_text(
        "---\nconfig:\n  fontFamily: Gentium\n---\nflowchart LR\n"
    )
    assert get(str(diagram), str(config)) == "Gentium"
    diagram.write_text("flowchart LR\n  A --> B\n")
    assert get(str(diagram), str(config)) == "Charis SIL"
    # Nothing it can't read names one
    assert get(str(diagram)) is None
    assert get(str(tmp_path / "missing.mmd")) is None
    config.write_text("{not json")
    assert get(str(diagram), str(config)) is None
    diagram.write_text("---\nconfig: [\n---\nflowchart LR\n")
    assert get(str(diagram)) is None
