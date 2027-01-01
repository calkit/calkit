"""Calkit's Apptainer environments: building, locking, and running images,
including ones made from other kinds of environments, for running them where
only a container can be brought along, e.g., an HTCondor job.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import posixpath
import re
import shlex
import shutil
import subprocess
from collections.abc import Iterable
from pathlib import Path

import typer

import calkit

# Images are private to the machine, since they're built for its architecture
IMAGES_DIR = os.path.join(".calkit", "local", "apptainer")
# The kinds of environments an image can be made from
CONTAINERIZABLE_KINDS = (
    "apptainer",
    "conda",
    "docker",
    "uv",
    "uv-venv",
    "venv",
)
UV_BASE_IMAGE = "ghcr.io/astral-sh/uv:0.12.11-trixie-slim"
MICROMAMBA_BASE_IMAGE = "mambaorg/micromamba:2-debian12-slim"
# Where an environment is put in an image made from it, out of the way of
# the home and working directories, which are mounted over
IMAGE_ENV_DIR = "/opt/calkit/env"


def get_registry_digest(image: str) -> str | None:
    """Get the digest a registry has for a ``docker://`` or ``oras://``
    image, or None if it can't be read, e.g., without access to it.

    Asked of the registry directly, since Apptainer can't say, and machines
    that have it often don't have Docker. For an image with more than one
    architecture it's the digest of them all, so it's the same everywhere.
    """
    import base64

    import requests

    from calkit.core import get_user_home
    from calkit.docker import split_image_ref

    registry, name, tag, digest = split_image_ref(image.split("://", 1)[1])
    if digest is not None:
        return digest
    host = registry or "docker.io"
    if host == "docker.io":
        host = "registry-1.docker.io"
        if "/" not in name:
            name = f"library/{name}"
    # Logins 'apptainer registry login' and 'docker login' save
    basic = None
    for fpath in [
        os.path.join(get_user_home(), ".apptainer", "docker-config.json"),
        os.path.join(get_user_home(), ".docker", "config.json"),
    ]:
        try:
            with open(fpath) as f:
                auths = json.load(f).get("auths") or {}
        except (OSError, ValueError, AttributeError):
            continue
        key = registry or "https://index.docker.io/v1/"
        entry = auths.get(str(key)) or {}
        if basic is None and entry.get("auth"):
            user, _, password = (
                base64.b64decode(entry["auth"]).decode().partition(":")
            )
            basic = (user, password)
    url = f"https://{host}/v2/{name}/manifests/{tag or 'latest'}"
    headers = {
        "Accept": ", ".join(
            [
                "application/vnd.oci.image.index.v1+json",
                "application/vnd.docker.distribution.manifest.list.v2+json",
                "application/vnd.oci.image.manifest.v1+json",
                "application/vnd.docker.distribution.manifest.v2+json",
            ]
        )
    }
    try:
        resp = requests.head(url, headers=headers, timeout=30)
        if resp.status_code == 401:
            challenge = resp.headers.get("WWW-Authenticate", "")
            scheme, _, params = challenge.partition(" ")
            if scheme.lower() == "bearer":
                fields = requests.utils.parse_dict_header(params)
                realm = fields.pop("realm")
                token_resp = requests.get(
                    realm, params=fields, auth=basic, timeout=30
                )
                token_resp.raise_for_status()
                data = token_resp.json()
                token = data.get("token") or data.get("access_token")
                headers["Authorization"] = f"Bearer {token}"
                resp = requests.head(url, headers=headers, timeout=30)
            else:
                resp = requests.head(
                    url, headers=headers, auth=basic, timeout=30
                )
        resp.raise_for_status()
    except (requests.RequestException, KeyError, ValueError):
        return None
    return resp.headers.get("Docker-Content-Digest")


def is_registry_image(image: str) -> bool:
    """Whether an image is in a registry that identifies it by a digest."""
    return image.startswith(("docker://", "oras://"))


def get_lock_data(env: dict, lock: dict | None = None) -> dict:
    """Get what identifies an environment's image, which is the same on
    every machine.

    An image from a registry is identified by its digest, kept from ``lock``
    if that's for the same image, so a tag that has since moved doesn't
    change what runs. One built from a definition file is identified by what
    it's built from, since building it twice doesn't give identical files.
    """
    data: dict = {}
    image = env.get("image")
    if env.get("path"):
        data["path"] = env["path"]
        data["path_md5"] = calkit.get_md5(env["path"])
        inputs = [
            i
            for i in env.get("inputs") or env.get("deps") or []
            if isinstance(i, str)
        ]
        if inputs:
            data["inputs"] = {i: calkit.get_md5(i) for i in sorted(inputs)}
    elif image and "://" not in image:
        data["image"] = image
        data["md5"] = calkit.get_md5(image)
    elif image:
        data["image"] = image
        if is_registry_image(image):
            if lock and lock.get("image") == image and lock.get("digest"):
                data["digest"] = lock["digest"]
            else:
                data["digest"] = get_registry_digest(image)
    else:
        raise ValueError("Must define 'image' or 'path'")
    if env.get("build_args"):
        data["build_args"] = env["build_args"]
    return data


def read_lock(env_name: str, env: dict, wdir: str | None = None) -> dict:
    """Read an environment's lock, which is empty if it isn't locked."""
    from calkit.environments import get_env_lock_fpath

    fpath = get_env_lock_fpath(env=env, env_name=env_name, wdir=wdir)
    try:
        with open(str(fpath)) as f:
            lock = json.load(f)
    except (OSError, ValueError):
        return {}
    return lock if isinstance(lock, dict) else {}


def get_image_path(
    env_name: str, env: dict, lock_data: dict, wdir: str | None = None
) -> str:
    """Get the path of the image for what identifies it.

    An image file that's part of the project is used where it is. Others are
    named after what they were made from, so one that exists is up to date,
    and a cache keyed by name, like the Open Science Data Federation's, never
    has an old one under the same name.
    """
    image = env.get("image")
    if image and "://" not in image and not env.get("path"):
        return os.path.join(wdir or "", image)
    key = json.dumps([lock_data, platform.machine()], sort_keys=True)
    fname = hashlib.sha256(key.encode()).hexdigest()[:16] + ".sif"
    return os.path.join(wdir or "", IMAGES_DIR, env_name, fname)


def is_built(env_name: str, env: dict, wdir: str | None = None) -> bool:
    """Whether the image an environment is locked to is on this machine."""
    lock = read_lock(env_name, env, wdir=wdir)
    return bool(lock) and os.path.isfile(
        get_image_path(env_name, env, lock, wdir=wdir)
    )


def lock_is_enough(env_name: str, env: dict) -> bool:
    """Whether an image can be made from an environment's lock on a machine
    that can't create the environment itself, e.g., one without Docker.
    """
    from calkit.environments import KIND_APPS, get_env_lock_fpath

    kind = str(env.get("kind"))
    if kind == "apptainer" or kind not in CONTAINERIZABLE_KINDS:
        return False
    app = KIND_APPS.get(kind)
    if app is None or shutil.which(app) is not None:
        return False
    return os.path.isfile(str(get_env_lock_fpath(env=env, env_name=env_name)))


def is_enough(
    env_name: str, env: dict, stages: Iterable[dict], envs: dict
) -> bool:
    """Whether an environment needn't be created here, since it's only used
    in HTCondor jobs, which run it from an image, and its lock is enough to
    make that.
    """
    from calkit.cli.scheduler import _mock_enabled
    from calkit.environments import COMPOSITE_ENV_SEP

    if _mock_enabled() or not lock_is_enough(env_name, env):
        return False
    used = [
        str(stage.get("environment")).partition(COMPOSITE_ENV_SEP)
        for stage in stages
    ]
    outer_names = [
        outer if inner else None
        for outer, _, inner in used
        if env_name in (outer, inner)
    ]
    return bool(outer_names) and all(
        name is not None
        and name != env_name
        and (envs.get(name) or {}).get("kind") == "htcondor"
        for name in outer_names
    )


def build_image(
    env_name: str,
    env: dict,
    lock_data: dict,
    rebuild: bool = False,
    verbose: bool = False,
) -> str:
    """Build or pull an environment's image if it isn't there, and return
    its path.

    Raises RuntimeError if it can't be.
    """
    fpath = get_image_path(env_name, env, lock_data)
    image = env.get("image")
    if image and "://" not in image and not env.get("path"):
        return fpath
    if os.path.isfile(fpath) and not rebuild:
        return fpath
    if shutil.which("apptainer") is None:
        raise RuntimeError(
            f"Environment '{env_name}' needs Apptainer, which isn't "
            "installed; see https://apptainer.org/docs/admin/latest/"
            "installation.html"
        )
    if env.get("path"):
        source = env["path"]
    elif lock_data.get("digest"):
        scheme, ref = str(image).split("://", 1)
        repo = calkit.docker.get_repo_from_ref(ref)
        source = f"{scheme}://{repo}@{lock_data['digest']}"
    else:
        source = str(image)
    calkit.ensure_local_dir()
    image_dir = os.path.dirname(fpath)
    os.makedirs(image_dir, exist_ok=True)
    # Put in place once it's whole, so an interrupted build isn't mistaken
    # for an image
    tmp_fpath = f"{fpath}.{os.getpid()}.tmp"
    cmd = ["apptainer", "build", "--force", *(env.get("build_args") or [])]
    cmd += [tmp_fpath, source]
    if verbose:
        typer.echo(f"Running command: {cmd}")
    try:
        subprocess.check_call(cmd)
        os.replace(tmp_fpath, fpath)
    except subprocess.CalledProcessError as e:
        raise RuntimeError(
            f"Failed to build the Apptainer image for '{env_name}' "
            f"from {source}"
        ) from e
    finally:
        if os.path.isfile(tmp_fpath):
            os.remove(tmp_fpath)
    # Images are large, so only the current one is kept
    for fname in os.listdir(image_dir):
        if fname.endswith(".sif") and fname != os.path.basename(fpath):
            os.remove(os.path.join(image_dir, fname))
    return fpath


def write_lock(env_name: str, env: dict) -> dict:
    """Lock an environment, which doesn't take Apptainer, and return what
    identifies its image.
    """
    from calkit.cli import warn
    from calkit.environments import get_env_lock_fpath

    lock_data = get_lock_data(env, lock=read_lock(env_name, env))
    if "digest" in lock_data and lock_data["digest"] is None:
        warn(
            f"Couldn't read the digest of {env['image']}, so environment "
            f"'{env_name}' isn't locked to a version of it"
        )
    lock_fpath = str(get_env_lock_fpath(env=env, env_name=env_name))
    os.makedirs(os.path.dirname(lock_fpath), exist_ok=True)
    calkit.core.write_if_changed(
        lock_fpath, json.dumps(lock_data, indent=2, sort_keys=True) + "\n"
    )
    return lock_data


def check(
    env_name: str, env: dict, rebuild: bool = False, verbose: bool = False
) -> str:
    """Lock an environment and build or pull its image, returning the
    image's path.

    Raises RuntimeError or ValueError if that can't be done.
    """
    lock_data = write_lock(env_name, env)
    return build_image(
        env_name, env, lock_data, rebuild=rebuild, verbose=verbose
    )


def get_env_vars(env: dict) -> dict[str, str]:
    """Get the variables set in an environment's container, which are its
    own and the project's.
    """
    env_vars = dict(env.get("env_vars") or {})
    env_vars.update(calkit.load_calkit_info().get("env_vars") or {})
    return {k: os.path.expandvars(str(v)) for k, v in env_vars.items()}


def run(
    env_name: str,
    env: dict,
    cmd: list[str],
    wdir: str | None = None,
    env_vars: dict[str, str] | None = None,
    verbose: bool = False,
) -> None:
    """Run a command in an environment's container, with the project mounted
    at its working directory.

    Like in a Docker environment, the machine's own variables and home
    directory are left out, so what's set up there can't change the result.
    """
    from calkit.cli import raise_error
    from calkit.cli.main.core import _to_shell_cmd

    if shutil.which("apptainer") is None:
        raise_error(
            f"Environment '{env_name}' needs Apptainer, which isn't installed"
        )
    fpath = get_image_path(env_name, env, read_lock(env_name, env))
    if not os.path.isfile(fpath):
        raise_error(
            f"Environment '{env_name}' has no image here; run "
            f"'calkit check env -n {env_name}'"
        )
    container_wdir = env.get("wdir") or "/work"
    all_env_vars = get_env_vars(env)
    for name in calkit.get_env_var_dep_names():
        if name in os.environ:
            all_env_vars[name] = os.environ[name]
    all_env_vars.update(env_vars or {})
    apptainer_cmd = ["apptainer", "exec", "--cleanenv", "--no-home"]
    if env.get("gpus"):
        apptainer_cmd.append("--nv")
    apptainer_cmd += [
        "--bind",
        f"{os.getcwd()}:{container_wdir}",
        "--pwd",
        posixpath.join(container_wdir, wdir) if wdir else container_wdir,
        *(env.get("args") or []),
        fpath,
        env.get("shell") or "sh",
        "-c",
        _to_shell_cmd(cmd),
    ]
    if verbose:
        typer.echo(f"Running command: {apptainer_cmd}")
    # Handed over this way since '--env' splits its values at commas
    process_env = os.environ | {
        f"APPTAINERENV_{k}": v for k, v in all_env_vars.items()
    }
    try:
        subprocess.check_call(apptainer_cmd, env=process_env)
    except subprocess.CalledProcessError as e:
        raise_error(
            "Failed to run in Apptainer environment: command exited with "
            f"status {e.returncode}"
        )


def make_equivalent_env(env_name: str, env: dict) -> dict:
    """Make an Apptainer environment that has what another one has, from its
    lock, writing its definition file.

    Raises ValueError if one can't be made from it.
    """
    from calkit.environments import docker as env_docker
    from calkit.environments import get_env_lock_fpath, get_uv_extras

    def installs_local_package() -> bool:
        # Its files would be missing from the image
        with open(lock_fpath, encoding="utf-8") as f:
            lock_text = f.read()
        if kind == "uv":
            return bool(
                re.search(
                    r"^source = \{ (editable|directory|path) = ",
                    lock_text,
                    re.MULTILINE,
                )
            )
        return bool(
            re.search(r"^[\s-]*(-e\s|\.|.*file:)", lock_text, re.MULTILINE)
        )

    kind = env.get("kind")
    if kind == "apptainer":
        return env
    if kind not in CONTAINERIZABLE_KINDS:
        raise ValueError(
            f"Can't make a container from environment '{env_name}' of kind "
            f"'{kind}', only from {', '.join(CONTAINERIZABLE_KINDS)}"
        )
    if env.get("with"):
        raise ValueError(
            f"Can't make a container from environment '{env_name}', since "
            "it has others composed into it using 'with'"
        )
    lock_fpath = str(get_env_lock_fpath(env=env, env_name=env_name))
    if kind == "docker":
        if env.get("path") and not env.get("registry"):
            raise ValueError(
                f"Can't make a container from environment '{env_name}', "
                "since its image is only on the machine that built it; set "
                "its 'registry', or use an 'apptainer' environment"
            )
        image = env_docker.get_image_name(env_name, env)
        if env.get("path"):
            prefix = env_docker.resolve_registry_prefix(env)
            image = calkit.docker.get_remote_image_ref(
                image, str(prefix), env_name
            )
        lock: dict | list = {}
        if os.path.isfile(lock_fpath):
            with open(lock_fpath) as f:
                lock = json.load(f)
        if isinstance(lock, list):
            lock = lock[0] if lock else {}
        refs = env_docker.get_lock_digest_refs(lock, remote_ref=image)
        if refs:
            image = refs[0]
        return {
            "kind": "apptainer",
            "image": f"docker://{image}",
            "env_vars": env.get("env_vars") or {},
        }
    if not os.path.isfile(lock_fpath):
        raise ValueError(
            f"Environment '{env_name}' isn't locked for this platform; run "
            f"'calkit check env -n {env_name}'"
        )
    if installs_local_package():
        raise ValueError(
            f"Can't make a container from environment '{env_name}', since "
            "it installs a package from the project; use one that doesn't, "
            "or an 'apptainer' environment"
        )
    files = {lock_fpath: posixpath.basename(Path(lock_fpath).as_posix())}
    if kind == "conda":
        base = MICROMAMBA_BASE_IMAGE
        # The spec's name or prefix would put it somewhere else
        post = [
            "export MAMBA_ROOT_PREFIX=/tmp/micromamba",
            f"micromamba create --yes --prefix {IMAGE_ENV_DIR}/env "
            f"--file {IMAGE_ENV_DIR}/{files[lock_fpath]}",
            "rm -rf /tmp/micromamba",
        ]
        bin_dir = f"{IMAGE_ENV_DIR}/env/bin"
    else:
        base = UV_BASE_IMAGE
        # Python has to be readable by whoever the job runs as, which isn't
        # so in root's home
        post = [
            "export UV_PYTHON_INSTALL_DIR=/opt/calkit/python",
            "export UV_CACHE_DIR=/tmp/uv-cache UV_LINK_MODE=copy",
            f"cd {IMAGE_ENV_DIR}",
        ]
        if kind == "uv":
            spec_dir = os.path.dirname(env["path"])
            files[env["path"]] = "pyproject.toml"
            python_version_fpath = os.path.join(spec_dir, ".python-version")
            if os.path.isfile(python_version_fpath):
                files[python_version_fpath] = ".python-version"
            extras = [
                word for e in get_uv_extras(env) for word in ("--extra", e)
            ]
            post.append(
                shlex.join(
                    ["uv", "sync", "--frozen", "--no-install-project"]
                    + ["--managed-python", *extras]
                )
            )
        else:
            python = str(
                env.get("python") or calkit.environments.DEFAULT_PYTHON_VERSION
            )
            post += [
                f"uv venv --managed-python --python {shlex.quote(python)}",
                f"uv pip install --requirement {files[lock_fpath]}",
            ]
        post.append("rm -rf /tmp/uv-cache")
        bin_dir = f"{IMAGE_ENV_DIR}/.venv/bin"
    lines = [
        f"# Generated by Calkit from environment '{env_name}'",
        "Bootstrap: docker",
        f"From: {base}",
        "",
        "%files",
        *[
            f"    {Path(src).as_posix()} {IMAGE_ENV_DIR}/{dest}"
            for src, dest in files.items()
        ],
        "",
        "%post",
        "    set -e",
        *[f"    {line}" for line in post],
        "",
        "%environment",
        f"    export PATH={bin_dir}:$PATH",
        "",
    ]
    calkit.ensure_local_dir()
    def_fpath = os.path.join(IMAGES_DIR, env_name, "Apptainer.def")
    os.makedirs(os.path.dirname(def_fpath), exist_ok=True)
    calkit.core.write_if_changed(def_fpath, "\n".join(lines))
    return {
        "kind": "apptainer",
        "path": def_fpath,
        "inputs": list(files),
        "env_vars": env.get("env_vars") or {},
    }


def ensure_image(env_name: str, env: dict) -> str:
    """Get the path of an image to run an environment of any kind that one
    can be made from, building it if needed.

    Raises RuntimeError or ValueError if there can't be one.
    """
    # A stage's jobs are submitted at the same time
    with calkit.core.wait_for_file_lock(f"apptainer-build-{env_name}"):
        if env.get("kind") == "apptainer":
            return check(env_name, env)
        equivalent = make_equivalent_env(env_name, env)
        return build_image(env_name, equivalent, get_lock_data(equivalent))
