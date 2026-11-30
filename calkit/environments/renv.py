"""R environments managed with renv, and the R they run with."""

from __future__ import annotations

import functools
import json
import os
import re
import shutil
import subprocess

# Packages R itself comes with, which renv doesn't lock
BASE_PACKAGES = {
    "R",
    "base",
    "compiler",
    "datasets",
    "grDevices",
    "graphics",
    "grid",
    "methods",
    "parallel",
    "splines",
    "stats",
    "stats4",
    "tcltk",
    "tools",
    "utils",
}


def read_lock(env_dir: str) -> dict:
    """The contents of an environment's ``renv.lock``, if it has one that can
    be read.
    """
    try:
        with open(os.path.join(env_dir, "renv.lock"), encoding="utf-8") as f:
            lock = json.load(f)
    except (OSError, ValueError):
        return {}
    return lock if isinstance(lock, dict) else {}


def get_locked_r_version(env_dir: str) -> str | None:
    """The R version an environment was locked with."""
    version = (read_lock(env_dir).get("R") or {}).get("Version")
    return version if isinstance(version, str) and version else None


def satisfies(version: str, wanted: str) -> bool:
    """Whether an R version is the one wanted, e.g., 4.5.2 for 4.5."""
    parts = str(wanted).split(".")
    return version.split(".")[: len(parts)] == parts


def can_stand_in(version: str, wanted: str, r_version: str | None) -> bool:
    """Whether an R version does for the one wanted, which it does with the
    same minor version, what packages are installed for, unless it isn't
    what's declared.
    """
    minor = ".".join(wanted.split(".")[:2])
    return satisfies(version, minor) and (
        r_version is None or satisfies(version, r_version)
    )


def get_wanted_r_version(
    env_dir: str, r_version: str | None = None
) -> str | None:
    """The R version an environment needs, if it says.

    That's the one it was locked with, unless ``r_version``, what it declares
    in ``calkit.yaml``, is another.
    """
    locked = get_locked_r_version(env_dir)
    if r_version and not (locked and satisfies(locked, r_version)):
        return str(r_version)
    return locked


def get_missing_packages(env_dir: str) -> list[str]:
    """Packages an environment's ``DESCRIPTION`` names that aren't locked."""
    from calkit.environments.core import extract_dependencies_from_spec_file

    locked = set(read_lock(env_dir).get("Packages") or {})
    declared = extract_dependencies_from_spec_file(
        os.path.join(env_dir, "DESCRIPTION"), language="r"
    )
    return sorted(set(declared) - locked - BASE_PACKAGES)


@functools.lru_cache
def get_r_version(rscript: str) -> str | None:
    """The version of R an ``Rscript`` belongs to."""
    try:
        result = subprocess.run(
            [rscript, "--version"],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    # Older versions print it to stderr
    match = re.search(
        r"version (\d+(?:\.\d+)+)", result.stdout + result.stderr
    )
    return match.group(1) if match else None


def run_rig(*args: str) -> list[dict]:
    """Run rig, which installs R versions, returning the R installations it
    prints, or none if it isn't installed or fails.
    """
    from calkit.install import find

    rig = find("rig")
    if rig is None or not can_use_rig(rig):
        return []
    try:
        result = subprocess.run(
            [rig, *args, "--json"], stdout=subprocess.PIPE, text=True
        )
        found = json.loads(result.stdout) if result.returncode == 0 else []
    except (OSError, ValueError):
        # Including another program of the same name
        return []
    found = found if isinstance(found, list) else [found]
    return [r for r in found if isinstance(r, dict)]


def find_rscript(
    env_dir: str, r_version: str | None = None, install: bool = False
) -> str | None:
    """Find the ``Rscript`` of the R an environment needs.

    One that only differs from it in its patch version does. With
    ``install``, it's installed if there's neither and rig, which can do
    that, is.
    """

    def rscript_of(installation: dict) -> str | None:
        binary = installation.get("binary")
        if not isinstance(binary, str):
            return None
        name = "Rscript.exe" if os.name == "nt" else "Rscript"
        path = os.path.join(os.path.dirname(binary), name)
        return path if os.path.isfile(path) else None

    wanted = get_wanted_r_version(env_dir, r_version)
    on_path = shutil.which("Rscript")
    if wanted is None:
        return on_path
    version = get_r_version(on_path) if on_path else None
    if version is not None and satisfies(version, wanted):
        return on_path
    # In a user's own folder, so it never asks for a password
    mode = [] if os.environ.get("RIG_MODE") else ["--user"]
    installed = run_rig("list", *mode)
    if mode:
        installed += run_rig("list", "--admin")
    stand_in = None
    if version is not None and can_stand_in(version, wanted, r_version):
        stand_in = on_path
    for installation in installed:
        found = str(installation.get("version") or "")
        rscript = rscript_of(installation)
        if rscript is None:
            continue
        if satisfies(found, wanted):
            return rscript
        if stand_in is None and can_stand_in(found, wanted, r_version):
            stand_in = rscript
    if stand_in is not None or not install:
        return stand_in
    # Without becoming the R that's run outside of Calkit
    added = run_rig("add", *mode, "--no-default", "--without-path", wanted)
    for installation in added:
        found = str(installation.get("version") or "")
        rscript = rscript_of(installation)
        if rscript is not None and satisfies(found, wanted):
            return rscript
    return None


@functools.lru_cache
def can_use_rig(rig: str) -> bool:
    """Whether a program named rig is the one that installs R, and recent
    enough to do it for another program.
    """
    try:
        result = subprocess.run(
            [rig, "add", "--help"], capture_output=True, text=True, timeout=30
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return "--without-path" in result.stdout


def describe_missing_r(env_dir: str, r_version: str | None = None) -> str:
    """What to say if an environment's R isn't installed."""
    from calkit.install import find

    wanted = get_wanted_r_version(env_dir, r_version)
    if wanted is None:
        return "R not installed"
    rig = find("rig")
    if rig is None:
        fix = "run 'calkit install rig' so Calkit can install it"
    elif not can_use_rig(rig):
        fix = f"update rig ({rig}) so Calkit can install it"
    else:
        fix = f"rig failed to install it; run 'rig add {wanted}' to see why"
    return f"R {wanted} not installed; {fix}"


def get_required_app(env: dict) -> str:
    """The app an environment needs to be built here, which is rig if it's
    needed to install the R version, or otherwise R itself.
    """
    from calkit.install import find

    env_dir = os.path.dirname(str(env.get("path") or "")) or "."
    r_version = env.get("r")
    wanted = get_wanted_r_version(env_dir, r_version)
    if wanted is None:
        return "Rscript"
    if find("rig") is None:
        on_path = shutil.which("Rscript")
        version = get_r_version(on_path) if on_path else None
        if version is not None and can_stand_in(version, wanted, r_version):
            return "Rscript"
    return "rig"
