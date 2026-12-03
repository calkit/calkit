"""CLI helpers for working with Google Workspace files, e.g., Slides
presentations and Drawings, through the hub.
"""

from __future__ import annotations

import os
from typing import Any

import typer

import calkit
from calkit.cli import raise_error, warn

# How long a quick check, e.g., in ``calkit status``, trusts the last time
# a file was checked for edits, so it doesn't ask the hub every time
QUICK_CHECK_TTL_SECONDS = 5 * 60


def get_hub_response(kind: str, path: str, **kwargs: Any) -> Any:
    """Return the hub's response to a request that uses the user's Google
    account, first connecting it in the browser if it isn't connected and
    someone is here to.
    """
    import time
    import webbrowser

    import requests

    from calkit.core import is_tty

    request = getattr(calkit.hub, kind)
    try:
        return request(path, **kwargs)
    except requests.HTTPError as e:
        if (
            e.response is None
            or e.response.status_code != 403
            or not is_tty()
            or calkit.hub.get("/user/connected-accounts").get("google")
        ):
            raise
    url = (
        calkit.hub.get_hub_url().rstrip("/")
        + "/settings?tab=connected-accounts&connect=google"
    )
    typer.echo("Connect your Google account to Calkit by opening this URL:")
    typer.echo(url)
    typer.echo("Waiting for it to be connected (Ctrl+C to stop)")
    try:
        webbrowser.open(url)
    except Exception:
        pass
    deadline = time.monotonic() + 600
    while not calkit.hub.get("/user/connected-accounts").get("google"):
        if time.monotonic() > deadline:
            raise RuntimeError("Google wasn't connected within 10 minutes")
        time.sleep(2)
    typer.echo("Google is connected")
    return request(path, **kwargs)


def get_file_response(
    kind: str,
    file_id: str,
    suffix: str = "",
    wdir: str | None = None,
    connect: bool = True,
    **kwargs: Any,
) -> Any:
    """Return the hub's response to a request about a Google Workspace
    file, e.g., ``suffix="/export"``, made of the project's route, which
    reaches it through the Google account of whoever linked it to the
    project, or otherwise of the user's own.

    The user's own route is for a project the hub doesn't know, or a file
    nobody linked to it. With ``connect``, someone here is asked to connect
    their Google account if it isn't, and to select the file in Calkit's
    Google file picker if Calkit can't open it yet, e.g., one they made in
    Google Drive.
    """
    import time
    import webbrowser

    import requests

    from calkit.core import is_tty

    try:
        project = calkit.detect_project_name(wdir=wdir)
    except Exception:
        project = None
    request = getattr(calkit.hub, kind)
    if project is not None:
        try:
            return request(
                f"/projects/{project}/google/files/{file_id}{suffix}",
                **kwargs,
            )
        except requests.HTTPError as e:
            if e.response is None or e.response.status_code not in (403, 404):
                raise
    path = f"/user/google/files/{file_id}{suffix}"
    if not connect:
        return request(path, **kwargs)
    try:
        return get_hub_response(kind, path, **kwargs)
    except requests.HTTPError as e:
        if e.response is None or e.response.status_code != 404 or not is_tty():
            raise
    # Calkit can only open files it made or that were selected for it
    url = (
        calkit.hub.get_hub_url().rstrip("/")
        + f"/settings?tab=connected-accounts&select_google={file_id}"
    )
    typer.echo("Select the file for Calkit by opening this URL:")
    typer.echo(url)
    typer.echo("Waiting for it to be selected (Ctrl+C to stop)")
    try:
        webbrowser.open(url)
    except Exception:
        pass
    deadline = time.monotonic() + 600
    while True:
        try:
            calkit.hub.get(f"/user/google/files/{file_id}")
            break
        except requests.HTTPError as e:
            if e.response is None or e.response.status_code != 404:
                raise
        if time.monotonic() > deadline:
            raise RuntimeError("The file wasn't selected within 10 minutes")
        time.sleep(2)
    typer.echo("The file is selected")
    return request(path, **kwargs)


def link_file(file_id: str) -> None:
    """Link a Google Workspace file to the project on the hub, so everyone
    with access to the project reaches it through the user's Google
    account, and it's shared with them in Google.

    A project the hub doesn't know is left alone.
    """
    import requests

    try:
        project = calkit.detect_project_name()
    except Exception:
        return
    try:
        calkit.hub.post(f"/projects/{project}/google/files/{file_id}")
    except requests.HTTPError as e:
        if e.response is not None and e.response.status_code == 404:
            return
        warn(f"Failed to link the file to {project} on the hub: {e}")
    except Exception as e:
        warn(f"Failed to link the file to {project} on the hub: {e}")


def record_edit_times(
    ck_info: dict, quick: bool = False, connect: bool = False
) -> list[str]:
    """Record when each Google Workspace file the pipeline, or a
    subproject's, exports was last edited, asking the hub, and return the
    stages an edit put out of date, e.g., 'sub/dvc.yaml:export-poster' in a
    subproject.

    ``quick`` makes one short attempt per file, for checks that must
    not hold things up, e.g., in ``calkit status``, and skips files checked
    in the last ``QUICK_CHECK_TTL_SECONDS``. Times that could be
    fetched are recorded even if others couldn't, which are then raised as
    a ``RuntimeError``. With ``connect``, someone in a terminal is asked to
    log in, connect their Google account, or select a file, as needed.
    """
    import time
    from concurrent.futures import ThreadPoolExecutor

    import requests
    from sqlitedict import SqliteDict

    import calkit.markdown
    from calkit.core import LOCAL_DIR, ensure_local_dir, is_tty
    from calkit.google import (
        STAGE_KINDS,
        get_edit_time_path,
        get_file_id,
        write_edit_time,
    )

    def get_modified_time(
        file_id: str, wdir: str, interactive: bool = False
    ) -> str:
        info = get_file_response(
            "get",
            file_id,
            wdir=wdir,
            connect=interactive,
            allow_login=interactive,
            max_retries=0 if quick else 2,
            timeout=(2, 5) if quick else (10, 120),
        )
        return str(info["modified_time"])

    # Each file's exporting stages, by project directory
    exporters: dict[str, dict[str, list[str]]] = {}
    for wdir, info in calkit.iter_projects(ck_info=ck_info):
        stages = (info.get("pipeline") or {}).get("stages") or {}
        stages = stages | calkit.markdown.get_image_source_stages(
            info, wdir=wdir
        )
        for name, stage in stages.items():
            if not (
                isinstance(stage, dict) and stage.get("kind") in STAGE_KINDS
            ):
                continue
            file_id = get_file_id(stage["url"])
            label = name if wdir == "." else f"{wdir}/dvc.yaml:{name}"
            exporters.setdefault(file_id, {}).setdefault(wdir, []).append(
                label
            )
    # When each file was last checked on this machine, kept out of Git
    ensure_local_dir()
    checked_at = SqliteDict(
        os.path.join(LOCAL_DIR, "google-checks.sqlite"), autocommit=True
    )
    if quick:
        exporters = {
            file_id: wdirs
            for file_id, wdirs in exporters.items()
            if time.time() - checked_at.get(file_id, 0)
            > QUICK_CHECK_TTL_SECONDS
        }
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {
            file_id: pool.submit(get_modified_time, file_id, next(iter(wdirs)))
            for file_id, wdirs in exporters.items()
        }
    # Those that failed are asked for again one at a time, since connecting
    # may take someone here, after which the rest go through
    interactive = connect and is_tty()
    edited = []
    failures = []
    unreachable = False
    with checked_at:
        for file_id, future in futures.items():
            try:
                modified_time = future.result()
            except (requests.ConnectionError, requests.Timeout):
                unreachable = True
                continue
            except Exception as e:
                if not interactive:
                    failures.append(f"{file_id}: {e}")
                    continue
                try:
                    modified_time = get_modified_time(
                        file_id,
                        next(iter(exporters[file_id])),
                        interactive=True,
                    )
                except Exception as e:
                    failures.append(f"{file_id}: {e}")
                    continue
            checked_at[file_id] = time.time()
            for wdir, labels in exporters[file_id].items():
                path = os.path.join(wdir, get_edit_time_path(file_id))
                if write_edit_time(path, modified_time):
                    edited += labels
    if unreachable:
        raise RuntimeError("couldn't reach the hub")
    if failures:
        raise RuntimeError("; ".join(failures))
    return edited


def add_file(
    info: dict,
    outputs: list[str],
    stage_name: str | None,
    figures: list[str],
    presentation_kind: str | None,
    no_commit: bool,
) -> None:
    """Add a Google Workspace file to the project, with the stage that
    exports it to ``outputs``, given what the hub said about it.
    """
    import calkit.google
    from calkit.core import ryaml

    ck_info = calkit.load_calkit_info()
    try:
        stage_name = calkit.google.add_file(
            ck_info,
            info,
            outputs,
            stage_name=stage_name,
            figures=figures,
            presentation_kind=presentation_kind,
        )
    except ValueError as e:
        raise_error(str(e))
    with open("calkit.yaml", "w") as f:
        ryaml.dump(ck_info, f)
    edit_time_path = calkit.google.get_edit_time_path(info["id"])
    calkit.google.write_edit_time(edit_time_path, info["modified_time"])
    typer.echo(
        f"Added {info['url']}, exported to {', '.join(outputs)} by stage "
        f"'{stage_name}'"
    )
    link_file(info["id"])
    if not no_commit:
        repo = calkit.git.get_repo()
        repo.git.add(["calkit.yaml", edit_time_path])
        app = calkit.google.FILE_KINDS[info["kind"]].app
        repo.git.commit(
            [
                "calkit.yaml",
                edit_time_path,
                "-m",
                f"Add {outputs[0]} from {app}",
            ]
        )


def add_slide_figure(
    ck_info: dict, url: str, path: str, stage_name: str | None
) -> str:
    """Have the stage exporting a presentation export a slide, given its
    URL, to the figure at ``path``, adding the stage if needed, and return
    the stage's name.
    """
    import calkit.google

    try:
        if calkit.google.get_file_kind(url) != "presentation":
            raise ValueError(f"Not a Google Slides URL: {url}")
        presentation_id = calkit.google.get_file_id(url)
        calkit.google.get_slide_export_format(path)
    except ValueError as e:
        raise_error(str(e))
    slide_id = calkit.google.get_slide_id(url)
    if slide_id is None:
        raise_error(
            "That URL doesn't say which slide; open the slide in Google "
            "Slides and copy the URL, which ends with '#slide=id.' and its ID"
        )
    try:
        info = get_file_response("get", presentation_id)
        layout = get_file_response("get", presentation_id, "/slides")
    except Exception as e:
        raise_error(f"Failed to open the presentation: {e}")
    slide = next((s for s in layout["slides"] if s["id"] == slide_id), None)
    if slide is None:
        raise_error(f"The presentation has no slide '{slide_id}'")
    if stage_name is None:
        stage_name = calkit.google.get_export_stage_name(
            ck_info, presentation_id, info.get("title")
        )
    try:
        calkit.google.add_slide_figure(
            ck_info, info, slide_id, path, stage_name=stage_name
        )
    except ValueError as e:
        raise_error(str(e))
    calkit.google.write_edit_time(
        calkit.google.get_edit_time_path(presentation_id),
        info["modified_time"],
    )
    typer.echo(f"Stage '{stage_name}' exports slide {slide_id} to {path}")
    link_file(presentation_id)
    if slide["bounds"] is None:
        typer.echo("Nothing is drawn on the slide yet")
    return stage_name
