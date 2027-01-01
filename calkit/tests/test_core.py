"""Tests for the ``core`` module."""

import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from unittest import mock

import git
import pytest

import calkit
import calkit.docx
import calkit.install
from calkit.reproducibility import check_reproducibility


def test_set_env_vars_keeps_user_home(monkeypatch, tmp_path):
    import calkit.config

    user_home = os.path.expanduser("~")
    project_home = str(tmp_path)
    # Registered so they're restored afterwards, since set_env_vars writes
    # to os.environ directly
    monkeypatch.delenv(calkit.config.USER_HOME_ENV_VAR, raising=False)
    monkeypatch.delenv("DOCKER_CONFIG", raising=False)
    monkeypatch.setenv("HOME", os.environ.get("HOME", user_home))
    monkeypatch.setenv("USERPROFILE", os.environ.get("USERPROFILE", user_home))
    monkeypatch.setenv("CALKIT_TEST_OTHER", "0")
    # A project pointing the home directory elsewhere doesn't move Calkit's
    # own config with it, or Docker's
    calkit.set_env_vars(
        {"env_vars": {"HOME": project_home, "USERPROFILE": project_home}}
    )
    assert os.path.expanduser("~") == project_home
    assert os.environ[calkit.config.USER_HOME_ENV_VAR] == user_home
    assert calkit.config.get_config_yaml_fpath().startswith(user_home)
    # Env vars that leave the home directory alone don't set it
    monkeypatch.delenv(calkit.config.USER_HOME_ENV_VAR)
    monkeypatch.delenv("DOCKER_CONFIG", raising=False)
    monkeypatch.setenv("HOME", user_home)
    monkeypatch.setenv("USERPROFILE", user_home)
    calkit.set_env_vars({"env_vars": {"CALKIT_TEST_OTHER": "1"}})
    assert calkit.config.USER_HOME_ENV_VAR not in os.environ
    assert "DOCKER_CONFIG" not in os.environ
    # Docker's config stays with the user too, if they have one and haven't
    # pointed Docker elsewhere
    for name, has_docker, preset in [
        ("a", False, None),
        ("b", True, None),
        ("c", True, "/elsewhere"),
    ]:
        fake_home = str(tmp_path / name)
        docker_config = os.path.join(fake_home, ".docker")
        os.makedirs(docker_config if has_docker else fake_home)
        monkeypatch.setenv("HOME", fake_home)
        monkeypatch.setenv("USERPROFILE", fake_home)
        monkeypatch.delenv(calkit.config.USER_HOME_ENV_VAR, raising=False)
        if preset is None:
            monkeypatch.delenv("DOCKER_CONFIG", raising=False)
        else:
            monkeypatch.setenv("DOCKER_CONFIG", preset)
        calkit.set_env_vars(
            {"env_vars": {"HOME": project_home, "USERPROFILE": project_home}}
        )
        expected = preset or (docker_config if has_docker else None)
        assert os.environ.get("DOCKER_CONFIG") == expected


def test_find_project_dirs():
    # TODO: We should setup a dummy project for this test so it doesn't depend
    # on the state of the dev's machine
    calkit.find_project_dirs()
    if os.path.isdir(os.path.join(os.path.expanduser("~"), "calkit")):
        assert calkit.find_project_dirs(relative=False)


def test_get_project_checkouts(tmp_path, monkeypatch):
    home = tmp_path / "home"
    # Windows finds the home folder from USERPROFILE
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("CALKIT_USER_HOME", str(home))
    # Named in calkit.yaml in any of the ways YAML allows, or by the remote
    projects = {
        "plain": ("owner: me\nname: proj\n", None),
        "quoted": ("owner: me\nname: 'proj'  # It's this\n", None),
        "folded": ("owner: me\nname: >-\n  proj\n", None),
        "other": ("owner: me\nname: other\n", None),
        "windows": ("owner: me\r\nname: proj\r\n", None),
        "remote": ("owner: me\n", "https://github.com/me/proj.git"),
        "other-remote": ("owner: me\n", "https://github.com/me/else.git"),
        "not-mine": ("owner: you\nname: proj\n", None),
    }
    for dirname, (text, remote_url) in projects.items():
        path = home / "calkit" / dirname
        os.makedirs(path)
        (path / "calkit.yaml").write_bytes(text.encode())
        repo = git.Repo.init(path)
        if remote_url:
            repo.create_remote("origin", remote_url)
    found = calkit.get_project_checkouts("proj", owner="me")
    assert sorted(os.path.basename(p) for p in found) == [
        "folded",
        "plain",
        "quoted",
        "remote",
        "windows",
    ]
    assert set(found.values()) == {"me"}
    # macOS asks before its media folders are read, so they're never
    # searched, nor, for the browser's host, Desktop, Documents, or
    # Downloads, but one found there before still is
    monkeypatch.setattr("platform.system", lambda: "Darwin")
    for folder in ["Documents", "Pictures"]:
        path = home / folder / "proj"
        os.makedirs(path)
        (path / "calkit.yaml").write_text("owner: me\nname: proj\n")
        git.Repo.init(path)
    quiet = calkit.find_project_dirs(search_protected=False)
    assert not any(os.sep + "Documents" + os.sep in p for p in quiet)
    assert not any(os.sep + "Pictures" + os.sep in p for p in quiet)
    found = calkit.get_project_checkouts("proj", owner="me")
    in_documents = os.path.realpath(home / "Documents" / "proj")
    assert in_documents in found
    assert not any(os.sep + "Pictures" + os.sep in p for p in found)
    found = calkit.get_project_checkouts(
        "proj", owner="me", search_protected=False
    )
    assert in_documents in found


def test_output_storage_and_dates(monkeypatch):
    assert calkit.core.get_dvc_size_thresh_bytes("f/a.PNG") == 1_000_000
    assert calkit.core.get_dvc_size_thresh_bytes("f/a.pdf") == 1_000_000
    assert calkit.core.get_dvc_size_thresh_bytes("data.csv") == 5_000_000
    for ext in calkit.core.FIGURE_EXTENSIONS:
        assert ext not in calkit.core.DVC_EXTENSIONS
    monkeypatch.delenv("CALKIT_PIPELINE_RUNNING", raising=False)
    monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)
    assert calkit.core.get_output_date_env_vars() == {}
    monkeypatch.setenv("CALKIT_PIPELINE_RUNNING", "1")
    assert calkit.core.get_output_date_env_vars() == {
        "SOURCE_DATE_EPOCH": calkit.core.OUTPUT_SOURCE_DATE_EPOCH
    }
    # Whoever set it knows better
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1000")
    assert calkit.core.get_output_date_env_vars() == {}


def test_to_kebab_case():
    assert calkit.to_kebab_case("THIS IS") == "this-is"
    assert calkit.to_kebab_case("this_is_my-Project") == "this-is-my-project"
    assert calkit.to_kebab_case("this is my project") == "this-is-my-project"
    assert calkit.to_kebab_case("thisIs/myProject") == "thisis-myproject"


def test_detect_project_name(tmp_dir):
    # First check we can detect with no git remote and no calkit.yaml
    # In this case the project name should be the current directory name
    cwd = os.getcwd()
    dir_name = os.path.basename(cwd)
    assert calkit.detect_project_name(prepend_owner=False) == dir_name
    # If prepend_owner is True, this should raise an error
    with pytest.raises(ValueError):
        calkit.detect_project_name(prepend_owner=True)
    # Now create an actual project
    subprocess.check_output(["calkit", "init"])
    repo = git.Repo()
    repo.create_remote("origin", "https://github.com/someone/some-repo.git")
    assert calkit.detect_project_name() == "someone/some-repo"
    with open("calkit.yaml", "w") as f:
        f.write("owner: someone-else\nname: some-project\n")
    assert calkit.detect_project_name() == "someone-else/some-project"
    # calkit.yaml is what a project is, so it wins over a remote that says
    # something else, which is what a fork's remote does
    with open("calkit.yaml", "w") as f:
        f.write("name: some-project\n")
    assert calkit.detect_project_name() == "someone/some-project"
    # Calkit is built around GitHub, but a project on another host still has
    # to be nameable, since its name ends up in image tags and kernel names
    for url, expected in [
        ("https://gitlab.com/a-group/a-repo.git", "a-group/a-repo"),
        ("git@gitlab.com:a-group/sub/a-repo.git", "sub/a-repo"),
        ("ssh://git@git.example.org:2222/a-group/a-repo", "a-group/a-repo"),
    ]:
        with open("calkit.yaml", "w") as f:
            f.write("{}\n")
        repo.remote().set_url(url)
        assert calkit.detect_project_name() == expected


def test_encode_safe() -> None:
    import ast
    import io
    from pathlib import Path

    with mock.patch(
        "sys.stdout", io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    ):
        assert calkit.core.encode_safe("✅ Done ν") == "? Done ?"
    # A Windows console that can't encode a mark kills the command, so text
    # with one never goes straight to a print
    unsafe = []
    pkg_dir = Path(calkit.__file__).parent
    for path in pkg_dir.rglob("*.py"):
        if "tests" in path.relative_to(pkg_dir).parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = ast.unparse(node.func)
            if name not in ("print", "typer.echo", "typer.secho"):
                continue
            inner = [n for arg in node.args for n in ast.walk(arg)]
            if any(
                isinstance(n, ast.Call) and "encode_safe" in ast.unparse(n)
                for n in inner
            ):
                continue
            if any(
                isinstance(n, ast.Constant)
                and isinstance(n.value, str)
                and not n.value.isascii()
                for n in inner
            ):
                unsafe.append(f"{path.relative_to(pkg_dir)}:{node.lineno}")
    assert not unsafe, "Use calkit.echo for non-ASCII text: " + ", ".join(
        unsafe
    )


def test_is_wsl(monkeypatch: pytest.MonkeyPatch) -> None:
    wsl = "Linux version 6.6.87.2-microsoft-standard-WSL2"
    for platform, version, container, expected in [
        ("linux", wsl, False, True),
        (
            "linux",
            "Linux version 6.8.0-45-generic (buildd@lcy02)",
            False,
            False,
        ),
        # A container on a Windows host has the WSL kernel too
        ("linux", wsl, True, False),
        # Only Linux reads /proc at all
        ("darwin", "microsoft", False, False),
    ]:
        monkeypatch.setattr("sys.platform", platform)
        with (
            mock.patch("builtins.open", mock.mock_open(read_data=version)),
            mock.patch("os.path.exists", return_value=container),
        ):
            assert calkit.core.is_wsl() is expected, (version, container)


def test_is_tty(monkeypatch: pytest.MonkeyPatch) -> None:
    # Not a console on Windows, where its descriptor is checked too
    tty = mock.Mock(isatty=lambda: True, fileno=lambda: -1)
    # Windows says the NUL device is a TTY, which isn't a terminal
    with open(os.devnull) as f:
        for stdin, stdout in [(f, tty), (tty, f)]:
            monkeypatch.setattr(sys, "stdin", stdin)
            monkeypatch.setattr(sys, "stdout", stdout)
            assert not calkit.core.is_tty()
    for stdin in [None, object(), mock.Mock(isatty=lambda: False)]:
        monkeypatch.setattr(sys, "stdin", stdin)
        monkeypatch.setattr(sys, "stdout", tty)
        assert not calkit.core.is_tty()
    if sys.platform != "win32":
        monkeypatch.setattr(sys, "stdin", tty)
        assert calkit.core.is_tty()
    # A calkit run stage's output reaches the terminal through a pipe, which
    # counts when run says so, but not when the stage sends it elsewhere
    if sys.platform == "win32":
        return
    monkeypatch.delenv(calkit.core.RUN_TERMINAL_ENV, raising=False)
    read_fd, write_fd = os.pipe()
    with (
        os.fdopen(read_fd),
        os.fdopen(write_fd, "w") as pipe,
        open(os.devnull, "w") as file,
    ):
        monkeypatch.setattr(sys, "stdout", pipe)
        assert not calkit.core.is_tty()
        monkeypatch.setenv(calkit.core.RUN_TERMINAL_ENV, "1")
        assert calkit.core.is_tty()
        monkeypatch.setattr(sys, "stdout", file)
        assert not calkit.core.is_tty()
        monkeypatch.setattr(sys, "stdout", pipe)
        monkeypatch.setattr(sys, "stdin", file)
        assert not calkit.core.is_tty()


def test_is_mintty() -> None:
    import sys

    with open(os.devnull, "w") as f:
        assert not calkit.core.is_mintty(f)
    assert not calkit.core.is_mintty(object())
    if sys.platform != "win32":
        return
    import _winapi

    # mintty's terminal is a pipe named for its pty; any other pipe isn't one
    for name, expected in [
        ("msys-1888ae32e00d56aa-pty0-to-master", True),
        ("cygwin-1888ae32e00d56aa-pty3-from-master", True),
        ("calkit-test-not-a-pty", False),
    ]:
        path = rf"\\.\pipe\{name}"
        server = _winapi.CreateNamedPipe(
            path,
            _winapi.PIPE_ACCESS_DUPLEX,
            _winapi.PIPE_WAIT,
            1,
            4096,
            4096,
            0,
            _winapi.NULL,
        )
        try:
            with open(path, "wb", buffering=0) as client:
                assert calkit.core.is_mintty(client) is expected, name
        finally:
            _winapi.CloseHandle(server)


def test_save_calkit_info_keeps_line_endings(tmp_dir):
    # On Windows, writing calkit.yaml in text mode turned an LF file's
    # every line into CRLF, so the whole file showed as changed
    info = {"name": "p", "owner": "o"}
    for newline in (b"\n", b"\r\n"):
        with open("calkit.yaml", "wb") as f:
            f.write(b"name: p" + newline)
        calkit.save_calkit_info(info)
        with open("calkit.yaml", "rb") as f:
            raw = f.read()
        assert raw.replace(b"\r\n", b"\n").count(b"\n") == 2
        if newline == b"\n":
            assert b"\r" not in raw
        else:
            assert raw.count(b"\r\n") == 2
        assert calkit.load_calkit_info() == info


def test_save_calkit_info_preserves_unicode(tmp_dir):
    # Regression: on Windows, opening calkit.yaml without encoding="utf-8"
    # writes as cp1252, which either errors or corrupts non-ASCII content
    # (e.g., the Greek letter "ν") into mojibake ("Î½"). ruamel dumps raw
    # unicode (allow_unicode=True), so the encoding of the file handle matters.
    info = {"name": "p", "owner": "o", "title": "viscosity ν"}
    calkit.save_calkit_info(info)
    # The value must survive the round-trip intact.
    assert calkit.load_calkit_info()["title"] == "viscosity ν"
    # Raw bytes must be the UTF-8 encoding of "ν", not cp1252 mojibake.
    raw = open("calkit.yaml", "rb").read()
    assert "ν".encode("utf-8") in raw
    assert "Î½".encode("utf-8") not in raw


def test_set_yaml_item() -> None:
    import io

    def set_item(txt: str, key: str, value: object) -> str:
        info = calkit.ryaml.load(txt)
        calkit.set_yaml_item(info["envs"], key, value)
        buf = io.StringIO()
        calkit.ryaml.dump(info, buf)
        return buf.getvalue()

    # A new item goes above the blank line and comment ending the mapping,
    # whether they trail a mapping or a sequence
    txt = "envs:\n  a:\n    kind: uv\n\n# Stages\npipeline: {}\n"
    assert set_item(txt, "b", {"kind": "conda", "deps": ["x"]}) == (
        "envs:\n  a:\n    kind: uv\n  b:\n    kind: conda\n    deps:\n"
        "      - x\n\n# Stages\npipeline: {}\n"
    )
    txt = "envs:\n  a:\n    deps:\n      - x\n\npipeline: {}\n"
    assert set_item(txt, "b", {}) == (
        "envs:\n  a:\n    deps:\n      - x\n  b: {}\n\npipeline: {}\n"
    )
    # A comment at the end of the last item's line stays on it
    txt = "envs:\n  a:\n    kind: uv  # Fast\n\npipeline: {}\n"
    assert set_item(txt, "b", {"kind": "conda"}) == (
        "envs:\n  a:\n    kind: uv  # Fast\n  b:\n    kind: conda\n"
        "\npipeline: {}\n"
    )
    txt = "envs:\n  a:\n    kind: uv  # Fast\npipeline: {}\n"
    assert set_item(txt, "b", {"kind": "conda"}) == (
        "envs:\n  a:\n    kind: uv  # Fast\n  b:\n    kind: conda\n"
        "pipeline: {}\n"
    )
    # Replacing the last item keeps the blank line, and replacing another
    # leaves it where it was
    txt = "envs:\n  a:\n    kind: uv\n  b:\n    kind: uv\n\npipeline: {}\n"
    for key in ["a", "b"]:
        assert set_item(txt, key, {"kind": "conda"}) == txt.replace(
            f"{key}:\n    kind: uv", f"{key}:\n    kind: conda"
        )
    # A scalar replacing the last item keeps the comment at the end of its
    # line too
    txt = "envs:\n  a: 1  # eol\n\nnext: 2\n"
    assert set_item(txt, "a", 5) == "envs:\n  a: 5  # eol\n\nnext: 2\n"
    txt = "envs:\n  a:\n    b: 1  # eol\n\nnext: 2\n"
    assert set_item(txt, "a", 5) == "envs:\n  a: 5\n\nnext: 2\n"
    # Plain dicts, e.g., environments converted from a list, still get set
    envs: dict = {"a": {"kind": "uv"}}
    calkit.set_yaml_item(envs, "b", {"kind": "conda"})
    assert envs == {"a": {"kind": "uv"}, "b": {"kind": "conda"}}


def test_load_calkit_info(tmp_dir, monkeypatch):
    subpath = "some/project"
    os.makedirs(subpath)
    with open(subpath + "/calkit.yaml", "w") as f:
        calkit.ryaml.dump(
            {
                "name": "some-project",
                "owner": "someone",
                "environments": {
                    "env1": {"kind": "docker", "image": "ubuntu"},
                    "env2": {"kind": "docker", "image": "openfoam"},
                },
            },
            f,
        )
    ck_info = calkit.load_calkit_info(wdir=subpath)
    assert ck_info["name"] == "some-project"
    assert ck_info["environments"]["env1"]["image"] == "ubuntu"
    assert ck_info["environments"]["env2"]["image"] == "openfoam"
    # The working directory is used when no wdir is passed
    monkeypatch.chdir(subpath)
    ck_info = calkit.load_calkit_info()
    assert ck_info["environments"]["env1"]["image"] == "ubuntu"
    assert ck_info["environments"]["env2"]["image"] == "openfoam"
    # The fast loader reads scalars as YAML 1.2, like the round-trip one,
    # rather than PyYAML's 1.1, where these would be bools, 90, and 8
    with open("calkit.yaml", "w") as f:
        f.write("name: on\nanswer: no\ntime: 1:30\ncount: 010\nok: true\n")
    expected = {
        "name": "on",
        "answer": "no",
        "time": "1:30",
        "count": 10,
        "ok": True,
    }
    assert calkit.load_calkit_info(read_only=True) == expected
    assert calkit.load_calkit_info() == expected
    # A project with no calkit.yaml loads as an empty dict
    os.remove("calkit.yaml")
    assert calkit.load_calkit_info() == {}


def test_iter_projects(tmp_dir):
    def write(wdir, info):
        os.makedirs(wdir, exist_ok=True)
        with open(os.path.join(wdir, "calkit.yaml"), "w") as f:
            calkit.ryaml.dump(info, f)

    write(
        ".",
        {
            "name": "root",
            "subprojects": [
                {"path": "sub1"},
                {"path": "sub2"},
                # Declared but never created, so there's nothing to read
                {"path": "missing"},
                # Not a mapping, and a mapping with no path
                "sub1",
                {"description": "no path"},
            ],
        },
    )
    write("sub1", {"name": "sub1", "subprojects": [{"path": "nested"}]})
    write("sub1/nested", {"name": "nested"})
    write("sub2", {"name": "sub2"})
    # A directory with no calkit.yaml isn't a project
    os.makedirs("missing", exist_ok=True)
    found = [(wdir, info["name"]) for wdir, info in calkit.iter_projects()]
    assert found == [
        (".", "root"),
        ("sub1", "sub1"),
        (os.path.join("sub1", "nested"), "nested"),
        ("sub2", "sub2"),
    ]
    # Starting from a subproject yields paths relative to it
    assert [wdir for wdir, _ in calkit.iter_projects(wdir="sub1")] == [
        "sub1",
        os.path.join("sub1", "nested"),
    ]
    # A subproject naming itself, or its parent, terminates
    write(
        "sub2",
        {"name": "sub2", "subprojects": [{"path": "."}, {"path": ".."}]},
    )
    assert [wdir for wdir, _ in calkit.iter_projects()] == [
        ".",
        "sub1",
        os.path.join("sub1", "nested"),
        "sub2",
    ]
    assert calkit.describe_project(".") == ""
    assert calkit.describe_project("sub1/nested") == (
        "subproject 'sub1/nested': "
    )
    assert calkit.qualify_with_project(".", "env") == "env"
    assert calkit.qualify_with_project(
        os.path.join("sub1", "nested"), "env"
    ) == ("sub1/nested:env")
    # A project is checked from its own directory, with its own .env
    with open(os.path.join("sub1", ".env"), "w") as f:
        f.write("CALKIT_TEST_SUB1_VAR=from-sub1\n")
    cwd = os.getcwd()
    with calkit.in_project("sub1"):
        assert os.getcwd() == os.path.join(cwd, "sub1")
        assert os.environ.pop("CALKIT_TEST_SUB1_VAR") == "from-sub1"
    assert os.getcwd() == cwd


def test_get_env_var_dep_names():
    ck_info = {
        "dependencies": [
            {"name": "MY_ENV_VAR", "kind": "env-var"},
            {"name": "MY_APP", "kind": "app"},
            "something-else",
            {"MY_OTHER_ENV_VAR": {"kind": "env-var"}},
        ]
    }
    assert calkit.get_env_var_dep_names(ck_info) == [
        "MY_ENV_VAR",
        "MY_OTHER_ENV_VAR",
    ]


def test_check_system_deps(tmp_dir):
    ck_info = {
        "dependencies": [
            "uv",
            {"kind": "env-var", "name": "MY_ENV_VAR"},
            {"MY_ENV_VAR2": {"kind": "env-var"}},
        ]
    }
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    subprocess.check_call(
        ["calkit", "check", "dependencies"],
        env=os.environ.copy() | {"MY_ENV_VAR": "5", "MY_ENV_VAR2": "55"},
    )
    with pytest.raises(ValueError):
        calkit.check_system_deps()


def test_get_requirements_honors_the_old_key():
    reqs = ["git", {"kind": "cpu-count", "min": 2}]
    assert calkit.get_requirements({"requirements": reqs}) == reqs
    # 'dependencies' is what this key used to be called
    assert calkit.get_requirements({"dependencies": reqs}) == reqs
    assert calkit.get_requirements({}) == []
    # Saying it twice in two places is two places for it to drift apart
    with pytest.raises(ValueError, match="merge them"):
        calkit.get_requirements(
            {"requirements": ["git"], "dependencies": ["uv"]}
        )
    # The old name still works, and says so -- once per process, since a
    # single command reads the list several times over
    calkit.core._warned_deprecated_dependencies_key = False
    with mock.patch("calkit.cli.warn") as warn:
        calkit.get_requirements({"dependencies": reqs})
        calkit.get_requirements({"dependencies": reqs})
        calkit.get_requirements({"requirements": reqs})
    assert warn.call_count == 1
    assert "deprecated" in warn.call_args[0][0]
    # It goes to stderr, so it can't corrupt machine-readable output
    assert warn.call_args.kwargs["err"]
    # Env-var names are read through whichever key was used
    ck_info = {"requirements": [{"name": "MY_VAR", "kind": "env-var"}]}
    assert calkit.get_env_var_dep_names(ck_info) == ["MY_VAR"]


def test_check_property_requirement():
    from calkit.core import check_property_requirement as check

    info = {
        "cpu_count": 8,
        "memory_gb": 32.0,
        "os": "Linux",
        "calkit_python_version": "3.12.4",
    }
    # Numeric properties are bounded from either side
    check({"kind": "cpu-count", "min": 8}, info)
    check({"kind": "cpu-count", "max": 8}, info)
    check({"kind": "memory-gb", "min": 16, "max": 64}, info)
    with pytest.raises(ValueError, match="at least 16"):
        check({"kind": "cpu-count", "min": 16}, info)
    with pytest.raises(ValueError, match="at most 4"):
        check({"kind": "cpu-count", "max": 4}, info)
    # A bound is what makes the entry say anything at all
    with pytest.raises(ValueError, match="lock"):
        check({"kind": "cpu-count"}, info)
    with pytest.raises(ValueError, match="lock"):
        check({"kind": "os"}, info)
    # Values match case-insensitively, and a list means any of them
    check({"kind": "os", "equals": "linux"}, info)
    check({"kind": "os", "equals": ["Darwin", "Linux"]}, info)
    with pytest.raises(ValueError, match="'Darwin' is required"):
        check({"kind": "os", "equals": "Darwin"}, info)
    # Globs match case-insensitively too, and a list means any of them
    check({"kind": "os", "matches": "lin*"}, info)
    check({"kind": "os", "matches": ["darwin", "L?nux"]}, info)
    with pytest.raises(ValueError, match="doesn't match 'win\\*'"):
        check({"kind": "os", "matches": "win*"}, info)
    # Versions compare as versions rather than as strings
    check({"kind": "calkit-python-version", "version_spec": ">=3.11"}, info)
    with pytest.raises(ValueError, match=">=3.13"):
        check(
            {"kind": "calkit-python-version", "version_spec": ">=3.13"}, info
        )
    with pytest.raises(ValueError, match="can't be read as a version"):
        check({"kind": "os", "version_spec": ">=1"}, info)
    # A property the machine doesn't report is unanswered, not satisfied
    with pytest.raises(ValueError, match="doesn't report it"):
        check({"kind": "cpu-count", "min": 1}, {})
    # The machine an error talks about is the one that was checked
    with pytest.raises(ValueError, match="host 'box' has cpu-count"):
        check(
            {"kind": "cpu-count", "min": 16}, info, described_as="host 'box'"
        )
    # A GPU property is met when any GPU meets it, e.g., the discrete one
    # beside an integrated one
    info["gpus"] = [
        {
            "name": "AMD Radeon(TM) Graphics",
            "vendor": "amd",
            "arch": "gfx1036",
        },
        {"name": "AMD Radeon RX 9070 XT", "vendor": "amd", "arch": "gfx1201"},
    ]
    check({"kind": "gpu-arch", "equals": "gfx1201"}, info)
    check({"kind": "gpu-name", "matches": "*rx 90?0*"}, info)
    check({"kind": "gpu-vendor", "equals": ["nvidia", "AMD"]}, info)
    with pytest.raises(ValueError, match="No GPU on this machine meets") as e:
        check({"kind": "gpu-arch", "equals": "sm_89"}, info)
    assert "'gfx1036'" in str(e.value) and "'gfx1201'" in str(e.value)
    # With one GPU, its own mismatch is the whole story
    info["gpus"] = info["gpus"][1:]
    with pytest.raises(ValueError, match="'gfx1201', which doesn't match"):
        check({"kind": "gpu-arch", "matches": "sm_*"}, info)
    # A GPU that doesn't report a property can't meet it, and neither can
    # a machine with no GPU, but a machine that reports no GPU list at all
    # is unanswered
    info["gpus"] = [{"name": "Apple M4 Pro", "vendor": "apple", "arch": None}]
    with pytest.raises(ValueError, match="has no GPU that reports it"):
        check({"kind": "gpu-arch", "equals": "gfx1201"}, info)
    info["gpus"] = []
    with pytest.raises(ValueError, match="has no GPU that reports it"):
        check({"kind": "gpu-vendor", "equals": "amd"}, info)
    with pytest.raises(ValueError, match="doesn't report it"):
        check({"kind": "gpu-vendor", "equals": "amd"}, {})


def test_get_gpus(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import calkit.core

    # A Linux machine using ROCm wheels has no HIP runtime installed, so
    # its AMD GPUs are read from the kernel, skipping the CPU's node
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(
        "ctypes.CDLL", mock.Mock(side_effect=OSError("not found"))
    )
    nodes = {"0": 0, "1": 120001, "2": 90010}
    for node, version in nodes.items():
        (tmp_path / node).mkdir()
        (tmp_path / node / "properties").write_text(
            f"cpu_cores_count 8\ngfx_target_version {version}\n"
        )
    real_glob = calkit.core.glob.glob
    monkeypatch.setattr(
        calkit.core.glob,
        "glob",
        lambda pattern: (
            real_glob(str(tmp_path / "*" / "properties"))
            if pattern.startswith("/sys/class/kfd")
            else real_glob(pattern)
        ),
    )
    assert calkit.core._get_amd_gpus() == [
        {"name": None, "vendor": "amd", "arch": "gfx1201"},
        {"name": None, "vendor": "amd", "arch": "gfx90a"},
    ]
    # NVIDIA GPUs come from nvidia-smi, whose names can hold commas
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(
        calkit.core.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args, 0, stdout="NVIDIA GeForce RTX 4090, 8.9\nA, B, 9.0\n"
        ),
    )
    assert calkit.core._get_nvidia_gpus() == [
        {
            "name": "NVIDIA GeForce RTX 4090",
            "vendor": "nvidia",
            "arch": "sm_89",
        },
        {"name": "A, B", "vendor": "nvidia", "arch": "sm_90"},
    ]
    # A driver too old to report compute_cap still reports names
    monkeypatch.setattr(
        calkit.core.subprocess,
        "run",
        lambda args, **kwargs: subprocess.CompletedProcess(
            args,
            *(
                (2, "")
                if "compute_cap" in args[1]
                else (0, "Tesla K80\nTesla K80\n")
            ),
        ),
    )
    assert (
        calkit.core._get_nvidia_gpus()
        == [{"name": "Tesla K80", "vendor": "nvidia", "arch": None}] * 2
    )
    # A driver that fails to answer is a machine without that GPU
    monkeypatch.setattr(
        calkit.core.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args, 9, ""),
    )
    assert calkit.core._get_nvidia_gpus() == []
    monkeypatch.setattr(
        calkit.core,
        "_get_amd_gpus",
        mock.Mock(side_effect=OSError("driver crashed")),
    )
    monkeypatch.setattr(calkit.core.platform, "system", lambda: "Linux")
    calkit.core.get_gpus.cache_clear()
    try:
        assert calkit.core.get_gpus() == ()
    finally:
        calkit.core.get_gpus.cache_clear()


def test_check_requirements_checks_machine_properties(tmp_dir):
    ck_info = {"requirements": [{"kind": "cpu-count", "min": 1}]}
    with open("calkit.yaml", "w") as f:
        calkit.ryaml.dump(ck_info, f)
    calkit.check_requirements(ck_info=ck_info, interactive=False)
    # A machine that can't meet them stops the run before anything else
    ck_info["requirements"] = [
        {"kind": "cpu-count", "min": 10_000},
        {"kind": "env-var", "name": "NOT_SET_ANYWHERE"},
    ]
    with pytest.raises(ValueError, match="cpu-count"):
        calkit.check_requirements(ck_info=ck_info, interactive=False)
    # An environment's own list is checked in place of the project's
    calkit.check_requirements(
        requirements=[{"kind": "cpu-count", "min": 1}], interactive=False
    )
    # check_system_deps is the old name for the same function
    assert calkit.check_system_deps is calkit.check_requirements


def test_check_requirements_reports_how_each_is_met(
    tmp_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil

    import calkit.conda
    import calkit.matlab

    # Conda off the PATH, where Calkit finds it anyway
    home = tmp_dir / "home"
    conda_path = home / "miniforge3" / "bin" / "conda"
    conda_path.parent.mkdir(parents=True)
    conda_path.touch()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(
        calkit.conda, "find_conda_exe", lambda: str(conda_path)
    )
    # LibreOffice on the PATH, as a binary named otherwise
    bin_dir = tmp_dir / "bin"
    bin_dir.mkdir()
    soffice_path = bin_dir / (
        "soffice.bat" if sys.platform == "win32" else "soffice"
    )
    soffice_path.touch(mode=0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    soffice = calkit.docx.find_soffice()
    assert soffice is not None
    path_root = tmp_dir / "app"
    path_root.mkdir()
    monkeypatch.setenv("CK_SECRET", "hunter2")
    monkeypatch.setenv("CK_APP_ROOT", str(path_root))
    # A MATLAB release with a product, installed where Calkit finds it
    matlab_root = tmp_dir / "MATLAB_R2025b"
    (matlab_root / "appdata" / "products").mkdir(parents=True)
    (matlab_root / "VersionInfo.xml").write_text(
        "<x>\n  <release>R2025b</release>\n</x>\n"
    )
    (
        matlab_root
        / "appdata"
        / "products"
        / "Optimization Toolbox 25.2 common.xml"
    ).touch()
    monkeypatch.setattr(
        calkit.matlab, "find_installs", lambda: {"R2025b": str(matlab_root)}
    )
    # The one on the PATH, which is what a stage running 'matlab' gets
    monkeypatch.setattr(
        calkit.matlab, "get_path_root", lambda: str(matlab_root)
    )
    monkeypatch.setattr(
        calkit.matlab,
        "get_product_names",
        lambda release: {"Optimization_Toolbox", "Simulink"},
    )
    system_info = {
        "cpu_count": 8,
        "memory_gb": 15.5,
        "os": "Linux",
        "machine_id": "abc123",
        "git_version": "git version 2.39.5",
    }
    requirements = [
        "calkit>=0.1",
        "conda",
        "libreoffice",
        "git>=2.30",
        {"kind": "env-var", "name": "CK_SECRET"},
        {"kind": "env-var-path", "name": "CK_APP_ROOT"},
        {"kind": "cpu-count", "min": 2},
        {"kind": "memory-gb", "min": 8, "max": 64},
        {"kind": "os", "equals": ["linux", "darwin"]},
        {"kind": "machine-id", "equals": "abc123"},
        {"kind": "setup", "name": "ok", "check_command": "true"},
        {
            "kind": "matlab",
            "release": "r2025B",
            "products": ["Optimization Toolbox"],
        },
    ]

    def check(checked: dict | None = None) -> list[str]:
        lines: list[str] = []
        calkit.check_requirements(
            requirements=requirements,
            system_info=system_info,
            interactive=False,
            checked=checked,
            report=lines.append,
        )
        return lines

    lines = check()
    assert lines == [
        "cpu-count: 8 (min 2)",
        "memory-gb: 15.5 (min 8, max 64)",
        "os: Linux (equals 'linux' or 'darwin')",
        "machine-id: matches",
        "CK_SECRET: set",
        f"CK_APP_ROOT: {path_root}",
        f"calkit: {calkit.__version__}",
        "conda: "
        + os.path.join("~", "miniforge3", "bin", "conda")
        + " (not on PATH)",
        f"libreoffice: {soffice}",
        f"git: {shutil.which('git')} (2.39.5)",
        "matlab: R2025b with Optimization Toolbox",
        "ok: passed",
    ]
    # A secret's value is never shown, nor a machine's raw ID
    assert not any("hunter2" in line or "abc123" in line for line in lines)
    # A setup step's last pass is reused from the cache
    cached = check()[-1]
    assert cached.startswith("ok: passed ") and cached.endswith(
        " ago (cached)"
    )
    # One checked before, e.g., for another stage, says so
    checked: dict = {}
    assert check(checked) == lines[:-1] + [cached]
    assert check(checked) == [
        f"{name}: checked above"
        for name in [
            "cpu-count",
            "memory-gb",
            "os",
            "machine-id",
            "CK_SECRET",
            "CK_APP_ROOT",
            "calkit",
            "conda",
            "libreoffice",
            "git",
            "matlab",
            "ok",
        ]
    ]
    # MATLAB without a release or product needed is said, as are a release
    # and products on another kind
    for req, message in [
        (
            {"kind": "matlab", "release": "R2019a"},
            "MATLAB on the PATH is R2025b, not R2019a",
        ),
        (
            {"kind": "matlab", "products": ["Simulink"]},
            "MATLAB R2025b on the PATH doesn't have Simulink",
        ),
        ({"name": "git", "release": "R2025b"}, "only a 'matlab' one"),
    ]:
        with pytest.raises(ValueError, match=message):
            calkit.check_requirements(
                requirements=[req], system_info=system_info, interactive=False
            )
    # Products named in any case are found when they can't be checked,
    # e.g., offline
    monkeypatch.setattr(calkit.matlab, "get_product_names", lambda r: None)
    calkit.check_requirements(
        requirements=[
            {"kind": "matlab", "products": ["optimization toolbox"]}
        ],
        system_info=system_info,
        interactive=False,
    )
    # A wrapper script is asked its release, and its products trusted
    wrapper_root = tmp_dir / "wrapper"
    monkeypatch.setattr(
        calkit.matlab, "get_path_root", lambda: str(wrapper_root)
    )
    monkeypatch.setattr(
        calkit.matlab, "ask_release", lambda exe, use_cache=True: "R2024b"
    )
    calkit.check_requirements(
        requirements=[
            {"kind": "matlab", "release": "R2024b", "products": ["Simulink"]}
        ],
        system_info=system_info,
        interactive=False,
    )
    # One installed elsewhere doesn't count, though where it is is said
    monkeypatch.setattr(calkit.matlab, "get_path_root", lambda: None)
    with pytest.raises(ValueError) as e:
        calkit.check_requirements(
            requirements=[{"kind": "matlab"}],
            system_info={},
            interactive=False,
        )
    assert "MATLAB isn't on the PATH; add " + str(matlab_root / "bin") in str(
        e.value
    )
    # Git, which a project always needs, isn't checked twice when declared,
    # however it's written
    for git_req in [
        "git>=2.30",
        {"kind": "app", "name": "git", "version_spec": ">=2.30"},
        {"git": {"version_spec": ">=2.30"}},
    ]:
        lines = []
        calkit.check_requirements(
            ck_info={"requirements": [git_req]},
            system_info=system_info,
            interactive=False,
            report=lines.append,
        )
        assert lines == [f"git: {shutil.which('git')} (2.39.5)"]


@pytest.mark.skipif(
    sys.platform == "win32", reason="Fakes an app with a shell script"
)
def test_check_requirements_offers_an_apps_setup_command(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}/usr/bin:/bin")
    log_path = tmp_path / "installed.json"
    monkeypatch.setattr(
        "calkit.install.get_install_log_path", lambda: str(log_path)
    )
    # The project's way in beats the registry's
    monkeypatch.setattr(
        "calkit.install.get_installer",
        lambda app: {"script": "exit 1", "path_add": []},
    )
    exe = fake_bin / "calkit-fake-app"
    setup_command = f"printf '#!/bin/sh\\n' > {exe} && chmod +x {exe}"
    req = {
        "kind": "app",
        "name": "calkit-fake-app",
        "setup_command": setup_command,
        "description": "Makes the fake things.",
    }
    # Without a terminal, it says how to install it and what it's for
    with pytest.raises(ValueError) as e:
        calkit.check_requirements(requirements=[req], interactive=False)
    assert str(e.value) == (
        "app 'calkit-fake-app' not found on this machine\n"
        "  Makes the fake things."
    )
    assert f"to install, run:  {setup_command}" in capsys.readouterr().out
    assert not exe.exists()
    # On one, declining says how to do it later
    with (
        mock.patch("builtins.input", return_value="n"),
        pytest.raises(ValueError, match="not found on this machine"),
    ):
        calkit.check_requirements(requirements=[req], interactive=True)
    out = capsys.readouterr().out
    assert "  Makes the fake things.\n" in out
    assert f"Skipped. Run '{setup_command}' when you want it." in out
    assert not exe.exists()
    # Agreeing runs it, and it's recorded like any install
    with mock.patch("builtins.input", return_value="y"):
        calkit.check_requirements(requirements=[req], interactive=True)
    assert exe.exists()
    log = calkit.install.read_install_log()
    assert [(r["app"], r["script"]) for r in log] == [
        ("calkit-fake-app", setup_command)
    ]
    # Without a way in, a platform hint and the description still show
    monkeypatch.setattr("calkit.install.get_installer", lambda app: None)
    with (
        mock.patch("calkit.install.sys.platform", "linux"),
        pytest.raises(ValueError) as e,
    ):
        calkit.check_requirements(
            requirements=[
                {"kind": "app", "name": "colima", "description": "VMs"}
            ],
            interactive=True,
        )
    assert str(e.value).startswith(
        "app 'colima' not found on this machine; Colima isn't needed on Linux"
    )
    assert str(e.value).endswith("\n  VMs")
    # Names apps go by are checked and installed as the binary they provide
    checked = []
    monkeypatch.setattr(
        "calkit.core.check_dep_exists",
        lambda name, *args, **kwargs: checked.append(name) or False,
    )
    monkeypatch.setattr(
        "calkit.install.get_installer",
        lambda app: (
            {"script": "true", "path_add": []} if app == "code" else None
        ),
    )
    with (
        mock.patch(
            "calkit.install.prompt_and_install", return_value=False
        ) as m_prompt,
        # Named as the project declares it
        pytest.raises(ValueError, match="app 'vscode' not found"),
    ):
        calkit.check_requirements(
            requirements=[{"kind": "app", "name": "vscode"}],
            interactive=True,
        )
    assert checked == ["code"]
    assert m_prompt.call_args.args == ("code",)


@pytest.mark.skipif(
    sys.platform == "win32", reason="Fakes an app with a shell script"
)
def test_check_requirements_setup_command_with_registered_installer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    # Where the registered installer puts the app, which isn't on PATH yet,
    # as ~/.local/bin isn't on a fresh machine
    hidden = tmp_path / "hidden"
    hidden.mkdir()
    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}/usr/bin:/bin")
    monkeypatch.setattr(
        "calkit.install.get_install_log_path",
        lambda: str(tmp_path / "installed.json"),
    )
    registered: dict = {"script": "exit 1", "path_add": str(hidden)}
    monkeypatch.setattr(
        "calkit.install.get_installer",
        lambda app: registered if app == "calkit-fake-app" else None,
    )
    # Declining the registered installer points at it by name, which is
    # what handles its prerequisites and records the install
    req = {"kind": "app", "name": "calkit-fake-app"}
    with (
        mock.patch("builtins.input", return_value="n"),
        pytest.raises(ValueError, match="not found on this machine"),
    ):
        calkit.check_requirements(requirements=[req], interactive=True)
    out = capsys.readouterr().out
    assert "Skipped. Run 'calkit install calkit-fake-app'" in out
    # The project's own command keeps where the registry says the app
    # lands, so installing it there is found, but not the registry's
    # prerequisites, which its command may not need
    registered["requires"] = ["calkit-missing-prereq"]
    exe = hidden / "calkit-fake-app"
    req["setup_command"] = f"printf '#!/bin/sh\\n' > {exe} && chmod +x {exe}"
    with mock.patch("builtins.input", return_value="y") as answer:
        calkit.check_requirements(requirements=[req], interactive=True)
    assert answer.call_count == 1
    assert exe.exists()
    assert "calkit-missing-prereq" not in capsys.readouterr().out


def test_check_app_version():
    from calkit.core import check_app_version, extract_version

    # A version has to be found in whatever the tool prints
    assert extract_version("git version 2.39.5") == "2.39.5"
    assert extract_version("uv 0.4.18 (a1b2c3d 2024-09-20)") == "0.4.18"
    assert extract_version("") is None
    # Not a year or part of a name, and in full with what's attached to it
    nvcc = (
        "Copyright (c) 2005-2024 NVIDIA\nCuda compilation tools, release 12.4"
    )
    assert extract_version(nvcc) == "12.4"
    assert (
        extract_version("gcc.exe (x86_64-posix, MinGW-W64) 8.1.0") == "8.1.0"
    )
    assert extract_version("perl 5, version 34 (v5.34.1)") == "5.34.1"
    assert extract_version("Python 3.12.10rc1") == "3.12.10"
    assert extract_version("Python 3.12.10rc1", full=True) == "3.12.10rc1"
    assert extract_version("10") == "10"
    # A dotted number can follow letters, and the first one is the tool's
    assert extract_version("go version go1.22.0 linux/amd64") == "1.22.0"
    assert extract_version("OpenSSH_9.6p1, LibreSSL 3.3.6") == "9.6"
    assert extract_version("ffmpeg version n6.1.1") == "6.1.1"
    # A bare number may have letters after it, as Windows Server's release
    assert extract_version("2025Server") == "2025"
    assert extract_version("2025Server", full=True) == "2025Server"
    assert extract_version("x86_64") is None
    # Requirements compare the number, so nvcc's isn't its copyright year
    with pytest.raises(ValueError, match="but '>=13' is required"):
        check_app_version("nvcc", ">=13", system_info={"nvcc_version": nvcc})
    # Keys are lowercase, whatever the app's name
    check_app_version("Rscript", ">=4", system_info={"rscript_version": "4.3"})
    info = {"git_version": "git version 2.39.5"}
    check_app_version("git", ">=2.30", system_info=info)
    check_app_version("git", "2.39.5", system_info=info)
    with pytest.raises(ValueError, match="but '>=3' is required"):
        check_app_version("git", ">=3", system_info=info)
    # A recorded version is judged against a spec the same way, with None
    # for one that can't be compared
    assert calkit.version_meets("3.14", ">=3.8")
    assert calkit.version_meets("3.1", ">=3.8") is False
    assert calkit.version_meets("2.39.5", "2.39.5")
    assert calkit.version_meets("found", ">=1") is None
    # A development build meets what its release does, and what names it
    assert calkit.version_meets("0.55.1.dev5+gd338009f0", ">=0.38")
    assert calkit.version_meets("0.53.2.dev3", "==0.53.2.dev3")
    assert calkit.version_meets("0.53.2.dev3", "0.53.2")
    assert calkit.version_meets("0.53.2.dev3", ">=0.54") is False
    with pytest.raises(ValueError):
        calkit.version_meets("1.0", ">>1")
    # An unreadable version is reported rather than failed, since plenty of
    # tools don't answer --version in any parseable way
    check_app_version("mystery", ">=1", system_info={}, probe_locally=False)
    # A version a system description doesn't carry is still read from the
    # machine, unless the machine in question isn't this one
    check_app_version("git", ">=1", system_info={})
    # Probes get no stdin and a timeout, and MATLAB is asked its own way
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        if cmd[0] == "hangs":
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
        if "java" in cmd:
            return subprocess.CompletedProcess(
                cmd, 0, stdout="", stderr='java version "1.8.0_402"\n'
            )
        return subprocess.CompletedProcess(
            cmd, 0, stdout="25.1.0.2943329 (R2025a)\n"
        )

    path_root = "calkit.matlab.get_path_root"
    with (
        mock.patch("calkit.core.subprocess.run", fake_run),
        mock.patch(path_root, lambda: None),
    ):
        assert calkit.get_dep_version("matlab") == "25.1.0.2943329 (R2025a)"
        assert calkit.get_dep_version("hangs") is None
        # Some tools print their version to stderr
        assert calkit.get_dep_version("java") == 'java version "1.8.0_402"'
        check_app_version("matlab", ">=25", system_info={})
    assert calls[0][0] == ["matlab", "-batch", "disp(version)"]
    assert calls[1][0] == ["hangs", "--version"]
    # One in an environment is asked there, without reading this machine's
    xenv = ["calkit", "xenv", "-n", "img", "--no-check", "--"]
    with (
        mock.patch("calkit.core.subprocess.run", fake_run),
        mock.patch(path_root, lambda: "/nowhere"),
    ):
        assert calkit.get_dep_version("java", env_name="img") == (
            'java version "1.8.0_402"'
        )
        assert calkit.get_dep_version("matlab", env_name="img") == (
            "25.1.0.2943329 (R2025a)"
        )
    assert calls[-2][0] == xenv + ["java", "--version"]
    assert calls[-1][0] == xenv + ["matlab", "-batch", "disp(version)"]
    assert all(kw["stdin"] is subprocess.DEVNULL for _, kw in calls)
    assert all(kw["timeout"] for _, kw in calls)
    # MATLAB installed is read where it's installed, without starting it
    with tempfile.TemporaryDirectory() as root:
        with open(os.path.join(root, "VersionInfo.xml"), "w") as f:
            f.write(
                "<x><version>25.2.0.3177638</version><release>R2025b"
                "</release><description>Update 5</description></x>"
            )
        with mock.patch(path_root, lambda: root):
            assert calkit.get_dep_version("matlab") == (
                "25.2.0.3177638 (R2025b) Update 5"
            )


def test_check_dep_exists_conda_off_path(monkeypatch, tmp_path):
    # Conda is frequently installed but not on the PATH (especially on
    # Windows). check_dep_exists should locate it via find_conda_exe rather
    # than relying on ``conda --version`` being directly runnable.
    import calkit.conda

    # Simulate conda being absent from the PATH but present in a typical
    # install location that find_conda_exe discovers.
    monkeypatch.setattr(
        calkit.conda, "find_conda_exe", lambda: "/opt/miniconda3/bin/conda"
    )
    monkeypatch.setattr(calkit.conda, "find_mamba_exe", lambda: None)
    assert calkit.check_dep_exists("conda", "app")
    assert not calkit.check_dep_exists("mamba", "app")
    # When neither is findable, it should report missing.
    monkeypatch.setattr(calkit.conda, "find_conda_exe", lambda: None)
    assert not calkit.check_dep_exists("conda", "app")
    # Office apps and LibreOffice aren't run by their names
    import calkit.office

    for found in [True, False]:
        monkeypatch.setattr(
            calkit.office,
            "find_app_path",
            lambda app: f"/Applications/{app}.app" if found else None,
        )
        monkeypatch.setattr(
            calkit.docx,
            "find_soffice",
            lambda: "/bin/soffice" if found else None,
        )
        for app in ["word", "excel", "powerpoint", "libreoffice"]:
            assert calkit.check_dep_exists(app, "app") is found
    # Julia runs through juliaup's launcher when its 'julia' isn't on the
    # PATH, but not with neither there
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("PATH", str(bin_dir))
    assert not calkit.check_dep_exists("julia", "app")
    for name in [
        "juliaup",
        "juliaup.exe",
        "julialauncher",
        "julialauncher.exe",
    ]:
        (bin_dir / name).write_text("")
        (bin_dir / name).chmod(0o755)
    assert calkit.check_dep_exists("julia", "app")


def test_get_md5(tmp_dir):
    with open("file1.txt", "w") as f:
        f.write("Hello world")
    with open("file2.txt", "w") as f:
        f.write("Hello world")
    assert calkit.get_md5("file1.txt") == calkit.get_md5("file2.txt")
    assert calkit.get_md5("file1.txt") == "3e25960a79dbc69b674cd4ec67a72c62"
    # Try a directory
    os.makedirs("mydir")
    with open("mydir/file3.txt", "w") as f:
        f.write("Hello again")
    with open("mydir/file4.txt", "w") as f:
        f.write("And again")
    dir_hash = calkit.get_md5("mydir")
    assert dir_hash == "edfc5cb4a1b7c90d07bca687716a75cd"
    dir_hash2 = calkit.get_md5("mydir", exclude_files=["file4.txt"])
    assert dir_hash2 == "f06b4641c3014439f44382db77164354"


def test_ryaml_dump_leaves_no_trailing_whitespace():
    # Wrapping must not leave a space before the fold.
    #
    # Whitespace-trimming tools strip those, and Calkit writes them back on
    # the next compile, so the two take turns rewriting the same file.
    import io

    import calkit

    # Value lengths near the wrap width are what trigger it
    for n in range(60, 92):
        buf = io.StringIO()
        data = {"stages": {"s": {"cmd": "python " + "a" * n}}}
        calkit.ryaml.dump(data, buf)
        text = buf.getvalue()
        assert not any(line != line.rstrip() for line in text.splitlines()), (
            f"trailing whitespace at length {n}: {text!r}"
        )
        assert calkit.ryaml.load(text) == data
    # A long key, e.g., an answer's condition, stays on one line, since a
    # key wrapped over two isn't valid YAML
    key = (
        "if same and pdf_same and eq_docx == eq_src and inline_docx == "
        "inline_src and threads_docx == threads_src"
    )
    for text in [
        f"questions:\n  - answer:\n      {key}: >-\n        Yes.\n",
        f"{key}: x\n",
    ]:
        data = calkit.ryaml.load(text)
        buf = io.StringIO()
        calkit.ryaml.dump(data, buf)
        assert f"{key}:" in buf.getvalue()
        assert calkit.ryaml.load(buf.getvalue()) == data


def test_ryaml_dump_failure(tmp_path):
    import io

    from ruamel.yaml.representer import RepresenterError

    import calkit

    # A failed dump doesn't send later ones to its stream, which emptied
    # calkit.yaml on the hub
    with pytest.raises(RepresenterError):
        calkit.ryaml.dump({"a": object()}, io.StringIO())
    buf = io.StringIO()
    calkit.ryaml.dump({"questions": ["q1", "q2"]}, buf)
    assert calkit.ryaml.load(buf.getvalue()) == {"questions": ["q1", "q2"]}
    # A path is only written once the dump succeeds
    fpath = tmp_path / "calkit.yaml"
    fpath.write_text("name: proj\n")
    with pytest.raises(RepresenterError):
        calkit.ryaml.dump({"a": object()}, fpath)
    assert fpath.read_text() == "name: proj\n"
    calkit.ryaml.dump({"name": "proj", "questions": ["q1"]}, fpath)
    assert calkit.ryaml.load(fpath) == {"name": "proj", "questions": ["q1"]}


def test_ryaml_dump_keeps_significant_trailing_whitespace():
    # In a block scalar a trailing space is content, not formatting.
    import io

    from ruamel.yaml.scalarstring import (
        FoldedScalarString,
        LiteralScalarString,
    )

    import calkit

    for value in [
        LiteralScalarString("x \ny\n"),
        FoldedScalarString("x \ny\n"),
    ]:
        buf = io.StringIO()
        calkit.ryaml.dump({"k": value}, buf)
        assert calkit.ryaml.load(buf.getvalue()) == {"k": value}


@pytest.mark.usefixtures("tmp_dir")
def test_ryaml_keeps_how_prose_was_wrapped() -> None:
    import copy
    import io
    from pathlib import Path

    import calkit

    def dumped(data: dict) -> str:
        buf = io.StringIO()
        calkit.ryaml.dump(data, buf)
        return buf.getvalue()

    # Wrapped narrower than ruamel's width, which used to re-fold it all
    text = (
        "title: A project\n"
        "questions:\n"
        "  - question: Does the new mesh change the drag coefficient by\n"
        "      more than the measurement uncertainty?\n"
        "    notes: The coarse and fine meshes agree to within two\n"
        "      percent, so the remaining difference comes from the\n"
        "      turbulence model rather than the resolution.\n"
    )
    with open("calkit.yaml", "w") as f:
        f.write(text)

    # However it's loaded, an untouched file is written back as it was
    with open("calkit.yaml") as f:
        from_file = calkit.ryaml.load(f)
    for data in [
        calkit.ryaml.load(text),
        from_file,
        calkit.ryaml.load(Path("calkit.yaml")),
        copy.deepcopy(from_file),
    ]:
        assert dumped(data) == text
    info = calkit.load_calkit_info()
    info["owner"] = "someone"
    calkit.save_calkit_info(info)
    with open("calkit.yaml") as f:
        assert f.read() == text + "owner: someone\n"
    # A save that fails leaves the file as it was
    with pytest.raises(Exception):
        calkit.save_calkit_info({**info, "bad": object()})
    with open("calkit.yaml") as f:
        assert f.read() == text + "owner: someone\n"
    # A value that's changed is wrapped at the width like any other
    data = calkit.ryaml.load(text)
    data["questions"][0]["notes"] += " And one more sentence to fold."
    out = dumped(data)
    assert "agree to within two\n" not in out
    assert calkit.ryaml.load(out) == data
    assert "      more than the measurement uncertainty?\n" in out
    # Nor are lines longer than the width, in plain values or folded
    # blocks, or long words, whether beside their key or below it
    long = "word " * 20 + "end"
    text = (
        f"notes: {long}\n"
        f"path: {'a/' * 45}b.json\n"
        f"below:\n  {'c/' * 45}d.json\n"
        f"answer: >-\n  {long}\n  and a second line.\n"
        f"single: >-\n  {long}\n"
    )
    assert dumped(calkit.ryaml.load(text)) == text
    # Unless they're new
    data = calkit.ryaml.load(text)
    data["notes"] = str(data["notes"])
    data["path"] = str(data["path"])
    out = dumped(data)
    assert f"notes: {long}\n" not in out
    assert "path:\n" in out
    assert calkit.ryaml.load(out) == data
    # Likewise double-quoted strings, including escapes, and flow lists,
    # however they were wrapped
    quoted = (
        f'quoted: "{long}"\n'
        f'escaped: "{long}\\t{{x:.0f}}"\n'
        f'wrapped: "{long}\n  ms"\n'
        f"items: [{', '.join(['item'] * 20)}]\n"
        "names: [one, two,\n    three]\n"
    )
    for data in [
        calkit.ryaml.load(quoted),
        copy.deepcopy(calkit.ryaml.load(quoted)),
    ]:
        assert dumped(data) == quoted
    # A break in quotes after an escape is left to ruamel
    continued = f'continued: "{long}\\\n  ms"\n'
    assert calkit.ryaml.load(dumped(calkit.ryaml.load(continued))) == (
        calkit.ryaml.load(continued)
    )
    # A quoted value replaced in code keeps its quotes, as ruamel keeps the
    # type of what it replaced, but is wrapped like any other new value
    data = calkit.ryaml.load(quoted)
    data["wrapped"] = f"{long} and more"
    out = dumped(data)
    assert 'wrapped: "word' in out
    assert f'wrapped: "{long} and more"\n' not in out
    assert calkit.ryaml.load(out) == data
    # Other dumpers can still write what was read, e.g., DVC writing
    # dvc.yaml
    import ruamel.yaml

    for source in [text, quoted]:
        buf = io.StringIO()
        ruamel.yaml.YAML().dump(calkit.ryaml.load(source), buf)
        assert calkit.ryaml.load(buf.getvalue()) == calkit.ryaml.load(source)


def test_move_path_references() -> None:
    import io

    assert calkit.get_moved_path("a/b.csv", "a/b.csv", "c.csv") == "c.csv"
    assert calkit.get_moved_path("a/b.csv", "a", "x/y") == "x/y/b.csv"
    assert calkit.get_moved_path("ab/c.csv", "a", "x") is None
    assert calkit.get_moved_path("a", "a/b.csv", "c.csv") is None
    text = """\
# The project
title: Moves
datasets:
  - path: data/raw.csv
    title: Raw data, with a title long enough that it would be wrapped if it were folded
  - path: data/imported.csv
    imported_from:
      project: someone/else
      path: data/raw.csv
figures:
  - path: "figures/plot.png"
    stage: plot
references:
  - path: refs.bib
    files:
      smith2020: data/raw.csv
showcase:
  - figure: figures/plot.png
  - text: data/raw.csv
environments:
  py:
    kind: venv
    path: data/requirements.txt
  box:
    kind: docker
    image: x
    wdir: data
questions:
  - question: Does it work?
    evidence:
      - path: data/raw.csv
      - path: data/raw.csv
        git_ref: v1
releases:
  v1:
    kind: project
    path: data
overleaf_sync:
  data:
    url: https://www.overleaf.com/project/1
    push_paths:
      - raw.csv
pipeline:
  stages:
    plot:
      kind: python-script
      script_path: scripts/plot.py
      environment: py
      description: Plots data/raw.csv
      args: [--input, data/raw.csv, --mode, data]
      iterate_over:
        - arg_name: path
          values: [data/raw.csv]
      inputs:
        - data/raw.csv  # The raw data
        - path: data/other.csv
        - from_stage_outputs: other
      outputs:
        - path: data/{n}.csv
          ignore: [raw.csv]
        - figures/plot.png
    nb:
      kind: jupyter-notebook
      notebook_path: nb.ipynb
      environment: py
      cell_outputs:
        - kind: table
          output_path: data/table.csv
    sub:
      kind: shell-command
      command: cat raw.csv
      environment: _system
      wdir: data
      inputs: [raw.csv, ../scripts/plot.py]
"""
    ck_info = calkit.ryaml.load(text)
    changes = calkit.move_path_references(ck_info, "data", "inputs")
    assert [(c.location, c.old, c.new) for c in changes] == [
        ("pipeline.stages.plot.args[1]", "data/raw.csv", "inputs/raw.csv"),
        ("pipeline.stages.plot.inputs[0]", "data/raw.csv", "inputs/raw.csv"),
        (
            "pipeline.stages.plot.inputs[1].path",
            "data/other.csv",
            "inputs/other.csv",
        ),
        (
            "pipeline.stages.plot.outputs[0].path",
            "data/{n}.csv",
            "inputs/{n}.csv",
        ),
        (
            "pipeline.stages.nb.cell_outputs[0].output_path",
            "data/table.csv",
            "inputs/table.csv",
        ),
        ("pipeline.stages.sub.wdir", "data", "inputs"),
        (
            "environments.py.path",
            "data/requirements.txt",
            "inputs/requirements.txt",
        ),
        ("datasets[0].path", "data/raw.csv", "inputs/raw.csv"),
        ("datasets[1].path", "data/imported.csv", "inputs/imported.csv"),
        ("references[0].files.smith2020", "data/raw.csv", "inputs/raw.csv"),
        ("questions[0].evidence[0].path", "data/raw.csv", "inputs/raw.csv"),
        ("overleaf_sync", "data", "inputs"),
    ]
    # Only the paths changed, with comments, quotes, and long lines kept
    buf = io.StringIO()
    calkit.ryaml.dump(ck_info, buf)
    expected = text
    for old, new in [
        (
            "- path: data/raw.csv\n    title",
            "- path: inputs/raw.csv\n    title",
        ),
        ("path: data/imported.csv", "path: inputs/imported.csv"),
        ("smith2020: data/raw.csv", "smith2020: inputs/raw.csv"),
        ("path: data/requirements", "path: inputs/requirements"),
        ("evidence:\n      - path: data", "evidence:\n      - path: inputs"),
        ("overleaf_sync:\n  data:", "overleaf_sync:\n  inputs:"),
        ("[--input, data/raw.csv", "[--input, inputs/raw.csv"),
        # ruamel keeps the comment's column
        ("- data/raw.csv  # The", "- inputs/raw.csv # The"),
        ("path: data/other.csv", "path: inputs/other.csv"),
        ("path: data/{n}.csv", "path: inputs/{n}.csv"),
        ("output_path: data/table", "output_path: inputs/table"),
        ("wdir: data\n      inputs", "wdir: inputs\n      inputs"),
    ]:
        assert old in expected
        expected = expected.replace(old, new)
    assert buf.getvalue() == expected
    # A file in a stage's working directory is relative to it, as is a push
    # path to its synced folder
    ck_info = calkit.ryaml.load(text)
    changes = calkit.move_path_references(
        ck_info, "data/raw.csv", "data/in/raw.csv"
    )
    stages = ck_info["pipeline"]["stages"]
    assert stages["sub"]["inputs"] == ["in/raw.csv", "../scripts/plot.py"]
    assert stages["plot"]["iterate_over"][0]["values"] == ["data/raw.csv"]
    assert stages["plot"]["outputs"][0]["ignore"] == ["raw.csv"]
    assert ck_info["overleaf_sync"]["data"]["push_paths"] == ["in/raw.csv"]
    assert ck_info["showcase"][1]["text"] == "data/raw.csv"
    assert len(changes) == 7
    # A quoted path stays quoted
    ck_info = calkit.ryaml.load(text)
    calkit.move_path_references(ck_info, "figures/plot.png", "figures/a.png")
    buf = io.StringIO()
    calkit.ryaml.dump(ck_info, buf)
    assert '- path: "figures/a.png"' in buf.getvalue()
    assert "  - figure: figures/a.png" in buf.getvalue()
    assert stages["plot"]["outputs"][1] == "figures/plot.png"
    assert (
        ck_info["pipeline"]["stages"]["plot"]["outputs"][1] == "figures/a.png"
    )
    # A stage's paths outside its wdir are still reached once it moves, as
    # are a synced folder's
    ck_info = calkit.ryaml.load(text)
    ck_info["overleaf_sync"]["data"]["push_paths"].append("../refs.bib")
    calkit.move_path_references(ck_info, "data", "nested/data")
    stages = ck_info["pipeline"]["stages"]
    assert stages["sub"]["wdir"] == "nested/data"
    assert stages["sub"]["inputs"] == ["raw.csv", "../../scripts/plot.py"]
    assert ck_info["overleaf_sync"]["nested/data"]["push_paths"] == [
        "raw.csv",
        "../../refs.bib",
    ]
    # What isn't a path is left as it's written, and a list used twice, with
    # a YAML alias, is only changed once
    ck_info = calkit.ryaml.load("""\
environments:
  py:
    kind: venv
    path: run/requirements.txt
    prefix: run/.venv
pipeline:
  stages:
    a:
      wdir: run
      args: ['^\\d+\\.csv$', s/a//g, http//x.y, ./out/../x]
      inputs: &in [../data/raw.csv]
    b:
      wdir: run
      inputs: *in
""")
    args = list(ck_info["pipeline"]["stages"]["a"]["args"])
    calkit.move_path_references(ck_info, "run", "deep/run")
    stages = ck_info["pipeline"]["stages"]
    assert stages["a"]["args"] == args
    assert stages["b"]["inputs"] == ["../../data/raw.csv"]
    assert ck_info["environments"]["py"]["prefix"] == "deep/run/.venv"
    # Moving what nothing refers to changes nothing
    ck_info = calkit.ryaml.load(text)
    assert calkit.move_path_references(ck_info, "dat", "x") == []


def test_update_readme_content():
    import calkit

    # A template's README keeps everything but its title, and the
    # description goes right under the new one
    text = "# Template title\n\nSome intro.\n\n```python calkit stage name=a\npass\n```\n"
    out = calkit.update_readme_content(text, "My project", "What it is.")
    assert out == (
        "# My project\n\nWhat it is.\n\nSome intro.\n\n"
        "```python calkit stage name=a\npass\n```\n"
    )
    # No description: only the title changes
    assert calkit.update_readme_content(text, "My project", None) == (
        text.replace("# Template title", "# My project")
    )
    # Only the first top-level heading is the title; '##' is not one
    text = "Intro first.\n\n## Section\n\n# Real title\n\nBody.\n"
    out = calkit.update_readme_content(text, "T", "D.")
    assert out == "Intro first.\n\n## Section\n\n# T\n\nD.\n\nBody.\n"
    # A README with no heading gets one put in front of it
    assert calkit.update_readme_content("Just prose.\n", "T", "D.") == (
        "# T\n\nD.\n\nJust prose.\n"
    )
    assert calkit.update_readme_content("", "T", "D.") == "# T\n\nD.\n"
    assert calkit.update_readme_content("", "T", None) == "# T\n"


def test_get_version_checked_app_names():
    ck_info = {
        "requirements": ["git", "calkit>=0.1", {"jq": {"version_spec": ">1"}}],
        "environments": {
            "ml": {"kind": "system", "requirements": ["matlab>=24"]},
            "far": {
                "kind": "system",
                "host": "calkit-test.invalid",
                "requirements": ["julia>=1.10"],
            },
            "py": {"kind": "uv-venv", "path": "r.txt"},
            "pick": {
                "kind": "switch",
                "switch": [
                    {"when": [{"os_is": "linux"}], "use": "far"},
                    {"use": "ml"},
                ],
            },
        },
        "pipeline": {
            "stages": {
                "s": {
                    "kind": "shell-command",
                    "command": "x",
                    "requirements": [
                        "ffmpeg>=6",
                        {"kind": "env-var", "name": "TOKEN"},
                    ],
                },
                "m": {
                    "kind": "shell-command",
                    "command": "x",
                    "environment": "ml:py",
                },
                "remote": {
                    "kind": "shell-command",
                    "command": "x",
                    "environment": "far:py",
                    "requirements": ["pandoc>=3"],
                },
                "switched": {
                    "kind": "shell-command",
                    "command": "x",
                    "environment": "pick",
                },
            }
        },
    }
    # Apps only required to exist aren't asked their version, and nor are
    # those checked on another machine, including a switch's remote option
    assert calkit.get_version_checked_app_names(ck_info) == [
        "jq",
        "ffmpeg",
        "matlab",
    ]
    # Nor those of stages the run doesn't reach
    assert calkit.get_version_checked_app_names(
        ck_info, stage_names={"s"}
    ) == ["jq", "ffmpeg"]
    # Apps are asked as the binary they provide, e.g., code for vscode
    ck_info["requirements"].append("vscode>=1.80")
    assert calkit.get_version_checked_app_names(
        ck_info, stage_names=set()
    ) == ["jq", "code"]
    # A malformed requirement says how to write one
    ck_info["environments"]["ml"]["requirements"] = [{"app": "sbatch"}]
    with pytest.raises(ValueError, match="list an app by name"):
        calkit.get_version_checked_app_names(ck_info)
    # So does one whose name isn't text, e.g., an unquoted {var} in YAML
    for req in [
        {"kind": "app", "name": {"var": None}, "version_spec": ">=1"},
        {"name": {"var": None}},
    ]:
        ck_info["environments"]["ml"]["requirements"] = [req]
        with pytest.raises(ValueError, match="'name' must be text"):
            calkit.get_version_checked_app_names(ck_info)


def test_write_json_waits_for_reader_on_windows(tmp_path: Path) -> None:
    path = tmp_path / "data.json"
    denied = PermissionError("Access is denied")
    # A brief denial on Windows is retried until the write lands
    with (
        mock.patch("calkit.core.sys.platform", "win32"),
        mock.patch("time.sleep") as m_sleep,
        mock.patch(
            "calkit.core.os.replace",
            side_effect=[denied, denied, mock.DEFAULT],
            wraps=os.replace,
        ) as m_replace,
    ):
        calkit.write_json(str(path), [1])
    assert m_replace.call_count == 3
    assert m_sleep.call_count == 2
    # One that never clears is raised, leaving no temporary file
    path.unlink(missing_ok=True)
    with (
        mock.patch("calkit.core.sys.platform", "win32"),
        mock.patch("time.sleep"),
        mock.patch("calkit.core.os.replace", side_effect=denied),
        pytest.raises(PermissionError),
    ):
        calkit.write_json(str(path), [2])
    assert list(tmp_path.iterdir()) == []
    # Elsewhere a denial is real, so it isn't retried
    with (
        mock.patch("calkit.core.sys.platform", "linux"),
        mock.patch("time.sleep") as m_sleep,
        mock.patch("calkit.core.os.replace", side_effect=denied) as m_replace,
        pytest.raises(PermissionError),
    ):
        calkit.write_json(str(path), [3])
    assert m_replace.call_count == 1
    m_sleep.assert_not_called()
    # A real reader holding the file open doesn't fail the write
    calkit.write_json(str(path), [4])
    reader = open(path)
    timer = threading.Timer(0.2, reader.close)
    timer.start()
    try:
        calkit.write_json(str(path), [5])
    finally:
        timer.join()
        reader.close()
    assert json.loads(path.read_text()) == [5]


def test_get_auto_ignore_path():
    assert (
        calkit.get_auto_ignore_path(
            "notebooks/.ipynb_checkpoints/fade-checkpoint.ipynb"
        )
        == "notebooks/.ipynb_checkpoints/"
    )
    assert (
        calkit.get_auto_ignore_path(".ipynb_checkpoints/a-checkpoint.ipynb")
        == ".ipynb_checkpoints/"
    )
    assert (
        calkit.get_auto_ignore_path("src/pkg/__pycache__/mod.cpython-312.pyc")
        == "src/pkg/__pycache__/"
    )
    assert calkit.get_auto_ignore_path("sub/.DS_Store") == "sub/.DS_Store"
    assert (
        calkit.get_auto_ignore_path(".venv/bin/python") == ".venv/bin/python"
    )
    assert calkit.get_auto_ignore_path("notebooks/fade.ipynb") is None
    assert calkit.get_auto_ignore_path("notes/.ipynb_checkpoints.md") is None
    # Office and LibreOffice lock files take one line wherever they are
    assert calkit.get_auto_ignore_path("~$paper.docx") == "~$*"
    assert calkit.get_auto_ignore_path("talks/a/~$deck.pptx") == "~$*"
    assert (
        calkit.get_auto_ignore_path("data/.~lock.results.xlsx#") == ".~lock.*#"
    )
    assert calkit.get_auto_ignore_path("talks/deck.pptx") is None
    assert calkit.get_auto_ignore_path("notes/a~$b.txt") is None
    assert calkit.get_auto_ignore_path("~$dir/deck.pptx") is None
    assert calkit.get_auto_ignore_path("data/.~lock.results.xlsx") is None


def _git(*args: str, cwd: str = ".") -> str:
    return subprocess.check_output(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            *args,
        ],
        cwd=cwd,
        text=True,
    )


def _make_project() -> None:
    """A repo whose pipeline hashes LF text files, some pinned, plus a
    binary and an untracked output."""
    _git("init", "-q")
    os.makedirs("src")
    with open("src/a.py", "w", newline="\n") as f:
        f.write("x = 1\n")
    with open("pinned.txt", "w", newline="\n") as f:
        f.write("pinned\n")
    with open("out.txt", "w", newline="\n") as f:
        f.write("out\n")
    with open("data.bin", "wb") as f:
        f.write(b"\0\1\n\2")
    with open(".gitattributes", "w", newline="\n") as f:
        f.write("pinned.txt eol=lf\n")
    with open("dvc.yaml", "w", newline="\n") as f:
        f.write(
            "stages:\n"
            "  make:\n"
            "    cmd: echo\n"
            "    deps:\n"
            "      - src\n"
            "      - pinned.txt\n"
            "      - data.bin\n"
            "      - ${item}.csv\n"
            "    outs:\n"
            "      - out.txt:\n"
            "          cache: false\n"
            "      - in-dvc.csv\n"
        )
    _git("add", "-A")
    _git("commit", "-qm", "Set up")


def test_check_pipeline_eol(tmp_dir):
    _make_project()
    found = {f.path: f for f in calkit.check_pipeline_eol()}
    # A dependency inside a directory and a Git-tracked output, but not a
    # pinned file, a binary, or what Git doesn't track
    assert sorted(found) == ["out.txt", "src/a.py"]
    assert all(f.at_risk and not f.rewritten for f in found.values())
    res = check_reproducibility()
    assert res.eol_unpinned == ["out.txt", "src/a.py"]
    assert "[-c line-endings]" in res.to_pretty()
    # Pinning everything leaves nothing to report
    with open(".gitattributes", "w", newline="\n") as f:
        f.write("* text=auto eol=lf\n")
    assert calkit.check_pipeline_eol() == []
    assert check_reproducibility().eol_unpinned == []


def test_check_pipeline_eol_rewritten(tmp_dir):
    """A checkout with ``core.autocrlf``, as on Windows, has CRLF where
    Git has LF."""
    os.makedirs("origin")
    os.chdir("origin")
    _make_project()
    os.chdir("..")
    _git("-c", "core.autocrlf=true", "clone", "-q", "origin", "clone")
    os.chdir("clone")
    _git("config", "core.autocrlf", "true")
    found = {f.path: f for f in calkit.check_pipeline_eol()}
    assert sorted(found) == ["out.txt", "src/a.py"]
    assert all(f.rewritten and not f.pinned for f in found.values())
    # Pinned now, but this checkout is still behind until it's redone
    with open(".gitattributes", "w", newline="\n") as f:
        f.write("* text=auto eol=lf\n")
    found = {f.path: f for f in calkit.check_pipeline_eol()}
    assert all(f.rewritten and f.pinned for f in found.values())
    assert {"out.txt", "src/a.py"} <= set(calkit.convert_worktree_eol())
    assert calkit.check_pipeline_eol() == []
    assert _git("status", "--porcelain") == " M .gitattributes\n"


def test_list_tracked_eol_outside_git(tmp_dir):
    assert calkit.list_tracked_eol(["anything"]) == []


def test_run_warns_for_rewritten(tmp_dir):
    """`calkit run` says so when this checkout's line endings make stages
    look out of date, and stays quiet otherwise."""
    os.makedirs("origin")
    os.chdir("origin")
    subprocess.check_call(["calkit", "init"])
    # As in a project from before init pinned line endings
    os.remove(".gitattributes")
    _git("commit", "-qam", "Unpin")
    with open("in.txt", "w", newline="\n") as f:
        f.write("in\n")
    ck_info = calkit.load_calkit_info()
    ck_info["pipeline"] = {
        "stages": {
            "copy": {
                "kind": "shell-command",
                "environment": "_system",
                "command": "cat in.txt > out.txt",
                "inputs": ["in.txt"],
                "outputs": [{"path": "out.txt", "storage": "git"}],
            }
        }
    }
    calkit.save_calkit_info(ck_info)
    result = subprocess.run(["calkit", "run"], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "line endings" not in result.stdout + result.stderr
    _git("add", "-A")
    _git("commit", "-qm", "Run")
    os.chdir("..")
    _git("-c", "core.autocrlf=true", "clone", "-q", "origin", "clone")
    os.chdir("clone")
    _git("config", "core.autocrlf", "true")
    result = subprocess.run(["calkit", "run"], capture_output=True, text=True)
    out = result.stdout + result.stderr
    assert "have CRLF line endings here but LF in Git" in out
    assert "calkit fix line-endings" in out
    # Which fixes it, without anything left to show as modified
    _git("reset", "-q", "--hard")
    subprocess.check_call(["calkit", "fix", "line-endings"])
    assert _git("status", "--porcelain") == "?? .gitattributes\n"
    result = subprocess.run(["calkit", "run"], capture_output=True, text=True)
    out = result.stdout + result.stderr
    assert result.returncode == 0, out
    assert "line endings" not in out
    assert _git("status", "--porcelain") == "?? .gitattributes\n"


def test_pin_eol(tmp_dir):
    """Pinning a repo checked out with CRLF, as on Windows, makes no
    committed file read as changed, and leaves the checkout clean."""
    os.makedirs("origin")
    os.chdir("origin")
    _git("init", "-q")
    # So the CRLF file is committed with CRLF, on Windows too
    _git("config", "core.autocrlf", "false")
    with open("lf.txt", "w", newline="\n") as f:
        f.write("a\nb\n")
    with open("crlf.txt", "w", newline="") as f:
        f.write("a\r\nb\r\n")
    with open("run.bat", "w", newline="\n") as f:
        f.write("@echo off\n")
    with open("data.bin", "wb") as f:
        f.write(b"\0\1\r\n\2")
    with open(".gitattributes", "w", newline="\n") as f:
        f.write("*.txt diff\n")
    _git("add", "-A")
    _git("commit", "-qm", "Set up")
    os.chdir("..")
    _git("-c", "core.autocrlf=true", "clone", "-q", "origin", "clone")
    os.chdir("clone")
    _git("config", "core.autocrlf", "true")
    with open("lf.txt", "rb") as f:
        assert f.read() == b"a\r\nb\r\n"
    # An uncommitted change survives
    with open("lf.txt", "ab") as f:
        f.write(b"c\r\n")
    res = calkit.pin_eol()
    assert res.wrote_gitattributes
    # The batch file is CRLF here already
    assert res.converted == ["lf.txt"]
    with open("lf.txt", "rb") as f:
        assert f.read() == b"a\nb\nc\n"
    with open("run.bat", "rb") as f:
        assert f.read() == b"@echo off\r\n"
    with open("crlf.txt", "rb") as f:
        assert f.read() == b"a\r\nb\r\n"
    with open("data.bin", "rb") as f:
        assert f.read() == b"\0\1\r\n\2"
    with open(".gitattributes") as f:
        attrs = f.read()
    # First, so the project's own rules still win
    assert attrs.startswith("# >>> calkit line endings")
    assert attrs.endswith("\n\n*.txt diff\n")
    assert _git("status", "--porcelain") == (" M .gitattributes\n M lf.txt\n")
    assert _git("diff", "--stat", "--", "lf.txt").count("|") == 1
    # Again, nothing to do
    res = calkit.pin_eol()
    assert not res.wrote_gitattributes and res.converted == []
    # On macOS or Linux, the batch file is the one to rewrite
    os.chdir("../origin")
    res = calkit.pin_eol()
    assert res.converted == ["run.bat"]
    with open("run.bat", "rb") as f:
        assert f.read() == b"@echo off\r\n"
    assert _git("status", "--porcelain") == " M .gitattributes\n"


def test_pin_eol_many_files(tmp_dir, monkeypatch):
    os.makedirs("origin/d")
    os.chdir("origin")
    _git("init", "-q")
    # More characters of paths than a command line on Windows can hold
    names = [f"d/{'x' * 80}-{i:04}.txt" for i in range(400)]
    for name in names:
        with open(name, "w", newline="\n") as f:
            f.write("a\nb\n")
    _git("add", "-A")
    _git("commit", "-qm", "Set up")
    os.chdir("..")
    _git("-c", "core.autocrlf=true", "clone", "-q", "origin", "clone")
    os.chdir("clone")
    _git("config", "core.autocrlf", "true")
    res = calkit.pin_eol()
    assert sorted(res.converted) == names
    with open(names[-1], "rb") as f:
        assert f.read() == b"a\nb\n"
    # The rewritten files match what's committed, so only the rules are new
    assert _git("status", "--porcelain") == "?? .gitattributes\n"
    # A file under paths given to different calls is listed once
    monkeypatch.setattr(calkit.core, "GIT_MAX_PATH_CHARS", 100)
    tracked = calkit.list_tracked_eol([names[0], "d", names[1]])
    assert sorted(f.path for f in tracked) == names
    assert calkit.list_tracked_eol([names[0]])[0].worktree == "lf"


def test_write_eol_rules_respects_existing(tmp_dir):
    with open(".gitattributes", "w", newline="\n") as f:
        f.write("* text=auto eol=lf\n")
    assert calkit.all_eol_pinned()
    assert not calkit.write_eol_rules()
    os.remove(".gitattributes")
    assert calkit.write_eol_rules()
    assert calkit.all_eol_pinned()
    assert not calkit.write_eol_rules()


def test_init_pins(tmp_dir):
    subprocess.check_call(["calkit", "init"])
    with open(".gitattributes") as f:
        assert "* text=auto eol=lf" in f.read()
    assert ".gitattributes" in _git("show", "--name-only", "--format=")
    assert _git("status", "--porcelain") == ""


def test_pin_submodules_eol(tmp_dir, monkeypatch):
    """A submodule's files are checked, and pinned in this clone, since
    the project's .gitattributes doesn't reach them."""
    os.makedirs("sub")
    os.chdir("sub")
    _git("init", "-q")
    with open("plot.py", "w", newline="\n") as f:
        f.write("x = 1\n")
    _git("add", "-A")
    _git("commit", "-qm", "Sub")
    os.chdir("..")
    os.makedirs("origin")
    os.chdir("origin")
    _git("init", "-q")
    _git(
        "-c",
        "protocol.file.allow=always",
        "submodule",
        "add",
        "-q",
        os.path.abspath("../sub"),
        "utils",
    )
    with open("dvc.yaml", "w", newline="\n") as f:
        f.write(
            "stages:\n"
            "  make:\n"
            "    cmd: echo\n"
            "    deps:\n"
            "      - utils/plot.py\n"
            "      - utils\n"
        )
    _git("add", "-A")
    _git("commit", "-qm", "Set up")
    os.chdir("..")
    # As on Windows
    with open("gitconfig", "w") as f:
        f.write("[core]\n\tautocrlf = true\n[protocol]\n\tallow = always\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.path.abspath("gitconfig"))
    _git("clone", "-q", "--recursive", "origin", "clone")
    os.chdir("clone")
    assert calkit.get_submodule_paths() == ["utils"]
    found = calkit.check_pipeline_eol()
    assert [f.path for f in found] == ["utils/plot.py"]
    assert found[0].rewritten
    res = calkit.pin_eol()
    assert res.submodules == ["utils"]
    assert "utils/plot.py" in res.converted
    with open("utils/plot.py", "rb") as f:
        assert f.read() == b"x = 1\n"
    assert _git("status", "--porcelain", cwd="utils") == ""
    # Still at risk in other clones, but not rewritten in this one
    found = calkit.check_pipeline_eol()
    assert [f.path for f in found] == ["utils/plot.py"]
    assert not found[0].rewritten
    # And a checkout in it now keeps what was committed
    os.remove("utils/plot.py")
    _git("checkout", "--", "plot.py", cwd="utils")
    with open("utils/plot.py", "rb") as f:
        assert f.read() == b"x = 1\n"


def test_write_text(tmp_dir):
    # Outside a repo, a new file gets the platform's line endings
    calkit.write_text("new.tex", "a\nb\n")
    with open("new.tex", "rb") as f:
        assert f.read() == f"a{os.linesep}b{os.linesep}".encode()
    _git("init")
    _git("config", "core.autocrlf", "true")
    with open(".gitattributes", "w", newline="\n") as f:
        f.write("*.tex text eol=lf\n")
    # A file keeps the line endings it has, whatever Git would check out
    for name, existing in [("lf.md", b"x\ny\n"), ("crlf.tex", b"x\r\ny\r\n")]:
        with open(name, "wb") as f:
            f.write(existing)
        calkit.write_text(name, "x\ny\nz\n")
        newline = b"\r\n" if b"\r" in existing else b"\n"
        with open(name, "rb") as f:
            assert f.read() == newline.join([b"x", b"y", b"z", b""])
    # Without a line break to go by, it gets Git's
    for name, newline in [("one.tex", b"\n"), ("one.md", b"\r\n")]:
        with open(name, "wb") as f:
            f.write(b"x")
        calkit.write_text(name, "x\ny")
        with open(name, "rb") as f:
            assert f.read() == b"x" + newline + b"y"
    # Non-ASCII text is written as UTF-8
    calkit.write_text("lf.md", "é\n")
    with open("lf.md", "rb") as f:
        assert f.read() == "é\n".encode("utf-8")


def test_normalize_git_url():
    # Every way of writing a GitHub repo, credentials and all, is its plain
    # HTTPS URL
    for url in [
        "git@github.com:o/r.git",
        "ssh://git@github.com/o/r.git",
        "git://github.com/o/r.git/",
        "https://x-access-token:abc@github.com/o/r.git",
        "http://www.github.com/o/r/",
        "https://github.com/o/r",
    ]:
        assert calkit.normalize_git_url(url) == "https://github.com/o/r", url
    # Another host's is left as it is
    url = "https://gitlab.com/o/r.git"
    assert calkit.normalize_git_url(url) == url
