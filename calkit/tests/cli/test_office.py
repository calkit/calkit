import os
import shutil
import zipfile
from pathlib import Path

import pytest
from PIL import Image
from typer.testing import CliRunner


def test_update_pptx_figures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from calkit.cli.main.core import app

    monkeypatch.chdir(tmp_path)
    shutil.copy(
        os.path.join(
            os.path.dirname(__file__), "..", "..", "..", "test", "figures.pptx"
        ),
        "deck.pptx",
    )
    Image.new("RGB", (600, 200), "orange").save("wide.png")
    original = Path("deck.pptx").read_bytes()
    # A slide's only picture and one named on a slide with two, in place
    result = CliRunner().invoke(
        app,
        [
            "office",
            "update-pptx-figures",
            "deck.pptx",
            "-f",
            "1=wide.png",
            "--figure",
            "2:Logo=wide.png",
        ],
    )
    assert result.exit_code == 0, result.output
    with zipfile.ZipFile("deck.pptx") as z:
        stored = [z.read(n) for n in z.namelist() if "/media/calkit-" in n]
    assert stored == [Path("wide.png").read_bytes()]
    # Or into another file
    Path("deck.pptx").write_bytes(original)
    result = CliRunner().invoke(
        app,
        ["office", "update-pptx-figures", "deck.pptx", "-f", "1=wide.png"]
        + ["-o", "out/deck.pptx"],
    )
    assert result.exit_code == 0, result.output
    assert Path("deck.pptx").read_bytes() == original
    assert Path("out/deck.pptx").is_file()
    # What it can't do says why
    for spec, error in [
        ("two=wide.png", "should be SLIDE:PICTURE=FIGURE"),
        ("2=wide.png", "has 2 pictures"),
        ("1:Nope=wide.png", "no picture named 'Nope'"),
    ]:
        result = CliRunner().invoke(
            app, ["office", "update-pptx-figures", "deck.pptx", "-f", spec]
        )
        assert result.exit_code != 0
        assert error in result.output
    assert Path("deck.pptx").read_bytes() == original


def test_update_pptx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from calkit.cli.main.core import app

    def update(*args: str):
        return CliRunner().invoke(app, ["office", "update-pptx", *args])

    monkeypatch.chdir(tmp_path)
    test_dir = os.path.join(
        os.path.dirname(__file__), "..", "..", "..", "test"
    )
    shutil.copy(os.path.join(test_dir, "components.pptx"), "deck.pptx")
    shutil.copy(os.path.join(test_dir, "figures.pptx"), "plain.pptx")
    # Each linked shape it updates is listed
    os.makedirs("figures")
    os.makedirs("results")
    Image.new("RGB", (600, 200), "orange").save("figures/plot.png")
    Path("results/stats.json").write_text('{"gain": 1.5}')
    Path("results/cases.csv").write_text("a,b\n1,2\n")
    result = update("deck.pptx")
    assert result.exit_code == 0, result.output
    assert "Updated figures/plot.png on slide 1's 'Picture 1'" in (
        result.output
    )
    assert "Updated results/stats.json (gain) on slide 1's" in result.output
    assert "4 of 4 linked shapes were out of date" in result.output
    result = update("deck.pptx")
    assert "0 of 4" in result.output
    # A deck with no links says how to make one
    result = update("plain.pptx")
    assert result.exit_code == 0, result.output
    assert "link a shape" in result.output
    # One open in PowerPoint is left alone, and errors say where
    Path("~$deck.pptx").write_text("")
    result = update("deck.pptx")
    assert result.exit_code != 0 and "open in PowerPoint" in result.output
    # As is one open that another would be written to
    result = update("plain.pptx", "-o", "deck.pptx")
    assert result.exit_code != 0 and "deck.pptx is open" in result.output
    os.remove("~$deck.pptx")
    os.remove("results/stats.json")
    result = update("deck.pptx")
    assert result.exit_code != 0
    assert "results/stats.json doesn't exist" in result.output
