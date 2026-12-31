"""Functionality for working with runnable Markdown files.

A Markdown file can declare pipeline stages and environments by annotating
its code blocks, so a README can be the source of truth for what it
documents. An annotated block looks like::

    ```python calkit stage name=example environment=main
    print("hello")
    ```

The first token of a fence's info string stays the language, since
Markdown renderers use it for syntax highlighting and ignore the rest.
Annotations can also be written as an HTML comment directive immediately
preceding a block, which keeps long attribute lists out of the info string
and lets a plain bulleted list declare an environment's dependencies::

    <!-- calkit environment name=main python=3.13 -->
    - numpy
    - matplotlib

An image can be exported from a Google Workspace file, e.g., a drawing,
by a stage Calkit adds for it, which goes out of date when the file is
edited::

    <!-- calkit google-drawings-export https://docs.google.com/drawings/d/.../edit -->
    ![Setup](img/setup.png)
"""

from __future__ import annotations

import os
import posixpath
import re
import textwrap
import unicodedata
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import ruamel.yaml
from pydantic import BaseModel

from calkit.google import STAGE_KINDS, FigureExport

DirectiveKind = Literal[
    "stage",
    "environment",
    "output",
    "value",
    "values",
    "fragment",
    "include",
    "image-source",
]
# The stage kinds that can make the image after them, each its own
# directive, e.g., ``calkit google-drawings-export``
IMAGE_SOURCE_KEYWORDS = STAGE_KINDS
# ``output`` blocks are written to, never read: a stage's extracted script
# must not include what that stage printed, or injecting output would make
# the stage stale, which would rerun it, which would inject again.
# ``value`` and ``values`` are inline markers rather than block
# annotations; see ``set_values``. ``fragment`` and ``include`` mark text
# rather than a block; see ``set_includes``.
DIRECTIVE_KINDS: tuple[str, ...] = (
    "stage",
    "environment",
    "output",
    "value",
    "values",
    "fragment",
    "include",
    *IMAGE_SOURCE_KEYWORDS,
)
BlockSource = Literal["fence", "list", "image"]

# A fence is at least three backticks or tildes, optionally indented. Only
# the run of fence characters and the info string that follows are captured;
# the run's length matters because a longer fence can contain shorter ones,
# which is how a Markdown file documents this very feature without
# declaring the examples it shows.
_FENCE_RE = re.compile(
    r"^(?P<indent>[ ]{0,3})(?P<fence>`{3,}|~{3,})(?P<info>.*)$"
)
_LIST_ITEM_RE = re.compile(r"^[ ]{0,3}[-*+][ ]+(?P<item>.*?)\s*$")
# An image, which may be a link, e.g., to its source, or an HTML <img>
_SOURCED_IMAGE_RE = re.compile(
    r"^\s*\[?!\[[^\]]*\]\(\s*(?:<(?P<angled>[^>]+)>|(?P<path>[^)\s]+))"
    r"(?:\s+[\"'(].*)?\)"
    r"|^\s*<img\b[^>]*\bsrc=[\"'](?P<src>[^\"']+)[\"']",
    re.IGNORECASE,
)
_COMMENT_OPEN_RE = re.compile(r"^[ ]{0,3}<!--\s*(?P<body>.*)$")

_yaml = ruamel.yaml.YAML(typ="safe")


class MarkdownParseError(ValueError):
    """Raised when a Calkit annotation in a Markdown file can't be read."""

    def __init__(self, message: str, path: str | None = None, line: int = 0):
        self.message = message
        self.path = path
        self.line = line
        where = f"{path}:{line}" if path else f"line {line}"
        super().__init__(f"{where}: {message}")


# Names are used as path components---a stage's extracted script and an
# environment's spec directory are named for them---so they must be a
# single safe segment rather than something that escapes the project.
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def check_name(name: str, what: str, path: str | None, line: int) -> None:
    """Check that a declared name can be used as a single path segment."""
    if not _NAME_RE.match(name) or name in (".", ".."):
        raise MarkdownParseError(
            f"{what} name '{name}' is not valid; names may only contain "
            "letters, digits, '.', '_' and '-', and must start with a "
            "letter or digit",
            path=path,
            line=line,
        )


@dataclass
class MarkdownBlock:
    """A Calkit-annotated block extracted from a Markdown file."""

    kind: DirectiveKind
    attrs: dict[str, Any] = field(default_factory=dict)
    content: str = ""
    language: str | None = None
    source: BlockSource = "fence"
    # 1-indexed line at which the block's annotation starts, for error
    # messages that point back at what the author wrote.
    line: int = 0

    @property
    def name(self) -> str | None:
        name = self.attrs.get("name")
        return None if name is None else str(name)


def _split_value(text: str, i: int) -> tuple[str, int]:
    """Read one attribute value out of ``text`` starting at index ``i``.

    Values may be bracketed or braced (and so contain whitespace, as in
    ``outputs=[{path: fig.png, storage: git}]``), quoted, or a bare token
    running to the next whitespace.
    """
    openers = {"[": "]", "{": "}", "(": ")"}
    if text[i] in openers:
        depth = 0
        quote: str | None = None
        start = i
        while i < len(text):
            c = text[i]
            if quote is not None:
                if c == quote:
                    quote = None
            elif c in "\"'":
                quote = c
            elif c in openers:
                depth += 1
            elif c in openers.values():
                depth -= 1
                if depth == 0:
                    return text[start : i + 1], i + 1
            i += 1
        raise ValueError(f"Unbalanced '{text[start]}' in attribute value")
    if text[i] in "\"'":
        quote = text[i]
        start = i
        i += 1
        while i < len(text):
            if text[i] == quote:
                return text[start : i + 1], i + 1
            i += 1
        raise ValueError("Unterminated quote in attribute value")
    start = i
    while i < len(text) and not text[i].isspace():
        i += 1
    return text[start:i], i


def parse_attrs(text: str) -> dict[str, Any]:
    """Parse ``key=value`` attributes from an annotation.

    Values are read as YAML flow scalars, so ``outputs=[{path: fig.png,
    storage: git}]`` becomes real data without a bespoke grammar. A bare
    key with no ``=`` is a flag and parses as ``True``.
    """
    attrs: dict[str, Any] = {}
    i = 0
    while i < len(text):
        if text[i].isspace():
            i += 1
            continue
        key_start = i
        while i < len(text) and not text[i].isspace() and text[i] != "=":
            i += 1
        key = text[key_start:i]
        if not key:
            raise ValueError(f"Empty attribute name near '{text[i:][:20]}'")
        if i < len(text) and text[i] == "=":
            i += 1
            if i >= len(text) or text[i].isspace():
                raise ValueError(f"Attribute '{key}' has no value")
            raw, i = _split_value(text, i)
            try:
                value = _yaml.load(raw)
            except Exception as e:
                raise ValueError(
                    f"Failed to parse value for attribute '{key}': {raw}"
                ) from e
        else:
            value = True
        if key in attrs:
            raise ValueError(f"Duplicate attribute '{key}'")
        attrs[key] = value
    return attrs


# An attribute given by name, e.g., ``storage=dvc``
_ATTR_START_RE = re.compile(r"[A-Za-z_][\w-]*=")


def parse_annotation(text: str) -> tuple[DirectiveKind, dict[str, Any]] | None:
    """Parse a ``calkit <kind> ...`` annotation, if ``text`` is one.

    Returns ``None`` when the text isn't a Calkit annotation at all, which
    is the common case: an ordinary fence info string like ``python`` or a
    normal HTML comment.
    """
    tokens = text.strip().split(None, 1)
    if not tokens:
        return None
    if tokens[0] != "calkit":
        return None
    rest = tokens[1] if len(tokens) > 1 else ""
    parts = rest.split(None, 1)
    if not parts or parts[0] not in DIRECTIVE_KINDS:
        raise ValueError(
            "Calkit annotation must name a directive "
            f"({', '.join(DIRECTIVE_KINDS)}), got: {rest or '(nothing)'}"
        )
    kind: DirectiveKind
    if parts[0] == "stage":
        kind = "stage"
    elif parts[0] == "environment":
        kind = "environment"
    elif parts[0] == "output":
        kind = "output"
    elif parts[0] == "value":
        kind = "value"
    elif parts[0] == "fragment":
        kind = "fragment"
    elif parts[0] == "include":
        kind = "include"
    elif parts[0] in IMAGE_SOURCE_KEYWORDS:
        kind = "image-source"
    else:
        kind = "values"
    attrs_text = parts[1].strip() if len(parts) > 1 else ""
    if kind != "image-source":
        return kind, parse_attrs(attrs_text)
    # Where an image comes from may come first without its name, as in
    # Python, and a URL may itself contain '=', e.g., '#slide=id.p'
    attrs = {}
    if attrs_text and not _ATTR_START_RE.match(attrs_text):
        raw, i = _split_value(attrs_text, 0)
        attrs_text = attrs_text[i:]
        attrs["url"] = _yaml.load(raw)
    named = parse_attrs(attrs_text)
    if "url" in attrs and "url" in named:
        raise ValueError("URL is given twice")
    # The stage kind it names, which nothing else may set
    if "kind" in named:
        raise ValueError(f"'calkit {parts[0]}' doesn't take kind")
    return kind, attrs | named | {"kind": parts[0]}


def _parse_fence_info(
    info: str,
) -> tuple[str | None, tuple[DirectiveKind, dict[str, Any]] | None]:
    """Split a fence info string into its language and Calkit annotation.

    Renderers take the first token as the language and ignore the rest, so
    ``python calkit stage name=x`` still highlights as Python on GitHub.
    """
    info = info.strip()
    if not info:
        return None, None
    tokens = info.split(None, 1)
    if tokens[0] == "calkit":
        return None, parse_annotation(info)
    language = tokens[0]
    rest = tokens[1] if len(tokens) > 1 else ""
    return language, parse_annotation(rest)


def _read_comment_directive(
    lines: list[str], i: int
) -> tuple[tuple[DirectiveKind, dict[str, Any]] | None, int]:
    """Read an HTML comment directive starting at line ``i``.

    Returns the parsed annotation (or ``None`` if this comment isn't one)
    and the index of the first line after the comment. Comments may span
    multiple lines so a long attribute list doesn't have to.
    """
    m = _COMMENT_OPEN_RE.match(lines[i])
    if m is None:
        return None, i
    body_parts = []
    j = i
    body = m.group("body")
    while True:
        end = body.find("-->")
        if end != -1:
            body_parts.append(body[:end])
            j += 1
            break
        body_parts.append(body)
        j += 1
        if j >= len(lines):
            # An unterminated comment isn't ours to complain about; the file
            # is just Markdown with a typo, and every renderer swallows it.
            return None, i + 1
        body = lines[j]
    return parse_annotation(" ".join(body_parts)), j


def _read_list_items(lines: list[str], i: int) -> tuple[list[str], int]:
    """Read a run of bullet list items starting at line ``i``."""
    items = []
    while i < len(lines):
        m = _LIST_ITEM_RE.match(lines[i])
        if m is None:
            break
        items.append(m.group("item"))
        i += 1
    return items, i


def parse_markdown(text: str, path: str | None = None) -> list[MarkdownBlock]:
    """Extract Calkit-annotated blocks from Markdown text.

    Unannotated fences are inert, which is what makes it safe to keep
    shell snippets and deliberately-wrong examples in the same file.
    """
    lines = text.splitlines()
    blocks: list[MarkdownBlock] = []
    pending: tuple[DirectiveKind, dict[str, Any]] | None = None
    pending_line = 0
    i = 0
    while i < len(lines):
        line = lines[i]
        fence_match = _FENCE_RE.match(line)
        if fence_match is not None:
            fence = fence_match.group("fence")
            indent = len(fence_match.group("indent"))
            try:
                language, annotation = _parse_fence_info(
                    fence_match.group("info")
                )
            except ValueError as e:
                raise MarkdownParseError(str(e), path=path, line=i + 1)
            # Collect the body, closing only on a fence of the same
            # character that is at least as long as the opening one. A
            # shorter run inside is content, which is how this feature gets
            # documented in Markdown without the examples going live.
            body: list[str] = []
            j = i + 1
            while j < len(lines):
                close = _FENCE_RE.match(lines[j])
                if (
                    close is not None
                    and close.group("fence")[0] == fence[0]
                    and len(close.group("fence")) >= len(fence)
                    and not close.group("info").strip()
                ):
                    break
                body.append(lines[j][indent:] if indent else lines[j])
                j += 1
            if annotation is not None and annotation[0] in ("value", "values"):
                raise MarkdownParseError(
                    f"'calkit {annotation[0]}' is an inline marker, not a "
                    "code block annotation",
                    path=path,
                    line=i + 1,
                )
            if annotation is not None and annotation[0] in (
                "fragment",
                "include",
            ):
                raise MarkdownParseError(
                    f"'calkit {annotation[0]}' is a comment on a line of its "
                    "own around text, not a code block annotation",
                    path=path,
                    line=i + 1,
                )
            source = next(
                (
                    a[1]["kind"]
                    for a in (annotation, pending)
                    if a is not None and a[0] == "image-source"
                ),
                None,
            )
            if source is not None:
                raise MarkdownParseError(
                    f"'calkit {source}' goes before an image, "
                    "not a code block",
                    path=path,
                    line=pending_line if pending is not None else i + 1,
                )
            if annotation is not None or pending is not None:
                try:
                    kind, attrs = _merge(pending, annotation)
                except ValueError as e:
                    raise MarkdownParseError(str(e), path=path, line=i + 1)
                blocks.append(
                    MarkdownBlock(
                        kind=kind,
                        attrs=attrs,
                        content="\n".join(body),
                        language=language,
                        source="fence",
                        line=pending_line if pending is not None else i + 1,
                    )
                )
            pending = None
            i = j + 1
            continue
        if pending is not None:
            if not line.strip():
                i += 1
                continue
            if pending[0] == "image-source":
                image = _SOURCED_IMAGE_RE.match(line)
                if image is None:
                    raise MarkdownParseError(
                        f"'calkit {pending[1]['kind']}' must be followed by "
                        "an image, e.g., '![Setup](img/setup.png)'",
                        path=path,
                        line=pending_line,
                    )
                blocks.append(
                    MarkdownBlock(
                        kind="image-source",
                        attrs=pending[1],
                        # A link's path, as renderers read it, e.g., with
                        # '%20' for a space
                        content=urllib.parse.unquote(
                            image.group("angled")
                            or image.group("path")
                            or image.group("src")
                        ),
                        source="image",
                        line=pending_line,
                    )
                )
                pending = None
                i += 1
                continue
            items, end = _read_list_items(lines, i)
            if items:
                blocks.append(
                    MarkdownBlock(
                        kind=pending[0],
                        attrs=pending[1],
                        content="\n".join(items),
                        language=None,
                        source="list",
                        line=pending_line,
                    )
                )
                pending = None
                i = end
                continue
            raise MarkdownParseError(
                "A Calkit directive comment must be followed by a fenced "
                "code block or a bulleted list",
                path=path,
                line=pending_line,
            )
        try:
            annotation, end = _read_comment_directive(lines, i)
        except ValueError as e:
            raise MarkdownParseError(str(e), path=path, line=i + 1)
        # What an include holds is another file's, so the blocks in it are
        # that file's to declare, not this one's
        if annotation is not None and annotation[0] == "include":
            fenced = _get_fenced(lines[end:])
            depth = 1
            j = end
            while j < len(lines):
                if not fenced[j - end]:
                    if _INCLUDE_RE.match(lines[j]):
                        depth += 1
                    elif _INCLUDE_END_RE.match(lines[j]):
                        depth -= 1
                        if not depth:
                            break
                j += 1
            if depth:
                raise MarkdownParseError(
                    "'calkit include' is not ended; add "
                    "'<!-- /calkit include -->' after what it includes",
                    path=path,
                    line=i + 1,
                )
            i = j + 1
            continue
        # Value and fragment markers are read by ``set_values`` and
        # ``set_includes``, not here; they live in prose and attach to
        # nothing
        if annotation is not None and annotation[0] not in (
            "value",
            "values",
            "fragment",
        ):
            pending = annotation
            pending_line = i + 1
        # Whatever a comment contains is commented out, fences included,
        # so skip past the whole of one whether it was a directive or not
        i = max(end, i + 1)
    if pending is not None:
        raise MarkdownParseError(
            f"'calkit {pending[1]['kind']}' must be followed by an image"
            if pending[0] == "image-source"
            else "A Calkit directive comment must be followed by a fenced "
            "code block or a bulleted list",
            path=path,
            line=pending_line,
        )
    return blocks


def _merge(
    pending: tuple[DirectiveKind, dict[str, Any]] | None,
    annotation: tuple[DirectiveKind, dict[str, Any]] | None,
) -> tuple[DirectiveKind, dict[str, Any]]:
    """Combine a preceding comment directive with a fence's own annotation.

    The comment exists to carry attributes too long for an info string, so
    the two are additive; a key given twice is an authoring mistake rather
    than something to silently resolve.
    """
    if pending is None:
        assert annotation is not None
        return annotation
    if annotation is None:
        return pending
    if pending[0] != annotation[0]:
        raise ValueError(
            f"Directive comment declares a '{pending[0]}' but the code "
            f"block declares a '{annotation[0]}'"
        )
    attrs = dict(pending[1])
    for key, value in annotation[1].items():
        if key in attrs:
            raise ValueError(
                f"Attribute '{key}' is set in both the directive comment "
                "and the code block"
            )
        attrs[key] = value
    return pending[0], attrs


# Parsed blocks, keyed by path and what the file looked like when read.
# Project info is expanded several times over a single status---once to
# check environments, once to compile, once for the status itself---and
# parsing dominates that work, so the same unchanged file would otherwise
# be read and scanned each time.
_PARSE_CACHE: dict[str, tuple[tuple[int, int], list[MarkdownBlock]]] = {}


def parse_markdown_file(path: str) -> list[MarkdownBlock]:
    """Extract Calkit-annotated blocks from a Markdown file.

    The returned blocks are shared between callers, so they must be read
    rather than modified.
    """
    key = Path(path).as_posix()
    try:
        stat = os.stat(path)
        stamp = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        stamp = None
    if stamp is not None:
        cached = _PARSE_CACHE.get(key)
        if cached is not None and cached[0] == stamp:
            return cached[1]
    with open(path, encoding="utf-8") as f:
        blocks = parse_markdown(f.read(), path=key)
    if stamp is not None:
        _PARSE_CACHE[key] = (stamp, blocks)
    return blocks


# Separator between a Markdown stage's own name and the name of a stage it
# declares, e.g. ``README.md/example``. DVC reserves ``@`` for the names it
# generates from a matrix, and a hand-written one is unaddressable: even
# ``dvc stage list`` refuses the file. ``:`` is no good either, since DVC
# splits a target on the first colon to find the dvc.yaml it belongs to.
STAGE_NAME_SEPARATOR = "/"


# Fence languages Calkit knows how to run, and the extension its extracted
# script needs so the ordinary script-stage machinery can execute it.
LANGUAGE_EXTENSIONS: dict[str, str] = {
    "python": ".py",
    "py": ".py",
    "r": ".R",
    "julia": ".jl",
    "jl": ".jl",
    "sh": ".sh",
    "bash": ".sh",
    "zsh": ".sh",
    "matlab": ".m",
    "octave": ".m",
}

# The stage kind each language compiles to. A Markdown stage is extracted
# to a real script, so it reuses the existing script stages rather than
# needing a runtime of its own.
LANGUAGE_STAGE_KINDS: dict[str, str] = {
    ".py": "python-script",
    ".R": "r-script",
    ".jl": "julia-script",
    ".sh": "shell-script",
    ".m": "matlab-script",
}


@dataclass
class MarkdownStageSpec:
    """One stage declared across a Markdown file's annotated blocks."""

    name: str
    language: str
    attrs: dict[str, Any]
    content: str
    script_path: str
    # 1-indexed line of the stage's first block, for error messages
    line: int = 0

    @property
    def stage_kind(self) -> str:
        return LANGUAGE_STAGE_KINDS[LANGUAGE_EXTENSIONS[self.language]]


def get_stage_script_path(
    markdown_path: str, stage_name: str, language: str, as_posix: bool = True
) -> str:
    """Return the path of the script extracted for a Markdown stage.

    Stages depend on this derived file rather than on the Markdown itself,
    so editing prose doesn't invalidate anything and editing a code block
    invalidates only the stage that block belongs to.
    """
    ext = LANGUAGE_EXTENSIONS[language]
    md_dir = os.path.dirname(markdown_path)
    # The extension is kept, so 'README.md' and 'README.markdown' don't
    # both derive into a directory named 'README'
    md_name = os.path.basename(markdown_path)
    p = os.path.join(".calkit", "markdown", md_dir, md_name, stage_name + ext)
    if as_posix:
        p = Path(p).as_posix()
    return p


def get_output_cache_path(
    markdown_path: str, stage_name: str, as_posix: bool = True
) -> str:
    """Return the path caching what a stage's output block claims.

    Stages depend on this rather than on it being an output, because
    output is injected after the pipeline has already run---nothing the
    stage command itself writes could satisfy an output declaration. As a
    dependency, an output block edited by hand makes its stage stale,
    which is what stops the file from quietly claiming something untrue.
    """
    md_dir = os.path.dirname(markdown_path)
    md_name = os.path.basename(markdown_path)
    p = os.path.join(
        ".calkit", "markdown", "outputs", md_dir, md_name, stage_name + ".txt"
    )
    if as_posix:
        p = Path(p).as_posix()
    return p


def extract_outputs(
    blocks: list[MarkdownBlock], markdown_path: str
) -> dict[str, str]:
    """Collect the output blocks in a Markdown file, keyed by stage name."""
    path = Path(markdown_path).as_posix()
    outputs: dict[str, str] = {}
    for block in blocks:
        if block.kind != "output":
            continue
        # 'stage' reads better on an output block than 'name' would, since
        # the block is not itself the stage
        name = block.attrs.get("stage") or block.attrs.get("name")
        if not name:
            raise MarkdownParseError(
                "An output block must name the stage it belongs to, e.g. "
                "'calkit output stage=my-stage'",
                path=path,
                line=block.line,
            )
        if str(name) in outputs:
            raise MarkdownParseError(
                f"Stage '{name}' has more than one output block",
                path=path,
                line=block.line,
            )
        outputs[str(name)] = block.content
    return outputs


def write_output_caches(
    outputs: dict[str, str], markdown_path: str, wdir: str | None = None
) -> dict[str, str]:
    """Write each output block's content to its cache file.

    Returns a map of stage name -> cache path.
    """
    paths = {}
    for stage_name, content in outputs.items():
        rel = get_output_cache_path(markdown_path, stage_name)
        paths[stage_name] = rel
        fpath = os.path.join(wdir, rel) if wdir is not None else rel
        text = (
            content
            if content.endswith("\n") or not content
            else (content + "\n")
        )
        if os.path.isfile(fpath):
            with open(fpath, encoding="utf-8") as f:
                if f.read() == text:
                    continue
        os.makedirs(os.path.dirname(fpath), exist_ok=True)
        with open(fpath, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    return paths


def prune_derived_files(
    markdown_path: str,
    stage_names: list[str],
    output_stage_names: list[str],
    wdir: str | None = None,
) -> list[str]:
    """Delete derived files for stages the Markdown no longer declares.

    Renaming or removing a stage would otherwise leave its extracted
    script and cached output behind, where they look like part of the
    project.
    """
    md_dir = os.path.dirname(markdown_path)
    md_name = os.path.basename(markdown_path)
    expected = {
        os.path.join(".calkit", "markdown", md_dir, md_name): {
            name + ext
            for name in stage_names
            for ext in set(LANGUAGE_EXTENSIONS.values())
        },
        os.path.join(".calkit", "markdown", "outputs", md_dir, md_name): {
            name + ".txt" for name in output_stage_names
        },
    }
    removed = []
    for rel_dir, keep in expected.items():
        dpath = os.path.join(wdir, rel_dir) if wdir is not None else rel_dir
        if not os.path.isdir(dpath):
            continue
        for fname in sorted(os.listdir(dpath)):
            fpath = os.path.join(dpath, fname)
            if not os.path.isfile(fpath) or fname in keep:
                continue
            os.remove(fpath)
            removed.append(Path(os.path.join(rel_dir, fname)).as_posix())
    return removed


def extract_stages(
    blocks: list[MarkdownBlock], markdown_path: str
) -> dict[str, MarkdownStageSpec]:
    """Group annotated blocks into stages, concatenating by name.

    Blocks sharing a name join in document order, which is what lets one
    example be narrated across several code blocks and still run as a
    single script.
    """
    path = Path(markdown_path).as_posix()
    specs: dict[str, MarkdownStageSpec] = {}
    for block in blocks:
        if block.kind != "stage":
            continue
        name = block.name
        if not name:
            raise MarkdownParseError(
                "A stage block must declare a name", path=path, line=block.line
            )
        check_name(name, "Stage", path, block.line)
        if block.language is None:
            raise MarkdownParseError(
                f"Stage '{name}' has a code block with no language, so "
                "Calkit can't tell how to run it",
                path=path,
                line=block.line,
            )
        language = block.language.lower()
        if language not in LANGUAGE_EXTENSIONS:
            raise MarkdownParseError(
                f"Stage '{name}' uses language '{block.language}', which "
                "Calkit can't run; supported languages are "
                f"{', '.join(sorted(set(LANGUAGE_EXTENSIONS)))}",
                path=path,
                line=block.line,
            )
        attrs = {k: v for k, v in block.attrs.items() if k != "name"}
        spec = specs.get(name)
        if spec is None:
            specs[name] = MarkdownStageSpec(
                name=name,
                language=language,
                attrs=attrs,
                content=block.content,
                script_path=get_stage_script_path(path, name, language),
                line=block.line,
            )
            continue
        if language != spec.language:
            raise MarkdownParseError(
                f"Stage '{name}' mixes languages '{spec.language}' and "
                f"'{language}'; a stage becomes one script, so its blocks "
                "must share a language",
                path=path,
                line=block.line,
            )
        for key, value in attrs.items():
            if key in spec.attrs and spec.attrs[key] != value:
                raise MarkdownParseError(
                    f"Stage '{name}' sets attribute '{key}' to conflicting "
                    f"values ({spec.attrs[key]!r} and {value!r})",
                    path=path,
                    line=block.line,
                )
            spec.attrs[key] = value
        spec.content += "\n\n" + block.content
    return specs


def extract_image_sources(
    blocks: list[MarkdownBlock], markdown_path: str
) -> dict[str, FigureExport]:
    """Group the images a Markdown file includes by the Google Workspace
    file they're exported from, each named for its first image unless it
    has a ``name``.

    Image paths are relative to the Markdown file, as it shows them, and
    are stored with Git unless ``storage=dvc`` or ``storage=none``, so they
    show wherever the file is rendered, e.g., on GitHub. A presentation's
    URL open at a slide, e.g., ``.../edit#slide=id.g2c3a1b9_0_12``, or a
    ``slide``, exports that slide alone.
    """
    import posixpath

    import calkit.google

    path = Path(markdown_path).as_posix()
    md_dir = posixpath.dirname(path)
    figures = []
    for block in blocks:
        if block.kind != "image-source":
            continue

        def fail(message: str) -> MarkdownParseError:
            return MarkdownParseError(message, path=path, line=block.line)

        stage_kind = block.attrs["kind"]
        unknown = set(block.attrs) - {
            "kind",
            "url",
            "storage",
            "name",
            "slide",
        }
        if unknown:
            raise fail(
                f"'calkit {stage_kind}' doesn't take "
                + ", ".join(sorted(unknown))
            )
        url = block.attrs.get("url")
        if not isinstance(url, str) or not url:
            raise fail(
                f"'calkit {stage_kind}' needs the URL of the file the image "
                "is exported from"
            )
        try:
            file_kind = calkit.google.FILE_KINDS[
                calkit.google.get_file_kind(url)
            ]
        except ValueError as e:
            raise fail(str(e))
        if file_kind.stage_kind != stage_kind:
            raise fail(
                f"{url} is a {file_kind.app} URL, so its images come from "
                f"'calkit {file_kind.stage_kind}'"
            )
        image = block.content
        if "://" in image or image.startswith("/"):
            raise fail(f"The image must be a file in the project, not {image}")
        # 'none' leaves the image untracked, i.e., made where it's needed
        storage = block.attrs.get("storage", "git")
        slide = block.attrs.get("slide")
        if (
            slide is not None
            and file_kind.stage_kind != "google-slides-export"
        ):
            raise fail(f"Only a presentation has slides, not {url}")
        name = block.attrs.get("name")
        figures.append(
            calkit.google.Figure(
                url=url,
                path=posixpath.join(md_dir, image),
                slide=None if slide is None else str(slide),
                storage=None if storage == "none" else storage,
                name=None if name is None else str(name),
                line=block.line,
            )
        )
    try:
        return calkit.google.get_figure_exports(figures)
    except calkit.google.FigureError as e:
        raise MarkdownParseError(str(e), path=path, line=e.line)


def write_stage_scripts(
    specs: dict[str, MarkdownStageSpec], wdir: str | None = None
) -> list[str]:
    """Write out each stage's extracted script, returning changed paths.

    Only files whose content actually differs are rewritten, since these
    are stage dependencies and a needless touch is a needless rerun.
    """
    changed = []
    for spec in specs.values():
        fpath = spec.script_path
        if wdir is not None:
            fpath = os.path.join(wdir, fpath)
        content = spec.content
        if not content.endswith("\n"):
            content += "\n"
        if os.path.isfile(fpath):
            with open(fpath, encoding="utf-8") as f:
                if f.read() == content:
                    continue
        os.makedirs(os.path.dirname(fpath), exist_ok=True)
        with open(fpath, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
        changed.append(spec.script_path)
    return changed


def get_stage_names(
    markdown_path: str, stage_name: str, pdf: bool = False
) -> list[str]:
    """Return the names of the pipeline stages a Markdown file declares,
    its PDF's if it builds one, and otherwise, if it includes text from
    other files, the one that fills it in, which has the file's own name.

    Used to resolve a target naming the file as a whole (``calkit run
    README.md``) into the stages it stands for, since those are what DVC
    knows about.
    """
    blocks = parse_markdown_file(markdown_path)
    specs = extract_stages(blocks, Path(markdown_path).as_posix())
    image_sources = extract_image_sources(
        blocks, Path(markdown_path).as_posix()
    )
    names = [
        stage_name + STAGE_NAME_SEPARATOR + name
        for name in list(specs) + list(image_sources)
    ]
    if pdf:
        names.append(stage_name + STAGE_NAME_SEPARATOR + "pdf")
    elif has_includes(markdown_path):
        names.append(stage_name)
    return names


def get_markdown_stages(ck_info: dict) -> dict[str, str]:
    """Map each markdown stage's name to the Markdown file it reads.

    A stage is addressed by its name, like any other kind; ``calkit xr``
    keys the stage by the file's path, which is what makes ``calkit run
    README.md`` work.
    """
    stages = ck_info.get("pipeline", {}).get("stages", {})
    if not isinstance(stages, dict):
        return {}
    return {
        name: Path(str(cfg["target_path"])).as_posix()
        for name, cfg in stages.items()
        if isinstance(cfg, dict)
        and cfg.get("kind") == "markdown"
        # Not a valid stage otherwise; expansion reports that properly
        and cfg.get("target_path")
    }


def get_image_source_stages(
    ck_info: dict, wdir: str | None = None
) -> dict[str, dict]:
    """The stages exporting what markdown stages' files include, by name,
    found without writing anything, e.g., to check their sources for edits.
    """
    stages = {}
    for stage_name, md_path in get_markdown_stages(ck_info).items():
        read_path = os.path.join(wdir, md_path) if wdir else md_path
        if not os.path.isfile(read_path):
            continue
        blocks = parse_markdown_file(read_path)
        for source in extract_image_sources(blocks, md_path).values():
            name = stage_name + STAGE_NAME_SEPARATOR + source.name
            stages[name] = source.stage
    return stages


class MarkdownDocument(BaseModel):
    """What a Markdown file declares, read in one pass."""

    path: str
    text: str
    blocks: list[MarkdownBlock]
    # Stage name -> the stage its blocks declare
    stages: dict[str, MarkdownStageSpec]
    # Stage name -> what its output block claims it printed
    outputs: dict[str, str]


def read_markdown(text: str, path: str) -> MarkdownDocument:
    """Read Markdown text into the stages and outputs it declares.

    Raises ``MarkdownParseError`` for an annotation that can't be read.
    """
    path = Path(path).as_posix()
    blocks = parse_markdown(text, path=path)
    return MarkdownDocument(
        path=path,
        text=text,
        blocks=blocks,
        stages=extract_stages(blocks, path),
        outputs=extract_outputs(blocks, path),
    )


class MarkdownEnvironments(BaseModel):
    """The environments a Markdown file's stages run in.

    Declared environments are those the file annotates; detected ones are
    built from the imports of stages that name none, and ``assignments``
    says which detected environment each such stage was given.
    """

    declared: dict[str, dict]
    detected: dict[str, dict]
    assignments: dict[str, str]

    @property
    def detected_public(self) -> dict[str, dict]:
        """Detected environments as they would be written to calkit.yaml."""
        return {
            name: {k: v for k, v in env.items() if not k.startswith("_")}
            for name, env in self.detected.items()
        }


def get_environments(
    doc: MarkdownDocument,
    existing_env_names: list[str] | None = None,
    default_env: str | None = None,
) -> MarkdownEnvironments:
    """Collect a file's declared environments and detect any it still needs.

    A detected environment is named to avoid both the project's existing
    environments and the ones the file declares.
    """
    declared = extract_environments(doc.blocks, doc.path)
    detected, assignments = detect_environments(
        doc.stages,
        doc.path,
        existing_env_names=list(existing_env_names or []) + list(declared),
        default_env=default_env,
    )
    return MarkdownEnvironments(
        declared=declared, detected=detected, assignments=assignments
    )


# Environment kinds that can be declared in Markdown, and the spec file
# each one is written to. A list of packages means something different to
# each toolchain, so the kind decides how the list is rendered.
ENV_SPEC_FILENAMES: dict[str, str] = {
    "uv-venv": "requirements.txt",
    "uv": "pyproject.toml",
    "conda": "environment.yml",
    "renv": "DESCRIPTION",
    "julia": "Project.toml",
}

# Which environment kind a stage's language implies, so a Markdown file
# declaring one environment for R or Julia code needn't spell it out.
LANGUAGE_ENV_KINDS: dict[str, str] = {
    # uv over uv-venv for Python: near enough the same interface, with a
    # better lock file
    "python": "uv",
    "py": "uv",
    "r": "renv",
    "julia": "julia",
    "jl": "julia",
}


_ENV_SOURCE_RE = re.compile(r"^(?:Generated from|Declared in) (?P<path>\S+)\.")


def env_source_path(env: dict) -> str | None:
    """Return the Markdown file an environment entry was generated from.

    The description written with a generated entry is the record of
    where it came from, which is what lets a later compile tell one of
    these from an environment the user wrote.
    """
    description = env.get("description") if isinstance(env, dict) else None
    if not isinstance(description, str):
        return None
    m = _ENV_SOURCE_RE.match(description)
    return None if m is None else m.group("path")


def _env_definition(env: dict) -> dict:
    """Return the parts of an environment that define it.

    The description is a generated annotation saying where the
    environment came from, so two entries differing only there are the
    same environment.
    """
    return {k: v for k, v in dict(env).items() if k != "description"}


def get_env_spec_path(
    env_name: str, kind: str = "uv-venv", as_posix: bool = True
) -> str:
    """Return the path of the spec file written for a Markdown environment.

    This lives alongside the specs Calkit already generates when it
    detects an environment for a stage, so the environment is an ordinary
    one by the time anything else looks at it.
    """
    p = os.path.join(".calkit", "envs", env_name, ENV_SPEC_FILENAMES[kind])
    if as_posix:
        p = Path(p).as_posix()
    return p


def _rel_root_from_spec(spec_path: str) -> str:
    """Path of the project root, relative to a spec file's directory."""
    return Path(os.path.relpath(".", os.path.dirname(spec_path))).as_posix()


def render_env_spec(
    kind: str,
    content: str,
    env_name: str,
    python: str | None = None,
    local_package: tuple[str | None, str] | None = None,
    wdir: str | None = None,
    spec_path: str | None = None,
) -> str:
    """Render a Markdown environment block into its spec file's content.

    A fenced block is taken verbatim, since that's the escape hatch for
    anything the list form can't say. A bulleted list is a list of
    package names, which each toolchain spells differently, so it's
    rendered through the same builders Calkit uses when it detects
    dependencies itself.

    ``local_package`` is ``(name, relative path to the project root)``
    when the environment installs the project's own package alongside
    other things, in which case the package comes from the working tree
    rather than a registry---read inside the repo, that is what the
    install command means.

    ``spec_path`` is where the spec is written, relative to ``wdir``,
    whose current content can save looking things up again.
    """
    import toml  # type: ignore[import-untyped]

    import calkit.environments

    if kind == "uv-venv":
        spec = content
        if local_package is not None:
            spec = spec.rstrip("\n") + f"\n-e {local_package[1]}\n"
        return spec
    deps = [line.strip() for line in content.splitlines() if line.strip()]
    if kind == "uv":
        kwargs = {} if python is None else {"python_version": python}
        all_deps = deps
        if local_package is not None and local_package[0] is not None:
            all_deps = deps + [local_package[0]]
        spec = calkit.environments.create_uv_pyproject_content(
            all_deps, project_name=env_name, **kwargs
        )
        if local_package is not None and local_package[0] is not None:
            spec += (
                "\n[tool.uv.sources]\n"
                f"{local_package[0]} = {{ path = "
                f'"{local_package[1]}", editable = true }}\n'
            )
        return spec
    if kind == "conda":
        spec = calkit.environments.create_conda_environment_content(
            deps, project_name=env_name
        )
        if local_package is not None:
            spec += f'  - pip\n  - pip:\n      - "-e {local_package[1]}"\n'
        return spec
    if kind == "renv":
        all_deps = deps
        if local_package is not None and local_package[0] is not None:
            all_deps = deps + [local_package[0]]
        spec = calkit.environments.create_r_description_content(
            all_deps, project_name=env_name
        )
        if local_package is not None:
            spec += f"Remotes: local::{local_package[1]}\n"
        return spec
    if kind == "julia":
        # The spec written last time already has its packages' UUIDs, which
        # otherwise need Julia, and without it would be written as names
        known_uuids: dict[str, str] = {}
        if spec_path is not None:
            full = os.path.join(wdir, spec_path) if wdir else spec_path
            try:
                known_uuids = dict(toml.load(full).get("deps", {}))
            except (OSError, toml.TomlDecodeError):
                pass
        spec = calkit.environments.create_julia_project_file_content(
            deps, project_name=env_name, known_uuids=known_uuids
        )
        if local_package is not None and local_package[0] is not None:
            uuid = local_package_uuid(wdir=wdir)
            if "[deps]" not in spec:
                spec += "\n[deps]\n"
            if uuid is not None:
                spec = spec.rstrip("\n") + (
                    f'\n{local_package[0]} = "{uuid}"\n'
                )
            spec += (
                f"\n[sources]\n{local_package[0]} = "
                f'{{path = "{local_package[1]}"}}\n'
            )
        return spec
    raise ValueError(f"Unsupported environment kind: {kind}")


def extract_environments(
    blocks: list[MarkdownBlock], markdown_path: str
) -> dict[str, dict]:
    """Collect the environment declarations in a Markdown file.

    The result is deliberately unfinished: an environment's kind can be
    left out and inferred from the language of the stages that use it, so
    the spec path and content aren't known until the stages are read too.
    Call ``resolve_environments`` to finish them.
    """
    path = Path(markdown_path).as_posix()
    envs: dict[str, dict] = {}
    for block in blocks:
        if block.kind != "environment":
            continue
        name = block.name
        if not name:
            raise MarkdownParseError(
                "An environment block must declare a name",
                path=path,
                line=block.line,
            )
        check_name(name, "Environment", path, block.line)
        install = (
            parse_install_block(block.content, block.language)
            if block.source == "fence"
            else None
        )
        if name in envs:
            # Two blocks of install commands under one name are additive:
            # a README often installs in stages, or shows the same package
            # fetched two ways, and both describe one environment.
            previous = envs[name].get("_install")
            if install is None or previous is None:
                raise MarkdownParseError(
                    f"Environment '{name}' is declared more than once",
                    path=path,
                    line=block.line,
                )
            if install.kind == previous.kind:
                install = merge_install_specs([previous, install])
            else:
                install = previous
            envs[name]["_install"] = install
            envs[name]["_content"] = "\n".join(install.packages)
            continue
        attrs = {k: v for k, v in block.attrs.items() if k != "name"}
        kind = attrs.pop("kind", None)
        if kind is not None and str(kind) not in ENV_SPEC_FILENAMES:
            raise MarkdownParseError(
                f"Environment '{name}' has kind '{kind}'; environments "
                "declared in Markdown must be one of "
                f"{', '.join(sorted(ENV_SPEC_FILENAMES))}",
                path=path,
                line=block.line,
            )
        env: dict = {"_kind": None if kind is None else str(kind)}
        python = attrs.pop("python", None)
        if python is not None:
            env["python"] = str(python)
        julia = attrs.pop("julia", None)
        if julia is not None:
            env["_julia"] = str(julia)
        description = attrs.pop("description", None)
        if description is not None:
            env["description"] = str(description)
        if attrs:
            raise MarkdownParseError(
                f"Environment '{name}' has unrecognized attribute(s): "
                f"{', '.join(sorted(attrs))}",
                path=path,
                line=block.line,
            )
        # A fence is the escape hatch for anything the list form can't
        # say, so it's kept verbatim whatever the kind.
        env["_verbatim"] = block.source == "fence"
        env["_content"] = block.content
        env["_line"] = block.line
        # ...unless the fence is a command that installs the packages,
        # which is how a README normally says what its code needs. That
        # states the same thing imperatively, so it's read as a package
        # list, and the installer chosen says which kind of environment
        # it is.
        if install is not None:
            env["_install"] = install
            env["_verbatim"] = False
            env["_content"] = "\n".join(install.packages)
            if kind is None:
                env["_kind"] = install.kind
        envs[name] = env
    return envs


def resolve_environments(
    envs: dict[str, dict],
    specs: dict[str, MarkdownStageSpec],
    markdown_path: str,
    default_env: str | None = None,
    wdir: str | None = None,
) -> dict[str, dict]:
    """Finish environment declarations, inferring kinds where they're absent.

    An R or Julia README shouldn't have to name its environment's kind
    when the code blocks using it already say what language they are.
    """
    path = Path(markdown_path).as_posix()
    # Which languages each environment is used by
    langs_by_env: dict[str, set[str]] = {}
    for spec in specs.values():
        env_name = spec.attrs.get("environment", default_env)
        if env_name is None:
            continue
        langs_by_env.setdefault(str(env_name), set()).add(spec.language)
    for name, env in envs.items():
        kind = env["_kind"]
        if kind is None:
            langs = langs_by_env.get(name, set())
            kinds = {
                LANGUAGE_ENV_KINDS[lang]
                for lang in langs
                if lang in LANGUAGE_ENV_KINDS
            }
            if len(kinds) > 1:
                raise MarkdownParseError(
                    f"Environment '{name}' is used by stages in more than "
                    f"one language ({', '.join(sorted(langs))}); give it an "
                    "explicit kind",
                    path=path,
                    line=env["_line"],
                )
            kind = kinds.pop() if kinds else "uv"
            env["_kind"] = kind
        python = env.pop("python", None)
        if python is not None and kind not in ("uv-venv", "uv"):
            raise MarkdownParseError(
                f"Environment '{name}' is a '{kind}' environment, which "
                "takes no 'python' version",
                path=path,
                line=env["_line"],
            )
        # A uv environment has no 'python' field; its version is declared
        # by the pyproject.toml the spec is rendered into.
        if python is not None and kind == "uv-venv":
            env["python"] = python
        if python is not None and kind == "uv":
            env["_python"] = python
        julia = env.pop("_julia", None)
        if julia is not None and kind != "julia":
            raise MarkdownParseError(
                f"Environment '{name}' is a '{kind}' environment, which "
                "takes no 'julia' version",
                path=path,
                line=env["_line"],
            )
        if kind == "julia":
            if julia is None:
                raise MarkdownParseError(
                    f"Environment '{name}' is a Julia environment, which "
                    "needs a version, e.g. 'calkit environment "
                    f"name={name} julia=1.12'",
                    path=path,
                    line=env["_line"],
                )
            env["julia"] = julia
        install = env.pop("_install", None)
        # A dev install says the environment includes this project itself.
        # Which other packages it names decides the shape: none, and the
        # project's own spec file already describes the environment, so
        # point at that; some, and a spec has to be generated for them,
        # with the project's package coming from the working tree rather
        # than a registry---read inside the repo, that is what the
        # install command means.
        local_pkg = (
            local_package_name(install.language, wdir=wdir)
            if install is not None
            else None
        )
        local_key = None if local_pkg is None else _requirement_key(local_pkg)
        others = [
            p
            for p in (install.packages if install is not None else [])
            if _requirement_key(p) != local_key
        ]
        is_dev = install is not None and (
            install.dev
            or (local_key is not None and len(others) < len(install.packages))
        )
        dev_spec = resolve_dev_install(install, wdir=wdir) if is_dev else None
        # The generated form needs the package's name to refer to it; a
        # project without one (a bare requirements.txt, say) can still be
        # named by path in a requirements file
        local_dev = (
            is_dev
            and others
            and dev_spec is not None
            and (local_pkg is not None or kind == "uv-venv")
        )
        if local_dev:
            env["path"] = get_env_spec_path(name, kind=kind)
            env["_spec_content"] = render_env_spec(
                kind,
                "\n".join(others),
                name,
                python=python,
                local_package=(local_pkg, _rel_root_from_spec(env["path"])),
                wdir=wdir,
                spec_path=env["path"],
            )
            env["kind"] = kind
            if python is not None and kind == "uv":
                env["_python"] = python
            env.setdefault(
                "description",
                f"Generated from {path}. "
                "Changes made here will be overwritten.",
            )
            continue
        if dev_spec is not None:
            kind, env["kind"] = dev_spec[0], dev_spec[0]
            env["path"] = dev_spec[1]
        elif install is not None and install.spec_path:
            # ...as does a command naming a spec file, when it is there
            spec_path = install.spec_path
            full = os.path.join(wdir, spec_path) if wdir else spec_path
            if os.path.isfile(full):
                env["path"] = Path(spec_path).as_posix()
            else:
                env["path"] = get_env_spec_path(name, kind=kind)
        else:
            env["path"] = get_env_spec_path(name, kind=kind)
        env["kind"] = kind
        if dev_spec is not None or env["path"] != get_env_spec_path(
            name, kind=kind
        ):
            # The spec is a file the project already keeps, so leave it be
            env["_spec_content"] = None
            env.setdefault("description", f"Declared in {path}.")
        elif env["_verbatim"]:
            env["_spec_content"] = env["_content"]
        else:
            env["_spec_content"] = render_env_spec(
                kind,
                env["_content"],
                name,
                python=python,
                wdir=wdir,
                spec_path=env["path"],
            )
        if env["_spec_content"] is not None:
            # Say where this came from in the environment itself rather
            # than a YAML comment, which a user could delete without the
            # notice being restored. This mirrors the 'desc' Calkit
            # writes on DVC stages.
            env.setdefault(
                "description",
                f"Generated from {path}. "
                "Changes made here will be overwritten.",
            )
    return envs


def write_env_specs(envs: dict[str, dict], wdir: str | None = None) -> None:
    """Write each Markdown environment's spec file, if it changed.

    The spec is derived, but it is what ``uv`` reads and what the lock is
    resolved from, so it must be byte-stable or the lock churns on every
    compile.
    """
    for env in envs.values():
        # An environment that points at a spec file already in the project
        # -- what a dev install declares -- has nothing to generate
        if env.get("_spec_content") is None:
            continue
        # uv resolves its interpreter from a .python-version in the project
        # directory. Without one the version only floats above the
        # requires-python floor, so the environment isn't really pinned.
        python = env.get("_python")
        if python is not None:
            pv_path = os.path.join(
                os.path.dirname(env["path"]), ".python-version"
            )
            if wdir is not None:
                pv_path = os.path.join(wdir, pv_path)
            pv_content = str(python) + "\n"
            if not os.path.isfile(pv_path) or (
                open(pv_path, encoding="utf-8").read() != pv_content
            ):
                os.makedirs(os.path.dirname(pv_path), exist_ok=True)
                with open(pv_path, "w", encoding="utf-8", newline="\n") as f:
                    f.write(pv_content)
        content = env["_spec_content"]
        if not content.endswith("\n"):
            content += "\n"
        fpath = env["path"]
        if wdir is not None:
            fpath = os.path.join(wdir, fpath)
        if os.path.isfile(fpath):
            with open(fpath, encoding="utf-8") as f:
                if f.read() == content:
                    continue
        os.makedirs(os.path.dirname(fpath), exist_ok=True)
        with open(fpath, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)


@dataclass
class MarkdownExpansion:
    """What a project's Markdown files contributed to its pipeline."""

    ck_info: dict
    # The Markdown files that were expanded, so their previously generated
    # entries can be told apart from a user's own
    markdown_paths: list[str] = field(default_factory=list)
    script_paths: list[str] = field(default_factory=list)
    # Environment name -> definition, and the file that declared it
    environments: dict[str, dict] = field(default_factory=dict)
    environment_sources: dict[str, str] = field(default_factory=dict)
    # Pipeline stage name -> path caching that stage's output block
    output_cache_paths: dict[str, str] = field(default_factory=dict)
    # Derived files deleted because the Markdown no longer declares them
    removed_paths: list[str] = field(default_factory=list)


def expand_ck_info(
    ck_info: dict, wdir: str | None = None
) -> MarkdownExpansion:
    """Return project info with markdown stages replaced by what they
    declare, and stages added to export the figures other documents show
    from Google files.

    A markdown stage stands in for however many stages and environments
    its file declares. Expanding here rather than at compile time means
    everything that reads project info---environment checking, lock file
    paths, status filtering---sees ordinary stages and environments and
    needs no knowledge of Markdown.

    The input is not modified, so callers that go on to write
    ``calkit.yaml`` can't accidentally persist derived entries.

    Environments are returned as well as merged, because they have to be
    persisted to ``calkit.yaml``: a stage's command runs ``calkit xenv``
    as a subprocess, which reads the environment back off disk.
    """
    from copy import deepcopy

    import calkit.google

    stages = ck_info.get("pipeline", {}).get("stages", {})
    if not isinstance(stages, dict):
        return MarkdownExpansion(ck_info=ck_info)
    md_stage_names = [
        name
        for name, cfg in stages.items()
        if isinstance(cfg, dict) and cfg.get("kind") == "markdown"
    ]
    figure_stages = calkit.google.get_figure_stages(ck_info, wdir=wdir)
    if not md_stage_names and not figure_stages:
        return MarkdownExpansion(ck_info=ck_info)
    out = deepcopy(ck_info)
    out_stages = out["pipeline"]["stages"]
    for name, stage in figure_stages.items():
        # The same stage is this expansion's own, e.g., expanding again
        if name in out_stages and out_stages[name] != stage:
            raise ValueError(
                f"Stage '{name}', which exports a figure a document shows, "
                "conflicts with an existing pipeline stage"
            )
        out_stages[name] = stage
    # A key with nothing under it is none
    if out.get("environments") is None:
        out["environments"] = {}
    out_envs = out["environments"]
    if not isinstance(out_envs, dict):
        raise ValueError("Project 'environments' must be a mapping")
    result = MarkdownExpansion(ck_info=out)
    for stage_name in md_stage_names:
        md_cfg = out_stages.pop(stage_name)
        # Markdown stages are removed here, before the pipeline is
        # validated, so nothing else would catch a typo'd key in one.
        from calkit.models.pipeline import MarkdownStage

        try:
            md_stage = MarkdownStage.model_validate(
                dict(md_cfg) | {"name": stage_name}
            )
        except Exception as e:
            raise ValueError(
                f"Markdown stage '{stage_name}' is not defined properly: {e}"
            )
        md_path = md_stage.markdown_path
        if md_path in result.markdown_paths:
            raise ValueError(
                f"Markdown stage '{stage_name}' reads '{md_path}', which "
                "another markdown stage already does"
            )
        result.markdown_paths.append(md_path)
        read_path = os.path.join(wdir, md_path) if wdir else md_path
        if not os.path.isfile(read_path):
            raise ValueError(
                f"Markdown stage '{stage_name}' points at '{md_path}', "
                "which does not exist"
            )
        blocks = parse_markdown_file(read_path)
        envs = extract_environments(blocks, md_path)
        specs = extract_stages(blocks, md_path)
        image_sources = extract_image_sources(blocks, md_path)
        if (
            not specs
            and not image_sources
            and md_stage.pdf is None
            and not has_includes(read_path)
        ):
            raise ValueError(
                f"Markdown stage '{stage_name}' declares no stages; "
                "annotate a code block with 'calkit stage name=<name>' "
                "to define one, give an image's Google source, e.g., with "
                "'calkit google-drawings-export', include another file's "
                "text with 'calkit include', or build the file into a PDF "
                "with 'pdf'"
            )
        # A file declaring exactly one environment shouldn't have to name
        # it on every block.
        default_env = md_cfg.get("environment")
        if default_env is None and len(envs) == 1:
            default_env = next(iter(envs))
        # Kinds can be inferred from the languages of the stages using
        # each environment, so this needs both halves read first.
        envs = resolve_environments(
            envs, specs, md_path, default_env=default_env, wdir=wdir
        )
        for env_name, env in envs.items():
            public = {k: v for k, v in env.items() if not k.startswith("_")}
            # Two files can't both own one environment, however alike
            # their entries look: the spec file is written from whichever
            # was read last, and the other file's stages would run in it.
            other = result.environment_sources.get(env_name)
            if other is not None:
                raise ValueError(
                    f"Environment '{env_name}' is declared in both "
                    f"'{other}' and '{md_path}'; it can only be defined in "
                    "one place"
                )
            existing = out_envs.get(env_name)
            # An identical entry is this same definition written back on
            # an earlier compile, not a competing one.
            if existing is not None and _env_definition(
                existing
            ) != _env_definition(public):
                raise ValueError(
                    f"Environment '{env_name}' is declared in '{md_path}' "
                    "and differently in calkit.yaml; it can only be defined "
                    "in one place"
                )
            out_envs[env_name] = public
            result.environments[env_name] = public
            result.environment_sources[env_name] = md_path
        write_env_specs(envs, wdir=wdir)
        write_stage_scripts(specs, wdir=wdir)
        result.script_paths += [s.script_path for s in specs.values()]
        # An output block is cached to a file the stage depends on, so
        # editing the block by hand makes the stage stale rather than
        # leaving the file quietly claiming something untrue.
        outputs = extract_outputs(blocks, md_path)
        unknown = set(outputs) - set(specs)
        if unknown:
            raise ValueError(
                f"{md_path} has output block(s) for stage(s) that it does "
                f"not declare: {', '.join(sorted(unknown))}"
            )
        output_cache_paths = write_output_caches(outputs, md_path, wdir=wdir)
        result.output_cache_paths.update(
            {
                stage_name + STAGE_NAME_SEPARATOR + name: path
                for name, path in output_cache_paths.items()
            }
        )
        result.removed_paths += prune_derived_files(
            md_path,
            stage_names=list(specs),
            output_stage_names=list(outputs),
            wdir=wdir,
        )
        for spec in specs.values():
            sub_name = stage_name + STAGE_NAME_SEPARATOR + spec.name
            if sub_name in out_stages:
                raise ValueError(
                    f"Stage '{sub_name}' from '{md_path}' conflicts with an "
                    "existing pipeline stage"
                )
            sub: dict = {
                "kind": spec.stage_kind,
                "script_path": spec.script_path,
            }
            # What the file declares for itself applies to every stage in
            # it; a block's own attributes then take precedence
            for key in ("always_run", "frozen", "scheduler"):
                if key in md_cfg and md_cfg[key] is not None:
                    sub[key] = md_cfg[key]
            sub.update(spec.attrs)
            inputs = list(md_cfg.get("inputs") or []) + [
                i
                for i in spec.attrs.get("inputs") or []
                if i not in (md_cfg.get("inputs") or [])
            ]
            cache_path = output_cache_paths.get(spec.name)
            if cache_path is not None:
                inputs.append(cache_path)
            if inputs:
                sub["inputs"] = inputs
            if "environment" not in sub:
                sub["environment"] = default_env or "_system"
            if spec.stage_kind == "shell-script" and "shell" not in sub:
                sub["shell"] = "sh" if spec.language == "sh" else spec.language
            out_stages[sub_name] = sub
        # Each Google file whose exports it shows is exported by its own
        # stage, which goes out of date when the file is edited
        for source in image_sources.values():
            sub_name = stage_name + STAGE_NAME_SEPARATOR + source.name
            if sub_name in out_stages:
                raise ValueError(
                    f"Stage '{sub_name}' from '{md_path}' conflicts with an "
                    "existing pipeline stage"
                )
            sub = source.stage
            # Freezing the file, or always running it, applies to its
            # exports too, but its inputs and scheduler are for its code
            for key in ("always_run", "frozen"):
                if md_cfg.get(key) is not None:
                    sub[key] = md_cfg[key]
            out_stages[sub_name] = sub
        if md_stage.pdf is not None:
            pdf_name = stage_name + STAGE_NAME_SEPARATOR + "pdf"
            if pdf_name in out_stages:
                raise ValueError(
                    f"Stage '{pdf_name}' from '{md_path}' conflicts with an "
                    "existing pipeline stage"
                )
            pdf = md_stage.pdf
            with open(read_path, encoding="utf-8") as f:
                text = f.read()
            # What it shows, but not the file of values quoted from
            # references, which isn't there without any: those, and the
            # questions its values link to, are in its part of calkit.yaml
            from calkit.references.values import is_values_path

            inputs = list(md_cfg.get("inputs") or []) + [
                p
                for p in pdf_inputs(
                    text, md_path, results=results_by_name(ck_info), wdir=wdir
                )
                if not is_values_path(p)
            ]
            sub = {
                "kind": "markdown-pdf",
                "environment": pdf.environment,
                "target_path": md_path,
                "pdf_path": pdf.output_path
                or Path(md_path).with_suffix(".pdf").as_posix(),
                "filters": pdf.filters,
                "pandoc_args": pdf.args,
                "pdf_storage": pdf.storage,
                "inputs": inputs,
            }
            if pdf.template_path is not None:
                sub["template_path"] = pdf.template_path
            for key in ("always_run", "frozen"):
                if md_cfg.get(key) is not None:
                    sub[key] = md_cfg[key]
            out_stages[pdf_name] = sub
        elif has_includes(read_path):
            # Filling in includes is done to the whole file, so it's the
            # stage's own work, which building a PDF does as well
            sub = {
                "kind": "markdown-includes",
                "environment": "_system",
                "target_path": md_path,
            }
            for key in ("always_run", "frozen"):
                if md_cfg.get(key) is not None:
                    sub[key] = md_cfg[key]
            out_stages[stage_name] = sub
    # A file a stage writes isn't there to read a part of until it has run,
    # so all of it is an input, which puts that stage first
    made = {
        Path(path).as_posix()
        for stage in out_stages.values()
        if isinstance(stage, dict)
        for output in stage.get("outputs") or []
        if isinstance(
            path := output.get("path") if isinstance(output, dict) else output,
            str,
        )
    }
    for stage in out_stages.values():
        if (
            isinstance(stage, dict)
            and stage.get("kind") == "markdown-includes"
        ):
            read_path = os.path.join(wdir or "", stage["target_path"])
            stage["inputs"] = [
                path
                for path, _ in get_included_parts(
                    read_path, stage["target_path"]
                )
                if path in made
                or any(p.as_posix() in made for p in Path(path).parents)
            ]
    return result


# Languages whose dependencies Calkit can read out of the code itself.
# Shell and MATLAB have no import statements to go on, so stages in those
# languages keep whatever environment they were given.
# Fence languages whose content is a shell session rather than a program.
SHELL_LANGUAGES = frozenset(
    {"sh", "bash", "zsh", "shell", "console", "shell-session", "terminal"}
)

# Which environment kind each installer produces, and the language whose
# stages it therefore serves.
INSTALLER_ENV_KINDS: dict[str, str] = {
    "pip": "uv-venv",
    "uv-pip": "uv-venv",
    "uv": "uv",
    "conda": "conda",
    "julia": "julia",
    "r": "renv",
}
ENV_KIND_LANGUAGES: dict[str, str] = {
    "uv-venv": "python",
    "uv": "python",
    "conda": "python",
    "julia": "julia",
    "renv": "r",
}

# The spec file a dev install resolves to, in the order a language's
# toolchains are preferred when more than one is present.
DEV_INSTALL_SPECS: dict[str, list[tuple[str, str]]] = {
    "python": [
        ("uv", "pyproject.toml"),
        ("uv-venv", "requirements.txt"),
        ("conda", "environment.yml"),
    ],
    "julia": [("julia", "Project.toml")],
    "r": [("renv", "DESCRIPTION")],
}

# Options that consume the token after them, so their value isn't mistaken
# for a package name---``conda install -c conda-forge numpy`` asks for one
# package, not two.
_VALUE_OPTIONS = frozenset(
    {
        "-c",
        "--channel",
        "-n",
        "--name",
        "-p",
        "--prefix",
        "-f",
        "--file",
        "-r",
        "--requirement",
        "--python",
        "--index-url",
        "--extra-index-url",
        "--find-links",
        "--group",
        "--target",
        "--constraint",
    }
)
_SPEC_FILE_OPTIONS = frozenset({"-r", "--requirement", "-f", "--file"})


@dataclass
class InstallSpec:
    """What a block of install commands asks for."""

    kind: str
    packages: list[str] = field(default_factory=list)
    # Set when the command installs the project in the working directory
    # (``pip install -e .``, ``Pkg.develop(path=".")``, ``uv sync``), which
    # is an environment already described by a spec file on disk
    dev: bool = False
    # Set when the command names a spec file, as ``pip install -r`` does
    spec_path: str | None = None

    @property
    def language(self) -> str:
        return ENV_KIND_LANGUAGES[self.kind]


def _requirement_key(requirement: str) -> str:
    """Reduce a requirement to the package it names, for de-duplication.

    A README often shows the same install more than once---over SSH and
    over HTTPS, say---and those are alternatives, not two dependencies.
    """
    req = requirement.strip()
    # PEP 508 names the package before the URL it comes from
    m = re.match(r"^(?P<name>[A-Za-z0-9._-]+)\s*@\s*\S+$", req)
    if m is not None:
        return _normalize_package_name(m.group("name"))
    if "://" in req:
        name = req.rstrip("/").rsplit("/", 1)[-1]
        name = name.split("#")[0].split("?")[0]
        return _normalize_package_name(name.removesuffix(".git"))
    for sep in ["===", "==", ">=", "<=", "~=", "!=", ">", "<", "[", ";", "="]:
        req = req.split(sep)[0]
    return _normalize_package_name(req)


def _normalize_package_name(name: str) -> str:
    """Normalize a package name the way a package index would."""
    return re.sub(r"[-_.]+", "-", name.strip()).lower()


# The prompts a session transcript writes before what was typed. ``pkg>``
# is missing on purpose: it marks Julia's package mode, so it is read
# rather than stripped.
_PROMPT_RE = re.compile(r"^(?:\$|%|>>>|\.\.\.|julia>|help\?>|shell>)\s+")
# What marks a block as a transcript of a session rather than a script:
# its output is interleaved with its input, so it can't be run as it
# stands, and Calkit leaves it alone rather than guessing which is which.
_TRANSCRIPT_RE = re.compile(r"^(?:>>>|\.\.\.|julia>|pkg>|help\?>|In \[\d+\]:)")


def is_repl_transcript(content: str) -> bool:
    """Determine whether a block is a session transcript, not a script."""
    return any(
        _TRANSCRIPT_RE.match(line.strip()) for line in content.splitlines()
    )


def _strip_prompt(line: str) -> str:
    """Drop the prompt a session transcript writes before what was typed."""
    stripped = line.strip()
    return _PROMPT_RE.sub("", stripped).strip()


def _parse_shell_install(line: str) -> InstallSpec | None:
    """Read one shell command as an install, or return None if it isn't."""
    import shlex

    try:
        tokens = shlex.split(line, comments=True)
    except ValueError:
        return None
    while tokens and tokens[0] in ("sudo", "!"):
        tokens = tokens[1:]
    if not tokens:
        return None
    installer: str | None = None
    dev = False
    rest: list[str] = []
    if tokens[0] in ("pip", "pip3") and tokens[1:2] == ["install"]:
        installer, rest = "pip", tokens[2:]
    elif tokens[:4] == ["python", "-m", "pip", "install"]:
        installer, rest = "pip", tokens[4:]
    elif tokens[0] == "uv" and tokens[1:2] == ["add"]:
        installer, rest = "uv", tokens[2:]
    elif tokens[:3] == ["uv", "pip", "install"]:
        installer, rest = "uv-pip", tokens[3:]
    elif tokens[0] == "uv" and tokens[1:2] in (["sync"], ["lock"]):
        # These operate on the project in the working directory, so what
        # they declare is that project's own environment
        installer, dev, rest = "uv", True, []
    elif tokens[0] in ("conda", "mamba", "micromamba"):
        if tokens[1:2] == ["install"]:
            installer, rest = "conda", tokens[2:]
        elif tokens[1:3] == ["env", "create"]:
            installer, rest = "conda", tokens[3:]
        elif tokens[1:2] == ["create"]:
            installer, rest = "conda", tokens[2:]
        else:
            return None
    if installer is None:
        return None
    packages: list[str] = []
    spec_path: str | None = None
    i = 0
    while i < len(rest):
        arg = rest[i]
        if arg.startswith("-"):
            flag, _, inline = arg.partition("=")
            if inline:
                if flag in _SPEC_FILE_OPTIONS:
                    spec_path = inline
                i += 1
                continue
            if flag in _VALUE_OPTIONS:
                if flag in _SPEC_FILE_OPTIONS and i + 1 < len(rest):
                    spec_path = rest[i + 1]
                i += 2
                continue
            i += 1
            continue
        if arg in (".", "./") or arg.startswith(("./", "../")):
            dev = True
        else:
            packages.append(arg)
        i += 1
    if not (packages or dev or spec_path):
        return None
    return InstallSpec(
        kind=INSTALLER_ENV_KINDS[installer],
        packages=packages,
        dev=dev,
        spec_path=spec_path,
    )


_JULIA_ADD_RE = re.compile(r"Pkg\.add\.?\((?P<args>.*)\)\s*$", re.DOTALL)
_JULIA_DEV_RE = re.compile(r"Pkg\.(?:develop|dev)\s*\(")
_JULIA_PKG_MODE_RE = re.compile(r"^(?:pkg>|julia>\s*\]|\])\s*(?P<rest>.*)$")
_QUOTED_RE = re.compile(r"""["']([^"']+)["']""")
# Statements that say "use the project here" rather than fetch something
_JULIA_PROJECT_CALLS = ("Pkg.instantiate(", "Pkg.activate(", "Pkg.resolve(")
_JULIA_NOOP_CALLS = ("Pkg.status(", "Pkg.precompile(", "Pkg.update(")


def _parse_julia_install(content: str) -> InstallSpec | None:
    """Read a Julia block as ``Pkg`` calls, or return None if it isn't one."""
    packages: list[str] = []
    dev = False
    saw_install = False
    for statement in _install_statements(content, separators=";"):
        mode = _JULIA_PKG_MODE_RE.match(statement)
        if mode is not None:
            rest = mode.group("rest").split()
            if rest[:1] == ["add"]:
                packages += rest[1:]
                saw_install = True
                continue
            if rest[:1] in (["dev"], ["develop"]):
                dev = True
                saw_install = True
                continue
            if rest[:1] in (["instantiate"], ["activate"], ["resolve"]):
                dev = True
                saw_install = True
                continue
            return None
        if statement in ("using Pkg", "import Pkg"):
            continue
        if statement.startswith(_JULIA_NOOP_CALLS):
            continue
        if statement.startswith(_JULIA_PROJECT_CALLS):
            dev = True
            saw_install = True
            continue
        if _JULIA_DEV_RE.match(statement):
            dev = True
            saw_install = True
            continue
        m = _JULIA_ADD_RE.match(statement)
        if m is None:
            return None
        found = _QUOTED_RE.findall(m.group("args"))
        if not found:
            return None
        packages += found
        saw_install = True
    if not saw_install:
        return None
    return InstallSpec(kind="julia", packages=packages, dev=dev)


_R_INSTALL_RE = re.compile(
    r"^(?:utils::)?install\.packages\s*\((?P<args>.*)\)\s*$", re.DOTALL
)
_R_REMOTE_RE = re.compile(
    r"^(?:remotes|devtools|pak)::(?:install_github|install_gitlab|pkg_install)"
    r"\s*\((?P<args>.*)\)\s*$",
    re.DOTALL,
)
_R_SELF_RE = re.compile(
    r"^(?:renv::(?:restore|init|snapshot|hydrate)|devtools::install|"
    r"renv::install)\s*\(\s*\)\s*$"
)


def _parse_r_install(content: str) -> InstallSpec | None:
    """Read an R block as package installs, or return None if it isn't."""
    packages: list[str] = []
    dev = False
    saw_install = False
    for statement in _install_statements(content, separators=";"):
        if _R_SELF_RE.match(statement):
            dev = True
            saw_install = True
            continue
        m = _R_INSTALL_RE.match(statement) or _R_REMOTE_RE.match(statement)
        if m is None:
            if statement.startswith("renv::install("):
                m = re.match(r"^renv::install\((?P<args>.*)\)\s*$", statement)
            if m is None:
                return None
        args = m.group("args")
        found = _QUOTED_RE.findall(args)
        if not found:
            return None
        for pkg in found:
            # A GitHub remote is written owner/repo; the package is the repo
            packages.append(pkg.rsplit("/", 1)[-1])
        saw_install = True
    if not saw_install:
        return None
    return InstallSpec(kind="renv", packages=packages, dev=dev)


def _install_statements(content: str, separators: str = "") -> list[str]:
    """Split block content into statements, dropping blanks and comments."""
    statements = []
    for line in content.splitlines():
        line = _strip_prompt(line)
        if not line or line.startswith("#"):
            continue
        parts = [line]
        for sep in separators:
            parts = [p for part in parts for p in part.split(sep)]
        for part in parts:
            part = part.strip()
            if part and not part.startswith("#"):
                statements.append(part)
    return statements


def parse_install_block(
    content: str, language: str | None
) -> InstallSpec | None:
    """Read a code block as an environment declared by installing it.

    A README says what a project needs by showing the command that
    installs it, not by listing packages, so those commands are read as
    the environment they describe. Every statement in the block has to be
    an install for it to count: a block that also does work is code.
    """
    if not content.strip():
        return None
    lang = (language or "").lower()
    if lang in ("julia", "jl"):
        return _parse_julia_install(content)
    if lang == "r":
        return _parse_r_install(content)
    if lang not in SHELL_LANGUAGES:
        return None
    specs = []
    for statement in _install_statements(content):
        spec = _parse_shell_install(statement)
        if spec is None:
            return None
        specs.append(spec)
    if not specs:
        return None
    # A block that mixes installers---pip then conda---is describing
    # alternatives rather than one environment, so the first wins
    kind = specs[0].kind
    merged = InstallSpec(kind=kind)
    for spec in specs:
        if spec.kind != kind:
            continue
        merged.dev = merged.dev or spec.dev
        merged.spec_path = merged.spec_path or spec.spec_path
        merged.packages += spec.packages
    return merged


def merge_install_specs(specs: list[InstallSpec]) -> InstallSpec:
    """Combine a language's install blocks into the environment they mean."""
    merged = InstallSpec(kind=specs[0].kind)
    seen: set[str] = set()
    for spec in specs:
        merged.dev = merged.dev or spec.dev
        merged.spec_path = merged.spec_path or spec.spec_path
        for package in spec.packages:
            key = _requirement_key(package)
            if key in seen:
                continue
            seen.add(key)
            merged.packages.append(package)
    return merged


# Where a package of each language keeps its own spec and its source, so
# a project can recognize an install of itself.
LOCAL_PACKAGE_SPECS: dict[str, tuple[str, list[str]]] = {
    # Python's source directory is named for the module, so it is worked
    # out from the package name rather than listed here
    "python": ("pyproject.toml", []),
    "julia": ("Project.toml", ["src"]),
    "r": ("DESCRIPTION", ["R"]),
}


def local_package_name(language: str, wdir: str | None = None) -> str | None:
    """Return the name of the package the project itself defines, if any."""
    entry = LOCAL_PACKAGE_SPECS.get(language)
    if entry is None:
        return None
    fname = entry[0]
    path = os.path.join(wdir, fname) if wdir else fname
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return None
    if fname == "DESCRIPTION":
        m = re.search(r"^Package:\s*(\S+)\s*$", text, re.MULTILINE)
        return m.group(1) if m else None
    try:
        import tomllib

        data = tomllib.loads(text)
    except Exception:
        return None
    if fname == "Project.toml":
        name = data.get("name")
    else:
        name = (data.get("project") or {}).get("name")
    return str(name) if name else None


def local_package_uuid(wdir: str | None = None) -> str | None:
    """Return the UUID of the Julia package the project itself defines."""
    path = os.path.join(wdir, "Project.toml") if wdir else "Project.toml"
    if not os.path.isfile(path):
        return None
    try:
        import tomllib

        with open(path, "rb") as f:
            uuid = tomllib.load(f).get("uuid")
    except Exception:
        return None
    return str(uuid) if uuid else None


def env_local_source_language(
    env: dict, wdir: str | None = None
) -> str | None:
    """Return the language of an env that installs the project's own package.

    That is either an environment pointing straight at the project's own
    spec file, or a generated one that names the project root as a path
    dependency. Either way the install is a pointer to the working tree,
    so the package's source has to be a dependency of the stages using
    the environment.
    """
    language = ENV_KIND_LANGUAGES.get(str(env.get("kind", "")))
    path = env.get("path")
    if language is None or not path:
        return None
    spec_entry = LOCAL_PACKAGE_SPECS.get(language)
    if spec_entry is not None and path == spec_entry[0]:
        return language
    full = os.path.join(wdir, path) if wdir else path
    if not os.path.isfile(full):
        return None
    try:
        with open(full, encoding="utf-8") as f:
            content = f.read()
    except OSError:
        return None
    return language if _rel_root_from_spec(path) in content else None


def local_package_source_paths(
    language: str, wdir: str | None = None
) -> list[str]:
    """Return the paths holding the source of the project's own package.

    A stage running in an environment that installed the project has to
    rerun when the project's code changes, and the lock file says nothing
    about that---an editable install is a pointer to the working tree.
    """
    name = local_package_name(language, wdir=wdir)
    entry = LOCAL_PACKAGE_SPECS.get(language)
    if name is None or entry is None:
        return []
    _, source_dirs = entry
    if language == "python":
        # Distributions normalize the name; directories use the module
        # spelling, which replaces separators with underscores
        module = re.sub(r"[-.]+", "_", name)
        candidates = [os.path.join("src", module), module]
    else:
        candidates = list(source_dirs)
    found = []
    for candidate in candidates:
        full = os.path.join(wdir, candidate) if wdir else candidate
        if os.path.isdir(full):
            found.append(Path(candidate).as_posix())
    # A src layout's packages needn't be named for the distribution, e.g.,
    # 'analysis' in a project called 'my-paper', so they're found by their
    # __init__.py, which leaves out build residue beside them, e.g., egg-info
    src_dir = os.path.join(wdir, "src") if wdir else "src"
    if language == "python" and not found and os.path.isdir(src_dir):
        for entry in sorted(os.listdir(src_dir)):
            if os.path.isfile(os.path.join(src_dir, entry, "__init__.py")):
                found.append(f"src/{entry}")
    return found


def installs_local_package(spec: InstallSpec, wdir: str | None = None) -> bool:
    """Determine whether an install names the project's own package.

    A README tells a reader to install the package from wherever it is
    published; read inside the package's own repo, that same line means
    the copy in the working tree.
    """
    name = local_package_name(spec.language, wdir=wdir)
    if name is None:
        return False
    key = _requirement_key(name)
    return any(_requirement_key(pkg) == key for pkg in spec.packages)


def resolve_dev_install(
    spec: InstallSpec, wdir: str | None = None
) -> tuple[str, str] | None:
    """Find the spec file a dev install refers to, as (kind, path).

    ``pip install -e .`` says the environment is this project, which is
    already described by whatever spec file sits in the project
    directory---so the environment points at that file rather than one
    Calkit generates.
    """
    candidates = DEV_INSTALL_SPECS.get(spec.language, [])
    # The installer that was named wins if its own spec file is there
    ordered = sorted(candidates, key=lambda kp: kp[0] != spec.kind)
    for kind, fname in ordered:
        path = os.path.join(wdir, fname) if wdir else fname
        if os.path.isfile(path):
            return kind, fname
    return None


LANGUAGE_DETECTORS: dict[str, str] = {
    "python": "detect_python_dependencies",
    "py": "detect_python_dependencies",
    "r": "detect_r_dependencies",
    "julia": "detect_julia_dependencies",
    "jl": "detect_julia_dependencies",
}

# Suffix distinguishing one detected environment from another when a file
# needs more than one.
LANGUAGE_SUFFIXES: dict[str, str] = {
    "python": "py",
    "py": "py",
    "r": "r",
    "julia": "jl",
    "jl": "jl",
}


# What to pin a Julia environment to when Julia isn't installed to ask.
FALLBACK_JULIA_VERSION = "1.12"


def detected_julia_version() -> str:
    """Return the installed Julia's major.minor version, or a fallback."""
    import calkit.julia

    try:
        version = calkit.julia.get_version()
    except Exception:
        return FALLBACK_JULIA_VERSION
    parts = version.split(".")
    return ".".join(parts[:2]) if len(parts) >= 2 else version


def _env_base_name(markdown_path: str) -> str:
    stem = Path(markdown_path).name.removesuffix(".md").lower()
    cleaned = "".join(c if c.isalnum() else "-" for c in stem).strip("-")
    return cleaned or "markdown"


def detect_environments(
    specs: dict[str, MarkdownStageSpec],
    markdown_path: str,
    existing_env_names: list[str] | None = None,
    default_env: str | None = None,
) -> tuple[dict[str, dict], dict[str, str]]:
    """Build environments for the stages in a file that declare none.

    Stages are grouped by language and given one environment each, rather
    than one apiece: a README's examples are normally variations on the
    same setup, and a virtualenv per code block would be a lot of disk and
    lock churn for nothing.

    Returns the environments and a map of stage name -> environment name.
    """
    import calkit.environments
    from calkit import detect as _detect

    existing = list(existing_env_names or [])
    by_language: dict[str, list[MarkdownStageSpec]] = {}
    for spec in specs.values():
        if spec.attrs.get("environment") or default_env:
            continue
        if spec.language not in LANGUAGE_DETECTORS:
            continue
        by_language.setdefault(spec.language, []).append(spec)
    if not by_language:
        return {}, {}
    base = _env_base_name(markdown_path)
    envs: dict[str, dict] = {}
    assignments: dict[str, str] = {}
    for language, language_specs in sorted(by_language.items()):
        detector = getattr(_detect, LANGUAGE_DETECTORS[language])
        deps: list[str] = []
        for spec in language_specs:
            for dep in detector(code=spec.content):
                if dep not in deps:
                    deps.append(dep)
        # Suffix when this file needs more than one environment, and also
        # when it has already named one that way, so a file's environments
        # are named alike whether they were declared or detected
        suffixed = len(by_language) > 1 or any(
            n.startswith(f"{base}-") for n in existing
        )
        name = f"{base}-{LANGUAGE_SUFFIXES[language]}" if suffixed else base
        candidate = name
        n = 2
        while candidate in existing or candidate in envs:
            candidate = f"{name}-{n}"
            n += 1
        existing.append(candidate)
        kind = LANGUAGE_ENV_KINDS[language]
        env: dict[str, Any] = {
            "kind": kind,
            "path": get_env_spec_path(candidate, kind=kind),
            "_spec_content": render_env_spec(
                kind,
                "\n".join(deps),
                candidate,
                spec_path=get_env_spec_path(candidate, kind=kind),
            ),
        }
        if kind == "uv":
            # Pin the interpreter rather than letting it float above the
            # requires-python floor, so the lock means something
            env["_python"] = calkit.environments.DEFAULT_PYTHON_VERSION
        elif kind == "julia":
            # A Julia environment has no default version to fall back on,
            # so it is pinned to whatever Julia is installed here
            env["julia"] = detected_julia_version()
        envs[candidate] = env
        for spec in language_specs:
            assignments[spec.name] = candidate
    return envs, assignments


def format_attr_value(value: Any) -> str:
    """Render an attribute value the way an annotation spells it."""
    if value is True:
        return ""
    if isinstance(value, str):
        # Quote only when the value would otherwise not survive a
        # round-trip through the attribute scanner
        if value and not any(c.isspace() for c in value):
            return value
        return '"' + value.replace('"', '\\"') + '"'
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(format_attr_value(v) for v in value) + "]"
    if isinstance(value, dict):
        return (
            "{"
            + ", ".join(
                f"{k}: {format_attr_value(v)}" for k, v in value.items()
            )
            + "}"
        )
    return str(value)


def format_attrs(attrs: dict[str, Any]) -> str:
    """Render attributes back into an annotation's key=value form."""
    parts = []
    for key, value in attrs.items():
        rendered = format_attr_value(value)
        parts.append(key if rendered == "" else f"{key}={rendered}")
    return " ".join(parts)


# Languages a plain code fence can be turned into a stage automatically.
# Deliberately narrower than what Calkit can run: a README's shell blocks
# are usually instructions for the reader---install this, clone that---and
# quietly promoting them to pipeline stages would run them.
AUTO_STAGE_LANGUAGES = tuple(LANGUAGE_DETECTORS)


@dataclass
class Annotation:
    """What annotating a plain Markdown file added to it."""

    # Stage name -> language, and environment name -> the language whose
    # stages it serves
    stages: dict[str, str] = field(default_factory=dict)
    environments: dict[str, str] = field(default_factory=dict)

    def __bool__(self) -> bool:
        return bool(self.stages or self.environments)


@dataclass
class _Fence:
    """One code fence found while scanning a file to annotate it."""

    index: int
    indent: str
    fence: str
    info: str
    ending: str
    language: str | None
    install: InstallSpec | None = None
    transcript: bool = False


def _scan_fences(lines: list[str]) -> list[_Fence]:
    """Find the un-annotated code fences in a file, outermost first."""
    fences: list[_Fence] = []
    i = 0
    while i < len(lines):
        raw = lines[i].rstrip("\r\n")
        m = _FENCE_RE.match(raw)
        if m is None:
            i += 1
            continue
        fence = m.group("fence")
        info = m.group("info").strip()
        # Find this fence's closing line first, so a longer fence's nested
        # examples aren't mistaken for blocks of their own
        j = i + 1
        while j < len(lines):
            close = _FENCE_RE.match(lines[j].rstrip("\r\n"))
            if (
                close is not None
                and close.group("fence")[0] == fence[0]
                and len(close.group("fence")) >= len(fence)
                and not close.group("info").strip()
            ):
                break
            j += 1
        try:
            language, annotation = _parse_fence_info(info)
        except ValueError:
            language, annotation = None, None
        if annotation is None and language is not None:
            content = "".join(lines[i + 1 : j])
            fences.append(
                _Fence(
                    index=i,
                    indent=m.group("indent"),
                    fence=fence,
                    info=info,
                    ending=lines[i][len(raw) :],
                    language=language,
                    install=parse_install_block(content, language),
                    transcript=is_repl_transcript(content),
                )
            )
        i = j + 1
    return fences


def annotate_code_blocks(
    text: str, markdown_path: str
) -> tuple[str, Annotation]:
    """Annotate a plain file's code fences so its blocks become a pipeline.

    This is what makes ``calkit xr README.md`` work on a README nobody has
    marked up yet. Code blocks are named for their language and so join
    into one stage per language, in document order, because consecutive
    blocks in a README read as one continuing script---what block two
    imports, block one is expected to have set up.

    Blocks that install packages are read as the environment those stages
    run in, since showing the install command is how a README says what
    its code needs.

    Only info strings are touched, never prose and never code. Fences
    that already carry a Calkit annotation are left alone.
    """
    import calkit.environments

    lines = text.splitlines(keepends=True)
    fences = _scan_fences(lines)
    stage_fences = [
        f
        for f in fences
        if f.install is None
        and not f.transcript
        and f.language is not None
        and f.language.lower() in AUTO_STAGE_LANGUAGES
    ]
    install_fences = [f for f in fences if f.install is not None]
    stage_names = {
        LANGUAGE_SUFFIXES[f.language.lower()]  # type: ignore[union-attr]
        for f in stage_fences
    }
    # An environment nothing runs in is not worth building, so only the
    # installs for a language the file actually has code in are read
    env_suffixes = {
        LANGUAGE_SUFFIXES[f.install.language]  # type: ignore[union-attr]
        for f in install_fences
    } & stage_names
    base = _env_base_name(markdown_path)
    multi = len(stage_names) > 1
    env_names = {
        suffix: (f"{base}-{suffix}" if multi else base)
        for suffix in sorted(env_suffixes)
    }
    result = Annotation()
    for f in install_fences:
        install = f.install
        if install is None:
            continue
        suffix = LANGUAGE_SUFFIXES[install.language]
        if suffix not in env_names:
            continue
        name = env_names[suffix]
        annotation = f"calkit environment name={name}"
        # Pin the interpreter here rather than letting it float, so what
        # the environment resolves to doesn't depend on when it is built
        if install.kind == "julia":
            annotation += f" julia={detected_julia_version()}"
        elif install.kind in ("uv", "uv-venv") and not install.dev:
            annotation += (
                f" python={calkit.environments.DEFAULT_PYTHON_VERSION}"
            )
        _annotate_fence(lines, f, annotation)
        result.environments[name] = install.language
    for f in stage_fences:
        suffix = LANGUAGE_SUFFIXES[f.language.lower()]  # type: ignore
        annotation = f"calkit stage name={suffix}"
        env_name = env_names.get(suffix)
        if env_name is not None:
            annotation += f" environment={env_name}"
        _annotate_fence(lines, f, annotation)
        result.stages[suffix] = f.language.lower()  # type: ignore
    return "".join(lines), result


def _annotate_fence(lines: list[str], fence: _Fence, annotation: str) -> None:
    """Append an annotation to a fence's info string, in place."""
    # The original info string is kept whole rather than rebuilt from the
    # language, so any other renderer's attributes on the fence survive
    lines[fence.index] = (
        fence.indent
        + fence.fence
        + fence.info
        + " "
        + annotation
        + fence.ending
    )


def set_stage_attrs(
    text: str, stage_name: str, attrs: dict[str, Any]
) -> tuple[str, bool]:
    """Add attributes to a stage's first annotated fence in Markdown text.

    Only the info string of a block that is already annotated is touched,
    never prose and never code, so this can record what was detected
    without rewriting anything the author wrote. Attributes already set
    are left alone, since the author's word beats a detected one.

    Returns the new text and whether anything changed.
    """
    if not attrs:
        return text, False
    lines = text.splitlines(keepends=True)
    bare = [line.rstrip("\r\n") for line in lines]
    i = 0
    while i < len(lines):
        line = lines[i]
        m = _FENCE_RE.match(bare[i])
        if m is not None:
            try:
                language, annotation = _parse_fence_info(m.group("info"))
            except ValueError:
                annotation = None
            if (
                annotation is not None
                and annotation[0] == "stage"
                and str(annotation[1].get("name")) == stage_name
            ):
                new_attrs = {
                    k: v for k, v in attrs.items() if k not in annotation[1]
                }
                if not new_attrs:
                    return text, False
                ending = line[len(bare[i]) :]
                info = " ".join(
                    part
                    for part in [
                        language or "",
                        "calkit stage",
                        format_attrs(annotation[1]),
                        format_attrs(new_attrs),
                    ]
                    if part
                )
                lines[i] = m.group("indent") + m.group("fence") + info + ending
                return "".join(lines), True
            i += 1
            continue
        # A stage declared in a directive comment gets the attributes
        # written into the comment, just before it closes
        try:
            annotation, end = _read_comment_directive(bare, i)
        except ValueError:
            annotation, end = None, i + 1
        if (
            annotation is not None
            and annotation[0] == "stage"
            and str(annotation[1].get("name")) == stage_name
        ):
            new_attrs = {
                k: v for k, v in attrs.items() if k not in annotation[1]
            }
            if not new_attrs:
                return text, False
            last = end - 1
            close_at = bare[last].rfind("-->")
            before = bare[last][:close_at].rstrip()
            ending = lines[last][len(bare[last]) :]
            lines[last] = (
                " ".join(
                    p for p in [before, format_attrs(new_attrs), "-->"] if p
                )
                + ending
            )
            return "".join(lines), True
        i = max(end, i + 1)
    return text, False


def set_output_blocks(text: str, outputs: dict[str, str]) -> tuple[str, bool]:
    """Replace the bodies of ``calkit output`` blocks with what ran.

    ``outputs`` maps a stage name to its captured standard output. Only
    the body of a block already annotated as an output for that stage is
    replaced; a stage with no output block is simply not shown, and a
    block whose stage produced nothing is emptied rather than left stale.

    Returns the new text and whether anything changed.
    """
    if not outputs:
        return text, False
    lines = text.splitlines(keepends=True)
    out_lines: list[str] = []
    changed = False
    i = 0
    while i < len(lines):
        line = lines[i]
        m = _FENCE_RE.match(line.rstrip("\r\n"))
        if m is None:
            out_lines.append(line)
            i += 1
            continue
        fence = m.group("fence")
        try:
            _, annotation = _parse_fence_info(m.group("info"))
        except ValueError:
            annotation = None
        # Find this fence's closing line either way, so a block we don't
        # touch is copied through without its contents being rescanned
        j = i + 1
        while j < len(lines):
            close = _FENCE_RE.match(lines[j].rstrip("\r\n"))
            if (
                close is not None
                and close.group("fence")[0] == fence[0]
                and len(close.group("fence")) >= len(fence)
                and not close.group("info").strip()
            ):
                break
            j += 1
        stage_name = (
            str(annotation[1].get("name") or annotation[1].get("stage"))
            if annotation is not None and annotation[0] == "output"
            else None
        )
        if stage_name is None or stage_name not in outputs:
            out_lines += lines[i : j + 1]
            i = j + 1
            continue
        body = outputs[stage_name]
        new_body = [line + "\n" for line in body.splitlines()] if body else []
        # Output can itself contain a line that would close the block, so
        # the fence is lengthened past the longest such run in it; a fence
        # that is already long enough is left as it is
        longest = max(
            (
                len(fm.group("fence"))
                for fm in (_FENCE_RE.match(b.rstrip("\r\n")) for b in new_body)
                if fm is not None and fm.group("fence")[0] == fence[0]
            ),
            default=0,
        )
        open_line = line
        close_line = lines[j] if j < len(lines) else None
        if longest >= len(fence):
            new_fence = fence[0] * (longest + 1)
            open_line = (
                m.group("indent")
                + new_fence
                + m.group("info")
                + line[len(line.rstrip("\r\n")) :]
            )
            if close_line is not None:
                cm = _FENCE_RE.match(close_line.rstrip("\r\n"))
                assert cm is not None
                close_line = (
                    cm.group("indent")
                    + new_fence
                    + close_line[len(close_line.rstrip("\r\n")) :]
                )
        if lines[i + 1 : j] != new_body or open_line != line:
            changed = True
        out_lines.append(open_line)
        out_lines += new_body
        if close_line is not None:
            out_lines.append(close_line)
        i = j + 1
    return "".join(out_lines), changed


# A value marker wraps the text it keeps current, so the file reads as
# ordinary prose wherever it is rendered and the number is still there to
# be checked. Both comments sit on one line with the value between them.
_VALUE_RE = re.compile(
    r"<!--\s*calkit value\b(?P<attrs>.*?)-->"
    r"(?P<text>.*?)"
    r"<!--\s*/calkit value\s*-->"
)
_VALUES_RE = re.compile(r"<!--\s*calkit values\b(?P<attrs>.*?)-->")
_VALUES_END_RE = re.compile(r"<!--\s*/calkit values\s*-->")
# The compact form, spelled to match calkit.sty's \ckvalue[opt]{source}{key}
# so a project's LaTeX and Markdown read the same way. The source is a results
# file path or a declared result's name, given on every marker: with a short
# name this is still fewer characters than the long form needs with a
# 'calkit values' directive above it, so nothing has to be implied from
# elsewhere in the document.
_CKVALUE_RE = re.compile(
    r"<!--\s*(?P<cmd>ckvalue|ckrefval)\b(?P<args>.*?)-->"
    r"(?P<ctext>.*?)"
    r"<!--\s*/(?P=cmd)\s*-->"
)
# One argument of a compact marker: `key=value`, with the value optionally
# quoted so a format can hold spaces, or a bare positional.
_CKARG_RE = re.compile(
    r"(?P<key>[A-Za-z_][\w-]*)=(?P<val>\"[^\"]*\"|'[^']*'|\S+)"
    r"|(?P<pos>\"[^\"]*\"|'[^']*'|\S+)"
)
# Read like a Python call: source, key, format, each giveable positionally or
# by name. `name=` and `path=` fill the same slot as the first positional and
# say which kind it is, which the bare form has to infer.
_CKVALUE_PARAMS = ("source", "key", "format")
_CKVALUE_KEYWORDS = {
    "name": "source",
    "path": "source",
    "key": "key",
    "format": "format",
    "rev": "rev",
}
# Both forms in one pattern, because three functions walk the markers of a
# line and pair them positionally with what extract_values returned. Two
# patterns walked separately would pair them by form rather than by position,
# so a line mixing the two would render each value into the other's marker.
_ANY_VALUE_RE = re.compile(
    _VALUE_RE.pattern.replace("(?P<text>", "(?P<ltext>")
    + "|"
    + _CKVALUE_RE.pattern
)


# A block's start and end, and both marker forms, in document order
_VALUE_TOKEN_RE = re.compile(
    _VALUES_RE.pattern.replace("(?P<attrs>", "(?P<battrs>")
    + "|(?P<bend>"
    + _VALUES_END_RE.pattern
    + ")|"
    + _ANY_VALUE_RE.pattern
)


def _marker_text_group(m: re.Match) -> str:
    """Which group holds the shown text, for whichever form matched."""
    return "ctext" if m.group("ctext") is not None else "ltext"


@dataclass
class MarkdownValue:
    """One value a Markdown file shows from a JSON results file."""

    key: str
    path: str
    # What the file currently shows for it
    text: str
    format: str | None = None
    # 1-indexed line the marker is on
    line: int = 0
    # What a compact marker named as its source, a path or a result's name,
    # kept so an error can quote what was written rather than what it resolved
    # to. None for the long form, which names its path outright.
    source: str | None = None
    # For a value quoted from a reference with ckrefval, its citation key and
    # name, since it's read from the file of them all with the two joined
    ref: tuple[str, str] | None = None
    # The commit it's frozen at, if any, so its text is left as it is
    rev: str | None = None


_REV_RE = re.compile(r"[0-9a-f]{4,64}")


def _check_rev(rev: Any, path: str | None, line: int) -> str | None:
    """A component's ``rev``, which has to be a commit, since a ref, e.g., a
    branch or a tag, can be moved to another one.
    """
    if rev is None:
        return None
    # YAML reads some commits as numbers, e.g., 967e051
    if not isinstance(rev, str):
        raise MarkdownParseError(
            f"rev '{rev}' needs quotes around it", path=path, line=line
        )
    if not _REV_RE.fullmatch(rev):
        raise MarkdownParseError(
            f"rev '{rev}' is not a commit hash; use 'calkit freeze --ref "
            f"{rev}' to freeze at the commit it is now",
            path=path,
            line=line,
        )
    return rev


def _value_attrs(attrs_text: str, path: str | None, line: int) -> dict:
    try:
        return parse_attrs(attrs_text)
    except ValueError as e:
        raise MarkdownParseError(str(e), path=path, line=line)


def get_project_url(ck_info: dict) -> str | None:
    """The project's page on its hub, if ``calkit.yaml`` says whose it is."""
    if not (ck_info.get("owner") and ck_info.get("name")):
        return None
    hub = str(ck_info.get("hub") or "calkit.io").rstrip("/")
    if "://" not in hub:
        hub = "https://" + hub
    return f"{hub}/{ck_info['owner']}/{ck_info['name']}"


def get_question_url(
    value: MarkdownValue, ck_info: dict, project_url: str | None
) -> str | None:
    """The page of the question whose evidence cites a value, or failing
    that, the first to cite its file."""
    if project_url is None:
        return None
    first = None
    for n, q in enumerate(ck_info.get("questions") or [], start=1):
        evidence = q.get("evidence") if isinstance(q, dict) else None
        for ev in evidence or []:
            if not isinstance(ev, dict) or ev.get("path") != value.path:
                continue
            keys = [ev.get("key"), *(ev.get("values") or {}).values()]
            if value.key in keys:
                return f"{project_url}/questions/{n}"
            first = first or n
    return f"{project_url}/questions/{first}" if first else None


# What each Markdown file shows, by its path, with its size and time and
# the results it was read against, so compiling the pipeline, which happens
# on every 'calkit status', doesn't read a file that hasn't changed
SHOWN_VALUES_FPATH = os.path.join(".calkit", "local", "markdown-values.json")


def get_shown_values(
    fpath: str,
    markdown_path: str,
    ck_info: dict,
    project_dir: str | None = None,
) -> list[tuple[str, str | None]]:
    """Return each value the Markdown file at *fpath* shows, as the file
    it's from and, for one quoted from a reference, its citation key.
    Frozen ones are left out, since they don't follow their files.

    Read again only when the file's size or time changes, or the results
    its compact markers name do.
    """
    import json

    from calkit.core import ensure_local_dir

    cache_fpath = os.path.join(project_dir or ".", SHOWN_VALUES_FPATH)
    results = results_by_name(ck_info)
    try:
        stat = os.stat(fpath)
        # The number is raised when what's found in the same file changes
        signature = [2, stat.st_size, stat.st_mtime_ns, results]
    except OSError:
        return []
    try:
        with open(cache_fpath, encoding="utf-8") as f:
            cache = json.load(f)
    except (OSError, ValueError):
        cache = {}
    entry = cache.get(markdown_path) if isinstance(cache, dict) else None
    if isinstance(entry, dict) and entry.get("signature") == signature:
        return [(v[0], v[1]) for v in entry.get("values") or []]
    try:
        with open(fpath, encoding="utf-8") as f:
            text = f.read()
        text, _ = heal_markers(text)
        found = extract_values(text, markdown_path, results=results)
    except Exception:
        # The build says what's wrong
        found = []
    values = [
        (v.path, v.ref[0] if v.ref is not None else None)
        for v in found
        if v.rev is None
    ]
    if not isinstance(cache, dict):
        cache = {}
    cache[markdown_path] = {"signature": signature, "values": values}
    try:
        ensure_local_dir(project_dir)
        with open(cache_fpath, "w", encoding="utf-8") as f:
            json.dump(cache, f, sort_keys=True)
    except OSError:
        pass
    return values


def get_pdf_file_parts(
    fpath: str,
    markdown_path: str,
    ck_info: dict,
    project_dir: str | None = None,
    uses_template: bool = False,
) -> list[str]:
    """The parts of ``calkit.yaml`` building the Markdown file at *fpath*
    into a PDF reads: the questions citing the files its values show, which
    they link to, the values it quotes from references, and whose project it
    is, for its URL, when a value links to a question or a template, which
    gets the URL, is used."""
    import calkit.file_parts as file_parts
    from calkit.references.values import get_values_by_key, get_values_path

    values = get_shown_values(fpath, markdown_path, ck_info, project_dir)
    source = file_parts.CALKIT_YAML
    parts: list[str] = []
    links_to_questions = False
    shown = {path for path, _ in values}
    for n, q in enumerate(ck_info.get("questions") or [], start=1):
        evidence = q.get("evidence") if isinstance(q, dict) else None
        if any(
            isinstance(ev, dict) and ev.get("path") in shown
            for ev in evidence or []
        ):
            item = file_parts.get_question_item(n, q)
            parts.append(file_parts.get_path(source, "questions", item))
            links_to_questions = True
    # Only references with values have a part, and adding one adds it here
    quoted = get_values_by_key(ck_info)
    for _, key in values:
        if key is not None and key in quoted:
            path = get_values_path(key)
            if path not in parts:
                parts.append(path)
    # Pandoc's own template doesn't use the URL, so without a link to a
    # question it's in the PDF only through a template
    if links_to_questions or uses_template:
        parts = [
            file_parts.get_path(source, key)
            for key in ("owner", "name", "hub")
        ] + parts
    return parts


def results_by_name(ck_info: dict) -> dict[str, str]:
    """A project's declared results keyed by name, for the compact markers
    that refer to one.

    Results without a name are skipped, since a compact marker can still
    name their path. A name used twice is an error rather than a silent
    choice between them: which file a document quotes would then depend on
    the order entries happen to sit in.
    """
    out: dict[str, str] = {}
    entries = ck_info.get("results")
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        path = entry.get("path")
        if not name or not isinstance(name, str) or not path:
            continue
        if name in out and out[name] != path:
            raise ValueError(
                f"Two results are named '{name}' ('{out[name]}' and "
                f"'{path}'); names must be unique to refer to one"
            )
        out[name] = Path(str(path)).as_posix()
    return out


def _unquote(text: str) -> str:
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1]
    return text


def _ckvalue_args(
    args_text: str, path: str, line: int, block_source: str | None = None
) -> dict:
    """A compact marker's arguments, by the rules a Python call follows.

    Positional arguments fill source, key and format in that order, and may
    be given by name instead; a positional after a keyword, a slot filled
    twice, or a name that is not a parameter is an error rather than a
    silently dropped argument.
    """
    if args_text.startswith("["):
        option = args_text[1:].split("]", 1)[0]
        raise MarkdownParseError(
            "'ckvalue' takes its format after the key rather than in "
            f"brackets as LaTeX's \\ckvalue does, e.g., 'ckvalue "
            f"results.json rms {option or '.2f'}'",
            path=path,
            line=line,
        )
    got: dict[str, str] = {}
    kind: str | None = None
    seen_keyword = False
    n_positional = 0
    for m in _CKARG_RE.finditer(args_text):
        if m.group("key") is not None:
            seen_keyword = True
            name = m.group("key")
            slot = _CKVALUE_KEYWORDS.get(name)
            if slot is None:
                raise MarkdownParseError(
                    f"'ckvalue' got an unexpected argument '{name}'; it "
                    "takes name or path, key, format, and rev",
                    path=path,
                    line=line,
                )
            if slot in got:
                raise MarkdownParseError(
                    f"'ckvalue' got multiple values for {slot}",
                    path=path,
                    line=line,
                )
            got[slot] = _unquote(m.group("val"))
            if name in ("name", "path"):
                kind = name
        else:
            if seen_keyword:
                raise MarkdownParseError(
                    "'ckvalue' got a positional argument after a keyword "
                    "one; positional arguments come first",
                    path=path,
                    line=line,
                )
            if n_positional >= len(_CKVALUE_PARAMS):
                raise MarkdownParseError(
                    "'ckvalue' takes at most 3 arguments (a results file or "
                    "result name, a key, and a format)",
                    path=path,
                    line=line,
                )
            got[_CKVALUE_PARAMS[n_positional]] = _unquote(m.group("pos"))
            n_positional += 1
    # In a 'calkit values' block, a marker naming no source takes the
    # block's, and a lone positional argument is then its key
    if block_source is not None and "key" not in got and n_positional == 1:
        if kind is None:
            got["key"] = got.pop("source")
    if "source" not in got:
        if block_source is not None:
            got["source"] = block_source
            kind = "path"
        else:
            raise MarkdownParseError(
                "'ckvalue' names no results file; give one positionally or "
                "as 'path=results.json' or 'name=metrics', or put it in a "
                "'calkit values path=...' block",
                path=path,
                line=line,
            )
    if "key" not in got:
        raise MarkdownParseError(
            f"'ckvalue {got['source']}' names no key; give one positionally "
            "or as 'key=rms'",
            path=path,
            line=line,
        )
    got["kind"] = kind or ""
    return got


def _resolve_source(
    source: str,
    results: dict[str, str] | None,
    path: str,
    line: int,
    kind: str = "",
) -> str:
    """The results file a compact marker's source names.

    A declared result's name wins over a path that happens to look like it,
    since a name is the thing a project controls; anything else is taken as
    a path. A bare word that is neither is the likely typo, so it is named
    as one rather than reported as a missing file later. A notebook stands
    for the values the pipeline saves from its cells.
    """
    from calkit.notebooks import get_notebook_values_path

    def get_results_path(source_path: str) -> str:
        source_path = Path(source_path).as_posix()
        if source_path.lower().endswith(".ipynb"):
            return get_notebook_values_path(source_path)
        return source_path

    if kind == "path":
        return get_results_path(source)
    if kind == "name":
        if not (results and source in results):
            known = ", ".join(sorted(results)) if results else "none declared"
            raise MarkdownParseError(
                f"no result is named '{source}' (declared names: {known})",
                path=path,
                line=line,
            )
        return get_results_path(results[source])
    if results and source in results:
        return get_results_path(results[source])
    looks_like_path = "/" in source or "." in Path(source).name
    if not looks_like_path:
        known = ", ".join(sorted(results)) if results else "none declared"
        raise MarkdownParseError(
            f"'{source}' is not a declared result name and does not look "
            f"like a path to a results file (declared names: {known})",
            path=path,
            line=line,
        )
    return get_results_path(source)


def _ck_format(option: str | None) -> str | None:
    """A compact marker's format, written as a bare Python format spec, e.g.
    ``.2f``, the way ``calkit.sty`` writes it. The long form writes a whole
    replacement field, so both are accepted and a bare spec is wrapped into
    one."""
    if option is None:
        return None
    option = option.strip()
    if not option:
        return None
    return option if "{" in option else "{:" + option + "}"


def extract_values(
    text: str,
    markdown_path: str,
    results: dict[str, str] | None = None,
) -> list[MarkdownValue]:
    """Find the value markers in Markdown text, in document order.

    Two forms are accepted. The compact ``ckvalue`` marker names its
    source on the marker itself, as a results file path or as the name of
    a result the project declares, mirroring how ``\\ckvalue`` reads in
    LaTeX. The longer ``calkit value`` marker takes ``key=`` and
    ``path=``.

    A ``calkit values path=...`` block, ended by ``/calkit values``, sets
    the file for the markers inside it that name none: a long marker
    without ``path=``, or a compact one giving only its key, by name or as
    its one positional argument. A block that isn't ended is an error, since
    where it stops would otherwise have to be guessed.

    Markers inside fenced code are examples, not values, and are left
    alone.
    """
    path = Path(markdown_path).as_posix()
    values: list[MarkdownValue] = []
    # Each open block's file, and the line it starts on
    blocks: list[tuple[str, int]] = []
    fence: str | None = None
    for i, line in enumerate(text.splitlines()):
        fm = _FENCE_RE.match(line)
        if fence is not None:
            if (
                fm is not None
                and fm.group("fence")[0] == fence[0]
                and len(fm.group("fence")) >= len(fence)
                and not fm.group("info").strip()
            ):
                fence = None
            continue
        if fm is not None:
            fence = fm.group("fence")
            continue
        for m in _VALUE_TOKEN_RE.finditer(line):
            block_path = blocks[-1][0] if blocks else None
            if m.group("battrs") is not None:
                attrs = _value_attrs(m.group("battrs"), path, i + 1)
                if set(attrs) != {"path"}:
                    raise MarkdownParseError(
                        "'calkit values' takes only a 'path', e.g. "
                        "'calkit values path=results.json'",
                        path=path,
                        line=i + 1,
                    )
                blocks.append((Path(str(attrs["path"])).as_posix(), i + 1))
                continue
            if m.group("bend") is not None:
                if not blocks:
                    raise MarkdownParseError(
                        "'/calkit values' ends no 'calkit values' block",
                        path=path,
                        line=i + 1,
                    )
                blocks.pop()
                continue
            if m.group("ctext") is not None and m.group("cmd") == "ckrefval":
                # A citation key, a name, and a format, read the same way
                from calkit.references.values import get_values_path

                got = _ckvalue_args(m.group("args"), path, i + 1)
                if got["kind"]:
                    raise MarkdownParseError(
                        "'ckrefval' takes a citation key and a name, not "
                        f"{got['kind']}=",
                        path=path,
                        line=i + 1,
                    )
                values.append(
                    MarkdownValue(
                        key=got["key"],
                        path=get_values_path(got["source"]),
                        text=m.group("ctext"),
                        format=_ck_format(got.get("format")),
                        line=i + 1,
                        source=got["source"],
                        ref=(got["source"], got["key"]),
                        rev=_check_rev(got.get("rev"), path, i + 1),
                    )
                )
                continue
            if m.group("ctext") is not None:
                got = _ckvalue_args(
                    m.group("args"), path, i + 1, block_source=block_path
                )
                values.append(
                    MarkdownValue(
                        key=got["key"],
                        path=_resolve_source(
                            got["source"],
                            results,
                            path,
                            i + 1,
                            kind=got["kind"],
                        ),
                        text=m.group("ctext"),
                        format=_ck_format(got.get("format")),
                        line=i + 1,
                        source=got["source"],
                        rev=_check_rev(got.get("rev"), path, i + 1),
                    )
                )
                continue
            attrs = _value_attrs(m.group("attrs"), path, i + 1)
            key = attrs.pop("key", None)
            if key is None:
                raise MarkdownParseError(
                    "A value marker must name a key, e.g. "
                    "'calkit value key=rms'",
                    path=path,
                    line=i + 1,
                )
            results_path = attrs.pop("path", block_path)
            if results_path is None:
                raise MarkdownParseError(
                    f"Value '{key}' names no results file; set 'path=' on "
                    "the marker or put it in a 'calkit values path=...' "
                    "block",
                    path=path,
                    line=i + 1,
                )
            fmt = attrs.pop("format", None)
            rev = attrs.pop("rev", None)
            if attrs:
                raise MarkdownParseError(
                    f"Value '{key}' has unrecognized attribute(s): "
                    f"{', '.join(sorted(attrs))}",
                    path=path,
                    line=i + 1,
                )
            values.append(
                MarkdownValue(
                    key=str(key),
                    path=Path(str(results_path)).as_posix(),
                    text=m.group("ltext"),
                    format=None if fmt is None else str(fmt),
                    line=i + 1,
                    rev=_check_rev(rev, path, i + 1),
                )
            )
    if blocks:
        raise MarkdownParseError(
            "'calkit values' is not ended; add '<!-- /calkit values -->' "
            "after the last value it's for",
            path=path,
            line=blocks[-1][1],
        )
    return values


def format_value(
    value: Any,
    fmt: str | None = None,
    math_style: Literal["markdown", "unicode", "marked"] = "markdown",
) -> str:
    """Render a value the way it should read in prose.

    ``fmt`` is a Python format string applied to the value, e.g.
    ``{:.3f}`` or ``{value:,}``, whose specs can also take ``r`` for
    significant figures without exponents, e.g., ``{:.2r}``, or ``m`` for
    scientific notation as inline math, e.g., ``$1.23 \\times 10^{4}$``
    with ``{:.2m}``, or as ``math_style`` says, as for
    ``calkit.results.format_with_spec``. Without one, a number is written
    as JSON would write it, so the file shows exactly what the results
    file holds.
    """
    import json

    from calkit.results import SpecFormatter

    if fmt is not None:
        return SpecFormatter(math_style).format(fmt, value, value=value)
    if isinstance(value, str):
        return value
    return json.dumps(value)


# A compact marker with calkit.sty's bracketed option, e.g.,
# ``ckvalue[.4f] metrics rms``, which reads naturally coming from LaTeX
_BRACKET_CKVALUE_RE = re.compile(
    r"<!--(?P<lead>\s*)(?P<bcmd>ckvalue|ckrefval)\[(?P<bformat>[^\]]*)\]"
    r"(?P<bargs>.*?)-->"
)


def heal_markers(text: str) -> tuple[str, int]:
    """Give compact markers written with a bracketed format, as LaTeX's
    ``\\ckvalue`` takes one, the format as an argument instead.

    ``ckvalue[.4f] metrics rms`` becomes ``ckvalue metrics rms .4f``, or
    ``format=.4f`` after named arguments. Markers in code are examples and
    are left alone. Returns the new text and how many were rewritten.
    """

    def format_arg(fmt: str, args: str) -> str | None:
        fmt = fmt.strip()
        if not fmt or re.search(r"[\s=\"']", fmt):
            for quote in "\"'":
                if quote not in fmt:
                    fmt = quote + fmt + quote
                    break
            else:
                return None
        # After a named argument, a positional one would be an error
        if any(a.group("key") for a in _CKARG_RE.finditer(args)):
            fmt = "format=" + fmt
        return fmt

    out = []
    n = 0
    fence: str | None = None
    for line in text.splitlines(keepends=True):
        bare = line.rstrip("\r\n")
        fm = _FENCE_RE.match(bare)
        if fence is not None:
            if (
                fm is not None
                and fm.group("fence")[0] == fence[0]
                and len(fm.group("fence")) >= len(fence)
                and not fm.group("info").strip()
            ):
                fence = None
            out.append(line)
            continue
        if fm is not None:
            fence = fm.group("fence")
            out.append(line)
            continue
        brackets = list(_BRACKET_CKVALUE_RE.finditer(bare))
        if not brackets:
            out.append(line)
            continue
        # Code spans are found with markers masked, so backticks inside
        # one, e.g., in its format, don't count
        masked = bare
        for m in list(_ANY_VALUE_RE.finditer(bare)) + brackets:
            masked = (
                masked[: m.start()]
                + "x" * (m.end() - m.start())
                + masked[m.end() :]
            )
        spans = [cm.span() for cm in _CODE_SPAN_RE.finditer(masked)]
        for m in reversed(brackets):
            if any(start <= m.start() < end for start, end in spans):
                continue
            args = m.group("bargs").strip()
            fmt = format_arg(m.group("bformat"), args)
            if fmt is None:
                continue
            new = f"<!--{m.group('lead')}{m.group('bcmd')} {args} {fmt} -->"
            bare = bare[: m.start()] + new + bare[m.end() :]
            n += 1
        out.append(bare + line[len(line.rstrip("\r\n")) :])
    return "".join(out), n


def set_values(
    text: str,
    markdown_path: str,
    wdir: str | None = None,
    results: dict[str, str] | None = None,
    data: dict[str, Any] | None = None,
) -> tuple[str, bool]:
    """Rewrite each value marker's text from its results file.

    The results files are outputs of stages, so they are the truth about
    what was computed; the prose is brought into line with them rather
    than the other way round. Results files are read as YAML or TOML by
    extension, and as JSON otherwise. A bracketed format is moved first;
    see ``heal_markers``. Returns the new text and whether anything
    changed. A frozen value, i.e., one with a ``rev``, is left as it is. A
    missing file or key raises ``MarkdownParseError`` naming the line.
    """
    import json

    from calkit.questions import read_evidence_file, resolve_key

    original = text
    text, _ = heal_markers(text)
    values = extract_values(text, markdown_path, results=results)
    if not values:
        return text, text != original
    path = Path(markdown_path).as_posix()
    # What's given, e.g., the values quoted from references, read from
    # calkit.yaml rather than the file Calkit writes them to
    data_by_path: dict[str, Any] = dict(data or {})
    for value in values:
        if value.rev is not None or value.path in data_by_path:
            continue
        fpath = os.path.join(wdir, value.path) if wdir else value.path
        if not os.path.isfile(fpath):
            raise MarkdownParseError(
                f"calkit.yaml records no value '{value.ref[1]}' quoted from "
                f"'{value.ref[0]}'"
                if value.ref is not None
                else f"Results file '{value.path}' for value '{value.key}' "
                "does not exist; is it an output of a stage that has run?",
                path=path,
                line=value.line,
            )
        # Read the way calkit.sty's values are, with anything else as JSON
        ext = os.path.splitext(fpath)[1].lower()
        try:
            if ext in (".yaml", ".yml", ".toml"):
                data_by_path[value.path] = read_evidence_file(fpath)
            else:
                with open(fpath, encoding="utf-8") as f:
                    data_by_path[value.path] = json.load(f)
        except Exception as e:
            kind = {".yaml": "YAML", ".yml": "YAML", ".toml": "TOML"}
            raise MarkdownParseError(
                f"Results file '{value.path}' is not valid "
                f"{kind.get(ext, 'JSON')}: {e}",
                path=path,
                line=value.line,
            )
    rendered = []
    for value in values:
        if value.rev is not None:
            rendered.append(value.text)
            continue
        try:
            raw = resolve_key(data_by_path[value.path], value.key)
        except KeyError:
            raise MarkdownParseError(
                f"calkit.yaml records no value '{value.ref[1]}' quoted from "
                f"'{value.ref[0]}'"
                if value.ref is not None
                else f"Results file '{value.path}' has no key '{value.key}'",
                path=path,
                line=value.line,
            )
        try:
            rendered.append(format_value(raw, value.format))
        except Exception as e:
            raise MarkdownParseError(
                f"Could not format value '{value.key}' with "
                f"'{value.format}': {e}",
                path=path,
                line=value.line,
            )
    # Markers were found outside fences in document order, so walking the
    # lines again the same way pairs each match with its rendering
    lines = text.splitlines(keepends=True)
    changed = False
    n = 0
    fence: str | None = None
    for i, line in enumerate(lines):
        bare = line.rstrip("\r\n")
        fm = _FENCE_RE.match(bare)
        if fence is not None:
            if (
                fm is not None
                and fm.group("fence")[0] == fence[0]
                and len(fm.group("fence")) >= len(fence)
                and not fm.group("info").strip()
            ):
                fence = None
            continue
        if fm is not None:
            fence = fm.group("fence")
            continue
        matches = list(_ANY_VALUE_RE.finditer(bare))
        if not matches:
            continue
        # Replace from the right so earlier offsets stay valid
        for m in reversed(matches):
            new = rendered[n + matches.index(m)]
            group = _marker_text_group(m)
            if new != m.group(group):
                bare = bare[: m.start(group)] + new + bare[m.end(group) :]
                changed = True
        n += len(matches)
        lines[i] = bare + line[len(line.rstrip("\r\n")) :]
    return "".join(lines), changed or text != original


# Images in Markdown: inline, by reference, e.g., ``![plot][p]`` or
# ``![p]``, and the definitions references point at
_IMAGE_RE = re.compile(r"!\[[^\]]*\]\((?P<path>[^)\s]+)")
_IMAGE_REF_RE = re.compile(
    r"!\[(?P<alt>[^\]]*)\](?:\[(?P<ref>[^\]]*)\]|(?![(\[]))"
)
_LINK_DEF_RE = re.compile(
    r"^ {0,3}\[(?P<ref>[^\]]+)\]:\s*<?(?P<path>[^\s>]+)>?", re.M
)
_CODE_SPAN_RE = re.compile(r"(`+).+?\1")


def _is_local_path(path: str) -> bool:
    return not (
        "://" in path
        or path.startswith(("/", "#", "data:", "mailto:"))
        or os.path.isabs(path)
    )


def get_image_paths(
    text: str, markdown_path: str, rooted: bool = False
) -> list[str]:
    """The local images Markdown text shows, as paths from the project root.

    Only what renders counts, not code, whether fenced or inline. With
    ``rooted``, a path starting with ``/`` is from the project root, as a
    website built from the project serves it, rather than not local.
    """
    md_dir = os.path.dirname(markdown_path)
    prose = []
    fence: str | None = None
    for line in text.splitlines():
        fm = _FENCE_RE.match(line)
        if fence is not None:
            if (
                fm is not None
                and fm.group("fence")[0] == fence[0]
                and len(fm.group("fence")) >= len(fence)
                and not fm.group("info").strip()
            ):
                fence = None
            continue
        if fm is not None:
            fence = fm.group("fence")
            continue
        prose.append(_CODE_SPAN_RE.sub("", line))
    body = "\n".join(prose)
    defs = {
        m.group("ref").lower(): m.group("path")
        for m in _LINK_DEF_RE.finditer(body)
    }
    images = [m.group("path") for m in _IMAGE_RE.finditer(body)]
    for m in _IMAGE_REF_RE.finditer(body):
        ref = (m.group("ref") or m.group("alt")).lower()
        if ref in defs:
            images.append(defs[ref])
    paths = []
    for image in images:
        if rooted and image.startswith("/") and not image.startswith("//"):
            paths.append(Path(os.path.normpath(image.lstrip("/"))).as_posix())
        elif _is_local_path(image):
            joined = os.path.normpath(os.path.join(md_dir, image))
            paths.append(Path(joined).as_posix())
    return list(dict.fromkeys(paths))


def pdf_inputs(
    text: str,
    markdown_path: str,
    results: dict[str, str] | None = None,
    wdir: str | None = None,
) -> list[str]:
    """What building a Markdown file into a PDF reads besides the file:
    the results files its values come from, the images it shows, and the
    files it includes text from, as paths from the project root.

    A file it includes from that doesn't exist yet, e.g., one a stage
    writes, is still an input, and what it would include is left as it is.
    """
    # As the build will read it
    markdown_path = Path(markdown_path).as_posix()
    included: list[str] = []
    text = _resolve_includes(
        text,
        markdown_path,
        wdir=wdir,
        stack=[(markdown_path, None)],
        read_paths=included,
        missing_ok=True,
    )
    text, _ = heal_markers(text)
    paths = [
        v.path
        for v in extract_values(text, markdown_path, results=results)
        if v.rev is None
    ]
    paths += get_image_paths(text, markdown_path)
    paths += included
    return list(dict.fromkeys(paths))


def image_prefix_filter(prefix: str) -> str:
    """A pandoc Lua filter pointing relative image paths at where they are
    from ``prefix``, e.g., from where the LaTeX is built."""
    quoted = prefix.replace("\\", "\\\\").replace('"', '\\"')
    return (
        f'local prefix = "{quoted}"\n'
        "function Image(el)\n"
        '  if not el.src:match("^%a[%w+.-]*:") and not el.src:match("^[/#]")'
        " then\n"
        '    el.src = prefix .. "/" .. el.src\n'
        "  end\n"
        "  return el\n"
        "end\n"
    )


# What pdfLaTeX has no definition for, as what draws it in math mode
_LATEX_MATH = dict(
    pair.split(" ")
    for pair in (
        r"Γ \Gamma|Δ \Delta|Θ \Theta|Λ \Lambda|Ξ \Xi|Π \Pi|Σ \Sigma"
        r"|Υ \Upsilon|Φ \Phi|Ψ \Psi|Ω \Omega|α \alpha|β \beta|γ \gamma"
        r"|δ \delta|ε \varepsilon|ζ \zeta|η \eta|θ \theta|ι \iota"
        r"|κ \kappa|λ \lambda|μ \mu|ν \nu|ξ \xi|π \pi|ρ \rho"
        r"|ς \varsigma|σ \sigma|τ \tau|υ \upsilon|φ \varphi|χ \chi"
        r"|ψ \psi|ω \omega|ϑ \vartheta|ϕ \phi|ϵ \epsilon"
        r"|⁰ ^0|⁴ ^4|⁵ ^5|⁶ ^6|⁷ ^7|⁸ ^8|⁹ ^9|⁺ ^+|⁻ ^-|ⁿ ^n"
        r"|₀ _0|₁ _1|₂ _2|₃ _3|₄ _4|₅ _5|₆ _6|₇ _7|₈ _8|₉ _9|₊ _+|₋ _-"
        r"|′ ^\prime|″ ^{\prime\prime}|ℓ \ell|ℝ \mathbb{R}|ℏ \hbar"
        r"|↔ \leftrightarrow|↦ \mapsto|⇌ \rightleftharpoons"
        r"|⇐ \Leftarrow|⇒ \Rightarrow|⇔ \Leftrightarrow|⟶ \longrightarrow"
        r"|∀ \forall|∂ \partial|∃ \exists|∅ \emptyset|∇ \nabla|∈ \in"
        r"|∉ \notin|∏ \prod|∑ \sum|− -|∓ \mp|∘ \circ|∙ \bullet"
        r"|√ \surd|∝ \propto|∞ \infty|∠ \angle|∥ \parallel|∧ \wedge"
        r"|∨ \vee|∩ \cap|∪ \cup|∫ \int|∴ \therefore|∼ \sim|≃ \simeq"
        r"|≅ \cong|≈ \approx|≠ \neq|≡ \equiv|≤ \leq|≥ \geq|≪ \ll|≫ \gg"
        r"|≲ \lesssim|≳ \gtrsim|⊂ \subset|⊆ \subseteq|⊕ \oplus"
        r"|⊗ \otimes|⊥ \perp|⋅ \cdot|⋯ \cdots|□ \square|■ \blacksquare"
        r"|▲ \blacktriangle|△ \triangle|◆ \blacklozenge|◇ \lozenge"
        r"|○ \bigcirc|● \bullet|★ \bigstar|☆ \star|☐ \square"
        r"|☒ \boxtimes|✓ \checkmark|✔ \checkmark"
        r"|✗ \times|✘ \times|⟨ \langle|⟩ \rangle"
    ).split("|")
)
# Zero-width spaces and what joins or changes the emoji beside it, e.g., a
# skin tone, which are left out
_LATEX_INVISIBLE = {
    *"\u200b\u200d\u2060\ufe0e\ufe0f\ufeff",
    *map(chr, range(0x1F3FB, 0x1F400)),
}


def declare_unicode(tex: str) -> str:
    """Define the characters some LaTeX uses that pdfLaTeX would stop at,
    e.g., math symbols and emoji, unless something else in it does.

    Ones there's nothing to draw with, e.g., Chinese, are left for LaTeX to
    report rather than taken out. Other engines take any character, so for
    them this does nothing.
    """
    head, begin, body = tex.partition("\n\\begin{document}")
    if not begin:
        return tex
    packages: set[str] = set()
    lines: list[str] = []
    for c in sorted(set(tex)):
        n = ord(c)
        code = f"{n:04X}"
        condition = ""
        if c in _LATEX_MATH:
            packages.add("amssymb")
            math = _LATEX_MATH[c]
            # On nothing, so there can be several in a row
            math = "{}" + math if math[0] in "^_" else math
            drawn = rf"\ensuremath{{{math}}}"
        elif c in _LATEX_INVISIBLE:
            drawn = ""
        elif 0x2500 <= n < 0x25A0:
            # Which defines them itself
            packages.add("pmboxdraw")
            continue
        elif (0x2300 <= n < 0x2C00 or n >= 0x1F000) and (
            unicodedata.category(c) == "So"
        ):
            packages.add("twemojis")
            drawn = rf"\texttwemoji{{{n:x}}}"
            condition = rf"\ifcsname twemoji {n:x}\endcsname"
        else:
            continue
        # In a PDF's bookmarks, it's only text
        if drawn:
            drawn = rf'\texorpdfstring{{{drawn}}}{{\unichar{{"{code}}}}}'
        end = r"\fi" if condition else ""
        lines.append(
            rf"\ifcsname u8:\detokenize{{{c}}}\endcsname\else{condition}"
            rf"\DeclareUnicodeCharacter{{{code}}}{{{drawn}}}{end}\fi"
        )
    if not lines and not packages:
        return tex
    return "\n".join(
        [
            head,
            "% Characters pdfLaTeX doesn't have",
            r"\ifdefined\DeclareUnicodeCharacter",
            *(rf"\usepackage{{{p}}}" for p in sorted(packages)),
            r"\providecommand{\texorpdfstring}[2]{#1}",
            *lines,
            r"\fi" + begin + body,
        ]
    )


def prepare_for_pdf(
    text: str,
    markdown_path: str,
    link: Any = None,
    results: dict[str, str] | None = None,
) -> str:
    """Markdown as pandoc should see it: each value marker becomes the value
    it shows, which ``set_values`` will have brought up to date, as a link
    where ``link`` gives a URL for it."""
    values = extract_values(text, markdown_path, results=results)
    lines = text.splitlines(keepends=True)
    n = 0
    fence: str | None = None
    for i, line in enumerate(lines):
        bare = line.rstrip("\r\n")
        fm = _FENCE_RE.match(bare)
        if fence is not None:
            if (
                fm is not None
                and fm.group("fence")[0] == fence[0]
                and len(fm.group("fence")) >= len(fence)
                and not fm.group("info").strip()
            ):
                fence = None
            continue
        if fm is not None:
            fence = fm.group("fence")
            continue
        matches = list(_ANY_VALUE_RE.finditer(bare))
        for m in reversed(matches):
            value = values[n + matches.index(m)]
            url = link(value) if link is not None else None
            shown = f"[{value.text}]({url})" if url else value.text
            bare = bare[: m.start()] + shown + bare[m.end() :]
        n += len(matches)
        lines[i] = bare + line[len(line.rstrip("\r\n")) :]
    return "".join(lines)


# Freezing keeps what a document shows as it was at one commit, with each
# component still saying where it's from. A value's marker gets a ``rev``, the
# commit rather than a ref that can move. A figure goes between ``ckfigure``
# comments naming its file and ``rev``, and is shown from a copy, whose path
# follows from those two, so that's up to Calkit like the text of a value is.
# They aren't ``calkit`` directives, which a version of Calkit that didn't
# know them would refuse.
# Where the copies are, by commit, from the project root
FROZEN_DIR = ".calkit/frozen"
_CKFIGURE_TOKEN_RE = re.compile(
    r"<!--\s*(?:(?P<end>/\s*ckfigure)|ckfigure\b(?P<args>.*?))\s*-->", re.S
)
# What can come before a line's text, e.g., in a list or a quote
_LINE_PREFIX_RE = re.compile(r"(?:[ \t>]|[-*+][ \t]|\d+[.)][ \t])*")
# Up to where an image's path is, inline or as HTML, and the path
_IMAGE_SRC_RE = re.compile(
    r"(?P<lead>!\[(?:\\.|[^\]\\])*\]\(|<img\b[^>]*?\bsrc\s*=\s*)"
    r"(?:<(?P<angled>[^>\n]+)>|\"(?P<double>[^\"]+)\"|'(?P<single>[^']+)'"
    r"|(?P<bare>[^()\s\"'<>]+))",
    re.I,
)
# The rest of an image after its path, with any title and attributes
_IMAGE_END_RE = re.compile(
    r"\s*(?:\"[^\"]*\"|'[^']*'|\([^()]*\))?\s*\)(?:\{[^}\n]*\})?"
)


@dataclass(frozen=True)
class FrozenFigure:
    """A figure a document shows as it was at one commit."""

    # From the project root
    path: str
    rev: str


@dataclass
class Frozen:
    """A document with what it shows frozen."""

    text: str
    n_values: int = 0
    # Those whose text wasn't what they were at that commit
    n_changed_values: int = 0
    n_figures: int = 0


@dataclass
class _CkFigure:
    """A figure between ``ckfigure`` comments, and where it is in the text."""

    figure: FrozenFigure
    image: re.Match
    # Of the comment before it, the image, and the comment after it
    opened: tuple[int, int]
    shown: tuple[int, int]
    closed: tuple[int, int]


def _get_src_group(m: re.Match) -> str:
    groups = ("angled", "double", "single", "bare")
    return next(g for g in groups if m[g] is not None)


def _get_image_src(m: re.Match) -> str:
    return str(m[_get_src_group(m)])


def _get_shown_path(src: str, markdown_path: str) -> str:
    """The file an image's path in Markdown is of, from the project root."""
    folder = os.path.dirname(markdown_path)
    path = os.path.normpath(os.path.join(folder, urllib.parse.unquote(src)))
    return Path(path).as_posix()


def _get_code_spans(text: str) -> list[tuple[int, int]]:
    """Where code is in Markdown text, both fenced and inline."""
    spans = []
    start = 0
    lines = text.splitlines(keepends=True)
    for line, is_fenced in zip(lines, _get_fenced(lines)):
        if is_fenced:
            spans.append((start, start + len(line)))
        else:
            # With markers masked, so backticks in one don't count
            masked = _ANY_VALUE_RE.sub(lambda m: "x" * len(m[0]), line)
            spans += [
                (start + m.start(), start + m.end())
                for m in _CODE_SPAN_RE.finditer(masked)
            ]
        start += len(line)
    return spans


def _find_images(text: str) -> list[tuple[re.Match, int]]:
    """The images in Markdown text, other than in code, up to where the path
    of each ends, and where the whole of each does.
    """
    code = _get_code_spans(text)
    out = []
    for m in _IMAGE_SRC_RE.finditer(text):
        if any(a <= m.start() < b for a, b in code):
            continue
        if m["lead"].startswith("!"):
            end = _IMAGE_END_RE.match(text, m.end())
            at = end.end() if end is not None else 0
        else:
            at = text.find(">", m.end()) + 1
        if at:
            out.append((m, at))
    return out


def _find_ckfigure_tokens(text: str) -> list[re.Match]:
    code = _get_code_spans(text)
    return [
        m
        for m in _CKFIGURE_TOKEN_RE.finditer(text)
        if not any(a <= m.start() < b for a, b in code)
    ]


def _read_ckfigure(args_text: str, path: str, line: int) -> FrozenFigure:
    """Read what a ``ckfigure`` comment says, which is where Calkit writes a
    file, so it has to be in the project.
    """
    args: dict[str, str] = {}
    for a in _CKARG_RE.finditer(args_text):
        args[a["key"] or "path"] = _unquote(a["val"] or a["pos"])
    if set(args) != {"path", "rev"}:
        raise MarkdownParseError(
            "'ckfigure' takes a figure's path and the rev it's frozen at, "
            "e.g., 'ckfigure figures/plot.png rev=1a2b3c4'; to have it follow "
            "the project instead, use 'calkit unfreeze'",
            path=path,
            line=line,
        )
    figure_path = posixpath.normpath(args["path"])
    if not _is_local_path(figure_path) or figure_path.startswith(".."):
        raise MarkdownParseError(
            f"'{args['path']}' is not a path from the project root",
            path=path,
            line=line,
        )
    rev = _check_rev(args["rev"], path, line)
    assert rev is not None
    return FrozenFigure(figure_path, rev)


def _find_ckfigures(text: str, markdown_path: str) -> list[_CkFigure]:
    """The figures between ``ckfigure`` comments in Markdown text."""
    tokens = _find_ckfigure_tokens(text)
    images = _find_images(text) if tokens else []
    out = []
    opened: re.Match | None = None
    for m in tokens:
        line = text.count("\n", 0, (opened or m).start()) + 1
        if (opened is None) == (m["end"] is not None):
            raise MarkdownParseError(
                "'/ckfigure' has no 'ckfigure' before it"
                if opened is None
                else "'ckfigure' is not ended; add '<!-- /ckfigure -->' after "
                "its image",
                path=markdown_path,
                line=line,
            )
        if opened is None:
            opened = m
            continue
        figure = _read_ckfigure(opened["args"], markdown_path, line)
        inside = [i for i in images if opened.end() <= i[0].start() < m.end()]
        if len(inside) != 1:
            raise MarkdownParseError(
                "'ckfigure' needs one image between it and '/ckfigure', not "
                f"{len(inside)}",
                path=markdown_path,
                line=line,
            )
        image, end = inside[0]
        out.append(
            _CkFigure(
                figure, image, opened.span(), (image.start(), end), m.span()
            )
        )
        opened = None
    if opened is not None:
        raise MarkdownParseError(
            "'ckfigure' is not ended; add '<!-- /ckfigure -->' after its "
            "image",
            path=markdown_path,
            line=text.count("\n", 0, opened.start()) + 1,
        )
    return out


def _replace_srcs(text: str, srcs: list[tuple[re.Match, str]]) -> str:
    """Give images other paths, relative to the file they're in."""
    for m, src in reversed(srcs):
        group = _get_src_group(m)
        if group == "bare":
            src = urllib.parse.quote(src)
        text = text[: m.start(group)] + src + text[m.end(group) :]
    return text


def _get_frozen_path(figure: FrozenFigure) -> str:
    """Where the copy of a frozen figure is, from the project root.

    It's under its commit, as it is in the project then, so there's only one
    figure it can be of, and documents that show the same one share it.
    """
    return f"{FROZEN_DIR}/{figure.rev}/{figure.path}"


def get_frozen_figures(
    text: str, markdown_path: str
) -> dict[str, FrozenFigure]:
    """The figures Markdown text shows from frozen copies, by the path of
    the copy from the project root.
    """
    return {
        _get_frozen_path(f.figure): f.figure
        for f in _find_ckfigures(text, markdown_path)
    }


def set_figures(text: str, markdown_path: str) -> tuple[str, bool]:
    """Point each frozen figure Markdown text shows at its copy.

    Returns the new text and whether anything changed. The copies themselves
    are written by ``write_frozen_figures``.
    """
    srcs = []
    folder = os.path.dirname(markdown_path) or "."
    for f in _find_ckfigures(text, markdown_path):
        path = _get_frozen_path(f.figure)
        src = Path(os.path.relpath(path, folder)).as_posix()
        if urllib.parse.unquote(_get_image_src(f.image)) != src:
            srcs.append((f.image, src))
    return _replace_srcs(text, srcs), bool(srcs)


def write_frozen_figures(text: str, markdown_path: str) -> list[str]:
    """Write the copies of the frozen figures Markdown text shows that aren't
    there, each from its commit, and return their paths.
    """
    from calkit.pipeline import read_artifact_at_ref

    written = []
    for path, figure in get_frozen_figures(text, markdown_path).items():
        # One that's only in DVC has yet to be pulled
        if os.path.isfile(path) or os.path.isfile(path + ".dvc"):
            continue
        try:
            content = read_artifact_at_ref(figure.path, figure.rev)
        except Exception as e:
            raise MarkdownParseError(
                f"Can't read '{figure.path}' at {figure.rev}: {e}",
                path=markdown_path,
                line=1,
            )
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(content)
        written.append(path)
    return written


def remove_unused_figures() -> list[str]:
    """Remove the copies of frozen figures nothing in the project shows, and
    return their paths.

    Only ones that are still what they were at their commit, so any can be
    written again.
    """
    from calkit.dvc import run_dvc_command
    from calkit.git import get_git
    from calkit.pipeline import read_artifact_at_ref

    if not os.path.isdir(FROZEN_DIR):
        return []
    # In any file but Calkit's own and the pipeline's, including new ones
    status, found, _ = get_git().execute(
        ["git", "grep", "--untracked", "-hIF", "-e", f"{FROZEN_DIR}/", "--"]
        + [".", ":!.calkit", ":!dvc.yaml", ":!dvc.lock"],
        with_extended_output=True,
        with_exceptions=False,
    )
    # 1 is that there's nothing
    if status not in (0, 1):
        return []
    shown = urllib.parse.unquote(str(found))
    removed = []
    for parent, _, names in os.walk(FROZEN_DIR, topdown=False):
        for name in names:
            path = Path(parent, name).as_posix()
            if path in shown or path.endswith((".dvc", ".gitignore")):
                continue
            rev, _, source = path.removeprefix(f"{FROZEN_DIR}/").partition("/")
            try:
                with open(path, "rb") as f:
                    if f.read() != read_artifact_at_ref(source, rev):
                        continue
            except Exception:
                continue
            if os.path.isfile(path + ".dvc"):
                if run_dvc_command(["remove", "-q", path + ".dvc"]) != 0:
                    continue
            os.remove(path)
            removed.append(path)
        if not os.listdir(parent):
            os.rmdir(parent)
    return removed


def _get_continued_lines(text: str) -> set[int]:
    """The lines, from 0, that continue the paragraph the one above is in."""
    from markdown_it import MarkdownIt

    return {
        n
        for t in MarkdownIt("commonmark").enable("table").parse(text)
        if t.type == "inline" and t.map
        for n in range(t.map[0] + 1, t.map[1])
    }


def _wrap_images(text: str, markers: list[tuple[re.Match, int, str]]) -> str:
    """Put ``ckfigure`` comments around images, each given with where it ends
    and the comment that goes before it.

    Text that starts with a comment isn't read as Markdown, so one before an
    image that starts a line goes above it, or at the end of the line above
    if they're in one paragraph.
    """
    if not markers:
        return text
    continued = _get_continued_lines(text)
    pieces = []
    done = 0
    for m, end, marker in markers:
        line_start = text.rfind("\n", 0, m.start()) + 1
        prefix = text[line_start : m.start()]
        is_first = _LINE_PREFIX_RE.fullmatch(prefix) is not None
        at = m.start()
        gap = ""
        if is_first and text.count("\n", 0, at) in continued:
            above = re.search(r"\\?[ \t]*\r?\n[ \t>]*$", text[:at])
            assert above is not None
            at = above.start()
            is_first = False
        elif is_first:
            gap = "\n" + re.sub(r"[^\s>]", " ", prefix)
            # As formatters write it, other than in a list, where a blank
            # line would space it out
            if not prefix.strip():
                gap = "\n" + gap
        pieces += [text[done:at], marker, gap, text[at:end]]
        line_end = text.find("\n", end)
        rest = text[end : line_end if line_end >= 0 else len(text)]
        is_alone = (
            is_first
            and not rest.strip()
            and text.count("\n", 0, end) + 1 not in continued
        )
        pieces += [gap if is_alone else "", "<!-- /ckfigure -->"]
        done = end
    return "".join(pieces) + text[done:]


def _unwrap_images(text: str) -> str:
    """Remove ``ckfigure`` comments, with the lines they were on."""
    gap_after = re.compile(r"(?:[ \t>]*\r?\n)*[ \t>]*")
    pieces = []
    done = 0
    for m in _find_ckfigure_tokens(text):
        start, end = m.span()
        line_start = text.rfind("\n", 0, start) + 1
        is_first = _LINE_PREFIX_RE.fullmatch(text[line_start:start])
        if m["end"] is not None and is_first:
            above = re.search(r"(?:\r?\n[ \t>]*)*$", text[:start])
            assert above is not None
            start = above.start()
        # After one with nothing left above it, there's nothing to keep apart
        if is_first and (m["end"] is None or 0 < start <= done):
            gap = gap_after.match(text, end)
            assert gap is not None
            end = gap.end()
        pieces.append(text[done : max(start, done)])
        done = max(end, done)
    return "".join(pieces) + text[done:]


def keep_ckfigures(text: str, before: str) -> str:
    """Put the ``ckfigure`` comments of an edited document, e.g., one whose
    figures were moved or deleted in Google Docs, back around their images,
    given its text ``before`` that.
    """
    try:
        markers = {
            _get_image_src(f.image): before[slice(*f.opened)]
            for f in _find_ckfigures(before, "")
        }
    except MarkdownParseError:
        return text
    if not markers:
        return text
    try:
        found = _find_ckfigures(text, "")
        is_kept = all(
            text[slice(*f.opened)] == markers.get(_get_image_src(f.image))
            and not text[f.opened[1] : f.shown[0]].strip(" \t\r\n>")
            and not text[f.shown[1] : f.closed[0]].strip(" \t\r\n>")
            for f in found
        ) and len(found) == sum(
            _get_image_src(m) in markers for m, _ in _find_images(text)
        )
    except MarkdownParseError:
        is_kept = False
    if is_kept:
        return text
    text = _unwrap_images(text)
    return _wrap_images(
        text,
        [
            (m, end, markers[_get_image_src(m)])
            for m, end in _find_images(text)
            if _get_image_src(m) in markers
        ],
    )


def freeze(
    text: str,
    markdown_path: str,
    rev: str,
    read: Callable[[str], bytes],
    is_made: Callable[[str], bool],
    results: dict[str, str] | None = None,
    ck_info: dict | None = None,
) -> Frozen:
    """Freeze the values and figures Markdown text shows that aren't
    already, as they were at a commit, ``rev``.

    ``read`` reads a project file at that commit, ``is_made`` says whether
    an image is made by the project, rather than edited in it, and
    ``ck_info`` is ``calkit.yaml`` as it was then, which values quoted from
    references come from. The figures' copies are written by
    ``write_frozen_figures``.
    """
    from calkit.questions import parse_evidence_text
    from calkit.references.values import get_values_data

    def quote(arg: str) -> str:
        if not re.search(r"[\s\"'=]", arg):
            return arg
        return f"'{arg}'" if '"' in arg else f'"{arg}"'

    text, _ = heal_markers(text)
    before = extract_values(text, markdown_path, results=results)
    data: dict[str, Any] = dict(get_values_data(ck_info or {}))
    for value in before:
        if value.rev is not None or value.ref or value.path in data:
            continue
        try:
            data[value.path] = parse_evidence_text(
                read(value.path).decode("utf-8"), value.path
            )
        except Exception as e:
            raise MarkdownParseError(
                f"Can't read '{value.path}' at {rev}: {e}",
                path=markdown_path,
                line=value.line,
            )
    text, _ = set_values(text, markdown_path, results=results, data=data)
    after = extract_values(text, markdown_path, results=results)
    out = Frozen(text)
    out.n_values = sum(v.rev is None for v in before)
    out.n_changed_values = sum(a.text != b.text for a, b in zip(before, after))
    # The same markers, in the same order
    left = iter(after)
    lines = text.splitlines(keepends=True)
    for i, is_fenced in enumerate(_get_fenced(lines)):
        if is_fenced:
            continue

        def add_rev(m: re.Match) -> str:
            if next(left).rev is not None:
                return str(m[0])
            group = "args" if m["ctext"] is not None else "attrs"
            end = m.end(group) - m.start()
            # Always quoted in the longer form, whose arguments are YAML
            shown = rev if group == "args" else f'"{rev}"'
            whole = str(m[0])
            return f"{whole[:end].rstrip()} rev={shown} {whole[end:]}"

        lines[i] = _ANY_VALUE_RE.sub(add_rev, lines[i])
    text = "".join(lines)
    # Figures are shown from copies, so the document is right wherever it's
    # read, and stays so once the pipeline makes them again
    text, _ = set_figures(text, markdown_path)
    frozen = _find_ckfigures(text, markdown_path)
    markers = []
    for m, end in _find_images(text):
        src = _get_image_src(m)
        if not _is_local_path(src) or any(
            f.opened[0] <= m.start() < f.closed[1] for f in frozen
        ):
            continue
        path = _get_shown_path(src, markdown_path)
        if path.startswith("../") or not is_made(path):
            continue
        try:
            read(path)
        except Exception as e:
            raise MarkdownParseError(
                f"Can't read '{path}' at {rev}: {e}",
                path=markdown_path,
                line=text.count("\n", 0, m.start()) + 1,
            )
        markers.append((m, end, f"<!-- ckfigure {quote(path)} rev={rev} -->"))
    out.n_figures = len(markers)
    text = _wrap_images(text, markers)
    out.text, _ = set_figures(text, markdown_path)
    return out


def unfreeze(text: str, markdown_path: str) -> tuple[str, int, int]:
    """Undo ``freeze``, so values and figures follow the project again.

    Returns the new text, and how many of each there were. The values still
    say what they did until they're next updated.
    """
    n_values = 0
    lines = text.splitlines(keepends=True)
    for i, is_fenced in enumerate(_get_fenced(lines)):
        if is_fenced:
            continue

        def remove_rev(m: re.Match) -> str:
            nonlocal n_values
            group = "args" if m["ctext"] is not None else "attrs"
            args = list(_CKARG_RE.finditer(m[group]))
            if not any(a["key"] == "rev" for a in args):
                return str(m[0])
            n_values += 1
            kept = " ".join(a[0] for a in args if a["key"] != "rev")
            start, end = (at - m.start() for at in m.span(group))
            return f"{m[0][:start]} {kept} {m[0][end:]}"

        lines[i] = _ANY_VALUE_RE.sub(remove_rev, lines[i])
    text = "".join(lines)
    folder = os.path.dirname(markdown_path) or "."
    figures = _find_ckfigures(text, markdown_path)
    srcs = [
        (f.image, Path(os.path.relpath(f.figure.path, folder)).as_posix())
        for f in figures
    ]
    text = _unwrap_images(_replace_srcs(text, srcs))
    return text, n_values, len(figures)


# A fragment marks text another file can include, and an include holds a
# copy of it, kept current the way a value marker's text is. Each comment
# is on a line of its own, so what's between them is ordinary Markdown.
_FRAGMENT_RE = re.compile(
    r"^[ ]{0,3}<!--\s*calkit fragment\b(?P<attrs>.*?)-->\s*$"
)
_FRAGMENT_END_RE = re.compile(r"^[ ]{0,3}<!--\s*/calkit fragment\s*-->\s*$")
_INCLUDE_RE = re.compile(
    r"^[ ]{0,3}<!--\s*calkit include\b(?P<attrs>.*?)-->\s*$"
)
_INCLUDE_END_RE = re.compile(r"^[ ]{0,3}<!--\s*/calkit include\s*-->\s*$")
_INCLUDE_MARKER_RE = re.compile(r"<!--\s*/?calkit (?:fragment|include)\b")
_INCLUDE_ATTRS = (
    "path",
    "fragment",
    "section",
    "heading",
    "with-heading",
    "shift-headings",
    "site-url",
    "site-dir",
)
_VALUES_BLOCK_TOKEN_RE = re.compile(
    _VALUES_RE.pattern.replace("(?P<attrs>", "(?P<battrs>")
    + "|(?P<bend>"
    + _VALUES_END_RE.pattern
    + ")"
)
# Where a link or image points: inline, by a reference's definition, and in
# HTML
_LINK_DEST_RE = re.compile(r"\]\(\s*(?P<dest><[^>\n]*>|[^)\s]+)")
_LINK_DEF_DEST_RE = re.compile(
    r"^[ ]{0,3}\[(?!\^)[^\]]+\]:[ \t]*(?P<dest><[^>\n]*>|\S+)"
)
_HTML_DEST_RE = re.compile(
    r"\b(?:src|href)\s*=\s*(?P<q>[\"'])(?P<dest>[^\"'\n]*)(?P=q)",
    re.IGNORECASE,
)
_URL_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_ATX_HEADING_RE = re.compile(
    r"^(?P<indent>[ ]{0,3})(?P<hashes>#{1,6})(?=\s|$)"
)


def _get_fenced(lines: list[str]) -> list[bool]:
    """Whether each line is fenced code, its fences included."""
    fenced = []
    fence: str | None = None
    for line in lines:
        fm = _FENCE_RE.match(line.rstrip("\r\n"))
        if fence is not None:
            fenced.append(True)
            if (
                fm is not None
                and fm.group("fence")[0] == fence[0]
                and len(fm.group("fence")) >= len(fence)
                and not fm.group("info").strip()
            ):
                fence = None
            continue
        if fm is not None:
            fence = fm.group("fence")
        fenced.append(fm is not None)
    return fenced


@dataclass
class _Include:
    """An include in a Markdown file, by the lines its markers are on."""

    path: str
    # What part of the file it includes, at most one of these
    fragment: str | None
    section: str | None
    heading: str | None
    with_heading: bool
    shift_headings: int
    # Where the site the file is a page of is published, and the folder it's
    # built from
    site_url: str | None
    site_dir: str
    # Its opening marker
    marker: str
    # 0-indexed lines of its opening and closing markers
    start: int
    end: int

    @property
    def part(self) -> str | None:
        """What part of its file it includes, as written in an error."""
        if self.fragment is not None:
            return self.fragment
        if self.section is not None:
            return f"section={self.section}"
        if self.heading is not None:
            return f"heading={format_attr_value(self.heading)}"
        return None


@dataclass
class _Fragment:
    """A fragment in a Markdown file, by the lines its markers are on."""

    name: str
    start: int
    end: int


@dataclass
class _Heading:
    """An ATX heading in a Markdown file, which a section starts at."""

    level: int
    # 0-indexed
    line: int
    # Its text, without markup, and the ids a link to it can use: the
    # anchor GitHub gives it and any pandoc gives it with '{#id}'
    text: str
    ids: list[str]


@dataclass
class _IncludeScan:
    """What's in a Markdown file that includes, or can be included."""

    includes: list[_Include]
    fragments: dict[str, _Fragment]
    # Headings outside what's included from other files
    headings: list[_Heading]
    # The results files of the 'calkit values' blocks open before each
    # line, and after the last
    values_paths: list[tuple[str | None, ...]]


def _read_include_marker(
    line: str, path: str, line_number: int
) -> tuple[str | None, dict[str, Any]]:
    """Which fragment or include marker a line is, if any, and its
    attributes, e.g., ``("include", {"path": "README.md"})`` or
    ``("/fragment", {})``."""
    bare = line.rstrip("\r\n")
    for kind, regex in (
        ("include", _INCLUDE_RE),
        ("/include", _INCLUDE_END_RE),
        ("fragment", _FRAGMENT_RE),
        ("/fragment", _FRAGMENT_END_RE),
    ):
        m = regex.match(bare)
        if m is None:
            continue
        attrs_text = m.groupdict().get("attrs")
        if attrs_text is None:
            return kind, {}
        return kind, _value_attrs(attrs_text, path, line_number)
    if _INCLUDE_MARKER_RE.search(_CODE_SPAN_RE.sub("", bare)):
        raise MarkdownParseError(
            "'calkit fragment' and 'calkit include' markers must each be a "
            "comment on a line of its own",
            path=path,
            line=line_number,
        )
    return None, {}


def _get_include_source_path(raw: Any, path: str, line_number: int) -> str:
    """The project path an include names, which must be in the project."""
    if raw is None or isinstance(raw, bool):
        raise MarkdownParseError(
            "'calkit include' names no file; give its path from the project "
            "root, e.g., 'calkit include path=README.md'",
            path=path,
            line=line_number,
        )
    raw = str(raw)
    norm = os.path.normpath(raw)
    if (
        raw.startswith(("/", "\\"))
        or os.path.isabs(raw)
        or norm == ".."
        or norm.startswith(".." + os.sep)
    ):
        raise MarkdownParseError(
            f"Included file '{raw}' is not in the project; give its path "
            "from the project root",
            path=path,
            line=line_number,
        )
    return Path(norm).as_posix()


def get_heading_slug(text: str) -> str:
    """The anchor GitHub gives a heading, before a suffix for one used
    before, e.g., ``how-it-works`` for ``How *it* works?``."""
    import unicodedata

    # What renders, without markup or HTML, e.g., value markers
    text = re.sub(r"<!--.*?-->|<[^>]+>", "", text)
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"[*`~]|(?<!\w)_+|_+(?!\w)", "", text)
    return "".join(
        c
        for c in text.strip().lower()
        if c.isalnum() or c in " -_" or unicodedata.category(c).startswith("M")
    ).replace(" ", "-")


def _scan_includes(text: str, path: str, line_offset: int = 0) -> _IncludeScan:
    """Find the includes, fragments, and headings in Markdown text, outside
    code.

    What an include holds is skipped, apart from the includes nested in it
    being counted to find its end, since it's a copy that's rewritten;
    its headings only count toward the suffixes GitHub gives anchors used
    before. A fragment must hold whole ``calkit values`` blocks, if any, so
    what it holds reads the same wherever it's included.
    """
    lines = text.splitlines(keepends=True)
    fenced = _get_fenced(lines)
    includes: list[_Include] = []
    fragments: dict[str, _Fragment] = {}
    headings: list[_Heading] = []
    slug_counts: dict[str, int] = {}
    # Each open fragment, and how many values blocks were open at its start
    open_fragments: list[tuple[_Fragment, int]] = []
    values_paths: list[str | None] = []
    values_paths_by_line: list[tuple[str | None, ...]] = []
    include: _Include | None = None
    depth = 0
    for i, line in enumerate(lines):
        values_paths_by_line.append(tuple(values_paths))
        if fenced[i]:
            continue
        line_number = i + 1 + line_offset
        kind, attrs = _read_include_marker(line, path, line_number)
        hm = _ATX_HEADING_RE.match(line)
        if hm is not None:
            heading_text = line[hm.end() :].strip()
            heading_text = re.sub(r"(?:^|\s+)#+\s*$", "", heading_text)
            ids = []
            am = re.search(r"\s*\{(?P<attrs>[^}]*)\}\s*$", heading_text)
            if am is not None:
                ids += [
                    a[1:] for a in am.group("attrs").split() if a[:1] == "#"
                ]
            slug = get_heading_slug(heading_text)
            n = slug_counts.get(slug, 0)
            slug_counts[slug] = n + 1
            if not depth:
                if am is not None:
                    heading_text = heading_text[: am.start()]
                headings.append(
                    _Heading(
                        level=len(hm.group("hashes")),
                        line=i,
                        text=heading_text,
                        ids=[slug if not n else f"{slug}-{n}", *ids],
                    )
                )
        if depth:
            if kind == "include":
                depth += 1
            elif kind == "/include":
                depth -= 1
                if not depth and include is not None:
                    include.end = i
                    includes.append(include)
            continue
        if kind == "include":
            unknown = set(attrs) - set(_INCLUDE_ATTRS)
            if unknown:
                raise MarkdownParseError(
                    "'calkit include' has unrecognized attribute(s): "
                    f"{', '.join(sorted(unknown))}; it takes "
                    f"{', '.join(_INCLUDE_ATTRS[:-1])}, and "
                    f"{_INCLUDE_ATTRS[-1]}",
                    path=path,
                    line=line_number,
                )
            source = _get_include_source_path(
                attrs.get("path"), path, line_number
            )
            parts = {}
            for key in ("fragment", "section", "heading"):
                value = attrs.get(key)
                if value is None:
                    continue
                if isinstance(value, bool):
                    raise MarkdownParseError(
                        f"'{key}' needs a value, e.g., '{key}=results'",
                        path=path,
                        line=line_number,
                    )
                parts[key] = str(value)
            if len(parts) > 1:
                raise MarkdownParseError(
                    "'calkit include' can include a fragment, a section, "
                    f"or a heading's section, not more than one; got "
                    f"{' and '.join(parts)}",
                    path=path,
                    line=line_number,
                )
            with_heading = attrs.get("with-heading", False)
            if not isinstance(with_heading, bool):
                raise MarkdownParseError(
                    "'with-heading' must be true or false, got: "
                    f"{with_heading}",
                    path=path,
                    line=line_number,
                )
            if with_heading and not ({"section", "heading"} & set(parts)):
                raise MarkdownParseError(
                    "'with-heading' is for including a section, with "
                    "'section=' or 'heading='",
                    path=path,
                    line=line_number,
                )
            shift = attrs.get("shift-headings", 0)
            if isinstance(shift, bool) or not isinstance(shift, int):
                raise MarkdownParseError(
                    "'shift-headings' must be a whole number, e.g., "
                    f"'shift-headings=1', got: {shift}",
                    path=path,
                    line=line_number,
                )
            site = {}
            for key in ("site-url", "site-dir"):
                value = attrs.get(key)
                if value is not None and not isinstance(value, str):
                    raise MarkdownParseError(
                        f"'{key}' needs a value, e.g., "
                        "'site-url=https://docs.example.org site-dir=docs'",
                        path=path,
                        line=line_number,
                    )
                site[key] = value
            site_url = site["site-url"]
            if site_url is not None and not re.match(r"https?://", site_url):
                raise MarkdownParseError(
                    "'site-url' must start with 'https://' or 'http://', "
                    f"got: {site_url}",
                    path=path,
                    line=line_number,
                )
            if site["site-dir"] is not None and site_url is None:
                raise MarkdownParseError(
                    "'site-dir' is for linking to a site, with 'site-url='",
                    path=path,
                    line=line_number,
                )
            site_dir = Path(
                os.path.normpath(
                    site["site-dir"] or os.path.dirname(source) or "."
                )
            ).as_posix()
            if site_dir != "." and not source.startswith(site_dir + "/"):
                raise MarkdownParseError(
                    f"Included file '{source}' is not in 'site-dir' "
                    f"'{site_dir}'",
                    path=path,
                    line=line_number,
                )
            include = _Include(
                path=source,
                fragment=parts.get("fragment"),
                section=parts.get("section"),
                heading=parts.get("heading"),
                with_heading=with_heading,
                shift_headings=shift,
                site_url=site_url,
                site_dir=site_dir,
                marker=" ".join(line.split()),
                start=i,
                end=i,
            )
            depth = 1
            continue
        if kind == "/include":
            raise MarkdownParseError(
                "'/calkit include' ends no 'calkit include'",
                path=path,
                line=line_number,
            )
        if kind == "fragment":
            unknown = set(attrs) - {"name"}
            if unknown:
                raise MarkdownParseError(
                    "'calkit fragment' has unrecognized attribute(s): "
                    f"{', '.join(sorted(unknown))}; it takes only a name",
                    path=path,
                    line=line_number,
                )
            name = attrs.get("name")
            if name is None or isinstance(name, bool):
                raise MarkdownParseError(
                    "'calkit fragment' must be named, e.g., "
                    "'calkit fragment name=results'",
                    path=path,
                    line=line_number,
                )
            name = str(name)
            check_name(name, "Fragment", path, line_number)
            earlier = fragments.get(name) or next(
                (f for f, _ in open_fragments if f.name == name), None
            )
            if earlier is not None:
                raise MarkdownParseError(
                    f"Fragment '{name}' is already marked on line "
                    f"{earlier.start + 1 + line_offset}; names must be "
                    "unique in a file",
                    path=path,
                    line=line_number,
                )
            open_fragments.append(
                (_Fragment(name=name, start=i, end=i), len(values_paths))
            )
            continue
        if kind == "/fragment":
            if not open_fragments:
                raise MarkdownParseError(
                    "'/calkit fragment' ends no 'calkit fragment'",
                    path=path,
                    line=line_number,
                )
            fragment, n_values = open_fragments.pop()
            if len(values_paths) != n_values:
                raise MarkdownParseError(
                    f"A 'calkit values' block starts in fragment "
                    f"'{fragment.name}' and ends after it; put the whole "
                    "block in the fragment, or the fragment in the block",
                    path=path,
                    line=line_number,
                )
            fragment.end = i
            fragments[fragment.name] = fragment
            continue
        for m in _VALUES_BLOCK_TOKEN_RE.finditer(line):
            if m.group("battrs") is not None:
                try:
                    block_path = parse_attrs(m.group("battrs")).get("path")
                except ValueError:
                    # 'set_values' says what's wrong with it
                    block_path = None
                values_paths.append(
                    None if block_path is None else str(block_path)
                )
                continue
            if open_fragments and len(values_paths) <= open_fragments[-1][1]:
                raise MarkdownParseError(
                    "A 'calkit values' block starts before fragment "
                    f"'{open_fragments[-1][0].name}' and ends in it; put "
                    "the whole block in the fragment, or the fragment in "
                    "the block",
                    path=path,
                    line=line_number,
                )
            if values_paths:
                values_paths.pop()
    values_paths_by_line.append(tuple(values_paths))
    if depth and include is not None:
        raise MarkdownParseError(
            "'calkit include' is not ended; add '<!-- /calkit include -->' "
            "after what it includes",
            path=path,
            line=include.start + 1 + line_offset,
        )
    if open_fragments:
        raise MarkdownParseError(
            f"Fragment '{open_fragments[-1][0].name}' is not ended; add "
            "'<!-- /calkit fragment -->' after the last line it's for",
            path=path,
            line=open_fragments[-1][0].start + 1 + line_offset,
        )
    return _IncludeScan(
        includes=includes,
        fragments=fragments,
        headings=headings,
        values_paths=values_paths_by_line,
    )


def _strip_include_markers(text: str) -> str:
    """Text without its fragment and include markers, outside code, so a
    copy of it marks nothing of its own."""
    lines = text.splitlines(keepends=True)
    fenced = _get_fenced(lines)
    markers = (_FRAGMENT_RE, _FRAGMENT_END_RE, _INCLUDE_RE, _INCLUDE_END_RE)
    return "".join(
        line
        for line, in_code in zip(lines, fenced)
        if in_code or not any(r.match(line.rstrip("\r\n")) for r in markers)
    )


def _map_links(text: str, get_dest: Callable[[str], str]) -> str:
    """Replace where each link and image in Markdown text points, inline, in
    reference definitions, and in HTML, outside code."""

    def map_in(line: str, regex: re.Pattern) -> str:
        spans = [m.span() for m in _CODE_SPAN_RE.finditer(line)]
        out = []
        last = 0
        for m in regex.finditer(line):
            if any(start <= m.start() < end for start, end in spans):
                continue
            start, end = m.span("dest")
            dest = m.group("dest")
            if dest.startswith("<") and dest.endswith(">"):
                dest = f"<{get_dest(dest[1:-1])}>"
            else:
                dest = get_dest(dest)
            out.append(line[last:start] + dest)
            last = end
        return "".join(out) + line[last:]

    lines = text.splitlines(keepends=True)
    fenced = _get_fenced(lines)
    for i, line in enumerate(lines):
        if fenced[i]:
            continue
        for regex in (_LINK_DEST_RE, _LINK_DEF_DEST_RE, _HTML_DEST_RE):
            line = map_in(line, regex)
        lines[i] = line
    return "".join(lines)


def rewrite_links(text: str, from_dir: str, to_dir: str) -> str:
    """Point the relative links and images in Markdown text, written from
    ``from_dir``, at the same files from ``to_dir``, both from the project
    root.

    Inline links and images, reference definitions, and HTML ``src`` and
    ``href`` are rewritten; URLs, anchors, and absolute paths are left
    alone, as is anything in code.
    """

    def get_relative_path(path: str, start: str) -> str:
        # Not os.path.relpath, which resolves from the current directory
        parts = [p for p in path.split("/") if p not in ("", ".")]
        start_parts = [p for p in start.split("/") if p not in ("", ".")]
        n = 0
        while (
            n < min(len(parts), len(start_parts))
            and parts[n] == start_parts[n]
        ):
            n += 1
        return "/".join([".."] * (len(start_parts) - n) + parts[n:]) or "."

    def rebase(url: str) -> str:
        if (
            not url
            or url.startswith(("/", "#", "\\"))
            or _URL_SCHEME_RE.match(url)
            or os.path.isabs(url)
        ):
            return url
        split = re.search(r"[?#]", url)
        local = url[: split.start()] if split else url
        rest = url[split.start() :] if split else ""
        if not local:
            return url
        joined = os.path.normpath(os.path.join(from_dir, local))
        new = get_relative_path(Path(joined).as_posix(), to_dir)
        if local.endswith("/") and not new.endswith("/"):
            new += "/"
        return new + rest

    from_dir = Path(os.path.normpath(from_dir or ".")).as_posix()
    to_dir = Path(os.path.normpath(to_dir or ".")).as_posix()
    if from_dir == to_dir:
        return text
    return _map_links(text, rebase)


def link_to_site(text: str, from_dir: str, site_dir: str, url: str) -> str:
    """Point the links and images in a site's Markdown page, in
    ``from_dir``, at the site published at ``url`` from the files in
    ``site_dir``, e.g., ``compute.md#gpus`` at ``<url>/compute#gpus``.

    A path starting with ``/`` is from the site's root. Links to files that
    aren't part of the site are left alone.
    """

    def get_site_url(dest: str) -> str:
        if (
            not dest
            or dest.startswith(("#", "?", "\\", "//"))
            or _URL_SCHEME_RE.match(dest)
        ):
            return dest
        split = re.search(r"[?#]", dest)
        local = dest[: split.start()] if split else dest
        rest = dest[split.start() :] if split else ""
        path = (
            os.path.join(site_dir, local.lstrip("/"))
            if local.startswith("/")
            else os.path.join(from_dir, local)
        )
        path = Path(os.path.normpath(path)).as_posix()
        if site_dir != ".":
            if path != site_dir and not path.startswith(site_dir + "/"):
                return dest
            path = path[len(site_dir) + 1 :]
        elif path == ".." or path.startswith("../"):
            return dest
        # A page is published without its extension, and an index as its
        # folder
        if path.endswith(".md"):
            path = path.removesuffix(".md")
            if path == "index" or path.endswith("/index"):
                path = path.removesuffix("index").rstrip("/")
        elif path == ".":
            path = ""
        return url.rstrip("/") + ("/" + path if path else "") + rest

    return _map_links(text, get_site_url)


# What each MkDocs admonition is as a GitHub alert
_ALERTS = {
    "note": "NOTE",
    "info": "NOTE",
    "tip": "TIP",
    "important": "IMPORTANT",
    "warning": "WARNING",
    "danger": "CAUTION",
    "caution": "CAUTION",
}
_ADMONITION_RE = re.compile(
    r"^!!!\s+(?P<kind>\w+)[ \t]*(?:\"(?P<title>[^\"]*)\")?\s*$"
)
_PRETTIER_IGNORE = "<!-- prettier-ignore -->"


def convert_admonitions(text: str) -> str:
    """Convert MkDocs admonitions, e.g., ``!!! note``, which GitHub shows as
    they're written, into GitHub alerts, e.g., ``> [!NOTE]``.

    A kind GitHub has no alert for is left alone. Each alert has a comment
    before it to keep Prettier from joining its first two lines.
    """
    lines = text.splitlines()
    fenced = _get_fenced(lines)
    out: list[str] = []
    i = 0
    while i < len(lines):
        m = None if fenced[i] else _ADMONITION_RE.match(lines[i])
        kind = None if m is None else _ALERTS.get(m.group("kind").lower())
        if m is None or kind is None:
            out.append(lines[i])
            i += 1
            continue
        i += 1
        body = []
        while i < len(lines) and (
            not lines[i].strip() or lines[i].startswith((" ", "\t"))
        ):
            body.append(lines[i])
            i += 1
        while body and not body[-1].strip():
            body.pop()
            i -= 1
        while out and not out[-1].strip():
            out.pop()
        if not out or out[-1].strip() != _PRETTIER_IGNORE:
            out += ["", _PRETTIER_IGNORE] if out else [_PRETTIER_IGNORE]
        out.append(f"> [!{kind}]")
        if m.group("title"):
            out += [f"> **{m.group('title')}**", ">"]
        body = textwrap.dedent("\n".join(body)).split("\n")
        out += [f"> {line}".rstrip() for line in body]
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


def shift_headings(text: str, n: int) -> str:
    """Shift the levels of Markdown text's ATX headings, e.g., ``##``, by
    ``n``, keeping each from 1 to 6, outside code."""
    if not n:
        return text
    lines = text.splitlines(keepends=True)
    fenced = _get_fenced(lines)
    for i, line in enumerate(lines):
        m = None if fenced[i] else _ATX_HEADING_RE.match(line)
        if m is None:
            continue
        level = min(6, max(1, len(m.group("hashes")) + n))
        lines[i] = m.group("indent") + "#" * level + line[m.end() :]
    return "".join(lines)


def _resolve_includes(
    text: str,
    markdown_path: str,
    wdir: str | None,
    stack: list[tuple[str, str | None]],
    read_paths: list[str],
    missing_ok: bool = False,
    line_offset: int = 0,
) -> str:
    """Text with each include holding what it names, as now in its file.

    ``stack`` is what's being included, as each file and the part of it,
    or ``None`` for a whole file, to find a cycle. Each file read is added
    to ``read_paths``. With ``missing_ok``, an include of a file that
    doesn't exist is left as it is rather than an error.
    """

    def get_section_lines(
        include: _Include, scan: _IncludeScan, n_lines: int, line_number: int
    ) -> tuple[int, int]:
        # The lines from a section's heading, or after it, to the next
        # heading at its level or above
        if include.section is not None:
            matches = [h for h in scan.headings if include.section in h.ids]
        else:
            matches = [h for h in scan.headings if h.text == include.heading]
        if not matches:
            known = [h.ids[-1] for h in scan.headings]
            raise MarkdownParseError(
                f"'{include.path}' has no section "
                + (
                    f"'{include.section}'"
                    if include.section is not None
                    else f"headed '{include.heading}'"
                )
                + f" (sections: {', '.join(known) or 'none'})",
                path=markdown_path,
                line=line_number,
            )
        if len(matches) > 1:
            raise MarkdownParseError(
                f"More than one section of '{include.path}' is "
                + (
                    f"'{include.section}'"
                    if include.section is not None
                    else f"headed '{include.heading}'"
                )
                + f", on lines {', '.join(str(h.line + 1) for h in matches)}"
                + "; include one by its id with 'section='",
                path=markdown_path,
                line=line_number,
            )
        heading = matches[0]
        end = next(
            (
                h.line
                for h in scan.headings
                if h.line > heading.line and h.level <= heading.level
            ),
            n_lines,
        )
        start = heading.line if include.with_heading else heading.line + 1
        return start, end

    scan = _scan_includes(text, markdown_path, line_offset=line_offset)
    if not scan.includes:
        return text
    lines = text.splitlines(keepends=True)
    md_dir = os.path.dirname(markdown_path)
    bodies: list[str | None] = []
    for include in scan.includes:
        line_number = include.start + 1 + line_offset
        key = (include.path, include.part)
        if key in stack:
            chain = " -> ".join(
                p if f is None else f"{p}#{f}" for p, f in stack + [key]
            )
            raise MarkdownParseError(
                f"Includes form a cycle: {chain}",
                path=markdown_path,
                line=line_number,
            )
        if include.path not in read_paths:
            read_paths.append(include.path)
        fpath = os.path.join(wdir, include.path) if wdir else include.path
        if not os.path.isfile(fpath):
            if missing_ok:
                bodies.append(None)
                continue
            raise MarkdownParseError(
                f"Included file '{include.path}' does not exist",
                path=markdown_path,
                line=line_number,
            )
        with open(fpath, encoding="utf-8") as f:
            source_text = f.read()
        source_lines = source_text.splitlines(keepends=True)
        source_scan = _scan_includes(source_text, include.path)
        if include.fragment is not None:
            fragment = source_scan.fragments.get(include.fragment)
            if fragment is None:
                known = ", ".join(sorted(source_scan.fragments)) or "none"
                raise MarkdownParseError(
                    f"'{include.path}' has no fragment named "
                    f"'{include.fragment}' (fragments: {known})",
                    path=markdown_path,
                    line=line_number,
                )
            start, end = fragment.start + 1, fragment.end
        elif include.part is not None:
            start, end = get_section_lines(
                include, source_scan, len(source_lines), line_number
            )
        else:
            start, end = 0, len(source_lines)
        body = _resolve_includes(
            "".join(source_lines[start:end]),
            include.path,
            wdir=wdir,
            stack=stack + [key],
            read_paths=read_paths,
            missing_ok=missing_ok,
            line_offset=start,
        )
        body = _strip_include_markers(body)
        if body and not body.endswith("\n"):
            body += "\n"
        # Markers naming no results file take the block's, as they did
        # where they're from, so the blocks open where it starts are opened
        # before it, and those open where it ends are ended after it
        start_paths = source_scan.values_paths[start]
        opened = [p for p in start_paths if p is not None]
        n_open = len(source_scan.values_paths[end]) - (
            len(start_paths) - len(opened)
        )
        body = (
            "".join(
                f"<!-- calkit values path={format_attr_value(p)} -->\n"
                for p in opened
            )
            + body
            + "<!-- /calkit values -->\n" * max(n_open, 0)
        )
        source_dir = os.path.dirname(include.path)
        if include.site_url is not None:
            body = link_to_site(
                body, source_dir, include.site_dir, include.site_url
            )
            body = convert_admonitions(body)
        body = rewrite_links(body, source_dir, md_dir)
        body = shift_headings(body, include.shift_headings)
        # Set apart by blank lines, or pandoc reads a marker right after a
        # paragraph as part of it, and with it what's included
        if body.strip():
            body = ("" if body.startswith("\n") else "\n") + body
            body += "" if body.endswith("\n\n") else "\n"
        bodies.append(body)
    # From the last, so earlier lines stay where they were
    for include, new_body in reversed(list(zip(scan.includes, bodies))):
        if new_body is not None:
            lines[include.start + 1 : include.end] = [new_body]
    return "".join(lines)


def set_includes(
    text: str, markdown_path: str, wdir: str | None = None
) -> tuple[str, bool]:
    """Rewrite what each include in Markdown text holds from the file and
    fragment it names.

    An include, e.g.::

        <!-- calkit include path=README.md fragment=results -->
        <!-- /calkit include -->

    holds a copy of the text the file marks with
    ``<!-- calkit fragment name=results -->`` and
    ``<!-- /calkit fragment -->``. With ``section=`` instead, it holds the
    section after the ATX heading with that anchor, as GitHub makes it or
    as given with pandoc's ``{#id}``, up to the next heading at its level
    or above, and with ``heading=``, the section after the heading with
    that text; ``with-heading=true`` includes the heading too. With
    neither, it holds the whole file. Its path is from the project root, as
    a results file's is. The copy is that text with includes in it
    resolved, its fragment and include markers removed, its relative links
    pointed at the same files from this file's directory, its headings
    shifted by ``shift-headings``, and a blank line before and after it.
    With ``site-url``, the file is a page of a site published there from the
    files in ``site-dir``, by default its own folder, so its links point at
    the site, and its admonitions become GitHub alerts. Value markers are
    kept, to be filled here; a fragment in a ``calkit values`` block is
    copied into one for the same file. Markers in fenced code are examples
    and are left alone.

    Returns the new text and whether anything changed. A missing file or
    fragment, a cycle, or a marker that can't be read raises
    ``MarkdownParseError`` naming the line.
    """
    path = Path(markdown_path).as_posix()
    new_text = _resolve_includes(
        text, path, wdir=wdir, stack=[(path, None)], read_paths=[]
    )
    return new_text, new_text != text


def has_includes(fpath: str) -> bool:
    """Whether the Markdown file at ``fpath`` includes any other's text."""
    with open(fpath, encoding="utf-8") as f:
        lines = f.read().splitlines()
    return any(
        _INCLUDE_RE.match(line) and not fenced
        for line, fenced in zip(lines, _get_fenced(lines))
    )


# Hashes of what each include has been filled with, to tell a copy someone
# edited from one that's only out of date
INCLUDES_FPATH = os.path.join(".calkit", "local", "markdown-includes.json")
# Enough that switching branches doesn't make an earlier copy look edited
MAX_INCLUDE_HASHES = 50


def _get_include_hashes(
    text: str, path: str
) -> dict[str, tuple[str, _Include]]:
    """A hash of what each include in Markdown text holds, empty if it holds
    nothing, and the include, by its marker, numbered if repeated.

    Values, which are filled in separately, and what a formatter changes,
    i.e., spacing and the width of a table's rules, don't count, apart from
    spacing in code.
    """
    import hashlib

    lines = text.splitlines(keepends=True)
    hashes: dict[str, tuple[str, _Include]] = {}
    for include in _scan_includes(text, path).includes:
        body_lines = lines[include.start + 1 : include.end]
        # Prose can be wrapped anywhere, but code can't
        pieces = []
        for line, fenced in zip(body_lines, _get_fenced(body_lines)):
            if fenced:
                pieces.append("\n" + line.rstrip())
                continue
            line = re.sub(r"-{3,}", "---", _blank_values(line))
            pieces += [" " + word for word in line.split()]
        body = "".join(pieces).strip()
        key = include.marker
        n = 1
        while key in hashes:
            n += 1
            key = f"{include.marker} {n}"
        hashes[key] = (
            hashlib.sha256(body.encode()).hexdigest() if body else "",
            include,
        )
    return hashes


def _read_include_hashes(wdir: str | None) -> dict[str, dict[str, list[str]]]:
    import json

    try:
        with open(
            os.path.join(wdir or ".", INCLUDES_FPATH), encoding="utf-8"
        ) as f:
            recorded = json.load(f)
    except (OSError, ValueError):
        return {}
    return recorded if isinstance(recorded, dict) else {}


def _check_includes_not_edited(
    text: str, new_text: str, markdown_path: str, wdir: str | None
) -> None:
    """Raise ``MarkdownParseError`` if updating Markdown text's includes to
    ``new_text`` would lose an edit made to one, rather than to the file it's
    from.

    That's one that holds neither what it did in the last commit nor
    anything Calkit has filled it with here. An empty one, or one marked
    since the last commit, has nothing to lose, and one a merge is changing
    is resolved by filling it.
    """
    import calkit.git
    import calkit.merge

    path = Path(markdown_path).as_posix()
    new_hashes = _get_include_hashes(new_text, path)
    recorded = _read_include_hashes(wdir).get(path) or {}
    suspects = {
        key: (value, include)
        for key, (value, include) in _get_include_hashes(text, path).items()
        if value
        and value != new_hashes[key][0]
        and value not in recorded.get(key, [])
    }
    if not suspects:
        return
    committed: dict[str, tuple[str, _Include]] = {}
    try:
        repo = calkit.git.get_repo(wdir)
        if calkit.merge.get_operation(repo) is not None:
            return
        repo_path = os.path.relpath(
            os.path.realpath(os.path.join(wdir or ".", path)),
            os.path.realpath(str(repo.working_dir)),
        )
        content = calkit.git.read_at_ref(
            repo, "HEAD", Path(repo_path).as_posix()
        )
        if content is not None:
            committed = _get_include_hashes(content.decode("utf-8"), path)
    except Exception:
        # Not in Git, or its last version can't be read, so only what was
        # recorded says
        pass
    for key, (value, include) in suspects.items():
        if key not in committed and key not in recorded:
            continue
        if key in committed and committed[key][0] == value:
            continue
        raise MarkdownParseError(
            f"Text included from '{include.path}' was edited here, which "
            f"updating it would undo; edit '{include.path}' instead, then "
            "delete the text here to have it filled in again",
            path=path,
            line=include.start + 1,
        )


def get_included_parts(
    fpath: str, markdown_path: str
) -> list[tuple[str, str]]:
    """The parts of other files the Markdown file at ``fpath`` includes, as
    each file and which part of it, e.g., ``section=install``, or ``all``."""
    if not os.path.isfile(fpath):
        return []
    with open(fpath, encoding="utf-8") as f:
        text = f.read()
    includes = _scan_includes(text, Path(markdown_path).as_posix()).includes
    parts = [
        (
            i.path,
            f"fragment={i.fragment}" if i.fragment else i.part or "all",
        )
        for i in includes
    ]
    return list(dict.fromkeys(parts))


def get_included_text(
    path: str, part: str, wdir: str | None = None
) -> str | None:
    """What a file including a part of the one at ``path`` shows, for a
    stage to depend on, or None if there's no such part, which filling it in
    says.

    That's with its own includes filled in, and without the text of its
    values, which are filled in by the file including it.
    """
    # A section's heading is part of it, though it may be left out
    attrs = "" if part == "all" else f" {part}"
    if part.startswith(("section=", "heading=")):
        attrs += " with-heading=true"
    text = (
        f"<!-- calkit include path={format_attr_value(path)}{attrs} -->\n"
        "<!-- /calkit include -->\n"
    )
    try:
        text = _resolve_includes(
            text, "included.md", wdir=wdir, stack=[], read_paths=[]
        )
    except (OSError, MarkdownParseError):
        return None
    return _blank_values("".join(text.splitlines(keepends=True)[1:-1]))


def _blank_values(text: str) -> str:
    """Markdown text with nothing in its value markers."""
    return _ANY_VALUE_RE.sub(
        lambda m: re.sub(r"-->.*?<!--", "--><!--", m.group(), flags=re.S),
        text,
    )


def fill_includes(
    text: str, markdown_path: str, wdir: str | None = None
) -> str:
    """Bring the includes in a Markdown file's text into line with the files
    they name; see ``set_includes``. Raises ``MarkdownParseError`` if that
    would lose an edit made to one."""
    new_text, changed = set_includes(text, markdown_path, wdir=wdir)
    if changed:
        _check_includes_not_edited(text, new_text, markdown_path, wdir)
    else:
        # E.g., an edit to a copy that was then made in the original too
        _record_includes(text, markdown_path, wdir=wdir)
    return new_text


def fill(
    text: str,
    markdown_path: str,
    results: dict[str, str] | None = None,
) -> str:
    """Bring the includes in a Markdown file's text into line with the files
    they name, then its values into line with their results files, and its
    frozen figures with their copies; see ``fill_includes``, ``set_values``,
    and ``set_figures``."""
    text = fill_includes(text, markdown_path)
    text, _ = set_values(text, markdown_path, results=results)
    return set_figures(text, markdown_path)[0]


def _record_includes(
    text: str, markdown_path: str, wdir: str | None = None
) -> None:
    """Record what a Markdown file's includes hold, so a later edit to one
    can be told from it."""
    import json

    from calkit.core import ensure_local_dir

    path = Path(markdown_path).as_posix()
    hashes = _get_include_hashes(text, path)
    if not hashes:
        return
    recorded = _read_include_hashes(wdir)
    earlier = recorded.get(path) or {}
    recorded[path] = {
        key: [value, *(h for h in earlier.get(key, []) if h != value)][
            :MAX_INCLUDE_HASHES
        ]
        for key, (value, _) in hashes.items()
    }
    if recorded[path] == earlier:
        return
    try:
        ensure_local_dir(wdir)
        with open(
            os.path.join(wdir or ".", INCLUDES_FPATH), "w", encoding="utf-8"
        ) as f:
            json.dump(recorded, f, sort_keys=True)
    except OSError:
        pass


def write_filled(text: str, markdown_path: str) -> None:
    """Write a Markdown file with its includes and values filled in."""
    with open(markdown_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    _record_includes(text, markdown_path)
