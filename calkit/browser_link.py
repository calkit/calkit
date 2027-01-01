"""Calkit's side of the browser extension: a native messaging host, which
the browser starts so the extension can work with projects on this machine
directly, rather than through a hub.

The browser runs the host when the extension connects, and talks to it over
its standard input and output, each message a JSON object preceded by its
length. Only the extensions the host's manifest names can start it, and it
listens on nothing, so no other program or web page can reach it.

Run as ``python -m calkit.browser_link``, which skips the CLI, since the browser
waits on it to start.
"""

from __future__ import annotations

import functools
import io
import json
import os
import platform
import re
import struct
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable
from typing import Any, BinaryIO

import calkit
from calkit.core import get_calkit_cmd

HOST_NAME = "io.calkit.native"
CHROME_EXTENSION_IDS = ["idhdomgapfolnpffanajdckdaojencal"]
FIREFOX_EXTENSION_IDS = ["browser-ext@calkit.io"]
# How many of a checkout's files its status lists, so it fits in a message
MAX_LISTED_FILES = 50
# The most of a run's log sent at once, how much of what a job prints its
# record keeps, and how much of that shows while it runs
MAX_LOG_CHARS = 200_000
OUTPUT_LINES_KEPT = 40
LIVE_OUTPUT_LINES = 8
# How often a running job's record is brought up to date
JOB_SAVE_SECONDS = 0.5
# The lines that say how far a job has got, as get_job_progress reads them
PROGRESS_LINE_RE = re.compile(
    r"Running stage|Stage '|Compiling DVC pipeline|Syncing .* with Overleaf"
    r"|Saving the project|Pipeline completed"
)
ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*m")
# How long opening a project waits to hear it failed
OPEN_TIMEOUT_SECONDS = 30
# Chrome won't take a bigger message from a host
MAX_MESSAGE_BYTES = 1024 * 1024
# How long the checkouts found for a project are trusted, since finding
# them means searching the home folder, kept on disk, since each process
# the browser starts would otherwise search again; not finding any is
# trusted for less, since it may be cloned any time
CHECKOUTS_TTL_SECONDS = 24 * 3600
NO_CHECKOUTS_TTL_SECONDS = 600
# How long after pulling from Overleaf a status is taken as up to date,
# e.g., for the same panel loading twice
PULL_FRESH_SECONDS = 10
# How often an Overleaf project no checkout here syncs with is looked for
# again, since that searches the home folder too
LOOKUP_RESCAN_SECONDS = 600
# How long a pipeline's status is reused for the provenance of figures
PIPELINE_REUSE_SECONDS = 10
# A file bigger than this is stored with DVC rather than in Git, as the
# hub stores an upload
FILE_GIT_MAX_BYTES = 1_000_000
# What a job, e.g., a pipeline run, can do, as the command it runs in the
# project's checkout, so nothing else can be run through one
JOB_KINDS = (
    "run",
    "sync",
    "save",
    "clone",
    "create",
    "install-editor",
    "detect",
    "release",
    "delete-release",
)
# Those that change a checkout, so only one at a time works on each
CHECKOUT_JOB_KINDS = ("run", "sync", "save", "release", "delete-release")
# A release's name, which is also its Git tag's
RELEASE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
# What a release is licensed as when the project has no license file, as
# 'calkit new release' offers
RELEASE_DEFAULT_LICENSE_IDS = ("mit", "cc-by-4.0")
# A job that hasn't started by then never will, e.g., its process died first
JOB_START_SECONDS = 60
# Reading a script for a stage, as the hub allows it
DETECT_JOB_SECONDS = 120
# A GitHub owner or repo name, so neither is read as an option or a URL
PROJECT_PART_RE = re.compile(r"^(?!\.+$)[A-Za-z0-9_.][A-Za-z0-9_.-]*$")
# The requests answered alongside others, since they don't change the
# working directory or start anything that has to be one at a time, e.g.,
# opening a project, which can wait a while to hear it failed
CONCURRENT_REQUEST_TYPES = (
    "ping",
    "projects.find",
    "project.open",
    "checkouts.get",
    "overleaf.lookup",
    "overleaf.sessionWanted",
    "overleaf.saveSession",
    "overleaf.credentialsSaved",
    "publication.pdf",
    "publication.synctex",
    "publication.source",
    "project.originSuggestions",
    "project.printedNumbers",
    "project.notebookCode",
    "project.fileChunk",
    "project.releases",
    "draft.run",
    "draft.cancel",
    "folder.choose",
    "job.get",
    "job.log",
    "jobs.list",
    "shell.open",
    "shell.read",
    "shell.write",
    "shell.resize",
    "shell.rename",
    "shell.close",
    "shells.list",
)
# What's done from the browser without running a command, noted for those who
# share usage, leaving out what its pages ask for on their own
COUNTED_REQUESTS = {
    "draft.open",
    "draft.run",
    "project.addCellOutput",
    "project.addExportStage",
    "project.moveExternalData",
    "project.newScript",
    "project.notebookCode",
    "project.openInApp",
    "project.recordOrigin",
    "shell.open",
}
# How many of a project's finished jobs are kept
MAX_JOBS_KEPT = 20
# How much of a PDF goes in each message, which base64 makes a third
# bigger, keeping it well under the browser's limit
PDF_CHUNK_BYTES = 600_000
# A results file bigger than this isn't read for a value, as on the hub
MAX_VALUE_FILE_BYTES = 10 * 1024 * 1024
# The most of a LaTeX file read for the extension, which no paper's comes near
SOURCE_MAX_BYTES = 1_000_000
# Scripts a stage runs that can be edited beside what they make, and the
# language each is highlighted as
DRAFT_LANGUAGES = {
    ".py": "python",
    ".r": "r",
    ".jl": "julia",
    ".m": "octave",
    ".sh": "shell",
}
# The language a notebook's code is highlighted as, by what its stage or
# kernel calls it
NOTEBOOK_LANGUAGES = {
    "python": "python",
    "julia": "julia",
    "r": "r",
    "matlab": "octave",
    "octave": "octave",
}
# How long a draft's run may take, and how much of what it prints is kept
DRAFT_RUN_TIMEOUT_SECONDS = 600
MAX_DRAFT_LOG_CHARS = 20_000
# What's read from a project a part at a time to be shown, e.g., a figure
SHOWN_FILE_EXTS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".webp",
    ".pdf",
    ".csv",
    ".tsv",
}
OVERLEAF_AUTH_MISSING = (
    "Calkit on this machine has no Overleaf credentials that work; connect "
    "Overleaf to Calkit, which saves them for every machine you use"
)
# Where each browser looks for hosts' manifests in the home folder, by
# platform; each is only written if the folder above it exists, i.e., the
# browser has been run
MANIFEST_DIRS = {
    "Darwin": {
        "chrome": "Library/Application Support/Google/Chrome",
        "chromium": "Library/Application Support/Chromium",
        "edge": "Library/Application Support/Microsoft Edge",
        "brave": "Library/Application Support/BraveSoftware/Brave-Browser",
        "firefox": "Library/Application Support/Mozilla",
    },
    "Linux": {
        "chrome": ".config/google-chrome",
        "chromium": ".config/chromium",
        "edge": ".config/microsoft-edge",
        "brave": ".config/BraveSoftware/Brave-Browser",
        "firefox": ".mozilla",
    },
}
# Windows finds a manifest through the registry instead, from a key under
# HKEY_CURRENT_USER, which Chromium and Brave read from Chrome's
WINDOWS_REGISTRY_KEYS = {
    "chrome": r"Software\Google\Chrome\NativeMessagingHosts",
    "edge": r"Software\Microsoft\Edge\NativeMessagingHosts",
    "firefox": r"Software\Mozilla\NativeMessagingHosts",
}


# Where organizations set Chrome's and Edge's policies, which can keep a
# browser from starting a host installed for one user, by platform
POLICY_PATHS = {
    "Darwin": {
        "chrome": [
            "/Library/Managed Preferences/com.google.Chrome.plist",
            "/Library/Managed Preferences/{user}/com.google.Chrome.plist",
        ],
        "edge": [
            "/Library/Managed Preferences/com.microsoft.Edge.plist",
            "/Library/Managed Preferences/{user}/com.microsoft.Edge.plist",
        ],
    },
    "Linux": {
        "chrome": ["/etc/opt/chrome/policies/managed/*.json"],
        "chromium": ["/etc/chromium/policies/managed/*.json"],
        "edge": ["/etc/opt/edge/policies/managed/*.json"],
    },
}
WINDOWS_POLICY_KEYS = {
    "chrome": r"SOFTWARE\Policies\Google\Chrome",
    "edge": r"SOFTWARE\Policies\Microsoft\Edge",
}


def get_policy_blocks() -> dict[str, str]:
    """Why a browser's policies, e.g., set by an organization on a laptop it
    manages, keep it from starting the host, by browser.
    """
    import getpass
    import glob
    import platform
    import plistlib

    def read_policies(browser: str) -> dict:
        policies: dict = {}
        if sys.platform == "win32":
            import winreg

            key_path = WINDOWS_POLICY_KEYS.get(browser)
            if key_path is None:
                return policies
            for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                try:
                    with winreg.OpenKey(hive, key_path) as key:
                        try:
                            value = winreg.QueryValueEx(
                                key, "NativeMessagingUserLevelHosts"
                            )[0]
                            policies["NativeMessagingUserLevelHosts"] = value
                        except OSError:
                            pass
                        # Lists are subkeys of numbered values
                        for name in (
                            "NativeMessagingBlocklist",
                            "NativeMessagingAllowlist",
                        ):
                            try:
                                with winreg.OpenKey(key, name) as sub:
                                    n_values = winreg.QueryInfoKey(sub)[1]
                                    policies.setdefault(name, []).extend(
                                        winreg.EnumValue(sub, i)[1]
                                        for i in range(n_values)
                                    )
                            except OSError:
                                pass
                except OSError:
                    continue
            return policies
        patterns = POLICY_PATHS.get(platform.system(), {}).get(browser, [])
        for pattern in patterns:
            for path in sorted(
                glob.glob(pattern.format(user=getpass.getuser()))
            ):
                try:
                    with open(path, "rb") as f:
                        data = (
                            plistlib.load(f)
                            if path.endswith(".plist")
                            else json.load(f)
                        )
                except (OSError, ValueError, plistlib.InvalidFileException):
                    continue
                if isinstance(data, dict):
                    policies |= data
        return policies

    blocks = {}
    browsers = set(WINDOWS_POLICY_KEYS)
    for paths in POLICY_PATHS.values():
        browsers |= set(paths)
    for browser in sorted(browsers):
        policies = read_policies(browser)
        blocked = policies.get("NativeMessagingBlocklist") or []
        allowed = policies.get("NativeMessagingAllowlist") or []
        if policies.get("NativeMessagingUserLevelHosts") in (False, 0):
            blocks[browser] = "only hosts installed for all users allowed"
        elif ("*" in blocked or HOST_NAME in blocked) and (
            HOST_NAME not in allowed
        ):
            blocks[browser] = f"{HOST_NAME} not in NativeMessagingAllowlist"
    return blocks


def read_message(stream: BinaryIO) -> dict | None:
    """Read a message from the browser, or None once it's gone."""
    header = stream.read(4)
    if len(header) < 4:
        return None
    (n_bytes,) = struct.unpack("=I", header)
    data = stream.read(n_bytes)
    if len(data) < n_bytes:
        return None
    msg = json.loads(data)
    if not isinstance(msg, dict):
        raise ValueError("A message must be a JSON object")
    return msg


def write_message(stream: BinaryIO, msg: dict) -> None:
    data = json.dumps(msg).encode("utf-8")
    if len(data) > MAX_MESSAGE_BYTES:
        raise ValueError(f"A reply can't be over {MAX_MESSAGE_BYTES} bytes")
    stream.write(struct.pack("=I", len(data)) + data)
    stream.flush()


def split_project(project: Any) -> tuple[str, str]:
    """A project's owner and name, from ``owner/name``."""
    owner, _, name = (
        project.partition("/") if isinstance(project, str) else ("", "", "")
    )
    if not PROJECT_PART_RE.match(owner) or not PROJECT_PART_RE.match(name):
        raise ValueError("A project is given as 'owner/name'")
    return owner, name


def get_reply(msg: dict) -> dict:
    """Answer a request from the extension.

    Requests have a ``type``, and an ``id`` the reply repeats, so several
    can be waited on at once:

    - ``ping``: Calkit's version, to tell the extension it's here, and
      the editor projects open in.
    - ``projects.find``: the folders a project, given as ``owner/name``,
      is checked out in.
    - ``project.open``: open a project in its editor, as
      ``calkit open project`` does, along with a file in it if ``path`` is
      given.
    - ``project.status``: what isn't saved or synced to Overleaf in each
      checkout of a project, as ``get_checkout_status`` says.
    - ``checkouts.get``: a project's checkouts, the one to use first, and
      ``checkouts.choose`` to remember which to use.
    - ``overleaf.lookup``: the projects here that sync a folder with an
      Overleaf project, shaped as the hub's lookup is.
    - ``overleaf.sessionWanted``: whether a command here is waiting for an
      Overleaf browser session, and ``overleaf.saveSession``, to give it
      the browser's.
    - ``overleaf.credentialsSaved``: whether Calkit here has an Overleaf
      token or session of its own, without asking the hub.
    - ``overleaf.status``: what a sync of a project's checkout would do,
      after pulling from Overleaf, shaped as the hub's status is.
    - ``project.figures``, ``project.pipeline``, and ``project.provenance``:
      a checkout's figures, pipeline, and where a path in it, or a value in
      a results file, came from, shaped as the hub's are.
    - ``publication.pdf``: part of the PDF a folder synced with Overleaf
      builds to, from ``offset``, with how fresh it is, so it can be shown
      in place of Overleaf's.
    - ``publication.source``: a LaTeX file in a folder synced with
      Overleaf, as it is here, to map a line SyncTeX gives for a PDF built
      here to the same line in Overleaf's copy.
    - ``project.connections``: a checkout's components and the
      connections between them, as ``calkit describe connections`` gives
      them.
    - ``project.originSuggestions``: what likely makes a file with no
      origin, e.g., a notebook that writes it, for someone to confirm.
    - ``project.notebookCode``: the cells of the notebook a stage runs, and
      which one saves a value or figure, to read the code behind it.
    - ``project.releases``: a checkout's releases, which of them are
      drafts, and what a new one would be made with, as ``get_releases``
      says.
    - ``folder.choose``: a folder chosen in this machine's own dialog,
      e.g., one with an analysis to clone a project into, and whether it
      has anything in it.
    - ``job.start``, ``job.get``, and ``jobs.list``: run something that
      takes a while, i.e., a pipeline run, an Overleaf sync, a clone, or
      creating or deleting a draft release, in a process of its own, which
      outlives the host, and check on it.
    """
    import contextlib

    import typer

    req_id = msg.get("id")
    # What Calkit's helpers print to stderr, so an error they raise after
    # saying why can be told; only for requests that take turns, since it's
    # for the whole process
    printed = io.StringIO()
    try:
        with (
            contextlib.nullcontext()
            if msg.get("type") in CONCURRENT_REQUEST_TYPES
            else contextlib.redirect_stderr(printed)
        ):
            result = get_result(msg)
    except OverleafAuthMissing as e:
        # As the hub says it, so the extension asks for credentials there
        return {"id": req_id, "ok": False, "error": str(e), "status": 401}
    except (typer.Exit, SystemExit):
        lines = [x for x in printed.getvalue().splitlines() if x.strip()]
        error = ANSI_ESCAPE_RE.sub("", lines[-1]) if lines else "It failed"
        return {
            "id": req_id,
            "ok": False,
            "error": error.removeprefix("Error: "),
        }
    except Exception as e:
        return {"id": req_id, "ok": False, "error": str(e)}
    return {"id": req_id, "ok": True, "result": result}


def get_result(msg: dict) -> Any:
    """What a request from the extension asks for, as ``get_reply`` lists."""
    kind = msg.get("type")
    if kind == "ping":
        result: Any = {"version": calkit.__version__} | get_editor_info()
    elif kind == "projects.find":
        owner, name = split_project(msg.get("project"))
        found = calkit.get_project_checkouts(
            name, owner=owner, search_protected=False
        )
        result = {"paths": sorted(found)}
    elif kind == "project.open":
        owner, name = split_project(msg.get("project"))
        cmd = get_calkit_cmd() + ["open", "project"]
        cmd += [f"{owner}/{name}", "--with", get_editor_info()["editor"]]
        # The checkout everything else here uses, e.g., a worktree
        # chosen for it, rather than one the command finds
        paths = get_checkout_paths(owner, name)
        if paths:
            cmd += ["--checkout", paths[0]]
        path = msg.get("path")
        if path is not None:
            if not isinstance(path, str):
                raise ValueError("A path must be a string")
            cmd += ["--path", path]
        # Never cloning, which needs someone to say where. An editor
        # that keeps running, e.g., JupyterLab's server, has opened it
        # once it's still going a while later, and is left running in
        # its own session, past the host
        with tempfile.TemporaryFile("w+") as out:
            proc = start_detached(
                cmd,
                cwd=calkit.get_user_home(),
                stdout=out,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                env=get_login_shell_env(),
                text=True,
            )
            try:
                returncode = proc.wait(timeout=OPEN_TIMEOUT_SECONDS)
            except subprocess.TimeoutExpired:
                returncode = 0
            out.seek(0)
            lines = out.read().strip().splitlines()
        if returncode != 0:
            error = (
                (lines[-1] if lines else "Failed to open it")
                .removeprefix("Error: ")
                .strip()
            )
            if "isn't on this machine" in error:
                error = (
                    f"{owner}/{name} isn't on this machine; clone it "
                    f"with 'calkit clone {owner}/{name}'"
                )
            raise ValueError(error)
        result = {}
    elif kind == "project.openInApp":
        owner, name = split_project(msg.get("project"))
        paths = get_checkout_paths(owner, name)
        if not paths:
            raise ValueError(f"{owner}/{name} isn't on this machine")
        result = {"app": open_in_app(paths[0], msg.get("path"))}
    elif kind == "project.status":
        owner, name = split_project(msg.get("project"))
        result = {
            "checkouts": [
                get_checkout_status(p)
                for p in sorted(get_checkout_paths(owner, name))
            ]
        }
    elif kind == "checkouts.get":
        owner, name = split_project(msg.get("project"))
        paths = get_checkout_paths(owner, name)
        result = {"paths": paths, "path": paths[0] if paths else None}
    elif kind == "checkouts.choose":
        owner, name = split_project(msg.get("project"))
        path = msg.get("path")
        # E.g., a worktree made since they were last looked for
        if path not in get_checkout_paths(owner, name) and (
            path not in get_checkout_paths(owner, name, refresh=True)
        ):
            raise ValueError(f"{path} isn't a checkout of {owner}/{name}")
        remember_checkout(owner, name, path)
        result = {"paths": get_checkout_paths(owner, name), "path": path}
    elif kind == "overleaf.sessionWanted":
        result = {"wanted": overleaf_session_requested()}
    elif kind == "overleaf.saveSession":
        if not isinstance(msg.get("session"), str):
            raise ValueError("Session needed")
        save_overleaf_session(msg["session"])
        result = {"saved": True}
    elif kind == "overleaf.credentialsSaved":
        from calkit.config import read as read_config

        calkit_config = read_config()
        result = {
            "saved": bool(
                calkit_config.overleaf_token or calkit_config.overleaf_session
            )
        }
    elif kind == "overleaf.lookup":
        overleaf_project_id = msg.get("overleaf_project_id")
        if not isinstance(overleaf_project_id, str):
            raise ValueError("An Overleaf project ID is needed")
        links = get_overleaf_links(overleaf_project_id)
        result = {
            "links": links,
            "projects_scanned": len(links),
            "projects_remaining": 0,
        }
    elif kind == "overleaf.status":
        owner, name = split_project(msg.get("project"))
        paths = get_checkout_paths(owner, name)
        if not paths:
            raise ValueError(f"{owner}/{name} isn't on this machine")
        result = get_overleaf_sync_statuses(
            paths[0],
            overleaf_project_id=msg.get("overleaf_project_id"),
            path=msg.get("path"),
            pull=msg.get("pull", True) is not False,
            overleaf_files=msg.get("overleaf_files"),
            overleaf_texts=msg.get("overleaf_texts"),
        )
    elif kind == "project.figures":
        owner, name = split_project(msg.get("project"))
        paths = get_checkout_paths(owner, name)
        if not paths:
            raise ValueError(f"{owner}/{name} isn't on this machine")
        result = get_figures(paths[0])
    elif kind == "project.contentPaths":
        owner, name = split_project(msg.get("project"))
        paths = get_checkout_paths(owner, name)
        if not paths:
            raise ValueError(f"{owner}/{name} isn't on this machine")
        result = get_content_paths(paths[0])
    elif kind == "project.stageFromScriptOrNotebook":
        owner, name = split_project(msg.get("project"))
        paths = get_checkout_paths(owner, name)
        if not paths:
            raise ValueError(f"{owner}/{name} isn't on this machine")
        result = add_stage_from_script(paths[0], msg)
    elif kind == "project.moveExternalData":
        owner, name = split_project(msg.get("project"))
        paths = get_checkout_paths(owner, name)
        if not paths:
            raise ValueError(f"{owner}/{name} isn't on this machine")
        result = move_external_data(paths[0], msg)
    elif kind in ("project.recordOrigin", "project.addExportStage"):
        owner, name = split_project(msg.get("project"))
        paths = get_checkout_paths(owner, name)
        if not paths:
            raise ValueError(f"{owner}/{name} isn't on this machine")
        if kind == "project.recordOrigin":
            result = record_origin(paths[0], msg)
        else:
            result = add_export_stage(paths[0], msg)
    elif kind == "project.pipeline":
        owner, name = split_project(msg.get("project"))
        paths = get_checkout_paths(owner, name)
        if not paths:
            raise ValueError(f"{owner}/{name} isn't on this machine")
        result = get_pipeline(paths[0])
    elif kind == "project.provenance":
        owner, name = split_project(msg.get("project"))
        paths = get_checkout_paths(owner, name)
        if not paths:
            raise ValueError(f"{owner}/{name} isn't on this machine")
        key = msg.get("key")
        if key is not None and not isinstance(key, str):
            raise ValueError("A key must be a string")
        result = get_provenance(paths[0], msg.get("path"), key)
    elif kind == "project.originSuggestions":
        from calkit.provenance import get_origin_suggestions

        owner, name = split_project(msg.get("project"))
        paths = get_checkout_paths(owner, name)
        if not paths:
            raise ValueError(f"{owner}/{name} isn't on this machine")
        path = get_project_path(paths[0], msg.get("path"), "file")
        result = get_origin_suggestions(
            path, get_content_paths(paths[0]), wdir=paths[0]
        )
    elif kind == "shell.open":
        owner, name = split_project(msg.get("project"))
        paths = get_checkout_paths(owner, name)
        if not paths:
            raise ValueError(f"{owner}/{name} isn't on this machine")
        result = open_shell(
            paths[0],
            msg.get("cols", 80),
            msg.get("rows", 24),
            msg.get("command"),
            f"{owner}/{name}",
        )
    elif kind == "shells.list":
        owner, name = split_project(msg.get("project"))
        result = list_shells(f"{owner}/{name}")
    elif kind == "shell.read":
        result = read_shell(msg.get("shell"), msg.get("since"))
    elif kind == "shell.write":
        write_shell(msg.get("shell"), msg.get("data"))
        result = {}
    elif kind == "shell.resize":
        resize_shell(msg.get("shell"), msg.get("cols"), msg.get("rows"))
        result = {}
    elif kind == "shell.rename":
        rename_shell(msg.get("shell"), msg.get("name"))
        result = {}
    elif kind == "shell.close":
        close_shell(msg.get("shell"))
        result = {}
    elif kind == "project.printedNumbers":
        owner, name = split_project(msg.get("project"))
        paths = get_checkout_paths(owner, name)
        if not paths:
            raise ValueError(f"{owner}/{name} isn't on this machine")
        result = get_printed_numbers(paths[0])
    elif kind == "project.notebookCode":
        owner, name = split_project(msg.get("project"))
        paths = get_checkout_paths(owner, name)
        if not paths:
            raise ValueError(f"{owner}/{name} isn't on this machine")
        result = get_notebook_code(
            paths[0],
            msg.get("stage"),
            msg.get("key"),
            msg.get("path"),
            msg.get("cell_id"),
        )
    elif kind == "project.releases":
        owner, name = split_project(msg.get("project"))
        paths = get_checkout_paths(owner, name)
        if not paths:
            raise ValueError(f"{owner}/{name} isn't on this machine")
        result = get_releases(paths[0])
    elif kind == "project.connections":
        from calkit.connections import get_project_graph

        owner, name = split_project(msg.get("project"))
        paths = get_checkout_paths(owner, name)
        if not paths:
            raise ValueError(f"{owner}/{name} isn't on this machine")
        result = get_project_graph(paths[0])
    elif kind == "project.addCellOutput":
        from calkit.notebooks import add_cell_outputs

        owner, name = split_project(msg.get("project"))
        paths = get_checkout_paths(owner, name)
        if not paths:
            raise ValueError(f"{owner}/{name} isn't on this machine")
        notebook = get_project_path(paths[0], msg.get("notebook"), "notebook")
        result = add_cell_outputs(
            notebook,
            [
                {
                    "kind": "value",
                    "cell_id": msg.get("cell_id"),
                    "variable_name": msg.get("variable_name"),
                }
            ],
            stage=msg.get("stage"),
            wdir=paths[0],
        )
    elif kind in ("publication.pdf", "publication.synctex"):
        owner, name = split_project(msg.get("project"))
        paths = get_checkout_paths(owner, name)
        if not paths:
            raise ValueError(f"{owner}/{name} isn't on this machine")
        offset = msg.get("offset", 0)
        if not isinstance(offset, int) or offset < 0:
            raise ValueError("An offset must be a whole number")
        result = get_pdf_chunk(
            paths[0],
            str(msg.get("folder")),
            offset,
            synctex=kind == "publication.synctex",
        )
    elif kind in (
        "draft.open",
        "draft.run",
        "draft.cancel",
        "draft.discard",
        "draft.end",
    ):
        owner, name = split_project(msg.get("project"))
        paths = get_checkout_paths(owner, name)
        if not paths:
            raise ValueError(f"{owner}/{name} isn't on this machine")
        stage = msg.get("stage")
        if kind == "draft.open":
            result = open_draft(paths[0], stage)
        elif kind == "draft.run":
            result = run_draft(paths[0], stage, msg.get("text"))
        elif kind == "draft.cancel":
            result = {"cancelled": cancel_draft(paths[0], stage)}
        elif kind == "draft.discard":
            result = discard_draft(paths[0], stage)
        else:
            end_draft(paths[0], stage)
            result = {}
    elif kind == "project.newScript":
        owner, name = split_project(msg.get("project"))
        paths = get_checkout_paths(owner, name)
        if not paths:
            raise ValueError(f"{owner}/{name} isn't on this machine")
        write_new_script(paths[0], msg.get("path"), msg.get("text"))
        result = {}
    elif kind == "project.fileChunk":
        owner, name = split_project(msg.get("project"))
        paths = get_checkout_paths(owner, name)
        if not paths:
            raise ValueError(f"{owner}/{name} isn't on this machine")
        offset = msg.get("offset", 0)
        if not isinstance(offset, int) or offset < 0:
            raise ValueError("An offset must be a whole number")
        result = get_file_chunk(paths[0], msg.get("path"), offset)
    elif kind == "publication.source":
        owner, name = split_project(msg.get("project"))
        paths = get_checkout_paths(owner, name)
        if not paths:
            raise ValueError(f"{owner}/{name} isn't on this machine")
        result = get_source_text(
            paths[0], str(msg.get("folder")), str(msg.get("path"))
        )
    elif kind == "folder.choose":
        result = choose_folder(str(msg.get("prompt") or "Select a folder"))
    elif kind == "job.start":
        result = start_job(msg)
    elif kind == "job.get":
        result = get_job(str(msg.get("job_id")))
    elif kind == "job.log":
        result = {"log": get_job_log(str(msg.get("job_id")))}
    elif kind == "jobs.list":
        owner, name = split_project(msg.get("project"))
        result = [
            j
            for j in list_jobs()
            if j["project"] == f"{owner}/{name}"
            and j["kind"] == msg.get("kind", j["kind"])
        ]
    else:
        raise ValueError(f"Unknown request type {kind!r}")
    return result


def start_detached(cmd: list[str], **kwargs: Any) -> subprocess.Popen:
    """Start a process that outlives the host, which the browser stops once
    the extension's done with it, and, on Windows, the job object the
    browser starts the host in, where that job allows it.
    """
    if sys.platform != "win32":
        return subprocess.Popen(cmd, start_new_session=True, **kwargs)
    flags = subprocess.CREATE_NEW_PROCESS_GROUP
    try:
        return subprocess.Popen(
            cmd,
            creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB,
            **kwargs,
        )
    except OSError:
        return subprocess.Popen(cmd, creationflags=flags, **kwargs)


def open_in_app(wdir: str, path: Any) -> str | None:
    """Open a file an export stage reads, e.g., a slide deck, in an app on
    this machine for someone to edit, returning the app's name if it's
    known.

    Slides open in PowerPoint when it's installed, since it's what they're
    made in, and anything else in the app that opens its kind of file here.
    Only files an app exports from are opened, since opening some files,
    e.g., a '.command' on macOS, runs them.
    """
    import calkit.export
    import calkit.office

    if not isinstance(path, str) or not path:
        raise ValueError("A path must be a string")
    ext = os.path.splitext(path)[1].lower()
    if not any(ext in e.source_exts for e in calkit.export.exporters()):
        raise ValueError(f"Can't open {path} to edit it")
    root = os.path.realpath(wdir)
    full_path = os.path.realpath(os.path.join(root, *path.split("/")))
    if os.path.commonpath([full_path, root]) != root:
        raise ValueError(f"{path} isn't in the project")
    if not os.path.isfile(full_path):
        raise ValueError(f"{path} isn't on this machine")
    app_path = None
    if ext in calkit.export.POWERPOINT.source_exts:
        app_path = calkit.office.find_app_path("powerpoint")
    if sys.platform == "win32":
        if app_path is None:
            os.startfile(full_path)
            return None
        start_detached(
            [app_path, full_path],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return "PowerPoint"
    # Both return once the app has the file
    if sys.platform == "darwin":
        cmd = ["open"] + (["-a", app_path] if app_path else []) + [full_path]
    else:
        cmd = ["xdg-open", full_path]
    opened = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=OPEN_TIMEOUT_SECONDS,
    )
    if opened.returncode != 0:
        raise ValueError(
            (opened.stderr or opened.stdout).strip() or f"Couldn't open {path}"
        )
    return "PowerPoint" if app_path else None


def check_clone_location(location: str) -> None:
    """Refuse a place to clone to that isn't a folder of the user's own,
    i.e., outside the home folder, or in a hidden or app's folder there,
    e.g., ``~/.config/git``, where what's cloned could be run as config.
    """
    home = os.path.realpath(calkit.get_user_home())
    path = os.path.realpath(location)
    rel = os.path.relpath(path, home)
    parts = rel.split(os.sep)
    if (
        rel == "."
        or parts[0] == ".."
        or any(part.startswith(".") for part in parts)
        or parts[0] in ("Library", "AppData")
    ):
        raise ValueError(
            f"Can't clone to {location}; choose a folder in your home folder"
            ", e.g., ~/calkit"
        )


def choose_folder(prompt: str) -> dict:
    """Ask for a folder in this machine's own dialog, starting in the home
    folder, giving its ``path``, or None if none was chosen, and whether
    it's ``empty``.
    """
    import subprocess
    import sys

    home = calkit.get_user_home()
    env = os.environ | {"CALKIT_PROMPT": prompt, "CALKIT_HOME": home}
    if sys.platform == "darwin":
        # In front of the browser, rather than behind it
        cmd = [
            "osascript",
            "-e",
            "activate",
            "-e",
            "POSIX path of (choose folder with prompt (system attribute "
            '"CALKIT_PROMPT") default location POSIX file (system attribute '
            '"CALKIT_HOME"))',
        ]
    elif sys.platform == "win32":
        cmd = [
            "powershell",
            "-NoProfile",
            "-STA",
            "-Command",
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$d = New-Object System.Windows.Forms.FolderBrowserDialog; "
            "$d.Description = $env:CALKIT_PROMPT; "
            "$d.SelectedPath = $env:CALKIT_HOME; "
            "if ($d.ShowDialog() -eq 'OK') { $d.SelectedPath }",
        ]
    else:
        cmd = [
            "zenity",
            "--file-selection",
            "--directory",
            f"--title={prompt}",
            f"--filename={home}/",
        ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, env=env)
    except FileNotFoundError:
        raise ValueError("This machine has no folder dialog; type the path")
    path = res.stdout.strip() if res.returncode == 0 else ""
    if not path:
        return {"path": None, "empty": True}
    path = os.path.normpath(path)
    return {"path": path, "empty": not os.listdir(path)}


class OverleafAuthMissing(Exception):
    """Calkit here has no Overleaf credentials that work, and can't ask."""


def get_editor_info() -> dict[str, Any]:
    """The editor projects open in here, and whether it's installed: the one
    set in Calkit's config, or else the first installed of those built on VS
    Code, VS Code first, or VS Code, which can be installed.
    """
    import shutil

    from calkit import install
    from calkit.cli.open_ import EDITOR_COMMANDS, split_command
    from calkit.config import read as read_config

    def find(editor: str) -> str | None:
        cmd = split_command(EDITOR_COMMANDS.get(editor, editor))
        if not cmd:
            return None
        found = shutil.which(cmd[0], path=search_path)
        if found is None and editor == "vscode":
            found = install.find("code")
        return found

    search_path: str | None = (get_login_shell_env() or os.environ).get("PATH")
    # The machine's, not a project's another request is working in
    settings = read_config(project_env=False)
    if "default_editor" in settings.model_fields_set:
        editor = settings.default_editor
        return {"editor": editor, "editor_installed": find(editor) is not None}
    for editor in [
        "vscode",
        "cursor",
        "positron",
        "vscodium",
        "antigravity",
        "windsurf",
    ]:
        if find(editor) is not None:
            return {"editor": editor, "editor_installed": True}
    return {"editor": "vscode", "editor_installed": False}


# How long a read of a shell waits for output, which keeps a terminal
# responsive without a message going back and forth all the time
SHELL_READ_WAIT_SECONDS = 1.0
# The most of a shell's output in one reply, well under the browser's limit
SHELL_READ_MAX_BYTES = 256 * 1024
# How much of what a shell printed is kept, for a terminal that shows it
# again, e.g., once its page reloads
SHELL_KEPT_BYTES = 1024 * 1024
# How long a shell takes to start, at most
SHELL_START_SECONDS = 15
# How long a shell goes on with no terminal showing it before it's ended,
# e.g., one left running when the browser quit
SHELL_UNATTENDED_SECONDS = 24 * 60 * 60
SHELL_CLOSED = "That terminal has closed"


def get_shells_dir() -> str:
    return os.path.join(get_host_dir(), "shells")


def get_shell_path(shell_id: Any) -> str:
    if not isinstance(shell_id, str) or not re.fullmatch(
        r"[0-9a-f]{12}", shell_id
    ):
        raise ValueError(SHELL_CLOSED)
    return os.path.join(get_shells_dir(), f"{shell_id}.json")


def write_shell_record(record: dict) -> None:
    """Keep what's needed to reach a shell, for this user only, since it
    includes the token its process answers to.
    """
    path = get_shell_path(record["id"])
    tmp_path = path + ".tmp"
    with os.fdopen(
        os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w"
    ) as f:
        json.dump(record, f)
    os.replace(tmp_path, path)


def open_shell(
    wdir: str, cols: Any, rows: Any, command: Any = None, project: str = ""
) -> dict[str, str]:
    """Start a login shell in a project, in a terminal of its own, typing a
    command in first, if given, without running it, so it can be read
    before Enter is pressed.

    It runs in a process of its own, as a job does, so it outlives the
    host, which ends with the page that started it, and a terminal can show
    it again after, e.g., once the page reloads.
    """
    import secrets
    import time
    import uuid
    from datetime import datetime, timezone

    if os.name == "nt":
        raise ValueError("Terminals aren't supported on Windows yet")
    if command is not None and not isinstance(command, str):
        raise ValueError("A command must be text")
    check_shell_size(cols, rows)
    shell_id = uuid.uuid4().hex[:12]
    os.makedirs(get_shells_dir(), exist_ok=True)
    write_shell_record(
        {
            "id": shell_id,
            "project": project,
            "wdir": wdir,
            "cols": cols,
            "rows": rows,
            "command": command,
            "name": "",
            "created": datetime.now(timezone.utc).isoformat(),
            "token": secrets.token_hex(16),
            "port": None,
            "pid": None,
        }
    )
    proc = start_detached(
        get_calkit_cmd("calkit.browser_link") + ["shell", shell_id],
        cwd=calkit.get_user_home(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=get_login_shell_env(),
    )
    # Ready once it says where it's listening
    deadline = time.monotonic() + SHELL_START_SECONDS
    while time.monotonic() < deadline and proc.poll() is None:
        if get_shell_record(shell_id)["port"]:
            return {"id": shell_id}
        time.sleep(0.05)
    remove_shell_record(shell_id)
    raise ValueError("The terminal's shell didn't start")


def get_shell_record(shell_id: Any) -> dict:
    try:
        with open(get_shell_path(shell_id)) as f:
            record: dict = json.load(f)
    except (OSError, ValueError):
        raise ValueError(SHELL_CLOSED)
    return record


def remove_shell_record(shell_id: str) -> None:
    try:
        os.remove(get_shell_path(shell_id))
    except OSError:
        pass


def check_shell_size(cols: Any, rows: Any) -> None:
    if not all(isinstance(n, int) and 0 < n < 10_000 for n in (cols, rows)):
        raise ValueError("A terminal's size must be a number of characters")


def get_foreground_program(fd: int) -> str | None:
    """The name of what's running in front in a shell's terminal, as it was
    started, e.g., "claude", or the shell itself, e.g., "zsh".
    """
    import psutil

    try:
        cmdline = psutil.Process(os.tcgetpgrp(fd)).cmdline()
    except (OSError, psutil.Error):
        return None
    # A login shell's name starts with a dash
    return (
        os.path.basename(cmdline[0]).lstrip("-") or None if cmdline else None
    )


def hold_shell(shell_id: str) -> None:
    """Run a shell started with ``open_shell``, keeping the end of what it
    prints and answering what's asked of it, one request to a connection,
    until it exits and that's been read, it's closed, or nothing has asked
    after it in a long while.

    Requests come over a local port, each with the token in the shell's
    record, which only this user can read.
    """
    import base64
    import fcntl
    import hmac
    import pty
    import selectors
    import signal
    import socket
    import termios
    import time

    record = get_shell_record(shell_id)
    shell = os.environ.get("SHELL") or "/bin/sh"
    if not os.path.isfile(shell):
        shell = "/bin/sh"
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen()
    pid, fd = pty.fork()
    if pid == 0:
        try:
            server.close()
            os.chdir(record["wdir"])
            os.execve(
                shell, [shell, "-l"], os.environ | {"TERM": "xterm-256color"}
            )
        finally:
            os._exit(127)

    def resize(cols: int, rows: int) -> None:
        fcntl.ioctl(
            fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0)
        )

    resize(record["cols"], record["rows"])
    if record["command"]:
        os.write(fd, record["command"].encode())
    record |= {"port": server.getsockname()[1], "pid": os.getpid()}
    write_shell_record(record)
    selector = selectors.DefaultSelector()
    selector.register(fd, selectors.EVENT_READ)
    selector.register(server, selectors.EVENT_READ)
    # The end of what's been printed, and how much before it was dropped,
    # so a read says where in all of it to carry on from
    kept = bytearray()
    n_dropped = 0
    # Where a read that doesn't say carries on from, i.e., the last one's end
    last_read_end = 0
    exited = False
    closing = False
    # Reads waiting for output, each with where it's read to and its deadline
    waiting: list[tuple[socket.socket, int, float]] = []
    last_asked = time.monotonic()

    def send(conn: socket.socket, reply: dict) -> None:
        try:
            conn.sendall(json.dumps(reply).encode() + b"\n")
        except OSError:
            pass
        conn.close()

    def answer_read(conn: socket.socket, since: int) -> None:
        nonlocal last_read_end, closing
        start = max(since, n_dropped) - n_dropped
        data = bytes(kept[start : start + SHELL_READ_MAX_BYTES])
        end = n_dropped + start + len(data)
        last_read_end = end
        at_end = end == n_dropped + len(kept)
        send(
            conn,
            {
                "data": base64.b64encode(data).decode(),
                "offset": end,
                "exited": exited and at_end,
            }
            | ({} if exited else {"program": get_foreground_program(fd)}),
        )
        # Gone once someone has seen it end
        closing |= exited and at_end

    def answer(conn: socket.socket) -> None:
        nonlocal closing, last_asked
        try:
            conn.settimeout(2)
            line = b""
            while not line.endswith(b"\n") and len(line) < 1024 * 1024:
                chunk = conn.recv(65536)
                if not chunk:
                    break
                line += chunk
            msg = json.loads(line)
            if not hmac.compare_digest(str(msg.get("token")), record["token"]):
                raise ValueError("Not allowed")
        except (OSError, ValueError, AttributeError):
            conn.close()
            return
        last_asked = time.monotonic()
        op = msg.get("op")
        if op == "read":
            since = msg.get("since")
            since = since if isinstance(since, int) else last_read_end
            # Never past the end, e.g., a count left from another shell,
            # which would miss what's printed up to it
            since = min(since, n_dropped + len(kept))
            if exited or since < n_dropped + len(kept):
                answer_read(conn, since)
            else:
                waiting.append(
                    (conn, since, last_asked + SHELL_READ_WAIT_SECONDS)
                )
            return
        try:
            if op == "write" and not exited:
                encoded = str(msg.get("data", "")).encode()
                while encoded:
                    encoded = encoded[os.write(fd, encoded) :]
            elif op == "resize" and not exited:
                resize(msg["cols"], msg["rows"])
            elif op == "rename":
                record["name"] = str(msg.get("name", ""))[:100]
                write_shell_record(record)
            elif op == "close":
                closing = True
        except (OSError, KeyError, TypeError, struct.error):
            # E.g., typed into just as the shell exited, which a read says
            pass
        send(
            conn,
            {"name": record["name"], "exited": exited}
            | ({} if exited else {"program": get_foreground_program(fd)}),
        )

    while not closing:
        now = time.monotonic()
        if now - last_asked > SHELL_UNATTENDED_SECONDS:
            break
        timeout = min([w[2] - now for w in waiting] + [5.0])
        for key, _ in selector.select(max(timeout, 0)):
            if key.fileobj is server:
                answer(server.accept()[0])
                continue
            try:
                chunk = os.read(fd, 65536)
            except OSError:
                chunk = b""
            if not chunk:
                exited = True
                selector.unregister(fd)
                continue
            kept += chunk
            if len(kept) > SHELL_KEPT_BYTES:
                n_dropped += len(kept) - SHELL_KEPT_BYTES
                del kept[: len(kept) - SHELL_KEPT_BYTES]
        # Those with something to read now, or that have waited long enough
        now = time.monotonic()
        still_waiting = []
        for conn, since, deadline in waiting:
            if exited or since < n_dropped + len(kept) or now >= deadline:
                answer_read(conn, since)
            else:
                still_waiting.append((conn, since, deadline))
        waiting[:] = still_waiting
    remove_shell_record(shell_id)
    for conn, _, _ in waiting:
        conn.close()
    server.close()
    # What it's running ends with it, if it hasn't already
    try:
        os.killpg(pid, signal.SIGHUP)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        os.close(fd)
    except OSError:
        pass
    try:
        os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        pass


def ask_shell(shell_id: Any, op: str, **fields: Any) -> dict:
    """Ask something of a shell's process, as ``hold_shell`` answers it."""
    import socket

    record = get_shell_record(shell_id)
    # Its process is gone, e.g., since this machine restarted, and
    # something else may have its port by now
    if not is_running(record.get("pid")):
        remove_shell_record(shell_id)
        raise ValueError(SHELL_CLOSED)
    try:
        with socket.create_connection(
            ("127.0.0.1", record["port"]), timeout=5
        ) as conn:
            conn.settimeout(SHELL_READ_WAIT_SECONDS + 10)
            request = {"token": record["token"], "op": op} | fields
            conn.sendall(json.dumps(request).encode() + b"\n")
            line = b""
            while not line.endswith(b"\n"):
                chunk = conn.recv(65536)
                if not chunk:
                    break
                line += chunk
        reply: dict = json.loads(line)
    except ConnectionRefusedError:
        # Ending, with its record about to go
        raise ValueError(SHELL_CLOSED)
    except (OSError, ValueError, TypeError):
        # Dropped as it ended, which takes its record first
        if not os.path.isfile(get_shell_path(shell_id)):
            raise ValueError(SHELL_CLOSED)
        raise ValueError("The terminal's shell didn't answer")
    return reply


def list_shells(project: str) -> list[dict]:
    """A project's shells still running, oldest first, each with its name
    and what's running in front, so a terminal can show it again.
    """
    shells_dir = get_shells_dir()
    if not os.path.isdir(shells_dir):
        return []
    shells = []
    for fname in os.listdir(shells_dir):
        if not fname.endswith(".json"):
            continue
        shell_id = fname.removesuffix(".json")
        try:
            record = get_shell_record(shell_id)
            if record.get("project") != project or not record.get("port"):
                continue
            state = ask_shell(shell_id, "info")
        except ValueError:
            continue
        shells.append(
            {
                "id": shell_id,
                "name": state.get("name", ""),
                "program": state.get("program"),
                "exited": bool(state.get("exited")),
                "created": record.get("created"),
            }
        )
    return sorted(shells, key=lambda s: s["created"] or "")


def read_shell(shell_id: Any, since: Any = None) -> dict[str, Any]:
    """What a shell has printed from ``since``, a count of all it's printed,
    or else since the last read, base64-encoded, once there's some or a
    moment has passed, with where it ends, whether the shell has exited,
    and what's running in front, e.g., to tell an agent's terminal from a
    plain one.
    """
    if since is not None and (not isinstance(since, int) or since < 0):
        raise ValueError("Where to read from must be a count of bytes")
    return ask_shell(shell_id, "read", since=since)


def write_shell(shell_id: Any, data: Any) -> None:
    """Type into a shell, as text, e.g., keys pressed in its terminal."""
    if not isinstance(data, str):
        raise ValueError("Input must be text")
    ask_shell(shell_id, "write", data=data)


def resize_shell(shell_id: Any, cols: Any, rows: Any) -> None:
    """Tell a shell its terminal's new size, in characters."""
    check_shell_size(cols, rows)
    ask_shell(shell_id, "resize", cols=cols, rows=rows)


def rename_shell(shell_id: Any, name: Any) -> None:
    """Keep a terminal's name with its shell, for when it's shown again."""
    if not isinstance(name, str):
        raise ValueError("A name must be text")
    ask_shell(shell_id, "rename", name=name)


def close_shell(shell_id: Any) -> None:
    """End a shell, and what it's running, if it hasn't exited."""
    try:
        ask_shell(shell_id, "close")
    except ValueError:
        pass


@functools.cache
def get_login_shell_env() -> dict[str, str] | None:
    """The environment to run Calkit or an editor in, with the login
    shell's PATH, since a browser started from the Dock, e.g., has only the
    system's folders on its PATH, asked for once while the host runs.
    """
    if os.name == "nt":
        return None
    from calkit.hub.link import login_shell_path

    login_path = login_shell_path()
    if not login_path:
        return None
    return os.environ | {
        "PATH": os.pathsep.join([login_path, os.environ.get("PATH", "")])
    }


def get_choices_path() -> str:
    return os.path.join(get_host_dir(), "checkouts.json")


def remember_checkout(owner: str, name: str, path: str) -> None:
    """Use ``path`` for a project from now on, e.g., one of its worktrees."""
    choices_path = get_choices_path()
    choices = {}
    if os.path.isfile(choices_path):
        with open(choices_path) as f:
            choices = json.load(f)
    choices[f"{owner}/{name}"] = path
    os.makedirs(os.path.dirname(choices_path), exist_ok=True)
    with open(choices_path, "w") as f:
        json.dump(choices, f, indent=2)


def get_checkouts_found_path() -> str:
    return os.path.join(get_host_dir(), "checkouts-found.json")


def get_checkouts_found() -> dict[str, list]:
    """When each project's checkouts here were last looked for, by home
    folder, which is where they're searched for, and owner and name, and
    what was found.
    """
    try:
        with open(get_checkouts_found_path()) as f:
            found = json.load(f)
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def set_checkouts_found(key: str, entry: list | None) -> None:
    """Record what was found for one project's checkouts, or forget it
    with ``None``, leaving what other processes found for others.
    """
    from filelock import FileLock

    os.makedirs(get_host_dir(), exist_ok=True)
    path = get_checkouts_found_path()
    with FileLock(path + ".lock", timeout=60):
        found = get_checkouts_found()
        if entry is None:
            found.pop(key, None)
        else:
            found[key] = entry
        calkit.write_json(path, found)


def get_checkouts_key(owner: str, name: str) -> str:
    return f"{calkit.get_user_home()}:{owner}/{name}"


def get_checkout_paths(
    owner: str, name: str, refresh: bool = False
) -> list[str]:
    """A project's checkouts here, the one to use first: the one chosen
    last, else one in ~/calkit, as ``calkit open project`` picks, searched
    for again if ``refresh``.
    """
    import time

    key = get_checkouts_key(owner, name)
    found = get_checkouts_found()
    try:
        found_at, paths = float(found[key][0]), list(found[key][1])
    except (KeyError, TypeError, ValueError, IndexError):
        found_at, paths = 0.0, []
    ttl = CHECKOUTS_TTL_SECONDS if paths else NO_CHECKOUTS_TTL_SECONDS
    if (
        refresh
        or time.time() - found_at > ttl
        or not all(
            os.path.isfile(os.path.join(p, "calkit.yaml")) for p in paths
        )
    ):
        paths = sorted(
            calkit.get_project_checkouts(
                name, owner=owner, search_protected=False
            )
        )
        set_checkouts_found(key, [time.time(), paths])
    return sort_checkouts(owner, name, paths)


def sort_checkouts(owner: str, name: str, paths: list[str]) -> list[str]:
    """Checkouts of a project, the one to use first: the one chosen last,
    else one in ~/calkit, as ``calkit open project`` picks.
    """
    chosen = None
    if os.path.isfile(get_choices_path()):
        with open(get_choices_path()) as f:
            chosen = json.load(f).get(f"{owner}/{name}")
    calkit_dir = os.path.realpath(
        os.path.join(calkit.get_user_home(), "calkit")
    )

    def get_rank(path: str) -> int:
        if path == chosen:
            return 0
        return 1 if os.path.dirname(path) == calkit_dir else 2

    return sorted(paths, key=get_rank)


def get_overleaf_index_path() -> str:
    return os.path.join(get_host_dir(), "overleaf-index.json")


def get_overleaf_links(overleaf_project_id: str) -> list[dict]:
    """The folders of projects here that sync with an Overleaf project, as
    the hub's lookup gives them, with each checkout's ``local_path``.

    Each project's Overleaf folders are kept in an index, read again only
    when its ``calkit.yaml`` or sync record changes, so a known Overleaf
    project is found without searching the home folder.
    """
    import time
    from copy import deepcopy

    import calkit.git
    import calkit.overleaf

    def get_mtimes(path: str) -> list[float]:
        return [
            os.path.getmtime(p) if os.path.isfile(p) else 0.0
            for p in (
                os.path.join(path, "calkit.yaml"),
                calkit.overleaf.get_sync_info_fpath(wdir=path),
            )
        ]

    def read_checkout(path: str) -> dict | None:
        # A subproject without its own repo would look like its parent
        try:
            repo = calkit.git.get_repo(path)
            if os.path.realpath(str(repo.working_tree_dir)) != path:
                return None
            info = calkit.load_calkit_info(wdir=path, read_only=True)
            project = calkit.detect_project_name(wdir=path)
            sync_info = calkit.overleaf.get_sync_info(
                wdir=path, ck_info=deepcopy(info)
            )
            remote_url = repo.remote().url if repo.remotes else ""
        except Exception:
            # E.g., a calkit.yaml left with merge conflict markers, or one
            # that names no owner
            return None
        owner_name = calkit.get_owner_and_name_from_git_url(remote_url)
        github_repo_url = None
        if owner_name and "github.com" in remote_url:
            github_repo_url = "https://github.com/" + "/".join(owner_name)
        return {
            "mtimes": get_mtimes(path),
            "project": project,
            "title": info.get("title") or project.split("/", 1)[-1],
            "github_repo_url": github_repo_url,
            "folders": {
                folder: s.get("project_id")
                for folder, s in sync_info.items()
                if s.get("project_id")
            },
        }

    def get_links(index: dict) -> list[dict]:
        links = []
        for path, entry in index["checkouts"].items():
            if not entry:
                continue
            owner, name = entry["project"].split("/", 1)
            for folder, project_id in entry["folders"].items():
                if project_id != overleaf_project_id:
                    continue
                links.append(
                    {
                        "overleaf_project_id": project_id,
                        "path": folder,
                        "project_owner_name": owner,
                        "project_name": name,
                        "project_title": entry["title"],
                        # Whoever can't push finds out when saving, as
                        # they would from a terminal
                        "current_user_access": "write",
                        "github_repo_url": entry["github_repo_url"],
                        "local_path": path,
                    }
                )
        # One checkout of each project, e.g., of several worktrees, the
        # one to use first, as everywhere else
        by_project: dict[tuple[str, str], list[dict]] = {}
        for link in links:
            key = (link["project_owner_name"], link["project_name"])
            by_project.setdefault(key, []).append(link)
        firsts = []
        for (owner, name), project_links in by_project.items():
            [first, *_] = sort_checkouts(
                owner, name, [link["local_path"] for link in project_links]
            )
            firsts += [x for x in project_links if x["local_path"] == first]
        return firsts

    from filelock import FileLock

    index_path = get_overleaf_index_path()
    os.makedirs(os.path.dirname(index_path), exist_ok=True)
    # One lookup at a time updates it, so neither's changes are lost
    with FileLock(index_path + ".lock", timeout=60):
        index: dict[str, Any] = {"scanned": 0.0, "checkouts": {}}
        if os.path.isfile(index_path):
            try:
                with open(index_path) as f:
                    index = json.load(f)
            except ValueError:
                pass
        changed = False
        # Those changed since they were read, or gone
        for path, entry in list(index["checkouts"].items()):
            if not os.path.isdir(path):
                del index["checkouts"][path]
                changed = True
            elif entry is None or entry["mtimes"] != get_mtimes(path):
                index["checkouts"][path] = read_checkout(path)
                changed = True
        links = get_links(index)
        if (
            not links
            and time.time() - index["scanned"] > LOOKUP_RESCAN_SECONDS
        ):
            for path in calkit.find_project_dirs(search_protected=False):
                path = os.path.realpath(path)
                if path not in index["checkouts"]:
                    index["checkouts"][path] = read_checkout(path)
            index["scanned"] = time.time()
            changed = True
            links = get_links(index)
        if changed:
            calkit.write_json(index_path, index)
    return links


# The Overleaf credentials that last worked, while the host runs, since
# reading them can take a while, e.g., from the system keyring, and when
# each copy of an Overleaf project here was last pulled
_overleaf_auth: Any = None
_overleaf_pulled_at: dict[str, float] = {}


def get_overleaf_sync_statuses(
    wdir: str,
    overleaf_project_id: str | None = None,
    path: str | None = None,
    pull: bool = True,
    overleaf_files: dict[str, str] | None = None,
    overleaf_texts: dict[str, str] | None = None,
    wait: bool = True,
) -> list[dict]:
    """What a sync of each folder of a checkout synced with Overleaf would
    do, after pulling from Overleaf, as the hub's status reports it,
    optionally only for one ``path`` or Overleaf project.

    Without ``pull``, a folder's copy of Overleaf from the last pull or sync
    is used, if there is one, which takes a fraction of the time, so
    something can be shown while Overleaf is asked. It's used with ``pull``
    too if this pulled it only ``PULL_FRESH_SECONDS`` ago.

    With ``overleaf_files``, the Git hashes of the Overleaf project's files
    by path, from its editor, and ``overleaf_texts``, its documents, a copy
    that has those files counts as pulled, and one that differs only in
    documents is updated from them, without asking Overleaf.

    Overleaf credentials come from Calkit's config, or else the hub, as for
    ``calkit overleaf sync``.
    """
    import contextlib
    import time
    from copy import deepcopy
    from pathlib import Path

    import typer

    import calkit.git
    import calkit.overleaf
    import calkit.pipeline
    from calkit.cli.overleaf import (
        _get_overleaf_auth,
        _get_pulled_overleaf_repo,
    )

    global _overleaf_auth

    def to_status_file(file_info: dict) -> dict:
        return {
            "path": file_info["path"],
            "project_path": file_info["project_path"],
            "state": file_info["state"],
            "figure": file_info["figure"],
            "stage": calkit.pipeline.get_stage_for_output(
                file_info["project_path"], ck_info
            ),
            # Asking DVC would take seconds; the hub only knows what's
            # been pushed anyway
            "stage_status": None,
        }

    prev_wdir = os.getcwd()
    # What the CLI's helpers print would go into the browser's messages
    printed = io.StringIO()
    try:
        os.chdir(wdir)
        with (
            contextlib.redirect_stdout(printed),
            contextlib.redirect_stderr(printed),
        ):
            ck_info = calkit.load_calkit_info(read_only=True)
            sync_info = calkit.overleaf.get_sync_info(
                ck_info=deepcopy(ck_info)
            )
            if path is not None:
                path = Path(path).as_posix().rstrip("/")
                if path not in sync_info:
                    raise ValueError(f"{path} isn't synced with Overleaf")
            main_repo = calkit.git.get_repo()
            statuses = []
            for path_in_project, sync_info_for_path in sync_info.items():
                project_id = sync_info_for_path.get("project_id")
                if (path is not None and path_in_project != path) or (
                    overleaf_project_id is not None
                    and project_id != overleaf_project_id
                ):
                    continue
                if not project_id:
                    continue
                clone_path = calkit.overleaf.get_project_dir(project_id)
                pulled_at = _overleaf_pulled_at.get(
                    os.path.abspath(clone_path)
                )
                fresh = (
                    pulled_at is not None
                    and time.time() - pulled_at < PULL_FRESH_SECONDS
                )
                pulled = (pull and not fresh) or not os.path.isdir(
                    os.path.join(clone_path, ".git")
                )
                with calkit.overleaf.lock(
                    project_id, lambda _: None, wait=wait
                ):
                    if (
                        pulled
                        and overleaf_files is not None
                        and os.path.isdir(os.path.join(clone_path, ".git"))
                    ):
                        overleaf_repo = calkit.git.get_repo(clone_path)
                        if calkit.overleaf.pull_from_editor(
                            overleaf_repo, overleaf_files, overleaf_texts or {}
                        ):
                            pulled = False
                            fresh = True
                            _overleaf_pulled_at[
                                os.path.abspath(clone_path)
                            ] = time.time()
                        overleaf_repo.close()
                    if pulled:
                        if _overleaf_auth is None:
                            _overleaf_auth = _get_overleaf_auth()
                        overleaf_repo, _overleaf_auth = (
                            _get_pulled_overleaf_repo(
                                project_id, _overleaf_auth
                            )
                        )
                        _overleaf_pulled_at[os.path.abspath(clone_path)] = (
                            time.time()
                        )
                    else:
                        overleaf_repo = calkit.git.get_repo(clone_path)
                    status = calkit.overleaf.get_sync_status(
                        main_repo=main_repo,
                        overleaf_repo=overleaf_repo,
                        path_in_project=path_in_project,
                        ck_info=ck_info,
                    )
                    overleaf_repo.close()
                statuses.append(
                    {
                        "path": status["path_in_project"],
                        "overleaf_project_id": status["overleaf_project_id"],
                        "overleaf_url": calkit.overleaf.project_id_to_url(
                            project_id
                        ),
                        "last_sync_commit": status["last_sync_commit"],
                        "project_commit": status["project_commit"],
                        "overleaf_commit": status["overleaf_commit"],
                        "commits_from_overleaf": status[
                            "commits_from_overleaf"
                        ],
                        "files_to_push": [
                            to_status_file(f) for f in status["files_to_push"]
                        ],
                        "files_to_delete": [
                            to_status_file(f)
                            for f in status["files_to_delete"]
                        ],
                        "in_sync": status["in_sync"],
                        "pulled": pulled or (pull and fresh),
                    }
                )
    except (typer.Exit, SystemExit):
        # A helper that would have asked for credentials says why it
        # couldn't instead
        lines = [x for x in printed.getvalue().splitlines() if x.strip()]
        error = lines[-1] if lines else "Overleaf couldn't be reached"
        error = re.sub(r"\x1b\[[0-9;]*m", "", error).removeprefix("Error: ")
        if re.search(r"overleaf_token|overleaf login", error):
            raise OverleafAuthMissing(OVERLEAF_AUTH_MISSING)
        raise ValueError(error)
    finally:
        os.chdir(prev_wdir)
    return statuses


def get_pdf_path(wdir: str, folder: str) -> str | None:
    """The PDF built from a folder synced with Overleaf, relative to the
    checkout: a publication's in it, or else its LaTeX stage's output.
    """
    import posixpath
    from pathlib import PurePosixPath

    def is_in_folder(path: str) -> bool:
        return PurePosixPath(path).is_relative_to(folder)

    ck_info = calkit.load_calkit_info(wdir=wdir, read_only=True)
    for pub in ck_info.get("publications") or []:
        path = pub.get("path") if isinstance(pub, dict) else None
        if isinstance(path, str) and path.endswith(".pdf"):
            if is_in_folder(path):
                return path
    stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    for stage in stages.values():
        target = stage.get("target_path") if isinstance(stage, dict) else None
        if stage.get("kind") != "latex" or not isinstance(target, str):
            continue
        # Paths are relative to the stage's working directory, and the PDF
        # goes in its output folder if it has one, as LatexStage.pdf_path
        # says
        stage_wdir = stage.get("wdir") or "."
        if not is_in_folder(posixpath.normpath(f"{stage_wdir}/{target}")):
            continue
        output_dir = stage.get("output_dir")
        built = (
            f"{output_dir}/{PurePosixPath(target).stem}.pdf"
            if output_dir
            else target.removesuffix(".tex") + ".pdf"
        )
        return posixpath.normpath(f"{stage_wdir}/{built}")
    return None


def get_source_text(wdir: str, folder: str, path: str) -> dict:
    """A LaTeX file in a folder synced with Overleaf, by its path there, as
    it is in this checkout.
    """
    import posixpath

    rel_path = posixpath.normpath(posixpath.join(folder, path))
    full_path = os.path.join(wdir, rel_path)
    if not os.path.realpath(full_path).startswith(
        os.path.join(os.path.realpath(os.path.join(wdir, folder)), "")
    ):
        raise ValueError(f"{path} isn't in {folder}")
    if not rel_path.lower().endswith((".tex", ".sty", ".cls", ".bib")):
        raise ValueError(f"{path} isn't a LaTeX file")
    if not os.path.isfile(full_path):
        raise ValueError(f"{rel_path} isn't on this machine")
    if os.path.getsize(full_path) > SOURCE_MAX_BYTES:
        raise ValueError(f"{rel_path} is too big to read")
    with open(full_path, encoding="utf-8", errors="replace") as f:
        return {"path": rel_path, "text": f.read()}


def get_full_path(wdir: str, path: Any) -> str:
    """Where a path in a checkout, as the project writes it, is here,
    refusing one outside it, e.g., through '..' or a symlinked folder. The
    file itself may be a symlink, e.g., to DVC's cache.
    """
    if not isinstance(path, str) or not path:
        raise ValueError("A path must be a string")
    root = os.path.realpath(wdir)
    joined = os.path.normpath(os.path.join(root, *path.split("/")))
    parent = os.path.realpath(os.path.dirname(joined))
    if os.path.commonpath([parent, root]) != root or joined == root:
        raise ValueError(f"{path} isn't in the project")
    return os.path.join(parent, os.path.basename(joined))


def get_file_chunk(wdir: str, path: Any, offset: int) -> dict:
    """Part of a file in a checkout that's shown, e.g., a figure, as base64
    ``data``, from ``offset``, with its ``size`` and when it last changed.
    """
    import base64

    full_path = get_full_path(wdir, path)
    if os.path.splitext(full_path)[1].lower() not in SHOWN_FILE_EXTS:
        raise ValueError(f"Can't show {path}")
    if not os.path.isfile(full_path):
        raise ValueError(f"{path} isn't on this machine")
    stat = os.stat(full_path)
    with open(full_path, "rb") as f:
        f.seek(offset)
        data = f.read(PDF_CHUNK_BYTES)
    return {
        "path": path,
        "size": stat.st_size,
        "offset": offset,
        "modified": stat.st_mtime,
        "data": base64.b64encode(data).decode("ascii"),
    }


def get_draft_stage(wdir: str, stage: Any) -> dict:
    """A stage whose script can be edited as a draft: the script's path in
    the project, the language it's in, what the stage runs, where, and what
    it makes, as DVC has it.
    """
    import posixpath

    import calkit.dvc

    if not isinstance(stage, str) or not stage:
        raise ValueError("A stage must be a string")
    ck_info = calkit.load_calkit_info(wdir=wdir, read_only=True)
    ck_stage = ((ck_info.get("pipeline") or {}).get("stages") or {}).get(stage)
    dvc_stage = calkit.dvc.read_pipeline(wdir).get("stages", {}).get(stage)
    if not isinstance(ck_stage, dict) or not isinstance(dvc_stage, dict):
        raise ValueError(f"There's no stage named '{stage}' here")
    script = ck_stage.get("script_path")
    ext = os.path.splitext(str(script))[1].lower()
    if not isinstance(script, str) or ext not in DRAFT_LANGUAGES:
        raise ValueError(f"Stage '{stage}' doesn't run a script to edit here")
    cmd = dvc_stage.get("cmd")
    if isinstance(cmd, list):
        cmd = " && ".join(str(c) for c in cmd)
    if not isinstance(cmd, str):
        raise ValueError(f"Stage '{stage}' doesn't run a command")
    stage_dir = str(dvc_stage.get("wdir") or ".")
    outputs = [
        posixpath.normpath(
            posixpath.join(
                stage_dir, out if isinstance(out, str) else next(iter(out))
            )
        )
        for out in dvc_stage.get("outs") or []
    ]
    return {
        "script_path": posixpath.normpath(
            posixpath.join(ck_stage.get("wdir") or "", script)
        ),
        "language": DRAFT_LANGUAGES[ext],
        "cmd": cmd,
        "dir": stage_dir,
        "outputs": outputs,
    }


def get_draft_dir(wdir: str, stage: str) -> str:
    """Where what a draft changes is kept as it was, outside the project, so
    it doesn't show as a change there.
    """
    import hashlib

    key = f"{os.path.realpath(wdir)}\0{stage}".encode()
    return os.path.join(
        get_host_dir(), "drafts", hashlib.sha256(key).hexdigest()[:16]
    )


def open_draft(wdir: str, stage: Any) -> dict:
    """Start editing a stage's script beside what it makes, keeping the
    script and outputs as they are to go back to, or carry on with one
    started before and not saved or discarded.
    """
    import shutil

    info = get_draft_stage(wdir, stage)
    script_path = get_full_path(wdir, info["script_path"])
    if os.path.getsize(script_path) > SOURCE_MAX_BYTES:
        raise ValueError(f"{info['script_path']} is too big to edit here")
    draft_dir = get_draft_dir(wdir, stage)
    manifest_path = os.path.join(draft_dir, "draft.json")
    resumed = os.path.isfile(manifest_path)
    if not resumed:
        shutil.rmtree(draft_dir, ignore_errors=True)
        os.makedirs(draft_dir)
        kept: dict[str, str | None] = {}
        for i, path in enumerate([info["script_path"]] + info["outputs"]):
            full_path = get_full_path(wdir, path)
            backup = os.path.join(draft_dir, str(i))
            if os.path.isdir(full_path):
                shutil.copytree(full_path, backup)
            elif os.path.isfile(full_path):
                shutil.copyfile(full_path, backup)
            else:
                kept[path] = None
                continue
            kept[path] = str(i)
        # Last, so a backup that stopped partway isn't taken for one
        with open(manifest_path, "w") as f:
            json.dump({"files": kept}, f)
    with open(script_path, encoding="utf-8", errors="replace") as f:
        text = f.read()
    return {
        "script_path": info["script_path"],
        "language": info["language"],
        "outputs": info["outputs"],
        "text": text,
        "resumed": resumed,
    }


def run_draft(wdir: str, stage: Any, text: Any) -> dict:
    """Write a draft of a stage's script and run what the stage runs, so its
    outputs show the draft, without recording a run of the pipeline.
    """
    import shutil

    if not isinstance(text, str):
        raise ValueError("A script's text must be a string")
    if len(text.encode()) > SOURCE_MAX_BYTES:
        raise ValueError("That script is too big to edit here")
    info = get_draft_stage(wdir, stage)
    if not os.path.isfile(
        os.path.join(get_draft_dir(wdir, stage), "draft.json")
    ):
        open_draft(wdir, stage)
    script_path = get_full_path(wdir, info["script_path"])
    if os.path.islink(script_path):
        raise ValueError(f"{info['script_path']} is a link to another file")
    cancelled: dict = {"ok": False, "cancelled": True, "log": ""}
    # The latest draft is the one wanted, so one still running stops
    token = object()
    with _draft_runs_lock:
        _draft_runs[script_path] = (
            token,
            _draft_runs.get(script_path, (None, None))[1],
        )
    stop_draft_process(script_path)
    with get_draft_lock(script_path):
        with _draft_runs_lock:
            if _draft_runs[script_path][0] is not token:
                return cancelled
        with open(script_path, encoding="utf-8", newline="") as f:
            current = f.read()
        if "\r\n" in current:
            text = text.replace("\r\n", "\n").replace("\n", "\r\n")
        if text != current:
            with open(script_path, "w", encoding="utf-8", newline="") as f:
                f.write(text)
        # An output linked to DVC's cache becomes a copy of its own, so the
        # run doesn't write into the cache
        for output in info["outputs"]:
            full_path = get_full_path(wdir, output)
            files = (
                [
                    os.path.join(d, n)
                    for d, _, ns in os.walk(full_path)
                    for n in ns
                ]
                if os.path.isdir(full_path)
                else [full_path]
            )
            for file_path in files:
                if os.path.islink(file_path) or (
                    os.path.isfile(file_path)
                    and not os.access(file_path, os.W_OK)
                ):
                    copy_path = file_path + ".calkit-draft"
                    shutil.copyfile(file_path, copy_path)
                    os.replace(copy_path, file_path)
                    os.chmod(file_path, 0o644)
        # In a process group of its own, so stopping it stops what it
        # starts, e.g., Python under 'calkit xenv'
        group: dict[str, Any] = {"start_new_session": True}
        if sys.platform == "win32":
            group = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        with _draft_runs_lock:
            if _draft_runs[script_path][0] is not token:
                return cancelled
            proc = subprocess.Popen(
                info["cmd"],
                shell=True,
                cwd=os.path.join(wdir, info["dir"]),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                stdin=subprocess.DEVNULL,
                env=get_login_shell_env(),
                **group,
            )
            _draft_runs[script_path] = (token, proc)
        timed_out = False
        try:
            out, _ = proc.communicate(timeout=DRAFT_RUN_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            timed_out = True
            stop_draft_process(script_path)
            out, _ = proc.communicate()
        with _draft_runs_lock:
            if _draft_runs[script_path][0] is not token:
                return cancelled
            _draft_runs[script_path] = (token, None)
    if timed_out:
        return {
            "ok": False,
            "log": f"Stopped after {DRAFT_RUN_TIMEOUT_SECONDS // 60} minutes",
        }
    log = ANSI_ESCAPE_RE.sub("", out or "")
    return {"ok": proc.returncode == 0, "log": log[-MAX_DRAFT_LOG_CHARS:]}


# For each script, by its path here, the latest draft run asked for and the
# process running a draft, if one is, so a newer draft, or cancelling, stops
# it, and a run that isn't the latest knows it was cancelled
_draft_runs: dict[str, tuple[object, subprocess.Popen | None]] = {}
_draft_runs_lock = threading.Lock()


def stop_draft_process(script_path: str) -> None:
    """Stop the process running a draft of a script, and what it started."""
    import signal

    with _draft_runs_lock:
        proc = _draft_runs.get(script_path, (None, None))[1]
    if proc is None or proc.poll() is not None:
        return
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
            capture_output=True,
        )
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass


def cancel_draft(wdir: str, stage: Any) -> bool:
    """Stop a draft of a stage's script that's running, if one is, leaving
    the script as written, and say whether one was.
    """
    info = get_draft_stage(wdir, stage)
    script_path = get_full_path(wdir, info["script_path"])
    with _draft_runs_lock:
        proc = _draft_runs.get(script_path, (None, None))[1]
        running = proc is not None and proc.poll() is None
        _draft_runs[script_path] = (object(), proc)
    stop_draft_process(script_path)
    return running


@functools.cache
def get_draft_lock(script_path: str) -> threading.Lock:
    """One run of a draft of a script at a time."""
    return threading.Lock()


def discard_draft(wdir: str, stage: Any) -> dict:
    """Put a stage's script and outputs back as they were when its draft
    started, and return the script's text.
    """
    import shutil

    info = get_draft_stage(wdir, stage)
    draft_dir = get_draft_dir(wdir, stage)
    try:
        with open(os.path.join(draft_dir, "draft.json")) as f:
            kept = json.load(f)["files"]
    except FileNotFoundError:
        raise ValueError(f"There's no draft of stage '{stage}' to discard")
    script_path = get_full_path(wdir, info["script_path"])
    with get_draft_lock(script_path):
        for path, backup in kept.items():
            full_path = get_full_path(wdir, path)
            if os.path.isdir(full_path) and not os.path.islink(full_path):
                shutil.rmtree(full_path)
            elif os.path.lexists(full_path):
                os.remove(full_path)
            if backup is None:
                continue
            backup_path = os.path.join(draft_dir, backup)
            if os.path.isdir(backup_path):
                shutil.copytree(backup_path, full_path)
            else:
                os.makedirs(os.path.dirname(full_path), exist_ok=True)
                shutil.copyfile(backup_path, full_path)
        shutil.rmtree(draft_dir)
    with open(script_path, encoding="utf-8", errors="replace") as f:
        return {"text": f.read()}


def write_new_script(wdir: str, path: Any, text: Any) -> None:
    """Write a script that isn't in a checkout yet, e.g., one started from
    a figure the paper shows that nothing makes, never over one that is.
    """
    full_path = get_full_path(wdir, path)
    if os.path.splitext(full_path)[1].lower() not in DRAFT_LANGUAGES:
        raise ValueError(
            "A new script's name has to end in "
            + ", ".join(sorted(DRAFT_LANGUAGES))
        )
    if not isinstance(text, str) or len(text.encode()) > SOURCE_MAX_BYTES:
        raise ValueError("A script's text must be a string")
    os.makedirs(os.path.dirname(full_path), exist_ok=True)
    try:
        with open(full_path, "x", encoding="utf-8") as f:
            f.write(text)
    except FileExistsError:
        raise ValueError(f"{path} already exists; select another name")


def end_draft(wdir: str, stage: Any) -> None:
    """Keep a draft, e.g., once the pipeline's run to save it, forgetting
    what the script and outputs were before it.
    """
    import shutil

    get_draft_stage(wdir, stage)
    shutil.rmtree(get_draft_dir(wdir, stage), ignore_errors=True)


def get_pdf_chunk(
    wdir: str, folder: str, offset: int, synctex: bool = False
) -> dict:
    """Part of the PDF a folder synced with Overleaf builds to, as base64
    ``data``, from ``offset``, with its ``size``, when it was built, the
    commit that saved it, if any, whether it's changed since, and whether
    anything else in the folder has, i.e., it's older than its source.

    With ``synctex``, it's the build's compressed SyncTeX file instead,
    which says where in the source each place in the PDF came from, with
    only when it was built.
    """
    import base64

    import calkit.git

    path = get_pdf_path(wdir, folder)
    if path is None:
        raise ValueError(f"No PDF is built from {folder}")
    if synctex:
        path = os.path.splitext(path)[0] + ".synctex.gz"
    full_path = os.path.join(wdir, path)
    if not os.path.realpath(full_path).startswith(
        os.path.join(os.path.realpath(wdir), "")
    ):
        raise ValueError(f"{path} isn't in the project")
    if not os.path.isfile(full_path):
        raise ValueError(
            f"{path} hasn't been built on this machine; run the pipeline"
        )
    stat = os.stat(full_path)
    with open(full_path, "rb") as f:
        f.seek(offset)
        data = f.read(PDF_CHUNK_BYTES)
    chunk: dict[str, Any] = {
        "path": path,
        "size": stat.st_size,
        "offset": offset,
        "data": base64.b64encode(data).decode("ascii"),
    }
    if synctex:
        return chunk | {"built": stat.st_mtime}
    # How fresh it is, only with the first part
    if offset == 0:
        repo = calkit.git.get_repo(wdir)
        commit_sha = repo.git.log("-1", "--format=%H", "--", path) or None
        changed = bool(repo.git.status("--porcelain", "--", path).strip())
        # Only what Git would keep counts, so what the build leaves, e.g.,
        # SyncTeX data written just after the PDF, doesn't
        # Unquoted, e.g., for names that aren't ASCII
        sources = [
            p
            for p in repo.git.ls_files(
                "-z", "-co", "--exclude-standard", "--", folder
            ).split("\0")
            if p
        ]
        edited_since = any(
            os.path.getmtime(os.path.join(wdir, source_path)) > stat.st_mtime
            for source_path in sources
            if not source_path.endswith((".pdf", ".log", ".aux", ".fls"))
            and os.path.relpath(source_path, folder).split(os.sep)[0]
            != "_calkit"
            and os.path.isfile(os.path.join(wdir, source_path))
        )
        chunk |= {
            "built": stat.st_mtime,
            "commit_sha": commit_sha,
            # Unknown for one Git doesn't track, e.g., stored with DVC
            "changed_since_commit": changed if commit_sha else None,
            "edited_since_built": edited_since,
        }
    return chunk


def get_jobs_dir() -> str:
    return os.path.join(get_host_dir(), "jobs")


def get_job_path(job_id: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{32}", job_id):
        raise ValueError(f"No job {job_id!r}")
    return os.path.join(get_jobs_dir(), f"{job_id}.json")


def get_run_log_path(wdir: str, started: str) -> str | None:
    """The log ``calkit run`` writes in a project's ``.calkit/local/logs``
    for the run started at or after ``started``, if it's begun one.
    """
    from datetime import datetime

    logs_dir = os.path.join(wdir, ".calkit", "local", "logs")
    if not os.path.isdir(logs_dir):
        return None
    # Each is named for the time, in UTC, its run started
    since = datetime.fromisoformat(started).strftime("%Y-%m-%dT%H-%M-%S")
    names = [
        n
        for n in os.listdir(logs_dir)
        if n.endswith(".log") and n[: len(since)] >= since
    ]
    return os.path.join(logs_dir, max(names)) if names else None


def get_job_log(job_id: str) -> str:
    """A job's log, without terminal colors: for a run, the one Calkit keeps
    in the project, up to its last ``MAX_LOG_CHARS``, so it fits in a
    message, then what came after, e.g., saving and syncing, and otherwise
    the end of what it printed.
    """
    from calkit.cli.main.core import STAGE_OUTPUT_END, STAGE_OUTPUT_START

    job_path = get_job_path(job_id)
    if not os.path.isfile(job_path):
        raise ValueError(f"No job {job_id!r}")
    with open(job_path) as f:
        job = json.load(f)
    output_lines = (job.get("output") or "").splitlines()
    log_path = job.get("log_path")
    if not log_path or not os.path.isfile(log_path):
        return "\n".join(output_lines)
    with open(log_path, "rb") as f:
        f.seek(max(0, os.path.getsize(log_path) - MAX_LOG_CHARS))
        text = ANSI_ESCAPE_RE.sub("", f.read().decode(errors="replace"))
    lines = [
        x
        for x in text.splitlines()
        if x not in (STAGE_OUTPUT_START, STAGE_OUTPUT_END)
    ]
    done_at = next(
        (
            i
            for i in reversed(range(len(output_lines)))
            if output_lines[i].startswith("Pipeline completed")
        ),
        None,
    )
    if done_at is not None:
        lines += output_lines[done_at:]
    return "\n".join(lines)


def get_n_pipeline_stages(wdir: str) -> int | None:
    """How many stages a run of the pipeline in ``wdir`` goes through, with
    each of a stage's iterations, e.g., from ``iterate_over``, counted, as
    DVC lists them as it runs.
    """
    import math

    dvc_yaml_path = os.path.join(wdir, "dvc.yaml")
    if not os.path.isfile(dvc_yaml_path):
        return None
    try:
        with open(dvc_yaml_path) as f:
            stages = calkit.ryaml.load(f).get("stages") or {}
    except Exception:
        return None
    n_stages = 0
    for stage in stages.values():
        if "matrix" in stage:
            n_stages += math.prod(len(v) for v in stage["matrix"].values())
        elif "foreach" in stage:
            n_stages += len(stage["foreach"])
        else:
            n_stages += 1
    return n_stages


def get_job_progress(log: str, n_stages: int | None) -> dict:
    """What a job is doing now, from what it's printed: getting ready,
    syncing with Overleaf, running a stage, or saving, and for stages, the
    one running and how many are done out of ``n_stages``.
    """
    phase = "starting"
    stage = None
    seen: list[str] = []
    for line in log.splitlines():
        line = line.strip()
        if match := re.match(r"(?:Running stage|Stage) '([^']+)'", line):
            name = match.group(1)
            if name not in seen:
                seen.append(name)
            running = line.startswith("Running stage")
            phase = "running"
            stage = name if running else None
        elif "Compiling DVC pipeline" in line:
            phase = "running"
        elif re.match(r"Syncing .* with Overleaf", line):
            phase = "syncing"
        elif line.startswith("Saving the project"):
            phase = "saving"
        elif line.startswith("Pipeline completed"):
            phase = "finishing"
            stage = None
    n_done = len(seen) - (1 if stage else 0)
    return {
        "phase": phase,
        "stage": stage,
        "n_done": n_done,
        # More than it said, e.g., from a subproject's pipeline
        "n_stages": max(n_stages, len(seen)) if n_stages else None,
    }


def get_job(job_id: str) -> dict:
    """A job's record, with how it ended, and the end of what it printed
    once it has.
    """
    from datetime import datetime, timezone

    job_path = get_job_path(job_id)
    if not os.path.isfile(job_path):
        raise ValueError(f"No job {job_id!r}")
    with open(job_path) as f:
        job: dict = json.load(f)
    # One whose process died without saying so, e.g., at a restart, or
    # before it could start
    if job["status"] == "running" and not is_running(job.get("pid")):
        job["status"] = "failed"
        job["error"] = "It stopped without finishing"
    elif (
        job["status"] == "queued"
        and (
            datetime.now(timezone.utc) - datetime.fromisoformat(job["created"])
        ).total_seconds()
        > JOB_START_SECONDS
    ):
        job["status"] = "failed"
        job["error"] = "It never started"
    # The last of what it's printed, while it runs
    if job["status"] == "running" and job.get("output"):
        lines = job["output"].splitlines()
        job["output"] = "\n".join(lines[-LIVE_OUTPUT_LINES:])
    return job


def is_running(pid: int | None) -> bool:
    if not pid:
        return False
    if os.name == "nt":
        res = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True,
            text=True,
        )
        return str(pid) in res.stdout
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def list_jobs() -> list[dict]:
    """Every job's record, newest first."""
    jobs_dir = get_jobs_dir()
    if not os.path.isdir(jobs_dir):
        return []
    jobs = []
    for fname in os.listdir(jobs_dir):
        if fname.endswith(".json"):
            try:
                jobs.append(get_job(fname.removesuffix(".json")))
            except ValueError:
                continue
    return sorted(jobs, key=lambda j: j["created"], reverse=True)


def start_job(msg: dict) -> dict:
    """Start a job for a project, in a process of its own: running its
    pipeline, then saving and syncing with Overleaf unless ``sync`` is
    false, as ``calkit run --save --overleaf`` does, syncing a
    folder with Overleaf, saving everything, as ``calkit save -a`` does,
    cloning it to a ``location``, creating it on a
    ``hub`` from a folder here at ``location``, with an Overleaf project
    imported into it, creating a draft release of it named ``name`` on an
    archival ``service``, as ``calkit new release --draft`` does, or
    deleting one, as ``calkit delete release`` does, returning its record.

    A release is made without prompts, which nothing could answer: with
    ``authors`` written to CITATION.cff if it has none, and the licenses
    ``calkit new release`` offers by default if the project has no license
    file.

    A job runs ``cmd``, then each of ``then`` in turn, stopping at the
    first that fails.
    """
    import uuid
    from datetime import datetime, timezone

    kind = msg.get("kind")
    if kind not in JOB_KINDS:
        raise ValueError(f"Unknown kind of job {kind!r}")
    owner, name = split_project(msg.get("project"))
    calkit_cmd = get_calkit_cmd()
    if kind == "install-editor":
        # VS Code, the only editor Calkit installs, for opening the project
        wdir = calkit.get_user_home()
        cmd = calkit_cmd + ["install", "code", "--yes"]
    elif kind == "create":
        # A folder here, e.g., the analysis a paper on Overleaf is written
        # from, made a project on the hub, signing in first if need be,
        # with the paper imported into it, and everything saved, so it's
        # all in version control and backed up from the start
        location = msg.get("location")
        if not isinstance(location, str) or not location:
            raise ValueError("A folder is needed")
        location = os.path.abspath(os.path.expanduser(location))
        check_clone_location(location)
        if not os.path.isdir(location):
            raise ValueError(f"{location} isn't a folder")
        # A folder where an earlier try already made this project, e.g.,
        # one that stopped before Overleaf was connected, picks up where it
        # stopped
        prior_info = {}
        if os.path.exists(os.path.join(location, ".git")):
            try:
                prior_info = calkit.load_calkit_info(
                    wdir=location, read_only=True
                )
            except Exception:
                prior_info = {}
            if (
                prior_info.get("name") != name
                or prior_info.get("owner") != owner
            ):
                raise ValueError(f"{location} is already a Git repo")
        hub = msg.get("hub")
        title = msg.get("title")
        overleaf_url = msg.get("overleafProjectUrl")
        path = msg.get("path")
        doc_kind = msg.get("docKind")
        if not isinstance(hub, str) or not re.fullmatch(
            r"https?://[\w.:-]+/?", hub
        ):
            raise ValueError("A hub URL is needed")
        if not isinstance(title, str) or not title.strip():
            raise ValueError("A title is needed")
        if not isinstance(overleaf_url, str) or not re.fullmatch(
            r"https://www\.overleaf\.com/project/[0-9a-f]+", overleaf_url
        ):
            raise ValueError("An Overleaf project URL is needed")
        if not isinstance(path, str) or not re.fullmatch(
            r"[\w-]+(/[\w-]+)*", path
        ):
            raise ValueError("A folder for the document is needed")
        if not isinstance(doc_kind, str) or not re.fullmatch(
            r"[a-z-]+", doc_kind
        ):
            raise ValueError("A kind of document is needed")
        wdir = location
        cmd = calkit_cmd + ["hub", "login", "--hub", hub]
        then = []
        # What each command is doing, for the extension to show
        steps = ["Signing in"]
        if not prior_info:
            then.append(
                calkit_cmd
                + ["new", "project", ".", "--hub", hub, "--name", name]
                + ["--title", title.strip()]
                + (["--public"] if msg.get("isPublic") else [])
            )
            steps.append("Creating project")
        # Import records the folder before its first sync, which may be
        # what failed, so an imported one is synced again
        if path not in (prior_info.get("overleaf_sync") or {}):
            then.append(
                calkit_cmd
                + ["overleaf", "import", overleaf_url, path]
                + ["--kind", doc_kind]
            )
        else:
            then.append(
                calkit_cmd
                + ["overleaf", "sync", path]
                + ["--allow-stale", "--any-branch"]
            )
        steps.append("Importing paper")
        then.append(
            calkit_cmd + ["save", "-a", "-m", "Add files from this machine"]
        )
        steps.append("Saving")
    elif kind == "clone":
        location = msg.get("location") or os.path.join(
            calkit.get_user_home(), "calkit", name
        )
        if not isinstance(location, str):
            raise ValueError("A location must be a string")
        location = os.path.abspath(os.path.expanduser(location))
        check_clone_location(location)
        if os.path.exists(location) and os.listdir(location):
            raise ValueError(f"{location} is already there and isn't empty")
        wdir = os.path.dirname(location)
        os.makedirs(wdir, exist_ok=True)
        cmd = calkit_cmd + ["clone", f"{owner}/{name}", location]
    else:
        paths = get_checkout_paths(owner, name)
        if not paths:
            raise ValueError(f"{owner}/{name} isn't on this machine")
        wdir = paths[0]
        release_name = msg.get("name")
        # What to write to CITATION.cff once the job's sure to start
        cff_authors: list[dict] = []
        cff_title = None
        if kind == "release":
            from calkit.licenses import find_license_file
            from calkit.releases import SERVICES, read_authors_from_cff

            service = msg.get("service")
            if not isinstance(
                release_name, str
            ) or not RELEASE_NAME_RE.fullmatch(release_name):
                raise ValueError(
                    "A release name of letters, numbers, '.', '-', and '_' "
                    "is needed"
                )
            if service not in SERVICES:
                raise ValueError(f"Unknown archival service {service!r}")
            ck_info = calkit.load_calkit_info(wdir=wdir, read_only=True)
            if release_name in (ck_info.get("releases") or {}):
                raise ValueError(f"Release '{release_name}' already exists")
            cff_title = ck_info.get("title")
            if not cff_title:
                raise ValueError("Project needs a title in calkit.yaml first")
            # A draft, which publishes nothing and isn't pushed
            cmd = calkit_cmd + ["new", "release", "--name", release_name]
            cmd += ["--kind", "project", "--to", service, "--draft"]
            if find_license_file(wdir) is None:
                for license_id in RELEASE_DEFAULT_LICENSE_IDS:
                    cmd += ["--license", license_id]
            if not read_authors_from_cff(os.path.join(wdir, "CITATION.cff")):
                given = msg.get("authors")
                for author in given if isinstance(given, list) else []:
                    if not isinstance(author, dict) or not all(
                        isinstance(v, str) or v is None
                        for v in author.values()
                    ):
                        raise ValueError("An author is given by name")
                    first = (author.get("first_name") or "").strip()
                    last = (author.get("last_name") or "").strip()
                    if not first or not last:
                        raise ValueError(
                            "An author needs a first and last name"
                        )
                    cff_authors.append(
                        {"first_name": first, "last_name": last}
                        | {
                            k: author[k].strip()
                            for k in ("affiliation", "orcid")
                            if (author.get(k) or "").strip()
                        }
                    )
                if not cff_authors:
                    raise ValueError("An author is needed")
        elif kind == "delete-release":
            # Only a draft, which its archival service is asked about
            if (
                not isinstance(release_name, str)
                or not release_name
                or release_name.startswith("-")
            ):
                raise ValueError("A release name is needed")
            cmd = calkit_cmd + ["delete", "release", release_name]
        elif kind == "run":
            # Saved and synced with Overleaf after unless asked not to
            cmd = calkit_cmd + ["run"]
            if msg.get("sync", True):
                cmd += ["--save", "--overleaf"]
        elif kind == "save":
            # Everything, as 'calkit save -a' sorts it: big files to DVC,
            # junk ignored
            cmd = calkit_cmd + ["save", "-a", "-m", "Save from Overleaf"]
        elif kind == "detect":
            # What a stage made from a script would be, which can take a
            # while to read, e.g., a notebook
            script_path = get_script_path(wdir, msg.get("scriptPath"))
            cmd = calkit_cmd + ["xr", "--dry-run", "--json", script_path]
        else:
            folder = msg.get("path")
            if not isinstance(folder, str):
                raise ValueError("A folder synced with Overleaf is needed")
            cmd = calkit_cmd + ["overleaf", "sync", folder]
        # One at a time, as on the hub, since each commits
        for job in list_jobs() if kind in CHECKOUT_JOB_KINDS else []:
            if (
                job["kind"] in CHECKOUT_JOB_KINDS
                and job["wdir"] == wdir
                and job["status"] in ("queued", "running")
            ):
                raise ValueError(
                    {
                        "run": "The pipeline is already running here",
                        "sync": "It's already syncing with Overleaf here",
                        "save": "It's already saving here",
                        "release": "A release is already being created here",
                        "delete-release": (
                            "A release is already being deleted here"
                        ),
                    }[job["kind"]]
                )
        if cff_authors:
            from calkit.releases import set_cff_authors

            set_cff_authors(
                cff_authors,
                ck_info={"title": cff_title},
                path=os.path.join(wdir, "CITATION.cff"),
            )
    job_id = uuid.uuid4().hex
    repo_info: dict[str, Any] = {"git_rev": None, "branch": None}
    if kind not in ("clone", "create", "install-editor"):
        from calkit.git import get_repo

        repo = get_repo(wdir)
        repo_info["git_rev"] = repo.head.commit.hexsha
        repo_info["branch"] = (
            None if repo.head.is_detached else repo.active_branch.name
        )
    job = {
        "id": job_id,
        "kind": kind,
        "project": f"{owner}/{name}",
        "wdir": wdir,
        "location": location if kind in ("clone", "create") else None,
        # For a detect, when it was read, so a change since is noticed
        "script_path": cmd[-1] if kind == "detect" else None,
        "release_name": (
            release_name if kind in ("release", "delete-release") else None
        ),
        "script_stat": (
            get_file_stat(os.path.join(wdir, cmd[-1]))
            if kind == "detect"
            else None
        ),
        "cmd": cmd,
        "then": then if kind == "create" else [],
        "steps": steps if kind == "create" else None,
        "status": "queued",
        "created": datetime.now(timezone.utc).isoformat(),
        "started": None,
        "finished": None,
        "pid": None,
        "returncode": None,
        "output": None,
        "error": None,
        "result": None,
    } | repo_info
    os.makedirs(get_jobs_dir(), exist_ok=True)
    with open(get_job_path(job_id), "w") as f:
        json.dump(job, f)
    try:
        start_detached(
            get_calkit_cmd("calkit.browser_link") + ["job", job_id],
            cwd=calkit.get_user_home(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=get_login_shell_env(),
        )
    except OSError as e:
        # Otherwise it'd look queued forever, holding up the next run
        job |= {
            "status": "failed",
            "finished": datetime.now(timezone.utc).isoformat(),
            "error": f"Couldn't start it: {e}",
        }
        with open(get_job_path(job_id), "w") as f:
            json.dump(job, f)
        raise
    # Only the oldest finished ones are dropped
    finished = [
        j for j in list_jobs() if j["status"] not in ("queued", "running")
    ]
    for old in finished[MAX_JOBS_KEPT:]:
        os.remove(get_job_path(old["id"]))
    return job


def run_job(job_id: str) -> None:
    """Run a job started with ``start_job``, recording how it went."""
    import collections
    import threading
    import time
    from datetime import datetime, timezone

    import calkit.git

    def save(job: dict) -> None:
        tmp_path = get_job_path(job_id) + ".tmp"
        with open(tmp_path, "w") as f:
            json.dump(job, f)
        os.replace(tmp_path, get_job_path(job_id))

    def get_head(path: str) -> str | None:
        try:
            return calkit.git.get_repo(path).head.commit.hexsha
        except Exception:
            return None

    def get_overleaf_heads() -> dict[str, str | None]:
        import calkit.overleaf

        heads = {}
        for s in calkit.overleaf.get_sync_info(wdir=job["wdir"]).values():
            if s.get("project_id"):
                clone = os.path.join(
                    job["wdir"],
                    calkit.overleaf.get_project_dir(s["project_id"]),
                )
                heads[s["project_id"]] = get_head(clone)
        return heads

    with open(get_job_path(job_id)) as f:
        job = json.load(f)
    job |= {
        "status": "running",
        "pid": os.getpid(),
        "started": datetime.now(timezone.utc).isoformat(),
    }
    save(job)
    before = {}
    if job["kind"] == "sync":
        before = {"project": get_head(job["wdir"]), **get_overleaf_heads()}
    # What it prints, read as it goes: the end of it, and the lines that say
    # how far it's got, are kept in its record, since a run's whole log is
    # in the project
    n_stages = (
        get_n_pipeline_stages(job["wdir"]) if job["kind"] == "run" else None
    )
    tail: collections.deque[str] = collections.deque(maxlen=OUTPUT_LINES_KEPT)
    progress_lines: list[str] = []
    # A detect's result is all it prints
    printed: list[str] = []
    lock = threading.Lock()

    def read_output(stream: Any) -> None:
        for line in stream:
            if job["kind"] == "detect":
                printed.append(line)
            line = ANSI_ESCAPE_RE.sub("", line).rstrip()
            if not line.strip():
                continue
            with lock:
                tail.append(line)
                if PROGRESS_LINE_RE.search(line):
                    progress_lines.append(line)

    def update(job: dict) -> None:
        with lock:
            job |= {
                "output": "\n".join(tail),
                "progress": get_job_progress(
                    "\n".join(progress_lines), n_stages
                ),
            }
        if job["kind"] == "run" and not job.get("log_path"):
            job["log_path"] = get_run_log_path(job["wdir"], job["started"])

    try:
        started = time.monotonic()
        for i, cmd in enumerate([job["cmd"], *job.get("then", [])]):
            job["step"] = i
            save(job)
            proc = subprocess.Popen(
                cmd,
                cwd=job["wdir"],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                env=os.environ | {"PYTHONUNBUFFERED": "1"},
                text=True,
                errors="replace",
            )
            reader = threading.Thread(target=read_output, args=(proc.stdout,))
            reader.start()
            while True:
                try:
                    returncode = proc.wait(timeout=JOB_SAVE_SECONDS)
                    break
                except subprocess.TimeoutExpired:
                    if (
                        job["kind"] == "detect"
                        and time.monotonic() - started > DETECT_JOB_SECONDS
                    ):
                        proc.kill()
                        tail.append(
                            f"Error: Reading '{job['script_path']}' took "
                            "too long"
                        )
                    update(job)
                    save(job)
            reader.join()
            if returncode != 0:
                break
    except OSError as e:
        tail.append(str(e))
        returncode = 1
    update(job)
    lines = list(tail)
    job.pop("progress")
    job |= {
        "returncode": returncode,
        "finished": datetime.now(timezone.utc).isoformat(),
    }
    if returncode != 0:
        error = next(
            (x for x in reversed(lines) if x.startswith("Error: ")),
            lines[-1] if lines else "It failed",
        ).removeprefix("Error: ")
        # Which step, for a job with several, e.g., a create
        if job.get("steps") and job["step"] < len(job["steps"]):
            error = f"{job['steps'][job['step']]} failed: {error}"
        job |= {"status": "failed", "error": error}
        if re.search(r"overleaf_token|overleaf login", error):
            job |= {
                "error": OVERLEAF_AUTH_MISSING,
                # As the hub says it, so the extension asks for credentials
                "error_status": 401,
            }
    else:
        job["status"] = "succeeded"
        if job["kind"] in ("clone", "create"):
            project = job["project"]
            # As the hub named a new one, which is only known now
            if job["kind"] == "create":
                ck_info = calkit.load_calkit_info(wdir=job["location"])
                if ck_info.get("owner") and ck_info.get("name"):
                    project = f"{ck_info['owner']}/{ck_info['name']}"
            job["result"] = {"path": job["location"], "project": project}
            calkit.record_project_path(job["location"])
            # So it's found, rather than none being, until that's looked
            # into again
            set_checkouts_found(
                get_checkouts_key(*project.split("/", 1)), None
            )
        elif job["kind"] == "detect":
            import calkit.pipeline.detect

            try:
                job["result"] = (
                    calkit.pipeline.detect.get_detection_from_output(
                        "".join(printed)
                    )
                )
            except ValueError:
                job |= {
                    "status": "failed",
                    "error": f"Can't read '{job['script_path']}'",
                }
        elif job["kind"] == "sync":
            after = {"project": get_head(job["wdir"]), **get_overleaf_heads()}
            overleaf_ids = [k for k in after if k != "project"]
            job["result"] = {
                "commits_from_overleaf": 0,
                "overleaf_commit": next(
                    (after[k] for k in overleaf_ids if after[k]), ""
                ),
                "project_commit": after["project"] or "",
                "committed_overleaf": any(
                    after[k] != before.get(k) for k in overleaf_ids
                ),
                "committed_project": after["project"] != before["project"],
            }
    save(job)
    # TeX Live takes up to a minute to set up from nothing, so it's done now
    # rather than in the first run, which waits on it otherwise
    if job["kind"] == "clone" and job["status"] == "succeeded":
        try:
            envs = calkit.load_calkit_info(wdir=job["location"]).get(
                "environments", {}
            )
        except Exception:
            envs = {}
        for name, env in (envs or {}).items():
            if env.get("kind") == "texlive":
                subprocess.run(
                    get_calkit_cmd() + ["check", "env", "--name", name],
                    cwd=job["location"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )


def get_figures(wdir: str) -> dict:
    """A checkout's figures as the hub lists them, paths and titles only:
    those declared, detected, and made by a stage or with a recorded
    origin, as ``calkit list figures`` finds them.
    """
    import calkit.pipeline

    items = [
        {
            "path": figure["path"],
            "title": figure.get("title")
            or os.path.splitext(os.path.basename(figure["path"]))[0],
        }
        for figure in calkit.pipeline.list_artifacts("figures", wdir=wdir)
        if isinstance(figure.get("path"), str)
    ]
    return {"items": items, "total": len(items)}


def get_stage_status(stale: list, has_run: bool) -> dict:
    """A stage's status, as the hub gives it, from DVC's stale entries for
    it, i.e., one per iteration that's out of date.
    """
    if not has_run:
        state = "not-run"
    elif not stale:
        state = "up-to-date"
    elif all(s.always_run for s in stale):
        state = "always-run"
    else:
        state = "stale"
    return {
        "status": state,
        "modified_command": any(s.modified_command for s in stale),
        "modified_inputs": list(
            dict.fromkeys(p for s in stale for p in s.modified_inputs)
        ),
        "modified_outputs": list(
            dict.fromkeys(p for s in stale for p in s.modified_outputs)
        ),
        "missing_outputs": list(
            dict.fromkeys(p for s in stale for p in s.stale_outputs)
        ),
    }


def get_printed_numbers(wdir: str) -> list[dict]:
    """Numbers the pipeline's notebooks printed, by notebook and cell, from
    their saved outputs, or the copy the pipeline ran if they're saved
    without, which a number typed into a document may have been copied
    from, then those they set variables to, which one may repeat.
    """
    import calkit.notebooks

    def read_notebook(path: str) -> dict | None:
        fpath = os.path.join(wdir, path)
        try:
            if os.path.getsize(fpath) > MAX_VALUE_FILE_BYTES * 5:
                return None
            with open(fpath, encoding="utf-8") as f:
                nb = json.load(f)
        except (OSError, ValueError):
            return None
        return nb if isinstance(nb, dict) else None

    ck_info = calkit.load_calkit_info(wdir=wdir, read_only=True)
    stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    found = []
    for name, stage in stages.items():
        # A parameterized notebook's values are cited by file, not notebook
        if (
            not isinstance(stage, dict)
            or stage.get("kind") != "jupyter-notebook"
            or stage.get("parameters")
            or not isinstance(stage.get("notebook_path"), str)
        ):
            continue
        notebook = calkit.notebooks.get_stage_notebook_path(stage)
        executed = calkit.notebooks.get_executed_notebook_path(
            stage["notebook_path"], "notebook"
        )
        where = {"notebook": notebook, "stage": name}
        for path in (
            notebook,
            os.path.join(stage.get("wdir") or "", executed),
        ):
            printed = calkit.notebooks.find_printed_numbers(
                read_notebook(path) or {}
            )
            if printed:
                found += [where | p for p in printed]
                break
        found += [
            where | a
            for a in calkit.notebooks.find_assigned_numbers(
                read_notebook(notebook) or {}
            )
        ]
    return found


def get_notebook_code(
    wdir: str,
    stage: Any,
    key: Any = None,
    path: Any = None,
    cell_id: Any = None,
) -> dict:
    """The cells of the notebook a stage runs, in order, each with its
    ``kind``, ``source``, and what the stage ``saves`` after it, i.e., its
    values by variable and its figures and tables by path, to read the code
    behind one of them without running anything.

    ``cell_index`` is the cell saving the value named by ``key``, as a
    document cites it, or, without a key, the figure or table at ``path``,
    or None if no cell is declared to, e.g., for a file the notebook's own
    code writes, or the cell with ``cell_id``, if given, e.g., one that
    only prints a number so far. ``language`` is what to highlight it as,
    if that's known.
    """
    import posixpath

    import calkit.notebooks

    if not isinstance(stage, str) or not stage:
        raise ValueError("A stage must be a string")
    ck_info = calkit.load_calkit_info(wdir=wdir, read_only=True)
    ck_stage = ((ck_info.get("pipeline") or {}).get("stages") or {}).get(stage)
    if (
        not isinstance(ck_stage, dict)
        or ck_stage.get("kind") != "jupyter-notebook"
        or not isinstance(ck_stage.get("notebook_path"), str)
    ):
        raise ValueError(f"Stage '{stage}' doesn't run a notebook")
    notebook = calkit.notebooks.get_stage_notebook_path(ck_stage)
    full_path = get_full_path(wdir, notebook)
    if not os.path.isfile(full_path):
        raise ValueError(f"{notebook} isn't on this machine")
    # Its saved outputs can make it far bigger than its code
    if os.path.getsize(full_path) > MAX_VALUE_FILE_BYTES * 5:
        raise ValueError(f"{notebook} is too big to show here")
    try:
        with open(full_path, encoding="utf-8") as f:
            nb = json.load(f)
    except ValueError:
        nb = None
    if not isinstance(nb, dict) or not isinstance(nb.get("cells"), list):
        raise ValueError(f"{notebook} can't be read as a notebook")
    # What's saved after each cell, by its ID, and which one is asked about;
    # a value's key names its variable first, e.g., 'fit.slope' is in 'fit',
    # and only counts in the file the stage saves its cells' values to
    path = posixpath.normpath(path) if isinstance(path, str) else None
    variable = None
    if isinstance(key, str) and path in (
        None,
        notebook,
        calkit.notebooks.get_stage_values_path(ck_stage, ck_info),
    ):
        variable = key.split(".")[0]
    saves: dict[str, list[str]] = {}
    wanted_id = None
    for output in ck_stage.get("cell_outputs") or []:
        if not isinstance(output, dict) or not output.get("cell_id"):
            continue
        if output.get("kind") == "value":
            name = str(output.get("variable_name"))
            wanted = variable is not None and name == variable
        else:
            name = posixpath.normpath(
                posixpath.join(
                    ck_stage.get("wdir") or "",
                    calkit.notebooks.get_normalized_output_path(
                        str(output.get("output_path"))
                    ),
                )
            )
            wanted = key is None and name == path
        saves.setdefault(str(output["cell_id"]), []).append(name)
        if wanted:
            wanted_id = str(output["cell_id"])
    if isinstance(cell_id, str) and cell_id:
        wanted_id = cell_id
    cells = []
    cell_index = None
    n_bytes = 0
    for i, cell in enumerate(nb["cells"]):
        cell = cell if isinstance(cell, dict) else {}
        source = cell.get("source", "")
        source = "".join(source) if isinstance(source, list) else str(source)
        n_bytes += len(source.encode())
        cell_id = str(cell.get("id") or "")
        if wanted_id is not None and cell_id == wanted_id:
            cell_index = i
        cells.append(
            {
                "kind": cell.get("cell_type"),
                "source": source,
                "saves": saves.get(cell_id, []),
            }
        )
    # With room for how JSON writes it, since a reply has a size limit
    if n_bytes > SOURCE_MAX_BYTES // 2:
        raise ValueError(f"{notebook} has too much code to show here")
    language = ck_stage.get("language")
    metadata = nb.get("metadata")
    for field, name in [("language_info", "name"), ("kernelspec", "language")]:
        described = metadata.get(field) if isinstance(metadata, dict) else None
        if not language and isinstance(described, dict):
            language = described.get(name)
    return {
        "notebook_path": notebook,
        "language": NOTEBOOK_LANGUAGES.get(str(language or "python").lower()),
        "cells": cells,
        "cell_index": cell_index,
    }


def get_content_paths(wdir: str) -> list[str]:
    """Every file in a checkout someone might pick, as the hub lists a
    project's: what Git tracks, and what the pipeline makes with DVC, by its
    own path rather than its ``.dvc`` file, with files not yet saved, e.g.,
    a script just written, since here they're there to pick.
    """
    import calkit.dvc
    import calkit.git

    lock_outs = {
        out["path"]
        for stage in calkit.dvc.read_lock_stages(wdir=wdir).values()
        if isinstance(stage, dict)
        for out in stage.get("outs") or []
        if isinstance(out, dict)
        and isinstance(out.get("path"), str)
        and not str(out.get("md5", "")).endswith(".dir")
    }
    repo = calkit.git.get_repo(wdir)
    # Unquoted, e.g., for names that aren't ASCII
    listed = repo.git.ls_files("-z", "-co", "--exclude-standard").split("\0")
    paths = set(lock_outs)
    for path in listed:
        if not path or path.startswith(".dvc/"):
            continue
        paths.add(path.removesuffix(".dvc"))
    return sorted(paths)


def get_project_path(wdir: str, value: Any, what: str) -> str:
    """A path the extension gave, relative to a checkout, refusing one
    that isn't in it, e.g., through a symlink.
    """
    import posixpath

    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"A {what} path is required")
    # One given in full, e.g., from a file picker, is made relative
    path = posixpath.normpath(
        os.path.relpath(
            os.path.join(wdir, value.strip()), os.path.abspath(wdir)
        ).replace("\\", "/")
    )
    real = os.path.realpath(os.path.join(wdir, path))
    if path.startswith("../") or not real.startswith(
        os.path.join(os.path.realpath(wdir), "")
    ):
        raise ValueError(f"'{value}' isn't in the project")
    return path


def is_dvc_tracked(wdir: str, path: str) -> bool:
    """Whether a path in a checkout has its own .dvc file or a folder's,
    whether or not it's pulled.
    """
    parts = path.split("/")
    return any(
        os.path.isfile(os.path.join(wdir, *parts[:n]) + ".dvc")
        for n in range(1, len(parts) + 1)
    )


def get_changed_paths(repo: Any) -> set[str]:
    """Paths in a checkout that aren't committed, untracked ones too."""
    # Unquoted, e.g., for names that aren't ASCII
    entries = iter(repo.git.status("--porcelain", "-z", "-uall").split("\0"))
    paths = set()
    for entry in entries:
        if len(entry) > 3:
            paths.add(entry[3:])
        # A rename or copy is followed by where it came from
        if entry[:1] in ("R", "C"):
            paths.add(next(entries, ""))
    return paths - {""}


def commit_change(
    wdir: str,
    ck_info: dict,
    write: Callable[[], list[str]],
    message: str,
    checked: Iterable[str] = (),
    also_commit: Iterable[str] = (),
    compile_pipeline: bool = True,
) -> None:
    """Change a checkout as the hub would its clone, and commit only that,
    since anything else changed here is someone's work in progress.

    ``write`` writes any files, returning their paths, and may add to
    ``ck_info``, which is written as calkit.yaml after it, and the pipeline
    compiled into dvc.yaml, which is committed too, unless
    ``compile_pipeline`` is false. Refused if calkit.yaml or ``checked``
    have unsaved changes, which would be swept up or overwritten, but not
    dvc.yaml, which is only ever compiled from calkit.yaml, e.g., by
    checking the pipeline's status; ``also_commit`` are committed even so,
    e.g., a new script. If any of it fails, files it changed are put back and files
    that appeared while it ran are deleted. Nothing's pushed; a run and
    sync does that.
    """
    import calkit.git
    import calkit.pipeline

    repo = calkit.git.get_repo(wdir)
    changed_before = get_changed_paths(repo)
    for path in ["calkit.yaml", *checked]:
        if path in changed_before:
            raise ValueError(
                f"{path} has changes that aren't saved; save or discard "
                "them first"
            )
    try:
        written = write()
        with open(
            os.path.join(wdir, "calkit.yaml"), "w", encoding="utf-8"
        ) as f:
            calkit.ryaml.dump(ck_info, f)
        if compile_pipeline:
            calkit.pipeline.to_dvc(ck_info=ck_info, wdir=wdir, write=True)
        commit_paths = sorted(
            (get_changed_paths(repo) - changed_before)
            | set(written)
            | {"calkit.yaml"}
            | (
                {"dvc.yaml"}
                if compile_pipeline
                and os.path.isfile(os.path.join(wdir, "dvc.yaml"))
                else set()
            )
            | (set(also_commit) & changed_before)
        )
        repo.git.add("--", *commit_paths)
        # Already as asked, e.g., when saved before
        if repo.git.diff("--cached", "--name-only", "--", *commit_paths):
            repo.git.commit("-m", message, "--", *commit_paths)
    except Exception:
        # Put back what was written, so it isn't left half done, and a try
        # again isn't refused for unsaved changes to it
        undo = sorted(get_changed_paths(repo) - changed_before)
        if undo:
            repo.git.reset("-q", "--", *undo)
            tracked = [
                p
                for p in repo.git.ls_files("-z", "--", *undo).split("\0")
                if p
            ]
            if tracked:
                repo.git.checkout("--", *tracked)
            for path in set(undo) - set(tracked):
                if os.path.isfile(os.path.join(wdir, path)):
                    os.remove(os.path.join(wdir, path))
        raise


def get_script_path(wdir: str, value: Any) -> str:
    """A script in a checkout that a stage can be made from."""
    import calkit.pipeline.detect

    script_path = get_project_path(wdir, value, "script")
    if not script_path.lower().endswith(calkit.pipeline.detect.SCRIPT_EXTS):
        raise ValueError(calkit.pipeline.detect.SCRIPT_EXTS_MESSAGE)
    if not os.path.isfile(os.path.join(wdir, script_path)):
        raise ValueError(f"'{script_path}' isn't in the project")
    return script_path


def get_file_stat(path: str) -> list[float]:
    """A file's size and modification time, to tell it's changed."""
    stat = os.stat(path)
    return [stat.st_size, stat.st_mtime]


def get_detection(wdir: str, script_path: str, job_id: Any) -> dict:
    """What ``calkit xr --dry-run`` finds in a script: from a detect job
    run for it, unless it's changed since, else read now.

    The job is this host's own record, so what's planned from it can't be
    made up by whoever asks.
    """
    import calkit.pipeline.detect

    # Read in this process from the checkout, as the pipeline's status is;
    # what's answered at the same time uses full paths
    if job_id is None:
        prev_wdir = os.getcwd()
        try:
            os.chdir(wdir)
            return calkit.pipeline.detect.detect_stage(
                [script_path], calkit.load_calkit_info()
            ).model_dump()
        finally:
            os.chdir(prev_wdir)
    job = get_job(str(job_id))
    if (
        job["kind"] != "detect"
        or job["wdir"] != wdir
        or (job["script_path"] != script_path)
    ):
        raise ValueError(f"Job {job_id} didn't read '{script_path}'")
    if job["status"] != "succeeded":
        raise ValueError(job.get("error") or f"Job {job_id} hasn't finished")
    if job["script_stat"] != get_file_stat(os.path.join(wdir, script_path)):
        raise ValueError(f"'{script_path}' changed since it was read")
    detected: dict = job["result"]
    return detected


def add_stage_from_script(wdir: str, msg: dict) -> dict:
    """Make a stage from a script already in a checkout, as the hub does
    for one in its clone, read rather than run, as ``calkit xr --dry-run``
    reads it.

    Without ``save``, nothing is written, so what it would be can be shown
    first. With it, the stage, its environment, and each document changed
    to show what it makes from where it's made are committed, and only
    those, since anything else changed here is someone's work in progress.
    Nothing's pushed; a run and sync does that. With ``detectJob``, what
    the script does is what that detect job found, rather than read now.
    """
    import calkit.git
    import calkit.pipeline
    import calkit.pipeline.detect

    script_path = get_script_path(wdir, msg.get("scriptPath"))
    # Uploads go through the hub, which reads them in a checkout of their
    # own; here the script and its data are already on this machine
    if msg.get("content") is not None:
        raise ValueError(
            "Put the script in the project's folder on this machine, then "
            "find it in the project"
        )
    if msg.get("data"):
        raise ValueError(
            "Move the data the script reads into the project's folder, and "
            "change the script to read it from there"
        )
    shows = msg.get("shows")
    produces = msg.get("produces")
    repo = calkit.git.get_repo(wdir)
    # Elsewhere, e.g., in CI, a stage couldn't run a script Git leaves out
    if repo.ignored(script_path):
        raise ValueError(
            f"'{script_path}' is ignored by Git, so the stage couldn't run "
            "anywhere else; stop ignoring it first"
        )
    ck_info = calkit.load_calkit_info(wdir=wdir)
    plan = calkit.pipeline.detect.get_stage_from_script_plan(
        script_path,
        get_detection(wdir, script_path, msg.get("detectJob")),
        ck_info,
        wdir=wdir,
        shows=get_project_path(wdir, shows, "shown") if shows else None,
        produces=(
            get_project_path(wdir, produces, "output") if produces else None
        ),
        is_dvc_output=lambda path: is_dvc_tracked(wdir, path),
    )
    result = {
        key: value
        for key, value in plan.items()
        if key not in ("stage", "env", "included")
    } | {
        "rewritten": [],
        "included_in": sorted(plan["included"]),
        "git_repo_url": ck_info.get("git_repo_url") or "",
        "saved": False,
    }
    if not msg.get("save"):
        return result
    commit_change(
        wdir,
        ck_info,
        lambda: calkit.pipeline.write_stage_from_script(
            plan, ck_info, wdir=wdir
        ),
        f"Add stage {plan['stage_name']} for {script_path}",
        checked=plan["included"],
        also_commit=[script_path],
    )
    result["saved"] = True
    return result


def move_external_data(wdir: str, msg: dict) -> dict:
    """Copy data a script reads from outside the project into it, point
    the script at the copy, and commit both, so its stage can run anywhere.

    The original is left where it was, since something else may read it.
    """
    import posixpath
    import shutil

    import calkit.detect

    script_path = get_project_path(wdir, msg.get("scriptPath"), "script")
    external = msg.get("external")
    if not isinstance(external, str) or not external.strip():
        raise ValueError("Say which data to move")
    dest = get_project_path(wdir, msg.get("dest"), "data")
    # What a script names is relative to where it runs: a notebook's folder,
    # or else the project
    run_dir = (
        posixpath.dirname(script_path)
        if script_path.lower().endswith(".ipynb")
        else "."
    )
    source = os.path.normpath(
        os.path.join(wdir, run_dir, os.path.expanduser(external))
    )
    if not os.path.exists(source):
        raise ValueError(f"'{external}' isn't on this machine")
    full_dest = os.path.join(wdir, dest)
    if os.path.lexists(full_dest) or is_dvc_tracked(wdir, dest):
        raise ValueError(
            f"'{dest}' is already in the project; pick another place for it"
        )
    full_script = os.path.join(wdir, script_path)
    with open(full_script, encoding="utf-8", newline="") as f:
        original = f.read()
    text, found = calkit.detect.rewrite_paths(
        original, {external: posixpath.relpath(dest, run_dir)}
    )
    if not found:
        raise ValueError(
            f"Couldn't find '{external}' written out in {script_path}; "
            "change it there by hand"
        )
    os.makedirs(os.path.dirname(full_dest) or wdir, exist_ok=True)
    if os.path.isdir(source):
        shutil.copytree(source, full_dest)
    else:
        shutil.copy2(source, full_dest)
    with open(full_script, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    # Git or DVC, by what it is, as 'calkit add' decides
    res = subprocess.run(
        get_calkit_cmd()
        + [
            "add",
            dest,
            script_path,
            "-m",
            f"Move {external} into the project as {dest}",
        ],
        cwd=wdir,
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        if os.path.isdir(full_dest):
            shutil.rmtree(full_dest)
        elif os.path.exists(full_dest):
            os.remove(full_dest)
        with open(full_script, "w", encoding="utf-8", newline="") as f:
            f.write(original)
        raise ValueError(
            (res.stderr or res.stdout).strip() or f"Couldn't add {dest}"
        )
    return {"path": dest, "script_path": script_path}


def record_origin(wdir: str, msg: dict) -> dict:
    """Record who made a file in a checkout or where it was imported from,
    as the hub records a misc artifact, committed here.
    """
    import calkit.dvc
    import calkit.provenance

    path = get_project_path(wdir, msg.get("path"), "file")
    created_by = msg.get("createdBy")
    imported_from = msg.get("importedFrom")
    if created_by is not None and not isinstance(created_by, list):
        raise ValueError("Who created it must be a list of people")
    if imported_from is not None and not isinstance(imported_from, dict):
        raise ValueError("Where it was imported from must be a mapping")
    ck_info = calkit.load_calkit_info(wdir=wdir)
    ck_info, entry = calkit.provenance.add_origin(
        ck_info, path, created_by=created_by, imported_from=imported_from
    )
    # Whether tracked by Git or DVC, or made by a stage and not pulled, it
    # has to be in the project to attribute
    lock_outs = [
        out["path"].rstrip("/")
        for stage in calkit.dvc.read_lock_stages(wdir=wdir).values()
        for out in (stage or {}).get("outs") or []
        if isinstance(out, dict) and isinstance(out.get("path"), str)
    ]
    if not (
        os.path.exists(os.path.join(wdir, path))
        or is_dvc_tracked(wdir, path)
        or any(path == o or path.startswith(o + "/") for o in lock_outs)
    ):
        raise ValueError(f"'{path}' isn't in the project")
    # Only calkit.yaml's artifacts change, which the pipeline doesn't read
    commit_change(
        wdir,
        ck_info,
        lambda: [],
        msg.get("message") or f"Record where {path} came from",
        compile_pipeline=False,
    )
    return entry


def add_export_stage(wdir: str, msg: dict) -> dict:
    """Add the stage that exports a figure from the file it's drawn in, as
    the hub does, committed here.

    An app that can do it as the pipeline runs does, unless another is
    named; otherwise it's a manual step. Without ``save`` set false, it's
    added; with it, only shown. A file the stage needs that isn't in Git
    yet, e.g., a Photoshop file, is committed with it, or stored with DVC
    if it's too big for Git or a kind DVC stores, e.g., a slide deck.
    """
    import subprocess

    import calkit.export
    import calkit.git
    import calkit.pipeline
    import calkit.provenance
    from calkit.core import DVC_EXTENSIONS

    source = get_project_path(wdir, msg.get("source"), "source")
    output = get_project_path(wdir, msg.get("output"), "output")
    app = msg.get("app") or None
    exporter = calkit.export.exporter_for(source, output, app=app)
    stage = calkit.export.export_stage(source, output, app=app)
    name = calkit.export.export_stage_name(output)
    out = {
        "name": name,
        "stage": stage,
        "exported_by": exporter.app if exporter else None,
        "saved": False,
    }
    if not msg.get("save", True):
        return out
    # Uploads go through the hub; here the files are already on this
    # machine
    files = []
    for file in msg.get("files") or []:
        if not isinstance(file, dict):
            raise ValueError("Each file must be a mapping")
        if file.get("content") is not None:
            raise ValueError(
                "Put the file in the project's folder on this machine, "
                "then find it in the project"
            )
        path = get_project_path(wdir, file.get("path"), "file")
        if not (
            os.path.isfile(os.path.join(wdir, path))
            or is_dvc_tracked(wdir, path)
        ):
            raise ValueError(f"'{path}' isn't in the project")
        if file.get("created_by_me") and not (
            calkit.provenance.can_be_created_by_person(path)
        ):
            raise ValueError(
                f"'{path}' is exported from something itself, so it can't "
                "be created by a person; add the file it's made from, e.g., "
                "a Photoshop file"
            )
        files.append((path, bool(file.get("created_by_me"))))
    repo = calkit.git.get_repo(wdir)
    ck_info = calkit.load_calkit_info(wdir=wdir)
    stage_name, stage = calkit.pipeline.get_stage_to_add(
        stage,
        ck_info,
        name=name,
        is_tracked=lambda p: bool(repo.git.ls_files("--", p).strip()),
    )
    # Slides are exported with PowerPoint or LibreOffice if either is
    # installed here, else in Calkit's LibreOffice image, as on the hub
    if stage.get("kind") == "pptx-export" and not stage.get("environment"):
        env_name, env = calkit.export.get_local_slide_environment(ck_info)
        stage["environment"] = env_name
        if env is not None:
            ck_info.setdefault("environments", {})[env_name] = env
        exporter = calkit.export.get_slide_exporter(env_name, ck_info=ck_info)[
            0
        ]
    created = [path for path, by_me in files if by_me]
    if created:
        # Whoever commits here, as Git knows them
        with repo.config_reader() as config:
            email = config.get_value("user", "email", "")
            person_name = config.get_value("user", "name", "")
        if not email:
            raise ValueError(
                "Git doesn't know your email address, to record who made "
                f"{created[0]}; set it with 'git config --global user.email'"
            )
        person = {"email": str(email)}
        if person_name:
            person["name"] = str(person_name)
        ck_info = calkit.provenance.add_creator(ck_info, created, person)
    if not ck_info.get("pipeline"):
        ck_info["pipeline"] = {}
    if not ck_info["pipeline"].get("stages"):
        ck_info["pipeline"]["stages"] = {}
    ck_info["pipeline"]["stages"][stage_name] = stage
    untracked = [
        path
        for path, _ in files
        if not repo.git.ls_files("--", path).strip()
        and not is_dvc_tracked(wdir, path)
    ]
    # Stored as 'calkit add' would, e.g., an Office file with DVC
    to_dvc = [
        path
        for path in untracked
        if os.path.getsize(os.path.join(wdir, path)) > FILE_GIT_MAX_BYTES
        or os.path.splitext(path)[1].lower() in DVC_EXTENSIONS
    ]
    # Elsewhere, e.g., in CI, the stage couldn't read a file Git leaves out
    for path in untracked:
        if path not in to_dvc and repo.ignored(path):
            raise ValueError(
                f"'{path}' is ignored by Git, so the stage couldn't run "
                "anywhere else; stop ignoring it first"
            )

    def write() -> list[str]:
        # Stored with DVC, as the hub stores an upload;
        # in its own process, since DVC prints, and this one's output is
        # the extension's
        for path in to_dvc:
            res = subprocess.run(
                calkit.get_calkit_cmd() + ["dvc", "add", path],
                cwd=wdir,
                capture_output=True,
                text=True,
            )
            if res.returncode != 0:
                raise ValueError(
                    f"DVC couldn't store {path}: "
                    + (res.stderr or res.stdout).strip()
                )
        return [path + ".dvc" for path in to_dvc]

    commit_change(
        wdir,
        ck_info,
        write,
        f"Export {output} from {source}"
        + (f" with {exporter.app}" if exporter else " manually"),
        also_commit=[p for p in untracked if p not in to_dvc],
    )
    return out | {
        "name": stage_name,
        "stage": stage,
        "exported_by": exporter.app if exporter else None,
        "saved": True,
    }


def get_pipeline(wdir: str) -> dict:
    """A checkout's pipeline as the hub summarizes one: the stages in
    calkit.yaml's order, each one's status here, and the compiled DVC
    stages, with what each runs, reads, and makes.

    Environments aren't checked, since that can build them, which a look
    at the pipeline shouldn't do.
    """
    import calkit.dvc
    import calkit.pipeline

    def detects_inputs(name: str) -> bool:
        # The stage compiling made to detect a stage's inputs
        parsed = calkit.pipeline.parse_generated_stage_name(name)
        return parsed is not None and parsed[1] is None

    ck_info = calkit.load_calkit_info(wdir=wdir, read_only=True)
    ck_stages = list((ck_info.get("pipeline") or {}).get("stages") or {})
    prev_wdir = os.getcwd()
    try:
        os.chdir(wdir)
        status = calkit.pipeline.get_status(
            ck_info=ck_info,
            check_environments=False,
            clean_notebooks=True,
            compile_to_dvc=True,
            quiet_environment_checks=True,
        )
        dvc_stages = calkit.dvc.read_pipeline().get("stages", {})
        lock_stages = calkit.dvc.read_lock_stages()
        frozen_bases = calkit.pipeline.frozen_tainted_stage_names(
            ck_info=ck_info, wdir="."
        )
    finally:
        os.chdir(prev_wdir)
    stage_statuses = {}
    # Stale stages are as shown, with an item as 'name@item', so each is
    # counted toward its stage, and one detecting a stage's inputs is
    # folded into it or its items already
    ran = {
        calkit.pipeline.get_shown_stage_name(n)
        for n in lock_stages
        if not detects_inputs(n)
    }
    locked_bases = {n.split("@")[0] for n in ran}
    for name in ck_stages:
        stale = [
            s
            for key, s in status.stale_stages.items()
            if key.split("@")[0] == name
        ]
        stage_statuses[name] = get_stage_status(
            stale, has_run=name in locked_bases
        )
    # Keyed as shown, i.e., by each current entry in dvc.lock, with an
    # item's own stage as the item, and stages never run under their own
    # names
    live_lock_stages = calkit.pipeline.get_live_lock_stages(
        lock_stages,
        {n: s for n, s in dvc_stages.items() if isinstance(s, dict)},
    )
    lock_stage_statuses = {}
    for name in dvc_stages:
        shown_name = calkit.pipeline.get_shown_stage_name(name)
        if (
            not name.startswith("_")
            and not detects_inputs(name)
            and shown_name not in ran
            and shown_name not in locked_bases
        ):
            lock_stage_statuses[shown_name] = get_stage_status(
                [], has_run=False
            )
    shown_live = [
        calkit.pipeline.get_shown_stage_name(n)
        for n in live_lock_stages
        if not detects_inputs(n)
    ]
    for name in shown_live:
        stale_stage = status.stale_stages.get(name)
        lock_stage_statuses[name] = get_stage_status(
            [stale_stage] if stale_stage is not None else [], has_run=True
        )
    return {
        "ck_stages": ck_stages,
        "stage_statuses": stage_statuses,
        "lock_stage_statuses": lock_stage_statuses,
        "frozen": sorted(
            n for n in shown_live if n.split("@")[0] in frozen_bases
        ),
        "status": "stale" if status.is_stale else "up-to-date",
        "error": "; ".join(status.errors) or None,
        "dvc_stages": {
            name: stage
            for name, stage in dvc_stages.items()
            if isinstance(stage, dict)
        },
    }


# Each checkout's pipeline, as last read for provenance, with when and the
# modification times of the files it was read from
_recent_pipelines: dict[str, tuple[float, list[float], dict]] = {}


def get_recent_pipeline(wdir: str) -> dict:
    """``get_pipeline``'s answer, reused for ``PIPELINE_REUSE_SECONDS``
    while calkit.yaml, dvc.yaml, and dvc.lock are unchanged, since a
    figure's provenance is asked for once for each file it could be, and
    each check of the pipeline's status takes a while.
    """
    import time

    stamp = [
        os.path.getmtime(p) if os.path.isfile(p) else 0.0
        for p in (
            os.path.join(wdir, name)
            for name in ("calkit.yaml", "dvc.yaml", "dvc.lock")
        )
    ]
    recent = _recent_pipelines.get(wdir)
    if (
        recent is not None
        and time.time() - recent[0] < PIPELINE_REUSE_SECONDS
        and recent[1] == stamp
    ):
        return recent[2]
    pipeline = get_pipeline(wdir)
    _recent_pipelines[wdir] = (time.time(), stamp, pipeline)
    return pipeline


def get_provenance(wdir: str, path: Any, key: str | None = None) -> dict:
    """Where a path in a checkout, or one value in a results file, came
    from, as the hub's provenance says it, from the checkout as it is,
    including what isn't saved yet.
    """
    import posixpath

    import calkit.dvc
    import calkit.provenance

    def get_full_path(p: str) -> str | None:
        # None for one a symlink takes outside the project
        full_path = os.path.join(wdir, *p.split("/"))
        real_path = os.path.realpath(full_path)
        if real_path != root and not real_path.startswith(root + os.sep):
            return None
        return full_path

    def read_bytes(p: str) -> bytes:
        full_path = get_full_path(p)
        if full_path is None:
            raise ValueError(f"{p} isn't in the project")
        if os.path.getsize(full_path) > MAX_VALUE_FILE_BYTES:
            raise ValueError(f"{p} is too big to read")
        with open(full_path, "rb") as f:
            return f.read()

    def listdir(p: str) -> list[str]:
        full_path = get_full_path(p)
        return os.listdir(full_path) if full_path is not None else []

    def is_file(p: str) -> bool:
        full_path = get_full_path(p)
        return full_path is not None and os.path.isfile(full_path)

    def is_dir(p: str) -> bool:
        full_path = get_full_path(p)
        return full_path is not None and os.path.isdir(full_path)

    def get_dir_relpaths(md5: str) -> set[str] | None:
        # What a folder output holds, from its manifest in the DVC cache, if
        # it's there
        manifest_path = os.path.join(
            wdir, ".dvc", "cache", "files", "md5", md5[:2], md5[2:]
        )
        try:
            with open(manifest_path) as f:
                entries = json.load(f)
            return {e["relpath"] for e in entries}
        except Exception:
            return None

    def is_dvc_output(p: str) -> bool:
        # E.g., a file in a folder a stage makes that isn't pulled here
        for out in lock_outs:
            out_path = out["path"].rstrip("/")
            if not p.startswith(out_path + "/"):
                continue
            md5 = out.get("md5") or out.get("hash") or ""
            relpaths = get_dir_relpaths(md5) if md5.endswith(".dir") else None
            if relpaths is None or p[len(out_path) + 1 :] in relpaths:
                return True
        return False

    if not isinstance(path, str):
        raise ValueError("A path must be a string")
    path = posixpath.normpath(path.strip().replace("\\", "/"))
    if (
        path in (".", "..")
        or path.startswith(("/", "../"))
        or re.match(r"^[A-Za-z]:", path)
    ):
        raise ValueError(f"{path} isn't a path in the project")
    root = os.path.realpath(wdir)
    pipeline = get_recent_pipeline(wdir)
    dvc_lock = {"stages": calkit.dvc.read_lock_stages(wdir=wdir)}
    lock_outs = [
        out
        for stage in dvc_lock["stages"].values()
        for out in (stage or {}).get("outs") or []
        if isinstance(out, dict) and isinstance(out.get("path"), str)
    ]
    return calkit.provenance.get_path_provenance(
        path,
        key=key,
        ck_info=calkit.load_calkit_info(wdir=wdir, read_only=True),
        dvc_yaml={"stages": pipeline["dvc_stages"]},
        dvc_lock=dvc_lock,
        stage_statuses=pipeline["lock_stage_statuses"],
        frozen=set(pipeline["frozen"]),
        is_file=is_file,
        is_dir=is_dir,
        listdir=listdir,
        read_bytes=read_bytes,
        is_dvc_output=is_dvc_output,
    )


def get_releases(wdir: str) -> dict:
    """A checkout's releases as ``calkit.yaml`` records them, oldest first,
    each with whether it's a draft, i.e., on an archival service with no Git
    tag here, which publishing it makes; the archival services a new one
    can go to; and what a new one would be made with: a name, the service
    used by default, the authors in CITATION.cff, or else the user's own
    details to start from, and the licenses it's given if the project has
    no license file.
    """
    import calkit.config
    import calkit.git
    import calkit.licenses
    import calkit.releases

    ck_info = calkit.load_calkit_info(wdir=wdir, read_only=True)
    recorded = ck_info.get("releases")
    recorded = recorded if isinstance(recorded, dict) else {}
    tag_names = [tag.name for tag in calkit.git.get_repo(wdir).tags]
    services = calkit.releases.SERVICES
    releases = []
    for name, release in recorded.items():
        if not isinstance(release, dict):
            continue
        releases.append(
            {
                "name": str(name),
                "kind": release.get("kind"),
                "path": release.get("path"),
                "publisher": release.get("publisher"),
                "date": str(release["date"]) if release.get("date") else None,
                "doi": release.get("doi"),
                "url": release.get("url"),
                "internal": bool(release.get("internal")),
                "draft": (
                    release.get("publisher") in services
                    and release.get("record_id") is not None
                    and not release.get("internal")
                    and str(name) not in tag_names
                ),
            }
        )
    authors = calkit.releases.read_authors_from_cff(
        os.path.join(wdir, "CITATION.cff")
    )
    has_license = calkit.licenses.find_license_file(wdir) is not None
    return {
        "releases": releases,
        "services": [
            {"id": service, "name": info["name"]}
            for service, info in services.items()
        ],
        "new": {
            "name": calkit.releases.get_next_name(
                [str(name) for name in recorded] + tag_names
            ),
            "service": calkit.config.read().default_archival_service,
            "authors": authors,
            "user_author": (
                None if authors else calkit.config.get_user_author()
            ),
            "license_ids": (
                None if has_license else list(RELEASE_DEFAULT_LICENSE_IDS)
            ),
        },
    }


def get_checkout_status(wdir: str) -> dict:
    """What's in a checkout that isn't saved, i.e., committed and pushed,
    or synced to Overleaf, without reaching the network, so it's quick and
    works offline.

    Overleaf's side is as of the last sync, which pulled it, so files listed
    as to push are ones changed here since, not edits made on Overleaf.
    """
    from filelock import FileLock, Timeout

    import calkit.git
    import calkit.overleaf
    from calkit.hub.link import get_workspace_git_status

    git_status = get_workspace_git_status(wdir, fetch=False)
    git_info = git_status["git"]
    unsaved = sorted(
        set(git_info["changed_files"])
        | set(git_info["staged_files"])
        | set(git_info["untracked_files"])
    )
    overleaf = []
    main_repo = calkit.git.get_repo(wdir)
    for path_in_project, sync_info in calkit.overleaf.get_sync_info(
        wdir=wdir
    ).items():
        project_id = sync_info.get("project_id")
        if not project_id:
            continue
        clone_path = os.path.join(
            wdir, calkit.overleaf.get_project_dir(project_id)
        )
        folder: dict[str, Any] = {"path": path_in_project}
        # Without a sync from this checkout, e.g., when the hub syncs it,
        # there's nothing here to compare with
        if not os.path.isdir(os.path.join(clone_path, ".git")):
            overleaf.append(folder | {"never_synced": True})
            continue
        # A sync going on would change what it's compared with
        file_lock = FileLock(clone_path + ".lock")
        try:
            file_lock.acquire(timeout=0)
        except Timeout:
            overleaf.append(folder | {"syncing": True})
            continue
        prev_wdir = os.getcwd()
        try:
            os.chdir(wdir)
            sync_status = calkit.overleaf.get_sync_status(
                main_repo=main_repo,
                overleaf_repo=calkit.git.get_repo(clone_path),
                path_in_project=path_in_project,
            )
            to_push = [f["project_path"] for f in sync_status["files_to_push"]]
            folder |= {
                "files_to_push": to_push[:MAX_LISTED_FILES],
                "n_files_to_push": len(to_push),
                "n_files_to_delete": len(sync_status["files_to_delete"]),
            }
        except Exception as e:
            folder["error"] = str(e)
        finally:
            os.chdir(prev_wdir)
            file_lock.release()
        overleaf.append(folder)
    return {
        "path": wdir,
        "branch": git_info["branch"],
        "unsaved_files": unsaved[:MAX_LISTED_FILES],
        "n_unsaved_files": len(unsaved),
        "commits_ahead": git_status["commits_ahead"],
        "overleaf": overleaf,
    }


def serve(stdin: BinaryIO, stdout: BinaryIO) -> None:
    """Answer the browser's requests until it disconnects, each in a thread
    of its own, so a quick one, e.g., checking on a job, isn't held up by a
    slow one, though those not in ``CONCURRENT_REQUEST_TYPES``, some of
    which change the working directory, take turns.
    """
    import threading

    write_lock = threading.Lock()
    turn_lock = threading.Lock()

    def warm_up() -> None:
        # What the slower requests need, imported while the first ones are
        # answered, rather than once they're asked
        import calkit.cli.overleaf  # noqa: F401
        import calkit.dvc  # noqa: F401
        import calkit.overleaf  # noqa: F401
        import calkit.pipeline  # noqa: F401

    def answer(msg: dict) -> None:
        kind = msg.get("type")
        started = time.monotonic()
        if kind in CONCURRENT_REQUEST_TYPES:
            reply = get_reply(msg)
        else:
            with turn_lock:
                reply = get_reply(msg)
        if kind in COUNTED_REQUESTS:
            calkit.usage.record(
                f"browser-link {kind}",
                outcome="ok" if reply.get("ok") else "error",
                seconds=time.monotonic() - started,
                source="browser",
            )
        with write_lock:
            try:
                write_message(stdout, reply)
            except ValueError as e:
                write_message(
                    stdout, {"id": msg.get("id"), "ok": False, "error": str(e)}
                )

    threading.Thread(target=warm_up, daemon=True).start()
    answering: list[threading.Thread] = []
    while True:
        try:
            msg = read_message(stdin)
        except ValueError as e:
            with write_lock:
                write_message(
                    stdout, {"id": None, "ok": False, "error": str(e)}
                )
            continue
        if msg is None:
            break
        thread = threading.Thread(target=answer, args=(msg,), daemon=True)
        thread.start()
        answering = [t for t in answering if t.is_alive()] + [thread]
    # What was asked is finished, e.g., a job started, even with no one left
    # to tell
    for thread in answering:
        thread.join()


# How long a command waits for the browser's Overleaf session, after which
# the extension isn't asked for it
OVERLEAF_SESSION_REQUEST_SECONDS = 300
# What the request holds once answered
OVERLEAF_SESSION_GIVEN = "given"


def get_overleaf_session_request_path() -> str:
    """Where a command here leaves its request for an Overleaf session."""
    return os.path.join(get_host_dir(), "overleaf-session-request")


def request_overleaf_session() -> None:
    """Ask the browser extension for the Overleaf session it's signed in
    with, which it gives the next time an Overleaf page loads.
    """
    request_path = get_overleaf_session_request_path()
    os.makedirs(os.path.dirname(request_path), exist_ok=True)
    with open(request_path, "w") as f:
        f.write(str(time.time()))


def cancel_overleaf_session_request() -> None:
    try:
        os.remove(get_overleaf_session_request_path())
    except OSError:
        pass


def overleaf_session_given() -> bool:
    """Whether the browser extension answered the request made here."""
    try:
        with open(get_overleaf_session_request_path()) as f:
            return f.read() == OVERLEAF_SESSION_GIVEN
    except OSError:
        return False


def overleaf_session_requested() -> bool:
    """Whether a command here asked for an Overleaf session lately."""
    try:
        with open(get_overleaf_session_request_path()) as f:
            asked_at = float(f.read())
    except (OSError, ValueError):
        return False
    return 0 <= time.time() - asked_at < OVERLEAF_SESSION_REQUEST_SECONDS


def save_overleaf_session(session: str) -> None:
    """Keep the Overleaf session the browser extension gives, if a command
    here asked for one and Overleaf accepts it, so one from a browser that
    isn't signed in is left for the next page to replace.
    """
    import calkit.config
    import calkit.overleaf

    if not overleaf_session_requested():
        raise ValueError("Nothing here asked for an Overleaf session")
    calkit.overleaf.WebClient(session).csrf_token
    calkit_config = calkit.config.read()
    calkit_config.overleaf_session = calkit.config.KeyringOptionalSecret(
        session
    )
    calkit_config.write()
    # Answered, which the command waiting can tell from expired or canceled
    with open(get_overleaf_session_request_path(), "w") as f:
        f.write(OVERLEAF_SESSION_GIVEN)


def get_host_dir() -> str:
    """Where the host's launcher and Windows manifest are kept."""
    return os.path.join(
        calkit.get_user_home(),
        ".calkit",
        f"browser-link{calkit.get_env_suffix()}",
    )


def get_launcher_path() -> str:
    name = "calkit-native-host" + (".bat" if os.name == "nt" else "")
    return os.path.join(get_host_dir(), name)


def get_launcher_text() -> str:
    """A script that starts the host with this Python, since a manifest
    names one program to run, and the browser may not have the PATH a
    terminal does.
    """
    if os.name == "nt":
        return f'@echo off\r\n"{sys.executable}" -m calkit.browser_link %*\r\n'
    return f'#!/bin/sh\nexec "{sys.executable}" -m calkit.browser_link "$@"\n'


def get_manifest(browser: str, extension_ids: list[str] = []) -> dict:
    """The host's manifest for a browser, naming the extensions that may
    start it, and any others given, e.g., an unpacked one in development.
    """
    manifest: dict[str, Any] = {
        "name": HOST_NAME,
        "description": "Calkit",
        "path": get_launcher_path(),
        "type": "stdio",
    }
    if browser == "firefox":
        manifest["allowed_extensions"] = FIREFOX_EXTENSION_IDS + [
            i for i in extension_ids if "@" in i
        ]
    else:
        manifest["allowed_origins"] = [
            f"chrome-extension://{i}/"
            for i in CHROME_EXTENSION_IDS
            + [i for i in extension_ids if "@" not in i]
        ]
    return manifest


def get_manifest_paths() -> dict[str, str]:
    """Where each browser that's been run here looks for the host's
    manifest, by browser, leaving out Windows, which uses the registry.
    """
    home = calkit.get_user_home()
    paths = {}
    for browser, base in MANIFEST_DIRS.get(platform.system(), {}).items():
        base_path = os.path.join(home, base)
        if not os.path.isdir(base_path):
            continue
        subdir = "NativeMessagingHosts"
        if browser == "firefox" and platform.system() == "Linux":
            subdir = "native-messaging-hosts"
        paths[browser] = os.path.join(base_path, subdir, f"{HOST_NAME}.json")
    return paths


def install_host(extension_ids: list[str] = []) -> list[str]:
    """Let the extension start the host, returning the browsers it can do
    so from.
    """
    os.makedirs(get_host_dir(), exist_ok=True)
    launcher_path = get_launcher_path()
    with open(launcher_path, "w", newline="") as f:
        f.write(get_launcher_text())
    if sys.platform != "win32":
        os.chmod(launcher_path, 0o755)
        browsers = []
        for browser, path in get_manifest_paths().items():
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                json.dump(get_manifest(browser, extension_ids), f, indent=2)
            browsers.append(browser)
        return browsers
    import winreg

    for browser, key in WINDOWS_REGISTRY_KEYS.items():
        path = os.path.join(get_host_dir(), f"{HOST_NAME}.{browser}.json")
        with open(path, "w") as f:
            json.dump(get_manifest(browser, extension_ids), f, indent=2)
        with winreg.CreateKey(
            winreg.HKEY_CURRENT_USER, f"{key}\\{HOST_NAME}"
        ) as k:
            winreg.SetValueEx(k, "", 0, winreg.REG_SZ, path)
    return list(WINDOWS_REGISTRY_KEYS)


# Where to get the extension, by browser; the others, e.g., Edge and Brave,
# use Chrome's store
EXTENSION_URLS = {
    "chrome": "https://chromewebstore.google.com/detail/calkit/"
    + CHROME_EXTENSION_IDS[0],
    "firefox": "https://addons.mozilla.org/firefox/addon/calkit/",
}
# Where Firefox keeps its profiles in the home folder, by platform; on
# Windows it's under APPDATA instead
FIREFOX_PROFILE_DIRS = {
    "Darwin": "Library/Application Support/Firefox/Profiles",
    "Linux": ".mozilla/firefox",
}
# Where each browser keeps its profiles on Windows, under LOCALAPPDATA
WINDOWS_PROFILE_DIRS = {
    "chrome": r"Google\Chrome\User Data",
    "edge": r"Microsoft\Edge\User Data",
    "brave": r"BraveSoftware\Brave-Browser\User Data",
}
# What each system calls the browsers known here as its default
DEFAULT_BROWSER_NAMES = {
    "chrome": ("com.google.chrome", "google-chrome", "chromehtml"),
    "chromium": ("org.chromium.chromium", "chromium"),
    "edge": ("com.microsoft.edgemac", "microsoft-edge", "msedgehtm"),
    "brave": ("com.brave.browser", "brave"),
    "firefox": ("org.mozilla.firefox", "firefox"),
    "safari": ("com.apple.safari",),
}


def get_extension_url(browser: str | None) -> str:
    """Where to get the extension for a browser, as named in
    ``MANIFEST_DIRS``, Chrome's store unless it has its own.
    """
    return EXTENSION_URLS.get(browser or "", EXTENSION_URLS["chrome"])


def find_extension_browsers() -> list[str] | None:
    """The browsers here with the extension installed in some profile, or
    None if that can't be told, e.g., where profiles can't be read.

    Only an extension from the store is found, so one loaded unpacked in
    development counts through the host's manifest naming it.
    """
    home = calkit.get_user_home()
    system = platform.system()
    if system == "Windows":
        local = os.environ.get("LOCALAPPDATA")
        bases = (
            {
                b: os.path.join(local, d)
                for b, d in WINDOWS_PROFILE_DIRS.items()
            }
            if local
            else {}
        )
    else:
        bases = {
            browser: os.path.join(home, base)
            for browser, base in MANIFEST_DIRS.get(system, {}).items()
            if browser != "firefox"
        }
    found = []
    readable = False
    for browser, base in bases.items():
        try:
            profiles = os.listdir(base)
        except OSError:
            continue
        readable = True
        if any(
            os.path.isdir(os.path.join(base, profile, "Extensions", id))
            for profile in profiles
            for id in CHROME_EXTENSION_IDS
        ):
            found.append(browser)
    # Firefox keeps an add-on from its store as a file named for its ID
    if system == "Windows":
        appdata = os.environ.get("APPDATA")
        firefox_base = (
            os.path.join(appdata, "Mozilla", "Firefox", "Profiles")
            if appdata
            else None
        )
    else:
        subdir = FIREFOX_PROFILE_DIRS.get(system)
        firefox_base = os.path.join(home, subdir) if subdir else None
    try:
        firefox_profiles = os.listdir(firefox_base) if firefox_base else None
    except OSError:
        firefox_profiles = None
    if firefox_base and firefox_profiles is not None:
        readable = True
        if any(
            os.path.isfile(
                os.path.join(firefox_base, profile, "extensions", f"{id}.xpi")
            )
            for profile in firefox_profiles
            for id in FIREFOX_EXTENSION_IDS
        ):
            found.append("firefox")
    # One registered by hand, e.g., unpacked, isn't among a profile's
    if system != "Windows":
        for browser, path in get_manifest_paths().items():
            try:
                with open(path) as f:
                    origins = json.load(f).get("allowed_origins") or []
            except (OSError, ValueError):
                continue
            if len(origins) > len(CHROME_EXTENSION_IDS):
                readable = True
                if browser not in found:
                    found.append(browser)
    return found if readable else None


def get_default_browser() -> str | None:
    """The browser links open in here, as named in ``MANIFEST_DIRS``, or
    ``safari``, or None if it's another or can't be told.
    """
    system = platform.system()
    try:
        if system == "Darwin":
            name = subprocess.run(
                [
                    "defaults",
                    "read",
                    "com.apple.LaunchServices/com.apple.launchservices.secure",
                    "LSHandlers",
                ],
                capture_output=True,
                text=True,
                timeout=10,
            ).stdout.lower()
            # The entry for https names what opens it, before or after
            match = re.search(
                r'lshandlerroleall = "?([\w.-]+)"?;\s*'
                r"lshandlerurlscheme = https;"
                r"|lshandlerurlscheme = https;\s*"
                r'lshandlerroleall = "?([\w.-]+)"?;',
                name,
            )
            name = (match.group(1) or match.group(2)) if match else ""
        elif system == "Linux":
            name = subprocess.run(
                ["xdg-settings", "get", "default-web-browser"],
                capture_output=True,
                text=True,
                timeout=10,
            ).stdout.lower()
        elif sys.platform == "win32":
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\Shell\Associations"
                r"\UrlAssociations\https\UserChoice",
            ) as k:
                name = str(winreg.QueryValueEx(k, "ProgId")[0]).lower()
        else:
            return None
    except (OSError, subprocess.SubprocessError):
        return None
    for browser, names in DEFAULT_BROWSER_NAMES.items():
        if any(n in name for n in names):
            return browser
    return None


def host_installed() -> bool:
    """Whether the extension can start the host from some browser here."""
    if not os.path.isfile(get_launcher_path()):
        return False
    if sys.platform == "win32":
        return True
    return any(os.path.isfile(p) for p in get_manifest_paths().values())


def get_host_status() -> dict:
    """Whether the extension can start the host here: the launcher and the
    Python it runs, the browsers it's registered with, by browser, with the
    extensions each allows, or None, and whether it answers when started
    as a browser starts it, with its ``version`` or an ``error``.
    """

    def get_allowed_ids(manifest_path: str | None) -> list[str] | None:
        if not manifest_path:
            return None
        try:
            with open(manifest_path) as f:
                manifest = json.load(f)
        except (OSError, ValueError):
            return None
        if "allowed_extensions" in manifest:
            return list(manifest["allowed_extensions"])
        return [
            o.removeprefix("chrome-extension://").rstrip("/")
            for o in manifest.get("allowed_origins", [])
        ]

    launcher_path = get_launcher_path()
    status: dict[str, Any] = {
        "launcher_path": launcher_path,
        "python_path": None,
        "browsers": {},
        "version": None,
        "error": None,
    }
    if sys.platform == "win32":
        import winreg

        for browser, key in WINDOWS_REGISTRY_KEYS.items():
            try:
                with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER, f"{key}\\{HOST_NAME}"
                ) as k:
                    manifest_path = winreg.QueryValue(k, None)
            except OSError:
                manifest_path = None
            status["browsers"][browser] = get_allowed_ids(manifest_path)
    else:
        for browser, path in get_manifest_paths().items():
            status["browsers"][browser] = get_allowed_ids(path)
    if not os.path.isfile(launcher_path):
        status["error"] = "Not installed"
        return status
    with open(launcher_path) as f:
        match = re.search(r'"([^"]+)" -m calkit', f.read())
    if match:
        status["python_path"] = match.group(1)
    # Started as Chrome starts it, naming the extension connecting
    ping = json.dumps({"type": "ping", "id": 1}).encode()
    try:
        res = subprocess.run(
            [launcher_path, f"chrome-extension://{CHROME_EXTENSION_IDS[0]}/"],
            input=struct.pack("=I", len(ping)) + ping,
            capture_output=True,
            timeout=60,
        )
        reply = read_message(io.BytesIO(res.stdout))
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        status["error"] = str(e)
        return status
    if reply is None or not reply.get("ok"):
        detail = res.stderr.decode(errors="replace").strip().splitlines()
        status["error"] = (
            detail[-1] if detail else "It started, but didn't answer"
        )
        return status
    status["version"] = reply["result"]["version"]
    return status


def uninstall_host() -> None:
    """Remove what lets the extension start the host."""
    import shutil

    if sys.platform == "win32":
        import winreg

        for key in WINDOWS_REGISTRY_KEYS.values():
            try:
                winreg.DeleteKey(
                    winreg.HKEY_CURRENT_USER, f"{key}\\{HOST_NAME}"
                )
            except FileNotFoundError:
                pass
    for path in get_manifest_paths().values():
        if os.path.isfile(path):
            os.remove(path)
    shutil.rmtree(get_host_dir(), ignore_errors=True)


def main() -> None:
    """Run a job or hold a shell the host started, or else answer the
    browser, which names the extension connecting.
    """
    if sys.argv[1:2] == ["job"]:
        # Not set while answering the browser, since an editor opened then
        # would pass it on to its terminals
        os.environ[calkit.usage.CLIENT_ENV_VAR] = "browser"
        run_job(sys.argv[2])
        return
    if sys.argv[1:2] == ["shell"]:
        hold_shell(sys.argv[2])
        return
    # The browser's messages get stdout to themselves, since anything else
    # printed there, e.g., by a helper or a process started here, would
    # break them
    protocol_fd = os.dup(sys.stdout.fileno())
    sys.stdout.flush()
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    sys.stdout = sys.stderr
    # Windows would otherwise turn a newline in a message into two bytes
    if sys.platform == "win32":
        import msvcrt

        msvcrt.setmode(sys.stdin.fileno(), os.O_BINARY)
        msvcrt.setmode(protocol_fd, os.O_BINARY)
    with os.fdopen(protocol_fd, "wb") as protocol_out:
        serve(sys.stdin.buffer, protocol_out)


if __name__ == "__main__":
    main()
