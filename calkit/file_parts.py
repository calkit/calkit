"""Parts of a project's files, written on their own for stages to depend on.

DVC hashes a dependency as a whole file, so a stage that reads one section
of a file, e.g., the questions in ``calkit.yaml``, would go out of date
whenever anything else in it changed. Compiling the pipeline instead writes
each part a stage reads to a file of its own, which the stage depends on.

A part holds the section's data rather than its text, so comments and
formatting, which don't change what it means, don't change the part. Data
is written as JSON with sorted keys, so every machine writes the same bytes
and a stage's lock matches between them. Another kind of source can be
normalized its own way when one needs it.

Parts are rewritten from their source by every compile, on every machine,
so they live under the Git-ignored ``.calkit/local``, at
``<DIR>/<source>/<section>.json`` for a whole section, or
``<DIR>/<source>/<section>/<item>.json`` for one item of it. The source,
section, and item are each percent-encoded into one path component, so a
source in a folder, or an item name with a slash, can't be read as another
part. A part several stages read is one file. A subproject's parts live under
its own ``<DIR>``, like any project's.

The parts of ``calkit.yaml`` are:

- ``questions/<item>``: one question, with its position, since documents
  address questions by position too. The item is its name, or its position
  if it has none.
- ``procedures/<name>``: one procedure's entry.
- ``reference-values/<citation key>``: the values recorded for one
  reference, by name, which documents read when they're built.
- ``reference-collections``: the paths of the declared collections.
- Any top-level key, e.g., ``owner``, as a whole section.
- ``pipeline``: the whole pipeline, which a parent project's wrapper stage
  for a subproject reads.

The parts of a Markdown file are what others include from it, named as the
include names them, e.g., ``section=install``, or ``all`` for the whole
file; see ``calkit.markdown.get_included_text``.
"""

from __future__ import annotations

import json
import os
import posixpath
import urllib.parse
from typing import Any

DIR = ".calkit/local/file-parts"
CALKIT_YAML = "calkit.yaml"
REFERENCE_VALUES = "reference-values"
PIPELINE = "pipeline"


def get_path(source: str, section: str, item: str | None = None) -> str:
    """The path of a part of ``source``, relative to where ``source`` is
    relative to."""

    def quote(text: str) -> str:
        return urllib.parse.quote(text, safe="")

    base = f"{DIR}/{quote(source)}/{quote(section)}"
    return f"{base}.json" if item is None else f"{base}/{quote(item)}.json"


def parse_path(path: str) -> tuple[str, str, str | None] | None:
    """The source, section, and item of a part's path, or ``None`` for a
    path that isn't one. The source is given relative to the same place as
    ``path``, e.g., ``sub/calkit.yaml`` for a part under ``sub/``."""
    posix = posixpath.normpath(path.replace("\\", "/"))
    marker = f"{DIR}/"
    if posix.startswith(marker):
        prefix, rest = "", posix[len(marker) :]
    elif f"/{marker}" in posix:
        prefix, rest = posix.split(f"/{marker}", 1)
        prefix += "/"
    else:
        return None
    pieces = rest.split("/")
    if len(pieces) not in (2, 3) or not pieces[-1].endswith(".json"):
        return None
    pieces[-1] = pieces[-1].removesuffix(".json")
    source, section, *item = [urllib.parse.unquote(p) for p in pieces]
    return prefix + source, section, item[0] if item else None


def dump(data: Any) -> str:
    """A part's data as the text written for it, with anything JSON has no
    type for, e.g., a YAML date, written as its text."""
    text = json.dumps(
        data, indent=2, sort_keys=True, ensure_ascii=False, default=str
    )
    return text + "\n"


def write(path: str, data: Any, wdir: str | None = None) -> bool:
    """Write a part, only if it changed, so what goes by its timestamp
    doesn't redo anything, returning whether it did."""
    from calkit.core import ensure_local_dir, write_if_changed

    ensure_local_dir(wdir)
    return write_if_changed(os.path.join(wdir or ".", path), dump(data))


def get_question_item(position: int, question: Any) -> str:
    """The item naming a question's part: its name, or its 1-based
    position if it has none."""
    name = question.get("name") if isinstance(question, dict) else None
    return str(name) if name else str(position)


def get_calkit_yaml_data(
    ck_info: dict, section: str, item: str | None = None
) -> Any:
    """What a part of ``calkit.yaml`` holds, worked out from its content,
    e.g., to write the part, or for a hub to check one it can't read."""
    from calkit.references.check import get_declared_collection_paths
    from calkit.references.values import get_values_by_key

    if section == "questions":
        for position, question in enumerate(
            ck_info.get("questions") or [], start=1
        ):
            if get_question_item(position, question) == item:
                return {"position": position, "question": question}
        return None
    if section == "procedures":
        return (ck_info.get("procedures") or {}).get(item)
    if section == REFERENCE_VALUES:
        return get_values_by_key(ck_info).get(str(item))
    if section == "reference-collections":
        return get_declared_collection_paths(ck_info)
    return ck_info.get(section)


def describe(paths: list[str]) -> list[str]:
    """Paths as they're shown to people, with the parts of each file
    grouped under it, e.g., ``calkit.yaml (questions: q1, 2)``."""
    out: list[str] = []
    # Each file's parts, and where in the output it's shown, which is
    # where the first of them was
    grouped: dict[str, tuple[int, dict[str, list[str]]]] = {}
    for path in paths:
        parsed = parse_path(path)
        if parsed is None:
            out.append(path)
            continue
        source, section, item = parsed
        if source not in grouped:
            grouped[source] = (len(out), {})
            out.append(source)
        items = grouped[source][1].setdefault(section, [])
        if item is not None and item not in items:
            items.append(item)
    for source, (index, sections) in grouped.items():
        parts = "; ".join(
            f"{section}: {', '.join(items)}" if items else section
            for section, items in sections.items()
        )
        out[index] = f"{source} ({parts})"
    return out


def remove_unused(kept: set[str], wdir: str | None = None) -> None:
    """Remove parts other than ``kept``, e.g., ones a renamed stage read,
    leaving the values quoted from references, which are written with the
    files documents read rather than for stages, and the pipeline, which a
    parent project writes for its wrapper stage when this is a subproject."""
    root = os.path.join(wdir or ".", DIR)
    values_dir = os.path.join(root, CALKIT_YAML, REFERENCE_VALUES)
    kept_paths = {
        os.path.normpath(os.path.join(wdir or ".", p))
        for p in kept | {get_path(CALKIT_YAML, PIPELINE)}
    }
    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        if os.path.normpath(dirpath) == os.path.normpath(values_dir):
            continue
        for fname in filenames:
            fpath = os.path.normpath(os.path.join(dirpath, fname))
            if fname.endswith(".json") and fpath not in kept_paths:
                os.remove(fpath)
        if dirpath != root and not os.listdir(dirpath):
            os.rmdir(dirpath)
