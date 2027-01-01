"""What environments of every kind share."""

import fnmatch
import functools
import glob
import hashlib
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import toml
import yaml
from pydantic import BaseModel
from sqlitedict import SqliteDict

import calkit

if TYPE_CHECKING:
    from calkit.models.environments import SwitchOption

DOCKER_ARCHS = [
    "amd64",
    "arm64",
    "arm-v7",
    "arm-v6",
    "arm-v5",
    "ppc64le",
    "s390x",
    "386",
    "riscv64",
]
# Architectures Docker environments are locked for by default, so that
# moving a project between them doesn't invalidate every stage
DEFAULT_DOCKER_LOCK_ARCHS = ["amd64", "arm64"]
DEFAULT_PYTHON_VERSION = "3.14"
CONDA_VENV_ARCHS = [
    "osx-arm64",
    "osx-64",
    "linux-aarch64",
    "linux-ppc64le",
    "linux-64",
    "win-64",
]
# ``uv pip compile --python-platform`` targets for each uv-venv lock platform
UV_PLATFORM_TARGETS = {
    "osx-arm64": "aarch64-apple-darwin",
    "osx-64": "x86_64-apple-darwin",
    "linux-aarch64": "aarch64-unknown-linux-gnu",
    "linux-64": "x86_64-unknown-linux-gnu",
    "win-64": "x86_64-pc-windows-msvc",
}
# Which spec each venv and conda env's locks were resolved from
ENV_SPEC_HASHES_FPATH = os.path.join(".calkit", "env-spec-hashes.json")
ENV_CHECK_CACHE_TTL_SECONDS = 3600
# Scheduler environment keys that govern how a job is dispatched rather than
# what it computes. They are excluded from the environment lock file, so
# changing them does not invalidate cached results: pacing submissions to be
# polite to a shared queue must not force every simulation to rerun.
SCHEDULER_DISPATCH_ONLY_KEYS = {"max_concurrent_jobs", "osdf_dir"}
# Environment kinds with nothing to build or verify. Note this matches on
# ``kind``; the special ``_system`` environment is excluded by name instead,
# since names starting with an underscore are filtered out of the pipeline's
# environment list before we get here. ``system`` is not listed: checking one
# means writing its lock file, so it has to go through ``check_environment``.
# No kind is unconditionally uncheckable. A ``system`` env on another host
# comes close, but that depends on the env's host rather than its kind, and
# ``check_environment`` handles it: with nothing locked there is nothing to
# check, and locking a machine we can't observe is an error.
KINDS_NO_CHECK: list[str] = []

# Kinds whose check must not be cached. Caching exists to skip rebuilding
# something expensive, but checking a ``system`` env *is* reading the
# machine -- there is nothing to skip. Caching it means a locked property
# can change and be missed until the cache expires, which is precisely the
# drift ``lock`` exists to catch.
KINDS_NO_CACHE = ["system"]


def cacheable(env: dict) -> bool:
    """Whether an environment's check is worth remembering."""
    return env.get("kind") not in KINDS_NO_CACHE


# The kebab-case properties a ``system`` environment can lock, mapped onto
# the keys ``get_system_info`` returns
SYSTEM_LOCK_PROPERTIES = {
    prop: prop.replace("-", "_")
    for prop in [
        "os",
        "os-version",
        "platform",
        "machine",
        "processor",
        "hostname",
        "machine-id",
        "cpu-count",
        "memory-gb",
        "python-version",
        "calkit-python-version",
        "python-implementation",
        "git-version",
        "docker-version",
        "conda-version",
        "mamba-version",
        "uv-version",
        "pixi-version",
        "julia-version",
        "juliaup-version",
        "rscript-version",
        "brew-version",
    ]
}

# What each lockable property means, for the published documentation. Kept
# beside the table above so the two can be checked against each other; a
# property nobody can describe is one nobody can decide whether to lock.
SYSTEM_LOCK_PROPERTY_DESCRIPTIONS = {
    "os": "Operating system name, e.g., 'Linux' or 'Darwin'.",
    "os-version": "Operating system release, e.g., a kernel version.",
    "platform": "Full platform string, which folds in most of the above.",
    "machine": "Machine architecture, e.g., 'x86_64' or 'arm64'.",
    "processor": "Processor name, where the OS reports one.",
    "hostname": "The machine's name. Pins results to one specific host, "
    "but only by name: renaming the machine breaks the pin, and a machine "
    "elsewhere with the same name satisfies it. Prefer 'machine-id'.",
    "machine-id": "A stable identifier for the machine itself, read from "
    "the platform. Pins results to one specific machine, and unlike "
    "'hostname' survives renaming it. Declaring a 'machine_id' on the "
    "environment says where to run, not that results depend on it, so "
    "lock this to also keep results from mixing with another machine's.",
    "cpu-count": "Number of CPUs, which can change what a run produces "
    "where results depend on how work was divided.",
    "memory-gb": "Total memory in GB.",
    "python-version": "Version of the 'python' on PATH, which is what a "
    "system environment's stages run.",
    "calkit-python-version": "Version of the Python running Calkit.",
    "python-implementation": "Python implementation, e.g., 'CPython'.",
    "git-version": "Installed Git version.",
    "docker-version": "Installed Docker version.",
    "conda-version": "Installed Conda version.",
    "mamba-version": "Installed Mamba version.",
    "uv-version": "Installed uv version.",
    "pixi-version": "Installed Pixi version.",
    "julia-version": "Installed Julia version.",
    "juliaup-version": "Installed Juliaup version.",
    "rscript-version": "Installed Rscript version.",
    "brew-version": "Installed Homebrew version.",
}

# How precisely a property is worth recording. Total memory is reported as
# a bare division of bytes by 1024**3, so a machine describes itself as
# having 15.492069244384766 GB, and a firmware or kernel update that
# reserves a little more or less moves that without changing anything a
# result could depend on. Rounding it is the difference between pinning how
# much memory the machine has and pinning what it happened to report.
# A version is trimmed to its number in ``lock_value``. Everything else is
# recorded as given: a CPU count means exactly what it says.
SYSTEM_LOCK_PROPERTY_PRECISION = {"memory-gb": lambda v: round(float(v), 1)}


# A version is locked up to its patch part unless its property says
# otherwise, e.g., 'python-version-minor', or 'python-version-full' to keep
# a suffix too
VERSION_LOCK_PARTS = {"major": 1, "minor": 2, "patch": 3, "full": None}


def split_version_lock(prop: str) -> tuple[str, str]:
    """A property's source, and how much of it is locked if a version."""
    source, _, part = prop.rpartition("-")
    if source.endswith("-version") and part in VERSION_LOCK_PARTS:
        return source, part
    return prop, "patch"


def lock_value(prop: str, value: object) -> object:
    """A locked property as it's recorded and compared.

    A version is its number up to the patch part, e.g., '27.3.1' from
    'Docker version 27.3.1, build ce12230', since what a tool prints around
    it, like a build or where it's installed, can change while the version
    doesn't. Locked in full, it keeps a suffix attached to the number,
    e.g., '3.12.10rc1'. Comparing a lock recorded in full the same way keeps
    it matching.
    """
    if prop in SYSTEM_LOCK_PROPERTY_PRECISION:
        return SYSTEM_LOCK_PROPERTY_PRECISION[prop](value)
    source, part = split_version_lock(prop)
    if not source.endswith("-version"):
        return value
    version = calkit.extract_version(str(value), full=part == "full")
    if version is None:
        return value
    return ".".join(version.split(".")[: VERSION_LOCK_PARTS[part]])


# Properties only one platform can supply, since ``get_system_info`` collects
# package manager versions per OS. Locking one from another platform raises
# in ``get_system_lock_data`` rather than recording nothing.
SYSTEM_LOCK_PROPERTY_PLATFORMS = {"brew-version": "Darwin"}


def _as_posix_path(path: str) -> str:
    return Path(path).as_posix()


COMPOSITE_ENV_SEP = ":"
# Kinds that say *where* a stage runs rather than what it runs in, so they
# can wrap an inner runtime env as ``<outer>:<inner>``.
# Those that submit a stage as a job
SCHEDULER_KINDS = ("slurm", "pbs", "htcondor")
VALID_OUTER_ENV_KINDS = [*SCHEDULER_KINDS, "system"]
# A switch can be an outer env too, when every option it picks from is one
SWITCH_KIND = "switch"
# Kinds that run a command on this machine with the environmental variables
# they're given, so another environment's programs can be put on PATH for
# it with ``with``
COMPOSABLE_HOST_KINDS = [
    "bun",
    "conda",
    "julia",
    "npm",
    "pixi",
    "renv",
    "uv",
    "uv-venv",
    "venv",
]
# Kinds that add programs without an interpreter to compete with a host's
COMPOSABLE_GUEST_KINDS = ["texlive"]
# What Matplotlib's usetex needs from TeX beyond the basics, whatever font
# it's set to: the packages its preamble loads and the program it makes
# PNGs with
MATPLOTLIB_TEX_PACKAGES = [
    "cm-super",
    "dvipng",
    "geometry",
    "type1cm",
    "underscore",
]


def host_is_local(host: str | None) -> bool:
    """Whether ``host`` names the machine we're running on.

    Environments that name a host, i.e., machines and schedulers, are
    declarations of where the work belongs, not instructions to connect:
    when we're already on that machine there is nothing to reach out to.

    A machine reports itself as a bare name or a fully qualified one
    depending on how it's configured, and projects write it either way, so
    the two are matched across that difference. A domain is only dropped
    from one side at a time, so two different machines that share a short
    name under different domains stay distinct.
    """
    if not host or host == "localhost":
        return True
    current_host = socket.gethostname()
    current_fqdn = socket.getfqdn()
    if host in (current_host, current_fqdn):
        return True
    if "." not in host:
        # A bare env host matches this machine's short name, however this
        # machine happens to report itself.
        if host in (
            current_host.split(".")[0],
            current_fqdn.split(".")[0],
        ):
            return True
    elif "." not in current_fqdn:
        # A qualified env host can still name a machine that only knows its
        # own short name; there is no domain here to contradict it.
        if host.split(".")[0] in (current_host, current_fqdn):
            return True
    # Names are not the only way to write a machine down. A host given as
    # an IP address never matches a hostname, and a machine reached at one
    # address may call itself something else entirely -- so ask whether any
    # address this host resolves to is one of ours.
    return _resolves_to_this_machine(host)


@functools.lru_cache(maxsize=128)
def _host_addresses(host: str) -> tuple[tuple[int, str], ...]:
    """The addresses ``host`` resolves to, as (family, address) pairs."""
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_DGRAM)
    except (socket.gaierror, UnicodeError, OSError):
        return ()
    return tuple(
        {(family, sockaddr[0]) for family, _, _, _, sockaddr in infos}
    )


def _address_is_local(family: int, address: str) -> bool:
    """Whether an address belongs to an interface on this machine.

    Binding is the question itself rather than a proxy for it: an address
    can only be bound where it is actually configured, which is exactly
    what "this is my address" means. Reading interfaces directly would need
    a dependency and would still have to answer the same question.
    """
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as sock:
            sock.bind((address, 0))
        return True
    except OSError:
        return False


def _resolves_to_this_machine(host: str) -> bool:
    if any(
        _address_is_local(family, address)
        for family, address in _host_addresses(host)
    ):
        return True
    # A bare name can be one only mDNS knows, which is not in the resolver's
    # search list the way a DNS domain is -- so it resolves under '.local'
    # and nowhere else. This is the name macOS shows the user as theirs (in
    # Sharing, and from 'scutil --get LocalHostName'), so it is the name
    # they are most likely to write down, and it would otherwise be the one
    # name for this machine that fails to match it.
    if "." in host:
        return False
    return any(
        _address_is_local(family, address)
        for family, address in _host_addresses(host + ".local")
    )


def env_is_local(env: dict) -> bool:
    """Whether an environment's machine is the one we're running on.

    A declared ``machine_id`` is the answer when there is one: it is a
    stronger claim than a name, so a host that resolves here while the ID
    says otherwise is a machine that was rebuilt or a name that now points
    somewhere else -- both cases where running here would be wrong.

    That only holds while we can tell which machine this is. Where no ID
    can be read, a declared one can never match, and taking that as "not
    this machine" would send a user off to SSH into the box they are
    sitting at; the name is what's left to go on, so it decides.
    """
    declared = env.get("machine_id")
    if declared:
        declared = os.path.expandvars(declared)
    if declared:
        current = calkit.get_machine_id()
        if current is not None:
            return calkit.machine_ids_match(declared, current)
    return host_is_local(os.path.expandvars(env.get("host") or ""))


def get_julia_packages_dir() -> str:
    """Return the Julia packages directory for the current environment."""
    depot_env = os.getenv("JULIA_DEPOT_PATH", "")
    first_depot = depot_env.split(os.pathsep)[0].strip() if depot_env else ""
    if not first_depot:
        first_depot = os.path.join("~", ".julia")
    return os.path.join(os.path.expanduser(first_depot), "packages")


def _calc_dir_sig_shallow(path: str, max_depth: int = 1) -> str:
    """Calculate a lightweight signature by scanning only a few levels.

    This avoids deep recursive walks of large directories while still
    detecting practical state changes like added/removed packages or
    artifacts.
    """
    if not os.path.isdir(path):
        return ""
    try:
        root_stat = os.stat(path)
        latest_mtime = root_stat.st_mtime_ns
    except OSError:
        return ""
    entry_count = 0
    total_size = 0
    stack: list[tuple[str, int]] = [(path, 0)]
    while stack:
        current, depth = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    entry_count += 1
                    total_size += st.st_size
                    if st.st_mtime_ns > latest_mtime:
                        latest_mtime = st.st_mtime_ns
                    if depth < max_depth and entry.is_dir(
                        follow_symlinks=False
                    ):
                        stack.append((entry.path, depth + 1))
        except OSError:
            continue
    return f"{entry_count}-{total_size}-{latest_mtime}"


def calc_julia_depot_sig() -> str | None:
    """Calculate a cheap machine-state signature for Julia depot changes."""
    packages_dir = get_julia_packages_dir()
    depot_root = os.path.dirname(packages_dir)
    packages_sig = _calc_dir_sig_shallow(packages_dir, max_depth=1)
    artifacts_sig = _calc_dir_sig_shallow(
        os.path.join(depot_root, "artifacts"), max_depth=1
    )
    registries_sig = _calc_dir_sig_shallow(
        os.path.join(depot_root, "registries"), max_depth=1
    )
    if not any([packages_sig, artifacts_sig, registries_sig]):
        return None
    return "|".join([packages_sig, artifacts_sig, registries_sig])


def language_from_env(env: dict) -> str | None:
    kind = env.get("kind")
    if kind == "julia":
        return "julia"
    if kind == "renv":
        return "r"
    if kind in ("matlab", "matlab-docker", "octave"):
        return "matlab"
    if kind in ["conda", "pixi", "uv", "uv-venv", "venv"]:
        return "python"
    if kind == "docker" and "texlive" in env.get("image", "").lower():
        return "latex"
    if kind == "texlive":
        return "latex"
    return None


def _get_julia_version() -> str:
    """Detect the active Julia version.

    Returns
    -------
    str
        Julia version string (e.g., "1.10.1"). Defaults to "1.10" if
        detection fails.
    """
    try:
        result = subprocess.run(
            [calkit.julia.get_julia_exe(), "--version"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0:
            # Parse output like "julia version 1.10.1"
            output = result.stdout.strip()
            # Extract version number
            parts = output.split()
            for part in parts:
                # Check if this part looks like a version
                if part and part[0].isdigit():
                    # Return major.minor version
                    version_parts = part.split(".")
                    if len(version_parts) >= 2:
                        return f"{version_parts[0]}.{version_parts[1]}"
        return "1.10"
    except (subprocess.TimeoutExpired, FileNotFoundError, Exception):
        # If Julia is not available or detection fails, default to 1.10
        return "1.10"


def get_env_lock_dir(wdir: str | None = None) -> str:
    env_lock_dir = os.path.join(".calkit", "env-locks")
    if wdir is not None:
        env_lock_dir = os.path.join(wdir, env_lock_dir)
    return env_lock_dir


# What Calkit writes for the project that's meant to be committed, beside
# what DVC stages itself
STAGED_CALKIT_PATHS = [
    os.path.join(".calkit", "env-locks"),
    ENV_SPEC_HASHES_FPATH,
    os.path.join(".calkit", "stage-commands"),
    calkit.STAGE_RUNS_FPATH,
]


def stage_calkit_files(
    wdir: str | None = None, extra_paths: list[str] | None = None
) -> None:
    """Stage what Calkit has written to be committed, when autostaging.

    DVC stages ``dvc.lock``, which records hashes of, e.g., env locks and
    stage command files, so a commit of it without them leaves a clone
    without what its stages depend on. ``extra_paths`` are others Calkit
    wrote, relative to ``wdir`` like the rest.
    """
    import calkit.dvc
    import calkit.git
    from calkit.cli import warn

    if not calkit.dvc.autostage_enabled(wdir):
        return
    paths = [
        os.path.abspath(p)
        for p in [
            os.path.join(wdir or "", p)
            for p in STAGED_CALKIT_PATHS + (extra_paths or [])
        ]
        if os.path.exists(p)
    ]
    if not paths:
        return
    try:
        repo = calkit.git.get_repo(wdir)
        # A project that ignores one of these has chosen not to commit it,
        # and naming it to 'git add' would fail the whole call
        ignored = {os.path.abspath(p) for p in repo.ignored(*paths)}
        paths = [p for p in paths if p not in ignored]
        if paths:
            repo.git.add("-A", "--", *paths)
    except Exception as e:
        warn(f"Couldn't stage the files Calkit wrote: {e}")


def _conda_venv_platform() -> str:
    sys = platform.system().lower()
    mach = platform.machine().lower()
    if sys == "darwin":
        return "osx-arm64" if mach in ("arm64", "aarch64") else "osx-64"
    if sys == "linux":
        if mach in ("arm64", "aarch64"):
            return "linux-aarch64"
        elif mach in ("ppc64le",):
            return "linux-ppc64le"
        else:
            return "linux-64"
    if sys == "windows":
        return "win-64"
    # Fallback for unusual platforms
    return f"{sys}-{mach}"


def get_docker_arch() -> str:
    """Get Docker platform string (arch part only)."""
    mach = platform.machine().lower()
    # Map common platform.machine() outputs to Docker arch names
    if mach in ("x86_64", "amd64"):
        return "amd64"
    elif mach in ("aarch64", "arm64"):
        return "arm64"
    elif mach in ("armv7l", "armv7"):
        return "arm-v7"
    elif mach in ("armv6l", "armv6"):
        return "arm-v6"
    elif mach == "ppc64le":
        return "ppc64le"
    elif mach == "s390x":
        return "s390x"
    elif mach in ("i386", "i686"):
        return "386"
    elif mach == "riscv64":
        return "riscv64"
    # Fallback
    return mach


def get_docker_platform_arch(platform: str | None) -> str | None:
    """Return the lock architecture a Docker platform string pins, if any.

    ``platform`` is what an image is pulled and run as, e.g., 'linux/amd64'
    or 'linux/arm64/v8'. None means it pins nothing a lock is kept for,
    i.e., it's unset or isn't a Linux platform.
    """
    from calkit import docker as ck_docker

    if not platform:
        return None
    parts = platform.strip().lower().split("/")
    # Docker takes these as other names for the same architectures
    aliases = {"x86_64": "amd64", "x86-64": "amd64", "aarch64": "arm64"}
    if len(parts) > 1:
        parts[1] = aliases.get(parts[1], parts[1])
    # Docker takes arm64 alone to mean v8, and this machine's architecture
    # is named without it, so naming it mustn't give an image another lock
    if parts[1:] == ["arm64", "v8"]:
        parts = parts[:2]
    return ck_docker.platform_to_arch_name("/".join(parts))


def get_docker_lock_arch(env: dict) -> str:
    """Return the architecture a Docker environment's lock is kept for.

    An environment that pins a ``platform`` runs the same image on every
    machine, so it's locked for that platform's architecture wherever it's
    checked. One that doesn't runs, and is locked for, this machine's.
    """
    return get_docker_platform_arch(env.get("platform")) or get_docker_arch()


def get_all_conda_lock_fpaths(
    env_name: str,
    wdir: str | None = None,
    as_posix: bool = True,
) -> list[str]:
    """Return conda environment lock file paths for every supported
    architecture.
    """
    env_lock_dir = get_env_lock_dir(wdir=wdir)
    env_lock_dir = os.path.join(env_lock_dir, env_name)
    fpaths = [
        os.path.join(env_lock_dir, arch + ".yml") for arch in CONDA_VENV_ARCHS
    ]
    if as_posix:
        fpaths = [Path(p).as_posix() for p in fpaths]
    return fpaths


def get_all_venv_lock_fpaths(
    env_name: str,
    wdir: str | None = None,
    as_posix: bool = True,
) -> list[str]:
    """Return venv environment lock file paths for every supported
    architecture.
    """
    env_lock_dir = get_env_lock_dir(wdir=wdir)
    venv_dir = os.path.join(env_lock_dir, env_name)
    fpaths = [
        os.path.join(venv_dir, arch + ".txt") for arch in CONDA_VENV_ARCHS
    ]
    if as_posix:
        fpaths = [Path(p).as_posix() for p in fpaths]
    return fpaths


def _get_julia_manifest_fpath(
    env_dir: str, julia_version: str | None, wdir: str | None = None
) -> str:
    """Return the Manifest path for a Julia env, preferring versioned names.

    Julia 1.9+ writes ``Manifest-vMAJOR.MINOR.toml`` (e.g.
    ``Manifest-v1.11.toml``) alongside the default ``Manifest.toml``.
    We prefer the versioned file when it exists.
    """
    base_dir = env_dir or "."
    full_dir = os.path.join(wdir, base_dir) if wdir else base_dir
    if julia_version:
        parts = julia_version.split(".")
        if len(parts) >= 2:
            major_minor = f"{parts[0]}.{parts[1]}"
            versioned_name = f"Manifest-v{major_minor}.toml"
            if os.path.isfile(os.path.join(full_dir, versioned_name)):
                return os.path.join(base_dir, versioned_name)
    return os.path.join(base_dir, "Manifest.toml")


# The shell a system environment's setup commands run in. Setup is the only
# thing that uses it, and bash is the default because ``source`` is a
# bashism and sourcing a site setup script is the usual reason to have any.
SYSTEM_ENV_DEFAULT_SHELL = "bash"


def system_env_locks_anything(env: dict) -> bool:
    """Return whether a ``system`` environment has anything to lock.

    The machine properties under ``lock``, and a ``shell`` that isn't the
    default. Not ``default_setup``: the pipeline compiler merges that into
    the stage's command, so DVC already reruns the stage when it changes
    and a copy here would only add a second reason. The shell isn't in the
    command, so it stays.

    ``shell`` is compared by value rather than presence: writing
    ``shell: bash`` says exactly what leaving it out says, so it must not
    be what decides whether stages gain a dependency.
    """
    return bool(
        env.get("lock")
        or env.get("shell", SYSTEM_ENV_DEFAULT_SHELL)
        != SYSTEM_ENV_DEFAULT_SHELL
    )


def get_env_lock_fpath(
    env: dict,
    env_name: str,
    wdir: str | None = None,
    as_posix: bool = True,
    legacy: bool = False,
    for_dvc: bool = False,
) -> str | None:
    """Create the environment lock file path.

    If `for_dvc` is True, return the directory containing the lock file
    instead of the lock file itself for Docker, venv, and conda environments,
    which store a separate lock file for each platform/architecture.
    """
    env_lock_dir = get_env_lock_dir(wdir=wdir)
    env_kind = env.get("kind")
    lock_fpath = os.path.join(env_lock_dir, env_name)
    if env_kind == "docker":
        if legacy:
            lock_fpath += ".json"
        else:
            lock_fpath = os.path.join(
                env_lock_dir, env_name, get_docker_lock_arch(env) + ".json"
            )
            if for_dvc:
                lock_fpath = os.path.dirname(lock_fpath)
    elif env_kind == "uv":
        env_dir = os.path.dirname(env.get("path", ""))
        if env_dir:
            lock_fpath = os.path.join(env_dir, "uv.lock")
        else:
            lock_fpath = "uv.lock"
    elif env_kind == "pixi":
        env_dir = os.path.dirname(env.get("path") or "")
        if env_dir:
            lock_fpath = os.path.join(env_dir, "pixi.lock")
        else:
            lock_fpath = "pixi.lock"
    elif env_kind in ("npm", "bun"):
        from calkit.environments import javascript

        lock_fpath = os.path.normpath(javascript.get_lock_fpath(env))
    elif env_kind in ["venv", "uv-venv"]:
        if legacy:
            lock_fpath += ".txt"
        else:
            lock_fpath = os.path.join(
                env_lock_dir,
                env_name,
                _conda_venv_platform() + ".txt",
            )
            if for_dvc:
                lock_fpath = os.path.dirname(lock_fpath)
    elif env_kind == "conda":
        if legacy:
            lock_fpath += ".yml"
        else:
            lock_fpath = os.path.join(
                env_lock_dir,
                env_name,
                _conda_venv_platform() + ".yml",
            )
            if for_dvc:
                lock_fpath = os.path.dirname(lock_fpath)
    elif env_kind in (
        "apptainer",
        "matlab",
        "matlab-docker",
        "octave",
        "texlive",
    ):
        # A TeX Live lock covers every platform it was locked for, and an
        # Apptainer one is the same on all of them, so there's one
        lock_fpath += ".json"
    elif env_kind == "julia":
        env_path = env.get("path")
        if env_path is None:
            raise ValueError(
                "Julia environments require a path pointing to Project.toml"
            )
        env_fname = os.path.basename(env_path)
        if not env_fname == "Project.toml":
            raise ValueError(
                "Julia environments require a path pointing to Project.toml"
            )
        env_dir = os.path.dirname(env_path)
        lock_fpath = _get_julia_manifest_fpath(
            env_dir, env.get("julia"), wdir=wdir
        )
    elif env_kind == "renv":
        env_path = env.get("path")
        if env_path is None:
            raise ValueError(
                "renv environments require a path pointing to DESCRIPTION"
            )
        env_fname = os.path.basename(env_path)
        if not env_fname == "DESCRIPTION":
            raise ValueError(
                "renv environments require a path pointing to DESCRIPTION"
            )
        # Replace DESCRIPTION with renv.lock
        env_dir = os.path.dirname(env_path)
        lock_fpath = os.path.join(env_dir, "renv.lock")
    elif env_kind == "nix":
        env_path = env.get("path")
        if env_path is None:
            raise ValueError(
                "Nix environments require a path pointing to flake.nix"
            )
        env_fname = os.path.basename(env_path)
        if env_fname != "flake.nix":
            raise ValueError(
                "Nix environments require a path pointing to flake.nix"
            )
        # flake.lock is generated by ``nix flake lock`` next to flake.nix.
        env_dir = os.path.dirname(env_path)
        lock_fpath = os.path.join(env_dir, "flake.lock")
    elif env_kind == "system":
        # A system env's lock file records the machine properties it
        # declared it depends on, plus a ``shell`` that isn't the default.
        # Not ``default_setup``: that is compiled into each stage's
        # command. With neither there is nothing to depend on, so no lock
        # file and no DVC dep.
        if not system_env_locks_anything(env):
            return None
        # Written by ``write_system_env_lock`` during environment checks, and
        # referenced as a DVC dep by stage compilation. Note this is the file
        # itself even when ``for_dvc``: there's exactly one of them, so
        # there's no reason to make a stage depend on the whole directory.
        lock_fpath = os.path.join(env_lock_dir, env_name, "info.json")
    elif env_kind == SWITCH_KIND:
        # The definitions file, written when the pipeline is compiled, sits
        # beside the machine lock a switch with 'lock' records
        lock_fpath = os.path.join(env_lock_dir, env_name, "switch.json")
        if for_dvc:
            lock_fpath = os.path.dirname(lock_fpath)
    elif env_kind in SCHEDULER_KINDS:
        # Job-scheduler envs have no external dependency manifest, so the
        # "lock" is just a JSON dump of the env config. The file is
        # written by ``write_scheduler_env_lock`` during environment
        # checks (e.g., ``calkit check env``) and stage compilation
        # references it as a DVC dep so changes invalidate cached runs.
        lock_fpath = os.path.join(env_lock_dir, env_name, "info.json")
        if for_dvc:
            lock_fpath = os.path.dirname(lock_fpath)
    else:
        return
    if as_posix:
        lock_fpath = Path(lock_fpath).as_posix()
    return lock_fpath


def write_scheduler_env_lock(
    env_name: str,
    env: dict,
    wdir: str | None = None,
) -> str | None:
    """Write a JSON lock file for a job scheduler environment.

    The lock file simply contains a deterministic JSON dump of the env
    config so DVC can use it as a stage dependency: when the env's
    ``default_options``, ``default_setup``, ``host``, etc. change, the
    lock file changes and any stage that depends on it is invalidated.
    Keys in ``SCHEDULER_DISPATCH_ONLY_KEYS`` are left out, since they change
    only when a job is submitted, not what it computes.

    Parameters
    ----------
    env_name : str
        Environment name as it appears in ``calkit.yaml``.
    env : dict
        Environment configuration dict.
    wdir : str | None
        Working directory; defaults to the current process cwd.

    Returns
    -------
    str | None
        The lock file path, already prefixed with ``wdir`` if provided, or
        ``None`` if the env kind has no scheduler lock file.
    """
    if env.get("kind") not in SCHEDULER_KINDS:
        return None
    # Already prefixed with wdir, so it must not be joined with it again
    lock_fpath = get_env_lock_fpath(
        env=env, env_name=env_name, wdir=wdir, as_posix=True
    )
    if lock_fpath is None:
        return None
    parent = os.path.dirname(lock_fpath)
    if parent:
        os.makedirs(parent, exist_ok=True)
    lock_data = {
        k: v for k, v in env.items() if k not in SCHEDULER_DISPATCH_ONLY_KEYS
    }
    # Record when the scheduler is mocked so switching between a mocked run
    # (executed locally) and a real scheduler run changes the lock file and
    # invalidates the cached result
    from calkit.cli.scheduler import _mock_enabled

    if _mock_enabled():
        lock_data["mocked"] = True
    content = json.dumps(lock_data, indent=2, sort_keys=True) + "\n"
    if os.path.isfile(lock_fpath):
        with open(lock_fpath, "r") as f:
            existing = f.read()
        if existing == content:
            return lock_fpath
    # newline="\n" so the file is byte-identical on every platform.
    # Unlike a system env's lock, this one is a dump of the env config
    # rather than of the machine, so its content is the same
    # everywhere -- and it is written wherever the check runs, not
    # where the scheduler lives, so text mode would let a Windows
    # collaborator flip it to CRLF and back for everyone else.
    with open(lock_fpath, "w", newline="\n") as f:
        f.write(content)
    return lock_fpath


def env_can_be_outer(env_name: str, envs: dict) -> bool:
    """Whether an env says where to run, so it can wrap an inner env."""
    kind = (envs.get(env_name) or {}).get("kind")
    if kind == SWITCH_KIND:
        return switch_is_outer(env_name, envs)
    return kind in VALID_OUTER_ENV_KINDS


def get_guest_envs(
    env_name: str, env: dict, envs: dict
) -> list[tuple[str, dict]]:
    """Return the environments composed into one with ``with``, in order.

    Raises ``ValueError`` if the environment's kind can't have others
    composed into it, or one it names doesn't exist or can't be composed.
    """
    names = env.get("with")
    if not names:
        return []
    if not isinstance(names, list) or not all(
        isinstance(n, str) for n in names
    ):
        raise ValueError(
            f"Environment '{env_name}' has 'with: {names}'; write it as a "
            "list of environment names"
        )
    kind = env.get("kind")
    if kind not in COMPOSABLE_HOST_KINDS:
        raise ValueError(
            f"Environment '{env_name}' is of kind '{kind}', which can't have "
            "others composed into it with 'with'; only "
            f"{', '.join(COMPOSABLE_HOST_KINDS)} environments can"
        )
    guests = []
    for name in dict.fromkeys(names):
        guest = envs.get(name)
        if guest is None:
            raise ValueError(
                f"Environment '{env_name}' has '{name}' in 'with', which "
                "isn't defined"
            )
        if guest.get("kind") not in COMPOSABLE_GUEST_KINDS:
            raise ValueError(
                f"Environment '{env_name}' has '{name}' in 'with', which is "
                f"of kind '{guest.get('kind')}'; only "
                f"{', '.join(COMPOSABLE_GUEST_KINDS)} environments can be "
                "composed into another"
            )
        if guest.get("with"):
            raise ValueError(
                f"Environment '{name}' is composed into '{env_name}', so it "
                "can't have a 'with' of its own"
            )
        guests.append((name, guest))
    # Each sets the fonts fontconfig finds, which only one can do
    if sum(g["kind"] == "texlive" for _, g in guests) > 1:
        raise ValueError(
            f"Environment '{env_name}' has more than one TeX Live "
            "environment in 'with'; put their packages in one"
        )
    return guests


def add_host_tex_packages(
    env_name: str, env: dict, guest_name: str, guest: dict
) -> list[str]:
    """Add what the programs in an environment need from a TeX Live one
    composed into it to the TeX Live environment's lock, and return the
    packages added.

    Those programs only write their TeX when they run, so it can't be read
    beforehand like a document's. Matplotlib's needs are mostly the same
    whatever a script does, so they're added if the host's spec or lock
    names it. The guest must be locked already.
    """
    from calkit.environments import texlive

    fpaths = [env.get("path"), get_env_lock_fpath(env, env_name)]
    uses_matplotlib = False
    for fpath in fpaths:
        if not fpath or not os.path.isfile(fpath):
            continue
        with open(fpath, encoding="utf-8", errors="replace") as f:
            # Not matplotlib-inline, which Jupyter kernels bring along
            if re.search(
                r"(?<![\w.-])matplotlib(-base)?(?![\w.]|-[a-z])", f.read()
            ):
                uses_matplotlib = True
                break
    if not uses_matplotlib:
        return []
    lock = texlive.read_lock(texlive.get_lock_fpath(guest_name, guest)) or {}
    if all(p in lock.get("packages", {}) for p in MATPLOTLIB_TEX_PACKAGES):
        return []
    added = texlive.add_packages(guest_name, guest, MATPLOTLIB_TEX_PACKAGES)
    if added:
        print(
            f"Added Matplotlib's usetex packages to TeX Live environment "
            f"'{guest_name}': {', '.join(added)}",
            file=sys.stderr,
        )
    return added


def get_composed_env_vars(
    env_name: str,
    env: dict,
    envs: dict,
    keep: list[str] | None = None,
    verbose: bool = False,
    env_vars: dict | None = None,
) -> dict | None:
    """Return the environmental variables an environment's commands get
    with the environments in its ``with`` composed in, or None if it has
    none. Those named in ``keep``, e.g., the project's own, keep their
    values.

    These are ``env_vars``, by default this process's, with each composed
    in. Each is checked first, which is fast once it's ready. Fontconfig is
    pointed at the system's fonts as well as the TeX Live environment's,
    and Matplotlib, which keys its TeX output and font list caches by
    neither the TeX nor the fonts it found, gets a config directory of its
    own, both kept in a folder for the host and its guests.
    """
    from xml.sax.saxutils import escape

    from calkit.environments import texlive

    if env.get("kind") == SWITCH_KIND:
        picked = resolve_switch(env_name, envs)
        if picked is None:
            return None
        env_name, env = picked, get_env(picked, envs) or {}
    guests = get_guest_envs(env_name, env, envs)
    if not guests:
        return None
    env_vars = dict(os.environ if env_vars is None else env_vars)
    view_dirs = []
    for name, guest in guests:
        try:
            view_dir = texlive.check(name, guest, verbose=verbose)
            if add_host_tex_packages(env_name, env, name, guest):
                view_dir = texlive.check(name, guest, verbose=verbose)
        except (ValueError, RuntimeError, OSError) as e:
            raise RuntimeError(f"Environment '{name}': {e}") from e
        env_vars = texlive.get_run_env_vars(view_dir, env_vars=env_vars)
        view_dirs.append(view_dir)
    # The system's fontconfig configuration, which the host's programs would
    # read without one of the guest's, wherever this machine keeps it
    calkit_dir = os.path.join(calkit.get_user_home(), ".calkit")
    prior = os.environ.get("FONTCONFIG_FILE", "")
    if prior and not os.path.abspath(prior).startswith(calkit_dir):
        system_confs = [prior]
    else:
        prefixes = ["/", "/opt/homebrew", "/usr/local"]
        if os.environ.get("CONDA_PREFIX"):
            prefixes.append(os.environ["CONDA_PREFIX"])
        if env.get("kind") == "conda" and env.get("prefix"):
            prefixes.append(os.path.abspath(env["prefix"]))
        if env.get("kind") == "pixi" and env.get("path"):
            prefixes.append(
                os.path.join(
                    os.path.dirname(os.path.abspath(env["path"])),
                    ".pixi",
                    "envs",
                    env.get("name") or "default",
                )
            )
        system_confs = [
            os.path.join(p, "etc", "fonts", "fonts.conf") for p in prefixes
        ]
    key = hashlib.sha256(
        "\n".join(
            [os.path.abspath(env.get("path", env_name))]
            + system_confs
            + view_dirs
        ).encode()
    ).hexdigest()[:16]
    composed_dir = os.path.join(calkit_dir, "composed", key)
    fonts_conf_fpath = os.path.join(composed_dir, "fonts.conf")
    if not os.path.isfile(fonts_conf_fpath):
        includes = system_confs + [env_vars["FONTCONFIG_FILE"]]
        os.makedirs(composed_dir, exist_ok=True)
        tmp_fpath = f"{fonts_conf_fpath}.{os.getpid()}.tmp"
        with open(tmp_fpath, "w", newline="\n") as f:
            f.write(
                "\n".join(
                    [
                        '<?xml version="1.0"?>',
                        '<!DOCTYPE fontconfig SYSTEM "fonts.dtd">',
                        "<fontconfig>",
                        *(
                            '  <include ignore_missing="yes">'
                            f"{escape(c.replace(os.sep, '/'))}</include>"
                            for c in includes
                        ),
                        "</fontconfig>",
                    ]
                )
                + "\n"
            )
        os.replace(tmp_fpath, fonts_conf_fpath)
    env_vars["FONTCONFIG_FILE"] = fonts_conf_fpath
    env_vars["MPLCONFIGDIR"] = os.path.join(composed_dir, "matplotlib")
    for name in keep or []:
        if name in os.environ:
            env_vars[name] = os.environ[name]
    return env_vars


def get_uv_extras(env: dict) -> list[str]:
    """Get the extras of a uv environment to install on this machine.

    One given with ``when`` is included only where all of its conditions
    hold.
    """
    from pydantic import ValidationError

    from calkit.models.environments import UvExtra

    extras = []
    for extra in env.get("extras") or []:
        if isinstance(extra, str):
            extras.append(extra)
            continue
        try:
            uv_extra = UvExtra.model_validate(extra)
        except ValidationError as e:
            raise ValueError(f"Extra {extra!r} is invalid: {e}") from None
        if all(check_condition(c) for c in uv_extra.when):
            extras.append(uv_extra.name)
    return extras


def get_env(name: str, envs: dict) -> dict | None:
    """An environment by name, including one a switch defines in place.

    A switch's option written as a definition rather than a name is named
    after the switch and its position, e.g., 'cluster.2', so it can be
    picked, locked and run like any other.
    """
    if name in envs:
        env: dict | None = envs[name]
        return env
    switch_name, _, position = name.rpartition(".")
    switch = envs.get(switch_name)
    if (
        not isinstance(switch, dict)
        or switch.get("kind") != SWITCH_KIND
        or not position.isdigit()
    ):
        return None
    options = switch.get("switch") or []
    if not 1 <= int(position) <= len(options):
        return None
    option = options[int(position) - 1]
    use = option.get("use") if isinstance(option, dict) else None
    return use if isinstance(use, dict) else None


def get_switch_options(env_name: str, envs: dict) -> list[str]:
    """The environments a switch picks from, in the order written.

    Raises ``ValueError`` for an option that isn't defined, is another
    switch, or mixes machines with runtimes.
    """
    options: list[str] = []
    for n, option_model in enumerate(_load_switch(env_name, envs), start=1):
        if isinstance(option_model.use, str):
            option = option_model.use
        else:
            option = f"{env_name}.{n}"
            if option in envs:
                raise ValueError(
                    f"Switch environment '{env_name}' defines option {n} "
                    f"in place, which is named '{option}', but an "
                    "environment already has that name"
                )
        option_env = get_env(option, envs)
        if option_env is None and option == "_system":
            raise ValueError(
                f"Switch environment '{env_name}' uses '_system'; to pick "
                "this machine as it is, define an environment with "
                "'kind: system' and use that"
            )
        if option_env is None:
            raise ValueError(
                f"Switch environment '{env_name}' uses '{option}', which is "
                "not defined in environments"
            )
        if option_env.get("kind") == SWITCH_KIND:
            raise ValueError(
                f"Switch environment '{env_name}' uses '{option}', which is "
                "another switch; name the environments it picks from instead"
            )
        if option not in options:
            options.append(option)
    machines = [
        o
        for o in options
        if (get_env(o, envs) or {}).get("kind") in VALID_OUTER_ENV_KINDS
    ]
    if machines and len(machines) != len(options):
        runtimes = [o for o in options if o not in machines]
        raise ValueError(
            f"Switch environment '{env_name}' picks from machines "
            f"({', '.join(machines)}) and runtimes ({', '.join(runtimes)}); "
            "its options must all be one or the other"
        )
    return options


def switch_is_outer(env_name: str, envs: dict) -> bool:
    """Whether a switch picks a machine, so it can wrap an inner env."""
    options = get_switch_options(env_name, envs)
    first = get_env(options[0], envs) if options else None
    return (first or {}).get("kind") in VALID_OUTER_ENV_KINDS


def _load_switch(env_name: str, envs: dict) -> list["SwitchOption"]:
    """A switch's options, validated."""
    from pydantic import ValidationError

    from calkit.models.environments import SwitchEnvironment

    try:
        return SwitchEnvironment.model_validate(envs.get(env_name)).switch
    except ValidationError as e:
        raise ValueError(
            f"Switch environment '{env_name}' is invalid: {e}"
        ) from None


# Each hostname's qualified name, looked up once per process
_FQDNS: dict[str, str] = {}


def check_condition(condition: object) -> bool:
    """Check whether a switch condition, e.g., ``os_is: linux``, holds on
    this machine.
    """
    from calkit.models.environments import (
        AppExistsCondition,
        EnvVarEqualsCondition,
        EnvVarExistsCondition,
        EnvVarSetCondition,
        GpuArchIsCondition,
        GpuNameMatchesCondition,
        GpuVendorIsCondition,
        HostnameMatchesCondition,
        MachineIdEqualsCondition,
        OsIsCondition,
    )

    def any_of(value: str | list) -> list:
        return value if isinstance(value, list) else [value]

    if isinstance(condition, AppExistsCondition):
        return any(
            shutil.which(a) is not None for a in any_of(condition.app_exists)
        )
    if isinstance(condition, EnvVarSetCondition):
        return any(n in os.environ for n in any_of(condition.env_var_set))
    if isinstance(condition, EnvVarExistsCondition):
        return any(n in os.environ for n in any_of(condition.env_var_exists))
    if isinstance(condition, EnvVarEqualsCondition):
        settings = [s.split("=", 1) for s in any_of(condition.env_var_equals)]
        return any(os.environ.get(n) == v for n, v in settings)
    if isinstance(condition, HostnameMatchesCondition):
        patterns = [p.lower() for p in any_of(condition.hostname_matches)]
        hostname = socket.gethostname().lower()
        if any(fnmatch.fnmatchcase(hostname, p) for p in patterns):
            return True
        # Cluster nodes often report a short name, so the qualified one
        # is tried too, which can take a slow reverse DNS lookup
        if hostname not in _FQDNS:
            _FQDNS[hostname] = socket.getfqdn().lower()
        return any(fnmatch.fnmatchcase(_FQDNS[hostname], p) for p in patterns)
    if isinstance(condition, OsIsCondition):
        names = {"Linux": "linux", "Darwin": "macos", "Windows": "windows"}
        return names.get(platform.system()) in any_of(condition.os_is)
    if isinstance(condition, MachineIdEqualsCondition):
        here = calkit.get_machine_id()
        return any(
            calkit.machine_ids_match(here, m)
            for m in any_of(condition.machine_id_equals)
        )
    # A GPU condition holds when any one of the machine's GPUs meets it
    if isinstance(condition, GpuVendorIsCondition):
        vendors = any_of(condition.gpu_vendor_is)
        return any(g.get("vendor") in vendors for g in calkit.core.get_gpus())
    if isinstance(condition, GpuArchIsCondition):
        archs = [a.lower() for a in any_of(condition.gpu_arch_is)]
        return any(
            str(g.get("arch") or "").lower() in archs
            for g in calkit.core.get_gpus()
        )
    if isinstance(condition, GpuNameMatchesCondition):
        patterns = [p.lower() for p in any_of(condition.gpu_name_matches)]
        return any(
            fnmatch.fnmatchcase(str(g.get("name") or "").lower(), p)
            for g in calkit.core.get_gpus()
            for p in patterns
        )
    raise TypeError(f"Unknown switch condition: {condition!r}")


def resolve_switch(env_name: str, envs: dict) -> str | None:
    """The environment a switch picks on this machine, or None."""
    get_switch_options(env_name, envs)
    for n, option in enumerate(_load_switch(env_name, envs), start=1):
        if option.when is None or all(check_condition(c) for c in option.when):
            if isinstance(option.use, str):
                return option.use
            return f"{env_name}.{n}"
    return None


def describe_switch_no_match(env_name: str, env: dict) -> str:
    """Say that no option of a switch applies here, and what here is."""
    props = calkit.get_machine_properties()
    here = ", ".join(
        f"{k}={props.get(k)!r}" for k in ("hostname", "os", "machine")
    )
    conditions = [
        " and ".join(
            f"{k}: {v}" for c in o.get("when") or [] for k, v in c.items()
        )
        for o in env.get("switch") or []
    ]
    return (
        f"Switch environment '{env_name}' picks no environment on this "
        f"machine ({here}); none of these hold: " + "; ".join(conditions)
    )


def switch_machine_lock_env(env: dict) -> dict:
    """A switch's machine lock, as the system env whose lock it is."""
    return {
        "kind": "system",
        "lock": env.get("lock") or [],
        "relock": env.get("relock", "manual"),
    }


def picked_machine_info(
    env_name: str, env: dict, ck_info: dict, lock: list[str] | None = None
) -> dict | None:
    """The properties of the machine an env runs on, or None for this one."""
    if env.get("kind") == SWITCH_KIND:
        raise ValueError(f"'{env_name}' is a switch, not a machine")
    if not runs_elsewhere(env):
        return None
    import calkit.workspace as workspace

    ws = workspace.Workspace.from_env(
        env=env, env_name=env_name, ck_info=ck_info
    )
    info = workspace.remote_system_info(ws, apps=lock_app_names(lock))
    workspace.verify_machine_id(ws, info)
    return info


def write_switch_env_lock(
    env_name: str,
    envs: dict,
    wdir: str | None = None,
    relocked: list[str] | None = None,
) -> str:
    """Write a switch's definition, and its options', for stages to depend on.

    The same on every machine: it records what the switch could pick, not
    what it picked here. Spec files, inputs and lock files of the options
    are recorded by checksum, so changing one reruns the stages using the
    switch.

    So are options' machine locks, except one first written after the
    switch's lock, since that only means a machine took up its option,
    which results don't depend on. ``relocked`` are options whose machine
    locks were just rewritten, which are recorded from then on.
    """

    def file_md5(fpath: str) -> str:
        # Git may check a file out with CRLF on Windows and LF elsewhere
        with open(fpath, "rb") as f:
            return hashlib.md5(f.read().replace(b"\r\n", b"\n")).hexdigest()

    def content_md5(fpath: str) -> str:
        """Hash a file or directory, with line endings normalized."""
        # Named so a reader knows what to check it with
        if os.path.isdir(fpath):
            parts = [
                f"{Path(os.path.relpath(f, fpath)).as_posix()}:" + file_md5(f)
                for f in sorted(
                    os.path.join(root, name)
                    for root, _, names in os.walk(fpath)
                    for name in names
                )
            ]
            return "md5:" + hashlib.md5("\n".join(parts).encode()).hexdigest()
        return "md5:" + file_md5(fpath)

    options = get_switch_options(env_name, envs)
    env = envs[env_name]
    specs = {}
    locks = {}
    machine_locks = {}
    for option in options:
        option_env = get_env(option, envs) or {}
        if option_env.get("kind") == "system":
            machine_lock = get_env_lock_fpath(
                env=option_env, env_name=option, wdir=wdir, as_posix=True
            )
            if machine_lock is not None and os.path.isfile(machine_lock):
                machine_locks[option] = content_md5(machine_lock)
        paths = get_env_input_paths(option_env, option)
        if option_env.get("path"):
            paths = [option_env["path"]] + paths
        for path in paths:
            full = os.path.join(wdir, path) if wdir else path
            if os.path.isfile(full):
                specs[Path(path).as_posix()] = content_md5(full)
        # Locks resolved from a spec, which are the same everywhere
        if option_env.get("kind") not in (
            "bun",
            "conda",
            "julia",
            "matlab",
            "nix",
            "npm",
            "octave",
            "pixi",
            "renv",
            "texlive",
            "uv",
            "uv-venv",
            "venv",
        ):
            continue
        lock_fpath = get_env_lock_fpath(
            env=option_env, env_name=option, as_posix=True, for_dvc=True
        )
        if lock_fpath is not None:
            full = os.path.join(wdir, lock_fpath) if wdir else lock_fpath
            if os.path.exists(full):
                locks[option] = content_md5(full)
    lock_data = {
        # An option defined in place is recorded with the others, by name
        "switch": [
            {**o, "use": f"{env_name}.{n}"}
            if isinstance(o.get("use"), dict)
            else o
            for n, o in enumerate(env["switch"], start=1)
        ],
        "lock": env.get("lock") or [],
        "options": {
            o: {
                k: v
                for k, v in (get_env(o, envs) or {}).items()
                if k not in SCHEDULER_DISPATCH_ONLY_KEYS
            }
            for o in options
        },
        "specs": specs,
    }
    if locks:
        lock_data["locks"] = locks
    from calkit.cli.scheduler import _mock_enabled

    if _mock_enabled() and any(
        (get_env(o, envs) or {}).get("kind") in SCHEDULER_KINDS
        for o in options
    ):
        lock_data["mocked"] = True
    lock_dir = os.path.join(get_env_lock_dir(wdir=wdir), env_name)
    lock_fpath = Path(os.path.join(lock_dir, "switch.json")).as_posix()
    try:
        with open(lock_fpath) as f:
            existing = json.load(f)
    except (OSError, json.JSONDecodeError):
        existing = None
    # Every machine lock there is when the definition changes, which reruns
    # the switch's stages anyway, and otherwise the ones already recorded
    tracked = set(machine_locks)
    if isinstance(existing, dict):
        recorded = existing.pop("machine_locks", {})
        if existing == json.loads(json.dumps(lock_data)):
            tracked = set(recorded) | set(relocked or [])
    machine_locks = {o: v for o, v in machine_locks.items() if o in tracked}
    if machine_locks:
        lock_data["machine_locks"] = machine_locks
    os.makedirs(lock_dir, exist_ok=True)
    content = json.dumps(lock_data, indent=2, sort_keys=True) + "\n"
    if os.path.isfile(lock_fpath):
        with open(lock_fpath) as f:
            if f.read() == content:
                return lock_fpath
    with open(lock_fpath, "w", newline="\n") as f:
        f.write(content)
    return lock_fpath


def merge_setup_commands(
    env_setup: list[str] | None,
    stage_setup: list[str] | None,
    mode: str = "replace",
) -> list[str]:
    """Combine an environment's default setup commands with a stage's.

    ``replace`` (the default) uses the environment's only when the stage
    names none of its own; ``merge`` runs the environment's first, then the
    stage's; ``ignore`` never runs the environment's.

    The one implementation of the rule. A system env's stages have this
    resolved when the pipeline is compiled, so the merged list ends up in
    the stage's command; a scheduler env's is resolved by ``calkit
    scheduler batch`` when the job script is written, which is the last
    moment before that kind of stage runs.
    """
    stage_cmds = [c for c in (stage_setup or []) if c.strip()]
    env_cmds = [c for c in (env_setup or []) if c.strip()]
    if mode == "merge":
        return env_cmds + stage_cmds
    if mode == "replace" and not stage_cmds:
        return env_cmds
    return stage_cmds


# Warned once per process, not once per reader: compiling a pipeline reads
# an environment's inputs several times -- the DVC dep list, the
# environment check, the run itself -- and a project is only asked to
# rename the key once.
_warned_deprecated_deps_key = False


def get_env_input_paths(env: dict, env_name: str | None = None) -> list[str]:
    """Read the files an environment declares it depends on.

    Written as ``inputs``, and also accepted as ``deps``, which is the name
    this was published under on Docker environments. Extra keys on an
    environment are ignored rather than refused, so a project still
    spelling it the old way would otherwise have its files go silently
    untracked---which is the one failure the field exists to prevent.
    Setting both is refused rather than resolved one way, since it is the
    same list written twice in two places that can drift apart.

    This is the only reader of either spelling, so the alias lives in one
    place: the models accept it through ``AliasChoices``, and everything
    reading a raw environment dict comes through here.
    """
    global _warned_deprecated_deps_key
    inputs = env.get("inputs")
    deps = env.get("deps")
    if inputs is not None and deps is not None:
        where = f" on environment '{env_name}'" if env_name else ""
        raise ValueError(
            f"Both 'inputs' and 'deps' are set{where}; 'deps' is the old "
            "name for the same key, so merge them into 'inputs'"
        )
    if deps is not None and not _warned_deprecated_deps_key:
        from calkit.cli import warn

        _warned_deprecated_deps_key = True
        # Written for whoever has to act on it rather than raised as a
        # UserWarning, whose file-and-line formatting reads as a defect in
        # Calkit instead of a line to change in their own project
        where = f" on environment '{env_name}'" if env_name else ""
        warn(
            f"The 'deps' key{where} is deprecated; rename it to 'inputs', "
            "which is what it's called now that scheduler and system "
            "environments take one too"
        )
    # Env-var inputs are read by get_env_input_env_vars instead
    paths = [
        p
        for p in (inputs if inputs is not None else deps or [])
        if isinstance(p, str)
    ]
    # Checked here rather than only on the models: every production caller
    # reads a raw environment dict, so a model annotation alone would let
    # '../outside.sh' through to DVC. Docker's list is exempt because it
    # is the long-published 'deps' under a new name, and tightening it
    # would retroactively invalidate existing projects.
    if env.get("kind") != "docker":
        from calkit.provenance import check_project_path

        for path in paths:
            problem = check_project_path(path)
            if problem:
                where = f" on environment '{env_name}'" if env_name else ""
                raise ValueError(f"Environment input{where}: {problem}")
    return paths


def get_env_input_env_vars(env: dict) -> list[str]:
    """Names of the env vars an environment declares as inputs."""
    return [
        i["name"]
        for i in env.get("inputs") or env.get("deps") or []
        if isinstance(i, dict) and i.get("kind") == "env-var"
    ]


def resolve_env_var(
    name: str, ck_info: dict, wdir: str | None = None
) -> str | None:
    """An env var's value as a run would see it, or None if it's unset.

    The project's own ``env_vars`` win, then the environment, then ``.env``,
    which is the order ``calkit run`` applies them in.
    """
    import dotenv

    project = ck_info.get("env_vars") or {}
    if name in project:
        return str(project[name])
    if name in os.environ:
        return os.environ[name]
    dotenv_path = os.path.join(wdir or ".", ".env")
    if os.path.isfile(dotenv_path):
        return dotenv.dotenv_values(dotenv_path).get(name)
    return None


def env_inputs_md5(env_name: str, env: dict) -> str | None:
    """A checksum of an environment's input files, or None if it has none."""
    paths = get_env_input_paths(env, env_name)
    if not paths:
        return None
    md5s = {p: calkit.get_md5(p) if os.path.exists(p) else None for p in paths}
    return hashlib.md5(json.dumps(md5s, sort_keys=True).encode()).hexdigest()


def inputs_changed_since_build(env_name: str, env: dict) -> bool:
    """Whether an env's input files changed since it was last built here.

    Removing every input isn't a change worth rebuilding for.
    """
    current = env_inputs_md5(env_name, env)
    if current is None:
        return False
    with get_cache_db(name="env-builds") as db:
        built = db.get(make_cache_key(env_name))
    return built is not None and built != current


def record_build_inputs(env_name: str, env: dict) -> None:
    """Remember what an env's input files were when it was built here."""
    with get_cache_db(name="env-builds") as db:
        db[make_cache_key(env_name)] = env_inputs_md5(env_name, env)
        db.commit()


def remove_built_env(env_name: str, envs: dict) -> str | None:
    """Remove what was built for an env, so checking it rebuilds it.

    Returns what was removed. Kinds with nothing built here to remove,
    e.g., a system or Nix env, return None, and checking them is all a
    rebuild is. Julia and MATLAB envs are rebuilt by forcing their check.
    """
    env = get_env(env_name, envs) or {}
    kind = env.get("kind")
    path = os.path.expandvars(env.get("path") or "")
    spec_dir = os.path.dirname(path)
    target = None
    if kind in ("venv", "uv-venv"):
        if env.get("prefix"):
            target = env["prefix"]
        elif path:
            target = get_default_venv_prefix(envs, path, env_name)
        else:
            raise ValueError(f"Environment '{env_name}' has no 'path'")
    elif kind == "uv":
        target = os.path.join(spec_dir, ".venv")
    elif kind == "pixi":
        target = os.path.join(spec_dir, ".pixi", "envs")
    elif kind in ("npm", "bun"):
        target = os.path.join(spec_dir, "node_modules")
    elif kind == "renv":
        env_dir = spec_dir if path.endswith("DESCRIPTION") else path
        target = os.path.join(env_dir, "renv", "library")
    elif kind == "conda":
        with open(path, encoding="utf-8") as f:
            spec = yaml.safe_load(f) or {}
        # A prefix in the spec is where conda creates it, too
        target = env.get("prefix") or spec.get("prefix")
        if target is None:
            name = spec.get("name")
            if not name:
                raise ValueError(f"'{path}' names no environment")
            from calkit.conda import find_conda_exe

            conda_exe = find_conda_exe()
            if conda_exe is None:
                raise ValueError("conda not found")
            existing = json.loads(
                subprocess.check_output(
                    [conda_exe, "env", "list", "--json"]
                ).decode()
            )["envs"]
            if name not in [os.path.basename(e) for e in existing]:
                return None
            subprocess.check_call(
                [conda_exe, "env", "remove", "-y", "-n", name]
            )
            return f"conda environment '{name}'"
    if target is None:
        return None
    target = os.path.expandvars(str(target))
    if not os.path.exists(target):
        return None
    shutil.rmtree(target)
    return target


def lock_app_names(lock: list[str] | None) -> list[str]:
    """Apps whose versions a lock names beyond the ones always reported."""
    sources = [split_version_lock(prop)[0] for prop in lock or []]
    return [
        source.removesuffix("-version")
        for source in sources
        if source not in SYSTEM_LOCK_PROPERTIES
        and source.endswith("-version")
        and len(source) > len("-version")
    ]


def get_lock_system_info(lock: list[str]) -> dict:
    """This machine's properties, with only the versions a lock names.

    Each version costs a subprocess, and this is read for every stage.
    """
    apps = []
    for prop in lock:
        source = split_version_lock(prop)[0]
        key = SYSTEM_LOCK_PROPERTIES.get(source)
        only_on = SYSTEM_LOCK_PROPERTY_PLATFORMS.get(source)
        if key in ("os_version", "calkit_python_version") or (
            only_on is not None and only_on != platform.system()
        ):
            continue
        if source.endswith("-version") and len(source) > len("-version"):
            apps.append(source.removesuffix("-version"))
    # The always-reported apps are named in their own case, e.g., 'Rscript'
    names = {a.lower(): a for a in calkit.ALWAYS_REPORTED_APPS}
    return calkit.get_system_info(
        apps=[names.get(a.lower(), a) for a in apps], all_apps=False
    )


def get_system_lock_data(
    lock: list[str], system_info: dict | None = None
) -> dict:
    """Read the machine properties a ``system`` environment locks.

    Raises if a locked property isn't available on the machine, e.g., a
    tool that isn't installed. Recording it as null would quietly claim the
    stage is pinned to something it isn't, which is worse than not pinning
    it at all.

    ``system_info`` describes a machine other than this one, for an
    environment whose host is somewhere else: what the results depend on is
    the machine the stage runs on, so that is what gets pinned.
    """
    if not lock:
        return {}
    if system_info is None:
        system_info = get_lock_system_info(lock)
    data = {}
    for prop in lock:
        source = split_version_lock(prop)[0]
        key = SYSTEM_LOCK_PROPERTIES.get(source)
        if key is None and source in [
            f"{a}-version" for a in lock_app_names(lock)
        ]:
            key = source.removesuffix("-version").lower() + "_version"
        if key is None:
            raise ValueError(
                f"Unknown system property to lock: '{prop}'; valid options "
                f"are {', '.join(sorted(SYSTEM_LOCK_PROPERTIES))}, or "
                "'<app>-version' for any app, and any version can end in "
                "'-major', '-minor', '-patch', or '-full'"
            )
        value = system_info.get(key)
        if value is None:
            hint = ""
            if prop == "machine-id":
                # The one lockable property that can be supplied by hand,
                # and the one most likely to be locked implicitly -- so the
                # way out is worth naming rather than leaving to the docs
                hint = (
                    "; no identifier could be read from the platform, so "
                    "give it one with 'calkit config set machine_id <id>'"
                )
            elif source == "python-version":
                hint = "; lock 'python3-version' if it's only 'python3' here"
            raise ValueError(
                f"System property '{prop}' is not available on this machine"
                + hint
            )
        # A version nothing could be read from would match any other
        if source.endswith("-version") and not calkit.extract_version(
            str(value)
        ):
            raise ValueError(
                f"System property '{prop}' has no version in what this "
                f"machine reports for it: {str(value)!r}"
            )
        data[prop] = lock_value(prop, value)
    return data


def read_system_env_lock(
    env_name: str,
    env: dict,
    wdir: str | None = None,
) -> dict | None:
    """Read a ``system`` environment's lock file, or None if there is none.

    Raises ``ValueError`` for a lock that exists but can't be read, so it
    isn't mistaken for a missing one and overwritten.
    """
    lock_fpath = get_env_lock_fpath(
        env=env, env_name=env_name, wdir=wdir, as_posix=True
    )
    if lock_fpath is None or not os.path.isfile(lock_fpath):
        return None
    try:
        with open(lock_fpath) as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        raise ValueError(
            f"Lock file '{lock_fpath}' cannot be read: {e}. It records which "
            "machine the project's results came from, so it is not replaced "
            "automatically; restore it from version control, or write this "
            f"machine's properties over it with 'calkit update env -n "
            f"{env_name} --lock'"
        ) from e
    if not isinstance(data, dict):
        raise ValueError(
            f"Lock file '{lock_fpath}' does not contain an object, so the "
            "machine it names cannot be read. Restore it from version "
            "control, or write this machine's properties over it with "
            f"'calkit update env -n {env_name} --lock'"
        )
    return data


def system_env_lock_mismatch(
    env_name: str,
    env: dict,
    wdir: str | None = None,
    system_info: dict | None = None,
) -> dict[str, dict]:
    """Compare a ``system`` environment's lock against the machine.

    Returns ``{property: {"locked": ..., "actual": ...}}`` for each locked
    property that differs. One the lock doesn't have yet isn't compared,
    since it's added from the first machine matching the rest.
    """
    locked = read_system_env_lock(env_name=env_name, env=env, wdir=wdir)
    if not locked:
        return {}
    actual = get_system_lock_data(
        env.get("lock") or [], system_info=system_info
    )
    return {
        prop: {"locked": lock_value(prop, locked[prop]), "actual": value}
        for prop, value in actual.items()
        if prop in locked and lock_value(prop, locked[prop]) != value
    }


def gate_system_env_lock(
    env_name: str,
    env: dict,
    system_info: dict | None = None,
    wdir: str | None = None,
) -> dict[str, dict]:
    """Lock a machine env where that's due, and compare the machine with it.

    Writes only a first lock, a newly locked property, or a new lock with
    'relock: auto'. ``system_info`` describes the machine when it isn't
    this one. Returns the mismatch, as ``system_env_lock_mismatch`` does.
    """
    # Read once for both
    if system_info is None and env.get("lock"):
        system_info = get_lock_system_info(env["lock"])
    write_system_env_lock(
        env_name=env_name, env=env, wdir=wdir, system_info=system_info
    )
    return system_env_lock_mismatch(
        env_name=env_name, env=env, wdir=wdir, system_info=system_info
    )


def describe_system_env_lock_mismatch(
    env_name: str, mismatch: dict[str, dict]
) -> str:
    """Say which locked properties disagree, and how to accept the move."""
    lines = [
        f"  {prop}: locked as {d['locked']!r}, this machine has "
        f"{d['actual']!r}"
        for prop, d in sorted(mismatch.items())
    ]
    return (
        f"Environment '{env_name}' is locked to a different machine:\n"
        + "\n".join(lines)
        + "\n\nResults already computed on the locked machine are kept, "
        "and a stage that needs to run can't here, since its result would "
        "not be comparable with them. If this machine should take over, "
        f"lock it again with:\n\n  calkit update env -n {env_name} --lock"
        "\n\nwhich invalidates every stage that depends on the lock."
    )


def write_system_env_lock(
    env_name: str,
    env: dict,
    wdir: str | None = None,
    system_info: dict | None = None,
    relock: bool = False,
) -> str | None:
    """Write a JSON lock file for a ``system`` environment.

    Unlike the other lock files, this one describes the machine rather than
    a spec the project controls, so machine properties already recorded
    are kept unless ``relock``. Otherwise a clone on another machine would
    rewrite the lock and rerun every stage that depends on it. A property
    the file doesn't have is added from a machine matching the rest, as
    adding a dependency keeps the versions already locked, and otherwise
    waits for one, since this machine's value would describe no one machine.

    A non-default ``shell`` is recorded alongside the machine properties.
    It isn't a property of the machine, but it feeds the same question: a
    stage whose setup commands ran under a different shell should not
    reuse the old result. The setup commands themselves aren't here --
    they are compiled into the stage's command, where DVC already watches
    them.

    Returns the lock file path, already prefixed with ``wdir`` if provided,
    or None if the environment locks nothing.
    """
    # Already prefixed with wdir, so it must not be joined with it again
    lock_fpath = get_env_lock_fpath(
        env=env, env_name=env_name, wdir=wdir, as_posix=True
    )
    if lock_fpath is None:
        return None
    # Read before anything is created: a misspelled property or a tool
    # that isn't installed raises here, and an env that failed to lock
    # shouldn't leave a directory behind suggesting it did
    lock_data = get_system_lock_data(
        env.get("lock") or [], system_info=system_info
    )
    relock = relock or env.get("relock") == "auto"
    existing = (
        None
        if relock
        else read_system_env_lock(env_name=env_name, env=env, wdir=wdir)
    )
    if existing:
        kept = {p: existing[p] for p in lock_data if p in existing}
        matches = all(
            lock_value(p, v) == lock_data[p] for p, v in kept.items()
        )
        lock_data = lock_data | kept if matches else kept
    # Named so it can't collide with a locked property, now or when the set
    # of them grows. The setup commands themselves are not recorded: they
    # go into the stage's command when the pipeline is compiled, so DVC
    # sees them change. The shell they run in doesn't, so it does -- and
    # only when it isn't the default, since writing the default says
    # nothing that leaving it out doesn't.
    shell = env.get("shell", SYSTEM_ENV_DEFAULT_SHELL)
    if shell != SYSTEM_ENV_DEFAULT_SHELL:
        lock_data["shell"] = shell
    content = json.dumps(lock_data, indent=2, sort_keys=True) + "\n"
    parent = os.path.dirname(lock_fpath)
    if parent:
        os.makedirs(parent, exist_ok=True)
    rewritten = False
    if os.path.isfile(lock_fpath):
        with open(lock_fpath, "r") as f:
            if f.read() == content:
                return lock_fpath
        rewritten = True
    # newline="\n" so the file is byte-identical on every platform.
    with open(lock_fpath, "w", newline="\n") as f:
        f.write(content)
    # A switch using this as an option records it from now on, so its
    # stages rerun as stages using this env directly do
    if rewritten:
        envs = calkit.load_calkit_info(wdir=wdir).get("environments") or {}
        for name, other in envs.items():
            if other.get("kind") != SWITCH_KIND:
                continue
            try:
                options = get_switch_options(name, envs)
            except ValueError:
                # Reported when that switch is checked
                continue
            if env_name in options:
                write_switch_env_lock(
                    name, envs, wdir=wdir, relocked=[env_name]
                )
    return lock_fpath


def env_spec_hash(spec_fpath: str, python: str | None = None) -> str:
    """Hash an env spec, ignoring what doesn't change what it resolves to.

    A change means re-resolving, which can pick up newer versions, so a
    comment or a blank line shouldn't count as one. A YAML spec is hashed
    as the data it holds; any other is read as a requirements file. Files
    included with ``-r`` or ``-c`` are part of the spec.
    """

    def requirement_lines(lines: list[str], base_dir: str) -> list[str]:
        out = []
        for ln in lines:
            ln = re.sub(r"(^|\s)#.*", "", str(ln)).strip()
            if not ln:
                continue
            out.append(ln)
            included = re.match(
                r"^(-r|-c|--requirement|--constraint)(\s+|=)(\S+)$", ln
            )
            if included is None:
                continue
            fpath = os.path.normpath(os.path.join(base_dir, included[3]))
            if fpath in seen or not os.path.isfile(fpath):
                continue
            seen.add(fpath)
            with open(fpath, encoding="utf-8") as f:
                out += requirement_lines(
                    f.read().splitlines(), os.path.dirname(fpath)
                )
        return out

    seen: set[str] = set()
    spec_dir = os.path.dirname(spec_fpath)
    with open(spec_fpath, encoding="utf-8") as f:
        text = f.read()
    if spec_fpath.endswith((".yml", ".yaml")):
        data = yaml.safe_load(text)
        content = json.dumps(data, sort_keys=True)
        # Only what a pip section includes, since the rest is data
        deps = (data or {}).get("dependencies") or []
        for dep in deps if isinstance(deps, list) else []:
            if isinstance(dep, dict) and isinstance(dep.get("pip"), list):
                included = [
                    ln
                    for ln in requirement_lines(dep["pip"], spec_dir)
                    if ln not in dep["pip"]
                ]
                if included:
                    content += "\n" + "\n".join(included)
    else:
        content = "\n".join(requirement_lines(text.splitlines(), spec_dir))
    if python is not None:
        content += f"\npython={python}"
    # Named so a reader knows what to check it with
    return "sha256:" + hashlib.sha256(content.encode()).hexdigest()


def _env_spec_hash_key(lock_fpath: str, wdir: str | None) -> str:
    """The entry a lock's spec hash is kept under."""
    lock_dir, name = os.path.split(lock_fpath)
    # Every platform's lock in a directory is resolved from the same spec
    if lock_dir and os.path.splitext(name)[0] in CONDA_VENV_ARCHS:
        lock_fpath = lock_dir
    if os.path.isabs(lock_fpath):
        try:
            lock_fpath = os.path.relpath(lock_fpath, wdir or ".")
        except ValueError:  # On another Windows drive
            pass
    return Path(os.path.normpath(lock_fpath)).as_posix()


def read_env_spec_hash(lock_fpath: str, wdir: str | None = None) -> str | None:
    """Read the hash of the spec a lock was resolved from, if recorded."""
    try:
        with open(
            os.path.join(wdir or "", ENV_SPEC_HASHES_FPATH), encoding="utf-8"
        ) as f:
            hashes = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(hashes, dict):
        return None
    value = hashes.get(_env_spec_hash_key(lock_fpath, wdir))
    # Older md5 hashes would make every lock look stale, so they're ignored
    if isinstance(value, str) and value.startswith("sha256:"):
        return value
    return None


def spec_changed_since_lock(
    env_name: str, env: dict, wdir: str | None = None
) -> bool:
    """Whether an env's spec changed since its lock was resolved from it.

    Read from the hash recorded when it was locked, which is committed, so
    this is known on any machine without checking the env. Only conda and
    venv envs record one; a lock with no record isn't taken as changed.
    """
    kind = env.get("kind")
    if kind not in ("conda", "venv", "uv-venv") or not env.get("path"):
        return False
    lock_fpath = get_env_lock_fpath(env=env, env_name=env_name)
    recorded = read_env_spec_hash(str(lock_fpath), wdir=wdir)
    if recorded is None:
        return False
    spec_fpath = os.path.join(wdir or "", os.path.expandvars(env["path"]))
    # As the env's check hashes it
    python = env.get("python") if kind != "conda" else None
    try:
        return env_spec_hash(spec_fpath, python=python) != recorded
    except Exception:
        # E.g., deleted, or YAML that isn't a mapping, so no longer what it
        # was locked from, and status mustn't fail over it
        return True


def write_env_spec_hash(
    lock_fpath: str, spec_hash: str, wdir: str | None = None
) -> None:
    """Record that a lock was resolved from a spec with the given hash.

    Kept outside the lock directory, which stages depend on, so recording
    it for a lock that already matches its spec reruns nothing.
    """
    fpath = os.path.join(wdir or "", ENV_SPEC_HASHES_FPATH)
    try:
        with open(fpath, encoding="utf-8") as f:
            hashes = json.load(f)
    except (OSError, ValueError):
        hashes = {}
    if not isinstance(hashes, dict):
        hashes = {}
    hashes = {
        k: v
        for k, v in hashes.items()
        if isinstance(v, str) and v.startswith("sha256:")
    }
    key = _env_spec_hash_key(lock_fpath, wdir)
    if hashes.get(key) == spec_hash:
        return
    hashes[key] = spec_hash
    os.makedirs(os.path.dirname(fpath), exist_ok=True)
    with open(fpath, "w", encoding="utf-8", newline="\n") as f:
        json.dump(hashes, f, indent=2, sort_keys=True)
        f.write("\n")


def write_cross_platform_venv_locks(
    spec_fpath: str,
    lock_fpath: str,
    python_version: str | None = None,
    wdir: str | None = None,
    verbose: bool = False,
    relock: bool = True,
) -> list[str]:
    """Resolve a venv's lock for every other platform uv can resolve for.

    Stages depend on the lock directory, so a platform locked later would
    invalidate them. With ``relock``, e.g., after the spec changed, every
    platform is resolved again and one that fails is removed, since it
    would be stale; otherwise only missing ones are added. Versions are
    kept to this platform's lock where the platform has them, so results
    agree across machines.

    Returns the paths written, relative to ``wdir``.
    """
    import typer

    from calkit.cli import warn

    lock_dir, lock_name = os.path.split(lock_fpath)
    stem, ext = os.path.splitext(lock_name)
    here = _conda_venv_platform()
    written: list[str] = []
    # Only a per-platform lock, e.g., from 'calkit check env', has siblings
    if stem != here:
        return written
    with open(os.path.join(wdir or "", lock_fpath), encoding="utf-8") as f:
        constraints = [
            ln.strip()
            for ln in f
            if re.match(r"^[A-Za-z0-9][\w.\-\[\],]*==", ln.strip())
        ]
    has_uv = shutil.which("uv") is not None
    with tempfile.TemporaryDirectory() as tmp:
        constraints_fpath = os.path.join(tmp, "constraints.txt")
        with open(constraints_fpath, "w", encoding="utf-8") as f:
            f.write("\n".join(constraints) + "\n")
        for arch in CONDA_VENV_ARCHS:
            if arch == here:
                continue
            target = UV_PLATFORM_TARGETS.get(arch)
            out_fpath = os.path.join(lock_dir, arch + ext)
            out_fpath_full = os.path.join(wdir or "", out_fpath)
            if not relock and os.path.isfile(out_fpath_full):
                continue
            if target is None or not has_uv:
                # Resolved from an older spec, so it would be stale
                if relock and os.path.isfile(out_fpath_full):
                    os.remove(out_fpath_full)
                continue
            cmd = [
                "uv",
                "pip",
                "compile",
                "--quiet",
                # Neither changes what's locked, and both name a temp file
                "--no-header",
                "--no-annotate",
                "--python-platform",
                target,
                "--output-file",
                out_fpath,
            ]
            if python_version is not None:
                cmd += ["--python-version", str(python_version)]
            cmd.append(spec_fpath)
            # A version this platform lacks falls back to a fresh resolve
            error = None
            for extra in (["-c", constraints_fpath], []):
                if verbose:
                    typer.echo(f"Running command: {' '.join(cmd + extra)}")
                try:
                    subprocess.check_call(cmd + extra, cwd=wdir)
                    error = None
                    break
                except (subprocess.CalledProcessError, FileNotFoundError) as e:
                    error = e
            if error is not None:
                # Only tried when this platform's lock is rewritten
                warn(f"Could not lock {spec_fpath} for {arch}: {error}")
                if os.path.isfile(out_fpath_full):
                    os.remove(out_fpath_full)
                continue
            written.append(out_fpath)
    return written


def get_cache_db(name="cache") -> SqliteDict:
    from calkit.core import get_user_home

    env_check_cache_dir = os.path.join(
        get_user_home(), ".calkit", "env-checks"
    )
    os.makedirs(env_check_cache_dir, exist_ok=True)
    env_check_cache_path = os.path.join(env_check_cache_dir, f"{name}.sqlite")
    return SqliteDict(env_check_cache_path)


def make_cache_key(env_name: str, wdir: str | None = None) -> str:
    if wdir is None:
        wdir = os.getcwd()
    else:
        wdir = os.path.abspath(wdir)
    return f"{wdir}::{env_name}"


def hash_dict(d: dict) -> str:
    json_str = json.dumps(d, sort_keys=True)
    return hashlib.sha256(json_str.encode()).hexdigest()


def calc_data_for_env(
    env_name: str, env: dict, wdir: str | None = None
) -> dict:
    """Hash important data from the environment.

    This includes:
    1. A hash of the env definition.
    2. A hash of the env path file, if present.
    3. A hash of the env prefix, if applicable.
    4. A hash of the env lock file, if applicable.
    """

    def get_cached_md5(path: str) -> str | None:
        """Get a cached MD5 hash for a path.

        For files, use mtime as a fast invalidation check. For directories,
        use a lightweight directory signature, since directory mtimes can be
        unreliable across filesystems and operations.
        """
        key = os.path.abspath(path)
        cached_data = {}
        with get_cache_db(name="md5s") as db:
            if key in db:
                cached_data = db[key]
        if not os.path.exists(path):
            return None
        if os.path.isdir(path):
            # Avoid deep recursive walks on every cache check. A shallow
            # signature is enough to decide whether to recompute full MD5.
            shallow_sig = _calc_dir_sig_shallow(path, max_depth=2)
            if shallow_sig == cached_data.get("shallow_sig"):
                return cached_data.get("md5")
            md5 = calkit.get_md5(path)
            with get_cache_db(name="md5s") as db:
                db[key] = {"md5": md5, "shallow_sig": shallow_sig}
                db.commit()
            return md5
        mtime = os.path.getmtime(path)
        if mtime == cached_data.get("mtime"):
            return cached_data.get("md5")
        if os.path.exists(path):
            md5 = calkit.get_md5(path)
            with get_cache_db(name="md5s") as db:
                db[key] = {"md5": md5, "mtime": mtime}
                db.commit()
            return md5

    if wdir is None:
        wdir = os.getcwd()
    else:
        wdir = os.path.abspath(wdir)
    env_hash = hash_dict(env)
    env_path = env.get("path", "")
    env_path_hash = None
    if env_path:
        env_path_full = os.path.join(wdir, env_path)
        if os.path.isfile(env_path_full):
            env_path_hash = calkit.get_md5(env_path_full)
    env_prefix = env.get("prefix", "")
    env_prefix_hash = None
    if env_prefix:
        env_prefix_full = os.path.join(wdir, env_prefix)
        if os.path.exists(env_prefix_full):
            env_prefix_hash = get_cached_md5(env_prefix_full)
        else:
            env_prefix_hash = None
    julia_packages_sig = None
    if env.get("kind") == "julia":
        julia_packages_sig = calc_julia_depot_sig()
    # Input files' contents, since the env dict above only has their paths
    env_inputs_hash = None
    input_paths = get_env_input_paths(env, env_name)
    if input_paths:
        env_inputs_hash = hash_dict(
            {p: get_cached_md5(os.path.join(wdir, p)) for p in input_paths}
        )
    env_lock_hash = None
    env_lock_fpath = get_env_lock_fpath(env_name=env_name, env=env, wdir=wdir)
    if env_lock_fpath is not None:
        env_lock_full = os.path.join(wdir, env_lock_fpath)
        if os.path.isfile(env_lock_full):
            env_lock_hash = calkit.get_md5(env_lock_full)
    hashes: dict = {
        "env_hash": env_hash,
        "env_path_hash": env_path_hash,
        "env_prefix_hash": env_prefix_hash,
        "julia_packages_sig": julia_packages_sig,
        "env_lock_hash": env_lock_hash,
        "env_inputs_hash": env_inputs_hash,
    }
    # A switch's check is its pick's, so it's only current while the pick
    # and everything about the picked env are the same
    if env.get("kind") == SWITCH_KIND:
        envs = dict(
            calkit.load_calkit_info(wdir=wdir).get("environments") or {}
        )
        envs[env_name] = env
        try:
            picked = resolve_switch(env_name, envs)
        except ValueError as e:
            picked = f"error: {e}"
        hashes["switch_pick"] = picked
        picked_env = get_env(picked, envs) if picked is not None else None
        if picked is not None and picked_env is not None:
            hashes["switch_pick_cacheable"] = cacheable(picked_env)
            hashes["switch_pick_hashes"] = calc_data_for_env(
                env_name=picked, env=picked_env, wdir=wdir
            )["hashes"]
    return {"hashes": hashes, "checked_at": calkit.utcnow()}


def check_cache(
    env_name: str,
    env: dict,
    wdir: str | None = None,
    respect_ttl: bool = True,
) -> bool:
    """Check if the environment is up-to-date based on cached data."""
    if wdir is None:
        wdir = os.getcwd()
    else:
        wdir = os.path.abspath(wdir)
    with get_cache_db() as db:
        key = make_cache_key(env_name=env_name, wdir=wdir)
        if key not in db:
            return False
        cached_data = db[key]
    # If our last check failed, we're definitely not up-to-date
    if not cached_data.get("success", False):
        return False
    if respect_ttl:
        cached_checked_at = cached_data.get("checked_at")
        if cached_checked_at is None:
            return False
        time_diff = calkit.utcnow() - cached_checked_at
        if time_diff.total_seconds() > ENV_CHECK_CACHE_TTL_SECONDS:
            return False
    # A Docker environment's image can be deleted without anything the cache
    # hashes changing, and the pipeline can't run in an image that isn't
    # there, so its absence has to invalidate the check
    if env.get("kind") == "docker":
        from calkit.docker import image_exists
        from calkit.environments import docker as env_docker

        try:
            image = env_docker.get_image_name(env_name, env, wdir=wdir)
        except ValueError:
            image = None
        if image and not image_exists(image):
            return False
    if env.get("kind") == "apptainer":
        from calkit.environments import apptainer

        if not apptainer.is_built(env_name, env, wdir=wdir):
            return False
    # Likewise a JavaScript environment's packages, which aren't hashed
    if env.get("kind") in ("npm", "bun"):
        from calkit.environments import javascript

        if not os.path.isdir(
            os.path.join(wdir, javascript.get_modules_dir(env))
        ):
            return False
    # Check if this environment is up-to-date
    current_data = calc_data_for_env(env_name=env_name, env=env, wdir=wdir)
    if env.get("kind") == SWITCH_KIND and not current_data["hashes"].get(
        "switch_pick_cacheable"
    ):
        return False
    if env.get("path") and not current_data["hashes"]["env_path_hash"]:
        return False
    if env.get("prefix") and not current_data["hashes"]["env_prefix_hash"]:
        return False
    if (
        get_env_lock_fpath(env=env, env_name=env_name, wdir=wdir)
        and not current_data["hashes"]["env_lock_hash"]
    ):
        return False
    return current_data["hashes"] == cached_data["hashes"]


def save_cache(
    env_name: str, env: dict, wdir: str | None = None, success: bool = True
) -> dict:
    with get_cache_db() as db:
        key = make_cache_key(env_name=env_name, wdir=wdir)
        data = calc_data_for_env(env_name=env_name, env=env, wdir=wdir)
        data["success"] = success
        db[key] = data
        db.commit()
    return data


def check_inner_env_there(argv: list[str]) -> list[str]:
    """Drop ``--no-check`` from an inner ``calkit xenv`` sent elsewhere, or
    ``--no-env-check`` from an inner ``calkit matlab``.

    A compiled stage skips the inner check because it ran up front, but
    that was here; the machine the command is sent to has to build the
    environment itself.
    """
    for i in range(len(argv) - 1):
        if argv[i] != "calkit":
            continue
        rest = argv[i + 2 :]
        if argv[i + 1] in ("xenv", "runenv"):
            end = rest.index("--") if "--" in rest else len(rest)
            options = [a for a in rest[:end] if a != "--no-check"]
            return argv[: i + 2] + options + rest[end:]
        # Nothing separates its options from what it runs
        if argv[i + 1] == "matlab":
            return argv[: i + 2] + [a for a in rest if a != "--no-env-check"]
    return argv


def inner_env_name(argv: list[str]) -> str | None:
    """The env an inner ``calkit xenv`` or ``calkit matlab`` in a command
    runs in, if any.
    """
    for i in range(len(argv) - 1):
        if argv[i] != "calkit":
            continue
        rest = argv[i + 2 :]
        if argv[i + 1] in ("xenv", "runenv"):
            options = rest[: rest.index("--")] if "--" in rest else rest
            short, long = "-n", "--name"
        elif argv[i + 1] == "matlab":
            options = rest
            short, long = "-e", "--environment"
        else:
            continue
        for j, arg in enumerate(options):
            if arg in (short, long) and j + 1 < len(options):
                return options[j + 1]
            if arg.startswith(long + "="):
                return arg.removeprefix(long + "=")
        return None
    return None


# Stage kinds whose command is sent to their outer env's machine, rather
# than run here in their inner env, e.g., a notebook
STAGE_KINDS_SENT_TO_OUTER_ENV = frozenset(
    {
        "command",
        "julia-command",
        "julia-script",
        "matlab-command",
        "matlab-script",
        "mermaid-export",
        "python-script",
        "quarto",
        "r-script",
        "shell-command",
        "shell-script",
    }
)


def runs_elsewhere(env: dict) -> bool:
    """Whether a machine env runs its stages on another machine."""
    kind = env.get("kind")
    if kind == "system":
        return not env_is_local({"host": "localhost", **env})
    if kind in SCHEDULER_KINDS:
        from calkit.cli.scheduler import _mock_enabled

        # Mocked jobs run here, whatever host they name
        return not _mock_enabled() and not host_is_local(
            env.get("host") or "localhost"
        )
    return False


# The app each kind of environment is built and run with, which a stage
# using one needs whether or not the project says so. renv isn't here, since
# its app depends on the R version, nor are MATLAB and Octave, whose checks
# find and describe the version they need.
KIND_APPS = {
    "apptainer": "apptainer",
    "bun": "bun",
    "conda": "conda",
    "docker": "docker",
    "julia": "julia",
    "matlab-docker": "docker",
    "nix": "nix",
    "npm": "npm",
    "pixi": "pixi",
    "uv": "uv",
    "uv-venv": "uv",
}
# The app each kind of stage runs from the system, which it needs here
# whatever machine it names
STAGE_KIND_APPS = {
    "gimp-export": "gimp",
    "inkscape-export": "inkscape",
    "word-to-pdf": "word",
}
# Those that run their app in their environment instead, unless it's only
# a machine
STAGE_KINDS_RUN_IN_ENV = frozenset({"gimp-export", "inkscape-export"})
# The app each kind of stage needs installed on this machine only when its
# environment is `_system`, e.g., a Typst stage in a Docker environment gets
# Typst from the image instead
SYSTEM_ENV_STAGE_KIND_APPS = {"typst": "typst"}


def get_stage_app_env_name(stage: dict, envs: dict) -> str | None:
    """Get the name of the environment a stage runs its kind's app in,
    rather than from the system, if it's in one, e.g., a Docker one.
    """
    if stage.get("kind") not in STAGE_KINDS_RUN_IN_ENV:
        return None
    # The inner one, since the app runs here whatever machine it names
    names = str(stage.get("environment") or "_system").split(COMPOSITE_ENV_SEP)
    name = names[-1]
    if get_env(name, envs) is None or env_can_be_outer(name, envs):
        return None
    return name


def describe_missing_app(env_name: str, app: str, env: dict) -> str:
    """Why an environment can't be built without an app it needs."""
    from calkit.environments.renv import get_wanted_r_version

    if app == "rig":
        # What's missing is R; rig only installs it
        wanted = get_wanted_r_version(
            os.path.dirname(str(env.get("path") or "")) or ".", env.get("r")
        )
        return (
            f"environment '{env_name}' needs R {wanted}, which isn't installed"
        )
    return (
        f"environment '{env_name}' is built with {app}, which isn't installed"
    )


def get_declared_app_names(
    stage: dict, used: list[tuple[str, dict]], project_requirements: list
) -> set[str]:
    """Get the names of the apps declared where a stage runs, and of those
    they provide, e.g., ``Rscript`` with ``R``.

    That's the project's, and the stage's and its environments' unless one
    is another machine.
    """
    from calkit.core import _normalize_requirement
    from calkit.install import NAME_ALIASES, PROVIDES

    declared = list(project_requirements)
    if not any(runs_elsewhere(env) for _, env in used):
        declared += stage.get("requirements") or []
        for _, env in used:
            declared += env.get("requirements") or []
    names: set[str] = set()
    for raw in declared:
        try:
            req = _normalize_requirement(raw)
        except ValueError:
            # Reported where it's checked
            continue
        if req["kind"] != "app":
            continue
        name = NAME_ALIASES.get(req["name"], req["name"])
        names.add(name)
        names.update(PROVIDES.get(name, []))
    return names


def get_implied_requirements(
    stage: dict, used: list[tuple[str, dict]], project_requirements: list
) -> dict[str, str]:
    """Get the apps a stage needs here to build its environments, e.g.,
    Conda, by the name of the environment needing each.

    ``used`` is the stage's environments, with what a switch picks here. A
    Python script's own environment, named by the script's path, needs uv.
    A stage sent to another machine needs none here. One run in an HTCondor
    job is in an image, so building that is all it needs. An app declared where
    the stage runs is left out, so it's checked and offered as declared,
    e.g., with a ``version_spec``, as is one a declared app provides.
    """
    from calkit.environments.inline import get_stage_script_path
    from calkit.environments.renv import get_required_app

    def get_app(env: dict) -> str | None:
        kind = str(env.get("kind"))
        return get_required_app(env) if kind == "renv" else KIND_APPS.get(kind)

    elsewhere = any(runs_elsewhere(env) for _, env in used)
    if elsewhere and stage.get("kind") in STAGE_KINDS_SENT_TO_OUTER_ENV:
        return {}
    declared_names = get_declared_app_names(stage, used, project_requirements)
    if any(env.get("kind") == "htcondor" for _, env in used):
        from calkit.cli.scheduler import _mock_enabled

        if not _mock_enabled():
            return {
                env_name: "apptainer"
                for env_name, env in used
                if env.get("kind") not in VALID_OUTER_ENV_KINDS
                and "apptainer" not in declared_names
            }
    # Those composed in with 'with' are TeX Live, which Calkit installs
    built = list(used)
    script_path = get_stage_script_path(stage)
    if script_path is not None:
        built.append((script_path, {"kind": "uv"}))
    return {
        env_name: app
        for env_name, env in built
        if (app := get_app(env)) and app not in declared_names
    }


def get_implied_stage_app(
    stage: dict, used: list[tuple[str, dict]], project_requirements: list
) -> str | None:
    """Get the app a stage's kind runs here from the system, e.g., Word,
    or Typst with the `_system` environment, unless it's declared here, or
    runs in the stage's environment, e.g., Inkscape in a Docker one.

    Such a stage runs here whatever machine it names, so what's declared
    for another machine doesn't count.
    """
    kind = str(stage.get("kind"))
    app = STAGE_KIND_APPS.get(kind)
    if app is None and str(stage.get("environment") or "_system") == "_system":
        app = SYSTEM_ENV_STAGE_KIND_APPS.get(kind)
    if app is None:
        return None
    # A switch counts as what it picks, which is among those used
    machine_kinds = (*VALID_OUTER_ENV_KINDS, SWITCH_KIND)
    if kind in STAGE_KINDS_RUN_IN_ENV and any(
        env.get("kind") not in machine_kinds for _, env in used
    ):
        return None
    here = [(n, env) for n, env in used if not runs_elsewhere(env)]
    if app in get_declared_app_names(stage, here, project_requirements):
        return None
    return app


def get_pipeline_env_names(
    ck_info: dict | None = None,
    wdir: str | None = None,
    targets: list[str] | None = None,
    skip_stages: list[str] | None = None,
) -> tuple[list[str], dict, dict[str, dict]]:
    """Names of the environments the pipeline's stages use, the project info
    with markdown stages expanded, which they're defined in, and the stages.
    """
    import calkit
    import calkit.markdown
    from calkit.pipeline import (
        get_detect_from_paths,
        get_iteration_items,
        get_shown_stage_name,
        get_stage_items,
        parse_generated_stage_name,
    )

    def reads_matlab(stage: Any) -> bool:
        # What detecting its inputs reads, which takes MATLAB
        if not isinstance(stage, dict):
            return False
        detect_from = get_detect_from_paths(stage)
        if detect_from:
            return any(p.lower().endswith(".m") for p in detect_from)
        return str(stage.get("kind")).startswith("matlab-")

    @functools.cache
    def outer_runs_elsewhere(env_name: str) -> bool:
        env = envs.get(env_name) or {}
        if env.get("kind") == SWITCH_KIND:
            try:
                picked = resolve_switch(env_name, envs)
            except ValueError:
                return False
            env = (get_env(picked, envs) or {}) if picked else {}
        return runs_elsewhere(env)

    if ck_info is None:
        ck_info = calkit.load_calkit_info(wdir=wdir)
    # Markdown stages carry no environment of their own; the stages their
    # blocks declare do, so expand before looking for environments to check.
    md_stages = calkit.markdown.get_markdown_stages(ck_info)
    ck_info = calkit.markdown.expand_ck_info(ck_info).ck_info
    stages = ck_info.get("pipeline", {}).get("stages", {})
    # A frozen stage never runs, so its environment isn't needed
    stages = {
        k: v
        for k, v in stages.items()
        if not (isinstance(v, dict) and v.get("frozen"))
    }
    # Stages named as DVC has them are those they're compiled from, except
    # that detecting a stage's inputs only takes its environment, or each
    # item's, for MATLAB code
    any_named = bool(targets)
    shown_targets = []
    for target in targets or []:
        parsed = parse_generated_stage_name(target)
        if parsed is not None and parsed[1] is None:
            if reads_matlab(stages.get(parsed[0])):
                shown_targets.append(parsed[0])
        else:
            shown_targets.append(get_shown_stage_name(target))
    targets = shown_targets
    # An item named runs in its own environment, not its siblings'
    item_targets = {t for t in targets if "@" in t}
    stage_targets = set(targets) - item_targets
    if any_named:
        # Split targets by "@" to handle sub-stages from iterations
        targets = [t.split("@")[0] for t in targets]
        # A target naming a markdown stage covers every stage its file
        # declares, which are named '<stage>/<block>'
        prefixes = [
            t + calkit.markdown.STAGE_NAME_SEPARATOR
            for t in targets
            if t in md_stages
        ]
        # A latex stage's diffs run in its environment, whether they're
        # named one at a time or all together
        import calkit.latex

        stages = {
            k: v
            for k, v in stages.items()
            if k in targets
            or any(k.startswith(p) for p in prefixes)
            or k + calkit.latex.DIFFS_TARGET_SUFFIX in targets
            or any(
                name in targets
                for name in calkit.latex.get_diff_stage_names(k, v)
            )
        }
    # An iterated stage whose environment depends on its values uses each
    # item's
    items: dict[str, dict] = {}
    for name, stage in stages.items():
        stage_items = get_stage_items(
            name, stage, params=ck_info.get("parameters")
        )
        named = {t for t in item_targets if t.startswith(name + "@")}
        if named and name not in stage_targets:
            stage_items = {
                k: v for k, v in stage_items.items() if k in named
            } or stage_items
        items |= stage_items
    # Stages that can't run here don't need their environments, so nor do
    # those whose items are all skipped
    skip = set(skip_stages or [])

    def items_skipped(name: str, stage: dict) -> bool:
        if not any(s.startswith(name + "@") for s in skip):
            return False
        used = {
            f"{name}@{item_name}"
            for item_name in get_iteration_items(
                stage, params=ck_info.get("parameters")
            )
        }
        if name not in stage_targets:
            used = used & item_targets or used
        return used <= skip

    stages = {
        k: v
        for k, v in items.items()
        if k not in skip
        and k.split("@")[0] not in skip
        and not items_skipped(k, v)
    }
    envs = ck_info.get("environments", {})
    # If any environments are composite environments, we need to split them
    # up into their individual names in the list
    split_envs = []

    def needs_first_lock(env_name: str) -> bool:
        # A stage depends on its inner environment's lock, so one that's
        # never been locked anywhere has to be before it's sent
        env = envs.get(env_name)
        if not isinstance(env, dict) or env.get("kind") == "apptainer":
            return False
        lock_fpath = get_env_lock_fpath(
            env=env, env_name=env_name, wdir=wdir, for_dvc=True
        )
        return lock_fpath is not None and not os.path.exists(
            os.path.join(wdir or "", lock_fpath)
        )

    for stage in stages.values():
        env_name = stage.get("environment")
        if not env_name or str(env_name).startswith("_"):
            continue
        if env_name.count(COMPOSITE_ENV_SEP) == 1:
            outer_env_name, sub_env_name = env_name.split(COMPOSITE_ENV_SEP)
            split_envs.append(outer_env_name)
            # An inner env is built where the stage runs, so one whose
            # outer env is another machine is checked there, not here,
            # unless it's never been locked
            if not (
                stage.get("kind") in STAGE_KINDS_SENT_TO_OUTER_ENV
                and outer_runs_elsewhere(outer_env_name)
                and not needs_first_lock(sub_env_name)
            ):
                split_envs.append(sub_env_name)
        else:
            split_envs.append(env_name)
    # Environments composed into one are checked with it
    for env_name in list(split_envs):
        env = envs.get(env_name)
        if isinstance(env, dict):
            for name, _ in get_guest_envs(env_name, env, envs):
                split_envs.append(name)
    return list(dict.fromkeys(split_envs)), ck_info, stages


def get_cached_env_states(
    ck_info: dict | None = None,
    wdir: str | None = None,
    targets: list[str] | None = None,
) -> dict[str, dict]:
    """What's known about the pipeline's environments without checking them.

    Checking an environment can build it, which runs whatever its spec says,
    so this only reads the record of the last check: when it was, whether it
    passed, and whether the spec, lock file, or prefix has changed since.
    Whether the spec changed since it was locked is known without that
    record, so it's under ``spec_changed`` too.
    """
    names, ck_info, _ = get_pipeline_env_names(
        ck_info=ck_info, wdir=wdir, targets=targets
    )
    envs = ck_info.get("environments", {})
    states: dict[str, dict] = {}
    for env_name in sorted(names):
        env = envs.get(env_name)
        if env is None or env.get("kind") in KINDS_NO_CHECK:
            continue
        with get_cache_db() as db:
            cached = db.get(make_cache_key(env_name=env_name, wdir=wdir))
        # Known without a check here, e.g., in CI
        spec_changed = spec_changed_since_lock(env_name, env, wdir=wdir)
        if cached is None:
            states[env_name] = {
                "checked_at": None,
                "success": None,
                "changed": True if spec_changed else None,
                "spec_changed": spec_changed,
            }
            continue
        checked_at = cached.get("checked_at")
        up_to_date = cacheable(env) and check_cache(
            env_name=env_name, env=env, wdir=wdir, respect_ttl=False
        )
        states[env_name] = {
            "checked_at": checked_at.isoformat() if checked_at else None,
            "success": cached.get("success", False),
            # Whether anything it was checked against has changed since,
            # e.g., its spec or lock file
            "changed": spec_changed
            or (not up_to_date if cached.get("success") else None),
            "spec_changed": spec_changed,
        }
    return states


# How much of what a failed environment check printed is kept to show
FAILED_CHECK_OUTPUT_LINES = 20


def check_all_in_pipeline(
    ck_info: dict | None = None,
    wdir: str | None = None,
    targets: list[str] | None = None,
    force: bool = False,
    skip_stages: list[str] | None = None,
    quiet: bool = False,
    progress: Callable[[str], None] | None = None,
    interactive: bool = False,
    docker_required: bool = True,
) -> dict:
    """Check all environments in the pipeline, caching for efficiency.

    The cache file is a simple JSON file keyed by project path.
    Each object inside tracks the last check timestamp, pass/fail,
    and some sort of hash(es) for the important file content involved.

    With ``quiet``, what the checks' tools print, e.g., uv or Julia, isn't
    shown, but the end of it is kept in a failed check's result, under
    ``output``. ``progress`` is told which environment is being checked, and
    what's being done to it, e.g., creating it.

    Raises ``calkit.docker.DockerNotReadyError`` if a Docker environment
    runs on this machine but Docker isn't installed or running, after
    offering to fix that if ``interactive``. Without ``docker_required``,
    e.g., when which stages will run isn't known yet, that only fails the
    checks of the environments that use Docker.
    """
    import contextlib
    from collections.abc import Iterator
    from contextlib import contextmanager
    from typing import IO

    import calkit.environments.inline
    import calkit.progress
    from calkit.cli.check import check_environment
    from calkit.environments import apptainer

    def lock_apptainer_envs_used_elsewhere() -> None:
        # Those built only on another machine still need locks here, since
        # stages depend on them, and that doesn't take Apptainer
        for env_name in sorted({e.split(COMPOSITE_ENV_SEP)[-1] for e in used}):
            env = envs.get(env_name) or {}
            if env.get("kind") != "apptainer" or env_name in envs_in_pipeline:
                continue
            try:
                apptainer.write_lock(env_name, env)
            except (ValueError, OSError) as e:
                res[env_name] = {"success": False, "error": str(e)}

    def runs_docker_here(env_name: str) -> bool:
        # A Docker environment inside one that dispatches to another machine
        # or a scheduler runs there, so needs no Docker here
        outer_name, _, inner_name = env_name.partition(COMPOSITE_ENV_SEP)
        docker_name = inner_name or outer_name
        if (envs.get(docker_name) or {}).get("kind") != "docker":
            return False
        if not inner_name:
            return True
        outer = envs.get(outer_name) or {}
        return outer.get("kind") == "system" and env_is_local(outer)

    @contextmanager
    def silenced(log: IO[str]) -> Iterator[None]:
        if not quiet:
            yield
            return
        with calkit.progress.capture_output(log):
            yield

    def reporting() -> contextlib.AbstractContextManager:
        # The checks say what they're doing, e.g., creating, past what the
        # command running them takes
        if progress is None:
            return contextlib.nullcontext()
        return calkit.progress.reporting(progress, label=env_name)

    # TODO: ``check_environment`` should be able to take a wdir argument
    if wdir is not None:
        raise ValueError(
            "Can currently only run from current working directory"
        )
    res = {}
    envs_in_pipeline, ck_info, stages = get_pipeline_env_names(
        ck_info=ck_info, wdir=wdir, targets=targets, skip_stages=skip_stages
    )
    envs = ck_info.get("environments", {})
    # Checked regardless of the cache, since Docker can be stopped or
    # removed without anything in the project changing
    used = [
        str(e)
        for e in (stage.get("environment") for stage in stages.values())
        if e and not str(e).startswith("_")
    ]
    lock_apptainer_envs_used_elsewhere()
    if docker_required and any(runs_docker_here(e) for e in used):
        import calkit.docker

        calkit.docker.ensure_ready(interactive=interactive)
    for env_name in envs_in_pipeline:
        env = envs.get(env_name)
        if env is None:
            res[env_name] = {
                "success": False,
                "error": f"Environment '{env_name}' is not defined",
            }
            continue
        if env.get("kind") in KINDS_NO_CHECK:
            continue
        if apptainer.is_enough(env_name, env, stages.values(), envs):
            res[env_name] = {"success": True, "cached": True}
            continue
        if not force:
            # Not up to date if what it was locked from says otherwise, e.g.,
            # after a merge took the other side's spec hashes, which status
            # would then report as stale
            up_to_date = (
                cacheable(env)
                and check_cache(env_name=env_name, env=env, wdir=wdir)
                and not spec_changed_since_lock(env_name, env, wdir=wdir)
            )
            if up_to_date:
                res[env_name] = {"success": True, "cached": True}
                continue
        if progress is not None:
            progress(f"Checking environment '{env_name}'")
        # Appended to, since the tools and Python share it
        with tempfile.TemporaryFile(
            "a+", buffering=1, errors="replace"
        ) as log:
            try:
                with silenced(log), reporting():
                    check_environment(env_name, verbose=False)
                res[env_name] = save_cache(
                    env_name=env_name, env=env, wdir=wdir, success=True
                )
            except Exception:
                res[env_name] = save_cache(
                    env_name=env_name, env=env, wdir=wdir, success=False
                )
                if quiet:
                    log.seek(0)
                    lines = log.read().rstrip().splitlines()
                    res[env_name]["output"] = "\n".join(
                        lines[-FAILED_CHECK_OUTPUT_LINES:]
                    )
    # Scripts that declare their own environments, keyed by path
    for stage in stages.values():
        script_path = calkit.environments.inline.get_stage_script_path(stage)
        if script_path is None or script_path in res:
            continue
        if not os.path.isfile(script_path):
            continue
        current = calkit.environments.inline.lock_is_current(script_path)
        if current and not force:
            res[script_path] = {"success": True, "cached": True}
            continue
        if progress is not None:
            progress(f"Locking environment of {script_path}")
        try:
            calkit.environments.inline.lock(script_path, force=True)
            res[script_path] = {"success": True}
        except (ValueError, RuntimeError) as e:
            res[script_path] = {
                "success": False,
                "error": str(e),
                "output": str(e),
            }
    return res


class EnvDetectResult(BaseModel):
    name: str
    env: dict
    exists: bool
    outer: "EnvDetectResult | None" = None


class EnvForStageResult(BaseModel):
    """Result of detecting or creating an environment for a stage."""

    name: str
    env: dict
    exists: bool
    spec_path: str | None = None
    spec_content: str | None = None
    dependencies: list[str] = []
    created_from_dependencies: bool = False


def make_env_name(path: str, all_env_names: list[str], kind: str) -> str:
    """Generate a unique environment name based on path, existing
    names, and kind.

    Parameters
    ----------
    path : str
        Path to the environment spec file.
    all_env_names : list[str]
        List of existing environment names.
    kind : str
        Environment kind (e.g., "uv-venv", "conda", "renv", "julia").

    Returns
    -------
    str
        A unique environment name.
    """
    dirname = Path(path).parent.name
    # If this is the first env in the project, call it main
    if not all_env_names:
        return dirname or "main"
    # Name based on dirname if possible
    if dirname and dirname not in all_env_names:
        return dirname
    # Try a name based on the dirname and kind
    if dirname and dirname in all_env_names:
        name = f"{dirname}-{kind}"
        if name not in all_env_names:
            return name
    # Otherwise increment a number after the kind
    n = 1
    name = f"{kind}{n}"
    while name in all_env_names:
        n += 1
        name = f"{kind}{n}"
    return name


def get_default_venv_prefix(envs: dict, path: str, name: str) -> str:
    """Return the default prefix for a venv or uv-venv environment.

    The prefix defaults to ``.venv`` in the same directory as ``path``,
    unless that location is already claimed by another environment, in which
    case the virtualenv is nested under ``.calkit/envs/{name}/.venv``. This
    is resolved on the fly so that the prefix need not be stored in
    ``calkit.yaml``.

    A location is considered claimed by another environment if it pins that
    explicit ``prefix``, or if it is a ``uv``, ``venv``, or ``uv-venv``
    environment whose ``.venv`` would live there (``uv`` always creates its
    virtualenv at ``.venv`` in its project directory, so a flexible venv
    yields to it). Sibling venvs that would otherwise collide all nest under
    their own name-scoped location, which is collision-free.

    Parameters
    ----------
    envs : dict
        All environments, keyed by name.
    path : str
        Path to the spec file the environment lives alongside.
    name : str
        Name of the environment being resolved, used both to exclude it from
        the claimed locations and for the nested fallback.

    Returns
    -------
    str
        A POSIX-style prefix that does not collide with another environment.
    """
    base = os.path.join(os.path.dirname(path), ".venv")
    # Collect .venv locations claimed by the other environments
    claimed = set()
    for other_name, env in envs.items():
        if other_name == name:
            continue
        prefix = env.get("prefix")
        if prefix is not None:
            claimed.add(os.path.normpath(prefix))
        elif env.get("kind") in ("uv", "venv", "uv-venv"):
            other_dir = os.path.dirname(env.get("path", ""))
            claimed.add(os.path.normpath(os.path.join(other_dir, ".venv")))
    # Nest under .calkit/envs/{name} if the default location is taken
    if os.path.normpath(base) in claimed:
        base = os.path.join(".calkit", "envs", name, ".venv")
    return Path(base).as_posix()


def get_venv_activate_cmd(prefix: str, system: str | None = None) -> str:
    """Get the shell command that activates the virtualenv at ``prefix``.

    Prefixes are kept POSIX-style, but cmd reads a forward slash as the start
    of a switch, so it takes ``.calkit/envs/x/.venv`` for a command named
    ``.calkit``. Hand Windows native separators instead.
    """
    import shlex

    if system is None:
        system = platform.system()
    if system == "Windows":
        script_path = prefix.replace("/", "\\") + "\\Scripts\\activate"
        # Quoted only when needed, e.g., a project in "My Drive"
        if any(c in script_path for c in " &()^"):
            return f'"{script_path}"'
        return script_path
    return f". {shlex.quote(prefix + '/bin/activate')}"


def env_from_name_or_path(
    name_or_path: str | None = None,
    ck_info: dict | None = None,
    path_only: bool = False,
    language: str | None = None,
) -> EnvDetectResult:
    """Get an environment from its name or path.

    Names take precedence.

    Parameters
    ----------
    name_or_path : str | None
        Name or path of the environment. If None and language is provided,
        will search for or create a docker environment for that language.
    ck_info : dict | None
        Calkit info dict. If None, will be loaded from calkit.yaml.
    path_only : bool
        Only match on path, not name.
    language : str | None
        Language/tool to detect docker environment for (e.g., "latex").
        Only used if name_or_path is None.

    Returns
    -------
    EnvDetectResult
        Environment detection result.
    """
    # Load config and environment list
    if ck_info is None:
        ck_info = calkit.load_calkit_info()
    envs = ck_info.get("environments", {})
    all_env_names = list(envs.keys())
    # Handle language-based environment detection
    # This will usually use a spec path, not a name in ck_info
    if name_or_path is None and language is not None:
        # Look for a docker environment matching the language
        for env_name, env in envs.items():
            if language.lower() == "latex" and env.get("kind") == "texlive":
                return EnvDetectResult(name=env_name, env=env, exists=True)
            if env.get("kind") == "docker":
                image = env.get("image", "").lower()
                # Check if this looks like a language environment
                if language.lower() in image or f"{language}mk" in image:
                    return EnvDetectResult(name=env_name, env=env, exists=True)
        # Only LaTeX gets a default environment created
        if language.lower() == "latex":
            from calkit.environments.texlive import DEFAULT_ENVIRONMENT

            return EnvDetectResult(
                name="latex",
                env=dict(DEFAULT_ENVIRONMENT),
                exists=False,
            )
        # For shell language, use _system environment
        if language.lower() == "shell":
            return EnvDetectResult(
                name="_system",
                env={"kind": "system"},
                exists=True,
            )
        # For other languages, try to detect a default environment
        default_env = detect_default_env(ck_info=ck_info, language=language)
        if default_env:
            return default_env
        raise ValueError(
            f"Could not find or create environment for language: {language}"
        )
    # Require either name_or_path or language
    if name_or_path is None:
        raise ValueError("Either name_or_path or language must be provided")
    # Check if environment exists by name or path
    for env_name, env in envs.items():
        if (not path_only and env_name == name_or_path) or env.get(
            "path"
        ) == name_or_path:
            return EnvDetectResult(name=env_name, env=env, exists=True)
    # Check for nested environments like mycluster:mypython
    if name_or_path.count(COMPOSITE_ENV_SEP) == 1 and not path_only:
        outer_env_name, sub_env_name = name_or_path.split(COMPOSITE_ENV_SEP)
        outer_env = envs.get(outer_env_name)
        if outer_env and env_can_be_outer(outer_env_name, envs):
            # Look for an inner environment with the given name and path
            for sub_name, sub_env in envs.items():
                if (not path_only and sub_name == sub_env_name) or sub_env.get(
                    "path"
                ) == sub_env_name:
                    return EnvDetectResult(
                        name=sub_name,
                        env=sub_env,
                        exists=True,
                        outer=EnvDetectResult(
                            name=outer_env_name, env=outer_env, exists=True
                        ),
                    )
    # Handle special _system environment
    if name_or_path == "_system":
        return EnvDetectResult(
            name="_system",
            env={"kind": "system"},
            exists=True,
        )
    # Check if name_or_path is a file and detect environment type
    env_path = _as_posix_path(name_or_path)
    if os.path.isfile(env_path):
        if env_path.endswith("requirements.txt"):
            # TODO: Detect if uv is installed, and use a plain venv if not
            # The prefix is left unset and resolved on the fly at check/run
            # time via get_default_venv_prefix
            return EnvDetectResult(
                name=make_env_name(env_path, all_env_names, kind="uv-venv"),
                env={
                    "kind": "uv-venv",
                    "path": env_path,
                    "python": DEFAULT_PYTHON_VERSION,
                },
                exists=False,
            )
        elif env_path.endswith(".yml") or env_path.endswith(".yaml"):
            # This is probably a Conda env
            with open(env_path) as f:
                env_spec = calkit.ryaml.load(f)
            if "dependencies" not in env_spec:
                raise ValueError(
                    f"Could not detect environment from: {name_or_path}"
                )
            return EnvDetectResult(
                name=env_spec.get(
                    "name",
                    make_env_name(env_path, all_env_names, kind="conda"),
                ),
                env={"kind": "conda", "path": env_path},
                exists=False,
            )
        elif env_path.endswith("pyproject.toml"):
            # This is a uv project env
            return EnvDetectResult(
                name=make_env_name(env_path, all_env_names, kind="uv"),
                env={
                    "kind": "uv",
                    "path": env_path,
                },
                exists=False,
            )
        elif env_path.endswith("pixi.toml"):
            # This is a pixi env
            return EnvDetectResult(
                name=make_env_name(env_path, all_env_names, kind="pixi"),
                env={
                    "kind": "pixi",
                    "path": env_path,
                },
                exists=False,
            )
        elif env_path.endswith("package.json"):
            # Bun's if it's been locked with Bun
            env_dir = os.path.dirname(env_path)
            kind = (
                "bun"
                if os.path.isfile(os.path.join(env_dir, "bun.lock"))
                else "npm"
            )
            return EnvDetectResult(
                name=make_env_name(env_path, all_env_names, kind=kind),
                env={"kind": kind, "path": env_path},
                exists=False,
            )
        elif env_path.endswith("Project.toml"):
            # This is a Julia env
            return EnvDetectResult(
                name=make_env_name(env_path, all_env_names, kind="julia"),
                env={
                    "kind": "julia",
                    "path": env_path,
                    "julia": _get_julia_version(),
                },
                exists=False,
            )
        elif env_path.endswith("DESCRIPTION"):
            # This is an R renv environment
            return EnvDetectResult(
                name=make_env_name(env_path, all_env_names, kind="renv"),
                env={"kind": "renv", "path": env_path},
                exists=False,
            )
        elif env_path.endswith("flake.nix"):
            # This is a Nix flake environment
            return EnvDetectResult(
                name=make_env_name(env_path, all_env_names, kind="nix"),
                env={"kind": "nix", "path": env_path},
                exists=False,
            )
        elif "dockerfile" in env_path.lower():
            # This is a Docker env
            project_name = calkit.detect_project_name(prepend_owner=False)
            env_name = make_env_name(env_path, all_env_names, kind="docker")
            image_name = f"{project_name}-{env_name}"
            return EnvDetectResult(
                name=env_name,
                env={
                    "kind": "docker",
                    "path": env_path,
                    "image": image_name,
                },
                exists=False,
            )
    raise ValueError(f"Environment could not be detected from: {name_or_path}")


def env_from_name_and_or_path(
    name: str | None, path: str | None, ck_info: dict | None = None
) -> EnvDetectResult:
    """Detect an environment from its name and/or path."""
    if ck_info is None:
        ck_info = calkit.load_calkit_info()
    envs = ck_info.get("environments", {})
    path = _as_posix_path(path) if path else None
    named = get_env(name, envs) if name else None
    if name and named is not None:
        if path and _as_posix_path(named.get("path", "")) != path:
            raise ValueError(
                f"Environment '{name}' exists but has a different path "
                f"('{named.get('path')}') than provided ('{path}')"
            )
        return EnvDetectResult(name=name, env=named, exists=True)
    # Detect composite environments
    if name and name.count(COMPOSITE_ENV_SEP) == 1:
        outer_env_name, sub_env_name = name.split(COMPOSITE_ENV_SEP)
        outer_env = envs.get(outer_env_name)
        if outer_env and env_can_be_outer(outer_env_name, envs):
            # Look for a sub-environment with the given name and path
            for sub_name, sub_env in envs.items():
                if (sub_name == sub_env_name) or (
                    path and _as_posix_path(sub_env.get("path", "")) == path
                ):
                    return EnvDetectResult(
                        name=sub_name,
                        env=sub_env,
                        exists=True,
                        outer=EnvDetectResult(
                            name=outer_env_name, env=outer_env, exists=True
                        ),
                    )
    if path:
        res = env_from_name_or_path(
            name_or_path=path, ck_info=ck_info, path_only=True
        )
        if name:
            res.name = name
        return res
    # If we have neither name nor path, we can only detect the environment
    # if there's only one
    default = detect_default_env(ck_info=ck_info)
    if default:
        return default
    raise ValueError(
        f"Environment could not be detected from name: {name} "
        f"and/or path: {path}"
    )


def env_from_notebook_path(
    notebook_path: str, ck_info: dict | None = None
) -> EnvDetectResult:
    """Detect an environment for a notebook based on its path.

    First we look in pipeline stages, then in the notebooks list.
    """
    if ck_info is None:
        ck_info = calkit.load_calkit_info()
    notebook_path = _as_posix_path(notebook_path)
    stages = ck_info.get("pipeline", {}).get("stages", {})
    envs = ck_info.get("environments", {})
    for stage in stages.values():
        if (
            stage.get("kind") == "jupyter-notebook"
            and _as_posix_path(stage.get("notebook_path", "")) == notebook_path
        ):
            env_name = stage.get("environment")
            if env_name:
                env = envs.get(env_name)
                if env:
                    return EnvDetectResult(name=env_name, env=env, exists=True)
    for nb in ck_info.get("notebooks", []):
        if _as_posix_path(nb.get("path", "")) == notebook_path:
            env_name = nb.get("environment")
            if env_name:
                env = envs.get(env_name)
                if env:
                    return EnvDetectResult(name=env_name, env=env, exists=True)
    # Fall back to default env if possible
    default = detect_default_env(ck_info=ck_info)
    if default:
        return default
    raise ValueError(
        f"Environment could not be detected for notebook path: {notebook_path}"
    )


def detect_default_env(
    ck_info: dict | None = None, language: str | None = None
) -> EnvDetectResult | None:
    """Detect a default environment for the project.

    First, if the project has a single environment, we use that. Otherwise,
    we look for a single typical env spec file.

    Parameters
    ----------
    ck_info : dict | None
        Calkit info dict. If None, will be loaded from calkit.yaml.
    language : str | None
        Language to filter environments by when multiple environments exist.
    """
    if ck_info is None:
        ck_info = calkit.load_calkit_info()
    envs = ck_info.get("environments", {})
    if len(envs) == 1:
        env_name, env = next(iter(envs.items()))
        return EnvDetectResult(name=env_name, env=env, exists=True)
    elif len(envs) > 1:
        return
    # Look for typical env spec files in order
    # There must only be one, however, otherwise the default is ambiguous
    # Filter by language if provided
    if language:
        language_lower = language.lower()
        if language_lower == "python":
            env_spec_paths = [
                "pyproject.toml",
                "requirements.txt",
                "environment.yml",
                "pixi.toml",
            ]
        elif language_lower == "julia":
            env_spec_paths = ["Project.toml"]
        elif language_lower == "r":
            env_spec_paths = ["DESCRIPTION", "environment.yml", "pixi.toml"]
        elif language_lower == "shell":
            env_spec_paths = ["Dockerfile"]
        elif language_lower == "matlab":
            env_spec_paths = ["Dockerfile"]
        else:
            # For other languages, use generic list
            env_spec_paths = [
                "pyproject.toml",
                "requirements.txt",
                "environment.yml",
                "Dockerfile",
                "Project.toml",
                "renv.lock",
                "pixi.toml",
            ]
    else:
        # No language specified, use generic list
        env_spec_paths = [
            "pyproject.toml",
            "requirements.txt",
            "environment.yml",
            "Dockerfile",
            "Project.toml",
            "DESCRIPTION",
            "pixi.toml",
            "flake.nix",
        ]
    present = os.listdir(".")
    present_env_specs = [p for p in env_spec_paths if p in present]
    if len(present_env_specs) == 1:
        return env_from_name_or_path(
            present_env_specs[0], ck_info=ck_info, path_only=True
        )


def create_nix_flake_content(
    packages: list[str],
    description: str | None = None,
    nixpkgs_url: str = "github:NixOS/nixpkgs/nixos-unstable",
) -> str:
    """Generate a minimal flake.nix exposing a default dev shell.

    The flake builds a ``devShells.default`` containing the requested
    packages from nixpkgs, available on the common Linux + macOS systems.
    Reproducibility comes from ``flake.lock``, which pins the nixpkgs
    revision and is generated by ``nix flake lock`` after writing this
    file.
    """
    pkgs_block = "\n".join(f"            {p}" for p in packages)
    desc = description or "Calkit-managed Nix dev environment"
    desc_escaped = desc.replace('"', '\\"')
    return f"""{{
  description = "{desc_escaped}";

  inputs.nixpkgs.url = "{nixpkgs_url}";

  outputs = {{ self, nixpkgs }}:
    let
      systems = [
        "x86_64-linux"
        "aarch64-linux"
        "x86_64-darwin"
        "aarch64-darwin"
      ];
      forAllSystems = f:
        nixpkgs.lib.genAttrs systems (system: f nixpkgs.legacyPackages.${{system}});
    in {{
      devShells = forAllSystems (pkgs: {{
        default = pkgs.mkShell {{
          packages = with pkgs; [
{pkgs_block}
          ];
        }};
      }});
    }};
}}
"""


def add_packages_to_nix_flake(
    flake_path: str, packages: list[str]
) -> list[str]:
    """Add ``packages`` to a flake.nix's ``packages = with pkgs; [ ... ]``
    list, preserving formatting and skipping packages already present.

    Designed for flakes produced by ``calkit new nix-env``. If the anchor
    can't be found (e.g. the user hand-rolled a structurally different
    flake), raises ``ValueError`` so the caller can tell the user to edit
    manually rather than corrupting their file.

    Returns the list of packages actually inserted.
    """
    import re

    with open(flake_path) as f:
        lines = f.readlines()
    anchor_re = re.compile(r"packages\s*=\s*with\s+pkgs\s*;\s*\[")
    close_re = re.compile(r"^\s*\]\s*;")
    start = next(
        (i for i, line in enumerate(lines) if anchor_re.search(line)), None
    )
    if start is None:
        raise ValueError(
            f"Could not find 'packages = with pkgs; [' in {flake_path}; "
            "add packages manually."
        )
    end = next(
        (j for j in range(start + 1, len(lines)) if close_re.match(lines[j])),
        None,
    )
    if end is None:
        raise ValueError(
            f"Could not find closing ']' for packages list in {flake_path}."
        )
    # Collect existing entries (ignore blanks + comments) and pick up the
    # indent from the first real entry so inserted lines match.
    existing: set[str] = set()
    inner_indent: str | None = None
    for k in range(start + 1, end):
        stripped = lines[k].strip()
        if not stripped or stripped.startswith("#"):
            continue
        existing.add(stripped)
        if inner_indent is None:
            indent_match = re.match(r"^(\s*)", lines[k])
            inner_indent = indent_match.group(1) if indent_match else ""
    if inner_indent is None:
        # Empty list -- derive indent from the closing bracket + 2 spaces.
        close_indent_match = re.match(r"^(\s*)", lines[end])
        close_indent = (
            close_indent_match.group(1) if close_indent_match else ""
        )
        inner_indent = close_indent + "  "
    added: list[str] = []
    new_entries = []
    for pkg in packages:
        if pkg in existing:
            continue
        new_entries.append(f"{inner_indent}{pkg}\n")
        existing.add(pkg)
        added.append(pkg)
    if not new_entries:
        return added
    lines[end:end] = new_entries
    with open(flake_path, "w") as f:
        f.writelines(lines)
    return added


def create_python_requirements_content(dependencies: list[str]) -> str:
    """Generate requirements.txt file content from a list of dependencies.

    Parameters
    ----------
    dependencies : list[str]
        List of package names.

    Returns
    -------
    str
        The requirements.txt file content.
    """
    return "\n".join(dependencies) if dependencies else ""


def create_uv_pyproject_content(
    dependencies: list[str],
    project_name: str | None = None,
    python_version: str = DEFAULT_PYTHON_VERSION,
) -> str:
    """Generate a minimal pyproject.toml for a uv environment.

    Parameters
    ----------
    dependencies : list[str]
        List of package names.
    project_name : str | None
        Name of the project. If None, uses the detected project name.
    python_version : str
        Python version to include in requires-python.

    Returns
    -------
    str
        The pyproject.toml file content.
    """
    if project_name is None:
        project_name = calkit.detect_project_name(prepend_owner=False)
    content = "[project]\n"
    content += f'name = "{project_name}"\n'
    content += 'version = "0.1.0"\n'
    content += f'requires-python = ">={python_version}"\n'
    if dependencies:
        content += "dependencies = [\n"
        for dep in sorted(dependencies):
            content += f'  "{dep}",\n'
        content += "]\n"
    return content


def _resolve_julia_package_uuids(
    package_names: list[str],
) -> dict[str, str]:
    """Resolve Julia package names to their UUIDs using Pkg registry.

    Parameters
    ----------
    package_names : list[str]
        List of Julia package names to resolve.

    Returns
    -------
    dict[str, str]
        Dictionary mapping package names to their UUIDs.
        If a package UUID cannot be resolved, it is omitted.
    """
    if not package_names:
        return {}
    # Create Julia script to query Pkg registry for UUIDs
    # This safely handles packages that don't exist
    julia_code = """
using Pkg
using Pkg.Registry

packages = split(ARGS[1], ",")
registries = Pkg.Registry.reachable_registries()
if isempty(registries)
    Pkg.Registry.add("General")
    registries = Pkg.Registry.reachable_registries()
end

for pkg in packages
    for reg in registries
        found = false
        # Scan the registry's own package table rather than calling a
        # lookup helper; Pkg.Registry.find was removed in Julia 1.12, and
        # calling it failed for every package, silently.
        for (uuid, entry) in reg.pkgs
            if entry.name == pkg
                println(pkg * "=" * string(uuid))
                found = true
                break
            end
        end
        found && break
    end
end
"""
    try:
        # Write Julia script to temp file since passing long code via
        # command line can be problematic
        with tempfile.NamedTemporaryFile(
            mode="w",
            suffix=".jl",
            delete=False,
        ) as f:
            f.write(julia_code)
            script_path = f.name
        # Run Julia with the script
        result = subprocess.run(
            [
                calkit.julia.get_julia_exe(),
                script_path,
                ",".join(package_names),
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        # Clean up temp file
        try:
            os.unlink(script_path)
        except FileNotFoundError:
            pass
        if result.returncode != 0:
            # If Julia fails, return empty dict to fall back
            return {}
        # Parse output: each line is "package=uuid"
        uuids = {}
        for line in result.stdout.strip().split("\n"):
            if "=" in line:
                parts = line.strip().split("=", 1)
                if len(parts) == 2:
                    pkg, uuid = parts
                    uuids[pkg.strip()] = uuid.strip()
        return uuids
    except (subprocess.TimeoutExpired, FileNotFoundError, Exception):
        # If Julia is not available or times out, return empty dict
        return {}


def create_conda_environment_content(
    dependencies: list[str],
    project_name: str | None = None,
    python_version: str = DEFAULT_PYTHON_VERSION,
) -> str:
    """Generate a minimal environment.yml for a conda environment.

    Parameters
    ----------
    dependencies : list[str]
        List of package names.
    project_name : str | None
        Name of the environment. If None, uses the detected project name.
    python_version : str
        Python version to request.

    Returns
    -------
    str
        The environment.yml file content.
    """
    if project_name is None:
        project_name = calkit.detect_project_name(prepend_owner=False)
    content = f"name: {project_name}\n"
    content += "channels:\n  - conda-forge\n"
    content += "dependencies:\n"
    content += f"  - python={python_version}\n"
    for dep in sorted(dependencies):
        if dep.lower().startswith("python") and dep[6:7] in (
            "",
            "=",
            ">",
            "<",
        ):
            continue
        content += f"  - {dep}\n"
    return content


def create_julia_project_file_content(
    dependencies: list[str],
    project_name: str = "environment",
    known_uuids: dict[str, str] | None = None,
) -> str:
    """Generate Julia Project.toml file content from a list of dependencies.

    Parameters
    ----------
    dependencies : list[str]
        List of package names.
    project_name : str
        Name of the Julia project.
    known_uuids : dict[str, str], optional
        UUIDs already known by package name, e.g., from the existing
        Project.toml, which aren't looked up again.

    Returns
    -------
    str
        The Project.toml file content with [deps] section populated
        with UUIDs if they're known or Julia is available. Otherwise,
        includes package names in comments.
    """
    content = f'name = "{project_name}"\n'
    version = "0.1.0"
    content += f'version = "{version}"\n\n'
    if not dependencies:
        return content
    # A package's UUID never changes, so only unknown ones are looked up
    # in Julia's Pkg registry, which needs Julia and is slow to start
    uuids = {p: u for p, u in (known_uuids or {}).items() if p in dependencies}
    unknown = [p for p in dependencies if p not in uuids]
    if unknown:
        uuids |= _resolve_julia_package_uuids(unknown)
    if uuids:
        # We have UUIDs, create proper [deps] section
        content += "[deps]\n"
        for pkg in sorted(dependencies):
            if pkg in uuids:
                content += f'{pkg} = "{uuids[pkg]}"\n'
        return content
    else:
        # Fallback: Julia not available or registry lookup failed
        # Include package names in comments for manual addition
        content += "[deps]\n"
        content += "# Dependencies (add with Julia's Pkg.add):\n"
        content += "# " + ", ".join(sorted(dependencies)) + "\n"
        return content


def create_r_description_content(
    dependencies: list[str], project_name: str | None = None
) -> str:
    """Generate R DESCRIPTION file content listing dependencies.

    This creates a minimal DESCRIPTION file that renv can work with.

    Parameters
    ----------
    dependencies : list[str]
        List of R package names.
    project_name : str | None
        Name for the DESCRIPTION's ``Package`` field. It is sanitized into a
        valid R package name (letters, numbers and dots, starting with a
        letter). Falls back to the detected project name, then to
        ``CalkitProject``.

    Returns
    -------
    str
        The DESCRIPTION file content.
    """
    if project_name is None:
        project_name = calkit.detect_project_name(prepend_owner=False)
    # Valid R package names may only contain letters, numbers and dots, and
    # must start with a letter, so replace anything else (e.g. hyphens) with a
    # dot and prefix a letter if needed
    package_name = re.sub(r"[^A-Za-z0-9.]+", ".", project_name).strip(".")
    if not package_name or not package_name[0].isalpha():
        package_name = "Calkit." + package_name if package_name else "Calkit"
    content = f"""Package: {package_name}
Version: 0.0.1
Title: Auto-generated R environment
"""
    if dependencies:
        if len(dependencies) == 1:
            content += f"Imports: {dependencies[0]}\n"
        else:
            # Format with first package on same line, rest indented
            content += f"Imports: {dependencies[0]},\n"
            for i, dep in enumerate(dependencies[1:], 1):
                if i < len(dependencies) - 1:
                    content += f"    {dep},\n"
                else:
                    content += f"    {dep}\n"
    return content


def extract_dependencies_from_spec_file(
    spec_path: str, language: str | None = None
) -> list[str]:
    """Extract dependencies from an environment spec file.

    Parameters
    ----------
    spec_path : str
        Path to the spec file (requirements.txt, Project.toml, etc.).
    language : str | None
        Language hint to help identify the format. If None, will be inferred
        from the file path.

    Returns
    -------
    list[str]
        List of package/dependency names.
    """
    if not os.path.exists(spec_path):
        return []
    try:
        with open(spec_path, "r", encoding="utf-8") as f:
            content = f.read()
    except (IOError, UnicodeDecodeError):
        return []
    # Determine format from filename if not provided
    if language is None:
        if spec_path.endswith("requirements.txt"):
            language = "python-requirements"
        elif spec_path.endswith("pyproject.toml"):
            language = "python-pyproject"
        elif spec_path.endswith("Project.toml"):
            language = "julia"
        elif spec_path.endswith("DESCRIPTION"):
            language = "r"
        elif spec_path.endswith("environment.yml"):
            language = "conda"
    dependencies: list[str] = []
    if language in ["python-requirements"]:
        # Parse requirements.txt
        for line in content.split("\n"):
            line = line.strip()
            if line and not line.startswith("#"):
                # Extract package name (before any version specifiers)
                pkg = line.split("[")[0].split("==")[0].split(">=")[0]
                pkg = pkg.split("<=")[0].split(">")[0].split("<")[0]
                pkg = pkg.split("~=")[0].strip()
                if pkg:
                    dependencies.append(pkg)
    elif language == "python-pyproject":
        # Parse pyproject.toml to extract dependencies
        try:
            data = toml.loads(content)
            project_deps = data.get("project", {}).get("dependencies", [])
            for dep in project_deps:
                # Extract package name (before any version specifiers)
                pkg = dep.split("[")[0].split("==")[0].split(">=")[0]
                pkg = pkg.split("<=")[0].split(">")[0].split("<")[0]
                pkg = pkg.split("~=")[0].strip()
                if pkg:
                    dependencies.append(pkg)
        except Exception:
            pass
    elif language == "julia":
        # Parse Julia Project.toml for [deps] section
        try:
            data = toml.loads(content)
            # Package names are the keys in the [deps] section
            deps_section = data.get("deps", {})
            if isinstance(deps_section, dict):
                dependencies = list(deps_section.keys())
        except Exception:
            pass
    elif language == "r":
        # Parse R DESCRIPTION file for Imports/Depends fields,
        # correctly handling multi-line (continued) fields where
        # continuation lines start with whitespace.
        lines = content.splitlines()
        i = 0
        while i < len(lines):
            raw_line = lines[i]
            stripped = raw_line.lstrip()
            if stripped.startswith(("Imports:", "Depends:")):
                # Extract the text after the field name and colon
                _, after_colon = stripped.split(":", 1)
                pkg_chunks: list[str] = [after_colon.strip()]
                # Collect continuation lines that start with whitespace
                j = i + 1
                while j < len(lines) and (
                    lines[j].startswith(" ") or lines[j].startswith("\t")
                ):
                    pkg_chunks.append(lines[j].strip())
                    j += 1
                # Join all chunks into a single dependency string
                pkg_str = " ".join(pkg_chunks)
                # Split on commas to get individual package entries
                pkgs = [p.strip() for p in pkg_str.split(",") if p.strip()]
                for pkg in pkgs:
                    # Remove version specifications if present
                    pkg = pkg.split("(", 1)[0].strip()
                    if pkg:
                        dependencies.append(pkg)
                # Continue parsing from the first non-continuation line
                i = j
                continue
            i += 1
    elif language == "conda":
        # Parse conda environment.yml
        try:
            data = yaml.safe_load(content)
            deps = data.get("dependencies", [])
            for dep in deps:
                if isinstance(dep, str):
                    # Extract package name (before version spec)
                    pkg = dep.split("==")[0].split(">=")[0].split("<=")[0]
                    pkg = pkg.split("=")[0].strip()
                    if "::" in pkg:
                        pkg = pkg.split("::", 1)[1]
                    if pkg:
                        dependencies.append(pkg)
                elif isinstance(dep, dict):
                    # Handle pip dependencies nested as {pip: [...]}
                    pip_deps = dep.get("pip", [])
                    for pip_dep in pip_deps:
                        if isinstance(pip_dep, str):
                            pkg = (
                                pip_dep.split("==")[0]
                                .split(">=")[0]
                                .split("<=")[0]
                                .split("[")[0]
                                .strip()
                            )
                            if "::" in pkg:
                                pkg = pkg.split("::", 1)[1]
                            if pkg:
                                dependencies.append(pkg)
        except Exception:
            pass
    # Remove duplicates and sort
    return sorted(list(set(dependencies)))


def env_has_superset_dependencies(
    env: dict,
    required_deps: list[str],
    env_spec_path: str | None = None,
    strict: bool = False,
) -> bool:
    """Check if an environment has a superset of required dependencies.

    Parameters
    ----------
    env : dict
        Environment dict from calkit.yaml with 'kind' and 'path' keys.
    required_deps : list[str]
        List of required dependencies to check for.
    env_spec_path : str | None
        Path to the environment spec file. If None, will use env.get("path").
    strict : bool
        If True, require the spec file to exist and have extractable
        dependencies. If False, be optimistic when spec file doesn't exist.

    Returns
    -------
    bool
        True if the environment contains all required dependencies,
        False otherwise.
    """
    if not required_deps:
        # No dependencies to check, so any environment works
        return True
    if env_spec_path is None:
        env_spec_path = env.get("path")
    if not env_spec_path:
        # No path to check
        if strict:
            return False
        return True
    if not os.path.exists(env_spec_path):
        # Spec file doesn't exist
        if strict:
            # Strict mode: can't verify, so reject
            return False
        # Optimistic mode: assume it might work
        return True
    # Extract dependencies from the environment's spec file
    env_deps = extract_dependencies_from_spec_file(env_spec_path)
    if not env_deps:
        # Couldn't extract dependencies (or file is empty)
        if strict:
            # Strict mode: can't verify, so reject
            return False
        # Optimistic mode: assume it might work
        return True
    # Check if env_deps is a superset of required_deps
    # (case-insensitive comparison for package names)
    env_deps_lower = {dep.lower() for dep in env_deps}
    required_deps_lower = {dep.lower() for dep in required_deps}
    transitive = {
        "jupyter": {"ipykernel"},
        "pandas": {"numpy"},
    }
    for base, provides in transitive.items():
        if base in env_deps_lower:
            env_deps_lower.update(provides)
    return required_deps_lower.issubset(env_deps_lower)


def detect_env_for_stage(
    stage: dict,
    environment: str | None = None,
    ck_info: dict | None = None,
    language: str | None = None,
) -> EnvForStageResult:
    """Detect or create an environment for a pipeline stage.

    This function first attempts to detect an existing environment. If that
    fails, it detects dependencies from the stage and creates an environment
    spec file.

    Parameters
    ----------
    stage : dict
        The pipeline stage dict with 'kind' and script/notebook paths.
    environment : str | None
        Optional environment name or path to use. If None, will be detected.
    ck_info : dict | None
        Calkit info dict. If None, will be loaded from calkit.yaml.
    language : str | None
        Language hint for environment detection.

    Returns
    -------
    EnvForStageResult
        Result containing environment info, spec path, content,
        and dependencies.
    """
    from calkit.detect import (
        detect_dependencies_from_notebook,
        detect_julia_dependencies,
        detect_python_dependencies,
        detect_r_dependencies,
        language_from_notebook,
    )

    if ck_info is None:
        ck_info = calkit.load_calkit_info()
    # Get existing environment names
    envs = ck_info.get("environments", {})
    all_env_names = list(envs.keys())
    # Generic shell commands should run on the host when no env is set.
    if environment is None and stage.get("kind") == "shell-command":
        return EnvForStageResult(
            name="_system",
            env={"kind": "system"},
            exists=True,
            spec_path=None,
            dependencies=[],
            created_from_dependencies=False,
        )
    # 1) If stage has an environment, use that
    if environment is not None:
        res = env_from_name_or_path(
            name_or_path=environment, ck_info=ck_info, language=language
        )
        return EnvForStageResult(
            name=res.name,
            env=res.env,
            exists=res.exists,
            spec_path=res.env.get("path"),
            dependencies=[],
            created_from_dependencies=False,
        )
    # Infer stage language if not provided
    stage_kind = stage.get("kind")
    stage_language = language
    if stage_language is None:
        if stage_kind == "jupyter-notebook":
            stage_language = (
                language_from_notebook(stage["notebook_path"]) or "python"
            )
        elif stage_kind == "python-script":
            stage_language = "python"
        elif stage_kind == "r-script":
            stage_language = "r"
        elif stage_kind == "julia-script":
            stage_language = "julia"
        elif stage_kind == "latex":
            stage_language = "latex"
        elif stage_kind in ["matlab-script", "matlab-command"]:
            stage_language = "matlab"
        elif stage_kind in ["shell-script", "shell-command"]:
            stage_language = "shell"
    language_kinds = {
        "python": ["uv", "uv-venv", "venv", "conda", "pixi"],
        "r": ["renv", "conda", "pixi"],
        "julia": ["julia"],
        "matlab": ["matlab", "matlab-docker", "octave"],
        "latex": ["docker", "texlive"],
        "shell": ["system"],
    }
    preferred_kinds = (
        language_kinds.get(stage_language, []) if stage_language else []
    )
    is_first_env_for_language = not any(
        env.get("kind") in preferred_kinds for env in envs.values()
    )
    # Stages with analyzable content where we should check dependencies before
    # reusing existing environments
    analyzable_stages = {
        "jupyter-notebook",
        "python-script",
        "r-script",
        "julia-script",
        "shell-script",
    }
    # Initialize detected_dependencies so it's available throughout function
    detected_dependencies: list[str] = []
    # For analyzable stages, detect dependencies and check if existing
    # environments satisfy them
    if stage_language and stage_kind in analyzable_stages:
        if stage_kind == "python-script":
            detected_dependencies = detect_python_dependencies(
                script_path=stage["script_path"]
            )
        elif stage_kind == "r-script":
            detected_dependencies = detect_r_dependencies(
                script_path=stage["script_path"]
            )
        elif stage_kind == "julia-script":
            detected_dependencies = detect_julia_dependencies(
                script_path=stage["script_path"]
            )
        elif stage_kind == "jupyter-notebook":
            notebook_lang = language_from_notebook(stage["notebook_path"])
            detected_dependencies = detect_dependencies_from_notebook(
                stage["notebook_path"], language=notebook_lang
            )
        elif stage_kind == "matlab-script":
            # MATLAB detection if needed
            detected_dependencies = []
        elif stage_kind == "shell-script":
            # Shell script detection if needed
            detected_dependencies = []

        # Check if any existing environment has all these dependencies
        matching_envs = [
            (name, env)
            for name, env in envs.items()
            if env.get("kind") in preferred_kinds
        ]
        if matching_envs and detected_dependencies:
            # Check if any matching environment has all required dependencies
            # Use strict mode: only reuse if we can verify the deps are satisfied
            for env_name, env in sorted(
                matching_envs, key=lambda item: item[0]
            ):
                if env_has_superset_dependencies(
                    env, detected_dependencies, strict=True
                ):
                    env_name = cast(str, env_name)
                    return EnvForStageResult(
                        name=env_name,
                        env=env,
                        exists=True,
                        spec_path=env.get("path"),
                        dependencies=detected_dependencies,
                        created_from_dependencies=False,
                    )
            # No existing environment has verified dependencies, fall through to create
        # If no matching environment found or no dependencies detected,
        # fall through to create one from dependencies
    # 2) If there is already an environment for the stage language (for
    # non-analyzable stages or analyzable stages with no match), use that
    if stage_language and stage_kind not in analyzable_stages:
        matching_envs = [
            (name, env)
            for name, env in envs.items()
            if env.get("kind") in preferred_kinds
        ]
        if matching_envs:
            env_name, env = sorted(matching_envs, key=lambda item: item[0])[0]
            env_name = cast(str, env_name)
            return EnvForStageResult(
                name=env_name,
                env=env,
                exists=True,
                spec_path=env.get("path"),
                dependencies=[],
                created_from_dependencies=False,
            )
        if stage_language == "matlab":
            return EnvForStageResult(
                name="_system",
                env={"kind": "system"},
                exists=True,
                spec_path=None,
                dependencies=[],
                created_from_dependencies=False,
            )
    # 3) If a typical env spec exists for the stage language, use that
    # (fallback for analyzable stages if no existing environment matched)
    if stage_language:
        if stage_language == "latex":
            res = env_from_name_or_path(
                name_or_path=None,
                ck_info=ck_info,
                language=stage_language,
            )
            return EnvForStageResult(
                name=res.name,
                env=res.env,
                exists=res.exists,
                spec_path=res.env.get("path"),
                dependencies=[],
                created_from_dependencies=False,
            )
        spec_candidates = {
            "python": [
                "pyproject.toml",
                "requirements.txt",
                "environment.yml",
                "env/*.yml",
                "envs/*.yml",
                "pixi.toml",
            ],
            "r": [
                "DESCRIPTION",
                "environment.yml",
                "env/*.yml",
                "envs/*.yml",
                "pixi.toml",
            ],
            "julia": ["Project.toml"],
            "shell": ["Dockerfile"],
        }
        for spec_path in spec_candidates.get(stage_language, []):
            if "*" in spec_path:
                matches = sorted(glob.glob(spec_path))
                if matches:
                    spec_path = matches[0]
                else:
                    continue
            if os.path.isfile(spec_path):
                res = env_from_name_or_path(
                    name_or_path=spec_path,
                    ck_info=ck_info,
                    language=stage_language,
                )
                # For analyzable stages with detected dependencies, verify the
                # spec file has all required packages before reusing
                if stage_kind in analyzable_stages:
                    # Detect dependencies for this stage if not already done
                    if not detected_dependencies:
                        if stage_kind == "python-script":
                            detected_dependencies = detect_python_dependencies(
                                script_path=stage["script_path"]
                            )
                        elif stage_kind == "r-script":
                            detected_dependencies = detect_r_dependencies(
                                script_path=stage["script_path"]
                            )
                        elif stage_kind == "julia-script":
                            detected_dependencies = detect_julia_dependencies(
                                script_path=stage["script_path"]
                            )
                        elif stage_kind == "jupyter-notebook":
                            notebook_lang = language_from_notebook(
                                stage["notebook_path"]
                            )
                            detected_dependencies = (
                                detect_dependencies_from_notebook(
                                    stage["notebook_path"],
                                    language=notebook_lang,
                                )
                            )
                    # Only reuse if it has all the dependencies (strict mode)
                    if (
                        detected_dependencies
                        and not env_has_superset_dependencies(
                            res.env,
                            detected_dependencies,
                            spec_path,
                            strict=True,
                        )
                    ):
                        # This spec file doesn't have all deps, try next
                        # candidate
                        continue
                return EnvForStageResult(
                    name=res.name,
                    env=res.env,
                    exists=res.exists,
                    spec_path=res.env.get("path"),
                    dependencies=[],
                    created_from_dependencies=False,
                )
    dependencies: list[str] = []
    spec_path: str | None = None
    spec_content: str | None = None
    env_name: str | None = None
    env_dict: dict = {}
    # Detect dependencies based on stage kind
    if stage["kind"] == "python-script":
        dependencies = detect_python_dependencies(
            script_path=stage["script_path"]
        )
        project_name = calkit.detect_project_name(prepend_owner=False)
        # Generate unique environment name
        if is_first_env_for_language:
            temp_path = "pyproject.toml"
            env_name = make_env_name(temp_path, all_env_names, kind="uv")
            spec_path = "pyproject.toml"
            spec_content = create_uv_pyproject_content(dependencies)
            env_dict = {
                "kind": "uv",
                "path": spec_path,
            }
        else:
            temp_path = ".calkit/envs/py/pyproject.toml"
            env_name = make_env_name(temp_path, all_env_names, kind="uv")
            spec_path = f".calkit/envs/{env_name}/pyproject.toml"
            spec_content = create_uv_pyproject_content(
                dependencies,
                project_name=f"{project_name}-{env_name}",
            )
            env_dict = {
                "kind": "uv",
                "path": spec_path,
            }
    elif stage["kind"] == "r-script":
        dependencies = detect_r_dependencies(script_path=stage["script_path"])
        # Generate unique environment name
        if is_first_env_for_language:
            temp_path = "DESCRIPTION"
            env_name = make_env_name(temp_path, all_env_names, kind="renv")
            spec_path = "DESCRIPTION"
        else:
            temp_path = ".calkit/envs/r/DESCRIPTION"
            env_name = make_env_name(temp_path, all_env_names, kind="renv")
            spec_path = f".calkit/envs/{env_name}/DESCRIPTION"
        spec_content = create_r_description_content(dependencies)
        env_dict = {
            "kind": "renv",
            "path": spec_path,
        }
    elif stage["kind"] == "julia-script":
        dependencies = detect_julia_dependencies(
            script_path=stage["script_path"]
        )
        project_name = calkit.detect_project_name(prepend_owner=False)
        # Generate unique environment name
        if is_first_env_for_language:
            temp_path = "Project.toml"
            env_name = make_env_name(temp_path, all_env_names, kind="julia")
            spec_path = "Project.toml"
            julia_env_name = project_name
        else:
            temp_path = ".calkit/envs/julia/Project.toml"
            env_name = make_env_name(temp_path, all_env_names, kind="julia")
            spec_path = f".calkit/envs/{env_name}/Project.toml"
            julia_env_name = f"{project_name}-{env_name}"
        spec_content = create_julia_project_file_content(
            dependencies, project_name=julia_env_name
        )
        env_dict = {
            "kind": "julia",
            "path": spec_path,
            "julia": _get_julia_version(),
        }
    elif stage["kind"] == "jupyter-notebook":
        notebook_lang = language_from_notebook(stage["notebook_path"])
        dependencies = detect_dependencies_from_notebook(
            stage["notebook_path"], language=notebook_lang
        )
        if notebook_lang == "python" or notebook_lang is None:
            project_name = calkit.detect_project_name(prepend_owner=False)
            # Add ipykernel for Jupyter notebook support
            if "ipykernel" not in dependencies:
                dependencies.append("ipykernel")
            # Generate unique environment name
            if is_first_env_for_language:
                temp_path = "pyproject.toml"
                env_name = make_env_name(temp_path, all_env_names, kind="uv")
                spec_path = "pyproject.toml"
                spec_content = create_uv_pyproject_content(dependencies)
                env_dict = {
                    "kind": "uv",
                    "path": spec_path,
                }
            else:
                temp_path = ".calkit/envs/py/pyproject.toml"
                env_name = make_env_name(temp_path, all_env_names, kind="uv")
                spec_path = f".calkit/envs/{env_name}/pyproject.toml"
                spec_content = create_uv_pyproject_content(
                    dependencies,
                    project_name=f"{project_name}-{env_name}",
                )
                env_dict = {
                    "kind": "uv",
                    "path": spec_path,
                }
        elif notebook_lang == "r":
            # Add IRkernel for Jupyter notebook support
            if "IRkernel" not in dependencies:
                dependencies.append("IRkernel")
            # Generate unique environment name
            if is_first_env_for_language:
                temp_path = "DESCRIPTION"
                env_name = make_env_name(temp_path, all_env_names, kind="renv")
                spec_path = "DESCRIPTION"
            else:
                temp_path = ".calkit/envs/r/DESCRIPTION"
                env_name = make_env_name(temp_path, all_env_names, kind="renv")
                spec_path = f".calkit/envs/{env_name}/DESCRIPTION"
            spec_content = create_r_description_content(dependencies)
            env_dict = {
                "kind": "renv",
                "path": spec_path,
            }
        elif notebook_lang == "julia":
            # Add IJulia for Jupyter notebook support
            if "IJulia" not in dependencies:
                dependencies.append("IJulia")
            project_name = calkit.detect_project_name(prepend_owner=False)
            # Generate unique environment name
            if is_first_env_for_language:
                temp_path = "Project.toml"
                env_name = make_env_name(
                    temp_path, all_env_names, kind="julia"
                )
                spec_path = "Project.toml"
                julia_env_name = project_name
            else:
                temp_path = ".calkit/envs/julia/Project.toml"
                env_name = make_env_name(
                    temp_path, all_env_names, kind="julia"
                )
                spec_path = f".calkit/envs/{env_name}/Project.toml"
                julia_env_name = f"{project_name}-{env_name}"
            spec_content = create_julia_project_file_content(
                dependencies, project_name=julia_env_name
            )
            env_dict = {
                "kind": "julia",
                "path": spec_path,
                "julia": _get_julia_version(),
            }
    if not spec_path or not env_name:
        raise ValueError(
            f"Could not create environment for stage kind: {stage.get('kind')}"
        )
    return EnvForStageResult(
        name=env_name,
        env=env_dict,
        exists=False,
        spec_path=spec_path,
        spec_content=spec_content,
        dependencies=dependencies,
        created_from_dependencies=True,
    )


def relock(env_name: str, env: dict) -> None:
    """Rebuild an environment from its spec and write a fresh lock.

    Tools with an upgrade command of their own run it. Otherwise the locks
    are removed and the environment is rebuilt from scratch, since a check
    with a lock in place reproduces the lock rather than the spec. If any
    of it fails, the old locks are put back, so a failed relock leaves the
    environment pinned where it was.
    """
    import typer

    from calkit.cli import raise_error
    from calkit.cli.check import check_environment

    kind = env.get("kind")
    spec_path = env.get("path") or ""
    env_dir = os.path.dirname(spec_path) or "."
    if kind in SCHEDULER_KINDS:
        typer.echo(
            f"Environment '{env_name}' is locked to its configuration in "
            "calkit.yaml, so there is nothing to relock"
        )
        return
    upgrade_cmd = None
    if kind == "uv":
        upgrade_cmd = ["uv", "lock", "--upgrade"]
    elif kind == "pixi":
        # Named, since a directory can hold more than one manifest
        upgrade_cmd = ["pixi", "update"]
        if spec_path:
            upgrade_cmd += ["--manifest-path", os.path.abspath(spec_path)]
    elif kind in ("npm", "bun"):
        from calkit.environments import javascript

        try:
            upgrade_cmd = javascript.get_relock_cmd(env)
        except RuntimeError as e:
            raise_error(f"Environment '{env_name}': {e}")
    elif kind == "nix":
        upgrade_cmd = [
            "nix",
            "--extra-experimental-features",
            "nix-command flakes",
            "flake",
            "update",
        ]
    # Every lock, including other platforms' and legacy ones, since a check
    # falls back to any of them
    lock_fpaths = []
    if kind == "docker":
        from calkit.environments import docker as env_docker

        lock_fpaths = env_docker.get_lock_fpaths(env_name, as_posix=False)
    elif kind == "conda":
        lock_fpaths = get_all_conda_lock_fpaths(env_name, as_posix=False)
    elif kind in ("venv", "uv-venv"):
        lock_fpaths = get_all_venv_lock_fpaths(env_name, as_posix=False)
    elif kind == "renv":
        renv_dir = env_dir if spec_path.endswith("DESCRIPTION") else spec_path
        lock_fpaths = [os.path.join(renv_dir or ".", "renv.lock")]
    elif kind == "julia":
        # Julia falls back to this when there's no manifest for its version
        lock_fpaths = [os.path.join(env_dir, "Manifest.toml")]
    for legacy in (False, True):
        try:
            fpath = get_env_lock_fpath(
                env=env, env_name=env_name, as_posix=False, legacy=legacy
            )
        except ValueError as e:
            raise_error(f"Environment '{env_name}': {e}")
        if fpath is not None:
            lock_fpaths.append(fpath)
    lock_fpaths = list(dict.fromkeys(lock_fpaths))
    old_locks: dict[str, bytes | None] = {}
    for fpath in lock_fpaths:
        if os.path.isfile(fpath):
            with open(fpath, "rb") as f:
                old_locks[fpath] = f.read()
        else:
            old_locks[fpath] = None
    try:
        if kind == "texlive":
            from calkit.environments import texlive as env_texlive

            # Rather than removing the lock, which would drop the packages
            # builds added
            typer.echo(f"Relocking environment '{env_name}'")
            env_texlive.relock(env_name, env)
            check_environment(env_name=env_name, verbose=True)
            return
        if upgrade_cmd is not None:
            typer.echo(f"Running: {' '.join(upgrade_cmd)}")
            if subprocess.run(upgrade_cmd, cwd=env_dir).returncode != 0:
                raise_error(f"Failed to relock environment '{env_name}'")
            typer.echo(f"Checking environment '{env_name}'")
            check_environment(env_name=env_name, verbose=True)
            return
        for fpath, content in old_locks.items():
            if content is not None:
                typer.echo(f"Removing lock file: {fpath}")
                os.remove(fpath)
        typer.echo(f"Relocking environment '{env_name}'")
        check_environment(env_name=env_name, verbose=True, force=True)
    except BaseException:
        # Including an exit from raise_error or Ctrl-C partway through
        for fpath, content in old_locks.items():
            if content is None:
                if os.path.isfile(fpath):
                    os.remove(fpath)
                continue
            os.makedirs(os.path.dirname(fpath) or ".", exist_ok=True)
            with open(fpath, "wb") as f:
                f.write(content)
        typer.echo(
            f"Relocking environment '{env_name}' failed, so its old locks "
            "were put back",
            err=True,
        )
        raise


# Kinds whose commands run as local processes with the environment's PATH,
# where Calkit's own interpreter can be run to see what that PATH resolves
APP_CHECK_ENV_KINDS = ("uv", "uv-venv", "venv", "conda", "pixi")


def is_app_required(
    app: str, ck_info: dict, stage: dict | None = None
) -> bool:
    """Whether the project, or the stage, lists an app as a requirement,
    so a copy installed outside its environment is expected."""
    import calkit
    from calkit.core import _normalize_requirement

    reqs = list(calkit.get_requirements(ck_info) or [])
    reqs += list((stage or {}).get("requirements") or [])
    for req in reqs:
        try:
            normalized = _normalize_requirement(req)
        except ValueError:
            continue
        if normalized.get("kind") == "app" and normalized.get("name") == app:
            return True
    return False


def check_app_in_env(
    app: str,
    env_name: str,
    ck_info: dict,
    stage: dict | None = None,
    wdir: str | None = None,
    check_env: bool = False,
) -> str | None:
    """Return what's wrong with where an app comes from in an environment,
    or None if nothing is.

    An app a stage runs belongs in its environment, like any other tool, so
    the same version runs on every machine, unless the project or stage
    lists it as a requirement, saying one installed on the machine is
    expected. It's in the environment if the environment's PATH resolves
    it somewhere other than PATH outside it does, which also sees through a
    launcher, e.g., Pixi's for a global install. Only environments that run
    commands locally are checked. The '_system' environment is this
    machine, so there it only has to be installed, which counts one in an
    environment active here, since that's what runs. With ``check_env``,
    the environment is checked first, which creates it if it's missing.
    """

    def get_path_outside_active_env() -> str:
        """PATH without the environment active in this process, if any,
        e.g., under 'uv run' or 'pixi run', or in a shell that activated it,
        so an app from it isn't mistaken for one installed on the machine.
        """
        active = [
            os.environ.get("VIRTUAL_ENV"),
            os.environ.get("PIXI_PROJECT_ROOT")
            and os.environ.get("CONDA_PREFIX"),
        ]
        if os.environ.get("CONDA_DEFAULT_ENV") not in (None, "base"):
            active.append(os.environ.get("CONDA_PREFIX"))
        prefixes = [os.path.realpath(p) for p in active if p]
        dirs = os.environ.get("PATH", "").split(os.pathsep)
        return os.pathsep.join(
            d
            for d in dirs
            if not any(
                os.path.realpath(d) == p
                or os.path.realpath(d).startswith(p + os.sep)
                for p in prefixes
            )
        )

    if is_app_required(app, ck_info, stage):
        return None
    if env_name == "_system":
        if shutil.which(app) is None:
            return (
                f"'{app}' isn't installed on this machine; install it, or "
                "use an environment that provides it"
            )
        return None
    fix = (
        f"add it to the environment, or list '{app}' in the project's "
        "requirements"
    )
    env = (ck_info.get("environments") or {}).get(env_name)
    if not isinstance(env, dict) or env.get("kind") not in (
        APP_CHECK_ENV_KINDS
    ):
        return None
    where = f"isn't in environment '{env_name}'"
    system_path = shutil.which(app, path=get_path_outside_active_env())
    res = subprocess.run(
        [sys.executable, "-m", "calkit", "xenv", "-n", env_name]
        + ([] if check_env else ["--no-check"])
        + ["--", sys.executable, "-c"]
        + ["import shutil, sys; print(shutil.which(sys.argv[1]) or '')"]
        + [app],
        capture_output=True,
        text=True,
        cwd=wdir,
    )
    if res.returncode != 0:
        errors = (res.stderr or res.stdout).strip().splitlines()
        return (
            f"Couldn't run a command in environment '{env_name}' to find "
            f"'{app}'" + (f": {errors[-1]}" if errors else "")
        )
    lines = res.stdout.strip().splitlines()
    env_path = (lines[-1].strip() if lines else "") or None
    if env_path is None:
        return f"'{app}' {where}; {fix}"
    if system_path is not None and os.path.realpath(
        env_path
    ) == os.path.realpath(system_path):
        return (
            f"'{app}' {where}, so the one installed on this machine "
            f"({system_path}) would be used; {fix}"
        )
    return None
