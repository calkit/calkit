"""Functionality for working with Google, e.g., Docs, Sheets, Slides,
Drawings.

The hub makes these calls with each user's Google token, so the token
never leaves it; this machine goes through the hub.
"""

from __future__ import annotations

import html
import json
import os
import posixpath
import re
import time
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, NamedTuple, get_args

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from calkit.latex import Entry

import typer

import calkit
from calkit.presentations import (
    TABLE_KINDS,
    TEXT_KINDS,
    ComponentKind,
    ProjectRef,
    get_component,
    get_figure_tag,
    get_project_ref,
    parse_tag,
)

DRIVE_API_URL = "https://www.googleapis.com/drive/v3/files"
# Without this, Drive says a file in a shared drive doesn't exist
SHARED_DRIVE_PARAMS = {"supportsAllDrives": "true"}
SLIDES_API_URL = "https://slides.googleapis.com/v1/presentations"
DOCS_API_URL = "https://docs.googleapis.com/v1/documents"
# How much of what a comment was on to show
MAX_QUOTE_CHARS = 100
# The kinds of edits syncing a document makes, and so the only ones the hub
# makes for someone through another collaborator's Google account
DOCUMENT_EDITS = {
    "insertText",
    "deleteContentRange",
    "updateTextStyle",
    "updateParagraphStyle",
    "createParagraphBullets",
    "deleteParagraphBullets",
    "insertTableRow",
    "deleteTableRow",
    "insertInlineImage",
    "replaceImage",
}


class FileKind(NamedTuple):
    app: str
    mime_type: str
    # The part of its URL before '/d/' and its ID
    url_part: str
    # What it can be exported to, by extension
    export_mime_types: dict[str, str]
    # The kind of stage that exports it
    stage_kind: str


FILE_KINDS = {
    "presentation": FileKind(
        app="Google Slides",
        mime_type="application/vnd.google-apps.presentation",
        url_part="presentation",
        stage_kind="google-slides-export",
        export_mime_types={
            ".pdf": "application/pdf",
            ".pptx": (
                "application/vnd.openxmlformats-officedocument."
                "presentationml.presentation"
            ),
        },
    ),
    "drawing": FileKind(
        app="Google Drawings",
        mime_type="application/vnd.google-apps.drawing",
        url_part="drawings",
        stage_kind="google-drawings-export",
        export_mime_types={
            ".pdf": "application/pdf",
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".svg": "image/svg+xml",
        },
    ),
    "document": FileKind(
        app="Google Docs",
        mime_type="application/vnd.google-apps.document",
        url_part="document",
        stage_kind="google-docs-export",
        export_mime_types={
            ".pdf": "application/pdf",
            ".docx": (
                "application/vnd.openxmlformats-officedocument."
                "wordprocessingml.document"
            ),
            ".md": "text/markdown",
            ".txt": "text/plain",
        },
    ),
    "spreadsheet": FileKind(
        app="Google Sheets",
        mime_type="application/vnd.google-apps.spreadsheet",
        url_part="spreadsheets",
        stage_kind="google-sheets-export",
        export_mime_types={
            ".xlsx": (
                "application/vnd.openxmlformats-officedocument."
                "spreadsheetml.sheet"
            ),
            ".pdf": "application/pdf",
            ".csv": "text/csv",
            ".tsv": "text/tab-separated-values",
        },
    ),
}
APPS = "Google Slides, Drawings, Docs, or Sheets"
# Each file kind's export stage kind, e.g., 'google-drawings-export'
STAGE_KINDS = tuple(k.stage_kind for k in FILE_KINDS.values())
# The option a figure in LaTeX, Quarto, or MyST names its source with, by
# file kind, e.g., google-slides=<URL>, which names the app rather than the
# stage, since the option describes the figure
FIGURE_OPTIONS = {
    k.stage_kind.removesuffix("-export"): name
    for name, k in FILE_KINDS.items()
}
# The option naming one slide, as Google's URLs do, e.g., '#slide=id.<ID>'
SLIDE_OPTION = "slide"
# The option naming a figure's export stage, as the pipeline calls it,
# which goes after its document's stage name, e.g., 'paper/<name>', as for
# a Markdown file's; not 'name', a figure's label in Quarto and MyST
NAME_OPTION = "stage-name"
# How long an export waits for Google to say when Calkit's own edits to a
# presentation happened
EDIT_WAIT_SECONDS = 10
# What Slides and Docs can show
FIGURE_MIME_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
}
# What a slide can be exported to as a figure
SLIDE_EXPORT_FORMATS = {".pdf": "pdf", ".png": "png"}
EMU_PER_POINT = 12700
CONNECT_ADVICE = (
    "Connect Google Drive in your Calkit account settings, under "
    "Connected accounts."
)
NOT_FOUND_ADVICE = (
    "Calkit can only open files it created, or ones selected for it in "
    "Calkit's Google file picker."
)
BLOCKED_ADVICE = (
    "If it's already selected, check that the Google account connected to "
    "Calkit can open it. Its owner's organization may also block Calkit."
)


class GoogleError(RuntimeError):
    """A request Google refused, with the HTTP status it gave."""

    def __init__(self, message: str, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


def _match_url(url: str) -> re.Match | None:
    """Match a Google Workspace file's URL, including one with an account
    number, e.g., '.../document/u/1/d/<id>/edit', from someone signed in to
    more than one, raising for a published copy's, which isn't the file.
    """
    parts = "|".join(re.escape(k.url_part) for k in FILE_KINDS.values())
    match = re.match(
        rf"(?:https?://)?docs\.google\.com/(?P<part>{parts})/(?:u/\d+/)?"
        r"d/(?P<id>[A-Za-z0-9_-]+)",
        url.strip(),
    )
    # Published to the web, i.e., '.../d/e/2PACX-.../pub'
    if match is not None and match.group("id") == "e":
        raise ValueError(
            f"{url} is a published copy, not the file; use the file's own "
            "link, e.g., from Share > Copy link"
        )
    return match


def get_file_id(url: str) -> str:
    """The ID of a Google Workspace file, from its URL or the ID itself."""
    match = _match_url(url)
    if match is not None:
        return str(match.group("id"))
    if re.fullmatch(r"[A-Za-z0-9_-]{20,}", url.strip()):
        return url.strip()
    raise ValueError(f"Not a {APPS} URL: {url}")


def get_file_kind(url: str) -> str:
    """The kind of Google Workspace file a URL is for, e.g., 'drawing'."""
    match = _match_url(url)
    if match is not None:
        for name, kind in FILE_KINDS.items():
            if kind.url_part == match.group("part"):
                return name
    raise ValueError(f"Not a {APPS} URL: {url}")


def get_file_url(kind: str, file_id: str) -> str:
    return (
        f"https://docs.google.com/{FILE_KINDS[kind].url_part}/d/{file_id}/edit"
    )


def get_export_mime_type(kind: str, path: str) -> str:
    """What a Google Workspace file of ``kind`` is exported as to ``path``,
    from its extension.
    """
    file_kind = FILE_KINDS[kind]
    ext = posixpath.splitext(path)[1].lower()
    if ext not in file_kind.export_mime_types:
        raise ValueError(
            f"{file_kind.app} can't export {path}; outputs must be "
            + ", ".join(file_kind.export_mime_types)
        )
    return file_kind.export_mime_types[ext]


def get_sync_path(file_id: str) -> str:
    """Where what a synced file and its copy in Google last had in common is
    recorded.
    """
    return f".calkit/google/syncs/{file_id}.json"


def get_edit_time_path(file_id: str) -> str:
    """Where the time a file was last edited is recorded, relative to the
    project, which a stage exporting it depends on.
    """
    return f".calkit/google/{file_id}.json"


def get_components_path(presentation_id: str) -> str:
    """Where the figures, values, and tables a presentation shows are
    recorded, relative to the project.
    """
    return f".calkit/google/{presentation_id}-components.json"


def write_components(path: str, components: list[dict]) -> None:
    """Record the figures, values, and tables a presentation shows, as
    ``Client.get_components`` found them, by slide and place on it.
    """
    keep = ["kind", "path", "key", "format", "slide_id", "element_id"]
    content = (
        json.dumps([{k: c.get(k) for k in keep} for c in components], indent=2)
        + "\n"
    )
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w") as f:
        f.write(content)


def write_edit_time(path: str, modified_time: str) -> bool:
    """Record when a file was last edited, returning whether that changed."""
    content = json.dumps({"modified_time": modified_time}, indent=2) + "\n"
    if os.path.isfile(path):
        with open(path) as f:
            if f.read() == content:
                return False
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w") as f:
        f.write(content)
    return True


def get_default_stage_name(path: str) -> str:
    """The name of the stage exporting a file to ``path``, unless another is
    given, e.g., 'export-poster' for 'poster/poster.pdf'.
    """
    return "export-" + posixpath.splitext(posixpath.basename(path))[0]


def add_file(
    ck_info: dict,
    info: dict,
    outputs: list[str],
    stage_name: str | None = None,
    figures: list[str] = [],
    presentation_kind: str | None = None,
    comments: bool = False,
) -> str:
    """Add the stage exporting a Google Workspace file to ``outputs`` to a
    project's ``ck_info``, given what the hub says about it, e.g., its URL,
    and return the stage's name.

    A presentation's PDFs are added as presentations, and a drawing's
    exports as figures. ``figures`` are put in a presentation, so must be
    images Slides can show. A document's Markdown is kept in Git, with its
    comments if ``comments``.

    Raises ``ValueError`` if it can't be added, e.g., if something is
    already at one of ``outputs``.
    """
    from pydantic import ValidationError

    from calkit.models.pipeline import GOOGLE_EXPORT_STAGES, Pipeline
    from calkit.pipeline import get_stage_for_output

    kind = info["kind"]
    if presentation_kind is not None and presentation_kind not in [
        "slides",
        "poster",
    ]:
        raise ValueError(
            "Presentation kind must be either 'slides' or 'poster'"
        )
    if not outputs:
        raise ValueError("Give at least one file to export it to")
    if stage_name is None:
        stage_name = get_default_stage_name(outputs[0])
    for figure in figures:
        get_figure_mime_type(figure)
    try:
        spec: dict[str, Any] = {
            "url": info["url"],
            "inputs": figures,
            "outputs": outputs,
        }
        if kind == "document":
            spec["outputs"] = [
                {"path": out, "storage": "git"}
                if out.lower().endswith(".md")
                else out
                for out in outputs
            ]
            if comments and any(o.lower().endswith(".md") for o in outputs):
                spec["comments"] = True
        stage = GOOGLE_EXPORT_STAGES[kind].model_validate(spec)
    except Exception as e:
        raise ValueError(f"Invalid stage specification: {e}")
    stages = ck_info.setdefault("pipeline", {}).setdefault("stages", {})
    if stage_name in stages:
        raise ValueError(f"Stage '{stage_name}' already exists")
    for out in outputs:
        other = get_stage_for_output(out, ck_info)
        if other is not None:
            raise ValueError(f"{out} is already an output of stage '{other}'")
    # Only one stage may export a presentation whole
    google_stages = {
        name: s
        for name, s in stages.items()
        if isinstance(s, dict) and s.get("kind") == stage.kind
    }
    try:
        Pipeline.model_validate(
            {"stages": google_stages | {stage_name: stage.to_ck_dict()}}
        )
    except ValidationError as e:
        raise ValueError(
            e.errors()[0]["msg"].removeprefix("Value error, ")
        ) from None
    if kind == "presentation":
        presentations = ck_info.get("presentations") or []
        for out in outputs:
            if not out.lower().endswith(".pdf"):
                continue
            if any(p.get("path") == out for p in presentations):
                raise ValueError(f"Presentation at path {out} already exists")
            presentation = {"path": out}
            if info.get("title"):
                presentation["title"] = info["title"]
            if presentation_kind is not None:
                presentation["kind"] = presentation_kind
            presentations = presentations + [presentation]
        ck_info["presentations"] = presentations
    elif kind == "drawing":
        existing = ck_info.get("figures") or []
        added = [
            {"path": out, "title": info.get("title") or out}
            for out in outputs
            if not any(f.get("path") == out for f in existing)
        ]
        ck_info["figures"] = existing + added
    stages[stage_name] = stage.to_ck_dict()
    return stage_name


def add_slides_presentation(
    ck_info: dict,
    info: dict,
    path: str,
    kind: str | None = None,
    stage_name: str | None = None,
    figures: list[str] = [],
    pptx: bool = True,
) -> None:
    """Add a Google Slides presentation to a project's ``ck_info``, with the
    stage that exports it to ``path``, a PDF, and a PowerPoint copy next to
    it unless ``pptx`` is false.

    Raises ``ValueError`` if it can't be added, e.g., if something is
    already at ``path``.
    """
    if not path.lower().endswith(".pdf"):
        raise ValueError(
            f"The exported presentation must be a PDF, not {path}"
        )
    outputs = [path]
    if pptx:
        outputs.append(path[:-4] + ".pptx")
    add_file(
        ck_info,
        info,
        outputs,
        stage_name=stage_name,
        figures=figures,
        presentation_kind=kind,
    )


def get_slide_tag(path: str) -> str:
    """What a slide's speaker notes say to name the figure it's exported
    to, e.g., 'calkit:figures/rates.png'.
    """
    return "calkit:" + posixpath.normpath(path.replace("\\", "/"))


def get_figure_mime_type(path: str, kind: str = "presentation") -> str:
    ext = posixpath.splitext(path)[1].lower()
    if ext not in FIGURE_MIME_TYPES:
        raise ValueError(
            f"{FILE_KINDS[kind].app} can't show {path}; figures in a {kind} "
            "must be PNG, JPEG, or GIF"
        )
    return FIGURE_MIME_TYPES[ext]


def get_slide_id(url: str) -> str | None:
    """The ID of the slide a presentation URL shows, e.g., 'g2c3a1b9_0_12'
    for one ending '#slide=id.g2c3a1b9_0_12'.
    """
    match = re.search(r"[#&?]slide=id\.([A-Za-z0-9_-]+)", url)
    return match.group(1) if match is not None else None


def get_slide_export_format(path: str) -> str:
    """What a slide is exported to a figure as, from the figure's path."""
    ext = posixpath.splitext(path)[1].lower()
    if ext not in SLIDE_EXPORT_FORMATS:
        raise ValueError(
            f"A slide can't be exported to {path}; figures from slides must "
            "be .pdf or .png"
        )
    return SLIDE_EXPORT_FORMATS[ext]


class FigureError(ValueError):
    """What's wrong with a figure a document shows from a Google file, at
    its line of its document, if known, which the message starts with.
    """

    def __init__(
        self, message: str, line: int = 0, document: str = ""
    ) -> None:
        super().__init__(
            f"{document}, line {line}: {message}" if document else message
        )
        self.line = line


@dataclass(frozen=True)
class Figure:
    """A file a document shows that's exported from a Google file."""

    url: str
    # Relative to the project
    path: str
    slide: str | None = None
    # 'git', 'dvc', or None to leave it untracked
    storage: str | None = "git"
    # What its export stage is named, if not for its first figure
    name: str | None = None
    line: int = 0
    # The file it's written in, relative to the project, for errors, unless
    # whatever reads it says where itself, as Markdown does
    document: str = ""

    @property
    def slide_id(self) -> str | None:
        """The slide it shows, from its ``slide``, with or without the
        'id.' a URL has before it, or else its URL.
        """
        return (self.slide or "").strip().removeprefix("id.") or get_slide_id(
            self.url
        )


@dataclass
class FigureExport:
    """A Google file documents show figures exported from, which a stage
    exports.
    """

    name: str
    # The kind of stage exporting it, e.g., 'google-drawings-export'
    kind: str
    url: str
    # Each figure, by its path in the project, and where it's stored
    outputs: list[dict[str, str | None]]
    line: int = 0
    document: str = ""

    @property
    def stage(self) -> dict:
        return {
            "kind": self.kind,
            "url": self.url,
            "outputs": [dict(o) for o in self.outputs],
        }


# The figures found in documents, with when each file read for them last
# changed, since project info is expanded several times a run
_FIGURES_CACHE: dict[
    tuple, tuple[dict[str, tuple[int, int, int] | None], list[Figure]]
] = {}


def get_cached_figures(
    key: tuple, find: Callable[[Callable[[str], None]], list[Figure]]
) -> list[Figure]:
    """The figures ``find`` returns, which calls what it's given with the
    path of each file it reads, or those it returned last time for ``key``
    if none of those files has changed since.
    """

    def get_stamp(path: str) -> tuple[int, int, int] | None:
        try:
            stat = os.stat(path)
        except OSError:
            return None
        return (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)

    cached = _FIGURES_CACHE.get(key)
    if cached is not None and all(
        get_stamp(path) == stamp for path, stamp in cached[0].items()
    ):
        return cached[1]
    stamps: dict[str, tuple[int, int, int] | None] = {}

    def record(path: str) -> None:
        stamps.setdefault(path, get_stamp(path))

    figures = find(record)
    # A file changed within its timestamps' granularity, e.g., up to 2 s
    # on FAT, can change again without them changing, so, as for Git's
    # index, what's found in it isn't cached until it's older than that
    racy_after_ns = time.time_ns() - 2_000_000_000
    if any(s is not None and s[0] > racy_after_ns for s in stamps.values()):
        _FIGURES_CACHE.pop(key, None)
    else:
        _FIGURES_CACHE[key] = (stamps, figures)
    return figures


def get_figure(
    path: str, options: dict[str, str], line: int = 0, document: str = ""
) -> Figure | None:
    """The Google file a figure in LaTeX, Quarto, or MyST is exported from,
    by the option naming its app, e.g., ``google-slides=<URL>``, with
    ``slide=<ID>`` for one slide and ``stage-name=<name>`` to name its
    export stage, or None if it has none.
    """

    def fail(message: str) -> FigureError:
        return FigureError(message, line, document)

    given = [o for o in FIGURE_OPTIONS if options.get(o)]
    if not given:
        if options.get(SLIDE_OPTION):
            raise fail(
                f"{path} has a slide but not its presentation; give it with "
                "google-slides=<URL>"
            )
        return None
    if len(given) > 1:
        raise fail(f"{path} is given more than one source: {', '.join(given)}")
    # Which a document's tool may otherwise find, e.g., TeX
    if not posixpath.splitext(path)[1]:
        raise fail(
            f"{path} needs its extension, e.g., .png, which says what it's "
            "exported as"
        )
    option = given[0]
    url = str(options[option]).strip()
    try:
        kind = get_file_kind(url)
    except ValueError as e:
        raise fail(str(e))
    if kind != FIGURE_OPTIONS[option]:
        right = next(o for o, k in FIGURE_OPTIONS.items() if k == kind)
        raise fail(
            f"{url} is a {FILE_KINDS[kind].app} URL, so give it with {right}="
        )
    slide = str(options.get(SLIDE_OPTION) or "").strip() or None
    if slide is not None and kind != "presentation":
        raise fail(f"Only a presentation has slides, not {url}")
    return Figure(
        url=url,
        path=path,
        slide=slide,
        name=str(options.get(NAME_OPTION) or "").strip() or None,
        line=line,
        document=document,
    )


def get_figure_exports(figures: list[Figure]) -> dict[str, FigureExport]:
    """Group the figures documents show by the Google file they're exported
    from, each exported by a stage named for its first figure unless given
    a name.

    A figure from a presentation open at a slide, by its URL, e.g.,
    ``.../edit#slide=id.g2c3a1b9_0_12``, or its ``slide``, is that slide
    alone. Raises a ``FigureError`` for the first that can't be exported.
    """
    by_id: dict[str, FigureExport] = {}
    # The files whose stage a figure names, rather than its first figure
    named = set()
    for figure in figures:

        def fail(message: str) -> FigureError:
            return FigureError(message, figure.line, figure.document)

        def check_name(name: str) -> str:
            # It names a stage, so a single safe path segment
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
                raise fail(
                    f"Name '{name}' is not valid; names may only contain "
                    "letters, digits, '.', '_' and '-', and must start with "
                    "a letter or digit"
                )
            return name

        try:
            kind = get_file_kind(figure.url)
            file_id = get_file_id(figure.url)
        except ValueError as e:
            raise fail(str(e))
        path = figure.path
        out_path = posixpath.normpath(path)
        if (
            "://" in path
            or path.startswith("/")
            or out_path == ".."
            or out_path.startswith("../")
        ):
            raise fail(f"The figure must be a file in the project, not {path}")
        slide = figure.slide_id if kind == "presentation" else None
        try:
            if slide is not None:
                get_slide_export_format(out_path)
            else:
                get_export_mime_type(kind, out_path)
        except ValueError as e:
            raise fail(str(e))
        if figure.storage not in ("git", "dvc", None):
            raise fail(
                "A figure's storage is 'git', 'dvc', or 'none', not "
                f"{figure.storage!r}"
            )
        output: dict[str, str | None] = {
            "path": out_path,
            "storage": figure.storage,
        }
        if slide is not None:
            output["slide"] = slide
        # One figure can't come from two places
        for other_id, other in by_id.items():
            for existing in other.outputs:
                if existing["path"] != out_path:
                    continue
                if other_id != file_id or existing.get("slide") != slide:
                    raise fail(f"{path} is shown with two different sources")
        export = by_id.get(file_id)
        if export is not None:
            if out_path not in [o["path"] for o in export.outputs]:
                export.outputs.append(output)
            if figure.name is not None:
                if file_id in named and export.name != figure.name:
                    raise fail(
                        f"Its export stage is named both '{export.name}' "
                        f"and '{figure.name}'"
                    )
                export.name = check_name(figure.name)
                named.add(file_id)
            continue
        name = figure.name
        if name is not None:
            named.add(file_id)
        else:
            # From its file's name, without what a stage's name can't have
            # or start with
            stem = posixpath.splitext(posixpath.basename(out_path))[0]
            name = re.sub(r"[^A-Za-z0-9._-]+", "-", stem)
            name = re.sub(r"^[^A-Za-z0-9]+", "", name).rstrip("-.") or "figure"
        by_id[file_id] = FigureExport(
            name=check_name(name),
            kind=FILE_KINDS[kind].stage_kind,
            url=get_file_url(kind, file_id),
            outputs=[output],
            line=figure.line,
            document=figure.document,
        )
    exports: dict[str, FigureExport] = {}
    for export in by_id.values():
        if export.name in exports:
            # Markdown's directive names it with name
            option = NAME_OPTION if export.document else "name"
            raise FigureError(
                f"Two Google files' figures are both named '{export.name}'; "
                f"give one a different name, e.g., {option}={export.name}-2",
                export.line,
                export.document,
            )
        exports[export.name] = export
    return exports


def get_figure_stages(
    ck_info: dict, wdir: str | None = None
) -> dict[str, dict]:
    """The stages exporting the figures LaTeX, Quarto, and MyST stages'
    documents show from Google files, by name, e.g., 'paper/setup' for one
    the 'paper' stage shows.

    A figure several documents show is exported by the first's stage, which
    is frozen only if they all are, and always runs if any does. One another
    stage already exports from the same source, e.g., one a Markdown file
    shows too, is left to that stage.
    """
    from pydantic import ValidationError

    import calkit.markdown
    from calkit.models.pipeline import LatexStage, MystStage, QuartoStage

    classes: dict[str, type[LatexStage | QuartoStage | MystStage]] = {
        "latex": LatexStage,
        "quarto": QuartoStage,
        "myst": MystStage,
    }
    stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    if not isinstance(stages, dict) or not any(
        isinstance(cfg, dict) and cfg.get("kind") in classes
        for cfg in stages.values()
    ):
        return {}
    # Each figure's stage and source, so one shown by several documents is
    # exported once, which each depends on, starting with those the
    # pipeline's own stages and Markdown files' export
    exported: dict[str, tuple[str, str | None, str | None]] = {}
    exporting = dict(stages)
    try:
        exporting |= calkit.markdown.get_image_source_stages(
            ck_info, wdir=wdir
        )
        results = calkit.markdown.results_by_name(ck_info)
    except (ValueError, OSError):
        # Reported when the Markdown is expanded
        results = None
    for name, cfg in exporting.items():
        if not isinstance(cfg, dict):
            continue
        # What any other kind of stage makes isn't a Google file's to export
        file_id = None
        if cfg.get("kind") in STAGE_KINDS:
            try:
                file_id = get_file_id(str(cfg.get("url")))
            except ValueError:
                continue
        outputs = cfg.get("outputs")
        for output in outputs if isinstance(outputs, list) else []:
            path = output.get("path") if isinstance(output, dict) else output
            slide = output.get("slide") if isinstance(output, dict) else None
            if isinstance(path, str):
                exported.setdefault(
                    posixpath.normpath(path), (name, file_id, slide)
                )
    # The documents' stages showing each figure, and each one's exports
    shown_by: dict[str, list[str]] = {}
    stage_exports: dict[str, list[FigureExport]] = {}
    for stage_name, cfg in stages.items():
        if not isinstance(cfg, dict) or cfg.get("kind") not in classes:
            continue
        try:
            stage = classes[cfg["kind"]].model_validate(
                cfg | {"name": stage_name}
            )
        except ValidationError:
            # Reported when the pipeline is
            continue
        figures = []
        try:
            for figure in stage.get_google_figures(wdir, results=results):
                path = posixpath.normpath(figure.path)
                source = (get_file_id(figure.url), figure.slide_id)
                shown_by.setdefault(path, []).append(stage_name)
                if path not in exported:
                    exported[path] = (stage_name, *source)
                elif exported[path][1] is None:
                    raise FigureError(
                        f"{figure.path} is also made by stage "
                        f"'{exported[path][0]}'",
                        figure.line,
                        figure.document,
                    )
                elif exported[path][1:] != source:
                    raise FigureError(
                        f"{figure.path} is shown with a different source by "
                        f"stage '{exported[path][0]}'",
                        figure.line,
                        figure.document,
                    )
                if exported[path][0] == stage_name:
                    figures.append(figure)
            stage_exports[stage_name] = list(
                get_figure_exports(figures).values()
            )
        except ValueError as e:
            raise ValueError(f"Stage '{stage_name}': {e}")
    out = {}
    for stage_name, exports in stage_exports.items():
        for export in exports:
            sub = export.stage
            showing = [
                stages[name]
                for output in export.outputs
                for name in shown_by[str(output["path"])]
            ]
            if all(cfg.get("frozen") for cfg in showing):
                sub["frozen"] = True
            if any(cfg.get("always_run") for cfg in showing):
                sub["always_run"] = True
            out[
                stage_name + calkit.markdown.STAGE_NAME_SEPARATOR + export.name
            ] = sub
    return out


def get_document_stages(
    ck_info: dict, wdir: str | None = None
) -> dict[str, dict]:
    """Every stage documents make to export what they show from Google
    files, by name, found without writing anything, e.g., to check their
    sources for edits.
    """
    import calkit.markdown

    return calkit.markdown.get_image_source_stages(
        ck_info, wdir=wdir
    ) | get_figure_stages(ck_info, wdir=wdir)


def get_export_stage_name(
    ck_info: dict, file_id: str, title: str | None
) -> str:
    """The stage that exports a Google Workspace file: the one already
    exporting it, if there is one, or else a new name from its title.
    """
    stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    for name, stage in stages.items():
        if (
            isinstance(stage, dict)
            and stage.get("kind") in STAGE_KINDS
            and get_file_id(stage.get("url", "")) == file_id
        ):
            return str(name)
    slug = re.sub(r"[^a-z0-9]+", "-", (title or "").lower()).strip("-")
    return f"export-{slug or 'google'}"


def add_slide_figure(
    ck_info: dict,
    info: dict,
    slide_id: str,
    path: str,
    stage_name: str,
) -> None:
    """Have ``stage_name`` export a slide to the figure at ``path``, adding
    the stage if it doesn't exist yet, given what the hub says about the
    presentation, e.g., its URL.

    Raises ``ValueError`` if it can't, e.g., if another stage already makes
    the figure.
    """
    from calkit.models.pipeline import GoogleSlidesExportStage
    from calkit.pipeline import get_stage_for_output

    get_slide_export_format(path)
    stages = ck_info.setdefault("pipeline", {}).setdefault("stages", {})
    stage = dict(stages.get(stage_name) or {})
    if stage and (
        stage.get("kind") != "google-slides-export"
        or get_file_id(stage.get("url", "")) != info["id"]
    ):
        raise ValueError(
            f"Stage '{stage_name}' doesn't export this presentation"
        )
    # However another stage writes it, e.g., from its wdir
    other = get_stage_for_output(
        path,
        {
            "pipeline": {
                "stages": {n: s for n, s in stages.items() if n != stage_name}
            }
        },
    )
    if other is not None:
        raise ValueError(f"Stage '{other}' already makes {path}")
    if not stage:
        stage = {"kind": "google-slides-export", "url": info["url"]}
    outputs = [
        o
        for o in stage.get("outputs") or []
        if (o if isinstance(o, str) else o.get("path")) != path
    ]
    stage["outputs"] = outputs + [{"path": path, "slide": slide_id}]
    try:
        GoogleSlidesExportStage.model_validate(stage)
    except Exception as e:
        raise ValueError(f"Invalid stage specification: {e}")
    stages[stage_name] = stage


def get_slide_export(
    deck_pdf: bytes,
    index: int,
    bounds: list[float],
    page_size: list[float],
    path: str,
    dpi: int = 300,
    margin: float = 4.0,
) -> bytes:
    """A figure made from one page of a presentation's PDF, cropped to what's
    drawn on it, as a PDF or PNG, depending on ``path``.

    ``bounds`` are what's drawn on the slide, in points from its top left,
    as ``get_slides`` gives them, and ``page_size`` is the slide's size.
    ``margin``, in points, keeps outlines, which straddle a shape's edge,
    from being cut in half.
    """
    import io

    import pypdfium2 as pdfium

    fmt = get_slide_export_format(path)
    src = pdfium.PdfDocument(deck_pdf)
    page = src[index]
    width, height = page.get_size()
    # The PDF's points should be the slide's, but are scaled to be sure
    sx, sy = width / page_size[0], height / page_size[1]
    left = max(bounds[0] * sx - margin, 0)
    right = min(bounds[2] * sx + margin, width)
    bottom = max(height - bounds[3] * sy - margin, 0)
    top = min(height - bounds[1] * sy + margin, height)
    buf = io.BytesIO()
    try:
        if fmt == "pdf":
            out = pdfium.PdfDocument.new()
            try:
                out.import_pages(src, [index])
                out_page = out[0]
                out_page.set_mediabox(left, bottom, right, top)
                out_page.set_cropbox(left, bottom, right, top)
                out.save(buf)
            finally:
                out.close()
            # pdfium gives each save a random ID, and its creation time, so
            # the same slide would export to a new file every time. The ID
            # is in the trailer, after every offset the file records, and
            # only encrypted PDFs need one. The time is before some, so it's
            # replaced with one as long.
            data = re.sub(
                rb"(/CreationDate\(D:)\d{14}",
                rb"\g<1>20000101000000",
                buf.getvalue(),
            )
            at = data.rfind(b"trailer")
            return data[:at] + re.sub(
                rb"/ID\s*\[\s*<[0-9A-Fa-f]*>\s*<[0-9A-Fa-f]*>\s*\]",
                b"",
                data[at:],
            )
        else:
            bitmap = page.render(
                scale=dpi / 72,
                crop=(left, bottom, width - right, height - top),
            )
            bitmap.to_pil().save(buf, format="PNG")
    finally:
        src.close()
    return buf.getvalue()


def is_same_export(old: bytes, new: bytes, path: str) -> bool:
    """Whether two exports of a file differ only in what an export
    stamps on its own, e.g., the date, so keeping the old file avoids
    rerunning everything downstream of it.

    Anything that can't be read is taken as changed.
    """
    import io
    import zipfile

    def get_pdf_content(data: bytes) -> bytes:
        for pattern in [
            # Info dictionary dates, as literal or hex strings
            rb"/(CreationDate|ModDate)\s*(\([^)]*\)|<[0-9A-Fa-f]*>)",
            # The trailer ID, which is usually derived from the date
            rb"/ID\s*\[\s*<[0-9A-Fa-f]*>\s*<[0-9A-Fa-f]*>\s*\]",
            # XMP metadata, when it isn't compressed
            rb"<(xmp:CreateDate|xmp:ModifyDate|xmp:MetadataDate|"
            rb"xmpMM:DocumentID|xmpMM:InstanceID)>[^<]*</\1>",
        ]:
            data = re.sub(pattern, b"", data)
        return data

    def get_zip_content(data: bytes) -> dict[str, bytes] | None:
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                content = {name: z.read(name) for name in z.namelist()}
        except (zipfile.BadZipFile, KeyError):
            return None
        # Its creation and modification times, but not, e.g., its title
        if "docProps/core.xml" in content:
            content["docProps/core.xml"] = re.sub(
                rb"<(dcterms:created|dcterms:modified)\b[^>]*>[^<]*</\1>",
                b"",
                content["docProps/core.xml"],
            )
        return content

    if old == new:
        return True
    ext = posixpath.splitext(path)[1].lower()
    if ext == ".pdf":
        return get_pdf_content(old) == get_pdf_content(new)
    if ext in (".pptx", ".docx", ".xlsx"):
        old_content = get_zip_content(old)
        return old_content is not None and old_content == get_zip_content(new)
    return False


def add_detached_comments(
    markdown: str, comments: list[dict] | None, known: str = ""
) -> str:
    """Add a document's open comment threads that aren't in ``markdown``,
    since the text they were on is gone, which Google leaves out of what it
    exports. They go at the top, with a detached highlight, which has the text
    they were on, if that's known.

    ``comments`` are what ``Client.get_comments`` returns, or None if they
    couldn't be read, in which case those in ``known``, the file the document
    is synced with, are kept as they are. One that was in it before it was
    detached keeps its ID.
    """
    import hashlib
    from datetime import datetime

    from calkit.latex import Entry, TexComment, parse_comments, word_date

    def get_chars(text: str) -> str:
        # Google's exports say who it's assigned to in the text
        text = re.sub(r"\s*\bAssigned to \S+\s*$", "", text)
        return re.sub(r"[\W_]", "", text)

    def is_same(entry: Entry, comment: dict) -> bool:
        # Either is enough if they were made at the same time, since Google
        # could write names or, e.g., mentions differently in the two, and
        # taking all of them to be detached would be worse than missing one
        if entry.author != comment["author"] and get_chars(
            entry.text
        ) != get_chars(comment["text"]):
            return False
        try:
            times = [
                datetime.strptime(date or "", "%Y-%m-%d %H:%M")
                for date in (entry.date, word_date(comment["created"]))
            ]
        except ValueError:
            return get_chars(entry.text) == get_chars(comment["text"])
        # Which can be rounded differently too
        return abs((times[0] - times[1]).total_seconds()) <= 60

    in_file = parse_comments(known.split("\n"), "x.md")
    exported = parse_comments(markdown.split("\n"), "x.md")
    if comments is None:
        ids = {tc.id for tc in exported}
        threads = [tc for tc in in_file if tc.detached and tc.id not in ids]
    else:
        threads = []
        for comment in comments:
            if comment["resolved"] or any(
                is_same(tc.entries[0], comment) for tc in exported
            ):
                continue
            old = next(
                (tc for tc in in_file if is_same(tc.entries[0], comment)), None
            )
            id_ = hashlib.sha256(comment["id"].encode()).hexdigest()[:8]
            text = comment.get("quoted")
            if old is not None:
                id_ = old.id or id_
                text = old.highlight or text
            if text and len(text) > MAX_QUOTE_CHARS:
                text = text[: MAX_QUOTE_CHARS - 3].rstrip() + "..."
            threads.append(
                TexComment(
                    [
                        Entry(
                            c["author"],
                            c["text"],
                            date=word_date(c["created"]),
                        )
                        for c in [comment, *comment["replies"]]
                    ],
                    highlight=text or None,
                    detached=True,
                    assignee=comment.get("assignee"),
                    id=id_,
                    markdown=True,
                )
            )
    lines = [line for tc in threads for line in tc.render()]
    return "\n".join([*lines, markdown]) if lines else markdown


def add_docx_comments(markdown: str, docx: bytes) -> str:
    """Add the comments in a document's Word export to its Markdown export,
    which has none, each as a thread above the paragraph, list, or table
    it's about, as ``calkit comments`` reads them.
    """
    import bisect
    import hashlib
    import tempfile

    import calkit.latex
    from calkit.docx import Document, normalize

    # Only what both exports have, i.e., not markup, escapes, or spacing
    def get_chars(text: str) -> str:
        return re.sub(r"[\W_]", "", text)

    def get_block_chars(block: calkit.latex.Block) -> str:
        text = "\n".join(ln.text for ln in block.lines)
        # Images are links to data at the end
        text = re.sub(r"^\[[^\]]+\]: .*$", "", text, flags=re.M)
        text = re.sub(r"!\[[^\]]*\](\([^)]*\)|\[[^\]]*\])", "", text)
        text = re.sub(r"\]\([^)]*\)", "", text)
        # List numbers, which aren't text in Word
        text = re.sub(r"^[\s>]*\d+[.)]\s", "", text, flags=re.M)
        return get_chars(text)

    def find_nearest(needle: str, start: int, end: int, near: float) -> int:
        """Where ``needle`` is closest to ``near``, or -1 if it isn't."""
        found = [
            m.start() + start
            for m in re.finditer(f"(?={re.escape(needle)})", chars[start:end])
        ]
        return min(found, key=lambda i: abs(i - near), default=-1)

    with tempfile.TemporaryDirectory() as tmp_dir:
        docx_path = os.path.join(tmp_dir, "document.docx")
        with open(docx_path, "wb") as f:
            f.write(docx)
        doc = Document(docx_path)
    comments = doc.comments
    lines = markdown.split("\n")
    blocks = calkit.latex.file_blocks(".md", lines)
    if not comments or not blocks:
        return markdown
    # All of the Markdown's text, and where each block of it starts
    block_chars = [get_block_chars(b) for b in blocks]
    chars = "".join(block_chars)
    starts = [0]
    for c in block_chars[:-1]:
        starts.append(starts[-1] + len(c))
    paragraphs = doc.paragraph_texts
    paragraph_chars = [get_chars(p) for p in paragraphs]
    with_images = doc.paragraphs_with_images
    # Those with only an image
    image_blocks = [
        k
        for k, b in enumerate(blocks)
        if not block_chars[k] and any("![" in ln.text for ln in b.lines)
    ]
    n_chars = sum(map(len, paragraph_chars))
    # Google repeats a thread for each table row it covers
    threads: dict[tuple, list[tuple[int, calkit.latex.TexComment]]] = {}
    for root in comments:
        if root.parent_id:
            continue
        thread = [root] + [c for c in comments if c.parent_id == root.para_id]
        n = root.paragraph_n or 0
        text = paragraphs[n] if n < len(paragraphs) else ""
        # The same text can be in several places, but in the same order in
        # both, so the closest to the same way through is the one
        before = sum(map(len, paragraph_chars[:n]))
        near = before * len(chars) / n_chars if n_chars else 0
        at = (
            find_nearest(get_chars(text), 0, len(chars), near)
            if get_chars(text)
            else -1
        )
        # An empty block has the same start as the next, which has the text
        i = bisect.bisect_right(starts, near if at < 0 else at) - 1
        # Except one on an image, which has none
        if at < 0:
            closest = min(
                (abs(starts[k] - near) for k in image_blocks), default=0
            )
            beside = [
                k for k in image_blocks if abs(starts[k] - near) == closest
            ]
            # Several with no text between them are in the same order in both
            n_before = 0
            while n - n_before > 0 and not paragraph_chars[n - n_before - 1]:
                n_before += 1
            rank = len(with_images & set(range(n - n_before, n)))
            if beside:
                i = beside[min(rank, len(beside) - 1)]
        end = starts[i] + len(block_chars[i])
        # Without one, it's about the whole paragraph, which may be only
        # part of the block, e.g., a table's cell
        highlight = root.highlight
        if highlight is None and get_chars(text) != block_chars[i]:
            highlight = normalize(text) or None
        occ = 0
        if highlight and get_chars(highlight) and at >= 0:
            needle = get_chars(highlight)
            hl_at = find_nearest(
                needle,
                starts[i],
                end,
                at + len(get_chars(text[: root.paragraph_offset])),
            )
            occ = max(
                0,
                sum(
                    1
                    for _ in re.finditer(
                        f"(?={re.escape(needle)})",
                        chars[starts[i] : max(hl_at, starts[i])],
                    )
                ),
            )
        # Google says who it's assigned to in the text too, and who reacted
        # to it, e.g., "1 total reaction Ann reacted with 👍 at 12/25/2026,
        # 12:16 AM UTC", which a sync would otherwise send back as text
        without_reactions = [
            re.sub(
                r"\s*\b\d+ total reactions?\b.*\breacted with\b.*?"
                r"\bat \d{1,2}/\d{1,2}/\d{4}, \d{1,2}:\d{2} [AP]M [A-Z]+"
                r"(?=(?:\s+Assigned to \S+)?\Z)",
                "",
                comment.text,
            )
            or comment.text
            for comment in thread
        ]
        texts = [
            (
                text.removesuffix(f"Assigned to {root.assignee}").rstrip()
                if root.assignee
                else text.rstrip()
            )
            or comment.text
            for comment, text in zip(thread, without_reactions)
        ]
        key = tuple(
            (c.author, c.date, text)
            for c, text in zip(thread, without_reactions)
        )
        threads.setdefault(key, []).append(
            (
                i,
                calkit.latex.TexComment(
                    [
                        calkit.latex.Entry(
                            c.author,
                            text,
                            date=calkit.latex.word_date(c.date),
                        )
                        for c, text in zip(thread, texts)
                    ],
                    highlight=highlight,
                    highlight_occ=occ,
                    resolved=root.done,
                    assignee=root.assignee,
                    # The same each export, as Google's aren't
                    id=hashlib.sha256(json.dumps(key[0]).encode()).hexdigest()[
                        :8
                    ],
                    markdown=True,
                ),
            )
        )
    placed = []
    for repeats in threads.values():
        i, tc = repeats[0]
        tc.assignee = next(
            (t.assignee for _, t in repeats if t.assignee), None
        )
        also = [t.highlight for _, t in repeats[1:] if t.highlight]
        if also:
            tc.attrs["also"] = "; ".join(also)
        placed.append((i, tc))
    # From the bottom, so the lines above stay where they are, and in the
    # document's order above the same block
    for i, tc in sorted(
        reversed(placed), key=lambda item: item[0], reverse=True
    ):
        at_line = blocks[i].lineno - 1
        lines[at_line:at_line] = tc.render()
    return "\n".join(lines)


def get_info(file: dict) -> dict:
    """What Calkit uses about a Google Workspace file, from Drive's
    metadata for it.

    Raises ``GoogleError`` for a file that isn't one Calkit can export.
    """
    kind = next(
        (
            n
            for n, k in FILE_KINDS.items()
            if k.mime_type == file.get("mimeType")
        ),
        None,
    )
    if kind is None:
        raise GoogleError(f"That file isn't from {APPS}", 422)
    return {
        "id": file["id"],
        "title": file.get("name"),
        "kind": kind,
        "url": get_file_url(kind, file["id"]),
        "modified_time": file["modifiedTime"],
    }


class Client:
    """Google Drive, Docs, and Slides, with a user's OAuth token, which needs
    only the ``drive.file`` scope.
    """

    def __init__(self, token: str) -> None:
        import requests

        class Session(requests.Session):
            # Not reaching Google is a Google error too, so callers handle it
            def request(self, *args: Any, **kwargs: Any) -> Any:
                try:
                    return super().request(*args, **kwargs)
                except requests.RequestException as e:
                    raise GoogleError(f"Failed to reach Google: {e}", 503)

        self.http = Session()
        self.http.headers["Authorization"] = f"Bearer {token}"

    def _check(self, resp: Any, action: str) -> None:
        if resp.ok:
            return
        try:
            error = resp.json().get("error", {})
            message = error.get("message", "")
            reasons = {e.get("reason") for e in error.get("errors", [])}
            reasons |= {
                d.get("reason")
                for d in error.get("details", [])
                if "reason" in d
            }
        except Exception:
            message, reasons = "", set()
        if resp.status_code == 401 or reasons & {
            "insufficientPermissions",
            "ACCESS_TOKEN_SCOPE_INSUFFICIENT",
        }:
            raise GoogleError(
                f"Google refused to let Calkit {action}. " + CONNECT_ADVICE,
                401,
            )
        if resp.status_code == 404:
            raise GoogleError(
                f"Google couldn't find the file to {action}. "
                + NOT_FOUND_ADVICE,
                404,
            )
        detail = f": {message}" if message else ""
        raise GoogleError(
            f"Failed to {action} (Google said HTTP {resp.status_code}{detail})",
            resp.status_code,
        )

    def get_file_info(self, file_id: str) -> dict:
        """A Google Workspace file's ID, title, kind, e.g., 'drawing', URL,
        and when it was last edited.
        """
        resp = self.http.get(
            f"{DRIVE_API_URL}/{file_id}",
            params={
                "fields": "id,name,mimeType,modifiedTime",
                **SHARED_DRIVE_PARAMS,
            },
            timeout=30,
        )
        self._check(resp, "open the file")
        return get_info(resp.json())

    def create_presentation(self, title: str) -> dict:
        """Create a blank presentation, returning what ``get_file_info``
        does.
        """
        resp = self.http.post(
            DRIVE_API_URL,
            params={"fields": "id,name,mimeType,modifiedTime"},
            json={
                "name": title,
                "mimeType": FILE_KINDS["presentation"].mime_type,
            },
            timeout=30,
        )
        self._check(resp, "create a presentation")
        return get_info(resp.json())

    def export_file(self, file_id: str, mime_type: str) -> bytes:
        """A Google Workspace file exported as ``mime_type``, e.g., a PDF."""
        resp = self.http.get(
            f"{DRIVE_API_URL}/{file_id}/export",
            params={"mimeType": mime_type},
            timeout=300,
        )
        # The export API stops at 10 MB, which a poster's images can pass,
        # but the file's own export link doesn't
        if resp.status_code == 403 and "exportSizeLimitExceeded" in resp.text:
            links = self.http.get(
                f"{DRIVE_API_URL}/{file_id}",
                params={"fields": "exportLinks", **SHARED_DRIVE_PARAMS},
                timeout=30,
            )
            self._check(links, "export the file")
            link = links.json().get("exportLinks", {}).get(mime_type)
            if link is not None:
                resp = self.http.get(link, timeout=300)
        self._check(resp, "export the file")
        content: bytes = resp.content
        return content

    def get_document(self, document_id: str) -> dict:
        """What's in a Google Docs document's first tab, with where it is,
        including suggestions, how many tabs it has, and its revision, for
        editing it.

        Also how wide its text is, and each image's width and height, by ID,
        in points.
        """

        def get_points(dim: dict | None) -> float:
            # The Docs API only has the one unit
            return float((dim or {}).get("magnitude", 0))

        resp = self.http.get(
            f"{DOCS_API_URL}/{document_id}",
            params={
                "includeTabsContent": "true",
                # The only view whose positions can be edited at
                "suggestionsViewMode": "SUGGESTIONS_INLINE",
                "fields": "revisionId,tabs(childTabs(tabProperties(tabId)),"
                "documentTab(body,documentStyle,inlineObjects))",
            },
            timeout=60,
        )
        self._check(resp, "read the document")
        document = resp.json()
        tabs = document.get("tabs", [])
        tab = tabs[0]["documentTab"] if tabs else {}
        style = tab.get("documentStyle", {})
        # Not the images' URLs, which anyone could open them with
        image_sizes = {}
        for image_id, image in tab.get("inlineObjects", {}).items():
            size = (
                image.get("inlineObjectProperties", {})
                .get("embeddedObject", {})
                .get("size", {})
            )
            image_sizes[image_id] = [
                get_points(size.get("width")),
                get_points(size.get("height")),
            ]
        return {
            "revision_id": document.get("revisionId"),
            "n_tabs": sum(1 + len(t.get("childTabs", [])) for t in tabs),
            "body": tab.get("body", {}),
            # Zero if it has no pages
            "text_width": max(
                0,
                get_points(style.get("pageSize", {}).get("width"))
                - get_points(style.get("marginLeft"))
                - get_points(style.get("marginRight")),
            ),
            "image_sizes": image_sizes,
        }

    def edit_document(
        self,
        document_id: str,
        requests: list[dict],
        revision_id: str,
        image_urls: dict[str, str] | None = None,
    ) -> dict:
        """Edit a Google Docs document, all or nothing, returning what
        ``get_file_info`` does.

        It's refused, as a conflict, if someone has edited the document
        since ``revision_id``, since the edits' positions may be off.

        Edits name images by the keys of ``image_urls``, which Google copies
        them from.
        """
        checked = []
        for request in requests:
            if len(request) != 1 or not set(request) <= DOCUMENT_EDITS:
                raise GoogleError(
                    "Only a document's text, styles, lists, table rows, and "
                    "images can be edited",
                    422,
                )
            [(kind, args)] = request.items()
            if kind in ("insertInlineImage", "replaceImage"):
                name = args.get("uri") if isinstance(args, dict) else None
                url = (image_urls or {}).get(str(name))
                if url is None:
                    raise GoogleError(f"No image was sent for {name}", 422)
                request = {kind: {**args, "uri": url}}
            checked.append(request)
        resp = self.http.post(
            f"{DOCS_API_URL}/{document_id}:batchUpdate",
            json={
                "requests": checked,
                "writeControl": {"requiredRevisionId": revision_id},
            },
            timeout=120,
        )
        if resp.status_code == 400:
            # Google doesn't say which it is
            now = self.get_document(document_id)["revision_id"]
            if now != revision_id:
                raise GoogleError(
                    "The document was edited in Google Docs meanwhile", 409
                )
        self._check(resp, "edit the document")
        return self.get_file_info(document_id)

    def get_comments(self, file_id: str) -> list[dict]:
        """A file's comment threads, oldest first, including those on text
        that's since been removed, which its exports leave out.
        """
        fields = "author(displayName),createdTime,content,deleted"
        comments: list[dict] = []
        params = {
            "fields": f"nextPageToken,comments(id,resolved,{fields},"
            f"assigneeEmailAddress,quotedFileContent,replies({fields}))",
            "pageSize": "100",
        }
        while True:
            resp = self.http.get(
                f"{DRIVE_API_URL}/{file_id}/comments",
                params=params,
                timeout=60,
            )
            self._check(resp, "read the comments")
            page = resp.json()
            comments += page.get("comments", [])
            if not page.get("nextPageToken"):
                break
            params = {**params, "pageToken": page["nextPageToken"]}

        def get_quoted(c: dict) -> str | None:
            quoted = c.get("quotedFileContent", {})
            text = str(quoted.get("value", ""))
            if quoted.get("mimeType") == "text/html":
                text = html.unescape(re.sub(r"<[^>]+>", "", text))
            return " ".join(text.split()) or None

        def get_message(c: dict) -> dict:
            return {
                "author": c.get("author", {}).get("displayName", ""),
                "created": c.get("createdTime", ""),
                "text": " ".join(c.get("content", "").split()),
            }

        # One that only resolves or reopens a thread has no text
        out = [
            {
                "id": c["id"],
                **get_message(c),
                "resolved": bool(c.get("resolved")),
                "assignee": c.get("assigneeEmailAddress"),
                # What it's on, or was
                "quoted": get_quoted(c),
                "replies": [
                    get_message(r)
                    for r in c.get("replies", [])
                    if not r.get("deleted") and r.get("content")
                ],
            }
            for c in comments
            if not c.get("deleted") and c.get("content")
        ]
        return sorted(out, key=lambda c: str(c["created"]))

    def put_figure(
        self,
        presentation_id: str,
        figure_path: str,
        image_url: str,
        project: ProjectRef | None = None,
    ) -> dict:
        """Replace every image tagged as showing a figure with its latest
        version, fetched by Slides from ``image_url``, keeping each one's
        place and size, or, if none is, add it to the first slide, tagged
        with a link naming ``project``, for someone to move into place.
        Images locked to a version are left as they are.

        Returns how many images were replaced, whether one was added, and
        when the presentation was then last edited.
        """
        tag = get_figure_tag(figure_path, project)
        wanted = parse_tag(tag)

        n_locked = 0

        def shows_figure(title: str | None) -> bool:
            nonlocal n_locked
            try:
                c = parse_tag(title)
            except ValueError:
                return False
            # A link naming no project is to the one the presentation is in
            shows = (c.kind, c.path) == (wanted.kind, wanted.path) and (
                None in (c.project, project) or c.project == project
            )
            if shows and c.rev is not None:
                n_locked += 1
                return False
            return shows

        def get_tagged_images(elements: list[dict]) -> list[dict]:
            images = []
            for element in elements:
                if "elementGroup" in element:
                    images += get_tagged_images(
                        element["elementGroup"].get("children", [])
                    )
                elif "image" in element and shows_figure(element.get("title")):
                    images.append(element)
            return images

        resp = self.http.get(
            f"{SLIDES_API_URL}/{presentation_id}",
            params={"fields": "slides(objectId,pageElements)"},
            timeout=60,
        )
        self._check(resp, "read the presentation")
        slides = resp.json().get("slides", [])
        images = []
        for slide in slides:
            images += get_tagged_images(slide.get("pageElements", []))
        image_ids = [image["objectId"] for image in images]
        if not image_ids and not slides:
            raise GoogleError(
                "The presentation has no slides to put the figure on", 422
            )
        # Shown already, so there's none to add
        if n_locked and not image_ids:
            info = self.get_file_info(presentation_id)
            return {
                "replaced": 0,
                "added": False,
                "modified_time": info["modified_time"],
            }
        batch: list[dict[str, Any]]
        if image_ids:
            batch = []
            for image in images:
                batch += [
                    {
                        "replaceImage": {
                            "imageObjectId": image["objectId"],
                            "url": image_url,
                            "imageReplaceMethod": "CENTER_INSIDE",
                        }
                    },
                    # Tagged again, since Slides can drop an image's alt
                    # text when it's replaced, and without its tag the next
                    # run adds the figure a second time
                    {
                        "updatePageElementAltText": {
                            "objectId": image["objectId"],
                            "title": image["title"],
                        }
                    },
                ]
        else:
            object_id = f"calkit_{uuid.uuid4().hex}"
            batch = [
                {
                    "createImage": {
                        "objectId": object_id,
                        "url": image_url,
                        "elementProperties": {
                            "pageObjectId": slides[0]["objectId"]
                        },
                    }
                },
                {
                    "updatePageElementAltText": {
                        "objectId": object_id,
                        "title": tag,
                    }
                },
            ]
        resp = self.http.post(
            f"{SLIDES_API_URL}/{presentation_id}:batchUpdate",
            json={"requests": batch},
            timeout=120,
        )
        self._check(resp, "put the figure in the presentation")
        info = self.get_file_info(presentation_id)
        return {
            "replaced": len(image_ids),
            "added": not image_ids,
            "modified_time": info["modified_time"],
        }

    def get_slides(self, presentation_id: str) -> dict:
        """The presentation's slides, in order, each with its ID, its speaker
        notes, whether it's skipped, and the bounds of what's drawn on it,
        in points from its top left, along with the size of a slide.
        """

        def get_points(dim: dict | None) -> float:
            if not dim:
                return 0.0
            magnitude = float(dim.get("magnitude", 0))
            return (
                magnitude / EMU_PER_POINT
                if dim.get("unit") == "EMU"
                else magnitude
            )

        def get_matrix(transform: dict | None) -> list[float]:
            # Omitted fields are zero, but an omitted transform is identity
            if transform is None:
                return [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]
            unit = EMU_PER_POINT if transform.get("unit") == "EMU" else 1
            return [
                float(transform.get("scaleX", 0)),
                float(transform.get("shearY", 0)),
                float(transform.get("shearX", 0)),
                float(transform.get("scaleY", 0)),
                float(transform.get("translateX", 0)) / unit,
                float(transform.get("translateY", 0)) / unit,
            ]

        def compose(outer: list[float], inner: list[float]) -> list[float]:
            a, b, c, d, e, f = outer
            a2, b2, c2, d2, e2, f2 = inner
            return [
                a * a2 + c * b2,
                b * a2 + d * b2,
                a * c2 + c * d2,
                b * c2 + d * d2,
                a * e2 + c * f2 + e,
                b * e2 + d * f2 + f,
            ]

        def get_text(shape: dict) -> str:
            return "".join(
                t.get("textRun", {}).get("content", "")
                for t in (shape.get("text") or {}).get("textElements", [])
            )

        def get_corners(
            elements: list[dict], parent: list[float]
        ) -> list[tuple[float, float]]:
            corners = []
            for element in elements:
                matrix = compose(parent, get_matrix(element.get("transform")))
                if "elementGroup" in element:
                    corners += get_corners(
                        element["elementGroup"].get("children", []), matrix
                    )
                    continue
                shape = element.get("shape") or {}
                # An empty placeholder, e.g., "Click to add title", isn't
                # drawn
                if "placeholder" in shape and not get_text(shape).strip():
                    continue
                size = element.get("size") or {}
                w, h = (
                    get_points(size.get("width")),
                    get_points(size.get("height")),
                )
                a, b, c, d, e, f = matrix
                for x, y in [(0, 0), (w, 0), (0, h), (w, h)]:
                    corners.append((a * x + c * y + e, b * x + d * y + f))
            return corners

        resp = self.http.get(
            f"{SLIDES_API_URL}/{presentation_id}",
            params={
                "fields": (
                    "pageSize,slides(objectId,pageElements,slideProperties("
                    "isSkipped,notesPage(notesProperties,pageElements)))"
                )
            },
            timeout=60,
        )
        self._check(resp, "read the presentation")
        deck = resp.json()
        page_size = [
            get_points(deck.get("pageSize", {}).get("width")),
            get_points(deck.get("pageSize", {}).get("height")),
        ]
        slides = []
        for slide in deck.get("slides", []):
            props = slide.get("slideProperties") or {}
            notes_page = props.get("notesPage") or {}
            notes_id = (notes_page.get("notesProperties") or {}).get(
                "speakerNotesObjectId"
            )
            notes = "".join(
                get_text(e.get("shape") or {})
                for e in notes_page.get("pageElements", [])
                if e.get("objectId") == notes_id
            )
            corners = get_corners(
                slide.get("pageElements", []), get_matrix(None)
            )
            bounds = None
            if corners:
                xs = [x for x, _ in corners]
                ys = [y for _, y in corners]
                # What hangs off the slide isn't exported
                bounds = [
                    max(min(xs), 0.0),
                    max(min(ys), 0.0),
                    min(max(xs), page_size[0]),
                    min(max(ys), page_size[1]),
                ]
                if bounds[0] >= bounds[2] or bounds[1] >= bounds[3]:
                    bounds = None
            slides.append(
                {
                    "id": slide["objectId"],
                    "notes": notes,
                    "notes_id": notes_id,
                    "is_skipped": bool(props.get("isSkipped")),
                    "bounds": bounds,
                }
            )
        return {"page_size": page_size, "slides": slides}

    def tag_slides(self, presentation_id: str, tags: dict[str, str]) -> int:
        """Say in each slide's speaker notes which figures it's exported to,
        given slide IDs by figure path, unless they already do, returning
        how many tags were added.
        """
        slides = {
            s["id"]: s for s in self.get_slides(presentation_id)["slides"]
        }
        batch = []
        for path, slide_id in tags.items():
            slide = slides.get(slide_id)
            tag = get_slide_tag(path)
            if slide is None or slide["notes_id"] is None:
                continue
            if tag in slide["notes"].splitlines():
                continue
            batch.append(
                {
                    "insertText": {
                        "objectId": slide["notes_id"],
                        "insertionIndex": 0,
                        "text": tag + "\n",
                    }
                }
            )
        if batch:
            resp = self.http.post(
                f"{SLIDES_API_URL}/{presentation_id}:batchUpdate",
                json={"requests": batch},
                timeout=120,
            )
            self._check(resp, "tag the slides")
        return len(batch)

    def get_components(
        self,
        presentation_id: str,
        kinds: Iterable[str] = ("figure", "value", "table"),
    ) -> list[dict]:
        """The project components of ``kinds`` a presentation shows, found
        by their alt text titles, e.g.,
        'calkit:figures/rates.png?kind=figure',
        each with its kind, path or name, key, format, project, the link,
        slide, and what's needed to update it.

        Names aren't looked up, nor projects checked, since the hub calling
        this doesn't hold the project; whatever fills them in does.
        Released CLIs ask for only the first kinds there were.
        """
        kinds = tuple(kinds)

        def get_text(text: dict | None) -> str:
            # A text box always ends with a newline
            content = "".join(
                e.get("textRun", {}).get("content", "")
                for e in (text or {}).get("textElements", [])
            )
            return content[:-1] if content.endswith("\n") else content

        def get_found(element: dict, slide_id: str) -> list[dict]:
            if "elementGroup" in element:
                return [
                    c
                    for child in element["elementGroup"].get("children", [])
                    for c in get_found(child, slide_id)
                ]
            try:
                component = parse_tag(element.get("title"))
            except ValueError:
                return []
            if component.kind not in kinds:
                return []
            found = {
                "kind": component.kind,
                "path": component.path,
                "name": component.name,
                "key": component.key,
                "format": component.format,
                "project": (
                    None
                    if component.project is None
                    else component.project.uri
                ),
                "slide_id": slide_id,
                "element_id": element["objectId"],
                "tag": element["title"],
            }
            if "image" in element and component.kind == "figure":
                return [found]
            if "shape" in element and component.kind in TEXT_KINDS:
                text = get_text(element["shape"].get("text"))
                return [dict(found, text=text)]
            if "table" in element and component.kind in TABLE_KINDS:
                rows = [
                    [get_text(cell.get("text")) for cell in row["tableCells"]]
                    for row in element["table"].get("tableRows", [])
                ]
                return [dict(found, rows=rows)]
            return []

        resp = self.http.get(
            f"{SLIDES_API_URL}/{presentation_id}",
            params={"fields": "slides(objectId,pageElements)"},
            timeout=60,
        )
        self._check(resp, "read the presentation")
        return [
            c
            for slide in resp.json().get("slides", [])
            for element in slide.get("pageElements", [])
            for c in get_found(element, slide["objectId"])
        ]

    def put_components(
        self,
        presentation_id: str,
        values: dict[str, str],
        tables: dict[str, list[list[str]]],
    ) -> dict:
        """Put values in the text boxes, and tables in the tables, tagged
        with them, given text and rows by tag, keeping each one's style.

        Returns how many text boxes and tables were changed, and when the
        presentation was then last edited.
        """

        def get_length(text: str) -> int:
            return len(text.encode("utf-16-le")) // 2

        def get_text_requests(target: dict, text: str, old: str) -> list[dict]:
            # Inserting before the old text takes on its style, then the old
            # text goes, and text already right is left alone, so an
            # unchanged presentation isn't edited
            if text == old:
                return []
            if not old:
                return (
                    [{"insertText": dict(target, text=text)}] if text else []
                )
            if not text:
                return [
                    {"deleteText": dict(target, textRange={"type": "ALL"})}
                ]
            return [
                {"insertText": dict(target, text=text, insertionIndex=0)},
                {
                    "deleteText": dict(
                        target,
                        textRange={
                            "type": "FROM_START_INDEX",
                            "startIndex": get_length(text),
                        },
                    )
                },
            ]

        batch: list[dict[str, Any]] = []
        n_values = 0
        n_tables = 0
        for c in self.get_components(presentation_id, get_args(ComponentKind)):
            if "text" in c and c["tag"] in values:
                requests = get_text_requests(
                    {"objectId": c["element_id"]}, values[c["tag"]], c["text"]
                )
                n_values += bool(requests)
                batch += requests
            elif "rows" in c and c["tag"] in tables:
                rows = tables[c["tag"]]
                n_cols = max(len(r) for r in rows)
                cells = c["rows"]
                n_before = len(batch)
                table_id = c["element_id"]
                # Rows and columns are added after the last, or removed from
                # the end, so the rest keep their formatting
                if len(rows) > len(cells):
                    batch.append(
                        {
                            "insertTableRows": {
                                "tableObjectId": table_id,
                                "cellLocation": {"rowIndex": len(cells) - 1},
                                "insertBelow": True,
                                "number": len(rows) - len(cells),
                            }
                        }
                    )
                for i in range(len(cells) - 1, len(rows) - 1, -1):
                    batch.append(
                        {
                            "deleteTableRow": {
                                "tableObjectId": table_id,
                                "cellLocation": {"rowIndex": i},
                            }
                        }
                    )
                width = len(cells[0]) if cells else 0
                if n_cols > width:
                    batch.append(
                        {
                            "insertTableColumns": {
                                "tableObjectId": table_id,
                                "cellLocation": {"columnIndex": width - 1},
                                "insertRight": True,
                                "number": n_cols - width,
                            }
                        }
                    )
                for j in range(width - 1, n_cols - 1, -1):
                    batch.append(
                        {
                            "deleteTableColumn": {
                                "tableObjectId": table_id,
                                "cellLocation": {"columnIndex": j},
                            }
                        }
                    )
                for i, row in enumerate(rows):
                    for j in range(n_cols):
                        old = (
                            cells[i][j] if i < len(cells) and j < width else ""
                        )
                        batch += get_text_requests(
                            {
                                "objectId": table_id,
                                "cellLocation": {
                                    "rowIndex": i,
                                    "columnIndex": j,
                                },
                            },
                            row[j] if j < len(row) else "",
                            old,
                        )
                n_tables += len(batch) > n_before
        if batch:
            resp = self.http.post(
                f"{SLIDES_API_URL}/{presentation_id}:batchUpdate",
                json={"requests": batch},
                timeout=120,
            )
            self._check(resp, "put values and tables in the presentation")
        info = self.get_file_info(presentation_id)
        return {
            "values": n_values,
            "tables": n_tables,
            "modified_time": info["modified_time"],
        }

    def get_permission(
        self, file_id: str, email: str | None = None
    ) -> dict | None:
        """The permission letting the Google account with ``email`` reach a
        file, or, without an email, anyone with its link, as its ``id`` and
        ``role``, if there is one.
        """
        params: dict[str, Any] = {
            "fields": "nextPageToken,permissions(id,type,emailAddress,role)",
            "pageSize": 100,
            **SHARED_DRIVE_PARAMS,
        }
        while True:
            resp = self.http.get(
                f"{DRIVE_API_URL}/{file_id}/permissions",
                params=params,
                timeout=30,
            )
            self._check(resp, "check who the file is shared with")
            data = resp.json()
            for p in data.get("permissions", []):
                if (
                    p.get("type") == "anyone"
                    if email is None
                    else (p.get("emailAddress") or "").lower() == email.lower()
                ):
                    return {"id": str(p["id"]), "role": p.get("role")}
            if not data.get("nextPageToken"):
                return None
            params["pageToken"] = data["nextPageToken"]

    def share_file(
        self, file_id: str, email: str | None = None, role: str = "writer"
    ) -> str:
        """Let the Google account with ``email`` reach a file as ``role``,
        e.g., 'writer' or 'reader', without emailing them, or, without an
        email, anyone with its link view it, returning the permission's ID.
        """
        permission: dict[str, Any]
        if email is not None:
            permission = {
                "type": "user",
                "role": role,
                "emailAddress": email,
            }
            params = {"sendNotificationEmail": "false"}
        else:
            permission = {
                "type": "anyone",
                "role": "reader",
                "allowFileDiscovery": False,
            }
            params = {}
        resp = self.http.post(
            f"{DRIVE_API_URL}/{file_id}/permissions",
            params={**params, **SHARED_DRIVE_PARAMS},
            json=permission,
            timeout=30,
        )
        self._check(resp, "share the file")
        return str(resp.json()["id"])

    def set_permission_role(
        self, file_id: str, permission_id: str, role: str
    ) -> None:
        """Change what a permission lets its account do with a file, e.g.,
        to 'writer'.
        """
        resp = self.http.patch(
            f"{DRIVE_API_URL}/{file_id}/permissions/{permission_id}",
            params=SHARED_DRIVE_PARAMS,
            json={"role": role},
            timeout=30,
        )
        self._check(resp, "change who can edit the file")

    def unshare_file(
        self, file_id: str, permission_id: str = "anyoneWithLink"
    ) -> None:
        """Take back a permission to reach a file, by default the one letting
        anyone with its link view it, if it's there.

        Drive says a permission isn't there both when it's gone and when the
        file can't be seen, so the second raises ``GoogleError``.
        """
        resp = self.http.delete(
            f"{DRIVE_API_URL}/{file_id}/permissions/{permission_id}",
            params=SHARED_DRIVE_PARAMS,
            timeout=30,
        )
        if resp.status_code == 404:
            self.get_file_info(file_id)
            return
        self._check(resp, "stop sharing the file")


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
    service: str = "files",
    **kwargs: Any,
) -> Any:
    """Return the hub's response to a request about a Google Workspace
    file, e.g., ``suffix="/export"``, or ``service="docs"`` for what only a
    Google Docs document has, made of the project's route, which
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
                f"/projects/{project}/google/{service}/{file_id}{suffix}",
                **kwargs,
            )
        except requests.HTTPError as e:
            if e.response is None or e.response.status_code not in (403, 404):
                raise
    path = f"/user/google/{service}/{file_id}{suffix}"
    if not connect:
        return link_to_project(request(path, **kwargs))
    # Calkit can only open files it made or that were selected for it
    url = (
        calkit.hub.get_hub_url().rstrip("/")
        + f"/settings?tab=connected-accounts&select_google={file_id}"
    )
    try:
        return link_to_project(get_hub_response(kind, path, **kwargs))
    except requests.HTTPError as e:
        if e.response is None or e.response.status_code != 404:
            raise
        # Nobody's here to wait for, e.g., an agent or a CI job, so whoever
        # reads this is told where to select it
        if not is_tty():
            raise requests.HTTPError(
                f"{e}; select the file for Calkit at {url}",
                response=e.response,
            ) from e
    typer.echo("Select the file for Calkit by opening this URL:")
    typer.echo(url)
    typer.echo("Waiting for it to be selected (Ctrl+C to stop)")
    try:
        webbrowser.open(url)
    except Exception:
        pass
    start = time.monotonic()
    advised = False
    while True:
        try:
            calkit.hub.get(f"/user/google/files/{file_id}")
            break
        except requests.HTTPError as e:
            if e.response is None or e.response.status_code != 404:
                raise
        elapsed = time.monotonic() - start
        if elapsed > 600:
            raise RuntimeError(
                "Calkit couldn't open the file within 10 minutes. "
                + BLOCKED_ADVICE
            )
        if elapsed > 30 and not advised:
            typer.echo(f"Calkit still can't open the file. {BLOCKED_ADVICE}")
            advised = True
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

    from calkit.cli import warn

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
    ones a run can reach. A frozen stage's file isn't checked.
    """
    import time
    from concurrent.futures import ThreadPoolExecutor

    import requests
    from sqlitedict import SqliteDict

    import calkit.markdown
    from calkit.core import LOCAL_DIR, ensure_local_dir, is_tty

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
        stages = stages | get_document_stages(info, wdir=wdir)
        for name, stage in stages.items():
            if not (
                isinstance(stage, dict) and stage.get("kind") in STAGE_KINDS
            ):
                continue
            if wdir == "." and stage_names is not None:
                if name not in stage_names:
                    continue
            # A frozen stage doesn't rerun for an edit, so one isn't looked
            # for, which would only change its record in every checkout
            if stage.get("frozen"):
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
    comments: bool = False,
) -> None:
    """Export a Google Workspace file of a kind, e.g., 'drawing', to
    ``outputs``, by extension. With ``comments``, a document's are kept in
    its Markdown.

    A presentation has the project's ``figures`` put in it first, and the
    values and tables from its ``inputs`` that it shows, and has figures
    exported from its ``slides``, each given as its path and the slide's
    ID, e.g., 'figures/setup.pdf=g2c3a1b9_0_12'.
    """
    import posixpath
    import time

    from calkit.cli import raise_error, warn
    from calkit.presentations import get_names, get_rows, get_text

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
                if is_same_export(existing.read(), content, path):
                    typer.echo(f"{path} is unchanged, so it was kept")
                    return
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "wb") as out:
            out.write(content)

    try:
        if get_file_kind(url) != file_kind:
            app = FILE_KINDS[file_kind].app
            raise ValueError(f"Not a {app} URL: {url}")
        file_id = get_file_id(url)
        for p in outputs:
            get_export_mime_type(file_kind, p)
        figure_mime_types = [get_figure_mime_type(p) for p in figures]
        slide_ids = {}
        for spec in slides:
            path, sep, slide_id = spec.rpartition("=")
            if not sep or not path or not slide_id:
                raise ValueError(
                    f"A slide is given as its figure's path and its ID, e.g., "
                    f"'figures/setup.pdf=g2c3a1b9_0_12', not {spec!r}"
                )
            get_slide_export_format(path)
            slide_ids[path] = slide_id
    except ValueError as e:
        raise_error(str(e))
    if file_kind != "presentation":
        info = ask_hub("get", "", "check when it was last edited")
        for path in outputs:
            typer.echo(f"Exporting {path}")
            content = get_export(posixpath.splitext(path)[1][1:].lower())
            if comments and path.lower().endswith(".md"):
                # Google leaves them out of Markdown, but not Word
                content = add_docx_comments(
                    content.decode("utf-8"), get_export("docx")
                ).encode("utf-8")
            write(path, content)
        write_edit_time(
            edit_time_path or get_edit_time_path(file_id),
            info["modified_time"],
        )
        return
    # When it was last edited before anything is put in it
    time_before = ask_hub("get", "", "check when it was last edited")[
        "modified_time"
    ]
    n_edits = 0
    # Links name the project, so the presentation keeps its trail back
    here = get_project_ref()
    for figure, mime_type in zip(figures, figure_mime_types):
        if not os.path.isfile(figure):
            raise_error(f"Figure {figure} does not exist")
        with open(figure, "rb") as f:
            content = f.read()
        resp = ask_hub(
            "post",
            "/figures",
            f"put {figure} in the presentation",
            params={"path": figure}
            | ({} if here is None else {"project": here.uri}),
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
    # Values, tables, and results shown in text boxes and tables whose alt
    # text titles link to them, e.g.,
    # 'calkit:results/wake.json?kind=value&key=mean_deficit&format=.2f',
    # with names looked up here, since the hub doesn't hold the project
    found = ask_hub(
        "get",
        "/components",
        "find what the presentation shows",
        params={"kinds": list(get_args(ComponentKind))},
    )
    names = get_names()
    local = [] if here is None else [here]
    components = []
    values: dict[str, str] = {}
    tables: dict[str, list[list[str]]] = {}
    # Only files the project says the presentation shows are read, since
    # anyone who can edit it can link a text box to any path
    declared = {posixpath.normpath(p) for p in inputs + figures}
    for c in found:
        # A result can be in either, so what the shape has says which it is
        is_text = c.get("text") is not None
        shape = (
            "image"
            if c["kind"] == "figure"
            else "text box"
            if is_text
            else "table"
        )
        where = f"a {shape} linked to '{c['tag']}'"
        try:
            component = get_component(c["tag"], names, local)
        except ValueError as e:
            warn(f"Left {where} as it is: {e}")
            continue
        if component.rev is not None:
            typer.echo(f"Left {where} as it is: locked to {component.rev}")
            continue
        components.append(dict(c, path=component.path, key=component.key))
        if c["kind"] == "figure" or c["tag"] in (
            values if is_text else tables
        ):
            continue
        if posixpath.normpath(component.path) not in declared:
            warn(
                f"{component.path} isn't an input of the stage exporting the "
                f"presentation, which shows it in {where}, so it was left "
                "as it is; add it to the stage's inputs to fill it in"
            )
            continue
        try:
            if is_text:
                values[c["tag"]] = get_text(component)
            else:
                tables[c["tag"]] = get_rows(component)
        except KeyError:
            raise_error(
                f"{component.path} has no {component.key}, shown in {where}"
            )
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
            tag = get_slide_tag(path)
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
    deadline = time.monotonic() + EDIT_WAIT_SECONDS
    while (
        n_edits
        and info["modified_time"] == time_before
        and time.monotonic() < deadline
    ):
        time.sleep(min(1, EDIT_WAIT_SECONDS))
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
                get_slide_export(
                    get_export("pdf"),
                    pages.index(slide_id),
                    bounds,
                    layout["page_size"],
                    path,
                ),
            )
    write_edit_time(
        edit_time_path or get_edit_time_path(file_id),
        info["modified_time"],
    )
    # What it shows, for the hub to list, in the order it shows them, by
    # what exports it whole, so others only exporting slides don't share it
    if outputs:
        write_components(
            components_path or get_components_path(file_id),
            components,
        )


def add_project_file(
    info: dict,
    outputs: list[str],
    stage_name: str | None,
    figures: list[str],
    presentation_kind: str | None,
    no_commit: bool,
    comments: bool = False,
) -> str:
    """Add a Google Workspace file to the project, with the stage that
    exports it to ``outputs``, given what the hub said about it, and return
    the stage's name.
    """
    from calkit.cli import raise_error
    from calkit.core import ryaml

    ck_info = calkit.load_calkit_info()
    try:
        stage_name = add_file(
            ck_info,
            info,
            outputs,
            stage_name=stage_name,
            figures=figures,
            presentation_kind=presentation_kind,
            comments=comments,
        )
    except ValueError as e:
        raise_error(str(e))
    with open("calkit.yaml", "w") as f:
        ryaml.dump(ck_info, f)
    edit_time_path = get_edit_time_path(info["id"])
    write_edit_time(edit_time_path, info["modified_time"])
    typer.echo(
        f"Added {info['url']}, exported to {', '.join(outputs)} by stage "
        f"'{stage_name}'"
    )
    link_file(info["id"])
    if not no_commit:
        repo = calkit.git.get_repo()
        repo.git.add(["calkit.yaml", edit_time_path])
        app = FILE_KINDS[info["kind"]].app
        repo.git.commit(
            [
                "calkit.yaml",
                edit_time_path,
                "-m",
                f"Add {outputs[0]} from {app}",
            ]
        )
    return stage_name


def import_file(
    url: str,
    file_kind: str,
    outputs: list[str],
    stage_name: str | None = None,
    figures: list[str] = [],
    presentation_kind: str | None = None,
    no_commit: bool = False,
    no_run: bool = False,
    comments: bool = False,
) -> None:
    """Add the Google Workspace file of a kind, e.g., 'drawing', at a URL
    to the project, with the stage that exports it to ``outputs``, and run
    it unless ``no_run``.
    """
    from calkit.cli import raise_error, warn
    from calkit.cli.main.core import run

    try:
        if get_file_kind(url) != file_kind:
            app = FILE_KINDS[file_kind].app
            raise ValueError(f"Not a {app} URL: {url}")
        file_id = get_file_id(url)
    except ValueError as e:
        raise_error(str(e))
    try:
        info = get_file_response("get", file_id)
    except Exception as e:
        raise_error(f"Failed to open the file: {e}")
    stage_name = add_project_file(
        info,
        outputs=outputs,
        stage_name=stage_name,
        figures=figures,
        presentation_kind=presentation_kind,
        no_commit=no_commit,
        comments=comments,
    )
    if no_run:
        return
    # What running it changes, to commit unless there were changes there
    # already, which aren't this import's
    run_paths = [
        "calkit.yaml",
        "dvc.yaml",
        "dvc.lock",
        ".calkit/stage-runs.json",
        get_edit_time_path(file_id),
        get_components_path(file_id),
        *outputs,
        *{posixpath.join(posixpath.dirname(o), ".gitignore") for o in outputs},
    ]
    commit = not no_commit
    if commit:
        repo = calkit.git.get_repo()
        commit = not repo.git.status("--porcelain", "--", *run_paths)
    # Alone, since figures put in it may come from stages that take long
    run(targets=[stage_name], single_item=True)
    if no_commit:
        return
    if not commit:
        warn("Pipeline files had uncommitted changes, so export not committed")
        return
    # DVC keeps the others, e.g., a PDF
    changed = [
        p
        for p in run_paths
        if os.path.exists(p) and not repo.ignored(os.path.abspath(p))
    ]
    repo.git.add(["--", *changed])
    if repo.git.diff("--staged", "--name-only", "--", *changed):
        repo.git.commit(["-m", f"Export {outputs[0]}", "--", *changed])


def add_slide_figure_from_url(
    ck_info: dict, url: str, path: str, stage_name: str | None
) -> str:
    """Have the stage exporting a presentation export a slide, given its
    URL, to the figure at ``path``, adding the stage if needed, and return
    the stage's name.
    """
    from calkit.cli import raise_error

    try:
        if get_file_kind(url) != "presentation":
            raise ValueError(f"Not a Google Slides URL: {url}")
        presentation_id = get_file_id(url)
        get_slide_export_format(path)
    except ValueError as e:
        raise_error(str(e))
    slide_id = get_slide_id(url)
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
        stage_name = get_export_stage_name(
            ck_info, presentation_id, info.get("title")
        )
    try:
        add_slide_figure(ck_info, info, slide_id, path, stage_name=stage_name)
    except ValueError as e:
        raise_error(str(e))
    write_edit_time(
        get_edit_time_path(presentation_id),
        info["modified_time"],
    )
    typer.echo(f"Stage '{stage_name}' exports slide {slide_id} to {path}")
    link_file(presentation_id)
    if slide["bounds"] is None:
        typer.echo("Nothing is drawn on the slide yet")
    return stage_name
