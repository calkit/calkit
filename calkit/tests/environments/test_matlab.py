"""Tests for ``calkit.environments.matlab``."""

import hashlib
import io
import json
import os
import re
import zipfile

import pytest

import calkit
from calkit.environments import matlab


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
        matlab,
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
        "kind": "matlab",
        "path": "mip.yaml",
        "matlab": "r2025B",
        "products": [
            "Optimization Toolbox",
            "MATLAB",
            "Curve_Fitting_Toolbox",
        ],
    }
    lock = matlab.create_lock(env, "mip.yaml")
    # The release and products as MathWorks writes them, sorted
    assert lock["matlab"] == "R2025b"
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
    lock = matlab.create_lock({"path": "mip.yaml"}, "mip.yaml")
    assert lock["matlab"] is None and lock["products"] == []
    assert [(p["fqn"], p["version"]) for p in lock["packages"]] == [
        ("mip-org/core/b", "main"),
        ("mip-org/core/a", "1.2.0"),
        ("mip-org/labs/e", "3.0"),
    ]
    # What can't be locked is said
    # What can't be locked is said, including one only in a channel that
    # isn't listed
    cases = [
        ("nope", "Package 'nope' isn't in mip channel(s) mip-org/core"),
        ("e", "Package 'e' isn't in mip channel(s) mip-org/core"),
        ("a@9.9", "Version '9.9' of mip-org/core/a isn't available"),
        ("someone/repo", "only packages from mip channels"),
    ]
    for dep, message in cases:
        with open("mip.yaml", "w") as f:
            f.write(f"dependencies:\n  - {dep}\n")
        with pytest.raises(ValueError, match=re.escape(message)):
            matlab.create_lock({"path": "mip.yaml"}, "mip.yaml")
    with open("mip.yaml", "w") as f:
        f.write("dependencies:\n  - b\n  - b@master\n")
    with pytest.raises(ValueError, match="conflicts with mip-org/core/b@main"):
        matlab.create_lock({"path": "mip.yaml"}, "mip.yaml")
    with pytest.raises(ValueError, match="isn't a MATLAB release"):
        matlab.normalize_release("2025b")


def test_find_installs(tmp_dir, monkeypatch):
    monkeypatch.setenv(calkit.core.USER_HOME_ENV_VAR, os.getcwd())
    real_glob = matlab.glob.glob
    releases_dir = os.path.join(matlab.get_store_dir(), "releases")
    for release in ["R2024b", "R2025b"]:
        root = os.path.join(releases_dir, release)
        os.makedirs(os.path.join(root, "appdata", "products"))
        with open(os.path.join(root, "VersionInfo.xml"), "w") as f:
            f.write(f"<x>\n  <release>{release}</release>\n</x>\n")
    for fname in [
        "MATLAB 25.2 common.xml",
        "Optimization Toolbox 25.2 common.xml",
        "Optimization Toolbox 25.2 maca64.xml",
        "Statistics and Machine Learning Toolbox 25.2 common.xml",
        "notes.txt",
    ]:
        open(
            os.path.join(releases_dir, "R2025b", "appdata", "products", fname),
            "w",
        ).close()
    monkeypatch.setattr(
        matlab.glob,
        "glob",
        lambda p: real_glob(p) if p.startswith(releases_dir) else [],
    )
    monkeypatch.setattr(matlab.shutil, "which", lambda name: None)
    installs = matlab.find_installs()
    # The newest first, when none is on the PATH
    assert matlab.find_exe() == os.path.join(
        releases_dir, "R2025b", "bin", "matlab"
    )
    assert installs == {
        "R2025b": os.path.join(releases_dir, "R2025b"),
        "R2024b": os.path.join(releases_dir, "R2024b"),
    }
    assert matlab.find_root({}) == installs["R2025b"]
    assert matlab.find_root({"matlab": "R2024b"}) == installs["R2024b"]
    assert matlab.get_installed_products(installs["R2025b"]) == {
        "MATLAB",
        "Optimization_Toolbox",
        "Statistics_and_Machine_Learning_Toolbox",
    }
    with pytest.raises(ValueError, match="MATLAB R2023a isn't installed") as e:
        matlab.find_root({"matlab": "R2023a", "products": ["Simulink"]})
    assert "mpm install --release=R2023a --products MATLAB Simulink" in str(
        e.value
    )
    # One on the PATH comes first
    bin_dir = os.path.join(installs["R2024b"], "bin")
    os.makedirs(bin_dir)
    monkeypatch.setattr(
        matlab.shutil,
        "which",
        lambda name: os.path.join(bin_dir, name) if name == "matlab" else None,
    )
    assert matlab.find_root({}) == installs["R2024b"]
    assert matlab.find_exe() == os.path.join(bin_dir, "matlab")
    assert matlab.get_version(installs["R2024b"]) is None
    # Run with batch licensing's launcher only where it's beside MATLAB
    cmd = matlab.get_run_cmd(installs["R2024b"], "disp(1)", wdir="sub")
    assert cmd == [
        os.path.join(bin_dir, "matlab"),
        "-sd",
        os.path.abspath("sub"),
        "-noFigureWindows",
        "-batch",
        "disp(1)",
    ]
    monkeypatch.setattr(
        matlab.shutil, "which", lambda name: os.path.join(bin_dir, name)
    )
    assert matlab.get_run_cmd(installs["R2024b"], "disp(1)") == [
        os.path.join(bin_dir, "matlab-batch"),
        "disp(1)",
    ]
    assert matlab.get_run_cmd(installs["R2025b"], "disp(1)")[0] == (
        os.path.join(installs["R2025b"], "bin", "matlab")
    )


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
    store = os.path.join(matlab.get_store_dir(), "packages")
    # Installed from its build, once
    content_dir = matlab.install_package(entry, "macos_arm64")
    assert content_dir == os.path.join(store, sha256, "p")
    assert os.listdir(content_dir) == ["p.m"]
    matlab.install_package(entry, "macos_arm64")
    assert requested == ["https://example.com/p.mhl"]
    # A build rebuilt since is installed from its source at the commit, and
    # kept under the commit, since it isn't the build
    served["https://example.com/p.mhl"] = make_zip({"p/p.m": "new"})
    content_dir = matlab.install_package(entry, "linux_x86_64", rebuild=True)
    assert content_dir == os.path.join(store, "commit-abc", "p")
    assert sorted(os.listdir(content_dir)) == ["p.m", "sub"]
    assert not os.path.exists(os.path.join(store, sha256))
    # Or said to need relocking, without a commit, or for a compiled build
    for builds in [
        {"any": entry["builds"]["any"] | {"commit_hash": None}},
        {"linux_x86_64": entry["builds"]["any"]},
    ]:
        with pytest.raises(ValueError, match="no longer published as locked"):
            matlab.install_package(
                entry | {"builds": builds}, "linux_x86_64", rebuild=True
            )
    with pytest.raises(ValueError, match="has no build for windows_x86_64"):
        matlab.install_package(
            entry | {"builds": {"linux_x86_64": {}}}, "windows_x86_64"
        )


def test_check(tmp_dir, monkeypatch):
    monkeypatch.setenv(calkit.core.USER_HOME_ENV_VAR, os.getcwd())
    monkeypatch.setattr(matlab, "load_index", lambda channel: INDEXES[channel])
    root = os.path.join(os.getcwd(), "MATLAB_R2025b")
    os.makedirs(os.path.join(root, "appdata", "products"))
    open(
        os.path.join(
            root, "appdata", "products", "Optimization Toolbox 25.2 common.xml"
        ),
        "w",
    ).close()
    monkeypatch.setattr(matlab, "find_installs", lambda: {"R2025b": root})
    installed = []

    def install_package(entry, arch, rebuild=False, verbose=False):
        installed.append(entry["fqn"])
        return os.path.join("store", entry["name"])

    monkeypatch.setattr(matlab, "install_package", install_package)
    os.makedirs("m")
    with open("m/mip.yaml", "w") as f:
        f.write("dependencies:\n  - a\n")
    env = {
        "kind": "matlab",
        "path": "m/mip.yaml",
        "matlab": "R2025b",
        "products": ["Optimization Toolbox"],
    }
    found = matlab.check("ml", env)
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
    create_lock = matlab.create_lock
    monkeypatch.setattr(
        matlab, "create_lock", lambda *args: pytest.fail("relocked")
    )
    with open("m/mip.yaml", "w") as f:
        f.write("# Packages\ndependencies: [a]\n")
    matlab.check("ml", env)
    assert matlab.lock_is_current(lock, env, lock_fpath)
    for changed in [
        {"matlab": "R2024b"},
        {"products": ["Simulink"]},
        {"path": "m/other.yaml"},
    ]:
        if "path" in changed:
            with open("m/other.yaml", "w") as f:
                f.write("dependencies: [b]\n")
        assert not matlab.lock_is_current(lock, env | changed, lock_fpath)
    # A product that isn't installed is said, with how to install it
    monkeypatch.setattr(matlab, "create_lock", create_lock)
    with pytest.raises(ValueError, match="doesn't have Simulink") as e:
        matlab.check("ml", env | {"products": ["Simulink"]})
    assert f'--destination="{root}" --products Simulink' in str(e.value)
