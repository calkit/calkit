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

A stage can also name parts of other files as inputs, with the key as the
section, or ``*`` for all of the file, compared as data: those of YAML, JSON,
and TOML files, and the functions, classes, and variables of Python ones.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import posixpath
import urllib.parse
from typing import Any

DIR = ".calkit/local/file-parts"
CALKIT_YAML = "calkit.yaml"
REFERENCE_VALUES = "reference-values"
PIPELINE = "pipeline"
# The section for all of a file, compared as data
WHOLE_FILE = "*"
DATA_SUFFIXES = (".yaml", ".yml", ".json", ".toml")
PYTHON_SUFFIX = ".py"
# What each source's parts were last made from, so unchanged ones aren't read
STATE_PATH = ".calkit/local/file-part-sources.json"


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


def to_source(path: str) -> str:
    """The file a part was taken from, or ``path`` itself if it isn't a part
    of a file that can be shown in its place, i.e., anything but a
    ``calkit.yaml``, whose parts are bookkeeping."""
    parsed = parse_path(path)
    if parsed is None or posixpath.basename(parsed[0]) == CALKIT_YAML:
        return path
    return parsed[0]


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

    if section == "questions" and item is not None:
        for position, question in enumerate(
            ck_info.get("questions") or [], start=1
        ):
            if get_question_item(position, question) == item:
                return {"position": position, "question": question}
        return None
    if section == "procedures" and item is not None:
        return (ck_info.get("procedures") or {}).get(item)
    if section == REFERENCE_VALUES:
        return get_values_by_key(ck_info).get(str(item))
    if section == "reference-collections":
        return get_declared_collection_paths(ck_info)
    if item is None and section not in ck_info:
        try:
            return get_key_data(ck_info, section)
        except KeyError:
            return None
    return ck_info.get(section)


def get_key_data(data: Any, key: str) -> Any:
    """What ``key`` holds in a file's data, with nested keys joined by dots
    and integers indexing into lists, or all of it for ``WHOLE_FILE``.
    Raises ``KeyError`` if it isn't there."""
    from calkit.questions import resolve_key

    def name_keys(node: Any) -> Any:
        # YAML's keys can be, e.g., numbers, which a key's text can't match
        # and which JSON can't sort among strings
        if isinstance(node, dict):
            return {str(k): name_keys(v) for k, v in node.items()}
        if isinstance(node, list):
            return [name_keys(v) for v in node]
        return node

    data = name_keys(data)
    return data if key == WHOLE_FILE else resolve_key(data, key)


def get_python_data(text: str, key: str) -> dict[str, str]:
    """Checksums of the code behind a module's function, class, or variable,
    by the name each piece defines, or of all of it for ``WHOLE_FILE``.

    Comments, formatting, and docstrings don't count, though a file that
    reads ``__doc__`` keeps its docstrings. Besides the object's own
    definition, they cover what it uses from the rest of the file, and what
    that uses, along with code that runs whenever the file is imported, since
    any of it can change what the object does. Imports are covered as
    written, not what they import. Raises ``KeyError`` if the file doesn't
    define ``key`` at its top level, and ``SyntaxError`` if it isn't valid.
    """
    keep_docstrings = "__doc__" in text

    def is_docstring(node: Any) -> bool:
        return (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        )

    def normalize(node: Any) -> Any:
        # Not ast.dump or ast.unparse, whose output differs between versions
        # of Python, so machines would disagree
        if isinstance(node, ast.Constant):
            constant = node.value
            return [
                type(constant).__name__,
                constant if isinstance(constant, str) else repr(constant),
            ]
        if isinstance(node, list):
            return [normalize(n) for n in node]
        if not isinstance(node, ast.AST):
            return node
        fields = {}
        for name, value in ast.iter_fields(node):
            if name in ("ctx", "type_comment", "type_ignores"):
                continue
            if name == "body" and not keep_docstrings:
                if (
                    isinstance(value, list)
                    and value
                    and is_docstring(value[0])
                ):
                    value = value[1:]
            if value is not None and value != []:
                fields[name] = normalize(value)
        return [type(node).__name__, fields]

    def checksum(nodes: list) -> str:
        content = json.dumps([normalize(n) for n in nodes], sort_keys=True)
        return "sha256:" + hashlib.sha256(content.encode()).hexdigest()

    def get_root_name(node: Any) -> str | None:
        while isinstance(node, (ast.Attribute, ast.Subscript, ast.Starred)):
            node = node.value
        return node.id if isinstance(node, ast.Name) else None

    def is_main_guard(node: Any) -> bool:
        return (
            isinstance(node, ast.If)
            and not node.orelse
            and isinstance(node.test, ast.Compare)
            and isinstance(node.test.left, ast.Name)
            and node.test.left.id == "__name__"
            and len(node.test.ops) == 1
            and isinstance(node.test.ops[0], ast.Eq)
            and isinstance(node.test.comparators[0], ast.Constant)
            and node.test.comparators[0].value == "__main__"
        )

    module = ast.parse(text)
    if key == WHOLE_FILE:
        return {key: checksum([module])}
    definitions: dict[str, list] = {}
    imported: set[str] = set()
    local_names = {
        n.id if isinstance(n, ast.Name) else n.name
        for node in module.body
        for n in [node, *getattr(node, "targets", [])]
        if isinstance(
            n,
            (ast.Name, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef),
        )
    }
    # Code that isn't a definition runs on import, whatever is used from it
    always: list = []
    for node in module.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                # On its own, so importing something else alongside it
                # doesn't count
                alone = (
                    ast.Import(names=[alias])
                    if isinstance(node, ast.Import)
                    else ast.ImportFrom(
                        module=node.module, names=[alias], level=node.level
                    )
                )
                # These change how the file is read, or what any name is
                if alias.name == "*" or (
                    isinstance(node, ast.ImportFrom)
                    and node.module == "__future__"
                ):
                    always.append(alone)
                    continue
                name = alias.asname or alias.name.split(".")[0]
                imported.add(name)
                definitions.setdefault(name, []).append(alone)
            continue
        if isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
        ):
            definitions.setdefault(node.name, []).append(node)
            # A decorator from this file can, e.g., add it to a registry
            if any(
                get_root_name(d.func if isinstance(d, ast.Call) else d)
                in local_names
                for d in node.decorator_list
            ):
                always.append(node)
            continue
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = (
                node.targets if isinstance(node, ast.Assign) else [node.target]
            )
            names: list[str | None] = []
            for target in targets:
                parts = (
                    target.elts
                    if isinstance(target, (ast.Tuple, ast.List))
                    else [target]
                )
                for part in parts:
                    root = get_root_name(part)
                    # Setting something in another module, e.g., rcParams,
                    # can change what's called from anywhere
                    if not isinstance(part, ast.Name) and root in imported:
                        root = None
                    names.append(root)
            if None not in names:
                for target_name in dict.fromkeys(names):
                    definitions.setdefault(str(target_name), []).append(node)
                continue
        if type(node).__name__ == "TypeAlias":
            alias_name = get_root_name(getattr(node, "name", None))
            definitions.setdefault(str(alias_name), []).append(node)
        elif not is_main_guard(node) and not is_docstring(node):
            always.append(node)
    if key not in definitions:
        raise KeyError(key)
    used: set[str] = set()
    pending = [key]
    nodes = list(always)
    while pending or nodes:
        while nodes:
            for child in ast.walk(nodes.pop()):
                if isinstance(child, ast.Name) and child.id in definitions:
                    pending.append(child.id)
                elif isinstance(child, ast.Constant) and isinstance(
                    child.value, str
                ):
                    # An annotation or a name looked up by its text
                    if child.value in definitions:
                        pending.append(child.value)
        while pending:
            name = pending.pop()
            if name not in used:
                used.add(name)
                nodes += definitions[name]
    out = {name: checksum(definitions[name]) for name in used}
    if always:
        out[WHOLE_FILE] = checksum(always)
    return out


def get_source_data(content: bytes, source: str, key: str) -> Any:
    """What a part of a file other than ``calkit.yaml`` holds, worked out
    from the file's content. Raises ``ValueError``, saying what's wrong, if
    the file can't be read or has no such key."""
    from calkit.core import _load_yaml_readonly
    from calkit.questions import parse_evidence_text

    suffix = posixpath.splitext(source)[1].lower()
    try:
        # Any byte order mark and line endings are formatting too
        text = content.decode("utf-8-sig").replace("\r\n", "\n")
        if suffix == PYTHON_SUFFIX:
            return get_python_data(text, key)
        if suffix in (".yaml", ".yml"):
            data = _load_yaml_readonly(text)
        else:
            data = parse_evidence_text(text, source)
        return get_key_data(data, key)
    except KeyError:
        what = (
            "doesn't define" if suffix == PYTHON_SUFFIX else "doesn't have key"
        )
        raise ValueError(f"{source} {what} '{key}'") from None
    except Exception as e:
        raise ValueError(f"Can't read {source}: {e}") from e


def write_from_sources(parts: list[str], wdir: str | None = None) -> None:
    """Write parts of files other than ``calkit.yaml``, reading only files
    that changed, by their size and timestamp, since they were last made.

    One whose file is missing is removed, so what depends on it is missing
    an input, as it would be with the whole file.
    """
    from calkit import __version__
    from calkit.core import write_if_changed

    root = wdir or "."
    state_path = os.path.join(root, STATE_PATH)
    if not parts and not os.path.exists(state_path):
        return
    try:
        with open(state_path, encoding="utf-8") as f:
            old = json.load(f)
        # Another version may read files differently
        if old.get("version") != __version__:
            old = {}
    except (OSError, ValueError, AttributeError):
        old = {}
    old_sources = old.get("sources") or {}
    by_source: dict[str, list[str]] = {}
    for part in parts:
        parsed = parse_path(part)
        if parsed is not None:
            by_source.setdefault(parsed[0], []).append(part)
    sources = {}
    for source, source_parts in by_source.items():
        fpath = os.path.join(root, source)
        try:
            stat = os.stat(fpath)
        except OSError:
            for part in source_parts:
                if os.path.exists(os.path.join(root, part)):
                    os.remove(os.path.join(root, part))
            continue
        state = {
            "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
            "parts": sorted(source_parts),
        }
        sources[source] = state
        if state == old_sources.get(source) and all(
            os.path.isfile(os.path.join(root, p)) for p in source_parts
        ):
            continue
        with open(fpath, "rb") as f:
            content = f.read()
        for part in source_parts:
            _, key, _ = parse_path(part) or ("", WHOLE_FILE, None)
            write(part, get_source_data(content, source, key), wdir=wdir)
    write_if_changed(
        state_path,
        json.dumps(
            {"version": __version__, "sources": sources},
            indent=2,
            sort_keys=True,
        )
        + "\n",
    )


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
        if section == WHOLE_FILE:
            continue
        items = grouped[source][1].setdefault(section, [])
        if item is not None and item not in items:
            items.append(item)
    for source, (index, sections) in grouped.items():
        parts = "; ".join(
            f"{section}: {', '.join(items)}" if items else section
            for section, items in sections.items()
        )
        if parts:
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
