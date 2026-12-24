"""What presentations show from a project, whichever app they're edited in,
e.g., PowerPoint or Google Slides.

A shape shows a project's figure, table, value, values, or result when its
hidden tag, or alt text title, is a Calkit link: a URI naming the project,
the component by its name or its file's path, and settings, starting with
its kind, as the text commands name them, e.g.,
``calkit://calkit.io/alice/wake/figures/rates.png?kind=figure`` on a
picture, or
``calkit://calkit.io/alice/wake/results/wake.json?kind=value&key=deficit``
on a text box, with the same settings as the ``ckvalue`` shortcode takes by
name.
Values are named values together, e.g., a JSON file, shown as a table of
each key beside its value.
A result is what the project declares as one, either a single value, shown
as text, or a set of them, shown as values are.
A component with a name is linked by it rather than by its path, never
both, e.g., ``calkit://calkit.io/alice/wake?kind=result&name=wake``.
A value is linked by its own name, or by its file's path and a key.
A key picks what's nested in values or a result, e.g.,
``calkit://calkit.io/alice/wake?kind=result&name=wake&key=deficit``.
Names are unique within a kind, so a value and a result can share one.

Presentations are often kept, sent, and copied outside their project's
repo, so a link names its project's hub, owner, and name when the project
has them.
A project without them, e.g., one kept offline, writes links relative to
the project holding the presentation, e.g.,
``calkit:figures/rates.png?kind=figure``.

Links are written and read by tools, not typed, so they're encoded as any
URI is, and settings a version doesn't know are kept.
"""

from __future__ import annotations

import dataclasses
import os
import posixpath
from collections.abc import Iterable, Mapping
from typing import Any, Literal, cast, get_args

TAG_PREFIX = "calkit:"
TABLE_EXTENSIONS = (".csv", ".tsv")
# The hidden shape tags naming the component a shape shows and listing the
# values in its sentences, as PowerPoint keeps tag names, in capitals
COMPONENT_TAG = "CALKIT_COMPONENT"
INLINE_VALUES_TAG = "CALKIT_VALUES"
# The settings a link names its component with, in the order they're
# written
SETTINGS = ("kind", "name", "key", "format")
# What shapes show components as: text for one value, and a table for rows,
# or either for a result, which can be one value or a set
TEXT_KINDS = ("value", "result")
VALUES_KINDS = ("values", "result")
TABLE_KINDS = ("table",) + VALUES_KINDS

ComponentKind = Literal["figure", "table", "value", "values", "result"]
# Names by kind, each standing for a path and, for a value or a result that's
# only part of a file, its key
Names = Mapping[str, Mapping[str, tuple[str, str | None]]]


@dataclasses.dataclass(frozen=True)
class ProjectRef:
    """A project as links name it: its hub's host, e.g., 'calkit.io', its
    owner, and its name.
    """

    hub: str
    owner: str
    name: str

    @property
    def uri(self) -> str:
        return f"calkit://{self.hub}/{self.owner}/{self.name}"


@dataclasses.dataclass(frozen=True)
class Component:
    """A figure, table, value, values, or result a Calkit link names.

    ``path`` is the file's, and ``key`` is what's shown from it, which for a
    named component start with what its name stands for, ``name_key`` being
    the part of the key that comes from the name.
    ``options`` are settings this version doesn't know, and ``project`` is
    the one the link names, or None for the project holding the presentation.
    """

    kind: ComponentKind
    path: str
    key: str | None = None
    format: str | None = None
    name: str | None = None
    options: tuple[tuple[str, str], ...] = ()
    project: ProjectRef | None = None
    name_key: str | None = None

    @property
    def tag(self) -> str:
        return get_tag(self)


def get_tag(component: Component) -> str:
    """A component's link, with its settings in a fixed order so the same
    component is always written the same way.
    """
    from urllib.parse import quote, urlencode

    # The part of a key that comes from the name isn't the link's
    key = component.key
    if key and component.name_key:
        key = key[len(component.name_key) + 1 :]
    settings = [
        (name, value)
        for name, value in (
            ("kind", component.kind),
            ("name", component.name),
            ("key", key),
            ("format", component.format),
        )
        if value
    ] + list(component.options)
    path = "" if component.name else quote(component.path, safe="/")
    if component.project is not None:
        base = component.project.uri
        path = base + "/" + path if path else base
    else:
        path = TAG_PREFIX + path
    return path + "?" + urlencode(settings)


def get_figure_tag(path: str, project: ProjectRef | None = None) -> str:
    """The link of a picture showing a figure, or of a table showing a
    CSV or TSV.
    """
    norm = posixpath.normpath(path.replace("\\", "/"))
    kind: ComponentKind = (
        "table"
        if posixpath.splitext(norm)[1].lower() in TABLE_EXTENSIONS
        else "figure"
    )
    return get_tag(Component(kind, norm, project=project))


def get_value_tag(
    path: str,
    key: str,
    fmt: str | None = None,
    project: ProjectRef | None = None,
) -> str:
    """The link of a text box showing a value from a results file, e.g.,
    'calkit:results/wake.json?kind=value&key=mean_deficit&format=.2f'.
    """
    norm = posixpath.normpath(path.replace("\\", "/"))
    return get_tag(Component("value", norm, key, fmt or None, project=project))


def parse_project_uri(uri: str | None) -> ProjectRef | None:
    """The project a URI like 'calkit://calkit.io/alice/wake' names, or
    None if it doesn't name one.
    """
    if not uri or not uri.strip().startswith(TAG_PREFIX + "//"):
        return None
    parts = uri.strip()[len(TAG_PREFIX) + 2 :].split("/")
    if len(parts) != 3 or not all(parts):
        return None
    return ProjectRef(parts[0].lower(), parts[1], parts[2])


def is_tag(text: str | None) -> bool:
    """Whether text is a Calkit tag, e.g., a field's type."""
    return bool(text) and text.strip().startswith(TAG_PREFIX)


def get_marker(tag: str) -> str:
    """The text typed in a sentence to show a value there, filled by
    Calkit, e.g., '{{calkit:results/wake.json?kind=value&key=deficit}}'.
    """
    return f"{{{{{tag}}}}}"


def get_marker_pattern() -> str:
    """A regular expression matching a typed marker, with its tag as the
    first group.
    """
    import re

    return r"\{\{\s*(" + re.escape(TAG_PREFIX) + r"[^{}]*?)\s*\}\}"


def read_tag(title: str | None) -> str | None:
    """The link in a shape's alt text title, which PowerPoint doesn't show,
    so its description stays for people.
    """
    return title.strip() if is_tag(title) else None


@dataclasses.dataclass
class InlineValue:
    """A value shown in a sentence, recorded in its shape's hidden tags,
    since the PowerPoint add-in can't make or read the field that shows one.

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


def parse_tag(tag: str | None) -> Component:
    """The component a Calkit link names, without looking up a name, so a
    named component's path is empty.

    Raises ``ValueError`` for a link that isn't Calkit's, one without a
    kind, one naming a component by both a name and a path, or by
    neither, one with settings its kind doesn't take, or one whose path
    leaves the project.
    """
    from urllib.parse import parse_qsl, unquote

    if not tag or not tag.strip().startswith(TAG_PREFIX):
        raise ValueError(f"{tag!r} isn't a Calkit link")
    rest = tag.strip()[len(TAG_PREFIX) :]
    raw_path, _, query = rest.partition("?")
    if "#" in raw_path or "#" in query:
        raise ValueError(f"{tag!r} has a '#'; a key is named with '?key='")
    project = None
    if raw_path.startswith("//"):
        parts = raw_path[2:].split("/", 3)
        if len(parts) < 3 or not all(parts[:3]):
            raise ValueError(
                f"{tag!r} doesn't name a project's hub, owner, and name"
            )
        project = ProjectRef(parts[0].lower(), parts[1], parts[2])
        raw_path = parts[3] if len(parts) > 3 else ""
    known: dict[str, str] = {}
    options = []
    for setting, value in parse_qsl(query, keep_blank_values=True):
        if setting in SETTINGS and setting not in known:
            known[setting] = value
        else:
            options.append((setting, value))
    kind = known.get("kind") or None
    if kind is None:
        raise ValueError(
            f"{tag!r} has no kind, e.g., '?kind=figure', '?kind=value', or "
            "'?kind=table'"
        )
    if kind not in get_args(ComponentKind):
        raise ValueError(
            f"{tag!r} has kind {kind!r}, but a presentation shows a figure, "
            "table, value, values, or result"
        )
    kind_ = cast(ComponentKind, kind)
    name = known.get("name") or None
    key = known.get("key") or None
    fmt = known.get("format") or None
    path = unquote(raw_path)
    # Each kind takes only the settings that say which one and how it shows
    allowed = {
        "figure": ("name",),
        "table": ("name",),
        "value": ("name", "key", "format"),
        "values": ("name", "key"),
        "result": ("name", "key", "format"),
    }[kind]
    given = {"name": name, "key": key, "format": fmt}
    extra = [s for s, v in given.items() if v is not None and s not in allowed]
    if extra:
        raise ValueError(
            f"{tag!r} is a {kind}, which takes no {' or '.join(extra)}"
        )
    if name is not None:
        if path:
            raise ValueError(f"{tag!r} names both a path and a {kind}")
        if kind == "value" and key is not None:
            raise ValueError(
                f"{tag!r} names a value, which takes no key; only a result's "
                "name takes one"
            )
        return Component(kind_, "", key, fmt, name, tuple(options), project)
    if kind == "value" and key is None:
        raise ValueError(f"{tag!r} names a value by path without a key")
    norm = posixpath.normpath(path.replace("\\", "/"))
    # Anyone who can edit a presentation can link a shape to any path, so
    # only the project's files are shown
    if (
        not path
        or norm.startswith(("/", "../"))
        or norm == ".."
        or (len(norm) > 1 and norm[1] == ":")
    ):
        raise ValueError(f"{tag!r} doesn't name a file in the project")
    return Component(kind_, norm, key, fmt, None, tuple(options), project)


def get_component(
    tag: str | None,
    names: Names | None = None,
    local: Iterable[ProjectRef] = (),
) -> Component:
    """The component a Calkit link names, with a name looked up in
    ``names``, which maps kinds to names to paths and keys.

    A link is to the project holding the presentation if it names no
    project, or one in ``local``, i.e., what that project is called now,
    and what it was called when the presentation was last updated, in case
    it's since been forked or renamed.

    Raises ``ValueError`` as ``parse_tag`` does, for a link to another
    project, or for a name that isn't declared.
    """
    component = parse_tag(tag)
    if component.project is not None and component.project not in set(local):
        raise ValueError(
            f"{tag!r} links to another project, {component.project.uri}, "
            "which isn't supported yet"
        )
    if component.name is None:
        return component
    found = (names or {}).get(component.kind, {}).get(component.name)
    if found is None:
        others = [
            kind
            for kind, named in (names or {}).items()
            if component.name in named
        ]
        raise ValueError(
            f"no {component.kind} is named {component.name!r}"
            + (f", but a {others[0]} is" if others else "")
        )
    path, name_key = found
    return dataclasses.replace(
        component,
        path=posixpath.normpath(path.replace("\\", "/")),
        key=".".join(k for k in (name_key, component.key) if k) or None,
        name_key=name_key,
    )


def get_project_ref(project_dir: str = ".") -> ProjectRef | None:
    """The project in ``project_dir`` as links name it, on the hub its
    calkit.yaml names, or the default one, or None for a project without
    an owner and name.
    """
    from urllib.parse import urlsplit

    import calkit
    from calkit.config import normalize_hub_url

    try:
        ck_info = calkit.load_calkit_info(wdir=project_dir, read_only=True)
    except Exception:
        return None
    owner, name = ck_info.get("owner"), ck_info.get("name")
    if not owner or not name:
        return None
    hub = urlsplit(normalize_hub_url(str(ck_info.get("hub") or "calkit.io")))
    return ProjectRef(hub.netloc.lower(), str(owner), str(name))


def get_names(
    project_dir: str = ".",
) -> dict[str, dict[str, tuple[str, str | None]]]:
    """A project's named components' paths and keys, by kind and name, or
    none if its calkit.yaml can't be read.

    Names come from the figures, tables, and results sections, where a
    result with a key is the part of its file at that key, and stage
    outputs, with the values they name.
    A result is only one that's declared as such.
    The named entities registry (#2429) can replace this, and checks names
    rather than skipping what it can't read.
    """
    import calkit

    try:
        ck_info = calkit.load_calkit_info(wdir=project_dir, read_only=True)
    except Exception:
        return {}
    names: dict[str, dict[str, tuple[str, str | None]]] = {}

    def add(
        kind: str, name: Any, path: Any, key: Any = None, wdir: str = ""
    ) -> None:
        if isinstance(name, str) and name and isinstance(path, str) and path:
            path = posixpath.normpath(posixpath.join(wdir or "", path))
            names.setdefault(kind, {})[name] = (
                path,
                str(key) if key else None,
            )

    def get_list(value: Any) -> list[dict]:
        if not isinstance(value, list):
            return []
        return [v for v in value if isinstance(v, dict)]

    for section, kind in (("figures", "figure"), ("tables", "table")):
        for entry in get_list(ck_info.get(section)):
            add(kind, entry.get("name"), entry.get("path"))
    for entry in get_list(ck_info.get("results")):
        add("result", entry.get("name"), entry.get("path"), entry.get("key"))
    stages = (ck_info.get("pipeline") or {}).get("stages") or {}
    for stage in stages.values() if isinstance(stages, dict) else []:
        if not isinstance(stage, dict):
            continue
        wdir = str(stage.get("wdir") or "")
        for output in get_list(stage.get("outputs")):
            output_kind = output.get("kind")
            if output_kind in ("figure", "table", "result"):
                add(
                    output_kind,
                    output.get("name"),
                    output.get("path"),
                    wdir=wdir,
                )
            for value in get_list(output.get("values")):
                if value.get("key"):
                    add(
                        "value",
                        value.get("name"),
                        output.get("path"),
                        value.get("key"),
                        wdir,
                    )
    return names


def get_sources(
    paths: Iterable[str], project_dir: str = "."
) -> dict[str, Any]:
    """What the files a copy shows were when it was filled: each one's
    SHA-256, so a copy kept anywhere can be checked for staleness against
    the project, and the commit they were filled at, for the context, which
    is ``dirty`` if any of them differed from it, e.g., uncommitted.

    The commit is None outside a Git repo.
    """
    import hashlib

    import calkit.git

    files = {}
    for path in sorted(set(paths)):
        with open(os.path.join(project_dir, path), "rb") as f:
            files[path] = hashlib.sha256(f.read()).hexdigest()
    commit_sha = None
    dirty = None
    try:
        repo = calkit.git.get_repo(project_dir)
        commit_sha = repo.head.commit.hexsha
        full_paths = [
            os.path.abspath(os.path.join(project_dir, p)) for p in files
        ]
        dirty = bool(full_paths) and bool(
            repo.git.status("--porcelain", "--", *full_paths).strip()
        )
    except Exception:
        pass
    return {"commit": commit_sha, "dirty": dirty, "files": files}


def _get_text(value: Any, fmt: str | None = None) -> str:
    """A value as text, formatted as the ``ckvalue`` shortcode formats one,
    with a list's items separated by commas.
    """
    from calkit.markdown import _ck_format, format_value

    if isinstance(value, list):
        return ", ".join(_get_text(v, fmt) for v in value)
    # A spec is for numbers, so text shows as it is unless templated
    if isinstance(value, str) and "{" not in (fmt or ""):
        return value
    return format_value(value, _ck_format(fmt), math_style="unicode")


def _get_rows(values: Mapping, prefix: str = "") -> list[list[str]]:
    """A mapping's keys beside their values, with a nested one's keys
    joined to its own with dots.
    """
    rows = []
    for k, v in values.items():
        if isinstance(v, Mapping):
            rows += _get_rows(v, f"{prefix}{k}.")
        else:
            rows.append([f"{prefix}{k}", _get_text(v)])
    return rows


def get_value_text(path: str, key: str | None, fmt: str | None = None) -> str:
    """A value from a results file, or the only one in it without a key, as
    text, formatted as the ``ckvalue`` shortcode formats one: with a Python
    format spec, e.g., '.2f', '.2r' for significant figures without
    exponents, or '.2m' for scientific notation written as math, in Unicode,
    or a template, e.g., '{value:.1f} m/s'.
    """
    from calkit.questions import parse_evidence_text, resolve_key

    with open(path, encoding="utf-8") as f:
        data = parse_evidence_text(f.read(), path)
    value = data if key is None else resolve_key(data, key)
    if isinstance(value, Mapping):
        where = path if key is None else f"{key} in {path}"
        raise ValueError(
            f"{where} is a set of values; link one of them by its key, or "
            "all of them in a table"
        )
    return _get_text(value, fmt)


def get_values_rows(path: str, key: str | None = None) -> list[list[str]]:
    """Values' keys beside their values, from a file of them, e.g., results,
    or from the values nested at ``key`` in it.
    """
    from calkit.questions import parse_evidence_text, resolve_key

    with open(path, encoding="utf-8") as f:
        data = parse_evidence_text(f.read(), path)
    value = data if key is None else resolve_key(data, key)
    if not isinstance(value, Mapping):
        where = path if key is None else f"{key} in {path}"
        raise ValueError(
            f"{where} is a single value; link it in a text box instead of a "
            "table"
        )
    rows = _get_rows(value)
    if not rows:
        raise ValueError(f"{path if key is None else key} has no values")
    return rows


def get_text(component: Component, project_dir: str = ".") -> str:
    """What a shape showing a value, or a result that's one, shows."""
    return get_value_text(
        _get_full_path(component, project_dir),
        component.key,
        component.format,
    )


def get_rows(component: Component, project_dir: str = ".") -> list[list[str]]:
    """What a table showing a table, values, or a result shows: a table's
    cells, header first, or each key beside its value.
    """
    if component.format:
        raise ValueError("a format is only for a single value")
    path = _get_full_path(component, project_dir)
    if component.kind in VALUES_KINDS:
        return get_values_rows(path, component.key)
    return get_table_rows(path)


def _get_full_path(component: Component, project_dir: str) -> str:
    return os.path.join(project_dir, *component.path.split("/"))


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
