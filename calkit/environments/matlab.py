"""Calkit's MATLAB environments: a MATLAB release with the products, e.g.,
toolboxes, a project needs, and packages from mip channels at locked
versions.

The lock is Calkit's own and holds only what was resolved, so the stages
using an environment don't rerun if mip comes to resolve it instead, e.g.,
into a ``mip.lock`` (MEP 9): the same resolution gives the same lock.
Packages are downloaded once, into a store under ``~/.calkit/matlab`` that
every project shares, and put on MATLAB's path with ``MATLABPATH``, so
running in an environment needs neither mip nor changes to MATLAB's saved
path.
"""

from __future__ import annotations

import glob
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
COMPLETE_MARKER = ".calkit-complete"
MPM_DOCS_URL = "https://www.mathworks.com/help/install/ug/mpminstall.html"


def get_store_dir() -> str:
    """Return the directory holding every project's MATLAB packages."""
    home = os.path.abspath(calkit.get_user_home())
    return os.path.join(home, ".calkit", "matlab")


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


def parse_dependency(dep: str) -> tuple[str | None, str, str | None]:
    """Split a dependency as mip writes it, e.g., ``chebfun@1.2.0`` or
    ``mip-org/core/chebfun``, into its channel, name, and version.
    """
    spec, _, version = str(dep).strip().partition("@")
    parts = spec.split("/")
    if len(parts) == 1 and parts[0]:
        return None, parts[0], version or None
    if len(parts) == 3 and all(parts):
        return f"{parts[0]}/{parts[1]}", parts[2], version or None
    raise ValueError(
        f"Can't lock dependency '{dep}': only packages from mip channels, "
        "e.g., 'chebfun' or 'mip-org/core/chebfun', can be locked"
    )


def read_spec(spec_fpath: str) -> dict:
    """Read a ``mip.yaml``, checking the parts a lock is resolved from."""
    import yaml

    with open(spec_fpath, encoding="utf-8") as f:
        spec = yaml.safe_load(f) or {}
    if not isinstance(spec, dict):
        raise ValueError(f"{spec_fpath} isn't a mapping")
    for key in ("dependencies", "dev_dependencies", "channels"):
        value = spec.get(key) or []
        if not isinstance(value, list) or not all(
            isinstance(v, str) for v in value
        ):
            raise ValueError(f"'{key}' in {spec_fpath} isn't a list of names")
        spec[key] = value
    return spec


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


def normalize_release(release: str) -> str:
    """Write a MATLAB release as MathWorks does, e.g., ``R2025b``."""
    release = str(release).strip()
    if not re.fullmatch(r"[Rr]\d{4}[ABab]", release):
        raise ValueError(
            f"'{release}' isn't a MATLAB release, which looks like 'R2025b'"
        )
    return "R" + release[1:5] + release[5].lower()


def normalize_products(products: list[str] | None) -> list[str]:
    """Write MATLAB products as ``mpm`` takes them, e.g.,
    ``Optimization_Toolbox``, sorted and without MATLAB itself.
    """
    names = {re.sub(r"[\s_]+", "_", str(p).strip()) for p in products or []}
    return sorted(n for n in names if n and n.lower() != "matlab")


def create_lock(env: dict, spec_fpath: str) -> dict:
    """Resolve an environment's spec into a lock, fetching the channels'
    indexes.

    Packages are in the order they're loaded, i.e., each after what it
    depends on, and each has a build for every architecture its channel
    has one for.
    """

    def find_packages(channel: str | None, name: str) -> tuple[str, list]:
        """Find a package's index entries, in the first channel having it."""
        for c in [channel] if channel else channels:
            if c not in indexes:
                indexes[c] = load_index(c)
            found = [p for p in indexes[c] if p.get("name") == name]
            if found:
                return c, found
        where = channel or ", ".join(channels)
        raise ValueError(f"Package '{name}' isn't in mip channel(s) {where}")

    def resolve(dep: str, dev: bool, direct: bool, stack: list[str]) -> str:
        """Add a package and what it depends on, returning its FQN."""
        channel, name, version = parse_dependency(dep)
        channel, found = find_packages(channel, name)
        fqn = f"{channel}/{name}"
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
        if version is None:
            version = select_version({str(p.get("version")) for p in found})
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
                f"{channel} has {', '.join(available)}"
            )
        build_deps = next(
            p.get("dependencies") or []
            for p in found
            if str(p.get("version")) == version
        )
        dep_fqns = [resolve(d, dev, False, stack + [fqn]) for d in build_deps]
        repository = next(
            (p.get("repository") for p in found if p.get("repository")), None
        )
        entries[fqn] = {
            "fqn": fqn,
            "name": name,
            "version": version,
            "direct": direct,
            "dev": dev,
            "dependencies": dep_fqns,
            "repository": repository,
            "builds": builds,
        }
        return fqn

    spec = read_spec(spec_fpath)
    channels = [DEFAULT_CHANNEL] + [
        c for c in spec["channels"] if c != DEFAULT_CHANNEL
    ]
    indexes: dict[str, list[dict]] = {}
    entries: dict[str, dict] = {}
    # Runtime dependencies first, so one dev ones share isn't marked dev
    for dep in spec["dependencies"]:
        resolve(dep, dev=False, direct=True, stack=[])
    for dep in spec["dev_dependencies"]:
        resolve(dep, dev=True, direct=True, stack=[])
    matlab = env.get("matlab")
    return {
        "lock_format": LOCK_FORMAT_VERSION,
        "matlab": normalize_release(matlab) if matlab else None,
        "products": normalize_products(env.get("products")),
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


def get_spec_fpath(env: dict, wdir: str | None = None) -> str:
    """Return the path of an environment's ``mip.yaml``."""
    return os.path.join(wdir or "", os.path.expandvars(env["path"]))


def lock_is_current(
    lock: dict | None, env: dict, lock_fpath: str, wdir: str | None = None
) -> bool:
    """Whether a lock was resolved from the environment as it is now.

    A lock with no spec hash recorded is taken as current, since relocking
    it could pick up newer builds of packages and rerun every stage.
    """
    from calkit.environments import env_spec_hash, read_env_spec_hash

    if lock is None:
        return False
    matlab = env.get("matlab")
    if lock.get("matlab") != (normalize_release(matlab) if matlab else None):
        return False
    if lock.get("products") != normalize_products(env.get("products")):
        return False
    recorded = read_env_spec_hash(lock_fpath, wdir=wdir)
    if recorded is None:
        return True
    return recorded == env_spec_hash(get_spec_fpath(env, wdir))


def relock(env_name: str, env: dict, wdir: str | None = None) -> dict:
    """Resolve an environment's lock again, write it, and return it."""
    from calkit.environments import (
        env_spec_hash,
        get_env_lock_fpath,
        write_env_spec_hash,
    )

    spec_fpath = get_spec_fpath(env, wdir)
    lock = create_lock(env, spec_fpath)
    lock_fpath = str(get_env_lock_fpath(env=env, env_name=env_name, wdir=wdir))
    write_lock(lock, os.path.join(wdir or "", lock_fpath))
    write_env_spec_hash(lock_fpath, env_spec_hash(spec_fpath), wdir=wdir)
    return lock


def read_version_info(root: str) -> dict[str, str]:
    """Read a MATLAB installation's version info, without starting it."""
    try:
        with open(
            os.path.join(root, "VersionInfo.xml"), encoding="utf-8"
        ) as f:
            text = f.read()
    except OSError:
        return {}
    return {
        key: found[1].strip()
        for key in ("version", "release", "description")
        if (found := re.search(rf"<{key}>([^<]*)</{key}>", text))
    }


def get_release(root: str) -> str | None:
    """Read which release a MATLAB installation is, without starting it."""
    release = read_version_info(root).get("release") or ""
    return release if re.fullmatch(r"R\d{4}[ab]", release) else None


def get_version(root: str) -> str | None:
    """Read a MATLAB installation's version as its ``version`` function
    gives it, e.g., ``25.2.0.3177638 (R2025b) Update 5``, without starting
    it.
    """
    info = read_version_info(root)
    if not info.get("version"):
        return None
    version = info["version"]
    if info.get("release"):
        version += f" ({info['release']})"
    if info.get("description"):
        version += f" {info['description']}"
    return version


def get_exe_path(root: str) -> str:
    """Return the path of a MATLAB installation's executable."""
    name = "matlab.exe" if sys.platform == "win32" else "matlab"
    return os.path.join(root, "bin", name)


def find_exe() -> str | None:
    """Find the MATLAB executable, which can be off the PATH: the one on
    the PATH, else the newest installed.

    One on the PATH that isn't in an installation, e.g., a wrapper script,
    is still MATLAB.
    """
    installs = find_installs()
    if not installs:
        return shutil.which("matlab")
    return get_exe_path(next(iter(installs.values())))


def find_installs() -> dict[str, str]:
    """Find MATLAB installations, by release.

    The one on the PATH comes first, then those in the standard places, and
    those Calkit installed.
    """
    roots = []
    on_path = shutil.which("matlab")
    if on_path is not None:
        roots.append(
            os.path.dirname(os.path.dirname(os.path.realpath(on_path)))
        )
    home = os.path.expanduser("~")
    if sys.platform == "darwin":
        patterns = [
            "/Applications/MATLAB_R*.app",
            os.path.join(home, "Applications", "MATLAB_R*.app"),
        ]
    elif sys.platform == "win32":
        program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
        patterns = [os.path.join(program_files, "MATLAB", "R*")]
    else:
        patterns = [
            "/usr/local/MATLAB/R*",
            "/opt/MATLAB/R*",
            os.path.join(home, "MATLAB", "R*"),
        ]
    patterns.append(os.path.join(get_store_dir(), "releases", "R*"))
    for pattern in patterns:
        roots += sorted(glob.glob(pattern), reverse=True)
    installs: dict[str, str] = {}
    for root in roots:
        release = get_release(root)
        if release is not None and release not in installs:
            installs[release] = root
    return installs


def get_installed_products(root: str) -> set[str]:
    """Read which products a MATLAB installation has, as ``mpm`` names
    them, without starting it.
    """
    products_dir = os.path.join(root, "appdata", "products")
    try:
        fnames = os.listdir(products_dir)
    except OSError:
        return set()
    names = set()
    for fname in fnames:
        found = re.match(r"^(.+?) \d+(\.\d+)* \S+\.xml$", fname)
        if found:
            names.add(re.sub(r"\s+", "_", found[1]))
    return names


def get_mpm_cmd(release: str, products: list[str], root: str | None) -> str:
    """Return the ``mpm`` command that installs a release or products."""
    products = products if root else ["MATLAB"] + products
    cmd = f"mpm install --release={release}"
    if root:
        cmd += f' --destination="{root}"'
    return cmd + " --products " + " ".join(products)


def find_root(env: dict) -> str:
    """Find the MATLAB installation an environment runs with."""
    installs = find_installs()
    products = normalize_products(env.get("products"))
    if env.get("matlab"):
        release = normalize_release(env["matlab"])
        if release not in installs:
            raise ValueError(
                f"MATLAB {release} isn't installed; install it with "
                f"'{get_mpm_cmd(release, products, None)}' "
                f"(see {MPM_DOCS_URL})"
            )
        return installs[release]
    if not installs:
        raise ValueError("MATLAB isn't installed")
    # The one on the PATH, else the newest
    return next(iter(installs.values()))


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
    keys = [k for k in (sha256, commit and f"commit-{commit}") if k]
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
        downloaded = download(build["mhl_url"], tmp_dir)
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
) -> dict:
    """Make sure an environment is locked and its packages and MATLAB are
    here.

    The lock is only resolved again when the spec changed, so checking an
    environment that's ready is reading its lock and seeing that some
    directories exist. ``rebuild`` installs the packages again. Returns
    the MATLAB installation's directory and the path entries to run with.
    """
    from calkit.environments import get_env_lock_fpath

    if not env.get("path"):
        raise ValueError("MATLAB environments need a 'path' to a mip.yaml")
    lock_fpath = os.path.join(
        wdir or "",
        str(get_env_lock_fpath(env=env, env_name=env_name, wdir=wdir)),
    )
    lock = read_lock(lock_fpath)
    if not lock_is_current(lock, env, lock_fpath, wdir=wdir):
        print(f"Locking MATLAB environment '{env_name}'", file=sys.stderr)
        lock = relock(env_name, env, wdir=wdir)
    assert lock is not None
    root = find_root(env)
    missing = [
        p for p in lock["products"] if p not in get_installed_products(root)
    ]
    if missing:
        release = get_release(root) or "?"
        raise ValueError(
            f"MATLAB {release} at {root} doesn't have "
            f"{', '.join(p.replace('_', ' ') for p in missing)}; install "
            f"with '{get_mpm_cmd(release, missing, root)}' "
            f"(see {MPM_DOCS_URL})"
        )
    arch = get_architecture()
    paths = []
    for entry in lock["packages"]:
        content_dir = install_package(
            entry, arch, rebuild=rebuild, verbose=verbose
        )
        build = entry["builds"].get(arch) or entry["builds"]["any"]
        paths.append(
            [
                os.path.normpath(os.path.join(content_dir, p))
                for p in build["paths"]
            ]
        )
    # What depends on a package comes before it, as if loaded after it
    return {
        "root": root,
        "paths": [p for pkg_paths in reversed(paths) for p in pkg_paths],
    }


def get_run_cmd(root: str, code: str, wdir: str | None = None) -> list[str]:
    """Return the command that runs MATLAB code with an installation.

    Batch licensing's launcher, e.g., from MathWorks' GitHub Actions, is
    used where it's beside MATLAB, since MATLAB itself needs a license
    there.
    """
    bin_dir = os.path.join(root, "bin")
    launcher = shutil.which("matlab-batch")
    on_path = shutil.which("matlab")
    if (
        launcher is not None
        and on_path is not None
        and os.path.realpath(os.path.dirname(on_path))
        == os.path.realpath(bin_dir)
    ):
        return [launcher, code]
    return [
        get_exe_path(root),
        "-sd",
        os.path.abspath(wdir or "."),
        "-noFigureWindows",
        "-batch",
        code,
    ]


def run(
    found: dict,
    code: str,
    wdir: str | None = None,
    verbose: bool = False,
) -> int:
    """Run MATLAB code in a checked environment, returning its status."""
    env_vars = os.environ.copy()
    existing = env_vars.get("MATLABPATH")
    env_vars["MATLABPATH"] = os.pathsep.join(
        found["paths"] + ([existing] if existing else [])
    )
    cmd = get_run_cmd(found["root"], code, wdir=wdir)
    if verbose:
        print(f"Running command: {cmd}", file=sys.stderr)
    return subprocess.call(cmd, cwd=wdir, env=env_vars)
