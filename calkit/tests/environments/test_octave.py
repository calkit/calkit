"""Tests for ``calkit.environments.octave``."""

import json
import os
import re
import shutil
import stat
import sys

import pytest

import calkit
from calkit.environments import octave


def make_version(version: str, depends: list[str], **kwargs) -> dict:
    return {
        "id": version,
        "url": f"https://example.com/{version}.tar.gz",
        "sha256": f"sha-{version}",
        "depends": depends,
    } | kwargs


INDEX = {
    "signal": [
        make_version(
            "1.4.9", ["octave (>= 3.8.0)", "control (>= 2.4.0)", "pkg"]
        ),
        make_version(
            "1.4.8", ["octave (>= 3.8.0)", "control (>= 2.4.0)", "pkg"]
        ),
    ],
    "control": [
        make_version("4.3.0", ["octave (>= 6.4.0)", "pkg"]),
        make_version("3.0.0", ["octave (>= 4.0.0)", "pkg"]),
    ],
    "statistics": [
        make_version("2.1.4", ["octave (>= 11.1.0)", "datatypes (>= 1.5.0)"]),
        make_version("1.8.2", ["octave (>= 9.1.0)", "datatypes"]),
    ],
    "datatypes": [
        make_version("1.6.3", ["octave (>= 11.1.0)"]),
        make_version("1.2.1", ["octave (>= 9.1.0)"]),
    ],
    "old": [make_version("1.0.0", ["octave (< 5.0.0)", "control (< 3.0.0)"])],
}


def make_install(version: str, root: str) -> str:
    """Make a conda environment with a fake Octave that records what it's
    asked to run, returning its executable.
    """
    prefix = os.path.join(root, ".pixi", "envs", "default")
    os.makedirs(os.path.join(prefix, "bin"))
    os.makedirs(os.path.join(prefix, "conda-meta"))
    open(
        os.path.join(prefix, "conda-meta", f"octave-{version}-h0_1.json"), "w"
    ).close()
    exe_fpath = os.path.join(prefix, "bin", "octave-cli")
    with open(exe_fpath, "w") as f:
        f.write(
            "#!/bin/sh\n"
            'printf "%s\\n" "$OCTAVE_HOME $OCTAVE_PATH" "$@" '
            f'>> "{os.path.abspath("calls.txt")}"\n'
            'if [ -n "$OCTAVE_SITE_INITFILE" ]; then '
            f'cat "$OCTAVE_SITE_INITFILE" >> "{os.path.abspath("calls.txt")}"; '
            "fi\n"
        )
    os.chmod(exe_fpath, os.stat(exe_fpath).st_mode | stat.S_IEXEC)
    return exe_fpath


def test_create_lock(tmp_dir, monkeypatch):
    loaded = []
    monkeypatch.setattr(
        octave,
        "load_package_versions",
        lambda name: loaded.append(name) or INDEX[name],
    )
    env = {
        "octave": "10.3.0",
        "packages": ["signal", "statistics"],
        "add_path": ["src"],
    }
    # Each package after what it depends on, at the highest version that
    # works with the Octave declared
    lock = octave.create_lock(env)
    assert octave.lock_is_current(lock, env)
    assert not octave.lock_is_current(lock, env | {"octave": "11"})
    assert not octave.lock_is_current(lock, env | {"add_path": []})
    assert lock["octave"] == "10.3.0"
    assert lock["add_path"] == [{"path": "src", "recursive": True}]
    assert [(p["name"], p["version"]) for p in lock["packages"]] == [
        ("control", "4.3.0"),
        ("signal", "1.4.9"),
        ("datatypes", "1.2.1"),
        ("statistics", "1.8.2"),
    ]
    assert lock["packages"][1] == {
        "name": "signal",
        "version": "1.4.9",
        "url": "https://example.com/1.4.9.tar.gz",
        "sha256": "sha-1.4.9",
        "direct": True,
        "dependencies": ["control"],
    }
    assert [p["name"] for p in lock["packages"] if p["direct"]] == [
        "signal",
        "statistics",
    ]
    assert sorted(loaded) == sorted(set(loaded))
    # With none declared, any; with only part of one, those like it
    lock = octave.create_lock(env | {"octave": None})
    assert lock["octave"] is None
    assert ("statistics", "2.1.4") in [
        (p["name"], p["version"]) for p in lock["packages"]
    ]
    lock = octave.create_lock(env | {"octave": "11"})
    assert lock["octave"] == "11"
    # A bound is met if a version the declared one allows meets it
    lock = octave.create_lock(env | {"octave": "9"})
    assert ("statistics", "1.8.2") in [
        (p["name"], p["version"]) for p in lock["packages"]
    ]
    assert octave.can_satisfy("9", ">=", "9.1.0")
    assert octave.can_satisfy("9", "==", "9.3.0")
    assert octave.can_satisfy("9", "!=", "9.3.0")
    assert not octave.can_satisfy("9", ">=", "10.0.0")
    assert not octave.can_satisfy("9", "<", "9.0.0")
    assert not octave.can_satisfy("9", "==", "10.0.0")
    assert not octave.can_satisfy("9.2.0", ">=", "9.2.1")
    # A version asked for
    lock = octave.create_lock(
        {"octave": "10.3.0", "packages": ["signal@1.4.8", "control@4.3.0"]}
    )
    assert [(p["name"], p["version"]) for p in lock["packages"]] == [
        ("control", "4.3.0"),
        ("signal", "1.4.8"),
    ]
    # What can't be resolved is said
    cases = [
        (["signal@9.9.9"], "No version of Octave package 'signal' (== 9.9.9"),
        (["old"], "No version of Octave package 'old'"),
        (["signal", "control@3.0.0"], "but control 4.3.0 is also needed"),
        ("signal", "'packages' isn't a list of names"),
    ]
    for packages, message in cases:
        with pytest.raises(ValueError, match=re.escape(message)):
            octave.create_lock({"octave": "10.3.0", "packages": packages})
    assert octave.parse_requirement("control (>= 2.4.0)") == (
        "control",
        ">=",
        "2.4.0",
    )
    assert octave.parse_requirement("pkg") == ("pkg", None, None)
    assert octave.version_matches("10.3.0", "10.3")
    assert not octave.version_matches("10.3.0", "10.2")


@pytest.mark.skipif(sys.platform == "win32", reason="Uses a shell script")
def test_check(tmp_dir, monkeypatch):
    monkeypatch.setenv(calkit.core.USER_HOME_ENV_VAR, os.getcwd())
    monkeypatch.setattr(
        octave, "load_package_versions", lambda name: INDEX[name]
    )
    monkeypatch.setattr(octave.shutil, "which", lambda name: None)
    real_glob = octave.glob.glob
    monkeypatch.setattr(
        octave.glob,
        "glob",
        lambda p: real_glob(p) if p.startswith(os.getcwd()) else [],
    )
    monkeypatch.setattr(
        octave,
        "download_package",
        lambda entry, verbose=False: os.path.abspath(f"{entry['name']}.tgz"),
    )
    # Installed by Calkit, with what activating it sets saved
    exe_10 = make_install("10.3.0", octave.get_version_dir("10.3.0"))
    exe_9 = make_install("9.4.0", octave.get_version_dir("9.4.0"))
    with open(
        os.path.join(octave.get_version_dir("10.3.0"), "activation.json"), "w"
    ) as f:
        json.dump({"OCTAVE_HOME": "/activated"}, f)
    assert octave.find_installs() == {"10.3.0": exe_10, "9.4.0": exe_9}
    # Newest first, with the one on the PATH, if any, before the rest
    make_install("11.1.0", octave.get_version_dir("11.1.0"))
    assert list(octave.find_installs()) == ["11.1.0", "10.3.0", "9.4.0"]
    monkeypatch.setattr(
        octave.shutil,
        "which",
        lambda name: exe_9 if name == "octave-cli" else None,
    )
    assert list(octave.find_installs()) == ["9.4.0", "11.1.0", "10.3.0"]
    monkeypatch.setattr(octave.shutil, "which", lambda name: None)
    shutil.rmtree(octave.get_version_dir("11.1.0"))
    assert octave.find_exe({}) == exe_10
    assert octave.find_exe({"octave": "9"}) == exe_9
    with pytest.raises(ValueError, match="Octave 8.4 isn't installed"):
        octave.find_exe({"octave": "8.4"})
    os.makedirs("src/sub")
    env = {
        "kind": "octave",
        "octave": "10.3.0",
        "packages": ["signal"],
        "add_path": "src",
    }
    found = octave.check("oct", env)
    # The packages are installed together, after what they depend on, for
    # the Octave that runs them
    with open("calls.txt") as f:
        calls = f.read()
    assert calls.startswith("/activated \n--norc\n")
    assert re.search(
        r"pkg\('install', '-nodeps', '-local', '.*control.tgz', "
        r"'.*signal.tgz'\)",
        calls,
    )
    env_dir = found["prelude"].split("'")[3].rsplit(os.sep, 1)[0]
    assert os.path.isfile(os.path.join(env_dir, octave.COMPLETE_MARKER))
    assert found["exe"] == exe_10
    assert found["prelude"].endswith("pkg('load', 'signal'); ")
    src_dir = os.path.abspath("src")
    assert found["matlab_path"] == [src_dir, os.path.join(src_dir, "sub")]
    with open(os.path.join(".calkit", "env-locks", "oct.json")) as f:
        assert json.load(f)["octave"] == "10.3.0"
    # Not installed again, and run with the project's paths and the
    # packages loaded
    os.remove("calls.txt")
    assert octave.check("oct", env) == found
    assert not os.path.isfile("calls.txt")
    assert octave.run(found, "disp(1)") == 0
    with open("calls.txt") as f:
        lines = f.read().splitlines()
    assert lines[0] == f"/activated {src_dir}{os.pathsep}{src_dir}/sub"
    assert lines[-1] == found["prelude"] + "disp(1)"
    # Its own command line, as for 'calkit xenv', with the packages loaded by
    # a site startup file, which runs the site's own too
    os.remove("calls.txt")
    assert octave.run_cli(found, ["--eval", "disp(2)"]) == 0
    with open("calls.txt") as f:
        lines = f.read().splitlines()
    assert lines[:3] == [
        f"/activated {src_dir}{os.pathsep}{src_dir}/sub",
        "--eval",
        "disp(2)",
    ]
    assert lines[3].startswith("if exist(fullfile(OCTAVE_HOME(), 'share'")
    assert lines[4] == found["prelude"]
    # A version that isn't here is offered where interactive
    asked = []
    monkeypatch.setattr(
        octave, "install_version", lambda v: asked.append(v) or False
    )
    with pytest.raises(ValueError, match="Octave 8 isn't installed"):
        octave.check("oct", env | {"octave": "8"}, interactive=True)
    assert asked == ["8"]
