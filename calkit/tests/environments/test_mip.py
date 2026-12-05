"""Tests for ``calkit.environments.mip``."""

import hashlib
import io
import json
import os
import re
import zipfile

import pytest

import calkit
import calkit.matlab
from calkit.environments import mip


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
    loaded = []
    monkeypatch.setattr(
        mip,
        "load_index",
        lambda channel: loaded.append(channel) or INDEXES[channel],
    )
    with open("mip.yaml", "w") as f:
        f.write(
            "dependencies:\n  - a\n  - c\n"
            "dev_dependencies:\n  - t\n  - e\n"
            "channels:\n  - mip-org/labs\n"
        )
    env = {
        "kind": "mip",
        "path": "mip.yaml",
        "release": "r2025B",
        "products": [
            "Optimization Toolbox",
            "MATLAB",
            "Curve_Fitting_Toolbox",
        ],
    }
    lock = mip.create_lock(env, "mip.yaml")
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
    # What's named is direct, and what only dev dependencies need is dev
    assert [p["fqn"] for p in lock["packages"] if p["direct"]] == [
        "mip-org/core/a",
        "mip-org/core/c",
        "mip-org/core/t",
        "mip-org/labs/e",
    ]
    assert [p["fqn"] for p in lock["packages"] if p["dev"]] == [
        "mip-org/core/t",
        "mip-org/labs/e",
    ]
    # Each channel's index is read once
    assert loaded == ["mip-org/core", "mip-org/labs"]
    # A version asked for, and one qualified with its channel
    with open("mip.yaml", "w") as f:
        f.write("dependencies:\n  - a@1.2.0\n  - mip-org/labs/e\n")
    lock = mip.create_lock({"path": "mip.yaml"}, "mip.yaml")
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
        mip,
        "load_repo_index",
        lambda repo: [make_package("r", "1.0", dependencies=["b"])],
    )
    monkeypatch.setattr(
        mip,
        "read_repo_spec",
        lambda repo, commit: {"paths": [{"path": "src"}], "dependencies": []},
    )
    with open("mip.yaml", "w") as f:
        f.write(
            "dependencies:\n  - someone/r\n"
            f"  - github.com/someone/q@{sha}\n  - mip-org/labs/e@{sha}\n"
            "paths:\n  - path: code\n    recursive: true\n"
            "    exclude: [old]\n  - lib\n"
        )
    lock = mip.create_lock({"path": "mip.yaml"}, "mip.yaml")
    pkgs = {p["fqn"]: p for p in lock["packages"]}
    assert list(pkgs) == [
        "mip-org/core/b",
        "gh/someone/r",
        "gh/someone/q",
        "mip-org/labs/e",
    ]
    assert pkgs["gh/someone/r"]["version"] == "1.0"
    assert pkgs["gh/someone/q"]["repository"] == "https://github.com/someone/q"
    assert pkgs["gh/someone/q"]["builds"] == {
        "any": {
            "mhl_url": None,
            "mhl_sha256": None,
            "source_hash": None,
            "commit_hash": sha,
            "paths": ["src"],
        }
    }
    assert pkgs["mip-org/labs/e"]["version"] == sha
    assert pkgs["mip-org/labs/e"]["builds"]["any"]["paths"] == ["."]
    assert lock["paths"] == [
        {"path": "code", "recursive": True, "exclude": ["old"]},
        {"path": "lib"},
    ]
    # What can't be locked is said, including one only in a channel that
    # isn't listed
    cases = [
        ("nope", "Package 'nope' isn't in mip channel(s) mip-org/core"),
        ("e", "Package 'e' isn't in mip channel(s) mip-org/core"),
        ("a@9.9", "Version '9.9' of mip-org/core/a isn't available"),
        ("a/b/c/d", "isn't a package from a mip channel"),
    ]
    for dep, message in cases:
        with open("mip.yaml", "w") as f:
            f.write(f"dependencies:\n  - {dep}\n")
        with pytest.raises(ValueError, match=re.escape(message)):
            mip.create_lock({"path": "mip.yaml"}, "mip.yaml")
    with open("mip.yaml", "w") as f:
        f.write("dependencies:\n  - b\n  - b@master\n")
    with pytest.raises(ValueError, match="conflicts with mip-org/core/b@main"):
        mip.create_lock({"path": "mip.yaml"}, "mip.yaml")
    with pytest.raises(ValueError, match="isn't a MATLAB release"):
        calkit.matlab.normalize_release("2025b")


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
    store = os.path.join(mip.get_store_dir(), "packages")
    # Installed from its build, once
    content_dir = mip.install_package(entry, "macos_arm64")
    assert content_dir == os.path.join(store, sha256, "p")
    assert os.listdir(content_dir) == ["p.m"]
    mip.install_package(entry, "macos_arm64")
    assert requested == ["https://example.com/p.mhl"]
    # A build rebuilt since is installed from its source at the commit, and
    # kept under the commit, since it isn't the build
    served["https://example.com/p.mhl"] = make_zip({"p/p.m": "new"})
    content_dir = mip.install_package(entry, "linux_x86_64", rebuild=True)
    assert content_dir == os.path.join(store, "commit-abc", "p")
    assert sorted(os.listdir(content_dir)) == ["p.m", "sub"]
    assert not os.path.exists(os.path.join(store, sha256))
    # Or said to need relocking, without a commit, or for a compiled build
    for builds in [
        {"any": entry["builds"]["any"] | {"commit_hash": None}},
        {"linux_x86_64": entry["builds"]["any"]},
    ]:
        with pytest.raises(ValueError, match="no longer published as locked"):
            mip.install_package(
                entry | {"builds": builds}, "linux_x86_64", rebuild=True
            )
    with pytest.raises(ValueError, match="has no build for windows_x86_64"):
        mip.install_package(
            entry | {"builds": {"linux_x86_64": {}}}, "windows_x86_64"
        )


def test_check(tmp_dir, monkeypatch):
    monkeypatch.setenv(calkit.core.USER_HOME_ENV_VAR, os.getcwd())
    monkeypatch.setattr(mip, "load_index", lambda channel: INDEXES[channel])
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
    installed = []

    def install_package(entry, arch, rebuild=False, verbose=False):
        installed.append(entry["fqn"])
        return os.path.join("store", entry["name"])

    monkeypatch.setattr(mip, "install_package", install_package)
    os.makedirs("m")
    with open("m/mip.yaml", "w") as f:
        f.write("dependencies:\n  - a\n")
    env = {
        "kind": "mip",
        "path": "m/mip.yaml",
        "release": "R2025b",
        "products": ["Optimization Toolbox"],
    }
    found = mip.check("ml", env)
    # What depends on a package comes before it on the path
    assert found == {
        "root": root,
        "paths": [os.path.join("store", "a"), os.path.join("store", "b")],
    }
    lock_fpath = os.path.join(".calkit", "env-locks", "ml.json")
    with open(lock_fpath) as f:
        lock = json.load(f)
    with open(os.path.join(".calkit", "env-spec-hashes.json")) as f:
        assert list(json.load(f)) == [".calkit/env-locks/ml.json"]
    # A spec only reformatted isn't relocked, but one changed is, as are
    # the release and products
    create_lock = mip.create_lock
    monkeypatch.setattr(
        mip, "create_lock", lambda *args: pytest.fail("relocked")
    )
    with open("m/mip.yaml", "w") as f:
        f.write("# Packages\ndependencies: [a]\n")
    mip.check("ml", env)
    assert mip.lock_is_current(lock, env, lock_fpath)
    for changed in [
        {"release": "R2024b"},
        {"products": ["Simulink"]},
        {"path": "m/other.yaml"},
    ]:
        if "path" in changed:
            with open("m/other.yaml", "w") as f:
                f.write("dependencies: [b]\n")
        assert not mip.lock_is_current(lock, env | changed, lock_fpath)
    # A product that isn't installed is said, with how to install it
    monkeypatch.setattr(mip, "create_lock", create_lock)
    with pytest.raises(ValueError, match="doesn't have Simulink") as e:
        mip.check("ml", env | {"products": ["Simulink"]})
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
        mip.check("ml", env | {"products": ["Simulink"]}, interactive=True)
    assert calls == []
    monkeypatch.setattr("builtins.input", lambda prompt: "")
    mip.check("ml", env | {"products": ["Simulink"]}, interactive=True)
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
    # subdirectories, except those MATLAB leaves off and those excluded
    for d in ["sub", "old", "private", "+pkg", "@cls", ".git", "sub/deeper"]:
        os.makedirs(os.path.join("m", "code", d))
    with open("m/mip.yaml", "w") as f:
        f.write(
            "dependencies: [a]\npaths:\n  - path: code\n    recursive: true\n"
            "    exclude: [old]\n  - path: lib\n"
        )
    found = mip.check("ml", env)
    m_dir = os.path.abspath("m")
    assert found["paths"] == [
        os.path.join(m_dir, "code"),
        os.path.join(m_dir, "code", "sub"),
        os.path.join(m_dir, "code", "sub", "deeper"),
        os.path.join(m_dir, "lib"),
        os.path.join("store", "a"),
        os.path.join("store", "b"),
    ]
