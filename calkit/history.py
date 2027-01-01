"""Versions of a project's files over its Git history, and going back to
one by restoring what it was made from.
"""

from __future__ import annotations

import os
import subprocess
from typing import Any

# A notebook stage reads a cleaned copy of its notebook, kept here
CLEANED_NOTEBOOKS_DIR = ".calkit/notebooks/cleaned/"
# How many commits are looked through for a file's versions
MAX_COMMITS_WALKED = 400
# A version bigger than this isn't read, e.g., to show it
MAX_VERSION_BYTES = 50_000_000
# A file DVC keeps bigger than this isn't hashed to see if it's unsaved
MAX_HASHED_BYTES = 500_000_000
# Parsed dvc.lock and .dvc files, by blob hash, since most commits share
# theirs with others
_parsed_blobs: dict[str, dict] = {}


def get_git_output(
    args: list[str], wdir: str | None = None, stdin: bytes | None = None
) -> bytes:
    proc = subprocess.run(
        ["git", *args],
        cwd=wdir,
        input=stdin,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if proc.returncode != 0:
        raise ValueError(
            proc.stderr.decode(errors="replace").strip()
            or f"git {args[0]} failed"
        )
    return proc.stdout


def get_file_records(
    pairs: list[tuple[str, str]], wdir: str | None = None
) -> dict[tuple[str, str], dict | None]:
    """How each ``(rev, path)`` is kept at that commit, in two Git calls:
    its ``storage``, which is ``git``, ``dvc-pointer`` for one with a
    ``.dvc`` file, or ``dvc-lock`` for one only ``dvc.lock`` records, e.g.,
    a stage's output, and a ``content_id`` that changes when it does, or
    None where the commit has nothing for it.
    """
    import yaml

    def get_md5(parsed: dict, storage: str, path: str) -> str | None:
        if storage == "dvc-pointer":
            outs = parsed.get("outs") or [{}]
            return str(outs[0].get("md5") or "") or None
        for stage in (parsed.get("stages") or {}).values():
            for entry in (stage.get("outs") or []) + (stage.get("deps") or []):
                if entry.get("path") == path:
                    return str(entry.get("md5") or "") or None
        return None

    if not pairs:
        return {}
    prefix = get_git_output(["rev-parse", "--show-prefix"], wdir).decode()
    prefix = prefix.strip()
    specs = []
    for rev, path in pairs:
        specs += [
            f"{rev}:{prefix}{path}",
            f"{rev}:{prefix}{path}.dvc",
            f"{rev}:{prefix}dvc.lock",
        ]
    specs = list(dict.fromkeys(specs))
    lines = (
        get_git_output(
            ["cat-file", "--batch-check"],
            wdir,
            "\n".join(specs).encode() + b"\n",
        )
        .decode()
        .splitlines()
    )
    objects: dict[str, tuple[str, str]] = {}
    for spec, line in zip(specs, lines):
        parts = line.split()
        if len(parts) == 3 and parts[1] in ("blob", "tree"):
            objects[spec] = (parts[1], parts[0])
    # What's read to find an MD5: a pointer, or else dvc.lock
    to_read: dict[tuple[str, str], tuple[str, str]] = {}
    records: dict[tuple[str, str], dict | None] = {}
    for rev, path in pairs:
        own = objects.get(f"{rev}:{prefix}{path}")
        pointer = objects.get(f"{rev}:{prefix}{path}.dvc")
        lock = objects.get(f"{rev}:{prefix}dvc.lock")
        if own:
            records[(rev, path)] = {
                "storage": "git",
                "content_id": f"git:{own[1]}",
            }
        elif pointer and pointer[0] == "blob":
            to_read[(rev, path)] = ("dvc-pointer", pointer[1])
        elif lock and lock[0] == "blob":
            to_read[(rev, path)] = ("dvc-lock", lock[1])
        else:
            records[(rev, path)] = None
    shas = list(
        dict.fromkeys(
            sha for _, sha in to_read.values() if sha not in _parsed_blobs
        )
    )
    if shas:
        out = get_git_output(
            ["cat-file", "--batch"], wdir, "\n".join(shas).encode() + b"\n"
        )
        loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
        offset = 0
        for sha in shas:
            end = out.index(b"\n", offset)
            size = int(out[offset:end].split()[2])
            content = out[end + 1 : end + 1 + size]
            offset = end + 1 + size + 1
            try:
                parsed = yaml.load(content, Loader=loader)
            except yaml.YAMLError:
                parsed = None
            _parsed_blobs[sha] = parsed if isinstance(parsed, dict) else {}
    for (rev, path), (storage, sha) in to_read.items():
        md5 = get_md5(_parsed_blobs[sha], storage, path)
        records[(rev, path)] = (
            {"storage": storage, "content_id": f"md5:{md5}"} if md5 else None
        )
    return records


def get_versions(
    path: str, wdir: str | None = None, max_count: int = 50
) -> list[dict]:
    """The commits at which ``path`` changed, newest first, whether it's in
    Git, has a ``.dvc`` file, or is a stage's output ``dvc.lock`` records.
    """
    log = get_git_output(
        [
            "log",
            f"--max-count={MAX_COMMITS_WALKED}",
            "--format=%H%x1f%aI%x1f%an%x1f%s",
            "--",
            path,
            f"{path}.dvc",
            "dvc.lock",
        ],
        wdir,
    ).decode(errors="replace")
    commits = [
        dict(zip(("git_rev", "date", "author", "message"), line.split("\x1f")))
        for line in log.splitlines()
        if line.count("\x1f") == 3
    ]
    records = get_file_records([(c["git_rev"], path) for c in commits], wdir)
    versions = []
    for i, commit in enumerate(commits):
        record = records[(commit["git_rev"], path)]
        older = (
            records[(commits[i + 1]["git_rev"], path)]
            if i + 1 < len(commits)
            else None
        )
        if record and record["content_id"] != (older or {}).get("content_id"):
            versions.append(commit | record)
            if len(versions) >= max_count:
                break
    return versions


def get_cache_path(md5: str, wdir: str | None = None) -> str:
    """Where DVC's cache on this machine keeps a file with an MD5."""
    cache_dir = os.path.join(wdir or ".", ".dvc", "cache")
    legacy_path = os.path.join(cache_dir, md5[:2], md5[2:])
    if os.path.isfile(legacy_path):
        return legacy_path
    return os.path.join(cache_dir, "files", "md5", md5[:2], md5[2:])


def read_version(path: str, rev: str, wdir: str | None = None) -> bytes:
    """A file's content at a commit, from Git or this machine's DVC cache,
    raising ``FileNotFoundError`` if it's in neither.
    """
    record = get_file_records([(rev, path)], wdir)[(rev, path)]
    if record is None:
        raise FileNotFoundError(f"{path} isn't recorded at {rev[:7]}")
    kind, _, value = record["content_id"].partition(":")
    if kind == "git":
        size = int(get_git_output(["cat-file", "-s", value], wdir))
        if size > MAX_VERSION_BYTES:
            raise ValueError(f"{path} is too big to read")
        return get_git_output(["cat-file", "blob", value], wdir)
    if value.endswith(".dir"):
        raise ValueError(f"{path} is a folder")
    cache_path = get_cache_path(value, wdir)
    if not os.path.isfile(cache_path):
        raise FileNotFoundError(
            f"That version of {path} isn't on this machine"
        )
    if os.path.getsize(cache_path) > MAX_VERSION_BYTES:
        raise ValueError(f"{path} is too big to read")
    with open(cache_path, "rb") as f:
        return f.read()


def get_sources(path: str, rev: str, wdir: str | None = None) -> dict:
    """What ``path`` was made from at a commit, as its ``dvc.lock`` records
    it: the ``stage`` that made it, what that ran (``cmd``), and the
    ``paths`` of the files no stage makes that it was made from, through
    every stage before it.

    Environments are left out, i.e., lock files and what Calkit keeps under
    ``.calkit``, since stages share them. A file no stage made is its own
    source.
    """
    import yaml

    def get_stage_name(made: str) -> str | None:
        # One in a folder a stage makes is made by it too
        for name, stage in stages.items():
            for out in stage.get("outs") or []:
                out_path = str(out.get("path", "")).rstrip("/")
                if made == out_path or made.startswith(out_path + "/"):
                    return str(name)
        return None

    prefix = get_git_output(["rev-parse", "--show-prefix"], wdir).decode()
    try:
        content = get_git_output(
            ["cat-file", "blob", f"{rev}:{prefix.strip()}dvc.lock"], wdir
        )
    except ValueError:
        content = b""
    lock = yaml.load(
        content, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    )
    stages = (lock if isinstance(lock, dict) else {}).get("stages") or {}
    first = get_stage_name(path)
    if first is None:
        return {"stage": None, "cmd": None, "paths": [path]}
    paths: list[str] = []
    seen = {first}
    todo = [first]
    while todo:
        for dep in stages[todo.pop()].get("deps") or []:
            dep_path = str(dep.get("path", "")).rstrip("/")
            maker = get_stage_name(dep_path)
            if maker is not None:
                if maker not in seen:
                    seen.add(maker)
                    todo.append(maker)
            elif dep_path.startswith(CLEANED_NOTEBOOKS_DIR):
                paths.append(dep_path[len(CLEANED_NOTEBOOKS_DIR) :])
            elif not (
                dep_path.startswith(".calkit/") or dep_path.endswith(".lock")
            ):
                paths.append(dep_path)
    cmd = stages[first].get("cmd")
    return {
        "stage": first,
        "cmd": " ".join(cmd) if isinstance(cmd, list) else cmd,
        "paths": sorted(set(paths)),
    }


def get_restore_plan(path: str, rev: str, wdir: str | None = None) -> dict:
    """What restoring ``path`` to how it was at a commit would do: the
    ``paths`` it was made from that have changed since and can be put back,
    those that are ``unsaved``, which it would overwrite, those that are
    ``not_restorable``, since neither Git nor DVC keeps them, whether its
    stage's command has changed (``command_changed``), which stays as it
    is, and the ``reason`` there's nothing to restore, if so.
    """
    import hashlib

    then = get_sources(path, rev, wdir)
    now = get_sources(path, "HEAD", wdir)
    if then["stage"] is None and now["stage"] is not None:
        # Putting the file itself back would only have its stage remake it
        then["paths"] = []
    pairs = [(r, p) for p in then["paths"] for r in (rev, "HEAD")]
    records: dict[Any, Any] = get_file_records(pairs, wdir)
    paths = []
    not_restorable = []
    for source in then["paths"]:
        old = records[(rev, source)]
        new = records[("HEAD", source)]
        if old is None or old["content_id"] == (new or {}).get("content_id"):
            continue
        if old["storage"] == "dvc-lock":
            not_restorable.append(source)
        else:
            paths.append(source)
    # What a restore would overwrite that isn't saved: anything Git sees
    # changed, and a file DVC keeps that no longer matches its pointer
    unsaved = []
    status = (
        get_git_output(
            [
                "status",
                "--porcelain",
                "--no-renames",
                "--",
                *paths,
                *[f"{p}.dvc" for p in paths],
            ],
            wdir,
        ).decode(errors="replace")
        if paths
        else ""
    )
    # As Git names them, from the top of the repo
    changed = {line[3:].strip().strip('"') for line in status.splitlines()}
    top = get_git_output(["rev-parse", "--show-prefix"], wdir).decode().strip()
    for source in paths:
        in_repo = top + source
        if any(
            c in (in_repo, f"{in_repo}.dvc") or c.startswith(in_repo + "/")
            for c in changed
        ):
            unsaved.append(source)
            continue
        new = records[("HEAD", source)]
        full_path = os.path.join(wdir or ".", source)
        if (
            new
            and new["storage"] == "dvc-pointer"
            and os.path.isfile(full_path)
            and os.path.getsize(full_path) <= MAX_HASHED_BYTES
        ):
            md5 = hashlib.md5()
            with open(full_path, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    md5.update(chunk)
            if f"md5:{md5.hexdigest()}" != new["content_id"]:
                unsaved.append(source)
    reason = None
    if then["stage"] is None and now["stage"] is not None:
        reason = f"No stage made it then; {now['stage']} does now"
    elif not paths and not_restorable:
        reason = f"Neither Git nor DVC keeps {', '.join(not_restorable)}"
    elif not paths:
        reason = "Nothing it was made from has changed since"
    return {
        "stage": then["stage"],
        "reason": reason,
        "paths": paths,
        "unsaved": unsaved,
        "not_restorable": not_restorable,
        "command_changed": bool(then["stage"]) and then["cmd"] != now["cmd"],
        "storage": {p: records[(rev, p)]["storage"] for p in paths},
    }


def restore(path: str, rev: str, wdir: str | None = None) -> list[str]:
    """Put what ``path`` was made from back as it was at a commit, in the
    working directory, returning the paths changed, so that running the
    pipeline makes ``path`` as it was then.

    Nothing is committed. Raises ``ValueError`` if that would overwrite
    unsaved changes, if nothing it was made from has changed since, or if a
    file DVC keeps can't be had from this machine's cache or the project's
    storage, in which case everything is left as it was.
    """
    import calkit

    def run_dvc(cmd: str) -> bool:
        # In a process of its own, since DVC changes the directory of the
        # one it runs in, which may be answering others, e.g., the browser
        # extension's host
        res = subprocess.run(
            calkit.get_calkit_cmd() + ["dvc", cmd, *pointers],
            cwd=wdir,
            capture_output=True,
        )
        return res.returncode == 0

    plan = get_restore_plan(path, rev, wdir)
    if plan["unsaved"]:
        raise ValueError(
            f"Unsaved changes to {', '.join(plan['unsaved'])}; "
            "save or discard them first"
        )
    if plan["reason"]:
        raise ValueError(plan["reason"])
    pointers = [
        f"{p}.dvc" for p in plan["paths"] if plan["storage"][p] != "git"
    ]
    in_git = [p for p in plan["paths"] if plan["storage"][p] == "git"]
    tracked = [*in_git, *pointers]
    get_git_output(
        ["restore", f"--source={rev}", "--staged", "--worktree", "--"]
        + tracked,
        wdir,
    )
    # From this machine's cache, or else the project's storage
    if pointers and not (
        run_dvc("checkout") or (run_dvc("pull") and run_dvc("checkout"))
    ):
        get_git_output(
            ["restore", "--source=HEAD", "--staged", "--worktree", "--"]
            + tracked,
            wdir,
        )
        run_dvc("checkout")
        raise ValueError(
            "That version of "
            + ", ".join(p.removesuffix(".dvc") for p in pointers)
            + " isn't on this machine or in the project's storage"
        )
    return list(plan["paths"])
