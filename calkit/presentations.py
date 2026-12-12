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
# The hidden shape tag listing the values in a shape's sentences, as
# PowerPoint keeps tag names, in capitals
INLINE_VALUES_TAG = "CALKIT_VALUES"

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


def is_tag(text: str | None) -> bool:
    """Whether text is a Calkit tag, e.g., a field's type."""
    return bool(text) and text.strip().startswith(TAG_PREFIX)


def get_marker(tag: str) -> str:
    """The text typed in a sentence to show a value there, filled by
    Calkit, e.g., '{{calkit:results/wake.json#mean_deficit:.2f}}'.
    """
    return f"{{{{{tag}}}}}"


def get_marker_pattern() -> str:
    """A regular expression matching a typed marker, with its tag as the
    first group.
    """
    import re

    return r"\{\{\s*(" + re.escape(TAG_PREFIX) + r"[^{}]*?)\s*\}\}"


def read_tag(title: str | None, description: str | None) -> str | None:
    """The tag in a shape's alt text: the first line of its description,
    which PowerPoint shows and LibreOffice keeps, or else its title, which
    is where Google Slides keeps one, but which can be stale since
    PowerPoint hides it.
    """
    first = (description or "").strip().splitlines()[:1]
    for text in first + [title or ""]:
        if is_tag(text):
            return text.strip()
    return None


def set_tag_in_description(description: str | None, tag: str) -> str:
    """A description with a tag as its first line, replacing a tag already
    there and keeping whatever else describes the shape.
    """
    lines = (description or "").splitlines()
    if lines and is_tag(lines[0]):
        lines = lines[1:]
    rest = "\n".join(lines).strip()
    return f"{tag}\n{rest}" if rest else tag


@dataclasses.dataclass
class InlineValue:
    """A value shown in a sentence, recorded in its shape's hidden tags,
    since the PowerPoint add-in can't make the field that shows one.

    ``start`` is where its text was, counting each paragraph or line break
    as one character, as PowerPoint does, which says which of several
    occurrences of the same text it is.
    """

    tag: str
    text: str
    start: int


def read_inline_values(text: str | None) -> list[InlineValue]:
    """The values in sentences a shape's tag records, skipping any that
    can't be read.
    """
    import json

    try:
        entries = json.loads(text or "[]")
    except ValueError:
        return []
    values = []
    for entry in entries if isinstance(entries, list) else []:
        if (
            isinstance(entry, dict)
            and is_tag(entry.get("tag"))
            and isinstance(entry.get("text"), str)
            and isinstance(entry.get("start"), int)
        ):
            values.append(
                InlineValue(entry["tag"], entry["text"], entry["start"])
            )
    return values


def write_inline_values(values: list[InlineValue]) -> str:
    """The text of a shape's tag recording values in its sentences."""
    import json

    return json.dumps(
        [dataclasses.asdict(v) for v in values], separators=(",", ":")
    )


def locate_inline_value(text: str, value: InlineValue) -> int | None:
    """Where a value in a sentence is in its shape's text: the occurrence of
    its text nearest where it was, or None if it's gone, e.g., edited.
    """
    found = []
    i = text.find(value.text) if value.text else -1
    while i >= 0:
        found.append(i)
        i = text.find(value.text, i + 1)
    if not found:
        return None
    return min(found, key=lambda i: abs(i - value.start))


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
