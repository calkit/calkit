"""CLI for exporting data and artifacts from various apps, e.g., a PNG
from an Inkscape SVG.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

import typer
from typing_extensions import Annotated

from calkit.cli import raise_error, warn

if TYPE_CHECKING:
    from calkit.export import Exporter

export_app = typer.Typer(no_args_is_help=True)


def _prepare(exporter: Exporter, source: str, output: str) -> str:
    """Get ready to export, returning the executable to run."""
    exporter.check(source, output)
    if not os.path.isfile(source):
        raise ValueError(f"'{source}' doesn't exist")
    os.makedirs(os.path.dirname(output) or ".", exist_ok=True)
    # What was there is from before, so it can't pass for a new export
    if os.path.exists(output):
        os.remove(output)
    exe = exporter.find_executable()
    if exe is None:
        raise ValueError(
            f"Exporting '{source}' needs {exporter.app} installed"
        )
    return exe


def export_with_inkscape(
    source: str, output: str, dpi: int | None = None
) -> None:
    """Export a drawing to the format ``output``'s extension names,
    raising ``ValueError`` if it can't be.
    """
    import subprocess

    from calkit.export import INKSCAPE

    exe = _prepare(INKSCAPE, source, output)
    cmd = [exe, source, f"--export-filename={output}"]
    if dpi is not None:
        cmd.append(f"--export-dpi={dpi}")
    result = subprocess.run(cmd, capture_output=True, text=True)
    if not os.path.isfile(output):
        detail = (result.stderr or result.stdout or "").strip()
        raise ValueError(
            f"Inkscape didn't export '{output}' from '{source}'"
            + (f": {detail.splitlines()[-1]}" if detail else "")
        )


def export_with_gimp(source: str, output: str) -> None:
    """Flatten a GIMP document into the format ``output``'s extension
    names, raising ``ValueError`` if it can't be.

    Runs GIMP 3's batch dialect, then GIMP 2's, which differ in their file
    procedures. Neither reports a failed script in its exit code, so the
    written file is what says it worked.
    """
    import subprocess

    from calkit.export import GIMP

    exe = _prepare(GIMP, source, output)
    src = os.path.abspath(source).replace("\\", "\\\\").replace('"', '\\"')
    dst = os.path.abspath(output).replace("\\", "\\\\").replace('"', '\\"')
    v3 = (
        f'(let* ((image (car (gimp-file-load RUN-NONINTERACTIVE "{src}"))))'
        "  (gimp-image-flatten image)"
        f'  (gimp-file-save RUN-NONINTERACTIVE image "{dst}" "{dst}")'
        "  (gimp-image-delete image)"
        "  (gimp-quit 0))"
    )
    v2 = (
        "(let* ((image (car (gimp-file-load RUN-NONINTERACTIVE "
        f'"{src}" "{src}")))'
        "       (drawable (car (gimp-image-flatten image))))"
        f'  (gimp-file-save RUN-NONINTERACTIVE image drawable "{dst}" '
        f'"{dst}")'
        "  (gimp-image-delete image)"
        "  (gimp-quit 0))"
    )
    detail = ""
    for cmd in [
        [exe, "-i", "--batch-interpreter=plug-in-script-fu-eval", "-b", v3],
        [exe, "-i", "-b", v2],
    ]:
        result = subprocess.run(cmd, capture_output=True, text=True)
        if os.path.isfile(output):
            return
        detail = (result.stderr or result.stdout or "").strip()
    raise ValueError(
        f"GIMP didn't export '{output}' from '{source}'"
        + (f": {detail.splitlines()[-1]}" if detail else "")
    )


def export_slides(
    source: str,
    outputs: list[tuple[list[int] | None, str]],
    dpi: int | None = None,
    trim: bool | None = None,
    env: str = "_system",
) -> None:
    """Export slides with the app ``env`` provides, raising ``ValueError``
    if they can't be.

    Each output is the slides it shows, numbered from 1 and counting hidden
    ones, or every slide for ``None``, and the file, in the format its
    extension names. A PNG shows one slide, and a PDF any number. Each is
    cropped to what's drawn on it unless ``trim`` is false, which it is by
    default for a PDF of several.
    """
    import json
    import re
    import shutil
    import subprocess
    import sys
    import tempfile
    from pathlib import Path

    import pypdfium2 as pdfium
    from PIL import ImageChops

    import calkit
    from calkit.export import LIBREOFFICE, get_slide_exporter
    from calkit.pptx import Presentation

    def settle(pdf_path: str) -> None:
        """Fix the dates and hashes that differ from run to run, keeping
        their lengths so the file's offsets still hold.
        """
        with open(pdf_path, "rb") as f:
            data = f.read()
        # The document info's dates are optional
        data = re.sub(
            rb"/(?:CreationDate|ModDate)\s*\([^)]*\)",
            lambda m: b" " * len(m[0]),
            data,
        )
        data = re.sub(
            rb"(?<=Date>)\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:[+-]\d\d:\d\d)?",
            lambda m: b"1970-01-01T00:00:00" + b"+00:00"[: len(m[0]) - 19],
            data,
        )
        data = re.sub(
            rb"/ID\s*\[[^\]]*\]",
            lambda m: re.sub(rb"[0-9A-Fa-f](?=[0-9A-Fa-f]*>)", b"0", m[0]),
            data,
        )
        data = re.sub(
            rb"(?<=/DocChecksum/)[0-9A-Fa-f]+",
            lambda m: b"0" * len(m[0]),
            data,
        )
        with open(pdf_path, "wb") as f:
            f.write(data)

    def export_pdfs(decks: list[str]) -> list[str]:
        """Export each deck's chosen slides to a PDF, a page each in order."""
        pdfs = [os.path.splitext(deck)[0] + ".pdf" for deck in decks]
        if exporter is LIBREOFFICE:
            # Hidden slides count, so numbers match PowerPoint's
            options = {
                "PageRange": {
                    "type": "string",
                    "value": ",".join(str(n) for n in numbers),
                },
                "ExportHiddenSlides": {"type": "boolean", "value": "true"},
            }
            # A profile of its own, since a LibreOffice already open would
            # take the job and exit without doing it
            profile = (
                "file:///tmp/calkit-libreoffice"
                if docker_env is not None
                else Path(work, "profile").as_uri()
            )
            cmd = (
                ["calkit", "xenv", "-n", docker_env, "--no-check", "--"]
                + ["soffice"]
                if docker_env is not None
                else [exe]
            )
            result = subprocess.run(
                cmd
                + [
                    f"-env:UserInstallation={profile}",
                    "--headless",
                    "--convert-to",
                    "pdf:impress_pdf_Export:" + json.dumps(options),
                    "--outdir",
                    work,
                ]
                + decks,
                capture_output=True,
                text=True,
            )
            detail = (result.stderr or result.stdout or "").strip()
        elif sys.platform == "darwin":

            def quote(path: str) -> str:
                path = os.path.abspath(path)
                return (
                    '"' + path.replace("\\", "\\\\").replace('"', '\\"') + '"'
                )

            # It quits after only if it wasn't open before
            lines = [
                'set wasRunning to application "Microsoft PowerPoint" '
                "is running",
                'tell application "Microsoft PowerPoint"',
            ]
            for deck, pdf in zip(decks, pdfs):
                lines += [
                    f"    open POSIX file {quote(deck)}",
                    "    set pres to active presentation",
                    f"    save pres in POSIX file {quote(pdf)} as save as PDF",
                    "    close pres saving no",
                ]
            lines += ["    if not wasRunning then quit", "end tell"]
            result = subprocess.run(
                ["osascript", "-e", "\n".join(lines)],
                capture_output=True,
                text=True,
            )
            detail = (result.stderr or result.stdout or "").strip()
        else:
            import pythoncom  # type: ignore[import-untyped]
            import win32com.client  # type: ignore[import-untyped]

            pythoncom.CoInitialize()
            try:
                win32com.client.GetActiveObject("PowerPoint.Application")
                was_running = True
            except Exception:
                was_running = False
            app = win32com.client.Dispatch("PowerPoint.Application")
            detail = ""
            try:
                for deck, pdf in zip(decks, pdfs):
                    pres = app.Presentations.Open(
                        os.path.abspath(deck),
                        ReadOnly=True,
                        Untitled=False,
                        WithWindow=False,
                    )
                    try:
                        # 32 is ppSaveAsPDF
                        pres.SaveAs(os.path.abspath(pdf), 32)
                    finally:
                        pres.Close()
            except Exception as e:
                detail = str(e)
            finally:
                if not was_running:
                    app.Quit()
        for pdf in pdfs:
            if not os.path.isfile(pdf):
                raise ValueError(
                    f"{exporter.app} didn't export slides from '{source}'"
                    + (f": {detail.splitlines()[-1]}" if detail else "")
                )
            if exporter is LIBREOFFICE:
                continue
            # PowerPoint exports every slide, so keep the ones asked for
            whole = pdfium.PdfDocument(pdf)
            chosen = pdfium.PdfDocument.new()
            try:
                chosen.import_pages(whole, [n - 1 for n in numbers])
                chosen.save(pdf + ".tmp")
            finally:
                chosen.close()
                whole.close()
            os.replace(pdf + ".tmp", pdf)
        return pdfs

    if not outputs:
        raise ValueError("Say what to export the slides to")
    for _, out in outputs:
        LIBREOFFICE.check(source, out)
    if not os.path.isfile(source):
        raise ValueError(f"'{source}' doesn't exist")
    # Which slides each shows
    pres = Presentation(source)
    every = list(range(1, len(pres.slides) + 1))
    shown: list[tuple[list[int], str]] = []
    for wanted, out in outputs:
        wanted = list(dict.fromkeys(wanted)) if wanted is not None else every
        for n in wanted:
            if n < 1:
                raise ValueError("Slides are numbered from 1")
            pres.slide(n)
        if len(wanted) != 1 and not out.lower().endswith(".pdf"):
            raise ValueError(
                f"'{out}' can show one slide, so say which, e.g., '3={out}'"
            )
        shown.append((wanted, out))
    numbers = sorted({n for wanted, _ in shown for n in wanted})
    trims = [
        trim if trim is not None else len(wanted) == 1 for wanted, _ in shown
    ]
    exporter, docker_env = get_slide_exporter(
        env, ck_info=None if env == "_system" else calkit.load_calkit_info()
    )
    found = exporter.find_executable() if docker_env is None else "soffice"
    if found is None:
        raise ValueError(
            f"Exporting '{source}' needs {exporter.app} installed"
        )
    exe: str = found
    for _, out in shown:
        os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
        # What was there is from before, so it can't pass for a new export
        if os.path.exists(out):
            os.remove(out)
    # Somewhere the app can read and write: in the project for a Docker
    # environment, which only sees the project, and in its own container
    # for PowerPoint on macOS, which is sandboxed
    if docker_env is not None:
        os.makedirs(".calkit", exist_ok=True)
        work = os.path.relpath(tempfile.mkdtemp(dir=".calkit", prefix="tmp-"))
    elif exporter is not LIBREOFFICE and sys.platform == "darwin":
        container = os.path.expanduser(
            "~/Library/Containers/com.microsoft.Powerpoint/Data"
        )
        os.makedirs(container, exist_ok=True)
        work = tempfile.mkdtemp(dir=container, prefix="calkit-")
    else:
        work = tempfile.mkdtemp(prefix="calkit-")
    try:
        # Unhidden, since PowerPoint leaves hidden slides out, and beside
        # it the same slides with nothing drawn on them, so what's drawn is
        # whatever differs
        decks = [os.path.join(work, "slides.pptx")]
        pres.show_hidden_slides()
        pres.save(decks[0])
        if any(trims):
            for n in numbers:
                pres.clear_slide(n)
            decks.append(os.path.join(work, "blank.pptx"))
            pres.save(decks[1])
        pdfs = export_pdfs(decks)
        pdf = pdfium.PdfDocument(pdfs[0])
        blank = pdfium.PdfDocument(pdfs[1]) if any(trims) else None
        try:
            # Each slide's page, its whole box, and what's drawn on it
            page_of = {n: i for i, n in enumerate(numbers)}
            boxes = {}
            crops = {}
            for n, i in page_of.items():
                page = pdf[i]
                boxes[n] = tuple(page.get_cropbox())
                crops[n] = boxes[n]
                if blank is None:
                    continue
                # Rendered finely enough to place the edge within a quarter
                # point
                scale = 4
                drawn = page.render(scale=scale).to_pil().convert("RGB")
                empty = blank[i].render(scale=scale).to_pil().convert("RGB")
                box = (
                    ImageChops.difference(drawn, empty)
                    .convert("L")
                    .point(lambda v: 255 if v > 16 else 0)
                    .getbbox()
                )
                if box is not None:
                    left, _, _, top = boxes[n]
                    crops[n] = (
                        left + box[0] / scale,
                        top - box[3] / scale,
                        left + box[2] / scale,
                        top - box[1] / scale,
                    )
            for (wanted, out), trimmed in zip(shown, trims):
                for n in wanted:
                    page = pdf[page_of[n]]
                    box = crops[n] if trimmed else boxes[n]
                    page.set_mediabox(*box)
                    page.set_cropbox(*box)
                if not out.lower().endswith(".pdf"):
                    page = pdf[page_of[wanted[0]]]
                    page.render(scale=(dpi or 300) / 72).to_pil().save(out)
                    continue
                # Made fresh, so it carries nothing of the app's own
                doc = pdfium.PdfDocument.new()
                try:
                    doc.import_pages(pdf, [page_of[n] for n in wanted])
                    doc.save(out)
                finally:
                    doc.close()
                settle(out)
        finally:
            pdf.close()
            if blank is not None:
                blank.close()
    finally:
        shutil.rmtree(work, ignore_errors=True)


@export_app.command(name="inkscape", help="Export a figure from an SVG.")
def export_inkscape(
    source: Annotated[str, typer.Argument(help="SVG to export from.")],
    output: Annotated[
        str,
        typer.Option(
            "--output", "-o", help="File to export to, e.g., a PNG or PDF."
        ),
    ],
    dpi: Annotated[
        int | None, typer.Option("--dpi", help="Resolution of a PNG.")
    ] = None,
) -> None:
    try:
        export_with_inkscape(source, output, dpi=dpi)
    except ValueError as e:
        raise_error(str(e))


@export_app.command(
    name="gimp", help="Export a flattened figure from an XCF file."
)
def export_gimp(
    source: Annotated[str, typer.Argument(help="XCF file to export from.")],
    output: Annotated[
        str,
        typer.Option(
            "--output", "-o", help="File to export to, e.g., a PNG or TIFF."
        ),
    ],
) -> None:
    try:
        export_with_gimp(source, output)
    except ValueError as e:
        raise_error(str(e))


@export_app.command(
    name="pptx",
    help="Export slides from a PowerPoint file to PDF or PNG.",
)
def export_pptx(
    source: Annotated[
        str, typer.Argument(help="PowerPoint file to export from.")
    ],
    outputs: Annotated[
        list[str],
        typer.Option(
            "--output",
            "-o",
            help=(
                "File to export to, after the slides it shows, e.g., "
                "'3=figures/setup.png' or '2,4-6=talk.pdf'; a PDF without "
                "them shows every slide."
            ),
        ),
    ],
    dpi: Annotated[
        int | None,
        typer.Option("--dpi", help="Resolution of a PNG (default 300)."),
    ] = None,
    trim: Annotated[
        bool | None,
        typer.Option(
            "--trim/--no-trim",
            help=(
                "Crop to what's drawn on each slide (default unless a PDF "
                "shows several)."
            ),
        ),
    ] = None,
    env: Annotated[
        str | None,
        typer.Option(
            "--env",
            "-e",
            help="Environment whose app exports them (default the system).",
        ),
    ] = None,
) -> None:
    import re

    parsed: list[tuple[list[int] | None, str]] = []
    for spec in outputs:
        m = re.fullmatch(r"([\d,\s-]+)=(.+)", spec)
        if m is None:
            parsed.append((None, spec))
            continue
        numbers = []
        for part in m[1].split(","):
            r = re.fullmatch(r"\s*(\d+)\s*(?:-\s*(\d+)\s*)?", part)
            if r is None:
                raise_error(f"'{m[1]}' should list slides, e.g., '2,4-6'")
            numbers += list(range(int(r[1]), int(r[2] or r[1]) + 1))
        parsed.append((numbers, m[2]))
    try:
        export_slides(source, parsed, dpi=dpi, trim=trim, env=env or "_system")
    except ValueError as e:
        raise_error(str(e))


@export_app.command(name="google")
def export_google(
    url: Annotated[
        str,
        typer.Argument(
            help="URL of the Google Slides presentation, drawing, document, "
            "or spreadsheet."
        ),
    ],
    outputs: Annotated[
        list[str],
        typer.Option(
            "--output",
            "-o",
            help="File to export to, by extension, e.g., a .pdf, .png, or "
            ".csv.",
        ),
    ] = [],
    figures: Annotated[
        list[str],
        typer.Option(
            "--figure",
            help=(
                "Project figure to put in first, replacing the images "
                "tagged with its path, or added to the first slide."
            ),
        ),
    ] = [],
    slides: Annotated[
        list[str],
        typer.Option(
            "--slide",
            help=(
                "Figure to export from a slide, as its path and the slide's "
                "ID, e.g., 'figures/setup.pdf=g2c3a1b9_0_12', cropped to "
                "what's drawn on it."
            ),
        ),
    ] = [],
    inputs: Annotated[
        list[str],
        typer.Option(
            "--input",
            help=(
                "Other input of the stage, e.g., a results file, whose "
                "values and tables the presentation may show."
            ),
        ),
    ] = [],
    edit_time_path: Annotated[
        str | None,
        typer.Option(
            "--edit-time-path",
            help="Where to record when it was last edited.",
        ),
    ] = None,
    components_path: Annotated[
        str | None,
        typer.Option(
            "--components-path",
            help="Where to record the figures, values, and tables it shows.",
        ),
    ] = None,
) -> None:
    """Export a Google Workspace file, e.g., a drawing, putting figures,
    values, and tables in a presentation first, and exporting figures from
    its slides.
    """
    import posixpath

    import calkit.google
    from calkit.cli.google import get_file_response

    exports: dict[str, bytes] = {}

    def ask_hub(kind: str, suffix: str, action: str, **kwargs: Any) -> Any:
        try:
            return get_file_response(kind, file_id, suffix, **kwargs)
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
        file_kind = calkit.google.get_file_kind(url)
        file_id = calkit.google.get_file_id(url)
        for p in outputs:
            calkit.google.get_export_mime_type(file_kind, p)
        if file_kind != "presentation" and (figures or slides or inputs):
            raise ValueError(
                "Only a presentation can show figures, values, or tables, "
                "or have figures exported from its slides"
            )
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
        ask_hub(
            "post",
            "/slide-tags",
            "tag the slides",
            json={"tags": slide_ids},
        )
    # Taken before exporting, since putting things in edited it, and so an
    # edit made while exporting is seen as one next time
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
