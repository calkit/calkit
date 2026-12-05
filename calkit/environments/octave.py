"""Calkit's Octave environments: an Octave version and packages from
Octave's package index at locked versions.

Like MATLAB environments, the lock is Calkit's own and holds only what was
resolved. Package archives are downloaded once into a store under
``~/.calkit/octave``, and each lock's packages are installed together there
for the Octave version that builds them, so running in an environment
changes nothing in Octave's own package lists.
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

import calkit
from calkit.environments import mip as env_mip

# Bumped when what a lock holds changes meaning, so old ones are relocked
# rather than misread
LOCK_FORMAT_VERSION = 1
INDEX_URL = (
    "https://raw.githubusercontent.com/gnu-octave/packages/main/packages/"
    "{name}.yaml"
)
COMPLETE_MARKER = ".calkit-complete"
ACTIVATION_FNAME = "activation.json"
# What mkoctfile builds packages with
BUILD_VARS = (
    "CFLAGS",
    "CPPFLAGS",
    "CXXFLAGS",
    "F77",
    "FFLAGS",
    "FLIBS",
    "LDFLAGS",
    "DL_LDFLAGS",
    "OCT_LINK_DEPS",
    "OCT_LINK_OPTS",
)
# Installed with an Octave version, so packages with compiled parts build
COMPILERS = ("c-compiler", "cxx-compiler", "fortran-compiler", "make")
WINDOWS_DOWNLOADS_URL = "https://ftpmirror.gnu.org/octave/windows/"
# Part of Octave itself, though packages list it as a dependency
BUILTIN_PACKAGES = ("octave", "pkg")


def get_store_dir() -> str:
    """Return the directory Octave versions and packages are kept in."""
    home = os.path.abspath(calkit.get_user_home())
    return os.path.join(home, ".calkit", "octave")


def parse_version(version: str) -> tuple[int, ...]:
    """Split a version, e.g., ``10.3.0``, into numbers to compare."""
    return tuple(int(p) for p in re.findall(r"\d+", str(version)))


def version_matches(version: str, declared: str) -> bool:
    """Whether a version is the one declared, which can leave out its
    later parts, e.g., ``10`` for ``10.3.0``.
    """
    parts = parse_version(declared)
    return parse_version(version)[: len(parts)] == parts


def satisfies(version: str, op: str, required: str) -> bool:
    """Whether a version meets a requirement, e.g., ``>= 1.2.0``."""
    a, b = parse_version(version), parse_version(required)
    ops = {
        ">=": a >= b,
        "<=": a <= b,
        ">": a > b,
        "<": a < b,
        "==": a == b,
        "=": a == b,
        "!=": a != b,
    }
    if op not in ops:
        raise ValueError(f"Unknown version requirement '{op} {required}'")
    return ops[op]


def parse_requirement(req: str) -> tuple[str, str | None, str | None]:
    """Split a requirement as packages write them, e.g.,
    ``control (>= 2.4.0)``, into the package, operator, and version.
    """
    match = re.fullmatch(
        r"\s*([A-Za-z0-9_.-]+)\s*(?:\(\s*([<>=!]+)\s*([^)\s]+)\s*\))?\s*",
        str(req),
    )
    if match is None:
        raise ValueError(f"Can't read package requirement '{req}'")
    name, op, version = match.groups()
    return name.lower(), op, version


def load_package_versions(name: str) -> list[dict]:
    """Download a package's versions from Octave's package index."""
    import requests
    import yaml

    url = INDEX_URL.format(name=name)
    try:
        resp = requests.get(url, timeout=60)
        if resp.status_code == 404:
            raise ValueError("no such package")
        resp.raise_for_status()
        # The front matter of a page that's also the index's website
        info = next(yaml.safe_load_all(resp.text)) or {}
    except Exception as e:
        raise ValueError(f"Failed to read Octave package '{name}': {e}")
    return [v for v in info.get("versions") or [] if isinstance(v, dict)]


def read_spec(spec_fpath: str) -> dict:
    """Read an environment's spec, which lists packages as
    ``dependencies``, e.g., ``signal`` or ``signal@1.4.9``, and project
    directories as ``paths``, as a ``mip.yaml`` does.
    """
    import yaml

    with open(spec_fpath, encoding="utf-8") as f:
        spec = yaml.safe_load(f) or {}
    if not isinstance(spec, dict):
        raise ValueError(f"{spec_fpath} isn't a mapping")
    deps = spec.get("dependencies") or []
    if not isinstance(deps, list) or not all(isinstance(d, str) for d in deps):
        raise ValueError(f"'dependencies' in {spec_fpath} isn't a list")
    spec["dependencies"] = deps
    spec["paths"] = env_mip.normalize_paths(spec.get("paths"), spec_fpath)
    return spec


def create_lock(env: dict, spec_fpath: str) -> dict:
    """Resolve an environment's spec into a lock, fetching what Octave's
    package index says about each package.

    Each package is at the highest version meeting what's asked of it,
    including the Octave version the environment declares, and comes after
    what it depends on.
    """

    def get_versions(name: str) -> list[dict]:
        if name not in indexes:
            indexes[name] = load_package_versions(name)
        return indexes[name]

    def meets_octave(version: dict) -> bool:
        """Whether a package version works with the declared Octave."""
        if octave is None:
            return True
        for req in version.get("depends") or []:
            name, op, required = parse_requirement(req)
            if name == "octave" and op and required:
                if not satisfies(octave, op, required):
                    return False
        return True

    def resolve(name: str, reqs: list[tuple[str, str]], by: str) -> None:
        """Add a package meeting requirements, and what it depends on."""
        if name in entries:
            for op, required in reqs:
                if not satisfies(entries[name]["version"], op, required):
                    raise ValueError(
                        f"{by} needs {name} {op} {required}, but "
                        f"{name} {entries[name]['version']} is also needed"
                    )
            return
        if name in stack:
            return
        candidates = [
            v
            for v in get_versions(name)
            if all(satisfies(str(v.get("id")), o, r) for o, r in reqs)
        ]
        compatible = [v for v in candidates if meets_octave(v)]
        if not compatible:
            what = " and ".join(f"{o} {r}" for o, r in reqs) or "any version"
            raise ValueError(
                f"No version of Octave package '{name}' ({what}, needed by "
                f"{by}) works with Octave {octave}"
            )
        chosen = max(compatible, key=lambda v: parse_version(str(v["id"])))
        stack.append(name)
        deps = []
        for req in chosen.get("depends") or []:
            dep_name, dep_op, dep_version = parse_requirement(req)
            if dep_name in BUILTIN_PACKAGES:
                continue
            dep_reqs = (
                [(dep_op, dep_version)] if dep_op and dep_version else []
            )
            resolve(dep_name, dep_reqs, name)
            deps.append(dep_name)
        stack.pop()
        entries[name] = {
            "name": name,
            "version": str(chosen["id"]),
            "url": chosen.get("url"),
            "sha256": chosen.get("sha256"),
            "direct": name in direct,
            "dependencies": deps,
        }

    spec = read_spec(spec_fpath)
    octave = env.get("octave")
    octave = str(octave) if octave else None
    indexes: dict[str, list[dict]] = {}
    entries: dict[str, dict] = {}
    stack: list[str] = []
    direct: set[str] = set()
    for dep in spec["dependencies"]:
        name, _, version = dep.strip().partition("@")
        direct.add(name.lower())
        resolve(name.lower(), [("==", version)] if version else [], "spec")
    return {
        "lock_format": LOCK_FORMAT_VERSION,
        "octave": octave,
        "paths": spec["paths"],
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


def lock_is_current(
    lock: dict | None, env: dict, lock_fpath: str, wdir: str | None = None
) -> bool:
    """Whether a lock was resolved from the environment as it is now."""
    from calkit.environments import env_spec_hash, read_env_spec_hash

    if lock is None:
        return False
    octave = env.get("octave")
    if lock.get("octave") != (str(octave) if octave else None):
        return False
    recorded = read_env_spec_hash(lock_fpath, wdir=wdir)
    if recorded is None:
        return True
    return recorded == env_spec_hash(env_mip.get_spec_fpath(env, wdir))


def relock(env_name: str, env: dict, wdir: str | None = None) -> dict:
    """Resolve an environment's lock again, write it, and return it."""
    from calkit.environments import (
        env_spec_hash,
        get_env_lock_fpath,
        write_env_spec_hash,
    )

    spec_fpath = env_mip.get_spec_fpath(env, wdir)
    lock = create_lock(env, spec_fpath)
    lock_fpath = str(get_env_lock_fpath(env=env, env_name=env_name, wdir=wdir))
    env_mip.write_lock(lock, os.path.join(wdir or "", lock_fpath))
    write_env_spec_hash(lock_fpath, env_spec_hash(spec_fpath), wdir=wdir)
    return lock


def get_exe_version(exe_fpath: str) -> str | None:
    """Return the version of an Octave executable, from where it's
    installed if that says, else by asking it.
    """
    real_fpath = os.path.realpath(exe_fpath)
    # A conda environment records it
    prefix = os.path.dirname(os.path.dirname(real_fpath))
    for meta_fpath in glob.glob(
        os.path.join(prefix, "conda-meta", "octave-*.json")
    ):
        match = re.match(
            r"octave-(\d+\.\d+\.\d+)-", os.path.basename(meta_fpath)
        )
        if match:
            return match.group(1)
    # Homebrew, the macOS app, and the Windows installer put it in the path
    match = re.search(r"[Oo]ctave[-/](\d+\.\d+\.\d+)", real_fpath)
    if match:
        return match.group(1)
    try:
        out = subprocess.run(
            [exe_fpath, "--version"],
            capture_output=True,
            text=True,
            timeout=60,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(r"version (\d+\.\d+\.\d+)", out)
    return match.group(1) if match else None


def find_installs() -> dict[str, str]:
    """Find Octave installations, which can be off the PATH, as a mapping
    of version to executable, the one on the PATH first, then newest
    first.
    """
    exe = "octave-cli.exe" if sys.platform == "win32" else "octave-cli"
    candidates = [shutil.which("octave-cli"), shutil.which("octave")]
    patterns = [
        os.path.join(
            get_version_dir("*"), ".pixi", "envs", "default", "bin", exe
        )
    ]
    if sys.platform == "darwin":
        patterns += [
            "/Applications/Octave-*.app/Contents/Resources/usr/bin/" + exe,
            "/opt/homebrew/bin/" + exe,
            "/usr/local/bin/" + exe,
        ]
    elif sys.platform == "win32":
        program_files = os.environ.get("ProgramFiles", "C:\\Program Files")
        patterns.append(
            os.path.join(
                program_files, "GNU Octave", "Octave-*", "mingw64", "bin", exe
            )
        )
    else:
        patterns += ["/usr/bin/" + exe, "/usr/local/bin/" + exe]
    for pattern in patterns:
        candidates += sorted(glob.glob(pattern))
    found: dict[str, str] = {}
    for fpath in candidates:
        if not fpath or not os.path.isfile(fpath):
            continue
        version = get_exe_version(fpath)
        if version is not None and version not in found:
            found[version] = fpath
    items = list(found.items())
    rest = sorted(items[1:], key=lambda kv: parse_version(kv[0]), reverse=True)
    return dict(items[:1] + rest)


def find_exe(env: dict) -> str:
    """Find the Octave executable an environment runs with: one of its
    declared version, else the one on the PATH, else the newest.
    """
    installs = find_installs()
    declared = env.get("octave")
    if declared:
        for version, exe_fpath in installs.items():
            if version_matches(version, str(declared)):
                return exe_fpath
        raise ValueError(
            f"Octave {declared} isn't installed; {get_install_hint(str(declared))}"
        )
    if not installs:
        raise ValueError("Octave isn't installed")
    return next(iter(installs.values()))


def get_version_dir(version: str) -> str:
    """Return the directory an Octave version is installed in by Calkit."""
    return os.path.join(get_store_dir(), "versions", version)


def get_run_env_vars(exe_fpath: str) -> dict[str, str]:
    """Return the environment variables to run an Octave executable with,
    which for one in a conda environment are what activating it sets, since
    Octave crashes without them, and packages build with its compilers.
    """
    env_vars = os.environ.copy()
    prefix = os.path.dirname(os.path.dirname(os.path.realpath(exe_fpath)))
    if not os.path.isdir(os.path.join(prefix, "conda-meta")):
        return env_vars
    # What pixi said activating one Calkit installed sets
    activation_fpath = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(prefix))),
        ACTIVATION_FNAME,
    )
    try:
        with open(activation_fpath, encoding="utf-8") as f:
            env_vars.update(json.load(f))
    except (OSError, ValueError):
        env_vars["OCTAVE_HOME"] = prefix
    env_vars["PATH"] = os.pathsep.join(
        [os.path.join(prefix, "bin"), os.environ.get("PATH", "")]
    )
    return env_vars


def get_conda_platform() -> str | None:
    """Return this machine's conda platform, if conda-forge builds Octave
    for it.
    """
    system, machine = platform.system(), platform.machine().lower()
    if system == "Darwin":
        return "osx-arm64" if machine == "arm64" else "osx-64"
    if system == "Linux" and machine in ("x86_64", "amd64"):
        return "linux-64"
    if system == "Linux" and machine in ("aarch64", "arm64"):
        return "linux-aarch64"
    return None


def get_install_cmd(version: str) -> str | None:
    """Return the command that installs an Octave version into the store
    with pixi, or None where conda-forge doesn't build it.
    """
    if get_conda_platform() is None:
        return None
    manifest_fpath = os.path.join(get_version_dir(version), "pixi.toml")
    return f"pixi install --manifest-path {manifest_fpath}"


def get_install_hint(version: str) -> str:
    """Say how to install an Octave version."""
    if get_install_cmd(version) is not None:
        return "run 'calkit check env' in a terminal to install it"
    return f"install it from {WINDOWS_DOWNLOADS_URL}"


def install_version(version: str) -> bool:
    """Ask whether to install an Octave version into the store with pixi,
    and do it, returning whether it worked.
    """

    def get_build_env_vars(prefix: str, env_vars: dict) -> dict[str, str]:
        """Return what ``mkoctfile`` builds packages with, where
        conda-forge's Octave has it wrong: paths on the machine that built
        it, padded with NULs that cut commands short, and its compiler
        version's library directory.
        """
        mkoctfile = os.path.join(prefix, "bin", "mkoctfile")
        gcc_dirs = sorted(
            glob.glob(os.path.join(prefix, "lib", "gcc", "*", "*"))
        )
        fixed = {}
        for name in BUILD_VARS:
            proc = subprocess.run(
                [mkoctfile, "-p", name], capture_output=True, env=env_vars
            )
            if proc.returncode != 0:
                continue
            raw = proc.stdout.decode(errors="replace").strip()
            value = " ".join(raw.replace("\0", " ").split())
            value = re.sub(r"/\S*?/_?build_env(?=[/\s]|$)", prefix, value)
            if gcc_dirs:
                value = re.sub(
                    re.escape(prefix) + r"/lib/gcc/[^/\s]+/[^/\s]+",
                    gcc_dirs[-1],
                    value,
                )
            if name == "F77" and not os.path.isfile(value.split(" ")[0]):
                value = os.path.join(prefix, "bin", "gfortran")
            if value != raw:
                fixed[name] = value
        return fixed

    import calkit.install

    cmd = get_install_cmd(version)
    if cmd is None:
        print(f"  Install Octave {version} from {WINDOWS_DOWNLOADS_URL}")
        return False
    print(f"  {cmd}")
    try:
        answer = (
            input(f"Run this to install Octave {version}? [Y/n] ")
            .strip()
            .lower()
        )
    except EOFError:
        answer = "n"
    if answer not in ("", "y", "yes"):
        print("  Skipped.")
        return False
    if not calkit.install.add_installed_to_path("pixi"):
        print("Octave is installed with 'pixi', which is missing.")
        if not calkit.install.prompt_and_install("pixi", interactive=True):
            return False
    match = (
        f"=={version}" if len(parse_version(version)) >= 3 else f"{version}.*"
    )
    version_dir = get_version_dir(version)
    os.makedirs(version_dir, exist_ok=True)
    with open(os.path.join(version_dir, "pixi.toml"), "w") as f:
        f.write(
            "[workspace]\n"
            f'name = "octave-{version}"\n'
            'channels = ["conda-forge"]\n'
            f'platforms = ["{get_conda_platform()}"]\n\n'
            "[dependencies]\n"
            f'octave = "{match}"\n'
            + "".join(f'{c} = "*"\n' for c in COMPILERS)
        )
    manifest_fpath = os.path.join(version_dir, "pixi.toml")
    if subprocess.call(["pixi", "install", "--manifest-path", manifest_fpath]):
        return False
    # Saved, since asking pixi each run would be slow
    hook = subprocess.run(
        ["pixi", "shell-hook", "--json", "--manifest-path", manifest_fpath],
        capture_output=True,
        text=True,
    )
    if hook.returncode != 0:
        return False
    # Not those describing the shell pixi would start
    env_vars = {
        k: v
        for k, v in json.loads(hook.stdout)["environment_variables"].items()
        if k != "PATH"
        and not k.startswith(("PIXI_", "CONDA_ENV_SHLVL"))
        and k not in ("CONDA_SHLVL", "CONDA_DEFAULT_ENV")
    }
    prefix = os.path.join(version_dir, ".pixi", "envs", "default")
    env_vars |= get_build_env_vars(
        prefix,
        os.environ
        | env_vars
        | {
            "PATH": os.pathsep.join(
                [os.path.join(prefix, "bin"), os.environ.get("PATH", "")]
            )
        },
    )
    with open(os.path.join(version_dir, ACTIVATION_FNAME), "w") as f:
        json.dump(env_vars, f, indent=2, sort_keys=True)
    return True


def get_env_dir(lock: dict, version: str) -> str:
    """Return the directory a lock's packages are installed in for an
    Octave version, which builds those with compiled parts.
    """
    key = json.dumps(
        [
            version,
            platform.system(),
            platform.machine(),
            [(p["name"], p["sha256"]) for p in lock["packages"]],
        ]
    )
    digest = hashlib.sha256(key.encode()).hexdigest()[:16]
    return os.path.join(get_store_dir(), "envs", digest)


def download_package(entry: dict, verbose: bool = False) -> str:
    """Download a locked package's archive into the store, if it isn't
    there, checking its hash, and return its path.
    """
    import requests

    fpath = os.path.join(
        get_store_dir(), "downloads", f"{entry['sha256']}.tar.gz"
    )
    if os.path.isfile(fpath):
        return fpath
    if verbose:
        print(f"Downloading {entry['url']}", file=sys.stderr)
    resp = requests.get(entry["url"], timeout=300)
    resp.raise_for_status()
    if hashlib.sha256(resp.content).hexdigest() != entry["sha256"]:
        raise ValueError(
            f"Octave package {entry['name']} {entry['version']} downloaded "
            f"from {entry['url']} doesn't match its locked hash"
        )
    os.makedirs(os.path.dirname(fpath), exist_ok=True)
    tmp_fpath = f"{fpath}.{os.getpid()}.tmp"
    with open(tmp_fpath, "wb") as f:
        f.write(resp.content)
    os.replace(tmp_fpath, fpath)
    return fpath


def get_prelude(env_dir: str, names: list[str]) -> str:
    """Return Octave code that loads packages installed in a directory."""
    if not names:
        return ""
    list_fpath = os.path.join(env_dir, "octave_packages").replace("'", "''")
    loaded = ", ".join(f"'{n}'" for n in names)
    return f"pkg('local_list', '{list_fpath}'); pkg('load', {loaded}); "


def install_packages(
    lock: dict, exe_fpath: str, rebuild: bool = False, verbose: bool = False
) -> str:
    """Install a lock's packages for an Octave executable, if they aren't
    already, returning the directory they're in.
    """

    def quote(s: str) -> str:
        return "'" + s.replace("'", "''") + "'"

    version = get_exe_version(exe_fpath) or "unknown"
    env_dir = get_env_dir(lock, version)
    if rebuild:
        shutil.rmtree(env_dir, ignore_errors=True)
    if os.path.isfile(os.path.join(env_dir, COMPLETE_MARKER)):
        return env_dir
    if not lock["packages"]:
        os.makedirs(env_dir, exist_ok=True)
        open(os.path.join(env_dir, COMPLETE_MARKER), "w").close()
        return env_dir
    fpaths = [download_package(p, verbose=verbose) for p in lock["packages"]]
    shutil.rmtree(env_dir, ignore_errors=True)
    os.makedirs(env_dir)
    print(
        f"Installing Octave packages {', '.join(p['name'] for p in lock['packages'])}",
        file=sys.stderr,
    )
    code = (
        f"pkg('prefix', {quote(os.path.join(env_dir, 'share'))}, "
        f"{quote(os.path.join(env_dir, 'lib'))}); "
        f"pkg('local_list', {quote(os.path.join(env_dir, 'octave_packages'))}); "
        f"pkg('install', '-nodeps', '-local', "
        f"{', '.join(quote(f) for f in fpaths)});"
    )
    with tempfile.TemporaryDirectory() as tmp_dir:
        proc = subprocess.run(
            [exe_fpath, "--norc", "--no-history", "--quiet", "--eval", code],
            cwd=tmp_dir,
            env=get_run_env_vars(exe_fpath),
            stdout=None if verbose else subprocess.PIPE,
            stderr=None if verbose else subprocess.STDOUT,
            text=True,
            errors="replace",
        )
    if proc.returncode != 0:
        shutil.rmtree(env_dir, ignore_errors=True)
        # Where it failed is at the end, e.g., which package didn't build
        tail = "\n".join((proc.stdout or "").rstrip().splitlines()[-10:])
        raise RuntimeError(
            "Failed to install Octave packages"
            + (f":\n{tail}" if tail else "")
        )
    open(os.path.join(env_dir, COMPLETE_MARKER), "w").close()
    return env_dir


def check(
    env_name: str,
    env: dict,
    rebuild: bool = False,
    verbose: bool = False,
    wdir: str | None = None,
    interactive: bool = False,
) -> dict:
    """Make sure an environment is locked and its Octave and packages are
    here, offering to install its Octave version if ``interactive``.

    Returns the Octave executable, and the code and path entries to run
    with.
    """
    from calkit.environments import get_env_lock_fpath

    if not env.get("path"):
        raise ValueError("Octave environments need a 'path' to a spec")
    lock_fpath = os.path.join(
        wdir or "",
        str(get_env_lock_fpath(env=env, env_name=env_name, wdir=wdir)),
    )
    lock = read_lock(lock_fpath)
    if not lock_is_current(lock, env, lock_fpath, wdir=wdir):
        print(f"Locking Octave environment '{env_name}'", file=sys.stderr)
        lock = relock(env_name, env, wdir=wdir)
    assert lock is not None
    try:
        exe_fpath = find_exe(env)
    except ValueError:
        declared = env.get("octave")
        if not (interactive and declared and install_version(str(declared))):
            raise
        exe_fpath = find_exe(env)
    env_dir = install_packages(
        lock, exe_fpath, rebuild=rebuild, verbose=verbose
    )
    spec_dir = os.path.dirname(
        os.path.abspath(env_mip.get_spec_fpath(env, wdir))
    )
    return {
        "exe": exe_fpath,
        "prelude": get_prelude(
            env_dir, [p["name"] for p in lock["packages"] if p["direct"]]
        ),
        "paths": env_mip.expand_paths(lock.get("paths") or [], spec_dir),
    }


def run(
    found: dict, code: str, wdir: str | None = None, verbose: bool = False
) -> int:
    """Run Octave code in a checked environment, returning its status."""
    cmd = [
        found["exe"],
        "--norc",
        "--no-history",
        "--quiet",
        "--no-gui",
        "--eval",
        found["prelude"] + code,
    ]
    env_vars = get_run_env_vars(found["exe"])
    paths = found["paths"] + [
        p for p in env_vars.get("OCTAVE_PATH", "").split(os.pathsep) if p
    ]
    if paths:
        env_vars["OCTAVE_PATH"] = os.pathsep.join(paths)
    if verbose:
        print(f"Running command: {cmd}", file=sys.stderr)
    return subprocess.call(cmd, cwd=wdir, env=env_vars)
