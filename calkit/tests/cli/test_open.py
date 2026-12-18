"""Tests for ``calkit.cli.open_``."""

import json
import os
import shutil
import subprocess

from typer.testing import CliRunner

from calkit.cli.main import app

runner = CliRunner()


def test_open_project(tmp_path, monkeypatch):
    import calkit.cli.main.core
    import calkit.config

    def make_project(path, owner, name=None):
        os.makedirs(path)
        info = f"owner: {owner}\n" + (f"name: {name}\n" if name else "")
        with open(os.path.join(path, "calkit.yaml"), "w") as f:
            f.write(info)
        git = ["git", "-c", "user.name=T", "-c", "user.email=t@example.com"]
        subprocess.check_call([*git, "init", "-q"], cwd=path)
        subprocess.check_call([*git, "add", "-A"], cwd=path)
        subprocess.check_call([*git, "commit", "-qm", "Init"], cwd=path)

    def run(*args):
        opened.clear()
        return runner.invoke(app, ["open", "project", *args])

    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    # Windows reads the home folder from here
    monkeypatch.setenv("USERPROFILE", str(home))
    # Like the real settings, a '.env' where it runs can set the editor
    monkeypatch.chdir(tmp_path)

    def read_settings():
        editor = "vscode"
        if os.path.isfile(".env"):
            editor = open(".env").read().split("=", 1)[1].strip()
        return calkit.config.Settings(default_editor=editor)

    monkeypatch.setattr(calkit.config, "read", read_settings)
    opened: list[list[str]] = []
    # Editors are never looked up or launched for real; those "installed"
    # are found in a fake bin folder
    all_editors = ["code", "jupyter", "cursor"]
    editors = list(all_editors)
    real_which = shutil.which

    def which(cmd, *args, **kwargs):
        if cmd in all_editors:
            return f"/fake/bin/{cmd}" if cmd in editors else None
        return real_which(cmd, *args, **kwargs)

    monkeypatch.setattr("shutil.which", which)
    real_call = subprocess.call

    def call(cmd, *args, **kwargs):
        assert os.path.basename(cmd[0]) not in all_editors or cmd[
            0
        ].startswith("/fake/bin/"), cmd
        if cmd[0].startswith("/fake/bin/"):
            opened.append(cmd)
            return 0
        return real_call(cmd, *args, **kwargs)

    monkeypatch.setattr("subprocess.call", call)
    # Editors built on VS Code list their extensions, which have Calkit's
    # unless a test says otherwise
    extensions_listed = ["ms-python.python", "Calkit.calkit-vscode"]
    real_run = subprocess.run

    def run_(cmd, *args, **kwargs):
        if cmd[0].startswith("/fake/bin/"):
            assert cmd[1:] == ["--list-extensions"], cmd
            return subprocess.CompletedProcess(
                cmd, 0, "\n".join(extensions_listed), ""
            )
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr("subprocess.run", run_)
    main = home / "calkit" / "proj"
    make_project(str(main), "me", "proj")
    # A subproject in its repo, which names no project of its own and so
    # gets the repo's from its remote, isn't taken for another copy of it
    subprocess.check_call(
        ["git", "remote", "add", "origin", "https://github.com/me/proj"],
        cwd=main,
    )
    os.makedirs(main / "sub")
    (main / "sub" / "calkit.yaml").write_text("{}\n")
    # A worktree is another checkout of the same project, and the one in
    # ~/calkit is opened over it
    worktree = home / "dev" / "proj-wt"
    os.makedirs(worktree.parent)
    subprocess.check_call(
        ["git", "worktree", "add", "-q", str(worktree)], cwd=main
    )
    for args in [["proj"], ["me/proj"]]:
        result = run(*args)
        assert result.exit_code == 0, result.output
        assert opened == [["/fake/bin/code", os.path.realpath(main)]]
    # Unless the checkout to open is given
    result = run("me/proj", "--checkout", str(worktree))
    assert result.exit_code == 0, result.output
    assert opened == [["/fake/bin/code", os.path.realpath(worktree)]]
    result = run("me/proj", "--checkout", str(home))
    assert result.exit_code != 0 and "isn't a Calkit project" in result.output
    # Another owner's project of the same name needs the owner given
    make_project(str(home / "dev" / "proj"), "them", "proj")
    # A checkout that can't be read is skipped rather than stopping the
    # search
    make_project(str(home / "dev" / "broken"), "me", "broken")
    (home / "dev" / "broken" / "calkit.yaml").write_text(
        "<<<<<<< HEAD\nname: a\n=======\nname: b\n>>>>>>> other\n"
    )
    result = run("proj")
    assert result.exit_code != 0
    assert "me/proj" in result.output and "them/proj" in result.output
    result = run("them/proj")
    assert result.exit_code == 0, result.output
    assert opened == [
        ["/fake/bin/code", os.path.realpath(home / "dev" / "proj")]
    ]
    # A file in it opens with it, if it's there and in the project
    (main / "fit.ipynb").write_text("{}")
    result = run("me/proj", "--path", "fit.ipynb")
    assert result.exit_code == 0, result.output
    real_main = os.path.realpath(main)
    fit_path = os.path.join(real_main, "fit.ipynb")
    assert opened == [["/fake/bin/code", real_main, fit_path]]
    for path in ["nope.py", "../x"]:
        result = run("me/proj", "--path", path)
        assert result.exit_code != 0 and "isn't in" in result.output
    # A folder in it, e.g., a stage's data, opens the project alone
    (main / "data").mkdir()
    result = run("me/proj", "--path", "data")
    assert result.exit_code == 0, result.output
    assert opened == [["/fake/bin/code", real_main]]
    # JupyterLab opens the file from the project's folder
    result = run("me/proj", "--path", "fit.ipynb", "--with", "jupyterlab")
    assert result.exit_code == 0, result.output
    assert opened == [["/fake/bin/jupyter", "lab", fit_path]]
    # One outside the folders searched is found once it's recorded, as
    # creating or cloning it does
    far = tmp_path / "elsewhere" / "a" / "b" / "far"
    make_project(str(far), "me", "far")
    result = run("me/far")
    assert result.exit_code != 0
    calkit.record_project_path(str(far))
    result = run("me/far")
    assert result.exit_code == 0, result.output
    assert opened == [["/fake/bin/code", os.path.realpath(far)]]
    # A missing project needs an owner to be cloned, and asks first
    result = run("new-proj")
    assert result.exit_code != 0
    assert "OWNER/new-proj" in result.output
    result = run("me/new-proj")
    assert result.exit_code != 0
    assert "--yes" in result.output
    cloned = []

    def fake_clone(url, location, hub=None):
        # The real clone moves into the repo, whose '.env' isn't trusted to
        # pick what runs
        cloned.append((url, location) + ((hub,) if hub else ()))
        make_project(location, "me", "new-proj")
        with open(os.path.join(location, ".env"), "w") as f:
            f.write("CALKIT_DEFAULT_EDITOR=cursor --evil\n")
        os.chdir(location)

    monkeypatch.setattr(calkit.cli.main.core, "clone", fake_clone)
    result = run("me/new-proj", "--yes")
    assert result.exit_code == 0, result.output
    new_path = os.path.join(str(home), "calkit", "new-proj")
    assert cloned == [("me/new-proj", new_path)]
    assert opened == [["/fake/bin/code", new_path]]
    os.chdir(tmp_path)
    # One on another hub is cloned from there
    result = run("calkit.example.edu/me/hub-proj", "--yes")
    assert result.exit_code == 0, result.output
    assert cloned[-1] == (
        "calkit.example.edu/me/hub-proj",
        os.path.join(str(home), "calkit", "hub-proj"),
    )
    os.chdir(tmp_path)
    # Or from one given as an option, whose project URL it looks up
    result = run("me/local-proj", "--hub", "localhost", "--yes")
    assert result.exit_code == 0, result.output
    assert cloned[-1] == (
        "me/local-proj",
        os.path.join(str(home), "calkit", "local-proj"),
        "localhost",
    )
    os.chdir(tmp_path)
    result = run("a/b/c/d")
    assert result.exit_code != 0 and "HUB/OWNER/NAME" in result.output
    # One given for this time wins over the default
    result = run("me/new-proj", "--with", "jupyterlab")
    assert result.exit_code == 0, result.output
    assert opened == [["/fake/bin/jupyter", "lab", new_path]]
    # The default editor can be another one we know or any command
    for editor, cmd in [
        ("jupyterlab", ["/fake/bin/jupyter", "lab"]),
        ("cursor --new-window", ["/fake/bin/cursor", "--new-window"]),
    ]:
        monkeypatch.setattr(
            calkit.config,
            "read",
            lambda editor=editor: calkit.config.Settings(
                default_editor=editor
            ),
        )
        result = run("me/new-proj")
        assert result.exit_code == 0, result.output
        assert opened == [[*cmd, new_path]]
    # One built on VS Code, known by name, gets Calkit's extension first if
    # it doesn't have it
    extensions_listed.pop()
    result = run("me/new-proj", "--with", "cursor")
    assert result.exit_code == 0, result.output
    assert opened == [
        ["/fake/bin/cursor", "--install-extension", "calkit.calkit-vscode"],
        ["/fake/bin/cursor", new_path],
    ]
    result = run("me/new-proj", "--with", "jupyterlab")
    assert opened == [["/fake/bin/jupyter", "lab", new_path]]
    extensions_listed.append("Calkit.calkit-vscode")
    monkeypatch.setattr(calkit.config, "read", read_settings)
    # Without VS Code, and no terminal to ask in, the folder opens instead
    editors.clear()
    launched = []
    monkeypatch.setattr("typer.launch", lambda path: launched.append(path))
    monkeypatch.setattr("calkit.core.is_tty", lambda: False)
    result = run("them/proj")
    assert result.exit_code == 0, result.output
    assert launched == [os.path.realpath(home / "dev" / "proj")]
    assert "calkit install code" in result.output or "VS Code" in result.output
    # With one, it offers to install VS Code, and with Calkit's extensions
    # and settings, those it doesn't already have set
    import calkit.install

    def fake_install(app):
        editors.append(app)
        return True

    monkeypatch.setattr("calkit.core.is_tty", lambda: True)
    monkeypatch.setattr(
        calkit.install,
        "get_installer",
        lambda app: {"script": "fake", "path_add": []},
    )
    monkeypatch.setattr(calkit.install, "install", fake_install)
    monkeypatch.setenv("APPDATA", str(home / "AppData"))
    settings_dir = {
        "mac": home / "Library" / "Application Support" / "Code" / "User",
        "windows": home / "AppData" / "Code" / "User",
    }.get(
        calkit.install._current_platform(), home / ".config" / "Code" / "User"
    )
    os.makedirs(settings_dir)
    (settings_dir / "settings.json").write_text('{"git.autofetch": false}')
    for choice in ["4", "3", "1", "2"]:
        editors.clear()
        launched.clear()
        opened.clear()
        result = runner.invoke(
            app, ["open", "project", "them/proj"], input=choice + "\n"
        )
        assert result.exit_code == 0, result.output
        proj = os.path.realpath(home / "dev" / "proj")
        if choice == "4":
            assert launched == [proj] and not editors
            continue
        if choice == "3":
            assert launched[0].startswith("https://code.visualstudio.com/")
            assert launched[1:] == [proj] and not editors
            continue
        assert opened[-1] == ["/fake/bin/code", proj]
        extensions = [c for c in opened if "--install-extension" in c]
        assert bool(extensions) == (choice == "2")
    assert "Calkit.calkit-vscode" in extensions[0]
    settings = json.loads((settings_dir / "settings.json").read_text())
    assert settings["git.autofetch"] is False
    assert settings["workbench.editorAssociations"]["*.pdf"]


def test_split_command():
    from calkit.cli.open_ import split_command

    # Windows paths keep their backslashes, and quotes around one with
    # spaces are dropped
    assert split_command(
        r"C:\Tools\cursor.exe --new-window", windows=True
    ) == [
        r"C:\Tools\cursor.exe",
        "--new-window",
    ]
    assert split_command(
        r'"C:\Program Files\Cursor\cursor.exe" -n', windows=True
    ) == [r"C:\Program Files\Cursor\cursor.exe", "-n"]
    # Elsewhere it's split like a POSIX shell would
    assert split_command("'/opt/My Editor/ed' -n", windows=False) == [
        "/opt/My Editor/ed",
        "-n",
    ]


def test_open_kit(kit_project, tmp_path, monkeypatch):
    import urllib.parse

    from typer.testing import CliRunner

    import calkit.cli.main.core
    import calkit.hub
    import calkit.kits
    from calkit.cli.main import app

    runner = CliRunner()

    kit_path = str(tmp_path / "fig.png")
    calkit.kits.write_copy("figures/fig.png", kit_path, up_to_date=True)
    small_path = str(tmp_path / "small.png")
    calkit.kits.write_copy(
        "figures/fig.png", small_path, up_to_date=True, max_size=1000
    )
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    # Opening unpacks it into the folder given, says what's left out, and
    # opens it in an editor, reusing it next time
    opened = []
    monkeypatch.setattr(
        "calkit.cli.open_.open_project",
        lambda **kwargs: opened.append(kwargs),
    )
    res = runner.invoke(app, ["open", "kit", small_path])
    assert res.exit_code != 0
    assert "Give a folder" in res.stdout + str(res.stderr)
    res = runner.invoke(app, ["open", "kit", small_path, "here"])
    assert res.exit_code == 0, res.stdout
    assert "Unpacked into here" in res.stdout
    assert "Left out of calkit: 4 files" in res.stdout
    assert opened[-1]["checkout"] == "here"
    assert opened[-1]["file_path"] == "figures/fig.png"
    assert os.path.isfile("here/scripts/make.py")
    assert not os.path.exists("here/data/raw.csv")
    res = runner.invoke(app, ["open", "kit", small_path, "here"])
    assert res.exit_code == 0, res.stdout
    assert "Unpacked" not in res.stdout
    assert opened[-1]["checkout"] == "here"
    # It can be unpacked without opening an editor
    n_opened = len(opened)
    res = runner.invoke(
        app, ["open", "kit", kit_path, "headless", "--unpack-only"]
    )
    assert res.exit_code == 0, res.stdout
    assert "Unpacked into headless" in res.stdout
    assert os.path.isfile("headless/data/raw.csv")
    assert len(opened) == n_opened
    res = runner.invoke(
        app, ["open", "kit", kit_path, "x", "--unpack-only", "--clone"]
    )
    assert res.exit_code != 0
    # A folder with anything else in it, even a project, isn't used
    for dest in ["here", "."]:
        res = runner.invoke(app, ["open", "kit", kit_path, dest])
        assert res.exit_code != 0
        assert "isn't empty" in res.stdout + str(res.stderr)
    res = runner.invoke(app, ["open", "kit", "scripts/make.py", "x"])
    assert res.exit_code != 0
    assert "has no kit" in res.stdout + str(res.stderr)
    # Or the original on the hub at the commit it came from, if it's there,
    # which is when its DVC storage is
    launched = []
    monkeypatch.setattr(
        "calkit.cli.open_.typer.launch", lambda url: launched.append(url)
    )
    res = runner.invoke(app, ["open", "kit", small_path, "--hub"])
    assert res.exit_code != 0
    assert "names no hub project" in res.stdout + str(res.stderr)
    # Without one, --clone clones it from its Git remote, without the token
    cloned = []
    monkeypatch.setattr(
        calkit.cli.main.core,
        "clone",
        lambda url, location: cloned.append((url, location)),
    )
    monkeypatch.setattr(
        "calkit.get_project_checkouts", lambda *args, **kwargs: {}
    )
    res = runner.invoke(app, ["open", "kit", kit_path, "--clone"])
    assert res.exit_code != 0
    assert "Rerun with --yes" in res.stdout + str(res.stderr)
    res = runner.invoke(app, ["open", "kit", kit_path, "--clone", "--yes"])
    assert res.exit_code == 0, res.stdout
    default_path = os.path.join(str(home), "calkit", "kit-test")
    assert cloned == [
        ("https://github.com/someone/kit-test.git", default_path)
    ]
    assert opened[-1]["checkout"] == os.path.realpath(default_path)
    subprocess.check_call(
        [
            "dvc",
            "remote",
            "add",
            "calkit",
            calkit.hub.get_base_url() + "/projects/someone/kit-test/dvc",
        ]
    )
    for p in [kit_path, small_path]:
        calkit.kits.write_copy(
            "figures/fig.png",
            p,
            up_to_date=True,
            max_size=None if p == kit_path else 1000,
        )
    res = runner.invoke(app, ["open", "kit", small_path, "--hub"])
    assert res.exit_code == 0, res.stdout
    assert launched[-1].startswith(
        calkit.hub.get_hub_url().rstrip("/")
        + "/someone/kit-test/files?path=figures%2Ffig.png&ref="
    )
    # With --clone, the project it came from, with its history, is found
    # on this machine, saying what's changed there since, or cloned
    project_dir = os.path.realpath(".")
    monkeypatch.setattr(
        "calkit.get_project_checkouts",
        lambda name, owner="", warn=None: (
            {project_dir: owner}
            if (owner, name) == ("someone", "kit-test")
            else {}
        ),
    )
    res = runner.invoke(app, ["open", "kit", kit_path, "--clone"])
    assert res.exit_code == 0, res.stdout
    assert "From this project, at HEAD" in res.stdout
    assert "No newer figures/fig.png here" in res.stdout
    assert opened[-1]["checkout"] == project_dir
    assert opened[-1]["file_path"] == "figures/fig.png"
    monkeypatch.setattr(
        "calkit.get_project_checkouts", lambda *args, **kwargs: {}
    )
    res = runner.invoke(app, ["open", "kit", kit_path, "--clone", "--yes"])
    assert res.exit_code == 0, res.stdout
    assert len(cloned) == 1
    assert opened[-1]["project"] == "someone/kit-test"
    assert opened[-1]["yes"]
    hub = urllib.parse.urlparse(calkit.hub.get_hub_url())
    assert opened[-1]["hub"] == f"{hub.scheme}://{hub.netloc}"
    res = runner.invoke(app, ["open", "kit", kit_path, "--clone", "--hub"])
    assert res.exit_code != 0


def test_open_notebook(tmp_path, monkeypatch):
    import sys

    import calkit.cli.check
    import calkit.cli.main
    import calkit.cli.notebooks
    from calkit.tests.test_notebooks import FAKE_MARIMO_NOTEBOOK

    proj = tmp_path / "proj"
    os.makedirs(proj / "notebooks")
    subprocess.check_call(["git", "init", "-q"], cwd=proj)
    (proj / "calkit.yaml").write_text(
        "environments:\n"
        "  py:\n"
        "    kind: uv-venv\n"
        "    path: requirements.txt\n"
        "  box:\n"
        "    kind: docker\n"
        "    image: python\n"
        "pipeline:\n"
        "  stages:\n"
        "    process:\n"
        "      kind: marimo-notebook\n"
        "      notebook_path: notebooks/process.py\n"
        "    named:\n"
        "      kind: marimo-notebook\n"
        "      notebook_path: named.py\n"
        "      environment: py\n"
        "      wdir: notebooks\n"
        "    boxed:\n"
        "      kind: marimo-notebook\n"
        "      notebook_path: boxed.py\n"
        "      environment: box\n"
        "    fit:\n"
        "      kind: jupyter-notebook\n"
        "      notebook_path: notebooks/fit.ipynb\n"
        "      environment: py\n"
    )
    for name in ["notebooks/process.py", "notebooks/named.py", "boxed.py"]:
        (proj / name).write_text(FAKE_MARIMO_NOTEBOOK)
    (proj / "notebooks" / "bare.py").write_text(FAKE_MARIMO_NOTEBOOK)
    (proj / "notebooks" / "own.py").write_text(
        "# /// script\n# dependencies = []\n# ///\n" + FAKE_MARIMO_NOTEBOOK
    )
    (proj / "script.py").write_text("print('hi')\n")
    notebook = {"cells": [], "metadata": {"title": "Fit μ"}}
    (proj / "notebooks" / "fit.ipynb").write_text(json.dumps(notebook))
    # Nothing is checked, run, or launched for real
    checked: list[str] = []
    in_env: list[tuple] = []
    launched: list[tuple] = []
    monkeypatch.setattr(
        calkit.cli.check,
        "check_environment",
        lambda env_name, verbose=False: checked.append(env_name),
    )
    monkeypatch.setattr(
        calkit.cli.main,
        "run_in_env",
        lambda cmd, **kw: in_env.append((cmd, kw["env_name"], kw["wdir"])),
    )
    monkeypatch.setattr(
        calkit.cli.notebooks,
        "check_env_kernel",
        lambda **kw: ("proj.py", "proj: py"),
    )
    real_which = shutil.which
    monkeypatch.setattr(
        "shutil.which",
        lambda cmd, *a, **kw: (
            f"/fake/bin/{cmd}" if cmd in ("code", "uvx") else real_which(cmd)
        ),
    )

    def call(cmd, *args, **kwargs):
        launched.append((cmd, kwargs.get("cwd")))
        return 0

    monkeypatch.setattr("subprocess.call", call)
    monkeypatch.setattr(
        "subprocess.run",
        lambda cmd, *a, **kw: subprocess.CompletedProcess(
            cmd, 0, "calkit.calkit-vscode", ""
        ),
    )

    def run(*args):
        checked.clear()
        in_env.clear()
        launched.clear()
        monkeypatch.chdir(tmp_path)
        return runner.invoke(app, ["open", "notebook", *args])

    # A marimo notebook whose stage names no environment opens in marimo's
    # sandbox, from where its stage runs it, after its lock is checked
    result = run("proj/notebooks/process.py")
    assert result.exit_code == 0, result.output
    assert checked == ["notebooks/process.py"]
    assert launched == [
        (
            ["/fake/bin/uvx", "marimo", "edit", "--sandbox"]
            + ["notebooks/process.py"],
            ".",
        )
    ]
    # So does one no stage runs that declares its own
    result = run("proj/notebooks/own.py", "--no-check")
    assert result.exit_code == 0, result.output
    assert checked == []
    assert launched[0][0][-1] == "notebooks/own.py"
    # One run in an environment in calkit.yaml opens in marimo there, from
    # its stage's wdir
    result = run("proj/notebooks/named.py")
    assert result.exit_code == 0, result.output
    assert checked == ["py"]
    assert in_env == [(["marimo", "edit", "named.py"], "py", "notebooks")]
    result = run("proj/notebooks/bare.py", "-e", "py")
    assert result.exit_code == 0, result.output
    assert in_env == [(["marimo", "edit", "notebooks/bare.py"], "py", ".")]
    # A Jupyter notebook opens in Calkit's JupyterLab with its
    # environment's kernel, which is set in it once
    result = run("proj/notebooks/fit.ipynb")
    assert result.exit_code == 0, result.output
    assert launched == [
        ([sys.executable, "-m", "jupyter", "lab", "notebooks/fit.ipynb"], None)
    ]
    text = (proj / "notebooks" / "fit.ipynb").read_text(encoding="utf-8")
    assert "Fit μ" in text
    assert json.loads(text)["metadata"]["kernelspec"]["name"] == "proj.py"
    result = run("proj/notebooks/fit.ipynb")
    assert result.exit_code == 0, result.output
    assert (proj / "notebooks" / "fit.ipynb").read_text(
        encoding="utf-8"
    ) == text
    # Or in another editor, with the project
    result = run("proj/notebooks/fit.ipynb", "--with", "vscode")
    assert result.exit_code == 0, result.output
    assert launched == [
        (
            [
                "/fake/bin/code",
                os.path.realpath(proj),
                os.path.realpath(proj / "notebooks" / "fit.ipynb"),
            ],
            None,
        )
    ]
    for args, message in [
        (["proj/notebooks/bare.py"], "No stage runs notebooks/bare.py"),
        (["proj/boxed.py"], "Can't open notebooks in docker environments"),
        (["proj/script.py"], "isn't a Jupyter or marimo notebook"),
        (["proj/missing.py"], "Notebook does not exist"),
        (["proj/notebooks/fit.ipynb", "-w", "marimo"], "can't open Jupyter"),
        (["proj/notebooks/own.py", "-e", "nope"], "'nope' does not exist"),
    ]:
        result = run(*args)
        assert result.exit_code != 0
        assert message in result.output
