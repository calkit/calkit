"""Typst documents: Calkit's library for showing pipeline values, figures,
tables, and files in them, and finding what they read.
"""

from __future__ import annotations

import os
import posixpath
import re
from collections.abc import Callable
from dataclasses import dataclass

# Written where each Typst file that imports it looks for it, and kept in
# Git, so the document compiles the same without Calkit
LIBRARY_FNAME = "calkit.typ"
# How the library starts, which says a file is Calkit's to rewrite
_LIBRARY_MARKER = "// Written by Calkit"
COMPONENT_KINDS = ("value", "refval", "figure", "table", "include")
# A string literal, with Typst's escapes
_STRING = r'"((?:[^"\\\n]|\\.)*)"'
_STRING_RE = re.compile(_STRING)
_CALL_RE = re.compile(
    r"\bck(?P<kind>value|refval|figure|table|include)\(\s*"
    + _STRING
    + r"(?:\s*,\s*"
    + _STRING
    + r")?"
)
_FORMAT_RE = re.compile(r"\bformat:\s*" + _STRING)
# A local file imported or included, not a package, e.g., @preview/x
_LOAD_RE = re.compile(r"#?\b(?:import|include)\s+" + r'"([^"@\n][^"\n]*)"')
_IMPORTS_LIBRARY_RE = re.compile(
    r"#?\bimport\s+\"([^\"@\n][^\"\n]*/)?" + re.escape(LIBRARY_FNAME) + r"\""
)
# Typst's own functions reading a file, given its path
READ_FUNCTIONS = (
    "image",
    "bibliography",
    "read",
    "csv",
    "json",
    "yaml",
    "toml",
    "xml",
    "cbor",
)
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\"}


@dataclass
class Component:
    """A call to one of Calkit's functions in a Typst document."""

    kind: str
    # As written: a results file or result's name for a value, a citation
    # key for a quoted one, and otherwise a file
    source: str
    # A value's key, or a quoted value's name
    key: str | None
    format: str | None
    line: int


def get_library_text() -> str:
    """Calkit's Typst library, as written beside documents."""
    import calkit.resources
    from calkit.core import stamp_version

    return stamp_version(calkit.resources.read_text("typst", LIBRARY_FNAME))


def imports_library(text: str) -> bool:
    return _IMPORTS_LIBRARY_RE.search(text) is not None


def _resolve(target: str, folder: str) -> str | None:
    """A path as Typst resolves it from a file in a folder, relative to the
    project, its root, or None if it's outside.
    """
    return _get_project_path(
        target.lstrip("/")
        if target.startswith("/")
        else posixpath.join(folder, target)
    )


def _get_project_path(path: str) -> str | None:
    """A path relative to the project, normalized, or None if it could
    reach outside, e.g., with .., a drive, or a backslash, which Windows
    takes as a separator, e.g., in a UNC path to another machine.
    """
    rel = posixpath.normpath(path)
    if (
        rel == ".."
        or rel.startswith(("../", "/"))
        or "\\" in rel
        or re.match(r"[A-Za-z]:", rel)
    ):
        return None
    return rel


def get_library_paths(text: str, path: str) -> list[str]:
    """Where a Typst file at a path, relative to the project, imports
    Calkit's library from.
    """
    found: dict[str, None] = {}
    for m in _IMPORTS_LIBRARY_RE.finditer(_strip_comments(text)):
        rel = _resolve(m.group(0).split('"')[1], posixpath.dirname(path))
        if rel is not None:
            found[rel] = None
    return list(found)


def extract_read_paths(
    text: str, path: str, functions: tuple[str, ...] = READ_FUNCTIONS
) -> list[str]:
    """The files a Typst file at a path reads with Typst's own functions,
    e.g., ``image`` or ``csv``, where the path is written out, or a list of
    them is, e.g., for ``bibliography``, relative to the project.
    """
    names = "|".join(functions)
    stripped = _strip_comments(text)
    targets = [
        _unescape(m.group(1))
        for m in re.finditer(
            rf"(?<![\w.-])(?:{names})\(\s*" + _STRING, stripped
        )
    ]
    for m in re.finditer(
        rf"(?<![\w.-])(?:{names})\(\s*\(([^()]*)\)", stripped
    ):
        targets += [_unescape(s) for s in _STRING_RE.findall(m.group(1))]
    found: dict[str, None] = {}
    for target in targets:
        rel = _resolve(target, posixpath.dirname(path)) if target else None
        if rel is not None:
            found[rel] = None
    return list(found)


def _unescape(text: str) -> str:
    return re.sub(
        r"\\(.)", lambda m: _ESCAPES.get(m.group(1), m.group(1)), text
    )


def _strip_comments(text: str) -> str:
    """Text with comments blanked, keeping lines where they were."""
    out = re.sub(
        r"/\*.*?\*/",
        lambda m: re.sub(r"[^\n]", " ", m.group(0)),
        text,
        flags=re.DOTALL,
    )
    # Not // in a string, or a URL, which Typst links in markup
    return re.sub(
        r'^((?:(?<=http:)//|(?<=https:)//|[^"\n/]|"(?:[^"\\\n]|\\.)*"'
        r"|/(?!/))*)(?<!http:)(?<!https:)//[^\n]*",
        r"\1",
        out,
        flags=re.M,
    )


def extract_components(text: str) -> list[Component]:
    """Calls to Calkit's functions whose arguments are written out, which
    can span lines.
    """

    def get_call_end(start: int, limit: int) -> int:
        # Where the call's parentheses close, past any in strings, looking
        # no further than the next call, so a document full of unclosed
        # ones takes no longer than one
        depth = 0
        i = start
        while i < limit:
            c = stripped[i]
            if c == '"':
                m = _STRING_RE.match(stripped, i, limit)
                i = m.end() if m else i + 1
                continue
            if c in "([{":
                depth += 1
            elif c in ")]}":
                depth -= 1
                if depth == 0:
                    return i
            i += 1
        return limit

    stripped = _strip_comments(text)
    found = []
    calls = list(_CALL_RE.finditer(stripped))
    for m, after in zip(calls, calls[1:] + [None]):
        limit = len(stripped) if after is None else after.start()
        end = get_call_end(m.start("kind") + len(m.group("kind")), limit)
        fmt = _FORMAT_RE.search(stripped, m.end(), end)
        found.append(
            Component(
                kind=m.group("kind"),
                source=_unescape(m.group(2)),
                key=None if m.group(3) is None else _unescape(m.group(3)),
                format=None if fmt is None else _unescape(fmt.group(1)),
                line=stripped.count("\n", 0, m.start()) + 1,
            )
        )
    return found


def get_results_path(
    source: str, results: dict[str, str | tuple[str, str]] | None = None
) -> str | None:
    """The file a value reads, from its source as written, as the library
    finds it, or None if it's outside the project.
    """
    path = source
    ext = posixpath.splitext(source)[1].lower()
    if ext not in (".json", ".yaml", ".yml", ".toml", ".ipynb"):
        named = (results or {}).get(source, source)
        path = named[0] if isinstance(named, tuple) else named
    if path.lower().endswith(".ipynb"):
        path = (
            ".calkit/notebooks/outputs/"
            + posixpath.normpath(path)
            + "/values.json"
        )
    return _get_project_path(path.lstrip("/"))


def get_component_path(
    component: Component,
    results: dict[str, str | tuple[str, str]] | None = None,
    entities: dict | None = None,
) -> str | None:
    """The project file a component reads, relative to the project, with
    a figure or table named as ``entities`` has it, as
    ``calkit.entities.get_entities`` returns them.
    """
    from urllib.parse import quote

    if component.kind == "value":
        return get_results_path(component.source, results)
    if component.kind == "refval":
        return (
            ".calkit/local/file-parts/calkit.yaml/reference-values/"
            + quote(component.source, safe="")
            + ".json"
        )
    entity = (entities or {}).get(component.kind, {}).get(component.source)
    if entity is not None:
        return _get_project_path(entity.path)
    return _get_project_path(component.source.lstrip("/"))


def extract_loaded_paths(
    text: str,
    document_path: str,
    wdir: str | None = None,
    read: Callable[[str], str | None] | None = None,
) -> list[str]:
    """The project's Typst files a document imports or includes, and theirs
    in turn, relative to the project, other than Calkit's library.

    Each loaded file is read with ``read``, given its path relative to the
    project, where given, e.g., from a Git tree, or else from ``wdir``.
    """
    found: list[str] = []
    seen: set[str] = set()

    def read_file(rel: str) -> str | None:
        if read is not None:
            return read(rel)
        try:
            with open(os.path.join(wdir or "", rel), encoding="utf-8") as f:
                return f.read()
        except (OSError, UnicodeDecodeError):
            return None

    def walk(text: str, path: str) -> None:
        folder = posixpath.dirname(path)
        for m in _LOAD_RE.finditer(_strip_comments(text)):
            rel = _resolve(m.group(1), folder)
            if (
                rel is None
                or posixpath.basename(rel) == LIBRARY_FNAME
                or rel in seen
            ):
                continue
            seen.add(rel)
            found.append(rel)
            loaded = read_file(rel)
            if loaded is not None:
                walk(loaded, rel)

    walk(text, document_path)
    return found


def write_library(path: str, wdir: str | None = None) -> bool:
    """Write the library at a path, unless something other than Calkit
    wrote what's there, e.g., someone's own ``calkit.typ``, or it's a link,
    returning whether it's there.

    It's left alone if it's already right, apart from the version that
    wrote it, so its timestamp doesn't change, or if a newer Calkit wrote it.
    """
    import warnings

    from calkit.core import is_path_within, stamp_version, written_by_newer

    fpath = os.path.join(wdir or "", path)
    content = get_library_text()
    # Never through a link, which could point outside the project
    if os.path.islink(fpath) or not is_path_within(
        os.path.realpath(os.path.dirname(fpath) or "."),
        os.path.realpath(wdir or "."),
    ):
        return False
    try:
        with open(fpath, encoding="utf-8") as f:
            existing = f.read()
    except FileNotFoundError:
        existing = None
    except (OSError, UnicodeDecodeError):
        return False
    if existing == content:
        return True
    if existing is not None:
        if not existing.startswith(_LIBRARY_MARKER):
            return False
        if written_by_newer(existing):
            warnings.warn(
                f"{fpath} was written by a newer Calkit; run 'calkit upgrade'"
            )
            return True
        if stamp_version(existing) == content:
            return True
    os.makedirs(os.path.dirname(fpath) or ".", exist_ok=True)
    with open(fpath, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)
    return True
