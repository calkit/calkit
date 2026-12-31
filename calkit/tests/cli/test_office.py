import base64
import json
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
    from calkit.pptx import Presentation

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
    # One locked to a version is left alone, saying so
    pres = Presentation("deck.pptx")
    pres.link(
        1,
        pres.get_shapes(1)[0],
        "calkit:figures/plot.png?kind=figure&rev=v1",
    )
    pres.save("locked.pptx")
    Image.new("RGB", (600, 200), "blue").save("figures/plot.png")
    result = update("locked.pptx")
    assert (
        "Left figures/plot.png on slide 1's 'figures/plot.png': locked to v1"
        in (result.output)
    )
    assert "0 of 3" in result.output and "and 1 locked" in result.output
    # A deck with no links says how to make one
    result = update("plain.pptx")
    assert result.exit_code == 0, result.output
    assert "link a shape" in result.output
    # One that names a project may have lost them, e.g., to LibreOffice
    pres = Presentation("plain.pptx")
    pres.set_project("calkit://calkit.io/alice/wake")
    pres.save("lost.pptx")
    for command in ["update-pptx", "check-pptx"]:
        result = CliRunner().invoke(app, ["office", command, "lost.pptx"])
        assert result.exit_code == 0, result.output
        assert "lost.pptx was used with alice/wake" in result.output
        assert "connect-pptx lost.pptx" in result.output
        assert "link a shape" not in result.output
    # Shapes' names have their links too, and LibreOffice keeps those, so
    # links come back with a warning about the ones in sentences
    pres = Presentation("deck.pptx")
    links = [(s.inline, s.component.tag) for s in pres.get_linked_shapes()]
    for shape in pres.get_shapes(1) + pres.get_shapes(2):
        for parent in shape.iter():
            for el in parent.findall("./{*}custDataLst"):
                parent.remove(el)
            for el in parent.findall("./{*}fld"):
                el.tag = el.tag.replace("}fld", "}r")
                el.attrib.clear()
    pres.record_components = lambda: False  # type: ignore[method-assign]
    pres.save("restored.pptx")
    n_shapes = sum(not inline for inline, _ in links)
    assert 0 < n_shapes < len(links)
    result = CliRunner().invoke(app, ["office", "check-pptx", "restored.pptx"])
    assert f"{n_shapes} restored from shapes' names" in result.output
    assert "Slide 1, figures/plot.png: figures/plot.png from" in result.output
    result = update("restored.pptx")
    assert result.exit_code == 0, result.output
    assert f"{n_shapes} restored from shapes' names" in result.output
    assert [
        s.component.tag
        for s in Presentation("restored.pptx").get_linked_shapes()
    ] == [tag for inline, tag in links if not inline]
    assert "restored" not in update("restored.pptx").output.replace(
        "restored.pptx", ""
    )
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


def test_connect_pptx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from calkit.cli.main.core import app
    from calkit.pptx import Presentation
    from calkit.presentations import get_figure_tag
    from calkit.tests.test_pptx_links import make_linkable_project, strip_links

    def link(*args: str):
        return CliRunner().invoke(app, ["office", "connect-pptx", *args])

    deck = make_linkable_project(tmp_path / "proj")
    strip_links(deck)
    monkeypatch.chdir(tmp_path / "proj")
    # What matches is listed, and only connected when confirmed
    result = link("deck.pptx", "--json")
    assert result.exit_code == 0, result.output
    assert '"kind": "table"' in result.output
    result = link("deck.pptx")
    assert result.exit_code == 0, result.output
    assert f"slide 1's 'Picture 1': {get_figure_tag('figures/plot.png')}" in (
        result.output
    )
    assert "'+1.33' in slide 1's 'TextBox 4'" in result.output
    assert "Connected nothing" in result.output
    assert not Presentation("deck.pptx").get_linked_shapes()
    # Not into a deck open in PowerPoint
    Path("~$deck.pptx").write_text("")
    result = link("deck.pptx", "-y")
    assert result.exit_code != 0 and "open in PowerPoint" in result.output
    os.remove("~$deck.pptx")
    result = link("deck.pptx", "-y")
    assert result.exit_code == 0, result.output
    assert "Connected 4 in deck.pptx" in result.output
    assert len(Presentation("deck.pptx").get_linked_shapes()) == 4
    result = link("deck.pptx")
    assert "Nothing in deck.pptx matches" in result.output


def test_install_and_uninstall(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess
    import sys

    import calkit.office_link
    from calkit.cli.main.core import app
    from calkit.tests.test_browser_link import make_home
    from calkit.tests.test_office_link import MANIFEST

    home = make_home(tmp_path, monkeypatch)
    manifest = tmp_path / "manifest.xml"
    manifest.write_text(MANIFEST)
    calls: list[list[str]] = []
    returncode = 0
    trusted = False

    def run(cmd: list[str], **kwargs: object) -> object:
        if cmd[:2] == ["security", "verify-cert"]:
            return subprocess.CompletedProcess(cmd, 0 if trusted else 1)
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, returncode, "", "")

    monkeypatch.setattr("subprocess.run", run)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(os, "getuid", lambda: 501, raising=False)
    monkeypatch.setattr(calkit.office_link, "stop", lambda: [])
    # Makes a certificate and trusts it, sideloads the add-in, and starts
    # the link at login
    result = CliRunner().invoke(
        app, ["office", "link", "install", "--manifest", str(manifest)]
    )
    assert result.exit_code == 0, result.output
    link_dir = calkit.office_link.get_link_dir()
    ca_path = os.path.join(link_dir, "ca.crt")
    assert ["security", "add-trusted-cert"] == calls[0][:2]
    assert calls[0][-1] == ca_path
    sideloaded = calkit.office_link.get_sideload_path(
        "0b3c4d5e-0000-5000-8000-000000000001"
    )
    assert Path(sideloaded).read_text() == MANIFEST
    plist_path = home / "Library" / "LaunchAgents"
    assert (plist_path / "io.calkit.office-link.plist").is_file()
    assert calls[-1][:2] == ["launchctl", "bootstrap"]
    assert "Restart PowerPoint" in result.output
    # Again, e.g., to restart the link, it keeps the certificate, and
    # doesn't ask to trust it again once it is, and the hub's manifest not
    # being there isn't fatal
    trusted = True
    with open(ca_path, "rb") as f:
        ca_bytes = f.read()
    read_manifest = calkit.office_link.read_manifest
    monkeypatch.setattr(
        "calkit.office_link.read_manifest",
        lambda source: (_ for _ in ()).throw(OSError("404")),
    )
    result = CliRunner().invoke(app, ["office", "link", "install"])
    assert result.exit_code == 0, result.output
    assert "Add-in not installed: 404" in result.output
    with open(ca_path, "rb") as f:
        assert f.read() == ca_bytes
    assert "already trusted" in result.output
    assert sum(c[:2] == ["security", "add-trusted-cert"] for c in calls) == 1
    # Refusing to trust it stops there
    trusted = False
    returncode = 1
    result = CliRunner().invoke(app, ["office", "link", "install"])
    assert result.exit_code == 1 and "not trusted" in result.output
    returncode = 0
    monkeypatch.setattr(
        "calkit.office_link.read_manifest", read_manifest, raising=True
    )
    # Uninstalling undoes it all
    n_calls = len(calls)
    result = CliRunner().invoke(app, ["office", "link", "uninstall"])
    assert result.exit_code == 0, result.output
    assert [c[:2] for c in calls[n_calls:]] == [
        ["launchctl", "bootout"],
        ["security", "remove-trusted-cert"],
        ["security", "delete-certificate"],
    ]
    assert not os.path.exists(sideloaded)
    assert not (plist_path / "io.calkit.office-link.plist").exists()
    assert not os.path.exists(link_dir)
    # Using the add-in's dev certificate, there's nothing to trust
    dev_dir = home / ".office-addin-dev-certs"
    dev_dir.mkdir()
    paths = calkit.office_link.make_certs()
    shutil.copy(paths["localhost_crt"], dev_dir / "localhost.crt")
    shutil.copy(paths["localhost_key"], dev_dir / "localhost.key")
    shutil.rmtree(link_dir)
    n_calls = len(calls)
    result = CliRunner().invoke(
        app, ["office", "link", "install", "--manifest", str(manifest)]
    )
    assert result.exit_code == 0, result.output
    assert "Using certificate" in result.output
    assert not any(c[0] == "security" for c in calls[n_calls:])


def test_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import calkit
    from calkit.cli.main.core import app

    status = {
        "cert_path": "/c/localhost.crt",
        "addin_path": "/a/manifest.xml",
        "login_path": None,
        "version": calkit.__version__,
        "error": None,
    }
    monkeypatch.setattr("calkit.office_link.get_status", lambda: status)
    result = CliRunner().invoke(app, ["office", "link", "status"])
    assert result.exit_code == 0, result.output
    assert "Starts at login: no" in result.output
    assert f"Link running Calkit {calkit.__version__}" in result.output
    # One left running an older Calkit, or not running at all
    status["version"] = "0.1.0"
    result = CliRunner().invoke(app, ["office", "link", "status"])
    assert result.exit_code == 1 and "to restart it" in result.output
    status |= {"version": None, "error": "Link not running: refused"}
    result = CliRunner().invoke(app, ["office", "link", "status"])
    assert result.exit_code == 1 and "to set it up" in result.output


def test_link(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from calkit.cli.main.core import app
    from calkit.tests.test_browser_link import make_home

    make_home(tmp_path, monkeypatch)
    result = CliRunner().invoke(
        app, ["office", "link", "start", "--port", "0"]
    )
    assert result.exit_code == 1
    assert "calkit office link install" in result.output


def test_update_pptx_outside_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import calkit.browser_link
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
        sources = [
            s.source for s in Presentation("deck.pptx").get_linked_shapes()
        ]
        assert sources and all(sources)
        # Each is from the same project and commit here
        first = dict(sources[0] or {})
        first.pop("sha256")
        for source in sources:
            assert (source or {}).items() >= first.items()
        return first

    def get_sources_by_path() -> dict[str, dict]:
        return {
            s.component.path: s.source or {}
            for s in Presentation("deck.pptx").get_linked_shapes()
        }

    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv(calkit.core.USER_HOME_ENV_VAR, str(home))

    def check(*args: str) -> str:
        result = CliRunner().invoke(app, ["office", "check-pptx", *args])
        assert result.exit_code == 0, result.output
        return result.output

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
    # What it shows says which repo it's from too, by its web URL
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
    assert "project_path" not in sources
    # Kept elsewhere, it's updated from its project on this machine
    (proj / "results/stats.json").write_bytes(b'{"gain": 2.5}')
    output = update("deck.pptx")
    assert f"Using project in {os.path.realpath(proj)}" in output
    assert "2 of 4 linked shapes were out of date" in output
    assert "Uncommitted: results/stats.json; save the project" in output
    repo = git.Repo(proj)
    repo.git.commit("-am", "Update")
    assert "0 of 4" in update("deck.pptx")
    sources = get_sources_by_path()
    assert sources["results/stats.json"]["commit"] == (repo.head.commit.hexsha)
    assert sources["figures/plot.png"]["commit"] != repo.head.commit.hexsha
    # Another project's files can have the same paths, so it's not filled
    # from those unless asked
    original = Path("deck.pptx").read_bytes()
    monkeypatch.chdir(other)
    output = update(str(downloads / "deck.pptx"))
    assert f"Using project in {os.path.realpath(proj)}" in output
    assert "0 of 4" in output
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
    (proj / "calkit.yaml").write_text("owner: me\nname: proj\n")
    # One can show what's in several projects, each updated from its own,
    # and told apart by where it's from and at which version
    Path("deck.pptx").write_bytes(original)
    pres = Presentation("deck.pptx")
    pres.link(
        1,
        pres.get_shapes(1)[0],
        "calkit://calkit.io/me/other/figures/plot.png?kind=figure",
    )
    pres.save("both.pptx")
    Image.new("RGB", (300, 300), "green").save(other / "figures/plot.png")
    git.Repo(other).git.commit("-am", "Change")
    before = Path("both.pptx").read_bytes()
    lines = check("both.pptx").splitlines()
    assert "figures/plot.png from me/other, version not recorded" in lines[0]
    stats_sha = sources["results/stats.json"]["commit"][:7]
    assert f"(gain) from me/proj, at {stats_sha}, up to date" in lines[1]
    assert Path("both.pptx").read_bytes() == before
    output = update("both.pptx")
    assert "1 of 4" in output
    for path in [proj, other]:
        assert f"Using project in {os.path.realpath(path)}" in output
    found = json.loads(check("both.pptx", "--json"))
    assert [(f["project"], f["newer"], f["error"]) for f in found] == [
        ("calkit://calkit.io/me/other", False, None)
    ] + [("calkit://calkit.io/me/proj", False, None)] * 3
    assert found[0]["source"]["git_repo_url"] == "https://github.com/me/other"
    # One changed since has a newer version, or, if its stage has to run
    # first, is out of date there
    (proj / "results/stats.json").write_bytes(b'{"gain": 4.5}')
    monkeypatch.setattr(
        calkit.browser_link,
        "get_provenance",
        lambda wdir, path, key=None: {
            "stale_stages": ["fit", "plot"] if path.endswith(".csv") else [],
        },
    )
    lines = check("both.pptx").splitlines()
    assert "up to date" in lines[0]
    assert "newer version available" in lines[1]
    assert lines[3].endswith("out of date in its project: run fit, plot")
    # One that can't be found doesn't stop the rest
    shutil.move(other, tmp_path / "moved")
    assert (
        "can't check: calkit://calkit.io/me/other is not on"
        in (check("both.pptx").splitlines()[0])
    )
    output = update("both.pptx", code=1)
    assert "2 of 4" in output and "1 left as is" in output
    git.Repo(proj).git.checkout("results/stats.json")
    # Not on this machine, it's read from the hub, without logging in for a
    # public project
    Path("deck.pptx").write_bytes(original)
    calls.clear()
    monkeypatch.setenv("HOME", str(tmp_path / "empty"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "empty"))
    monkeypatch.setenv(calkit.core.USER_HOME_ENV_VAR, str(tmp_path / "empty"))
    output = update("deck.pptx", code=1)
    # Said once for the whole project
    assert output.count("failed to get calkit.yaml") == 1
    assert "4 left as is" in output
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
    sources = get_sources_by_path()
    source = sources["results/stats.json"]
    assert (source["commit"], source["dirty"]) == ("abc123", False)
    assert source["git_repo_url"] == "https://github.com/me/proj"
    # One with the same content keeps the commit it already had
    assert sources["figures/plot.png"]["commit"] != "abc123"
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
