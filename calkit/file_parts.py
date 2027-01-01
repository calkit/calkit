"""Parts of a project's files, written on their own for stages to depend on.

DVC hashes a dependency as a whole file, so a stage that reads one section
of a file, e.g., the questions in ``calkit.yaml``, would go out of date
whenever anything else in it changed. Compiling the pipeline instead writes
each part a stage reads to a file of its own, which the stage depends on.

A part holds the section's data rather than its text, so comments and
formatting, which don't change what it means, don't change the part. Data
is written as JSON, the same on every machine, so a stage's lock matches
between them.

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
A range of any text file's lines, compared as text, is ``*lines:<range>``,
e.g., ``*lines:12-40``, and the lines between a fragment's markers are
``*fragment:<name>``. Keys can't otherwise start with ``*``.

What a Markdown file includes from another is named as the include names it,
e.g., ``section=install``, or ``all`` for all of the file, or, from a file
with keys of its own, ``*include:section=install`` or ``*include:*``; see
``calkit.markdown.read_include_part``.
"""

from __future__ import annotations

import ast
import builtins
import datetime
import functools
import hashlib
import json
import os
import posixpath
import re
import urllib.parse
import warnings
from collections import Counter
from collections.abc import Callable
from typing import Any

DIR = ".calkit/local/file-parts"
CALKIT_YAML = "calkit.yaml"
REFERENCE_VALUES = "reference-values"
PIPELINE = "pipeline"
# The section for all of a file, compared as data
WHOLE_FILE = "*"
# What starts the section for a range of a file's lines
LINES = "*lines:"
# What starts the section for a fragment, i.e., the lines between its markers
FRAGMENT = "*fragment:"
# What starts the section for what a Markdown file includes from one whose
# sections are otherwise keys
INCLUDE = "*include:"
# The section for all of a file a Markdown one includes, without keys
INCLUDE_ALL = "all"
MARKDOWN_SUFFIXES = (".md", ".markdown")
TEX_SUFFIX = ".tex"
# A key a stage names in calkit.yaml, told apart from the parts of it Calkit
# itself has stages depend on, which don't hold just what the file does
KEY = "*key:"
DATA_SUFFIXES = (".yaml", ".yml", ".json", ".toml")
PYTHON_SUFFIX = ".py"
# The most values to read from a YAML file, counting each use of an anchor
MAX_NODES = 2_000_000
# The longest a part of a part's path can be, under what file systems allow
MAX_NAME_LENGTH = 200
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


def get_input_section(source: str, key: str) -> str:
    """The section for a key a stage lists as an input."""
    if posixpath.basename(source) != CALKIT_YAML or key.startswith("*"):
        return key
    return KEY + key


def has_keys(source: str) -> bool:
    """Whether a file's sections are its keys, or the names it defines."""
    suffix = posixpath.splitext(source)[1].lower()
    return suffix in (PYTHON_SUFFIX, *DATA_SUFFIXES)


def get_include_section(source: str, part: str) -> str:
    """The section for a part of a file a Markdown one includes, e.g.,
    ``section=install``, or ``*`` for all of it."""
    if has_keys(source):
        return INCLUDE + part
    return INCLUDE_ALL if part == WHOLE_FILE else part


def get_include_part(source: str, section: str) -> str | None:
    """The part of a file a Markdown one includes that a section is for, or
    ``None`` if it's for something else."""
    if section.startswith(INCLUDE):
        return section.removeprefix(INCLUDE)
    if section.startswith("*") or has_keys(source):
        return None
    return WHOLE_FILE if section == INCLUDE_ALL else section


def is_from_source(source: str, section: str) -> bool:
    """Whether a part holds what its file does, so it can be worked out from
    the file alone, i.e., any but the parts of a ``calkit.yaml`` Calkit has
    stages depend on."""
    return section.startswith("*") or posixpath.basename(source) != CALKIT_YAML


def get_lines_key(lines: int | str) -> str:
    """The section for a range of a file's lines, e.g., ``*lines:12-40`` for
    ``"12-40"``, or ``*lines:7`` for ``7``. Raises ``ValueError`` if it isn't
    a range of lines."""
    text = str(lines).strip()
    m = re.fullmatch(r"(\d+)(?:\s*-\s*(\d+))?", text)
    if m is None or isinstance(lines, bool):
        raise ValueError(
            f"lines '{lines}' should be a line number or a range, e.g., '12-40'"
        )
    start, end = int(m.group(1)), int(m.group(2) or m.group(1))
    if start < 1 or end < start:
        raise ValueError(
            f"lines '{lines}' should count from 1, with the first one first"
        )
    return f"{LINES}{start}" if start == end else f"{LINES}{start}-{end}"


def parse_lines_key(key: str) -> tuple[int, int] | None:
    """The first and last line of a section for a range of lines, or
    ``None`` for any other section."""
    m = re.fullmatch(re.escape(LINES) + r"(\d+)(?:-(\d+))?", key)
    if m is None:
        return None
    return int(m.group(1)), int(m.group(2) or m.group(1))


def describe_key(key: str) -> str:
    """A section as it's shown to people, e.g., ``lines 12-40``."""
    lines = parse_lines_key(key)
    if lines is None:
        if key.startswith(FRAGMENT):
            return f"fragment={key.removeprefix(FRAGMENT)}"
        return key.removeprefix(KEY).removeprefix(INCLUDE)
    start, end = lines
    return f"line {start}" if start == end else f"lines {start}-{end}"


def get_lines(text: str, key: str) -> list[str]:
    """The lines a section names, from a file's text. Raises ``KeyError``
    if the file doesn't have them all."""
    lines = parse_lines_key(key)
    assert lines is not None
    start, end = lines
    all_lines = text.split("\n")
    if all_lines and all_lines[-1] == "":
        all_lines.pop()
    if end > len(all_lines):
        raise KeyError(key)
    return all_lines[start - 1 : end]


# A fragment's markers are comments on lines of their own, in any language
# whose comments start with one of these
_FRAGMENT_MARKER_RE = re.compile(
    r"^\s*(?:#+|%+|//+|--+|!+|;+|/\*+|<!--)\s*(?P<end>/?)calkit fragment\b"
    r"(?P<attrs>.*?)\s*(?:\*/|-->)?\s*$"
)
# What in LaTeX isn't commands to run, or is one that's only a character
_TEX_NOT_CODE_RE = re.compile(
    r"\\begin\s*\{(verbatim\*?|[BLV]?Verbatim\*?|lstlisting|minted|comment"
    r"|alltt|filecontents\*?|tcblisting)\}.*?\\end\s*\{\1\}"
    r"|\\iffalse(?![A-Za-z]).*?\\fi(?![A-Za-z])"
    r"|\\end\s*\{document\}.*"
    r"|\\verb\*?([^A-Za-z\s*])[^\n]*?\2"
    # Where a % isn't a comment
    r"|\\(?:url|href|path)\s*\{[^{}\n]*\}"
    r"|\\.|%[^\n]*",
    re.DOTALL,
)
# calkit.sty's environment for marking one in LaTeX
_TEX_FRAGMENT_RE = re.compile(
    r"\\begin\s*\{ckfragment\}\s*\{(?P<name>[^{}]*)\}"
    r"|\\end\s*\{ckfragment\}"
)


def read_fragments(text: str, source: str) -> dict[str, list[str]]:
    """The lines of each fragment marked in a file's text, by name, e.g.::

        # calkit fragment name=fit
        ...
        # /calkit fragment

    Fragments can be nested, and their markers aren't part of any. Raises
    ``ValueError`` if a marker can't be read, or a fragment isn't ended or
    is marked twice.

    In LaTeX, they can be ``ckfragment`` environments instead.
    """
    import calkit.markdown
    from calkit.markdown import check_name, parse_attrs

    # A Markdown file's can be in examples, which are left alone
    if source.lower().endswith(MARKDOWN_SUFFIXES):
        return calkit.markdown.read_fragments(text, source)
    fragments: dict[str, list[str]] = {}
    names: list[str] = []
    for n, line in enumerate(text.removesuffix("\n").split("\n"), start=1):
        m = _FRAGMENT_MARKER_RE.match(line)
        if m is None:
            for name in names:
                fragments[name].append(line)
            continue
        if m.group("end"):
            if not names:
                raise ValueError(
                    f"{source}:{n}: '/calkit fragment' ends no fragment"
                )
            names.pop()
            continue
        try:
            attrs = parse_attrs(m.group("attrs"))
        except ValueError as e:
            raise ValueError(f"{source}:{n}: {e}") from e
        if set(attrs) != {"name"} or isinstance(attrs["name"], bool):
            raise ValueError(
                f"{source}:{n}: 'calkit fragment' takes a name and nothing "
                "else, e.g., 'calkit fragment name=fit'"
            )
        name = str(attrs["name"])
        check_name(name, "Fragment", source, n)
        if name in fragments:
            raise ValueError(
                f"{source}:{n}: fragment '{name}' is already marked; names "
                "must be unique in a file"
            )
        fragments[name] = []
        names.append(name)
    if names:
        raise ValueError(
            f"{source}: fragment '{names[-1]}' is not ended; add a "
            "'/calkit fragment' comment after its last line"
        )
    if source.lower().endswith(TEX_SUFFIX):
        for name, lines in read_tex_fragments(text, source).items():
            if name in fragments:
                raise ValueError(
                    f"{source}: fragment '{name}' is marked twice; names "
                    "must be unique in a file"
                )
            fragments[name] = lines
    return fragments


def read_tex_fragments(text: str, source: str) -> dict[str, list[str]]:
    """The lines of each ``ckfragment`` environment in a LaTeX file's text, by
    name, e.g.::

        \\begin{ckfragment}{fit}
        ...
        \\end{ckfragment}

    One can also start or end within a line. As in ``read_fragments``, the
    commands of those nested in it aren't part of it.
    """
    from calkit.markdown import check_name

    def blank(m: re.Match[str]) -> str:
        if m.group().startswith("\\") and len(m.group()) == 2:
            return m.group()
        # Only a comment leaves a line that looks empty
        filler = " " if m.group().startswith("%") else "x"
        return re.sub(r"[^\n]", filler, m.group())

    # What isn't run is written over, so everything else stays where it is
    code = _TEX_NOT_CODE_RE.sub(blank, text)
    fragments: dict[str, list[str]] = {}
    # Each open one's name, line, and what's been read of it
    opened: list[tuple[str, int, list[str]]] = []
    position = 0
    for m in _TEX_FRAGMENT_RE.finditer(code):
        n = code.count("\n", 0, m.start()) + 1
        # What the commands skip goes with them: the rest of a line they end,
        # with its comment, its indentation, and before the end of one, its
        # last space or line break, unless that would join lines with a
        # comment or paragraph break between them
        start, end = m.span()
        line_start = code.rfind("\n", 0, start) + 1
        next_line = code.find("\n", end) + 1 or len(code)
        starts_line = not code[line_start:start].strip()
        ends_line = not code[end:next_line].strip()
        if starts_line:
            start = line_start
        if ends_line and (starts_line or m.group("name") is not None):
            end = next_line
        elif m.group("name") is not None:
            end += len(text[end:]) - len(text[end:].lstrip(" \t"))
        else:
            last_line = code.rfind("\n", 0, max(line_start - 1, 0)) + 1
            before = text[last_line:line_start]
            if not starts_line:
                start = max(position, line_start, len(text[:start].rstrip()))
            elif before.strip() and before == code[last_line:line_start]:
                start = max(position, line_start - 1)
        for _, _, read in opened:
            read.append(text[position:start])
        position = end
        name = m.group("name")
        if name is None:
            if not opened:
                raise ValueError(
                    f"{source}:{n}: \\end{{ckfragment}} ends no fragment"
                )
            name, _, read = opened.pop()
            fragments[name] = "".join(read).removesuffix("\n").split("\n")
            continue
        name = name.strip()
        check_name(name, "Fragment", source, n)
        if name in fragments or any(name == other for other, _, _ in opened):
            raise ValueError(
                f"{source}:{n}: fragment '{name}' is already marked; names "
                "must be unique in a file"
            )
        opened.append((name, n, []))
    if opened:
        name, n, _ = opened[-1]
        raise ValueError(
            f"{source}:{n}: fragment '{name}' is not ended; add "
            "\\end{ckfragment} after it"
        )
    return fragments


def get_fragment(
    fragments: dict[str, list[str]], source: str, name: str
) -> list[str]:
    """The lines of a file's fragment, raising ``ValueError``, saying which
    there are, if there's none by that name."""
    if name not in fragments:
        known = ", ".join(sorted(fragments)) or "none"
        raise ValueError(
            f"{source} has no fragment '{name}' (fragments: {known})"
        )
    return fragments[name]


def find_moved_lines(text: str, key: str, old: list[str]) -> str | None:
    """Where lines a section had before are now, as a section, if they
    aren't where it says anymore, but are, unchanged, somewhere else in the
    file. ``None`` if they're where it says, or nowhere."""
    try:
        if get_lines(text, key) == old:
            return None
    except KeyError:
        pass
    all_lines = text.split("\n")
    # Blank lines are everywhere, so finding them says nothing
    if not any(line.strip() for line in old):
        return None
    for start in range(len(all_lines) - len(old) + 1):
        if all_lines[start : start + len(old)] == old:
            return get_lines_key(f"{start + 1}-{start + len(old)}")
    return None


def to_source(path: str, calkit_yaml: bool = False) -> str:
    """The file a part was taken from, or ``path`` itself if it isn't a part
    of a file that can be shown in its place, i.e., anything but a
    ``calkit.yaml``, whose parts are bookkeeping, unless ``calkit_yaml``."""
    parsed = parse_path(path)
    if parsed is None:
        return path
    source = posixpath.normpath(parsed[0])
    if posixpath.basename(source) == CALKIT_YAML and not calkit_yaml:
        return path
    return source


def dump(data: Any, sort_keys: bool = True) -> str:
    """A part's data as the text written for it, with anything JSON has no
    type for, e.g., a YAML date, written as its text."""

    def default(value: Any) -> str:
        if isinstance(value, datetime.datetime):
            # Loaders differ in whether one with a time zone keeps it or is
            # in UTC
            if value.tzinfo is not None:
                value = value.astimezone(datetime.timezone.utc)
            return datetime.datetime.isoformat(
                value.replace(tzinfo=None), sep=" "
            )
        return str(value)

    def name_keys(node: Any) -> Any:
        if isinstance(node, dict):
            return {str(k): name_keys(v) for k, v in node.items()}
        return [name_keys(v) for v in node] if type(node) is list else node

    def get_text(data: Any, ensure_ascii: bool = False) -> str:
        return json.dumps(
            data,
            indent=2,
            sort_keys=sort_keys,
            ensure_ascii=ensure_ascii,
            default=default,
        )

    try:
        text = get_text(data)
    except TypeError:
        # YAML's keys can be, e.g., numbers, which don't sort among text
        data = name_keys(data)
        text = get_text(data)
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        # Half of a character JSON writes as two escapes
        text = get_text(data, ensure_ascii=True)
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
    return ck_info.get(section)


def get_named_key(data: Any, key: str) -> Any:
    """What ``key`` holds in a file's data, with nested keys joined by dots
    and integers indexing into lists, or all of it for ``WHOLE_FILE``.
    Raises ``KeyError`` if it isn't there."""
    from calkit.questions import resolve_key

    if key == WHOLE_FILE:
        return data
    return resolve_key(data, key, by_name=_get_by_name)


def _mark(kind: str, value: Any) -> dict:
    """A value JSON has no type for, told apart from any it does."""
    return {"": [kind, value]}


def _mark_key(key: Any) -> str:
    """A mapping's key as text, told apart from a different type's."""
    if not isinstance(key, str):
        return "!" + json.dumps(key)
    return "!" + key if not key or key.startswith("!") else key


def _get_by_name(node: dict) -> dict:
    """A mapping made with the above by its keys' text, as a person names
    them."""
    if "" in node:
        _, node = node[""]
        if not isinstance(node, dict):
            return {}
    out: dict = {}
    for key, value in node.items():
        name = key
        if key.startswith("!!") or key == "!":
            name = key[1:]
        elif key.startswith("!"):
            name = json.loads(key[1:])
            if isinstance(name, dict) and "" in name:
                _, name = name[""]
            if not isinstance(name, str):
                name = json.dumps(name)
        if name in out:
            raise ValueError(f"two keys are named '{name}'")
        out[name] = value
    return out


def _mark_data(data: Any) -> Any:
    """Data from JSON or TOML, with what JSON has no type for marked."""
    if isinstance(data, dict):
        return {_mark_key(k): _mark_data(v) for k, v in data.items()}
    if isinstance(data, list):
        return [_mark_data(v) for v in data]
    if data is None or isinstance(data, (str, int, float)):
        return data
    return _mark(type(data).__name__, str(data))


def read_yaml(text: str) -> Any:
    """A YAML file's data, as JSON can hold it, in the file's order, since
    code can go through it in that order.

    It's worked out without choosing a version of YAML: a value PyYAML, which
    follows 1.1, and Calkit, which follows 1.2, read differently, e.g.,
    ``1e-5`` or ``no``, is marked and kept as its text, so it isn't taken for
    what only one of them reads it as.
    """
    import yaml

    from calkit.core import _YamlLoader

    loaders = [_YamlLoader(""), yaml.SafeLoader("")]
    scalars: dict[str, Any] = {}
    count = 0

    def read_plain(text: str) -> Any:
        values = []
        for loader in loaders:
            tag = loader.resolve(yaml.ScalarNode, text, (True, False))
            try:
                values.append(
                    loader.construct_object(yaml.ScalarNode(tag, text))
                )
            except Exception:
                values.append(text)
        value = values[0]
        if repr(value) != repr(values[1]):
            return _mark("plain", text)
        if value is None or isinstance(value, (str, int, float)):
            return value
        return _mark(type(value).__name__, str(value))

    def read(node: Any) -> Any:
        nonlocal count
        count += 1
        # Aliases can make a small file mean an enormous one
        if count > MAX_NODES:
            raise ValueError("it holds too much data")
        if isinstance(node, yaml.ScalarNode):
            if node.style:
                value: Any = node.value
                implicit = "tag:yaml.org,2002:str"
            else:
                if node.value not in scalars:
                    scalars[node.value] = read_plain(node.value)
                value = scalars[node.value]
                implicit = loaders[0].resolve(
                    yaml.ScalarNode, node.value, (True, False)
                )
            if node.tag == implicit:
                return value
            if node.tag == "tag:yaml.org,2002:str":
                return node.value
            return _mark(node.tag, node.value)
        standard = "seq" if isinstance(node, yaml.SequenceNode) else "map"
        value = {}
        if standard == "seq":
            value = [read(child) for child in node.value]
        else:
            loaders[0].flatten_mapping(node)
            for key_node, value_node in node.value:
                value[_mark_key(read(key_node))] = read(value_node)
        if node.tag != f"tag:yaml.org,2002:{standard}":
            return _mark(node.tag, value)
        return value

    node = yaml.compose(text, Loader=_YamlLoader)
    return None if node is None else read(node)


def read_python(
    content: bytes, module_name: str | None = None
) -> Callable[[str], Any]:
    """A function giving the code behind a module's function, class, or
    variable, by name, or all of it for ``WHOLE_FILE``, as checksums.

    Comments, formatting, and docstrings don't count, though a file that
    reads docstrings keeps them, as does a decorated function or a class
    based on another, since what it's passed to can read them, e.g., to make
    a prompt or a command's help. Code that runs whenever the file
    is imported can change what anything in it does, so all of that counts
    for everything, in order. Only what can't do anything until it's used is
    left out when it isn't: plain functions and classes, variables set
    without calling anything, and imports, if something in the file uses
    them. Imports are covered as written, not what they import, unless that's
    this module, named ``module_name``, by which anything in it can be used.

    The function raises ``KeyError`` for a name the file doesn't define at
    its top level.
    """
    function_types = (ast.FunctionDef, ast.AsyncFunctionDef)
    with warnings.catch_warnings():
        # Such as for "\\d", which isn't this project's to hear about here
        warnings.simplefilter("ignore")
        module = ast.parse(content)
    nodes = list(ast.walk(module))
    reads_docstrings = any(
        isinstance(n, ast.Name)
        and n.id in ("__doc__", "getdoc", "help")
        or isinstance(n, ast.Attribute)
        and n.attr in ("__doc__", "getdoc")
        or isinstance(n, ast.alias)
        and n.name in ("doctest", "getdoc")
        for n in nodes
    )

    def passes_docstring(node: Any) -> bool:
        """If making a definition gives its docstring to other code."""
        if isinstance(node, function_types):
            return not all(
                isinstance(d, ast.Name)
                and d.id in ("classmethod", "property", "staticmethod")
                or isinstance(d, ast.Attribute)
                and d.attr in ("deleter", "getter", "setter")
                for d in node.decorator_list
            )
        if isinstance(node, ast.ClassDef):
            return bool(node.decorator_list or node.keywords) or not all(
                isinstance(b, ast.Name)
                and isinstance(getattr(builtins, b.id, None), type)
                for b in node.bases
            )
        return False

    if not reads_docstrings:
        # Along with any other text on its own, e.g., below an attribute
        for node in nodes:
            body = getattr(node, "body", None)
            if isinstance(body, list):
                body[:] = [
                    n
                    for i, n in enumerate(body)
                    if (i == 0 and passes_docstring(node))
                    or not isinstance(n, ast.Expr)
                    or not isinstance(n.value, ast.Constant)
                    or not isinstance(n.value.value, str)
                ]

    def normalize(node: Any) -> Any:
        # Not ast.dump or ast.unparse, whose output differs between versions
        # of Python, so machines would disagree
        if isinstance(node, ast.Constant):
            value = node.value
            return [
                type(value).__name__,
                value if isinstance(value, str) else repr(value),
            ]
        if isinstance(node, list):
            return [normalize(n) for n in node]
        if not isinstance(node, ast.AST):
            return node
        if isinstance(node, ast.JoinedStr):
            # How an f-string's text is divided differs between versions too
            pieces: list = []
            for piece in node.values:
                if not isinstance(piece, ast.Constant):
                    pieces.append(normalize(piece))
                elif pieces and isinstance(pieces[-1], str):
                    pieces[-1] += str(piece.value)
                elif piece.value:
                    pieces.append(str(piece.value))
            return ["JoinedStr", pieces]
        fields = {}
        for name, value in ast.iter_fields(node):
            if name in ("ctx", "type_comment", "type_ignores"):
                continue
            value = normalize(value)
            if name == "format_spec" and value == ["JoinedStr", []]:
                continue
            if value is not None and value != []:
                fields[name] = value
        return [type(node).__name__, fields]

    def checksum(node: Any) -> str:
        text = json.dumps(normalize(node), sort_keys=True)
        return "sha256:" + hashlib.sha256(text.encode()).hexdigest()

    def get_names(node: Any) -> set[str]:
        return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}

    def get_run_on_import(node: Any) -> list[ast.expr]:
        """The expressions a function's or variable's definition runs."""
        if isinstance(node, ast.Lambda) or isinstance(node, function_types):
            args = node.args
            out = [*args.defaults, *(d for d in args.kw_defaults if d)]
            if not isinstance(node, ast.Lambda):
                every = [*args.posonlyargs, *args.args, *args.kwonlyargs]
                every += [a for a in (args.vararg, args.kwarg) if a]
                out += [a.annotation for a in every if a.annotation]
                out += [node.returns] if node.returns else []
            return out
        if isinstance(node, ast.AnnAssign):
            return [node.annotation, *([node.value] if node.value else [])]
        return [node.value]

    def is_inert(node: Any) -> bool:
        """If working out an expression can't do anything else."""
        if isinstance(node, ast.Lambda):
            return all(is_inert(n) for n in get_run_on_import(node))
        if isinstance(
            node,
            (
                ast.Call,
                ast.NamedExpr,
                ast.Await,
                ast.Yield,
                ast.YieldFrom,
            ),
        ):
            return False
        return all(is_inert(n) for n in ast.iter_child_nodes(node))

    def get_targets(node: Any) -> list | None:
        """The names an assignment sets, or None if it does anything else."""
        targets = (
            node.targets if isinstance(node, ast.Assign) else [node.target]
        )
        out = []
        for target in targets:
            group = getattr(target, "elts", [target])
            for part in group:
                if not isinstance(part, ast.Name):
                    return None
                out.append(part.id)
        return out

    def is_plain(node: Any, in_class: bool = False) -> bool:
        """If a definition does nothing until it's used."""
        if isinstance(node, function_types):
            return all(
                in_class
                and (
                    isinstance(d, ast.Name)
                    and d.id in ("classmethod", "property", "staticmethod")
                    and d.id not in bound
                    or isinstance(d, ast.Attribute)
                    and d.attr in ("deleter", "getter", "setter")
                )
                for d in node.decorator_list
            ) and all(is_inert(n) for n in get_run_on_import(node))
        if isinstance(node, ast.ClassDef):
            # Making a subclass can, e.g., add it to a registry
            return (
                not node.decorator_list
                and not node.keywords
                and all(
                    isinstance(b, ast.Name)
                    and b.id not in bound
                    and isinstance(getattr(builtins, b.id, None), type)
                    for b in node.bases
                )
                and all(is_plain(n, in_class=True) for n in node.body)
            )
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            return get_targets(node) is not None and all(
                is_inert(n) for n in get_run_on_import(node)
            )
        return isinstance(node, ast.Pass) or (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Constant)
            and node.value.value is ...
        )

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

    statements: list = []
    for node in module.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            # Each on its own, so importing something else alongside it
            # doesn't count
            statements += [
                ast.Import(names=[alias])
                if isinstance(node, ast.Import)
                else ast.ImportFrom(
                    module=node.module, names=[alias], level=node.level
                )
                for alias in node.names
            ]
        elif not is_main_guard(node):
            statements.append(node)

    def get_bound(node: Any) -> list[str]:
        """The names a statement sets in the module."""
        if isinstance(node, (ast.ClassDef, *function_types)):
            return [node.name]
        if isinstance(node, ast.Lambda):
            return []
        out = []
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            out = [a.asname or a.name.split(".")[0] for a in node.names]
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            out = [node.id]
        elif isinstance(node, ast.ExceptHandler) and node.name:
            out = [node.name]
        for child in ast.iter_child_nodes(node):
            out += get_bound(child)
        return out

    bindings = [get_bound(node) for node in statements]
    counts = Counter(name for names in bindings for name in set(names))
    bound = set(counts)
    used_names = {n.id for n in nodes if isinstance(n, ast.Name)}
    strings = " ".join(
        n.value
        for n in ast.walk(module)
        if isinstance(n, ast.Constant) and isinstance(n.value, str)
    )
    used_names |= set(re.findall(r"\w+", strings))
    definitions: dict[str, list[int]] = {}
    always: list[int] = []
    # Those whose place in the file can't matter, since they're the only one
    # for their name, and nothing else in the file goes into making them
    unordered: set[int] = set()
    for index, (node, names) in enumerate(zip(statements, bindings)):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            # One nothing here uses must be for what importing it does
            plain = (
                set(names) <= used_names
                and names != ["*"]
                and getattr(node, "module", None) != "__future__"
            )
        else:
            plain = is_plain(node)
        if not plain:
            always.append(index)
        for name in names:
            definitions.setdefault(name, []).append(index)
        # What sets a variable from inside a function goes into its value
        for name in {
            n
            for child in ast.walk(node)
            if isinstance(child, ast.Global)
            for n in child.names
        } - set(names):
            definitions.setdefault(name, []).append(index)
            bound.add(name)
        if not plain or any(counts[name] > 1 for name in names):
            continue
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            made_from = set()
        elif isinstance(node, ast.ClassDef):
            made_from = set().union(
                *(
                    get_names(e)
                    for n in ast.walk(node)
                    if isinstance(
                        n, (ast.Assign, ast.AnnAssign, *function_types)
                    )
                    for e in get_run_on_import(n)
                )
            )
        else:
            made_from = set().union(
                *(get_names(e) for e in get_run_on_import(node))
            )
        if not made_from & bound:
            unordered.add(index)

    def get_used(node: Any) -> set[str]:
        """The module's names a statement uses, or could."""
        out = set()
        for child in ast.walk(node):
            if isinstance(child, ast.Name):
                out.add(child.id)
                if child.id in (
                    "__import__",
                    "eval",
                    "exec",
                    "getmembers",
                    "globals",
                    "import_module",
                    "locals",
                    "vars",
                ):
                    return bound
            elif isinstance(child, ast.Attribute):
                # As in sys.modules
                if child.attr in (
                    "__dict__",
                    "__globals__",
                    "getmembers",
                    "import_module",
                    "modules",
                ):
                    return bound
            elif isinstance(child, (ast.Import, ast.ImportFrom)):
                imported = [a.name for a in child.names]
                imported.append(getattr(child, "module", None) or "")
                if module_name in {n.split(".")[-1] for n in imported}:
                    return bound
            elif isinstance(child, ast.Constant):
                # An annotation, a name looked up by its text, or code
                if isinstance(child.value, str):
                    out.update(re.findall(r"\w+", child.value))
        return out & bound

    checksums: dict[int, str] = {}
    uses: dict[int, set[str]] = {}

    def get(key: str) -> Any:
        if key == WHOLE_FILE:
            return checksum(module)
        if key not in definitions:
            raise KeyError(key)
        covered: set[int] = set()
        pending = [*always, *definitions[key]]
        while pending:
            index = pending.pop()
            if index in covered:
                continue
            covered.add(index)
            if index not in uses:
                uses[index] = get_used(statements[index])
                checksums[index] = checksum(statements[index])
            for name in uses[index]:
                pending += definitions[name]
        return {
            "definitions": dict(
                sorted(
                    (", ".join(bindings[i]), checksums[i])
                    for i in covered & unordered
                )
            ),
            "in_order": [checksums[i] for i in sorted(covered - unordered)],
        }

    return get


def read_source(content: bytes, source: str) -> Callable[[str], Any]:
    """A function giving what a part of a file holds, by its key, worked out
    from the file's content, which raises ``ValueError``, saying what's
    wrong, if the file can't be read or has no such key. Lines and fragments
    only need it to be text."""
    import calkit.markdown
    from calkit.questions import parse_evidence_text

    suffix = posixpath.splitext(source)[1].lower()

    def read_text() -> str:
        # Any byte order mark and line endings are formatting too
        return content.decode("utf-8-sig").replace("\r\n", "\n")

    @functools.cache
    def get_fragments() -> dict[str, list[str]]:
        return read_fragments(read_text(), source)

    @functools.cache
    def get_reader() -> Callable[[str], Any]:
        try:
            if suffix == PYTHON_SUFFIX:
                name = posixpath.splitext(posixpath.basename(source))[0]
                return read_python(content, module_name=name)
            text = read_text()
            if suffix in (".yaml", ".yml"):
                data = read_yaml(text)
            else:
                data = _mark_data(parse_evidence_text(text, source))
            return functools.partial(get_named_key, data)
        except Exception as e:
            raise ValueError(f"Can't read {source}: {e}") from e

    def get_part(key: str) -> Any:
        if parse_lines_key(key) is not None:
            try:
                return get_lines(read_text(), key)
            except KeyError:
                n = len(read_text().removesuffix("\n").split("\n"))
                raise ValueError(
                    f"{source} has {n} lines, so doesn't have "
                    f"{describe_key(key)}"
                ) from None
            except UnicodeDecodeError as e:
                raise ValueError(f"Can't read {source} as text: {e}") from e
        included = get_include_part(source, key)
        if included is not None or key.startswith(FRAGMENT):
            try:
                if included is not None:
                    return calkit.markdown.read_include_part(
                        read_text(), source, included
                    )
                fragments = get_fragments()
            except UnicodeDecodeError as e:
                raise ValueError(f"Can't read {source} as text: {e}") from e
            return get_fragment(fragments, source, key.removeprefix(FRAGMENT))
        get = get_reader()
        key = key.removeprefix(KEY)
        try:
            return get(key)
        except KeyError:
            what = (
                "doesn't define"
                if suffix == PYTHON_SUFFIX
                else "doesn't have key"
            )
            raise ValueError(f"{source} {what} '{key}'") from None
        except Exception as e:
            raise ValueError(f"Can't read {source}: {e}") from e

    return get_part


def get_text(get_part: Callable[[str], Any], section: str) -> str:
    """What's written for a part, given what reads its file."""
    return dump(get_part(section), sort_keys=False)


def get_md5(get_part: Callable[[str], Any], section: str) -> str:
    """The checksum DVC records for a part, given what reads its file."""
    text = get_text(get_part, section)
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def write_from_sources(
    parts: list[str],
    wdir: str | None = None,
    stages: dict[str, str] | None = None,
) -> None:
    """Write parts that hold what their files do, reading only files that
    changed, as far as the file system says, since they were last made,
    or whose parts did.

    One whose file is missing is removed, so what depends on it is missing
    an input, as it would be with the whole file. Raises ``ValueError`` if
    one can't be read, naming the stage it's for if ``stages`` does.
    """
    from calkit import __version__
    from calkit.core import ensure_local_dir, write_if_changed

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
    ensure_local_dir(wdir)

    def get_written_md5(part: str) -> str | None:
        try:
            with open(os.path.join(root, part), "rb") as f:
                return hashlib.md5(f.read()).hexdigest()
        except OSError:
            return None

    sources: dict[str, dict | None] = {}
    for source, source_parts in by_source.items():
        fpath = os.path.join(root, source)
        if not os.path.isfile(fpath):
            sources[source] = None
            for part in source_parts:
                if os.path.exists(os.path.join(root, part)):
                    os.remove(os.path.join(root, part))
            continue
        stat = os.stat(fpath)
        state = {
            "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
            "ctime_ns": stat.st_ctime_ns,
            "inode": stat.st_ino,
        }
        old_state = old_sources.get(source) or {}
        old_parts = old_state.get("parts") or {}
        if state == {k: old_state.get(k) for k in state} and all(
            old_parts.get(p) and get_written_md5(p) == old_parts[p]
            for p in source_parts
        ):
            sources[source] = state | {
                "parts": {p: old_parts[p] for p in source_parts}
            }
            continue
        with open(fpath, "rb") as source_file:
            content = source_file.read()
        written = {}
        part = source_parts[0]
        try:
            get_part = read_source(content, source)
            texts = {}
            for part in source_parts:
                _, key, _ = parse_path(part) or ("", WHOLE_FILE, None)
                texts[part] = get_text(get_part, key)
        except ValueError as e:
            stage = (stages or {}).get(part)
            if stage is None:
                raise
            raise ValueError(f"{e}, for stage '{stage}'") from e
        for part, text in texts.items():
            _, key, _ = parse_path(part) or ("", WHOLE_FILE, None)
            part_path = os.path.join(root, part)
            if parse_lines_key(key) is not None:
                _warn_if_moved(part_path, content, source, key)
            write_if_changed(part_path, text)
            written[part] = hashlib.md5(text.encode("utf-8")).hexdigest()
        sources[source] = state | {"parts": written}
    write_if_changed(
        state_path,
        json.dumps(
            {"version": __version__, "sources": sources},
            indent=2,
            sort_keys=True,
        )
        + "\n",
    )


class PartUpdater:
    """Keeps parts up to date with their files while a pipeline runs, which
    can be long after it was compiled, reading each file again only once it
    changes."""

    def __init__(self) -> None:
        self._readers: dict[str, tuple[Any, Callable[[str], Any]]] = {}

    def update(self, path: str) -> str | None:
        """Write a part again if its file changed, returning the file if
        it isn't there, in which case the part is removed. Does nothing
        with any other path. Raises ``ValueError`` if it can't be read."""
        from calkit.core import write_if_changed

        parsed = parse_path(path)
        if parsed is None or not is_from_source(*parsed[:2]):
            return None
        source, section, _ = parsed
        source = os.path.normpath(source)
        try:
            stat = os.stat(source)
            state = (stat.st_size, stat.st_mtime_ns, stat.st_ino)
            if self._readers.get(source, (None,))[0] != state:
                with open(source, "rb") as f:
                    content = f.read()
                self._readers[source] = (state, read_source(content, source))
        except FileNotFoundError:
            if os.path.exists(path):
                os.remove(path)
            return source
        os.makedirs(os.path.dirname(path), exist_ok=True)
        write_if_changed(path, get_text(self._readers[source][1], section))
        return None


def _warn_if_moved(
    part_path: str, content: bytes, source: str, key: str
) -> None:
    """Warn if the lines a part had before are now elsewhere in the file,
    since then it's probably following the wrong ones."""
    try:
        with open(part_path, encoding="utf-8") as f:
            old = json.load(f)
        text = content.decode("utf-8-sig").replace("\r\n", "\n")
    except (OSError, ValueError):
        return
    if not isinstance(old, list) or not all(isinstance(x, str) for x in old):
        return
    moved_to = find_moved_lines(text, key, old)
    if moved_to is not None:
        from calkit.cli import warn

        what = describe_key(key)
        verb = "is" if what.startswith("line ") else "are"
        warn(
            f"{what.capitalize()} of {source}, which a stage depends on, "
            f"{verb} now {describe_key(moved_to)}; update its 'lines' if it "
            "uses those",
            err=True,
        )


def is_tracked(source: str) -> bool:
    """Whether a file, or a folder it's in, is tracked with DVC on its own,
    rather than made by a stage."""
    folder = source
    while folder:
        if os.path.isfile(folder + ".dvc"):
            return True
        parent = os.path.dirname(folder)
        if parent == folder:
            break
        folder = parent
    return False


def get_sources_to_pull(wdir: str | None = None) -> list[str]:
    """The files a project's parts come from that were missing when they
    were last written, but are tracked with DVC, which doesn't know stages
    need them, relative to the project."""
    root = wdir or "."
    try:
        with open(os.path.join(root, STATE_PATH), encoding="utf-8") as f:
            sources = json.load(f).get("sources") or {}
    except (OSError, ValueError, AttributeError):
        return []
    return [
        source
        for source, state in sources.items()
        if state is None and is_tracked(os.path.join(root, source))
    ]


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
        if WHOLE_FILE in (section, get_include_part(source, section)):
            continue
        items = grouped[source][1].setdefault(section, [])
        if item is not None and item not in items:
            items.append(item)
    for source, (index, sections) in grouped.items():
        parts = "; ".join(
            f"{section}: {', '.join(items)}"
            if items
            else describe_key(section)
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
