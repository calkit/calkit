import base64
import os
import shutil
import zipfile
from pathlib import Path

import git
import pytest
import requests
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


def test_update_pptx_outside_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import calkit.hub
    from calkit.cli.main.core import app
    from calkit.pptx import Presentation

    def update(*args: str, code: int = 0) -> str:
        result = CliRunner().invoke(app, ["office", "update-pptx", *args])
        assert result.exit_code == code, result.output
        return result.output

    def make_project(path: Path, gain: float, info: str, url: str) -> None:
        (path / "figures").mkdir(parents=True)
        (path / "results").mkdir()
        Image.new("RGB", (600, 200), "orange").save(path / "figures/plot.png")
        (path / "results/stats.json").write_bytes(b'{"gain": %.1f}' % gain)
        (path / "results/cases.csv").write_bytes(b"a,b\n1,2\n")
        (path / "calkit.yaml").write_text(info)
        repo = git.Repo.init(path)
        with repo.config_writer() as config:
            config.set_value("user", "name", "Test")
            config.set_value("user", "email", "test@test.com")
        repo.create_remote("origin", url)
        repo.git.add(A=True)
        repo.git.commit("-m", "Add")

    def get_sources() -> dict:
        sources = Presentation("deck.pptx").get_sources()
        assert sources is not None
        return sources

    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv(calkit.core.USER_HOME_ENV_VAR, str(home))
    hub_files: dict[str, bytes] = {}
    calls: list[tuple[str, bool]] = []
    private = False

    def get(path: str, params=None, auth: bool = True, **kwargs) -> dict:
        calls.append((path, auth))
        if private and not auth:
            raise requests.HTTPError("403: No access")
        path = path.removeprefix("/projects/me/proj")
        if not path:
            return {"git_repo_url": "https://github.com/me/proj.git"}
        name = path.removeprefix("/contents/")
        if name not in hub_files:
            raise requests.HTTPError("404: Not found")
        content = base64.b64encode(hub_files[name]).decode()
        return {"content": content, "commit_sha": "abc123"}

    monkeypatch.setattr(calkit.hub, "get", get)
    monkeypatch.setattr(calkit.hub, "get_hub_url", lambda: "https://calkit.io")
    proj = home / "calkit" / "proj"
    make_project(
        proj, 1.5, "owner: me\nname: proj\n", "git@github.com:me/proj.git"
    )
    other = home / "calkit" / "other"
    make_project(
        other,
        9.5,
        "owner: me\nname: other\n",
        "https://github.com/me/other",
    )
    # The deck says which repo it's from too, by its web URL
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    fixture = os.path.join(
        os.path.dirname(__file__), "..", "..", "..", "test", "components.pptx"
    )
    shutil.copy(fixture, downloads / "deck.pptx")
    monkeypatch.chdir(proj)
    update(str(downloads / "deck.pptx"))
    monkeypatch.chdir(downloads)
    sources = get_sources()
    assert sources["git_repo_url"] == "https://github.com/me/proj"
    assert "path" not in sources
    # Kept elsewhere, it's updated from its project on this machine
    (proj / "results/stats.json").write_bytes(b'{"gain": 2.5}')
    output = update("deck.pptx")
    assert f"Using project in {os.path.realpath(proj)}" in output
    assert "2 of 4 linked shapes were out of date" in output
    # Another project's files can have the same paths, so it's not filled
    # from those unless asked
    original = Path("deck.pptx").read_bytes()
    monkeypatch.chdir(other)
    output = update(str(downloads / "deck.pptx"), code=1)
    assert "is from calkit://calkit.io/me/proj, not" in output
    assert "--relink" in output
    monkeypatch.chdir(downloads)
    output = update("deck.pptx", "--project-dir", str(other), code=1)
    assert "--relink" in output
    assert Path("deck.pptx").read_bytes() == original
    # Nor from the one whose folder it was saved in
    shutil.copy("deck.pptx", other / "copy.pptx")
    assert "0 of 4" in update(str(other / "copy.pptx"))
    update("deck.pptx", "--project-dir", str(other), "--relink")
    pres = Presentation("deck.pptx")
    assert pres.get_project() == "calkit://calkit.io/me/other"
    assert get_sources()["git_repo_url"] == "https://github.com/me/other"
    # A renamed one is found by its repo, and links are renamed with it
    Path("deck.pptx").write_bytes(original)
    (proj / "calkit.yaml").write_text("owner: me\nname: renamed\n")
    update("deck.pptx")
    assert Presentation("deck.pptx").get_project() == (
        "calkit://calkit.io/me/renamed"
    )
    # Not on this machine, it's read from the hub, without logging in for a
    # public project
    Path("deck.pptx").write_bytes(original)
    assert not calls
    monkeypatch.setenv("HOME", str(tmp_path / "empty"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "empty"))
    monkeypatch.setenv(calkit.core.USER_HOME_ENV_VAR, str(tmp_path / "empty"))
    output = update("deck.pptx", code=1)
    assert "failed to get calkit.yaml" in output
    assert "clone https://github.com/me/proj" in output
    for path in ["figures/plot.png", "results/cases.csv"]:
        hub_files[path] = (proj / path).read_bytes()
    hub_files["calkit.yaml"] = b"title: Test\n"
    hub_files["results/stats.json"] = b'{"gain": 3.5}'
    calls.clear()
    output = update("deck.pptx")
    assert "Using files last pushed to calkit://calkit.io/me/proj" in output
    assert "2 of 4" in output
    assert not any(auth for _, auth in calls)
    sources = get_sources()
    assert (sources["commit"], sources["dirty"]) == ("abc123", False)
    assert sources["git_repo_url"] == "https://github.com/me/proj"
    assert Presentation("deck.pptx").get_project() == (
        "calkit://calkit.io/me/proj"
    )
    private = True
    calls.clear()
    assert "0 of 4" in update("deck.pptx")
    assert [auth for _, auth in calls] == [False] + [True] * 5
    # A hub that isn't the one in use isn't asked, since a deck can name any
    calls.clear()
    monkeypatch.setattr(
        calkit.hub, "get_hub_url", lambda: "https://hub.example.edu"
    )
    output = update("deck.pptx", code=1)
    assert "its hub isn't the one in use" in output
    assert not calls
