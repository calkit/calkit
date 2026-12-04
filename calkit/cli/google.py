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
    link: bool = False,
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
    Google Drive. With ``link``, a file only the user's own route reaches is
    linked to the project, so it reaches it for everyone from then on, e.g.,
    one a stage written by hand exports.
    """
    import time
    import webbrowser

    import requests

    from calkit.core import is_tty

    def link_to_project(resp: Any) -> Any:
        # Best effort, since only someone who can write to the project can
        if link and project is not None:
            try:
                calkit.hub.post(f"/projects/{project}/google/files/{file_id}")
            except Exception:
                pass
        return resp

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
        return link_to_project(request(path, **kwargs))
    try:
        return link_to_project(get_hub_response(kind, path, **kwargs))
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
    return link_to_project(request(path, **kwargs))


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
    ck_info: dict,
    quick: bool = False,
    connect: bool = False,
    stage_names: set[str] | None = None,
) -> list[str]:
    """Record when each Google Workspace file the pipeline, or a
    subproject's, exports was last edited, asking the hub, and return the
    stages an edit put out of date, e.g., 'sub/dvc.yaml:export-poster' in a
    subproject.

    ``quick`` makes one short attempt per file, for checks that must
    not hold things up, e.g., in ``calkit status``, and skips files checked
    in the last ``QUICK_CHECK_TTL_SECONDS``, whether or not they could be
    reached. Times that could be
    fetched are recorded even if others couldn't, which are then raised as
    a ``RuntimeError``. With ``connect``, someone in a terminal is asked to
    log in, connect their Google account, or select a file, as needed.
    ``stage_names`` limits the project's own stages to those, e.g., the
    ones a run can reach.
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
            if wdir == "." and stage_names is not None:
                if name not in stage_names:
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
                # One that fails would otherwise be asked for every time
                if quick:
                    checked_at[file_id] = time.time()
                continue
            except Exception as e:
                if not interactive:
                    failures.append(f"{file_id}: {e}")
                    if quick:
                        checked_at[file_id] = time.time()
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


def export_file(
    url: str,
    file_kind: str,
    outputs: list[str],
    figures: list[str] = [],
    slides: list[str] = [],
    inputs: list[str] = [],
    edit_time_path: str | None = None,
    components_path: str | None = None,
) -> None:
    """Export a Google Workspace file of a kind, e.g., 'drawing', to
    ``outputs``, by extension.

    A presentation has the project's ``figures`` put in it first, and the
    values and tables from its ``inputs`` that it shows, and has figures
    exported from its ``slides``, each given as its path and the slide's
    ID, e.g., 'figures/setup.pdf=g2c3a1b9_0_12'.
    """
    import posixpath
    import time

    import calkit.google

    exports: dict[str, bytes] = {}
    n_requests = 0

    def ask_hub(kind: str, suffix: str, action: str, **kwargs: Any) -> Any:
        nonlocal n_requests
        n_requests += 1
        # The first links a file nobody linked to the project, e.g., one
        # from a Markdown file, so collaborators can export it too
        try:
            return get_file_response(
                kind, file_id, suffix, link=n_requests == 1, **kwargs
            )
        except Exception as e:
            raise_error(f"Failed to {action}: {e}")

    def get_export(fmt: str) -> bytes:
        if fmt not in exports:
            exports[fmt] = ask_hub(
                "get",
                "/export",
                f"export it as {fmt}",
                params={"format": fmt},
                as_json=False,
            ).content
        return exports[fmt]

    def write(path: str, content: bytes) -> None:
        # An unchanged file exports to a file that differs only in
        # its date, which would rerun everything downstream of it
        if os.path.isfile(path):
            with open(path, "rb") as existing:
                if calkit.google.is_same_export(
                    existing.read(), content, path
                ):
                    typer.echo(f"{path} is unchanged, so it was kept")
                    return
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "wb") as out:
            out.write(content)

    try:
        if calkit.google.get_file_kind(url) != file_kind:
            app = calkit.google.FILE_KINDS[file_kind].app
            raise ValueError(f"Not a {app} URL: {url}")
        file_id = calkit.google.get_file_id(url)
        for p in outputs:
            calkit.google.get_export_mime_type(file_kind, p)
        figure_mime_types = [
            calkit.google.get_figure_mime_type(p) for p in figures
        ]
        slide_ids = {}
        for spec in slides:
            path, sep, slide_id = spec.rpartition("=")
            if not sep or not path or not slide_id:
                raise ValueError(
                    f"A slide is given as its figure's path and its ID, e.g., "
                    f"'figures/setup.pdf=g2c3a1b9_0_12', not {spec!r}"
                )
            calkit.google.get_slide_export_format(path)
            slide_ids[path] = slide_id
    except ValueError as e:
        raise_error(str(e))
    if file_kind != "presentation":
        info = ask_hub("get", "", "check when it was last edited")
        for path in outputs:
            typer.echo(f"Exporting {path}")
            write(path, get_export(posixpath.splitext(path)[1][1:].lower()))
        calkit.google.write_edit_time(
            edit_time_path or calkit.google.get_edit_time_path(file_id),
            info["modified_time"],
        )
        return
    # When it was last edited before anything is put in it
    time_before = ask_hub("get", "", "check when it was last edited")[
        "modified_time"
    ]
    n_edits = 0
    for figure, mime_type in zip(figures, figure_mime_types):
        if not os.path.isfile(figure):
            raise_error(f"Figure {figure} does not exist")
        with open(figure, "rb") as f:
            content = f.read()
        resp = ask_hub(
            "post",
            "/figures",
            f"put {figure} in the presentation",
            params={"path": figure},
            files={"file": (posixpath.basename(figure), content, mime_type)},
        )
        n_edits += 1
        if resp["added"]:
            typer.echo(
                f"Added {figure} to the first slide; move it into place in "
                "Google Slides"
            )
        else:
            typer.echo(f"Updated {figure} in {resp['replaced']} place(s)")
    # Values and tables shown in text boxes and tables tagged with them,
    # e.g., 'calkit:results/wake.json#mean_deficit:.2f'
    components = ask_hub(
        "get", "/components", "find what the presentation shows"
    )
    values: dict[str, str] = {}
    tables: dict[str, list[list[str]]] = {}
    # Only files the project says the presentation shows are read, since
    # anyone who can edit it can tag a text box with any path
    declared = {posixpath.normpath(p) for p in inputs + figures}
    for c in components:
        if c["kind"] == "figure" or c["tag"] in values or c["tag"] in tables:
            continue
        where = f"a {'text box' if c['kind'] == 'value' else 'table'} tagged '{c['tag']}'"
        if posixpath.normpath(c["path"]) not in declared:
            warn(
                f"{c['path']} isn't an input of the stage exporting the "
                f"presentation, which shows it in {where}, so it was left "
                "as it is; add it to the stage's inputs to fill it in"
            )
            continue
        try:
            if c["kind"] == "value":
                values[c["tag"]] = calkit.google.get_value_text(
                    c["path"], c["key"], c["format"]
                )
            else:
                tables[c["tag"]] = calkit.google.get_table_rows(c["path"])
        except KeyError:
            raise_error(f"{c['path']} has no {c['key']}, shown in {where}")
        except (OSError, ValueError) as e:
            raise_error(f"Failed to read what's shown in {where}: {e}")
    if values or tables:
        resp = ask_hub(
            "put",
            "/components",
            "put values and tables in the presentation",
            json={"values": values, "tables": tables},
        )
        if resp["values"] or resp["tables"]:
            n_edits += 1
            typer.echo(
                f"Updated {resp['values']} value(s) and {resp['tables']} "
                "table(s)"
            )
    # Each slide's notes say which figure it makes, so editors can tell,
    # which edits the presentation, so it's done before its edit time is read
    if slide_ids:
        layout = ask_hub("get", "/slides", "read the slides")
        by_id = {s["id"]: s for s in layout["slides"]}
        for path, slide_id in slide_ids.items():
            if slide_id in by_id:
                continue
            # A slide copied, e.g., from a deleted one keeps its notes
            tag = calkit.google.get_figure_tag(path)
            tagged = [
                s["id"]
                for s in layout["slides"]
                if tag in s["notes"].splitlines()
            ]
            hint = (
                f"; the slide whose notes say '{tag}' is '{tagged[0]}', so "
                "set that as its slide in calkit.yaml"
                if tagged
                else "; link it to a slide again with 'calkit new figure "
                f"{path} --google-slide <the slide's URL>'"
            )
            raise_error(
                f"The slide {path} is exported from ({slide_id}) is no "
                f"longer in the presentation{hint}"
            )
        n_edits += ask_hub(
            "post",
            "/slide-tags",
            "tag the slides",
            json={"tags": slide_ids},
        )["tagged"]
    # Taken before exporting, since putting things in edited it, and so an
    # edit made while exporting is seen as one next time
    info = ask_hub("get", "", "check when it was last edited")
    # Google can take a few seconds to say Calkit's own edits happened,
    # which would otherwise look like someone's edit next time
    deadline = time.monotonic() + calkit.google.EDIT_WAIT_SECONDS
    while (
        n_edits
        and info["modified_time"] == time_before
        and time.monotonic() < deadline
    ):
        time.sleep(min(1, calkit.google.EDIT_WAIT_SECONDS))
        info = ask_hub("get", "", "check when it was last edited")
    for path in outputs:
        typer.echo(f"Exporting {path}")
        write(path, get_export(posixpath.splitext(path)[1][1:].lower()))
    if slide_ids:
        import pypdfium2

        # If the PDF leaves skipped slides out, its pages are the others
        deck = pypdfium2.PdfDocument(get_export("pdf"))
        n_pages = len(deck)
        deck.close()
        pages = [s["id"] for s in layout["slides"]]
        if n_pages != len(pages):
            pages = [s["id"] for s in layout["slides"] if not s["is_skipped"]]
        for path, slide_id in slide_ids.items():
            if slide_id not in pages:
                raise_error(
                    f"The slide {path} is exported from is skipped, so "
                    "Google leaves it out of exports; unskip it"
                )
            bounds = by_id[slide_id]["bounds"]
            if bounds is None:
                raise_error(f"Nothing is drawn on the slide {path} is from")
            typer.echo(f"Exporting {path} from slide {slide_id}")
            write(
                path,
                calkit.google.get_slide_export(
                    get_export("pdf"),
                    pages.index(slide_id),
                    bounds,
                    layout["page_size"],
                    path,
                ),
            )
    calkit.google.write_edit_time(
        edit_time_path or calkit.google.get_edit_time_path(file_id),
        info["modified_time"],
    )
    # What it shows, for the hub to list, in the order it shows them, by
    # what exports it whole, so others only exporting slides don't share it
    if outputs:
        calkit.google.write_components(
            components_path or calkit.google.get_components_path(file_id),
            components,
        )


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


def import_file(
    url: str,
    file_kind: str,
    outputs: list[str],
    stage_name: str | None = None,
    figures: list[str] = [],
    presentation_kind: str | None = None,
    no_commit: bool = False,
) -> None:
    """Add the Google Workspace file of a kind, e.g., 'drawing', at a URL
    to the project, with the stage that exports it to ``outputs``.
    """
    import calkit.google

    try:
        if calkit.google.get_file_kind(url) != file_kind:
            app = calkit.google.FILE_KINDS[file_kind].app
            raise ValueError(f"Not a {app} URL: {url}")
        file_id = calkit.google.get_file_id(url)
    except ValueError as e:
        raise_error(str(e))
    try:
        info = get_file_response("get", file_id)
    except Exception as e:
        raise_error(f"Failed to open the file: {e}")
    add_file(
        info,
        outputs=outputs,
        stage_name=stage_name,
        figures=figures,
        presentation_kind=presentation_kind,
        no_commit=no_commit,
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
