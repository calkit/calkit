"""JavaScript environments, installed with npm or Bun from a package.json.

Packages go in ``node_modules`` beside the package.json and are locked in
the package manager's lock file there, which works on every platform. A
command in one finds the packages' programs, e.g., ``mmdc``, first on PATH.
A Bun environment runs JavaScript with Bun, including programs written for
Node, so it doesn't need Node installed.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

KINDS = ("npm", "bun")
LOCK_FNAMES = {"npm": "package-lock.json", "bun": "bun.lock"}


def get_env_dir(env: dict) -> str:
    """Return the directory of an environment's package.json."""
    return os.path.dirname(env.get("path") or "") or "."


def get_lock_fpath(env: dict) -> str:
    """Return the path of an environment's lock file."""
    return os.path.join(get_env_dir(env), LOCK_FNAMES[env["kind"]])


def get_modules_dir(env: dict) -> str:
    """Return the directory an environment's packages are installed in."""
    return os.path.join(get_env_dir(env), "node_modules")


def get_exe_path(kind: str) -> str:
    """Return the path of the package manager, which on Windows can be a
    ``.cmd`` that can only be run by its full name.

    Raises ``RuntimeError`` if it isn't installed.
    """
    app = "npm" if kind == "npm" else "bun"
    exe = shutil.which(app)
    if exe is None:
        raise RuntimeError(f"{app} isn't installed")
    return exe


def get_install_args(kind: str) -> list[str]:
    """Return the arguments that keep an install's output to what it did."""
    return ["--no-audit", "--no-fund"] if kind == "npm" else []


def ignore_modules(env: dict) -> None:
    """Make an environment's ``node_modules``, ignored by Git, as uv does for
    a virtual environment, so the project doesn't have to ignore it."""
    os.makedirs(get_modules_dir(env), exist_ok=True)
    gitignore_fpath = os.path.join(get_modules_dir(env), ".gitignore")
    if not os.path.isfile(gitignore_fpath):
        with open(gitignore_fpath, "w", newline="\n") as f:
            f.write("*\n")


def create_spec(path: str, name: str) -> None:
    """Write a package.json with no dependencies."""
    # npm wants a lowercase name without spaces
    pkg_name = "".join(
        c if c.isalnum() or c in "-_." else "-" for c in name.lower()
    )
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump({"name": pkg_name, "private": True}, f, indent=2)
        f.write("\n")


def add_packages(env: dict, packages: list[str]) -> None:
    """Add packages to an environment's package.json, installing them and
    updating its lock.

    Raises ``RuntimeError`` if that fails.
    """
    kind = env["kind"]
    verb = "install" if kind == "npm" else "add"
    cmd = [get_exe_path(kind), verb] + get_install_args(kind) + packages
    # npm's a .cmd on Windows, so a version range's '>' would be a redirect
    run_cmd: list[str] | str = (
        get_cmd_exe_line(cmd) if cmd[0].lower().endswith(".cmd") else cmd
    )
    if subprocess.run(run_cmd, cwd=get_env_dir(env)).returncode != 0:
        raise RuntimeError(f"Failed to add packages: {' '.join(packages)}")
    ignore_modules(env)


def check(env_name: str, env: dict, verbose: bool = False) -> None:
    """Install an environment's packages as locked, locking them first if
    the package.json changed or there's no lock yet.

    Raises ``RuntimeError`` if that fails.
    """
    kind = env["kind"]
    env_dir = get_env_dir(env)
    if not os.path.isfile(env.get("path") or ""):
        raise RuntimeError(
            f"Environment '{env_name}' has no package.json at "
            f"'{env.get('path')}'"
        )
    cmd = [get_exe_path(kind), "install"] + get_install_args(kind)
    if verbose:
        print(f"Running command: {cmd}", file=sys.stderr)
    if subprocess.run(cmd, cwd=env_dir).returncode != 0:
        raise RuntimeError(f"Failed to install environment '{env_name}'")
    # npm makes none without packages, but it's what says it's installed
    ignore_modules(env)


def get_bin_dirs(env: dict) -> list[str]:
    """Return the directories an environment puts first on PATH."""

    def get_node_shim_dir() -> str | None:
        """Return a directory with a ``node`` that's Bun, so programs written
        for Node run with Bun, or None if one can't be made here.

        Bun acts as Node when it's run by that name, as it does for its own
        ``bun run``.
        """
        import calkit

        bun_exe = shutil.which("bun")
        if bun_exe is None:
            return None
        bun_exe = os.path.realpath(bun_exe)
        # A new Bun gets its own, since a hard link keeps the old one
        st = os.stat(bun_exe)
        key = hashlib.sha256(
            f"{bun_exe}:{st.st_size}:{st.st_mtime_ns}".encode()
        ).hexdigest()[:16]
        shim_dir = os.path.join(calkit.get_user_home(), ".calkit", "bun", key)
        node_fname = "node.exe" if sys.platform == "win32" else "node"
        node_fpath = os.path.join(shim_dir, node_fname)
        if os.path.exists(node_fpath):
            return shim_dir
        os.makedirs(shim_dir, exist_ok=True)
        tmp_fpath = f"{node_fpath}.{os.getpid()}.tmp"
        # Windows only allows symlinks in developer mode, but a hard link works
        # on the same drive
        for link in (os.symlink, os.link):
            try:
                link(bun_exe, tmp_fpath)
                os.replace(tmp_fpath, node_fpath)
                return shim_dir
            except OSError:
                continue
        return None

    bin_dirs = [os.path.abspath(os.path.join(get_modules_dir(env), ".bin"))]
    if env["kind"] == "bun" and (shim_dir := get_node_shim_dir()):
        bin_dirs.append(shim_dir)
    return bin_dirs


def get_run_env_vars(env: dict, env_vars: dict | None = None) -> dict:
    """Return the environmental variables a command in an environment gets.

    These are ``env_vars``, by default this process's, with the packages'
    programs first on PATH, and the packages importable from scripts outside
    the package.json's folder. Bun can't find scoped packages, e.g.,
    ``@mermaid-js/mermaid-cli``, that way.
    """

    def node_has_import_hooks(node_exe: str) -> bool:
        """Whether a Node can register module hooks with ``--import``, which
        takes 18.19 or 20.6 and later."""
        try:
            out = subprocess.check_output([node_exe, "--version"], text=True)
            version = tuple(
                int(p) for p in out.strip().lstrip("v").split(".")[:2]
            )
        except (OSError, subprocess.CalledProcessError, ValueError):
            return False
        return version >= (20, 6) or (18, 19) <= version < (19, 0)

    env_vars = dict(os.environ if env_vars is None else env_vars)
    env_vars["PATH"] = os.pathsep.join(
        get_bin_dirs(env) + [env_vars.get("PATH", "")]
    )
    env_vars["NODE_PATH"] = os.pathsep.join(
        [os.path.abspath(get_modules_dir(env))]
        + ([env_vars["NODE_PATH"]] if env_vars.get("NODE_PATH") else [])
    )
    # Node's ES modules ignore NODE_PATH, unlike Bun's, so a hook resolves
    # from it, with Node versions that can load one
    node_exe = shutil.which("node", path=env_vars["PATH"])
    if env["kind"] == "npm" and node_exe and node_has_import_hooks(node_exe):
        register_url = Path(
            os.path.join(
                os.path.dirname(__file__), "node_path", "register.mjs"
            )
        ).as_uri()
        env_vars["NODE_OPTIONS"] = " ".join(
            [f"--import={register_url}"]
            + (
                [env_vars["NODE_OPTIONS"]]
                if env_vars.get("NODE_OPTIONS")
                else []
            )
        )
    # Bun would otherwise fetch a package that isn't installed into its own
    # cache, rather than fail, so a script could run with unlocked packages
    if env["kind"] == "bun":
        env_vars["BUN_OPTIONS"] = " ".join(
            ["--no-install"]
            + (
                [env_vars["BUN_OPTIONS"]]
                if env_vars.get("BUN_OPTIONS")
                else []
            )
        )
    return env_vars


def get_relock_cmd(env: dict) -> list[str]:
    """Return the command that updates an environment's packages to the
    latest versions its package.json allows."""
    return [get_exe_path(env["kind"]), "update"] + get_install_args(
        env["kind"]
    )


def get_cmd_exe_line(cmd: list[str]) -> str:
    """Return the command line that runs a ``.cmd`` program, e.g., an npm
    package's on Windows, with ``cmd`` as its arguments.

    ``cmd.exe`` runs these, and would take, e.g., the ``>`` in ``>=1`` as a
    redirect, so such arguments are quoted, which it leaves to the program.
    """

    def quote(arg: str) -> str:
        if arg and not re.search(r'[\s&|<>^()"]', arg):
            return arg
        # Backslashes before a quote, or the closing one, are doubled
        escaped = re.sub(
            r'(\\*)("|$)',
            lambda m: m[1] * 2 + ('\\"' if m[2] else ""),
            arg,
        )
        return f'"{escaped}"'

    return " ".join(quote(arg) for arg in cmd)
