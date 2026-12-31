"""CLI for working with Office."""

from __future__ import annotations

import platform

import typer
from typing_extensions import Annotated

import calkit
from calkit.cli import raise_error, warn
from calkit.office_link import DEFAULT_PORT

office_app = typer.Typer(no_args_is_help=True)
link_app = typer.Typer(no_args_is_help=True)
office_app.add_typer(
    link_app,
    name="link",
    help="Link the PowerPoint add-in to Calkit on this machine.",
)


@office_app.command(
    name="excel-chart-to-image",
    help="Extract a chart from Excel and save to image.",
)
def excel_chart_to_image(
    input_fpath: Annotated[str, typer.Argument(help="Input Excel file path.")],
    output_fpath: Annotated[
        str, typer.Argument(help="Output image file path.")
    ],
    sheet: Annotated[
        int, typer.Option("--sheet", help="Sheet in workbook.")
    ] = 1,
    chart_index: Annotated[
        int, typer.Option("--chart-index", help="Chart index.")
    ] = 0,
):
    if platform.system() != "Windows":
        raise_error("This command is only available on Windows")
    typer.echo(
        f"Exporting chart at index {chart_index} from sheet {sheet} "
        f"in {input_fpath} to {output_fpath}"
    )
    calkit.office.excel_chart_to_image(
        input_fpath=input_fpath,
        output_fpath=output_fpath,
        sheet=sheet,
        chart_index=chart_index,
    )


@office_app.command(
    name="word-to-pdf",
    help="Convert a Word document to PDF.",
)
def word_to_pdf(
    input_fpath: Annotated[
        str, typer.Argument(help="Input Word document file path.")
    ],
    output_fpath: Annotated[
        str,
        typer.Option(
            "-o",
            "--output",
            help=(
                "Output file path. If not specified, "
                "will be the same as input with a .pdf extension."
            ),
        ),
    ] = None,
):
    import docx2pdf

    docx2pdf.convert(input_path=input_fpath, output_path=output_fpath)


@office_app.command(
    name="update-pptx-figures",
    help="Put figures in place of pictures in a PowerPoint file.",
)
def update_pptx_figures(
    source: Annotated[str, typer.Argument(help="PowerPoint file to update.")],
    figures: Annotated[
        list[str],
        typer.Option(
            "--figure",
            "-f",
            help=(
                "Slide, picture name in the selection pane, and figure, "
                "e.g., '3:Plot=figures/plot.png', or '3=figures/plot.png' "
                "for the slide's only picture."
            ),
        ),
    ],
    output: Annotated[
        str | None,
        typer.Option(
            "--output", "-o", help="File to write (default: update in place)."
        ),
    ] = None,
    dpi: Annotated[
        int, typer.Option("--dpi", help="Resolution of a PDF figure.")
    ] = 300,
) -> None:
    import re

    from calkit.pptx import Placement, update_figures

    placements = []
    for spec in figures:
        m = re.fullmatch(r"(\d+)(?::(.+?))?=(.+)", spec)
        if m is None:
            raise_error(
                f"'{spec}' should be SLIDE:PICTURE=FIGURE or SLIDE=FIGURE"
            )
        placements.append(Placement(slide=int(m[1]), picture=m[2], path=m[3]))
    try:
        update_figures(source, placements, output=output, dpi=dpi)
    except ValueError as e:
        raise_error(str(e))


@office_app.command(
    name="update-pptx",
    help=(
        "Put the figures, values, and tables a PowerPoint file's shapes are "
        "linked to in them, e.g., a picture whose alt text title is "
        "'calkit:figures/plot.png?kind=figure'."
    ),
)
def update_pptx(
    source: Annotated[str, typer.Argument(help="PowerPoint file to update.")],
    output: Annotated[
        str | None,
        typer.Option(
            "--output", "-o", help="File to write (default: update in place)."
        ),
    ] = None,
    project_dir: Annotated[
        str | None,
        typer.Option(
            "--project-dir",
            help=(
                "Project the linked files are in (default: each one's own, "
                "on this machine or its hub)."
            ),
        ),
    ] = None,
    dpi: Annotated[
        int, typer.Option("--dpi", help="Resolution of a PDF figure.")
    ] = 300,
    relink: Annotated[
        bool,
        typer.Option(
            "--relink",
            help="Link a file from another project to this one instead.",
        ),
    ] = False,
) -> None:
    import os

    from calkit.pptx import get_lost_links_text, update_components

    _check_not_open(source if output is None else output)
    unmatched: list = []
    try:
        # Before updating restores those it can
        lost_text = get_lost_links_text(source)
        done = update_components(
            source,
            output=output,
            project_dir=project_dir,
            dpi=dpi,
            relink=relink,
            skip_errors=True,
            unmatched=unmatched,
        )
    except (OSError, ValueError) as e:
        raise_error(str(e))
    for where, value in unmatched:
        warn(
            f"{where} no longer shows '{value.text}' where {value.tag} was, "
            "so it's not linked; insert it again"
        )
    if lost_text is not None:
        warn(lost_text)
    elif not done:
        typer.echo(
            f"Nothing in {source} is linked to a project; link a shape by "
            "setting its alt text title to, e.g., "
            "'calkit:figures/plot.png?kind=figure'"
        )
    if not done:
        return
    here = calkit.core.find_project_dir(project_dir or ".")
    for origin in dict.fromkeys(
        (o.project_dir, o.project, o.commit)
        for o in (linked.origin for linked, _ in done)
        if o is not None
    ):
        origin_dir, project, commit = origin
        if commit is not None and project is not None:
            typer.echo(f"Using files last pushed to {project.uri}")
        elif os.path.realpath(origin_dir) != here:
            typer.echo(f"Using project in {origin_dir}")
    n_locked = 0
    uncommitted = []
    # Why some couldn't be filled, once for those from the same project
    errors: dict[str, int] = {}
    for linked, changed in done:
        c = linked.component
        shown = (c.path or c.name or "") + (f" ({c.key})" if c.key else "")
        if linked.error is not None:
            errors[linked.error] = errors.get(linked.error, 0) + 1
            continue
        if changed:
            typer.echo(f"Updated {shown} on {linked.where}")
        elif c.rev is not None:
            n_locked += 1
            typer.echo(f"Left {shown} on {linked.where}: locked to {c.rev}")
        if (linked.source or {}).get("dirty"):
            uncommitted.append(c.path)
    n_changed = sum(changed for _, changed in done)
    n_followed = len(done) - n_locked
    typer.echo(
        f"{n_changed} of {n_followed} linked "
        f"{'shape was' if n_followed == 1 else 'shapes were'} out of date"
        + (f", and {n_locked} locked" if n_locked else "")
    )
    if uncommitted:
        warn(
            f"Uncommitted: {', '.join(dict.fromkeys(uncommitted))}; save the "
            "project and update again to record which version is shown"
        )
    if errors:
        raise_error(f"{sum(errors.values())} left as is: " + "; ".join(errors))


@office_app.command(name="check-pptx")
def check_pptx(
    source: Annotated[str, typer.Argument(help="PowerPoint file to check.")],
    project_dir: Annotated[
        str | None,
        typer.Option(
            "--project-dir",
            help=(
                "Project the linked files are in (default: each one's own, "
                "on this machine or its hub)."
            ),
        ),
    ] = None,
    as_json: Annotated[
        bool, typer.Option("--json", help="Print as JSON.")
    ] = False,
) -> None:
    """Show which project and version each figure, value, and table in a
    PowerPoint file is from, and whether there's a newer one.
    """
    from calkit.cli import echo_json
    from calkit.pptx import check_components, get_lost_links_text
    from calkit.presentations import get_shown_name, parse_project_uri

    try:
        found = check_components(source, project_dir=project_dir)
    except (OSError, ValueError) as e:
        raise_error(str(e))
    if as_json:
        echo_json(found)
        return
    lost_text = get_lost_links_text(source)
    if lost_text is not None:
        warn(lost_text)
    elif not found:
        typer.echo(f"Nothing in {source} is linked to a project")
    for item in found:
        shown = (item["path"] or item["name"]) + (
            f" ({item['key']})" if item["key"] else ""
        )
        # Where it's from
        recorded = item["source"] or {}
        project = parse_project_uri(item["project"])
        where = (
            recorded.get("git_repo_url") or "this project"
            if project is None
            else f"{project.owner}/{project.name}"
        )
        if item["rev"]:
            version = f"locked to {item['rev']}"
        elif not recorded:
            version = "version not recorded"
        elif not recorded.get("commit"):
            version = "not in Git"
        else:
            version = f"at {recorded['commit'][:7]}"
            if recorded.get("dirty"):
                version += " with uncommitted changes"
        # Whether it can be brought up to date
        notes = []
        if item["error"]:
            notes.append(f"can't check: {item['error']}")
        elif item["newer"]:
            notes.append("newer version available")
        elif item["newer"] is False and not item["stale_stages"]:
            notes.append("up to date")
        if item["stale_stages"]:
            notes.append(
                "out of date in its project: run "
                + ", ".join(item["stale_stages"])
            )
        calkit.echo(
            f"Slide {item['slide']}, {get_shown_name(item['shape'])}: {shown} from {where}, "
            + ", ".join([version] + notes)
        )


def _check_not_open(path: str) -> None:
    """Refuse to write a deck open in PowerPoint, which would save over it
    with what it has open.
    """
    import os

    folder, name = os.path.split(path)
    lock_path = os.path.join(folder, "~$" + name)
    if os.path.exists(lock_path):
        raise_error(
            f"{path} is open in PowerPoint, so close it first, or delete "
            f"{lock_path} if it isn't"
        )


@office_app.command(name="connect-pptx")
def connect_pptx(
    source: Annotated[str, typer.Argument(help="PowerPoint file to connect.")],
    output: Annotated[
        str | None,
        typer.Option(
            "--output", "-o", help="File to write (default: in place)."
        ),
    ] = None,
    project_dir: Annotated[
        str,
        typer.Option(
            "--project-dir",
            help="Project whose files the deck shows, by their paths from it.",
        ),
    ] = ".",
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help="Connect without asking.")
    ] = False,
    as_json: Annotated[
        bool,
        typer.Option(
            "--json", help="Print what matches as JSON, connecting nothing."
        ),
    ] = False,
) -> None:
    """Connect the pictures, tables, and numbers a deck already shows to the
    project's files with the same content, so they can be updated.

    What matches more than one file is listed, not connected.
    """
    import sys

    from calkit.cli import echo_json
    from calkit.pptx_links import apply_links, find_links

    try:
        found = find_links(source, project_dir=project_dir)
    except (OSError, ValueError) as e:
        raise_error(str(e))
    if as_json:
        echo_json([s.to_dict() for s in found])
        return
    if not found:
        typer.echo(f"Nothing in {source} matches the project's files")
        return
    for s in found:
        what = f"'{s.text}' in {s.where}" if s.inline else s.where
        if s.ambiguous:
            typer.echo(f"{what} matches several, so it's not connected:")
            for c in s.candidates:
                typer.echo(f"  {c.tag}")
        else:
            typer.echo(f"{what}: {s.candidates[0].tag}")
    linkable = [s for s in found if not s.ambiguous]
    if not linkable:
        return
    n = len(linkable)
    if not yes and not (
        sys.stdin.isatty() and typer.confirm(f"Connect {n}?", default=True)
    ):
        typer.echo("Connected nothing; pass --yes to connect without asking")
        return
    _check_not_open(source if output is None else output)
    try:
        done = apply_links(
            source, found, output=output, project_dir=project_dir
        )
    except (OSError, ValueError) as e:
        raise_error(str(e))
    typer.echo(f"Connected {len(done)} in {output or source}")


@link_app.command(name="start")
def start_link(
    port: Annotated[
        int, typer.Option("--port", help="Port to listen on.")
    ] = DEFAULT_PORT,
) -> None:
    """Run the link in the foreground, e.g., inside tmux."""
    from calkit.office_link import serve

    try:
        upgraded = serve(port)
    except ValueError as e:
        raise_error(str(e))
    except KeyboardInterrupt:
        return
    if upgraded:
        typer.echo("Calkit upgraded; run 'calkit office link start' again")


@link_app.command(name="install")
def install_link(
    manifest: Annotated[
        str | None,
        typer.Option(
            "--manifest",
            help="Add-in manifest path or URL (default: the hub's).",
        ),
    ] = None,
) -> None:
    """Add the add-in to PowerPoint and start the link, now and at login."""
    import subprocess

    import calkit.hub
    from calkit.cli import warn
    from calkit.office_link import (
        ca_trusted,
        get_cert_paths,
        get_linux_trust_text,
        get_own_cert_paths,
        get_trust_cmds,
        make_certs,
        sideload,
        start_at_login,
    )

    # A certificate of Calkit's own, trusted here, unless the add-in's dev
    # setup made one, so installing again, e.g., to restart the link,
    # doesn't ask again
    own = get_own_cert_paths()
    cert_paths = get_cert_paths()
    if cert_paths is None or cert_paths[0] == own["localhost_crt"]:
        if cert_paths is None:
            make_certs()
        cmds = get_trust_cmds(own["ca_crt"])
        if cmds and ca_trusted(own["ca_crt"]):
            typer.echo("Calkit's localhost certificate already trusted")
            cmds = []
        elif not cmds:
            typer.echo(get_linux_trust_text(own["ca_crt"]))
        else:
            typer.echo("Trusting Calkit's localhost certificate")
        for cmd in cmds:
            if subprocess.run(cmd).returncode != 0:
                raise_error("Certificate not trusted")
    else:
        typer.echo(f"Using certificate {cert_paths[0]}")
    source = manifest or (
        calkit.hub.get_hub_url().rstrip("/") + "/office/manifest.xml"
    )
    try:
        sideloaded = sideload(source)
    except (OSError, ValueError) as e:
        warn(f"Add-in not installed: {e}")
    else:
        if sideloaded is None:
            typer.echo(
                "Add-in not installed here; in PowerPoint on the web, select "
                f"Add-ins, My Add-ins, Upload My Add-in, and upload {source}"
            )
        else:
            typer.echo(f"Add-in installed: {sideloaded}")
    try:
        started = start_at_login()
    except (OSError, ValueError) as e:
        raise_error(str(e))
    if started is None:
        typer.echo("Start link with 'calkit office link start'")
    else:
        typer.echo(f"Link started, and starts at login: {started}")
    typer.echo("Restart PowerPoint to use add-in")


@link_app.command(name="status")
def show_link_status() -> None:
    """Check whether the add-in can reach Calkit on this machine."""
    from calkit.office_link import get_status

    status = get_status()
    calkit.echo(f"Certificate: {status['cert_path'] or 'none'}")
    calkit.echo(f"Add-in: {status['addin_path'] or 'not installed here'}")
    calkit.echo(f"Starts at login: {status['login_path'] or 'no'}")
    if status["error"] is not None:
        raise_error(
            f"{status['error']}; run 'calkit office link install' to set it up"
        )
    if status["version"] != calkit.__version__:
        raise_error(
            f"Link runs Calkit {status['version']}, not "
            f"{calkit.__version__}; run 'calkit office link install' to restart it"
        )
    calkit.echo(f"Link running Calkit {status['version']}")


@link_app.command(name="uninstall")
def uninstall_link() -> None:
    """Remove the add-in from PowerPoint and stop the link."""
    import os
    import shutil
    import subprocess

    from calkit.cli import warn
    from calkit.office_link import (
        get_link_dir,
        get_own_cert_paths,
        get_untrust_cmds,
        stop_at_login,
        unsideload,
    )

    stop_at_login()
    try:
        unsideload()
    except (OSError, ValueError) as e:
        warn(f"Add-in not removed: {e}")
    ca_path = get_own_cert_paths()["ca_crt"]
    if os.path.isfile(ca_path):
        for cmd in get_untrust_cmds(ca_path):
            if subprocess.run(cmd).returncode != 0:
                warn(f"Failed: {' '.join(cmd)}")
    shutil.rmtree(get_link_dir(), ignore_errors=True)
    typer.echo("PowerPoint add-in's link removed")
