"""What presentations show from a project, whichever app they're edited in,
e.g., PowerPoint or Google Slides.

A shape shows a project's figure, value, or table when its alt text title
is a Calkit tag: ``calkit:`` followed by the file's path, relative to the
project, e.g., ``calkit:figures/rates.png`` for a figure,
``calkit:results/wake.json#mean_deficit:.2f`` for a value, with the same
path, key, and format as ``\\ckvalue`` in LaTeX, or
``calkit:results/cases.csv`` for a table.
"""

from __future__ import annotations

import dataclasses
import posixpath
from typing import Literal

TAG_PREFIX = "calkit:"
TABLE_EXTENSIONS = (".csv", ".tsv")

ComponentKind = Literal["figure", "value", "table"]


@dataclasses.dataclass(frozen=True)
class Component:
    """A figure, value, or table a Calkit tag names."""

    kind: ComponentKind
    path: str
    key: str | None = None
    format: str | None = None

    @property
    def tag(self) -> str:
        if self.key is None:
            return get_figure_tag(self.path)
        return get_value_tag(self.path, self.key, self.format)


def get_figure_tag(path: str) -> str:
    return TAG_PREFIX + posixpath.normpath(path.replace("\\", "/"))


def get_value_tag(path: str, key: str, fmt: str | None = None) -> str:
    """The alt text title of a text box showing a value from a results
    file, e.g., 'calkit:results/wake.json#mean_deficit:.2f', with the same
    path, key, and format as ``\\ckvalue`` in LaTeX.
    """
    tag = f"{get_figure_tag(path)}#{key}"
    return f"{tag}:{fmt}" if fmt else tag


def get_tag_parts(title: str | None) -> tuple[str, str | None, str | None]:
    """The path, key, and format a Calkit alt text title names, e.g.,
    ``('results/wake.json', 'mean_deficit', '.2f')``, with no key or format
    for a figure or a table.

    Raises ``ValueError`` for a title that isn't Calkit's.
    """
    if not title or not title.startswith(TAG_PREFIX):
        raise ValueError(f"{title!r} isn't a Calkit tag")
    rest = title[len(TAG_PREFIX) :].strip()
    path, sep, key = rest.partition("#")
    if not sep:
        return path, None, None
    key, sep, fmt = key.rpartition(":") if ":" in key else (key, "", "")
    return path, key, fmt or None


def get_component(tag: str | None) -> Component:
    """The component a Calkit tag names: a value if it has a key, a table
    if it's a CSV or TSV, and otherwise a figure.

    Raises ``ValueError`` for a tag that isn't Calkit's, or whose path
    leaves the project.
    """
    path, key, fmt = get_tag_parts(tag)
    norm = posixpath.normpath(path.replace("\\", "/"))
    # Anyone who can edit a presentation can tag a shape with any path, so
    # only the project's files are shown
    if (
        not path
        or norm.startswith(("/", "../"))
        or norm == ".."
        or (len(norm) > 1 and norm[1] == ":")
    ):
        raise ValueError(f"{tag!r} doesn't name a file in the project")
    if key is not None:
        return Component("value", norm, key, fmt)
    if posixpath.splitext(norm)[1].lower() in TABLE_EXTENSIONS:
        return Component("table", norm)
    return Component("figure", norm)


def get_value_text(path: str, key: str, fmt: str | None = None) -> str:
    """A value from a results file as text, formatted with a Python format
    spec, e.g., '.2f', '.2r' for significant figures without exponents, or
    '.2m' for scientific notation written as math, in Unicode, if it's a
    number.
    """
    from calkit.questions import parse_evidence_text, resolve_key
    from calkit.results import format_with_spec

    with open(path, encoding="utf-8") as f:
        data = parse_evidence_text(f.read(), path)
    value = resolve_key(data, key)
    if fmt and isinstance(value, (int, float)) and not isinstance(value, bool):
        return format_with_spec(value, fmt, math_style="unicode")
    return str(value)


def get_table_rows(path: str) -> list[list[str]]:
    """The cells of a table file, a CSV or TSV, header first."""
    import csv

    ext = posixpath.splitext(path)[1].lower()
    if ext not in TABLE_EXTENSIONS:
        raise ValueError(
            f"A table in a presentation comes from a CSV or TSV, not {path}"
        )
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f, delimiter="\t" if ext == ".tsv" else ","))
    # Blank lines are read as empty rows
    if not any(rows):
        raise ValueError(f"{path} is empty")
    return rows
