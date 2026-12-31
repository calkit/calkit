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

A link with a ``rev`` is locked to that version of its project, e.g., a slide
kept as it was presented, so updating leaves what its shape shows alone.
"""

from __future__ import annotations

import dataclasses
import json
import os
import posixpath
import re
from collections.abc import Iterable, Mapping
from typing import Any, Literal, TypeGuard, cast, get_args

TAG_PREFIX = "calkit:"
TABLE_EXTENSIONS = (".csv", ".tsv")
# The hidden shape tags naming the component a shape shows and listing the
# values in its sentences, as PowerPoint keeps tag names, in capitals
COMPONENT_TAG = "CALKIT_COMPONENT"
# Names PowerPoint and Google Slides give shapes, so ones nobody chose. A
# chosen one can matter, e.g., Morph pairs shapes whose names start with '!!'
DEFAULT_NAME = re.compile(
    r"(Picture|Graphic|Image|TextBox|Text Box|Table|Rectangle|Oval|Title|"
    r"Subtitle|Rectangle: Rounded Corners|"
    r"(Content |Picture |Text |Table )?Placeholder) \d+|"
    r"Google Shape;\d+;\S+"
)
# A name with its shape's link in it, as get_backup_name writes it
BACKUP_NAME = re.compile(r"(.*?) \((calkit:.+)\)")
INLINE_VALUES_TAG = "CALKIT_VALUES"
# And the one recording what each file it shows was when it was put there, by
# its link, so a slide copied to another deck still says where it's from
SOURCES_TAG = "CALKIT_SOURCES"
# The settings a link names its component with, in the order they're
# written
SETTINGS = ("kind", "name", "key", "format", "rev")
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
    ``rev`` is the version of the project it's locked to, if any.
    """

    kind: ComponentKind
    path: str
    key: str | None = None
    format: str | None = None
    name: str | None = None
    options: tuple[tuple[str, str], ...] = ()
    project: ProjectRef | None = None
    name_key: str | None = None
    rev: str | None = None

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
            ("rev", component.rev),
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


def is_tag(text: str | None) -> TypeGuard[str]:
    """Whether text is a Calkit tag, e.g., a field's type."""
    return text is not None and text.strip().startswith(TAG_PREFIX)


def get_backup_name(name: str, tag: str) -> str:
    """A linked shape's name with its link in it, e.g.,
    'figures/rates.png (calkit://calkit.io/alice/wake/figures/rates.png?
    kind=figure)', or its name as it is, if someone chose it.

    LibreOffice keeps a shape's name when it saves a deck, but not its
    hidden tags, as a question in decisions/calkit.yaml shows.
    """
    if read_backup_name(name) is None and not DEFAULT_NAME.fullmatch(name):
        return name
    try:
        component = parse_tag(tag)
    except ValueError:
        return name
    label = component.path or component.name or ""
    if component.key:
        label += f", {component.key}"
    return f"{label} ({tag.strip()})"


def read_backup_name(name: str) -> str | None:
    """The link in a shape's name, if there's one."""
    match = BACKUP_NAME.fullmatch(name)
    return None if match is None else match.group(2)


def get_shown_name(name: str) -> str:
    """A shape's name without its link, for messages."""
    match = BACKUP_NAME.fullmatch(name)
    return name if match is None else match.group(1)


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
    rev = known.get("rev") or None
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
        return Component(
            kind_, "", key, fmt, name, tuple(options), project, rev=rev
        )
    if kind == "value" and key is None:
        raise ValueError(f"{tag!r} names a value by path without a key")
    norm = posixpath.normpath(path.replace("\\", "/"))
    # Anyone who can edit a presentation can link a shape to any path, so
    # only the project's files are shown
    if not path or not _is_in_project(norm):
        raise ValueError(f"{tag!r} doesn't name a file in the project")
    return Component(
        kind_, norm, key, fmt, None, tuple(options), project, rev=rev
    )


def _is_in_project(path: str) -> bool:
    """Whether a normalized path from the project stays in it."""
    return not (
        path.startswith(("/", "../"))
        or path == ".."
        or (len(path) > 1 and path[1] == ":")
    )


def get_component(
    tag: str | None,
    names: Names | None = None,
    local: Iterable[ProjectRef] = (),
) -> Component:
    """The component a Calkit link names, with a name looked up in
    ``names``, which maps kinds to names to paths and keys.

    One ``is_local`` says isn't the project's own is returned as the link has
    it, since its name is another project's.

    Raises ``ValueError`` as ``parse_tag`` does, or for a name that isn't
    declared.
    """
    component = parse_tag(tag)
    if not is_local(component, local):
        return component
    return resolve_component(component, names)


def is_local(component: Component, local: Iterable[ProjectRef] = ()) -> bool:
    """Whether a component follows the project holding the presentation,
    i.e., it isn't locked to a version, and its link names no project, or
    one in ``local``: what that project is called now, and what it was
    called when the presentation was last updated, in case it's since been
    forked or renamed.
    """
    return component.rev is None and (
        component.project is None or component.project in set(local)
    )


def resolve_component(
    component: Component, names: Names | None = None
) -> Component:
    """A component with its name, if it has one, looked up in ``names``,
    raising ``ValueError`` for one that isn't declared.
    """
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
    path = posixpath.normpath(path.replace("\\", "/"))
    if not _is_in_project(path):
        raise ValueError(
            f"{component.kind} {component.name!r} is outside the project"
        )
    return dataclasses.replace(
        component,
        path=path,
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


def get_repo_info(project_dir: str = ".") -> dict[str, str]:
    """The Git repo a project is in, so what's taken from it leads back to it
    without a hub: its ``git_repo_url``, if it's on the web, and the
    ``project_path`` in it, unless it's at the top.

    The one its calkit.yaml names comes first, since clones' remotes differ,
    e.g., a fork on one machine.
    """
    import calkit
    import calkit.git

    info: dict[str, str] = {}
    try:
        ck_info = calkit.load_calkit_info(wdir=project_dir, read_only=True)
    except Exception:
        ck_info = {}
    url = ck_info.get("git_repo_url")
    try:
        repo = calkit.git.get_repo(project_dir)
        path = os.path.relpath(
            os.path.realpath(project_dir),
            os.path.realpath(str(repo.working_tree_dir)),
        )
        if not url and repo.remotes:
            url = next(
                (r.url for r in repo.remotes if r.name == "origin"),
                repo.remotes[0].url,
            )
    except Exception:
        path = "."
    web_url = calkit.git.get_web_url(str(url or ""))
    if web_url is not None:
        info["git_repo_url"] = web_url
    if path != ".":
        info["project_path"] = path.replace(os.sep, "/")
    return info


def get_file_source(path: str, project_dir: str = ".") -> dict[str, Any]:
    """What a file is now, to record on a shape showing it: its ``sha256``,
    the ``commit`` checked out, None outside a Git repo, whether the file is
    ``dirty``, i.e., differs from it, None if that can't be told, and the
    repo, as ``get_repo_info`` gives it.

    A file DVC tracks is compared with what the commit's ``dvc.lock`` or
    ``.dvc`` file records, since Git ignores it.
    """
    import hashlib

    import calkit.dvc
    import calkit.git

    full_path = os.path.join(project_dir, *path.split("/"))
    with open(full_path, "rb") as f:
        content = f.read()
    commit_sha = None
    dirty = None
    try:
        repo = calkit.git.get_repo(project_dir)
        commit_sha = repo.head.commit.hexsha
        repo_path = os.path.relpath(
            os.path.join(
                os.path.realpath(os.path.dirname(full_path)),
                os.path.basename(full_path),
            ),
            os.path.realpath(str(repo.working_tree_dir)),
        ).replace(os.sep, "/")
        if calkit.git.read_at_ref(repo, commit_sha, repo_path) is not None:
            dirty = bool(
                repo.git.status(
                    "--porcelain", "--", os.path.abspath(full_path)
                ).strip()
            )
        else:
            matches = calkit.dvc.matches_tracked_at_ref(
                repo, commit_sha, repo_path, content
            )
            dirty = None if matches is None else not matches
    except Exception:
        pass
    return {
        "sha256": hashlib.sha256(content).hexdigest(),
        "commit": commit_sha,
        "dirty": dirty,
    } | get_repo_info(project_dir)


def get_updated_source(recorded: Mapping | None, current: dict) -> dict | None:
    """What a shape should record about the file it shows, given what it
    records already, or None to keep that.

    It's kept while the file has the same content, so an unrelated commit
    doesn't change a presentation, unless it doesn't say which commit has
    that, e.g., the file has only been committed since, or which repo.
    """

    def is_committed(source: Mapping) -> bool:
        return bool(source.get("commit")) and source.get("dirty") is False

    if not recorded or recorded.get("sha256") != current["sha256"]:
        return current
    if is_committed(current) and not is_committed(recorded):
        return current
    if current.get("git_repo_url") and not recorded.get("git_repo_url"):
        return dict(recorded) | {
            k: current[k]
            for k in ("git_repo_url", "project_path")
            if k in current
        }
    return None


def read_sources(text: str | None) -> dict[str, dict]:
    """What a shape's hidden tag records about the files it shows, by its
    links, skipping what it can't read.
    """
    try:
        sources = json.loads(text or "{}")
    except ValueError:
        return {}
    if not isinstance(sources, dict):
        return {}
    return {
        k: v
        for k, v in sources.items()
        if isinstance(v, dict) and isinstance(v.get("sha256"), str)
    }


def write_sources(sources: Mapping[str, Mapping]) -> str:
    return json.dumps(sources, separators=(",", ":"), ensure_ascii=False)


@dataclasses.dataclass(frozen=True)
class Origin:
    """Where a project's files are read from, to fill in what a presentation
    shows from it: its checkout, or, if ``commit`` is given, a folder its hub
    sent only those files to, from that commit, with the ``repo_info`` the
    hub gave, and ``auth`` if that took logging in.
    """

    project_dir: str
    project: ProjectRef | None = None
    commit: str | None = None
    repo_info: Mapping[str, str] = dataclasses.field(default_factory=dict)
    auth: bool = False

    def get_source(self, path: str) -> dict[str, Any]:
        """What to record about a file from it, as ``get_file_source``
        does.
        """
        source = get_file_source(path, self.project_dir)
        if self.commit is None:
            return source
        return {
            "sha256": source["sha256"],
            "commit": self.commit or None,
            "dirty": False,
        } | dict(self.repo_info)

    def get_stale_stages(self, path: str, key: str | None = None) -> list[str]:
        """The stages to run in a file's own project for it to be up to date,
        including out-of-date ones it's made from further back.
        """
        from urllib.parse import quote

        import calkit.hub
        from calkit.browser_link import get_provenance

        if self.commit is None:
            info = get_provenance(self.project_dir, path, key)
        else:
            assert self.project is not None
            info = calkit.hub.get(
                f"/projects/{quote(self.project.owner)}/"
                f"{quote(self.project.name)}/provenance",
                params={"path": path} | ({"key": key} if key else {}),
                auth=self.auth,
                max_retries=2,
            )
        # A hub that doesn't say is older than this, and says only whether
        # the stage making it is
        if "stale_stages" not in info and info.get("stale_reason") == (
            "pipeline"
        ):
            return [str(info.get("stage")).split("@")[0]]
        return list(info.get("stale_stages") or [])


def is_from_project(
    project: ProjectRef | None, sources: Iterable[Mapping], project_dir: str
) -> bool:
    """Whether what a presentation shows from ``project``, recorded as
    ``sources``, is from the one in ``project_dir``, including if that's
    since been renamed or forked, i.e., it's in the same repo, or one that
    has a commit they're from.

    What doesn't say where it's from could be from any.
    """
    import calkit.git

    sources = list(sources)
    if project is None and not any(s.get("git_repo_url") for s in sources):
        return True
    if project is not None and project == get_project_ref(project_dir):
        return True
    here = get_repo_info(project_dir)
    same_path = [
        s for s in sources if s.get("project_path") == here.get("project_path")
    ]
    url = here.get("git_repo_url", "").lower()
    if url and any(
        str(s.get("git_repo_url")).lower() == url for s in same_path
    ):
        return True
    for commit_sha in {s["commit"] for s in same_path if s.get("commit")}:
        try:
            calkit.git.get_repo(project_dir).commit(str(commit_sha))
            return True
        except Exception:
            continue
    return False


def find_checkout(
    project: ProjectRef | None, sources: Iterable[Mapping]
) -> str | None:
    """Where the project ``sources`` say they're from is on this machine, by
    its owner and name, or its Git repo, or None if it isn't.
    """
    import calkit
    from calkit.browser_link import sort_checkouts

    repos = {
        (str(s["git_repo_url"]).lower(), s.get("project_path"))
        for s in sources
        if s.get("git_repo_url")
    }
    named = []
    same_repo = []
    for path in calkit.core.find_project_dirs():
        path = os.path.realpath(path)
        if project is not None and get_project_ref(path) == project:
            named.append(path)
        elif repos:
            info = get_repo_info(path)
            repo = (
                info.get("git_repo_url", "").lower(),
                info.get("project_path"),
            )
            if repo in repos:
                same_repo.append(path)
    found = sorted(set(named or same_repo))
    if project is not None and found:
        found = sort_checkouts(project.owner, project.name, found)
    return found[0] if found else None


def find_origin(
    project: ProjectRef | None,
    sources: Iterable[Mapping],
    dirs: Iterable[str],
    components: Iterable[Component],
    tmp_dir: str,
) -> Origin:
    """Where to read what a presentation shows from ``project``: the first of
    ``dirs`` it's from, going by the ``sources`` it records, a checkout
    elsewhere on this machine, or its hub, with the files ``components``
    show fetched to ``tmp_dir``.

    Raises ``ValueError`` if it can't be read from any.
    """
    sources = list(sources)
    for path in dirs:
        if is_from_project(project, sources, path):
            return Origin(path, get_project_ref(path))
    checkout = find_checkout(project, sources)
    if checkout is not None:
        return Origin(checkout, get_project_ref(checkout))
    url = next(
        (s["git_repo_url"] for s in sources if s.get("git_repo_url")), None
    )
    why = "not on this machine"
    if project is not None:
        try:
            return fetch_files(project, components, tmp_dir)
        except ValueError as e:
            why += f", and {e}"
    raise ValueError(
        f"{url if project is None else project.uri} is {why}"
        + (f"; clone {url} to use it" if url else "")
    )


def fetch_files(
    project: ProjectRef, components: Iterable[Component], dest_dir: str
) -> Origin:
    """Get a project's calkit.yaml, then the files ``components`` show, with
    their names looked up in that, from the project's hub, as last pushed.

    Raises ``ValueError`` if one can't be fetched, or the hub isn't the one
    in use, since a copy can name any, which shouldn't be asked for files, or
    given a token, just because of that.
    """
    import base64
    from urllib.parse import quote, urlsplit

    import requests

    import calkit.git
    import calkit.hub
    from calkit.provenance import fetch

    hub = urlsplit(calkit.hub.get_hub_url()).netloc.lower()
    if project.hub != hub:
        raise ValueError(f"its hub isn't the one in use, {hub}")
    base = f"/projects/{quote(project.owner)}/{quote(project.name)}"
    # A public project needs no login
    auth = False
    try:
        info = calkit.hub.get(base, auth=False, max_retries=2)
    except requests.HTTPError:
        auth = True
        try:
            info = calkit.hub.get(base, max_retries=2)
        except (requests.RequestException, ValueError) as e:
            raise ValueError(f"{hub} says {e}") from None
    except requests.RequestException:
        raise ValueError(f"{hub} can't be reached") from None
    commit_sha: str | None = None

    def fetch_file(path: str) -> str | None:
        item = calkit.hub.get(
            f"{base}/contents/{quote(path)}",
            # All from the same commit, if one's pushed meanwhile
            params={"ref": commit_sha} if commit_sha else None,
            auth=auth,
            max_retries=2,
        )
        dest_path = os.path.join(dest_dir, *path.split("/"))
        os.makedirs(os.path.dirname(dest_path), exist_ok=True)
        if item.get("content") is not None:
            with open(dest_path, "wb") as f:
                f.write(base64.b64decode(item["content"]))
        elif item.get("url"):
            fetch({"url": item["url"]}, dest_path=dest_path)
        else:
            raise ValueError("it isn't in the project's storage; push it")
        sha = item.get("commit_sha")
        return str(sha) if sha else None

    path = "calkit.yaml"
    try:
        commit_sha = fetch_file(path)
        names = get_names(dest_dir)
        paths = set()
        for component in components:
            try:
                paths.add(resolve_component(component, names).path)
            except ValueError:
                # Filling it says what's wrong
                continue
        for path in sorted(paths - {path}):
            try:
                fetch_file(path)
            except requests.HTTPError as e:
                if not str(e).startswith("404"):
                    raise
                # Filling it says it doesn't exist
    except requests.RequestException as e:
        raise ValueError(f"failed to get {path} from {hub}: {e}") from None
    repo_info = {
        "git_repo_url": calkit.git.get_web_url(
            str(info.get("git_repo_url") or "")
        ),
        "project_path": info.get("path"),
    }
    return Origin(
        dest_dir,
        project,
        commit=commit_sha or "",
        repo_info={k: str(v) for k, v in repo_info.items() if v},
        auth=auth,
    )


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
