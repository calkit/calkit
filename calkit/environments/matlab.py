"""Calkit's MATLAB environments: a MATLAB release with the products, e.g.,
toolboxes, a project needs, the project's own directories on the path, and
packages at locked versions.

Packages come from mip channels, but mip isn't something users need to know
about: they're listed in ``calkit.yaml``, and the lock is Calkit's own,
holding only what was resolved. Packages are downloaded once, into a store
under ``~/.calkit/mip`` that every project shares, and put on MATLAB's path
with ``MATLABPATH``, so running in an environment needs neither mip nor
changes to MATLAB's saved path.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from typing import Any

import calkit

# Bumped when what a lock holds changes meaning, so old ones are relocked
# rather than misread
LOCK_FORMAT_VERSION = 1
DEFAULT_CHANNEL = "mip-org/core"
# Those mip builds packages for, which a lock covers, so it's the same
# whichever machine made it
ARCHITECTURES = (
    "linux_x86_64",
    "macos_arm64",
    "macos_x86_64",
    "windows_x86_64",
)
# Written last into a package's folder in the store, so one whose download
# or extraction was cut short isn't taken for installed
COMPLETE_MARKER = ".calkit-complete"


def get_store_dir() -> str:
    """Return the directory holding every project's mip packages."""
    home = os.path.abspath(calkit.get_user_home())
    return os.path.join(home, ".calkit", "mip")


def get_architecture() -> str:
    """Return mip's name for this machine's architecture."""
    system = platform.system()
    machine = platform.machine().lower()
    if system == "Darwin":
        return (
            "macos_arm64"
            if machine in ("arm64", "aarch64")
            else ("macos_x86_64")
        )
    if system == "Windows":
        return "windows_x86_64"
    return "linux_x86_64"


def get_index_url(channel: str) -> str:
    """Return the URL of a mip channel's package index."""
    owner, name = channel.split("/")
    return f"https://{owner}.github.io/mip-{name}/index.json"


def load_index(channel: str) -> list[dict]:
    """Download a mip channel's package index."""
    import requests

    url = get_index_url(channel)
    try:
        resp = requests.get(url, timeout=60)
        resp.raise_for_status()
        packages = resp.json()["packages"]
    except Exception as e:
        raise ValueError(
            f"Failed to read mip channel '{channel}' from {url}: {e}"
        )
    return [p for p in packages if isinstance(p, dict)]


def load_repo_index(repo: str) -> list[dict]:
    """Download the index a GitHub repository publishes its own mip package
    in (MEP 10), with ``repo`` as ``owner/name``.
    """
    import requests

    url = f"https://github.com/{repo}/releases/download/mip-index/index.json"
    try:
        resp = requests.get(url, timeout=60)
        if resp.status_code == 404:
            raise ValueError("it publishes no mip package")
        resp.raise_for_status()
        packages = resp.json()["packages"]
    except Exception as e:
        raise ValueError(f"Failed to read mip package of {repo}: {e}")
    return [p for p in packages if isinstance(p, dict)]


def is_commit(version: str | None) -> bool:
    """Whether a version is a Git commit's full hash."""
    return bool(version and re.fullmatch(r"[0-9a-f]{40}", version))


# Prefixes mip reserves for sources other than channels and GitHub, e.g.,
# 'fex/<name>' for File Exchange, so they aren't taken for a GitHub owner
RESERVED_PREFIXES = ("local", "fex", "web", "mhl")


def parse_dependency(dep: str) -> tuple[str | None, str, str | None]:
    """Split a dependency, e.g., ``chebfun@1.2.0``, ``mip-org/core/chebfun``,
    or ``owner/repo@<commit>``, into where it's from, its name, and its
    version.

    Where it's from is a channel, a GitHub repository as ``gh/owner/repo``,
    or None for the first channel having it.
    """
    dep = str(dep).strip()
    spec, sep, version = dep.rpartition("@")
    if not sep:
        spec, version = dep, ""
    spec = re.sub(r"^(https?://)?github\.com/", "gh/", spec).rstrip("/")
    parts = spec.split("/")
    if not all(parts):
        parts = []
    if len(parts) > 1 and (
        parts[0] in RESERVED_PREFIXES or (parts[0] == "gh" and len(parts) == 2)
    ):
        raise ValueError(
            f"Can't lock dependency '{dep}': mip reserves '{parts[0]}/' for "
            "packages from elsewhere, which Calkit doesn't install yet"
        )
    if len(parts) == 1:
        return None, parts[0], version or None
    if len(parts) == 2:
        return f"gh/{spec}", parts[1], version or None
    if len(parts) == 3 and parts[0] == "gh":
        return spec, parts[2], version or None
    if len(parts) == 3:
        return f"{parts[0]}/{parts[1]}", parts[2], version or None
    raise ValueError(
        f"Can't lock dependency '{dep}': it isn't a package from a mip "
        "channel, e.g., 'chebfun' or 'mip-org/core/chebfun', or a GitHub "
        "repository, e.g., 'owner/repo'"
    )


def normalize_paths(
    paths: str | list | None, where: str, recursive: bool = False
) -> list[dict]:
    """Normalize path entries, e.g., ``src`` or ``{path: src, recursive:
    true}``, as written in an environment or a package's ``mip.yaml``.

    ``recursive`` is what an entry not saying is, which for an
    environment's own folders is with their subfolders, as ``genpath``
    adds them, and for a package's is not, as in mip.
    """
    entries = []
    for item in [paths] if isinstance(paths, str) else paths or []:
        if isinstance(item, str):
            item = {"path": item}
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            raise ValueError(f"A path in {where} has no folder")
        entry: dict = {"path": item["path"]}
        if item.get("recursive", recursive):
            entry["recursive"] = True
        if item.get("exclude"):
            entry["exclude"] = [str(e) for e in item["exclude"]]
        entries.append(entry)
    return entries


def get_spec(env: dict) -> dict:
    """Read what an environment's lock is resolved from, checking it."""
    spec: dict[str, Any] = {}
    for key in ("packages", "channels"):
        value = env.get(key) or []
        if not isinstance(value, list) or not all(
            isinstance(v, str) for v in value
        ):
            raise ValueError(f"'{key}' isn't a list of names")
        spec[key] = value
    spec["matlab_path"] = normalize_paths(
        env.get("matlab_path"), "the environment", recursive=True
    )
    release = env.get("release")
    spec["release"] = (
        calkit.matlab.normalize_release_spec(release) if release else None
    )
    spec["products"] = calkit.matlab.normalize_products(env.get("products"))
    return spec


def calc_spec_hash(env: dict) -> str:
    """Hash what an environment's lock is resolved from."""
    content = json.dumps(
        get_spec(env) | {"lock_format": LOCK_FORMAT_VERSION}, sort_keys=True
    )
    return "sha256:" + hashlib.sha256(content.encode()).hexdigest()


def read_repo_spec(repo: str, commit: str) -> dict:
    """Read the ``mip.yaml`` a GitHub repository has at a commit, or an
    empty one if it has none.
    """
    import requests
    import yaml

    url = f"https://raw.githubusercontent.com/{repo}/{commit}/mip.yaml"
    resp = requests.get(url, timeout=60)
    if resp.status_code == 404:
        return {}
    resp.raise_for_status()
    spec = yaml.safe_load(resp.text) or {}
    return spec if isinstance(spec, dict) else {}


def select_version(versions: set[str]) -> str:
    """Select the version mip installs when none is asked for: the highest
    numbered one, else ``main``, else ``master``.
    """
    numbered = [v for v in versions if re.fullmatch(r"\d+(\.\d+)*", v)]
    if numbered:
        return max(numbered, key=lambda v: tuple(int(p) for p in v.split(".")))
    for branch in ("main", "master"):
        if branch in versions:
            return branch
    return sorted(versions)[0]


def create_lock(env: dict, previous: dict | None = None) -> dict:
    """Resolve an environment's spec into a lock, fetching the channels'
    indexes.

    Packages are in the order they're loaded, i.e., each after what it
    depends on, and each has a build for every architecture its channel
    has one for. A release spec allowing more than one is locked to one,
    keeping the one in ``previous`` while the spec allows it.
    """

    def find_packages(channel: str | None, name: str) -> tuple[str, list]:
        """Find a package's index entries, in the first channel having it,
        or in the repository publishing it.
        """
        if channel is not None and channel.startswith("gh/"):
            if channel not in indexes:
                indexes[channel] = load_repo_index(channel[3:])
            return channel, indexes[channel]
        for c in [channel] if channel else channels:
            if c not in indexes:
                indexes[c] = load_index(c)
            found = [p for p in indexes[c] if p.get("name") == name]
            if found:
                return c, found
        where = channel or ", ".join(channels)
        raise ValueError(f"Package '{name}' isn't in mip channel(s) {where}")

    def get_commit_package(source: str | None, name: str, commit: str) -> dict:
        """Describe a package at a commit of its repository, which is
        installed from its source.
        """
        if source is not None and source.startswith("gh/"):
            repo = source[3:]
            repo_spec = read_repo_spec(repo, commit)
            return {
                "fqn": source,
                "repository": f"https://github.com/{repo}",
                # With what's recursive, since it's built here, rather than
                # by mip, which expands them
                "paths": normalize_paths(repo_spec.get("paths"), repo)
                or ["."],
                "dependencies": repo_spec.get("dependencies") or [],
            }
        # A channel's package, as its latest build describes it
        channel, found = find_packages(source, name)
        latest = next(
            (p for p in found if p.get("architecture") == "any"), found[0]
        )
        return {
            "fqn": f"{channel}/{name}",
            "repository": latest.get("repository"),
            "paths": latest.get("paths") or ["."],
            "dependencies": latest.get("dependencies") or [],
        }

    def resolve(dep: str, direct: bool, stack: list[str]) -> str:
        """Add a package and what it depends on, returning its FQN."""
        source, name, version = parse_dependency(dep)
        if is_commit(version):
            assert version is not None
            pkg = get_commit_package(source, name, version)
            fqn = str(pkg["fqn"])
            builds = {
                "any": {
                    "mhl_url": None,
                    "mhl_sha256": None,
                    "source_hash": None,
                    "commit_hash": version,
                    "paths": pkg["paths"],
                }
            }
            build_deps = pkg["dependencies"]
            repository = pkg["repository"]
        else:
            channel, found = find_packages(source, name)
            fqn = channel if channel.startswith("gh/") else f"{channel}/{name}"
            # A repository's package can be named other than it, and its
            # builds extract into a folder of that name
            name = next((str(p["name"]) for p in found if p.get("name")), name)
        if fqn in entries:
            entry = entries[fqn]
            if version is not None and version != entry["version"]:
                raise ValueError(
                    f"'{dep}' conflicts with {fqn}@{entry['version']}, "
                    "which is also needed"
                )
            entry["direct"] = entry["direct"] or direct
            return fqn
        if fqn in stack:
            return fqn
        if not is_commit(version):
            if version is None:
                version = select_version(
                    {str(p.get("version")) for p in found}
                )
            builds = {
                str(p["architecture"]): {
                    "mhl_url": p.get("mhl_url"),
                    "mhl_sha256": p.get("mhl_sha256"),
                    "source_hash": p.get("source_hash"),
                    "commit_hash": p.get("commit_hash"),
                    "paths": p.get("paths") or ["."],
                }
                for p in found
                if str(p.get("version")) == version and p.get("architecture")
            }
            if not builds:
                available = sorted({str(p.get("version")) for p in found})
                raise ValueError(
                    f"Version '{version}' of {fqn} isn't available; "
                    f"{', '.join(available)} are"
                )
            build_deps = next(
                p.get("dependencies") or []
                for p in found
                if str(p.get("version")) == version
            )
            repository = next(
                (p.get("repository") for p in found if p.get("repository")),
                None,
            )
        dep_fqns = [resolve(d, False, stack + [fqn]) for d in build_deps]
        entries[fqn] = {
            "fqn": fqn,
            "name": name,
            "version": version,
            "direct": direct,
            "dependencies": dep_fqns,
            "repository": repository,
            "builds": builds,
        }
        return fqn

    spec = get_spec(env)
    channels = [DEFAULT_CHANNEL] + [
        c for c in spec["channels"] if c != DEFAULT_CHANNEL
    ]
    indexes: dict[str, list[dict]] = {}
    entries: dict[str, dict] = {}
    for dep in spec["packages"]:
        resolve(dep, direct=True, stack=[])
    # One release: the one the spec names, else the one locked before if
    # it's still allowed, else the newest allowed here, else anywhere
    release = spec["release"]
    if release:
        kept = (previous or {}).get("release")
        release = (
            calkit.matlab.get_exact_release(release)
            or (
                kept
                if kept and calkit.matlab.release_matches(kept, release)
                else None
            )
            or calkit.matlab.select_release(
                release, calkit.matlab.find_installs()
            )
            or calkit.matlab.select_release(
                release, calkit.matlab.get_known_releases()
            )
        )
        if release is None:
            raise ValueError(
                "No MATLAB release is "
                + calkit.matlab.format_release_spec(spec["release"])
            )
    return {
        "lock_format": LOCK_FORMAT_VERSION,
        "spec_hash": calc_spec_hash(env),
        "release": release,
        "products": calkit.matlab.check_products(spec["products"], release),
        "matlab_path": spec["matlab_path"],
        "packages": list(entries.values()),
    }


def read_lock(lock_fpath: str) -> dict | None:
    """Read a lock, or None if there isn't a usable one."""
    try:
        with open(lock_fpath, encoding="utf-8") as f:
            lock = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(lock, dict):
        return None
    if lock.get("lock_format") != LOCK_FORMAT_VERSION:
        return None
    return lock


def write_lock(lock: dict, lock_fpath: str) -> None:
    """Write a lock whole, so it's never read half-written."""
    lock_dir = os.path.dirname(lock_fpath)
    if lock_dir:
        os.makedirs(lock_dir, exist_ok=True)
    tmp_fpath = f"{lock_fpath}.{os.getpid()}.tmp"
    with open(tmp_fpath, "w", encoding="utf-8", newline="\n") as f:
        json.dump(lock, f, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp_fpath, lock_fpath)


def lock_is_current(lock: dict | None, env: dict) -> bool:
    """Whether a lock was resolved from the environment as it is now."""
    return lock is not None and lock.get("spec_hash") == calc_spec_hash(env)


def relock(env_name: str, env: dict, wdir: str | None = None) -> dict:
    """Resolve an environment's lock again, write it, and return it."""
    from calkit.environments import get_env_lock_fpath

    lock_fpath = os.path.join(
        wdir or "",
        str(get_env_lock_fpath(env=env, env_name=env_name, wdir=wdir)),
    )
    lock = create_lock(env, previous=read_lock(lock_fpath))
    write_lock(lock, lock_fpath)
    return lock


def install_package(
    entry: dict, arch: str, rebuild: bool = False, verbose: bool = False
) -> str:
    """Install a locked package into the store, if it isn't already, and
    return the directory its paths are relative to.

    A build no longer published as locked, e.g., a branch's rebuilt since,
    is installed from its source at the locked commit instead, which only
    works for one with no compiled parts. Each is kept under what
    identifies its content: the build's hash, or the commit.
    """
    import requests

    def get_pkg_dir(key: str) -> str:
        return os.path.join(get_store_dir(), "packages", key)

    def extract(archive_fpath: str, tmp_dir: str) -> str:
        """Extract an archive into a new directory, returning it."""
        out_dir = tempfile.mkdtemp(dir=tmp_dir)
        with zipfile.ZipFile(archive_fpath) as z:
            z.extractall(out_dir)
        return out_dir

    def download(url: str, tmp_dir: str) -> tuple[str, str] | None:
        """Download a file, returning its path and hash, or None if it's
        gone.
        """
        if verbose:
            print(f"Downloading {url}", file=sys.stderr)
        resp = requests.get(url, timeout=300)
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        fpath = os.path.join(tmp_dir, f"{len(os.listdir(tmp_dir))}.zip")
        with open(fpath, "wb") as f:
            f.write(resp.content)
        return fpath, hashlib.sha256(resp.content).hexdigest()

    build_arch = arch if arch in entry["builds"] else "any"
    build = entry["builds"].get(build_arch)
    if build is None:
        raise ValueError(
            f"Package {entry['fqn']}@{entry['version']} has no build for "
            f"{arch}"
        )
    sha256 = build.get("mhl_sha256")
    commit = build.get("commit_hash")
    # Only a build for any architecture can be its source at a commit,
    # which has no compiled parts
    keys = [
        k
        for k in (
            sha256,
            build_arch == "any" and commit and f"commit-{commit}",
        )
        if k
    ]
    if not keys:
        raise ValueError(
            f"Package {entry['fqn']}@{entry['version']} has no hash or "
            "commit to install it by"
        )
    for key in keys:
        if rebuild:
            shutil.rmtree(get_pkg_dir(key), ignore_errors=True)
        elif os.path.isfile(os.path.join(get_pkg_dir(key), COMPLETE_MARKER)):
            return os.path.join(get_pkg_dir(key), entry["name"])
    os.makedirs(get_pkg_dir(""), exist_ok=True)
    tmp_dir = tempfile.mkdtemp(dir=get_pkg_dir(""))
    try:
        downloaded = (
            download(build["mhl_url"], tmp_dir)
            if build.get("mhl_url")
            else None
        )
        if downloaded is not None and downloaded[1] == sha256:
            key = sha256
            out_dir = extract(downloaded[0], tmp_dir)
        else:
            # Its source at the locked commit
            found = re.match(
                r"^https://github\.com/([^/]+/[^/]+?)(\.git)?/?$",
                str(entry.get("repository") or ""),
            )
            if not commit or found is None or build_arch != "any":
                raise ValueError(
                    f"{entry['fqn']}@{entry['version']} is no longer "
                    "published as locked; relock with "
                    "'calkit update env --lock'"
                )
            url = f"https://codeload.github.com/{found[1]}/zip/{commit}"
            downloaded = download(url, tmp_dir)
            if downloaded is None:
                raise ValueError(f"{url} not found")
            key = f"commit-{commit}"
            src_dir = extract(downloaded[0], tmp_dir)
            (top,) = os.listdir(src_dir)
            out_dir = tempfile.mkdtemp(dir=tmp_dir)
            os.replace(
                os.path.join(src_dir, top),
                os.path.join(out_dir, entry["name"]),
            )
        with open(os.path.join(out_dir, COMPLETE_MARKER), "w"):
            pass
        shutil.rmtree(get_pkg_dir(key), ignore_errors=True)
        os.replace(out_dir, get_pkg_dir(key))
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return os.path.join(get_pkg_dir(key), entry["name"])


def check(
    env_name: str,
    env: dict,
    rebuild: bool = False,
    verbose: bool = False,
    wdir: str | None = None,
    interactive: bool = False,
) -> dict:
    """Make sure an environment is locked and its packages and MATLAB are
    here.

    The lock is only resolved again when the spec changed, so checking an
    environment that's ready is reading its lock and seeing that some
    directories exist. ``rebuild`` installs the packages again. A release
    or products missing are offered with ``mpm`` if ``interactive``.
    Returns the MATLAB installation's directory, the project's folders to
    run with, and its packages'.
    """
    from calkit.environments import get_env_lock_fpath

    # As MATLAB environments in Docker were before they had their own kind
    if env.get("version") and not env.get("release"):
        raise ValueError(
            "MATLAB environments in Docker are now kind 'matlab-docker'; a "
            "'matlab' one takes a 'release'"
        )
    lock_fpath = os.path.join(
        wdir or "",
        str(get_env_lock_fpath(env=env, env_name=env_name, wdir=wdir)),
    )
    lock = read_lock(lock_fpath)
    if not lock_is_current(lock, env):
        print(f"Locking MATLAB environment '{env_name}'", file=sys.stderr)
        lock = relock(env_name, env, wdir=wdir)
    assert lock is not None
    root = calkit.matlab.check_install(
        lock["release"], lock["products"], interactive=interactive
    )
    arch = get_architecture()
    paths = []
    for entry in lock["packages"]:
        content_dir = install_package(
            entry, arch, rebuild=rebuild, verbose=verbose
        )
        build = entry["builds"].get(arch) or entry["builds"]["any"]
        paths.append(
            expand_paths(
                [
                    p if isinstance(p, dict) else {"path": p}
                    for p in build["paths"]
                ],
                content_dir,
            )
        )
    # What depends on a package comes before it, as if loaded after it
    return {
        "root": root,
        "matlab_path": expand_paths(
            lock.get("matlab_path") or [], os.path.abspath(wdir or ".")
        ),
        "package_path": [
            p for pkg_paths in reversed(paths) for p in pkg_paths
        ],
    }


def expand_paths(entries: list[dict], base_dir: str) -> list[str]:
    """Expand path entries into the directories they put on the path.

    A ``recursive`` one includes its subdirectories, as MATLAB's
    ``genpath`` does, i.e., not private, class, package, or resources
    ones, nor hidden ones, nor those it excludes: by name at any depth, as
    mip does, or by path under it if one has a slash.
    """
    dirs = []
    for entry in entries:
        top = os.path.normpath(os.path.join(base_dir, entry["path"]))
        if not entry.get("recursive"):
            dirs.append(top)
            continue
        excludes = [str(e).strip("/") for e in entry.get("exclude") or []]
        names = {e for e in excludes if "/" not in e}
        excluded = {
            os.path.normpath(os.path.join(top, e))
            for e in excludes
            if "/" in e
        }
        for dirpath, dirnames, _ in os.walk(top):
            if dirpath in excluded:
                dirnames.clear()
                continue
            dirs.append(dirpath)
            dirnames[:] = sorted(
                d
                for d in dirnames
                if d not in ("private", "resources")
                and d not in names
                and not d.startswith(("@", "+", "."))
            )
    return dirs


def combine_path_dirs(
    env_dirs: list[str], stage_dirs: list[str], mode: str
) -> list[str]:
    """Combine an environment's folders on the path with a stage's, as its
    ``env_matlab_path`` says, the stage's first so they win.
    """
    if mode == "ignore" or (mode == "replace" and stage_dirs):
        return stage_dirs
    return stage_dirs + [d for d in env_dirs if d not in stage_dirs]


def get_run_env_vars(found: dict) -> dict[str, str]:
    """Return the environment variables MATLAB runs with in a checked
    environment, which put its folders and packages first on the path.
    """
    env_vars = os.environ.copy()
    existing = env_vars.get("MATLABPATH")
    env_vars["MATLABPATH"] = os.pathsep.join(
        found["matlab_path"]
        + found.get("package_path", [])
        + ([existing] if existing else [])
    )
    return env_vars


def run(
    found: dict,
    code: str,
    wdir: str | None = None,
    verbose: bool = False,
) -> int:
    """Run MATLAB code in a checked environment, returning its status."""
    cmd = calkit.matlab.get_run_cmd(found["root"], code, wdir=wdir)
    if verbose:
        print(f"Running command: {cmd}", file=sys.stderr)
    return subprocess.call(cmd, cwd=wdir, env=get_run_env_vars(found))


def run_cli(
    found: dict,
    args: list[str],
    wdir: str | None = None,
    verbose: bool = False,
) -> int:
    """Run MATLAB's command line in a checked environment, e.g., with
    ``-batch`` and code, or nothing to open its desktop, returning its
    status.
    """
    cmd = [calkit.matlab.get_exe_path(found["root"])] + args
    if verbose:
        print(f"Running command: {cmd}", file=sys.stderr)
    return subprocess.call(cmd, cwd=wdir, env=get_run_env_vars(found))
