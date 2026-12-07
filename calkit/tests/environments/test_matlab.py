"""Tests for ``calkit.environments.matlab``."""

import hashlib
import io
import json
import os
import re
import zipfile

import pytest

import calkit
import calkit.matlab
from calkit.environments import matlab as env_matlab


def make_zip(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, content in files.items():
            z.writestr(name, content)
    return buf.getvalue()


def make_package(name: str, version: str, **kwargs) -> dict:
    return {
        "name": name,
        "version": version,
        "architecture": "any",
        "dependencies": [],
        "paths": ["."],
        "repository": f"https://github.com/someone/{name}",
        "mhl_url": f"https://example.com/{name}-{version}-any.mhl",
        "mhl_sha256": f"sha-{name}-{version}",
        "commit_hash": f"commit-{name}",
    } | kwargs


INDEXES = {
    "mip-org/core": [
        make_package("a", "1.2.0", dependencies=["b"]),
        make_package("a", "1.10.0", dependencies=["b"]),
        make_package("b", "master"),
        make_package("b", "main"),
        make_package(
            "c",
            "2.0",
            architecture="linux_x86_64",
            dependencies=["mip-org/labs/d"],
        ),
        make_package(
            "c",
            "2.0",
            architecture="macos_arm64",
            dependencies=["mip-org/labs/d"],
        ),
        make_package("t", "1.0", dependencies=["b"]),
    ],
    "mip-org/labs": [make_package("d", "0.1"), make_package("e", "3.0")],
}


def test_create_lock(tmp_dir, monkeypatch):
    monkeypatch.setattr(
        calkit.matlab,
        "get_product_names",
        lambda release: {
            "Curve_Fitting_Toolbox",
            "Optimization_Toolbox",
            "Simulink",
        },
    )
    loaded = []
    monkeypatch.setattr(
        env_matlab,
        "load_index",
        lambda channel: loaded.append(channel) or INDEXES[channel],
    )
    env = {
        "kind": "matlab",
        "release": "r2025B",
        "products": [
            "Optimization Toolbox",
            "MATLAB",
            "Curve_Fitting_Toolbox",
        ],
        "packages": ["a", "c", "t", "e"],
        "channels": ["mip-org/labs"],
    }
    lock = env_matlab.create_lock(env)
    assert lock["spec_hash"] == env_matlab.calc_spec_hash(env)
    assert env_matlab.lock_is_current(lock, env)
    # The release and products as MathWorks writes them, sorted
    assert lock["release"] == "R2025b"
    assert lock["products"] == [
        "Curve_Fitting_Toolbox",
        "Optimization_Toolbox",
    ]
    # Each package after what it depends on, with the highest numbered
    # version, else main, and every architecture's build
    pkgs = {p["fqn"]: p for p in lock["packages"]}
    assert list(pkgs) == [
        "mip-org/core/b",
        "mip-org/core/a",
        "mip-org/labs/d",
        "mip-org/core/c",
        "mip-org/core/t",
        "mip-org/labs/e",
    ]
    assert pkgs["mip-org/core/a"]["version"] == "1.10.0"
    assert pkgs["mip-org/core/a"]["dependencies"] == ["mip-org/core/b"]
    assert pkgs["mip-org/core/b"]["version"] == "main"
    assert set(pkgs["mip-org/core/c"]["builds"]) == {
        "linux_x86_64",
        "macos_arm64",
    }
    assert pkgs["mip-org/core/a"]["builds"]["any"] == {
        "mhl_url": "https://example.com/a-1.10.0-any.mhl",
        "mhl_sha256": "sha-a-1.10.0",
        "source_hash": None,
        "commit_hash": "commit-a",
        "paths": ["."],
    }
    # What's named is direct
    assert [p["fqn"] for p in lock["packages"] if p["direct"]] == [
        "mip-org/core/a",
        "mip-org/core/c",
        "mip-org/core/t",
        "mip-org/labs/e",
    ]
    # Each channel's index is read once
    assert loaded == ["mip-org/core", "mip-org/labs"]
    # Anything it's resolved from changing makes it out of date, but not
    # how it's written
    for changed in [
        {"release": "R2024b"},
        {"products": ["Simulink"]},
        {"packages": ["a"]},
        {"channels": []},
        {"matlab_path": ["src"]},
    ]:
        assert not env_matlab.lock_is_current(lock, env | changed)
    assert env_matlab.lock_is_current(
        lock,
        env
        | {"release": "R2025b", "products": list(reversed(env["products"]))},
    )
    # A version asked for, and one qualified with its channel
    lock = env_matlab.create_lock({"packages": ["a@1.2.0", "mip-org/labs/e"]})
    assert lock["release"] is None and lock["products"] == []
    assert [(p["fqn"], p["version"]) for p in lock["packages"]] == [
        ("mip-org/core/b", "main"),
        ("mip-org/core/a", "1.2.0"),
        ("mip-org/labs/e", "3.0"),
    ]
    # A repository's own package, one pinned to a commit of its repository,
    # whose mip.yaml at that commit says its paths and dependencies, and a
    # channel's package pinned to a commit, with its latest build's paths
    sha = "0123456789abcdef0123456789abcdef01234567"
    monkeypatch.setattr(
        env_matlab,
        "load_repo_index",
        lambda repo: [make_package("r", "1.0", dependencies=["b"])],
    )
    monkeypatch.setattr(
        env_matlab,
        "read_repo_spec",
        lambda repo, commit: {
            "paths": [{"path": "src", "recursive": True}],
            "dependencies": [],
        },
    )
    lock = env_matlab.create_lock(
        {
            "packages": [
                "someone/r-toolbox",
                f"github.com/someone/q@{sha}",
                f"mip-org/labs/e@{sha}",
            ],
            "matlab_path": [
                {"path": "code", "exclude": ["old"]},
                {"path": "lib", "recursive": False},
                "other",
            ],
        }
    )
    pkgs = {p["fqn"]: p for p in lock["packages"]}
    assert list(pkgs) == [
        "mip-org/core/b",
        "gh/someone/r-toolbox",
        "gh/someone/q",
        "mip-org/labs/e",
    ]
    assert pkgs["gh/someone/r-toolbox"]["version"] == "1.0"
    # Named as its index names it, which is the folder its builds extract to
    assert pkgs["gh/someone/r-toolbox"]["name"] == "r"
    assert pkgs["gh/someone/q"]["repository"] == "https://github.com/someone/q"
    assert pkgs["gh/someone/q"]["builds"] == {
        "any": {
            "mhl_url": None,
            "mhl_sha256": None,
            "source_hash": None,
            "commit_hash": sha,
            # With what's recursive, since it's built here
            "paths": [{"path": "src", "recursive": True}],
        }
    }
    assert pkgs["mip-org/labs/e"]["version"] == sha
    assert pkgs["mip-org/labs/e"]["builds"]["any"]["paths"] == ["."]
    # A project's folders are with their subfolders unless they say not
    assert lock["matlab_path"] == [
        {"path": "code", "recursive": True, "exclude": ["old"]},
        {"path": "lib"},
        {"path": "other", "recursive": True},
    ]
    assert env_matlab.create_lock({"matlab_path": "src"})["matlab_path"] == [
        {"path": "src", "recursive": True}
    ]
    # What can't be locked is said, including one only in a channel that
    # isn't listed
    cases = [
        (["nope"], "Package 'nope' isn't in mip channel(s) mip-org/core"),
        (["e"], "Package 'e' isn't in mip channel(s) mip-org/core"),
        (["a@9.9"], "Version '9.9' of mip-org/core/a isn't available"),
        (["a/b/c/d"], "isn't a package from a mip channel"),
        # Sources mip reserves, which aren't taken for GitHub owners
        (["fex/foo"], "mip reserves 'fex/'"),
        (["local/x/y"], "mip reserves 'local/'"),
        (["gh/foo"], "mip reserves 'gh/'"),
        (["b", "b@master"], "conflicts with mip-org/core/b@main"),
        ("b", "'packages' isn't a list of names"),
    ]
    for packages, message in cases:
        with pytest.raises(ValueError, match=re.escape(message)):
            env_matlab.create_lock({"packages": packages})
    with pytest.raises(ValueError, match="isn't a MATLAB release"):
        calkit.matlab.normalize_release("2025b")
    # A product the release doesn't have
    with pytest.raises(ValueError, match="'Simulnk' isn't a MATLAB R2025b"):
        env_matlab.create_lock(env | {"products": ["Simulnk"]})
    # Releases allowed are locked to one: the one locked before while it's
    # allowed, else the newest here, else the newest
    monkeypatch.setattr(
        calkit.matlab, "find_installs", lambda: {"R2024b": "a", "R2023b": "b"}
    )
    monkeypatch.setattr(
        calkit.matlab, "get_known_releases", lambda: ["R2026a", "R2025b"]
    )
    ranged = env | {"release": ">=R2024a"}
    for previous, locked in [
        (None, "R2024b"),
        ({"release": "R2025b"}, "R2025b"),
        ({"release": "R2023b"}, "R2024b"),
    ]:
        lock = env_matlab.create_lock(ranged, previous=previous)
        assert lock["release"] == locked
    assert env_matlab.lock_is_current(lock, ranged)
    assert not env_matlab.lock_is_current(lock, env | {"release": "R2024b"})
    lock = env_matlab.create_lock(env | {"release": [">=R2025a", "R2019a"]})
    assert lock["release"] == "R2026a"
    with pytest.raises(ValueError, match="No MATLAB release is >R2030a"):
        env_matlab.create_lock(env | {"release": ">R2030a"})


def test_install_package(tmp_dir, monkeypatch):
    monkeypatch.setenv(calkit.core.USER_HOME_ENV_VAR, os.getcwd())
    mhl = make_zip({"mip.json": "{}", "p/p.m": "function p\nend\n"})
    src = make_zip({"p-abc/p.m": "% from source\n", "p-abc/sub/q.m": ""})
    served: dict[str, bytes] = {
        "https://example.com/p.mhl": mhl,
        "https://codeload.github.com/someone/p/zip/abc": src,
    }
    requested = []

    class Response:
        def __init__(self, url):
            self.content = served.get(url, b"")
            self.status_code = 200 if url in served else 404

        def raise_for_status(self):
            if self.status_code != 200:
                raise RuntimeError(self.status_code)

    def get(url, timeout):
        requested.append(url)
        return Response(url)

    import requests

    monkeypatch.setattr(requests, "get", get)
    sha256 = hashlib.sha256(mhl).hexdigest()
    entry = {
        "fqn": "mip-org/core/p",
        "name": "p",
        "version": "main",
        "repository": "https://github.com/someone/p",
        "builds": {
            "any": {
                "mhl_url": "https://example.com/p.mhl",
                "mhl_sha256": sha256,
                "commit_hash": "abc",
                "paths": ["."],
            }
        },
    }
    store = os.path.join(env_matlab.get_store_dir(), "packages")
    # Installed from its build, once
    content_dir = env_matlab.install_package(entry, "macos_arm64")
    assert content_dir == os.path.join(store, sha256, "p")
    assert os.listdir(content_dir) == ["p.m"]
    env_matlab.install_package(entry, "macos_arm64")
    assert requested == ["https://example.com/p.mhl"]
    # A build rebuilt since is installed from its source at the commit, and
    # kept under the commit, since it isn't the build
    served["https://example.com/p.mhl"] = make_zip({"p/p.m": "new"})
    content_dir = env_matlab.install_package(
        entry, "linux_x86_64", rebuild=True
    )
    assert content_dir == os.path.join(store, "commit-abc", "p")
    assert sorted(os.listdir(content_dir)) == ["p.m", "sub"]
    assert not os.path.exists(os.path.join(store, sha256))
    # A compiled build at that commit isn't taken for its source, which has
    # no compiled parts
    with pytest.raises(ValueError, match="no longer published as locked"):
        env_matlab.install_package(
            entry | {"builds": {"linux_x86_64": entry["builds"]["any"]}},
            "linux_x86_64",
        )
    # Or said to need relocking, without a commit, or for a compiled build
    for builds in [
        {"any": entry["builds"]["any"] | {"commit_hash": None}},
        {"linux_x86_64": entry["builds"]["any"]},
    ]:
        with pytest.raises(ValueError, match="no longer published as locked"):
            env_matlab.install_package(
                entry | {"builds": builds}, "linux_x86_64", rebuild=True
            )
    with pytest.raises(ValueError, match="has no build for windows_x86_64"):
        env_matlab.install_package(
            entry | {"builds": {"linux_x86_64": {}}}, "windows_x86_64"
        )


def test_check(tmp_dir, monkeypatch):
    monkeypatch.setenv(calkit.core.USER_HOME_ENV_VAR, os.getcwd())
    monkeypatch.setattr(
        env_matlab, "load_index", lambda channel: INDEXES[channel]
    )
    root = os.path.join(os.getcwd(), "MATLAB_R2025b")
    os.makedirs(os.path.join(root, "appdata", "products"))
    open(
        os.path.join(
            root, "appdata", "products", "Optimization Toolbox 25.2 common.xml"
        ),
        "w",
    ).close()
    monkeypatch.setattr(
        calkit.matlab, "find_installs", lambda: {"R2025b": root}
    )
    monkeypatch.setattr(
        calkit.matlab,
        "get_product_names",
        lambda release: {"Optimization_Toolbox", "Simulink"},
    )
    installed = []

    def install_package(entry, arch, rebuild=False, verbose=False):
        installed.append(entry["fqn"])
        return os.path.join("store", entry["name"])

    monkeypatch.setattr(env_matlab, "install_package", install_package)
    env = {
        "kind": "matlab",
        "release": "R2025b",
        "products": ["Optimization Toolbox"],
        "packages": ["a"],
    }
    found = env_matlab.check("ml", env)
    # What depends on a package comes before it on the path
    assert found == {
        "root": root,
        "matlab_path": [],
        "package_path": [
            os.path.join("store", "a"),
            os.path.join("store", "b"),
        ],
    }
    lock_fpath = os.path.join(".calkit", "env-locks", "ml.json")
    with open(lock_fpath) as f:
        assert env_matlab.lock_is_current(json.load(f), env)
    # Not relocked while it's current
    create_lock = env_matlab.create_lock
    monkeypatch.setattr(
        env_matlab, "create_lock", lambda *args: pytest.fail("relocked")
    )
    env_matlab.check("ml", env)
    monkeypatch.setattr(env_matlab, "create_lock", create_lock)
    # Relocking with releases allowed keeps the one locked while allowed
    newer = os.path.join(os.getcwd(), "MATLAB_R2026a")
    monkeypatch.setattr(
        calkit.matlab,
        "find_installs",
        lambda: {"R2026a": newer, "R2025b": root},
    )
    assert env_matlab.check("ml", env | {"release": ">=R2024b"})["root"] == (
        root
    )
    with open(lock_fpath) as f:
        assert json.load(f)["release"] == "R2025b"
    # A product that isn't installed is said, with how to install it
    with pytest.raises(ValueError, match="doesn't have Simulink") as e:
        env_matlab.check("ml", env | {"products": ["Simulink"]})
    assert f'--destination="{root}" --products Simulink' in str(e.value)
    # Offered when interactive, installed into the release with mpm, and
    # then found
    calls = []

    def call(cmd):
        calls.append(cmd)
        open(
            os.path.join(root, "appdata", "products", "Simulink 25.2 x.xml"),
            "w",
        ).close()
        return 0

    monkeypatch.setattr(calkit.matlab, "get_mpm_path", lambda: "mpm")
    monkeypatch.setattr(calkit.matlab.subprocess, "call", call)
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    with pytest.raises(ValueError, match="doesn't have Simulink"):
        env_matlab.check(
            "ml", env | {"products": ["Simulink"]}, interactive=True
        )
    assert calls == []
    monkeypatch.setattr("builtins.input", lambda prompt: "")
    env_matlab.check("ml", env | {"products": ["Simulink"]}, interactive=True)
    assert calls == [
        [
            "mpm",
            "install",
            "--release=R2025b",
            f"--destination={root}",
            "--products",
            "Simulink",
        ]
    ]
    # The project's own directories come first, a recursive one with its
    # subdirectories, except those MATLAB leaves off and those excluded, by
    # name at any depth, or by path
    for d in [
        "sub",
        "old",
        "private",
        "+pkg",
        "@cls",
        ".git",
        "sub/deeper",
        "sub/old",
        "sub/tests",
        "tests",
    ]:
        os.makedirs(os.path.join("code", d))
    os.makedirs(os.path.join("lib", "sub"))
    env["matlab_path"] = [
        {"path": "code", "exclude": ["old", "sub/tests"]},
        {"path": "lib", "recursive": False},
    ]
    found = env_matlab.check("ml", env)
    here = os.getcwd()
    assert found["matlab_path"] == [
        os.path.join(here, "code"),
        os.path.join(here, "code", "sub"),
        os.path.join(here, "code", "sub", "deeper"),
        os.path.join(here, "code", "tests"),
        os.path.join(here, "lib"),
    ]
    # Then its packages, on the path MATLAB runs with
    monkeypatch.delenv("MATLABPATH", raising=False)
    assert env_matlab.get_run_env_vars(found)["MATLABPATH"].split(
        os.pathsep
    ) == found["matlab_path"] + [
        os.path.join("store", "a"),
        os.path.join("store", "b"),
    ]
    # A stage's folders come before the environment's, or instead of them
    for mode, stage_dirs, expected in [
        ("merge", ["t", "a"], ["t", "a", "b"]),
        ("merge", [], ["a", "b"]),
        ("replace", ["t"], ["t"]),
        ("replace", [], ["a", "b"]),
        ("ignore", [], []),
        ("ignore", ["t"], ["t"]),
    ]:
        assert (
            env_matlab.combine_path_dirs(["a", "b"], stage_dirs, mode)
            == expected
        )
    # One in Docker, as written before it had its own kind, is pointed there
    with pytest.raises(ValueError, match="now kind 'matlab-docker'"):
        env_matlab.check("ml", {"kind": "matlab", "version": "R2024b"})
