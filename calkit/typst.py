"""Typst documents: Calkit's library for showing pipeline values, figures,
tables, and files in them, and finding what they read.
"""

from __future__ import annotations

import os
import posixpath
import re
from collections.abc import Callable
from dataclasses import dataclass

# Written beside each document that imports it, and kept in Git, so the
# document compiles the same without Calkit
LIBRARY_FNAME = "calkit.typ"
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
    r"#?\bimport\s+\"(?:[^\"\n]*/)?" + re.escape(LIBRARY_FNAME) + r"\""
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

    return calkit.resources.read_text("typst", LIBRARY_FNAME)


def imports_library(text: str) -> bool:
    return _IMPORTS_LIBRARY_RE.search(text) is not None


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
    # Not // in a string, e.g., a URL
    return re.sub(
        r'^((?:[^"\n/]|"(?:[^"\\\n]|\\.)*"|/(?!/))*)//[^\n]*',
        r"\1",
        out,
        flags=re.M,
    )


def extract_components(text: str) -> list[Component]:
    """Calls to Calkit's functions whose arguments are written out, which
    can span lines.
    """

    def get_call_end(start: int) -> int:
        # Where the call's parentheses close, past any in strings
        depth = 0
        i = start
        while i < len(stripped):
            c = stripped[i]
            if c == '"':
                m = _STRING_RE.match(stripped, i)
                i = m.end() if m else i + 1
                continue
            if c in "([{":
                depth += 1
            elif c in ")]}":
                depth -= 1
                if depth == 0:
                    return i
            i += 1
        return len(stripped)

    stripped = _strip_comments(text)
    found = []
    for m in _CALL_RE.finditer(stripped):
        end = get_call_end(m.start("kind") + len(m.group("kind")))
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
) -> str:
    """The file a value reads, from its source as written, as the library
    finds it.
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
    return posixpath.normpath(path.lstrip("/"))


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
        return entity.path
    return posixpath.normpath(component.source.lstrip("/"))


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
            target = m.group(1)
            rel = posixpath.normpath(
                target.lstrip("/")
                if target.startswith("/")
                else posixpath.join(folder, target)
            )
            if posixpath.basename(rel) == LIBRARY_FNAME or rel in found:
                continue
            if rel == ".." or rel.startswith("../"):
                continue
            found.append(rel)
            loaded = read_file(rel)
            if loaded is not None:
                walk(loaded, rel)

    walk(text, document_path)
    return found


def write_library(document_path: str, wdir: str | None = None) -> None:
    """Write the library beside a document, leaving it alone if it's already
    right so its timestamp doesn't change.
    """
    rel = posixpath.join(posixpath.dirname(document_path), LIBRARY_FNAME)
    fpath = os.path.join(wdir or "", rel)
    content = get_library_text()
    try:
        with open(fpath, encoding="utf-8") as f:
            if f.read() == content:
                return
    except OSError:
        pass
    os.makedirs(os.path.dirname(fpath) or ".", exist_ok=True)
    with open(fpath, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)
