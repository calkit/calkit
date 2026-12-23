"""Keeping files the same as copies of them that are edited elsewhere, as
declared in the ``syncs`` section of ``calkit.yaml``.
"""

from __future__ import annotations

import os
import posixpath
import re
import time
from typing import Any

import calkit
import calkit.git
import calkit.merge
import calkit.overleaf
from calkit.models.core import GoogleDocsSync

# How many times to start over when a document is edited while syncing it
MAX_ATTEMPTS = 3
# How long a check in passing waits for Overleaf, which sends a whole project
# when syncing with a browser session
OVERLEAF_QUICK_TIMEOUT_SECONDS = 8
APPS = {
    "google-docs": "Google Docs",
    "overleaf": "Overleaf",
}


class SyncError(RuntimeError):
    """A reason a file can't be synced, for whoever is syncing it."""


def get_syncs(ck_info: dict) -> list[GoogleDocsSync]:
    from pydantic import ValidationError

    syncs = []
    for n, entry in enumerate(ck_info.get("syncs") or []):
        try:
            syncs.append(GoogleDocsSync.model_validate(entry))
        except ValidationError as e:
            name = entry.get("path") if isinstance(entry, dict) else None
            problem = e.errors()[0]
            where = ".".join(str(loc) for loc in problem["loc"])
            raise SyncError(
                f"The sync of {name or f'item {n + 1}'} in calkit.yaml is "
                f"invalid: {where}: {problem['msg']}"
            )
    return syncs


def has_conflict_markers(path: str) -> bool:
    return re.search(r"^(<{7}|>{7})( |$)", _read(path), flags=re.M) is not None


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def _write(path: str, text: str) -> None:
    newline = "\n"
    if os.path.isfile(path):
        with open(path, "rb") as existing:
            if b"\r\n" in existing.read():
                newline = "\r\n"
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8", newline=newline) as f:
        f.write(text)


def get_google_doc(file_id: str, comments: bool = True) -> tuple[str, str]:
    """A Google Docs document as Markdown, and when it was last edited."""
    from calkit.google import add_docx_comments, get_file_response

    def export(fmt: str) -> bytes:
        content: bytes = get_file_response(
            "get",
            file_id,
            "/export",
            params={"format": fmt},
            as_json=False,
        ).content
        return content

    # Read first, so an edit made while exporting is seen as one next time
    info = get_file_response("get", file_id, link=True)
    markdown = export("md").decode("utf-8").replace("\r\n", "\n")
    if comments:
        markdown = add_docx_comments(markdown, export("docx"))
    return markdown, str(info["modified_time"])


def get_stale_stages(path: str, ck_info: dict) -> list[str]:
    """Out-of-date stages that what a Markdown file shows comes from."""
    import calkit.markdown
    import calkit.pipeline
    from calkit.pipeline import get_stage_for_output

    shown = calkit.markdown.get_shown_values(path, path, ck_info)
    makers = {get_stage_for_output(source, ck_info) for source, _ in shown}
    makers.discard(None)
    if not makers:
        return []
    # Environments are left alone, since checking them can build them
    status = calkit.pipeline.get_status(
        check_environments=False, clean_notebooks=True, compile_to_dvc=True
    )
    if status.errors:
        raise SyncError("Pipeline checks failed: " + "; ".join(status.errors))
    # Once it's compiled
    feeding: set[str] = set()
    for name in makers:
        assert name is not None
        feeding |= {name} | calkit.pipeline.get_upstream_stages(name)
    return [name for name in status.stale_stage_names if name in feeding]


def get_record_path(file_id: str) -> str:
    """Where what a document and its file last had in common is recorded,
    committed with the project, so everyone syncs from the same place.
    """
    return f".calkit/google/{file_id}-sync.json"


def _get_copy_path(file_id: str) -> str:
    return os.path.join(".calkit", "local", "google", f"{file_id}.json")


def get_synced(path: str, file_id: str) -> tuple[str, str] | None:
    """What a document's export was when it last matched its file, and when it
    was last edited then, or None if that can't be told.

    There's a copy where it was synced, ignored by Git. Elsewhere, it comes
    from the version of the file that Git has.
    """
    import json

    from calkit.google_docs import to_exported

    record_path = get_record_path(file_id)
    try:
        content = _read(record_path)
    except OSError:
        return None
    if has_conflict_markers(record_path):
        raise SyncError(
            f"{record_path} has Git merge conflicts; keep either version"
        )
    try:
        copy = json.loads(_read(_get_copy_path(file_id)))
        # Someone may have synced it elsewhere since
        if copy["record"] == content:
            return copy["text"], copy["modified_time"]
    except (OSError, ValueError, KeyError):
        pass
    record = json.loads(content)
    text = None
    try:
        git = calkit.git.get_repo().git
        # Without the last newline, it's as if someone had removed it
        options: dict[str, Any] = {"strip_newline_in_stdout": False}
        try:
            text = git.cat_file("blob", record["blob"], **options)
        except Exception:
            # Changed on its way into Git, e.g., by a formatter, so whatever
            # was committed along with the record
            commit = git.log("-1", "--format=%H", "--", record_path)
            text = git.show(f"{commit}:./{path}", **options)
    except Exception:
        return None
    text = to_exported(text.replace("\r\n", "\n"), record["unsent_comments"])
    return text, record["modified_time"]


def save_synced(
    path: str,
    file_id: str,
    remote: str,
    modified_time: str,
    has_conflicts: bool = False,
) -> None:
    """Record what a document's export was when it last matched its file.

    With conflicts to resolve in the file, there's no version of it that
    matches, so that's only kept here.
    """
    import json

    from calkit.core import ensure_local_dir
    from calkit.google_docs import (
        get_unsent_comments,
        is_same_text,
        shorten_images,
    )

    record_path = get_record_path(file_id)
    if not has_conflicts:
        text = _read(path)
        unsent = get_unsent_comments(text, remote)
        old: dict[str, Any] = {}
        synced = get_synced(path, file_id)
        if synced is not None:
            old = json.loads(_read(record_path))
        # Not only for how the file is written
        if not (
            synced is not None
            and old["modified_time"] == modified_time
            and old["unsent_comments"] == unsent
            and is_same_text(synced[0], text)
        ):
            record = {
                "modified_time": modified_time,
                "blob": calkit.git.get_repo().git.hash_object("-w", path),
                "unsent_comments": unsent,
            }
            _write(record_path, json.dumps(record, indent=2) + "\n")
    ensure_local_dir()
    _write(
        _get_copy_path(file_id),
        json.dumps(
            {
                "record": _read(record_path),
                "modified_time": modified_time,
                "text": shorten_images(remote),
            }
        ),
    )


def get_sync_paths(sync: GoogleDocsSync) -> list[str]:
    """What syncing a file can change in the project."""
    from calkit.google import get_file_id

    return [sync.path, get_record_path(get_file_id(sync.url))]


def sync_google_doc(
    sync: GoogleDocsSync, ck_info: dict, allow_stale: bool = False
) -> dict[str, Any]:
    """Merge a file with its Google Docs document, and put the file's edits
    in the document.

    Returns whether each was changed, as ``pulled`` and ``pushed``, how many
    conflicts there are to resolve in the file, in which case nothing was
    sent, how many comments are only in the file, and any ``warnings``.
    Nothing is changed on either side if it raises, unless the document was
    edited and what it became couldn't be read.
    """
    import requests

    from calkit.google import (
        EDIT_WAIT_SECONDS,
        get_file_id,
        get_file_response,
    )
    from calkit.google_docs import (
        UnsupportedEdit,
        get_requests,
        is_same_text,
        merge,
    )
    from calkit.pipeline import get_stage_for_output

    path = sync.path
    stage = get_stage_for_output(path, ck_info)
    if stage is not None:
        raise SyncError(
            f"{path} is an output of stage '{stage}', which would overwrite "
            "edits to it; remove it from the stage's outputs"
        )
    if not os.path.isfile(path):
        raise SyncError(f"{path} doesn't exist")
    file_id = get_file_id(sync.url)
    local = _read(path)
    if has_conflict_markers(path):
        raise SyncError(
            f"{path} still has '<<<<<<<' and '>>>>>>>' marks; keep what "
            "should stay, delete the marks, and sync again"
        )
    synced = get_synced(path, file_id)
    base = synced[0] if synced is not None else None
    for attempt in range(MAX_ATTEMPTS):
        remote, modified_time = get_google_doc(file_id, sync.comments)
        if base is None:
            if not is_same_text(local, remote):
                raise SyncError(
                    f"{path} and its document differ, and what they last had "
                    "in common can't be told, e.g., since Git's history "
                    "isn't all here; make them match, then sync again"
                )
            base = remote
        merged = merge(base, local, remote, comments=sync.comments)
        result: dict[str, Any] = {
            "pulled": merged.text != local,
            "pushed": False,
            "n_conflicts": merged.n_conflicts,
            "n_unsent_comments": merged.n_unsent_comments,
            "warnings": merged.warnings,
        }
        if merged.n_conflicts:
            _write(path, merged.text)
            # What's in the file once they're resolved is then an edit of
            # what's in the document now
            save_synced(
                path, file_id, remote, modified_time, has_conflicts=True
            )
            return result
        if is_same_text(remote, merged.text):
            break
        if not allow_stale:
            stale = get_stale_stages(path, ck_info)
            if stale:
                raise SyncError(
                    f"{path} shows results from out-of-date stages: "
                    f"{', '.join(stale)}. Run 'calkit run' first, or use "
                    "--allow-stale to sync anyway"
                )
        # Asked for without offering to connect, since it was just exported
        try:
            document = get_file_response(
                "get", file_id, service="docs", connect=False
            )
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code == 404:
                raise SyncError(
                    "This hub can't edit Google Docs documents yet, so "
                    f"nothing was synced; update the hub to sync {path}"
                )
            raise
        if document["n_tabs"] > 1:
            raise SyncError(
                "Edits can't be sent to a document with several tabs yet"
            )
        try:
            edits = get_requests(document, remote, merged.text)
        except UnsupportedEdit as e:
            raise SyncError(
                "Some edits can't be made in Google Docs, so nothing was "
                "synced:\n"
                + "\n".join(f"  {path}, {p}" for p in e.problems)
                + "\nMake them there, and undo them here"
            )
        if not document["revision_id"]:
            raise SyncError(
                "The Google account Calkit uses can only view the document"
            )
        if not edits:
            break
        try:
            info = get_file_response(
                "post",
                file_id,
                "/edits",
                service="docs",
                connect=False,
                json={
                    "requests": edits,
                    "revision_id": document["revision_id"],
                },
            )
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code == 409:
                if attempt + 1 < MAX_ATTEMPTS:
                    continue
                raise SyncError(
                    "The document is being edited; try again in a minute"
                )
            raise
        result["pushed"] = True
        # Google can take a few seconds to export its latest version, and to
        # say it was edited
        before = modified_time
        deadline = time.monotonic() + EDIT_WAIT_SECONDS
        while True:
            now, modified_time = get_google_doc(file_id, sync.comments)
            matches = is_same_text(now, merged.text)
            if (
                matches and modified_time != before
            ) or time.monotonic() > deadline:
                break
            time.sleep(min(1, EDIT_WAIT_SECONDS))
        if not matches or modified_time == before:
            modified_time = str(info["modified_time"])
        if not matches:
            result["warnings"].append(
                f"The document doesn't match {path} after sending its edits, "
                "e.g., since someone is editing it; sync again to bring in "
                "what's different"
            )
            # What was sent is what they have in common. If what the document
            # has now were, an edit someone just made there would look like
            # one that was undone here.
            now = merged.text
        remote = now
        break
    if merged.text != local:
        _write(path, merged.text)
    save_synced(path, file_id, remote, modified_time)
    return result


def get_google_doc_status(
    sync: GoogleDocsSync, quick: bool = False
) -> dict[str, Any]:
    """Whether a file and its Google Docs document were edited since they
    last matched, the latter None if that couldn't be checked.

    ``quick`` makes one short attempt to ask Google, and not again for
    ``QUICK_CHECK_TTL_SECONDS``, for checks that must not hold things up,
    e.g., in ``calkit status``.
    """

    from sqlitedict import SqliteDict

    from calkit.core import LOCAL_DIR, ensure_local_dir
    from calkit.google import (
        QUICK_CHECK_TTL_SECONDS,
        get_file_id,
        get_file_response,
    )
    from calkit.google_docs import is_same_text

    file_id = get_file_id(sync.url)
    status: dict[str, Any] = {
        "kind": sync.kind,
        "path": sync.path,
        "url": sync.url,
        "edited_here": None,
        "edited_there": None,
        "has_conflicts": False,
        "error": None,
    }
    if not os.path.isfile(sync.path):
        status["error"] = "missing here"
        return status
    status["has_conflicts"] = has_conflict_markers(sync.path)
    try:
        synced = get_synced(sync.path, file_id)
    except SyncError as e:
        status["error"] = str(e)
        return status
    if synced is not None:
        status["edited_here"] = not is_same_text(_read(sync.path), synced[0])
    ensure_local_dir()
    with SqliteDict(
        os.path.join(LOCAL_DIR, "syncs.sqlite"), autocommit=True
    ) as checked:
        checked_at, modified_time, error = checked.get(file_id, (0, None, ""))
        if not quick or time.time() - checked_at > QUICK_CHECK_TTL_SECONDS:
            error = ""
            try:
                modified_time = get_file_response(
                    "get",
                    file_id,
                    connect=False,
                    allow_login=False,
                    max_retries=0 if quick else 2,
                    timeout=(2, 5) if quick else (10, 120),
                )["modified_time"]
            except Exception as e:
                error = f"couldn't check Google Docs: {e}"
            checked[file_id] = (time.time(), modified_time, error)
    if error:
        status["error"] = error
    else:
        # Later, not only different, since one synced since it was checked
        # is what's recorded
        status["edited_there"] = synced is None or modified_time > synced[1]
    return status


def _has_overleaf_copy(project_id: str) -> bool:
    return os.path.isdir(
        os.path.join(calkit.overleaf.get_project_dir(project_id), ".git")
    )


def get_overleaf_project_ids() -> set[str]:
    """The Overleaf projects that folders here have been synced with."""
    return {
        info["project_id"]
        for info in calkit.overleaf.get_sync_info(fix_legacy=False).values()
        if info.get("project_id") and _has_overleaf_copy(info["project_id"])
    }


def pull_from_overleaf_quickly(project_id: str) -> str:
    """Update the copy here of an Overleaf project, returning why it couldn't
    be, if so.

    This makes one short attempt, and not again for
    ``QUICK_CHECK_TTL_SECONDS``, for checks that must not hold things up,
    e.g., in ``calkit status``. It prints and asks for nothing, so it can run
    alongside other things.
    """
    import subprocess

    import git
    from filelock import Timeout
    from sqlitedict import SqliteDict

    from calkit.core import LOCAL_DIR, ensure_local_dir
    from calkit.google import QUICK_CHECK_TTL_SECONDS

    ensure_local_dir()
    with SqliteDict(
        os.path.join(LOCAL_DIR, "syncs.sqlite"), autocommit=True
    ) as checked:
        checked_at, error = checked.get(project_id, (0, ""))
        if time.time() - checked_at <= QUICK_CHECK_TTL_SECONDS:
            return str(error)
        error = ""
        try:
            config = calkit.config.read()
            token, session = config.overleaf_token, config.overleaf_session
            with calkit.overleaf.lock(project_id, wait=False):
                with git.Repo(
                    calkit.overleaf.get_project_dir(project_id)
                ) as repo:
                    # One kept with a session has no remote, and would be
                    # cloned again to use a token
                    has_remote = bool(repo.remotes)
                    if not (token and has_remote) and session:
                        calkit.overleaf.pull_mirror(
                            repo,
                            calkit.overleaf.WebClient(session),
                            project_id,
                            timeout=OVERLEAF_QUICK_TIMEOUT_SECONDS,
                        )
                if token and has_remote:
                    with calkit.overleaf.get_repo(project_id, token) as repo:
                        calkit.overleaf.pull(
                            repo, timeout=OVERLEAF_QUICK_TIMEOUT_SECONDS
                        )
                elif not session:
                    error = "not signed in; run 'calkit overleaf login'"
        except Timeout:
            # Being synced right now
            return ""
        except calkit.overleaf.AuthError:
            error = "sign-in was rejected; run 'calkit overleaf login'"
        except (subprocess.TimeoutExpired, TimeoutError):
            error = "it took too long"
        except Exception as e:
            error = (str(e).strip().splitlines() or [type(e).__name__])[-1]
        if error:
            error = f"couldn't check Overleaf: {error}"
        checked[project_id] = (time.time(), error)
    return str(error)


def _is_edited_since_overleaf_sync(
    project_id: str, last_sync_commit: str | None, file: dict[str, Any]
) -> bool:
    """Whether a file that's different on Overleaf was edited here, not only
    there.
    """
    import git

    if not last_sync_commit:
        return True
    with git.Repo(calkit.overleaf.get_project_dir(project_id)) as repo:
        try:
            blob = repo.commit(last_sync_commit).tree / file["path"]
            synced = blob.data_stream.read()
        except (KeyError, ValueError, git.BadName):
            return True
    with open(file["project_path"], "rb") as f:
        # Git may write other line endings here than it keeps
        return bool(
            f.read().replace(b"\r\n", b"\n") != synced.replace(b"\r\n", b"\n")
        )


def get_overleaf_statuses(
    quick_errors: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Whether each folder synced with Overleaf was edited on either side
    since the last sync.

    Overleaf isn't asked if that was done with
    ``pull_from_overleaf_quickly``, whose errors are given by project ID.
    """
    from calkit.browser_link import get_overleaf_sync_statuses

    statuses = []
    folders = calkit.overleaf.get_sync_info(fix_legacy=False)
    for folder, info in folders.items():
        project_id = info.get("project_id")
        status: dict[str, Any] = {
            "kind": "overleaf",
            "path": folder,
            "url": info.get("url"),
            "edited_here": None,
            "edited_there": None,
            "has_conflicts": False,
            "error": None,
        }
        statuses.append(status)
        # Comparing them would clone it, which can take a while
        if quick_errors is not None and not (
            project_id and _has_overleaf_copy(project_id)
        ):
            status["error"] = "not synced on this machine yet"
            continue
        error = (quick_errors or {}).get(project_id or "")
        try:
            [s] = get_overleaf_sync_statuses(
                ".", path=folder, pull=quick_errors is None
            )
        except Exception as e:
            status["error"] = error or f"couldn't check Overleaf: {e}"
            continue
        status["error"] = error or None
        status["edited_here"] = bool(s["files_to_delete"]) or any(
            _is_edited_since_overleaf_sync(
                project_id, s["last_sync_commit"], f
            )
            for f in s["files_to_push"]
        )
        # Edits there as of the last pull are still there, but if there were
        # none, there may be now
        status["edited_there"] = bool(s["commits_from_overleaf"]) or (
            None if error else False
        )
    return statuses


def describe_status(status: dict[str, Any]) -> tuple[str, str | None]:
    """A sync's status in words, and the color to show it in."""
    app = APPS[status["kind"]]
    here, there = status["edited_here"], status["edited_there"]
    if status["has_conflicts"]:
        return "has conflicts to resolve", "red"
    if here and there:
        text = f"edited here and in {app}"
    elif here:
        text = "edited here"
    elif there:
        text = f"edited in {app}"
    elif status["error"]:
        return status["error"], None
    else:
        return "up to date", "green"
    if status["error"]:
        text += f" ({status['error']})"
    return text, "yellow"


def add_google_doc(
    ck_info: dict, info: dict, path: str, comments: bool = True
) -> str | None:
    """Add a sync of a Google Docs document, given what the hub said about
    it, to ``ck_info``, in place of a stage that exports it to the same file,
    whose name is returned.
    """
    from calkit.google import get_file_id
    from calkit.pipeline import get_stage_for_output

    path = posixpath.normpath(path)
    if not path.lower().endswith(".md"):
        raise ValueError(f"Only Markdown can be synced, not {path}")
    if path.startswith("../") or posixpath.isabs(path):
        raise ValueError(f"{path} isn't in the project")
    for sync in get_syncs(ck_info):
        if posixpath.normpath(sync.path) == path:
            raise ValueError(f"{path} is already synced with {sync.url}")
        if get_file_id(sync.url) == info["id"]:
            raise ValueError(f"The document is already synced to {sync.path}")
    replaced = get_stage_for_output(path, ck_info)
    if replaced is not None:
        stages = ck_info["pipeline"]["stages"]
        stage = stages[replaced]
        if (
            stage.get("kind") != "google-docs-export"
            or get_file_id(stage["url"]) != info["id"]
        ):
            raise ValueError(f"{path} is an output of stage '{replaced}'")
        stage["outputs"] = [
            out
            for out in stage["outputs"]
            if posixpath.normpath(
                out["path"] if isinstance(out, dict) else out
            )
            != path
        ]
        if not stage["outputs"]:
            del stages[replaced]
        else:
            stage.pop("comments", None)
    entry: dict[str, Any] = {
        "kind": "google-docs",
        "path": path,
        "url": info["url"],
    }
    if not comments:
        entry["comments"] = False
    if not ck_info.get("syncs"):
        ck_info["syncs"] = []
    ck_info["syncs"].append(entry)
    return replaced


def new_google_docs_sync(
    url: str,
    path: str,
    comments: bool = True,
    overwrite: bool = False,
    no_commit: bool = False,
) -> None:
    """Bring a Google Docs document into the project as a Markdown file
    synced with it.
    """
    import typer

    from calkit.cli import raise_error, warn
    from calkit.core import ryaml
    from calkit.google import (
        get_file_id,
        get_file_kind,
        get_file_response,
        link_file,
    )
    from calkit.google_docs import is_same_text

    path = posixpath.normpath(path.replace(os.sep, "/"))
    try:
        if get_file_kind(url) != "document":
            raise ValueError(f"Not a Google Docs URL: {url}")
        file_id = get_file_id(url)
    except ValueError as e:
        raise_error(str(e))
    try:
        info = get_file_response("get", file_id)
    except Exception as e:
        raise_error(f"Failed to open the document: {e}")
    ck_info = calkit.load_calkit_info()
    try:
        replaced = add_google_doc(ck_info, info, path, comments=comments)
    except (ValueError, SyncError) as e:
        raise_error(str(e))
    link_file(file_id)
    try:
        markdown, modified_time = get_google_doc(file_id, comments)
    except Exception as e:
        raise_error(f"Failed to export the document: {e}")
    if (
        os.path.isfile(path)
        and not overwrite
        and not is_same_text(_read(path), markdown)
    ):
        raise_error(
            f"{path} already exists and says something different from the "
            "document; make them match, or use --overwrite to replace it "
            "with the document"
        )
    sync = get_syncs(ck_info)[-1]
    paths = ["calkit.yaml", *get_sync_paths(sync)]
    commit = not no_commit
    if commit:
        repo = calkit.git.get_repo()
        if repo.git.status("--porcelain", "--", *paths):
            warn(
                "The files this changes had uncommitted changes, so it isn't "
                "committed"
            )
            commit = False
    with open("calkit.yaml", "w") as f:
        ryaml.dump(ck_info, f)
    _write(path, markdown)
    save_synced(path, file_id, markdown, modified_time)
    if replaced is not None:
        typer.echo(
            f"Took {path} out of stage '{replaced}', which would overwrite "
            "edits to it"
        )
    typer.echo(f"{path} is now synced with Google Docs.")
    typer.echo("Edit it in either place, then run 'calkit sync'.")
    if commit:
        repo.git.add(["-f", "--", *paths])
        repo.git.commit(["-m", f"Sync {path} with Google Docs", "--", *paths])
