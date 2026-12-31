"""Matching a Markdown file with a Google Docs document, both ways.

Google exports a document to Markdown but can't take an edited one back
without replacing the whole document, which would lose, e.g., its comments
and formatting. So a file is merged with the document's export here, and
only what changed is turned into edits of the document.

A file is read as units, i.e., paragraphs, headings, list items, and table
rows, compared by what they say rather than how they're written, so, e.g.,
a formatter wrapping lines or changing a list's markers isn't an edit.

An export has its images as data, but a file names them, so which of the
project's files each one is gets worked out first, and that's what's compared.
"""

from __future__ import annotations

import base64
import difflib
import hashlib
import itertools
import json
import posixpath
import re
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, TypeVar

if TYPE_CHECKING:
    from calkit.latex import TexComment

T = TypeVar("T")

# What stands in for an image in a unit's text
IMAGE_CHAR = "\ufffc"
# And for something in a document that isn't exported, e.g., a page break
OTHER_CHAR = "\ufffb"
# And for a horizontal line, which is
RULE_CHAR = "\ufffa"
# What names an image in an export, followed by a hash of it
IMAGE_DATA_PREFIX = "data:sha256,"
# How wide and tall a new image can be, in points, which is within the margins
# of a page if the document doesn't say how wide its are
MAX_IMAGE_WIDTH = 450.0
MAX_IMAGE_HEIGHT = 600.0
# How different an image's shape can be for it to take another's place, which
# Google crops it to fit, e.g., since pixels are rounded
IMAGE_SHAPE_TOLERANCE = 0.01
# The one Google exports as code; it leaves others out, e.g., Courier New
CODE_FONT = "Roboto Mono"
# What the "Add space after paragraph" button in Google Docs adds
PARAGRAPH_SPACE = {"magnitude": 10, "unit": "PT"}
# Text styles by Markdown token, as the Docs API names them
TEXT_STYLES = {"strong": "bold", "em": "italic", "s": "strikethrough"}
BULLET_PRESETS = {
    False: "BULLET_DISC_CIRCLE_SQUARE",
    True: "NUMBERED_DECIMAL_ALPHA_ROMAN",
}
# How alike units have to be for one to be an edited version of the other
MIN_SIMILARITY = 0.5
LOCAL_LABEL = "here"
REMOTE_LABEL = "Google Docs"

_FOOTNOTE_RE = re.compile(r"(?<!\\)\[\^[^\]\s]+\]")
_VALUE_RE = re.compile(
    r"(?P<open><!--\s*(?:ckvalue|ckrefval|calkit value)\b.*?-->)"
    r"(?P<value>.*?)"
    r"(?P<close><!--\s*/\s*(?:ckvalue|ckrefval|calkit value)\s*-->)",
    flags=re.S,
)
_IMAGE_DEF_RE = re.compile(
    r"^\[(?P<label>[^\]]+)\]:\s*<?data:(?P<type>[^;,>\s]*);base64,"
    r"(?P<data>[^>\s]*)>?[ \t]*$",
    flags=re.M,
)
_IMAGE_RE = re.compile(
    r"!\[(?:\\.|[^\]\\])*\]\((?:<(?P<quoted>[^>]*)>|(?P<src>[^()\s]+))"
    r"(?:\s+\"[^\"]*\")?\)"
)
_HTML_IMAGE_RE = re.compile(
    r"<img\b[^>]*?\bsrc\s*=\s*[\"'](?P<src>[^\"']+)[\"'][^>]*>", flags=re.I
)


class UnsupportedEdit(ValueError):
    """Edits that can't be made in the document, one message for each."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("\n".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class ExportedImage:
    """An image as a document's export has it."""

    mime_type: str
    data: bytes

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.data).hexdigest()


@dataclass(frozen=True)
class Char:
    """A character of a unit's text and how it's styled."""

    text: str
    styles: frozenset[str] = frozenset()
    link: str | None = None
    # For an image, what the file calls it
    image: str | None = None


@dataclass
class Unit:
    """A paragraph, heading, list item, or table row, and its lines."""

    # 'p', 'h', 'li', 'row', or 'fixed', e.g., code, which isn't edited
    kind: str
    start: int
    end: int
    level: int = 0
    ordered: bool = False
    quote: int = 0
    # A row's, or only one
    cells: list[list[Char]] = field(default_factory=list)
    # Which of the file's tables a row is in
    table: int | None = None

    @property
    def style(self) -> tuple:
        return (self.kind, self.level, self.ordered, self.quote)

    @property
    def key(self) -> tuple:
        return (*self.style, tuple(tuple(c) for c in self.cells))

    @property
    def text(self) -> str:
        return " | ".join(get_text(c) for c in self.cells)

    @property
    def images(self) -> list[str]:
        return [c.image for cell in self.cells for c in cell if c.image]


@dataclass
class Parsed:
    """A Markdown file's units, with its comment threads taken out."""

    lines: list[str]
    units: list[Unit]
    # Each with the line below it, once threads are taken out
    threads: list[tuple[int, TexComment]]

    def get_raw(self, unit: Unit) -> str:
        return "\n".join(self.lines[unit.start : unit.end])

    def get_lead(self, n: int) -> list[str]:
        """The lines between a unit and the one before."""
        start = self.units[n - 1].end if n else 0
        end = self.units[n].start if n < len(self.units) else len(self.lines)
        return self.lines[start:end]


@dataclass
class Merged:
    """A file merged with its document."""

    text: str
    n_conflicts: int = 0
    warnings: list[str] = field(default_factory=list)
    # Threads, or replies to them, the document doesn't have
    n_unsent_comments: int = 0
    # Text that couldn't be put together without changing it, so nothing can
    # be done with this
    garbled: str | None = None


def get_text(chars: Sequence[Char]) -> str:
    return "".join(c.text for c in chars)


def _get_image_name(src: str) -> str:
    """An image's path relative to its file, however it's written, or its
    URL.
    """
    from urllib.parse import unquote

    if re.match(r"[A-Za-z][\w+.-]+:", src):
        return src
    return posixpath.normpath(unquote(src))


def _get_chars(tokens: list) -> list[Char]:
    """An inline token's children as characters, without what isn't shown,
    and with breaks and repeated spaces as single ones.
    """
    out: list[Char] = []
    styles: list[str] = []
    links: list[str] = []

    def add(text: str, extra: frozenset[str] = frozenset()) -> None:
        for c in text:
            if c.isspace():
                # How a space is styled doesn't show
                if out and out[-1].text != " ":
                    out.append(Char(" "))
                continue
            out.append(
                Char(
                    c,
                    frozenset(styles) | extra,
                    links[-1] if links else None,
                )
            )

    def add_image(src: str) -> None:
        link = links[-1] if links else None
        out.append(Char(IMAGE_CHAR, link=link, image=_get_image_name(src)))

    for t in tokens:
        name = t.type.removesuffix("_open").removesuffix("_close")
        if name in TEXT_STYLES:
            if t.nesting > 0:
                styles.append(TEXT_STYLES[name])
            else:
                styles.remove(TEXT_STYLES[name])
        elif t.type == "link_open":
            links.append(str(t.attrGet("href") or ""))
        elif t.type == "link_close":
            links.pop()
        elif t.type == "code_inline":
            add(t.content, frozenset({"code"}))
        elif t.type in ("softbreak", "hardbreak"):
            add(" ")
        elif t.type == "image":
            add_image(str(t.attrGet("src") or ""))
        elif t.type == "html_inline":
            if re.fullmatch(r"<br\s*/?>", t.content):
                add(" ")
            elif m := _HTML_IMAGE_RE.fullmatch(t.content):
                add_image(m["src"])
            elif not t.content.startswith("<!--"):
                add(t.content, frozenset({"html"}))
        else:
            add(t.content)
    while out and out[-1].text == " ":
        out.pop()
    return out


def parse(markdown: str) -> Parsed:
    """Read a Markdown file's units and comment threads."""
    from markdown_it import MarkdownIt

    from calkit.latex import parse_comments

    lines = markdown.replace("\r\n", "\n").split("\n")
    threads: list[tuple[int, TexComment]] = []
    # Taken out first, since one in a list or a table would split it
    n_removed = 0
    for tc in parse_comments(list(lines), "x.md"):
        at = tc.lineno - 1 - n_removed
        del lines[at : at + tc.nlines]
        n_removed += tc.nlines
        threads.append((at, tc))
    md = MarkdownIt("commonmark").enable(["table", "strikethrough"])
    # Images can be data, which this would otherwise not link to
    md.validateLink = lambda url: True  # type: ignore[method-assign]
    md.normalizeLink = lambda url: url  # type: ignore[method-assign]
    units: list[Unit] = []
    lists: list[bool] = []
    # Where an item starts, for the first paragraph in it to be the item
    item_starts: list[int | None] = []
    quote = 0
    heading = 0
    n_tables = 0
    in_header = False
    row: Unit | None = None
    for t in md.parse("\n".join(lines)):
        if t.type in ("bullet_list_open", "ordered_list_open"):
            lists.append(t.type.startswith("ordered"))
        elif t.type in ("bullet_list_close", "ordered_list_close"):
            lists.pop()
        elif t.type == "list_item_open":
            item_starts.append(t.map[0] if t.map else None)
        elif t.type == "list_item_close":
            item_starts.pop()
        elif t.type == "blockquote_open":
            quote += 1
        elif t.type == "blockquote_close":
            quote -= 1
        elif t.type == "heading_open":
            heading = int(t.tag[1:])
        elif t.type == "heading_close":
            heading = 0
        elif t.type == "table_open":
            n_tables += 1
        elif t.type == "thead_open":
            in_header = True
        elif t.type == "thead_close":
            in_header = False
        elif t.type == "tr_open" and t.map:
            # The header's has the line below it, which makes it a table, so
            # must stay with it when the first row below is taken out
            end = t.map[1] + in_header
            row = Unit("row", t.map[0], end, table=n_tables, quote=quote)
            units.append(row)
        elif t.type == "tr_close":
            row = None
        elif t.type == "inline":
            chars = _get_chars(t.children or [])
            if row is not None:
                row.cells.append(chars)
                continue
            assert t.map
            # One with nothing to show, e.g., only a marker
            if not chars:
                continue
            unit = Unit("p", t.map[0], t.map[1], quote=quote, cells=[chars])
            if heading:
                unit.kind, unit.level = "h", heading
            elif item_starts and item_starts[-1] is not None:
                unit.kind = "li"
                unit.level, unit.ordered = len(lists) - 1, lists[-1]
                unit.start = min(unit.start, item_starts[-1])
                item_starts[-1] = None
            units.append(unit)
        elif t.type in ("fence", "code_block", "hr", "html_block") and t.map:
            start, end = t.map
            while end > start and not lines[end - 1].strip():
                end -= 1
            text = "\n".join(lines[start:end])
            if t.type == "html_block":
                # Without what makes it part of a list or quote
                shown = re.sub(r"<!--.*?-->", "", t.content, flags=re.S)
                shown = shown.strip()
                if not shown:
                    continue
                # One on its own, e.g., to say how wide it is
                if m := _HTML_IMAGE_RE.fullmatch(shown):
                    name = _get_image_name(m["src"])
                    cells = [[Char(IMAGE_CHAR, image=name)]]
                    units.append(
                        Unit("p", start, end, quote=quote, cells=cells)
                    )
                    continue
            units.append(
                Unit(
                    "fixed",
                    start,
                    end,
                    cells=[[Char(c) for c in " ".join(text.split())]],
                )
            )
    return Parsed(lines, units, threads)


def _get_similarity(a: Unit, b: Unit) -> float:
    if (a.kind == "row") != (b.kind == "row"):
        return 0
    if "fixed" in (a.kind, b.kind):
        return float(a.kind == b.kind)
    # By word if there are enough of them, which is much faster
    old: Sequence[str] = a.text
    new: Sequence[str] = b.text
    if min(len(old), len(new)) > 100:
        old, new = a.text.split(), b.text.split()
    return difflib.SequenceMatcher(None, old, new, autojunk=False).ratio()


def align(a: list[Unit], b: list[Unit]) -> list[tuple[int | None, int | None]]:
    """Pair two versions' units, in order, with None for one that was
    added or removed.
    """
    pairs: list[tuple[int | None, int | None]] = []
    matcher = difflib.SequenceMatcher(
        None, [u.key for u in a], [u.key for u in b], autojunk=False
    )
    for op, i1, i2, j1, j2 in matcher.get_opcodes():
        if op == "equal":
            pairs += zip(range(i1, i2), range(j1, j2))
            continue
        n, m = i2 - i1, j2 - j1
        # One in place of another, however different, is an edit of it
        if n == m == 1 and a[i1].kind == b[j1].kind:
            pairs.append((i1, j1))
            continue
        # Otherwise, the pairing that's most alike overall
        scores = [[0.0] * (m + 1) for _ in range(n + 1)]
        gains = [
            [_get_similarity(a[i1 + i], b[j1 + j]) for j in range(m)]
            for i in range(n)
        ]
        for i in reversed(range(n)):
            for j in reversed(range(m)):
                gain = gains[i][j]
                scores[i][j] = max(
                    scores[i + 1][j],
                    scores[i][j + 1],
                    gain + scores[i + 1][j + 1]
                    if gain >= MIN_SIMILARITY
                    else 0,
                )
        i = j = 0
        while i < n or j < m:
            if (
                i < n
                and j < m
                and gains[i][j] >= MIN_SIMILARITY
                and scores[i][j] == gains[i][j] + scores[i + 1][j + 1]
            ):
                pairs.append((i1 + i, j1 + j))
                i, j = i + 1, j + 1
            elif i < n and (j == m or scores[i][j] == scores[i + 1][j]):
                pairs.append((i1 + i, None))
                i += 1
            else:
                pairs.append((None, j1 + j))
                j += 1
    return pairs


def _get_value_warning(value: str) -> str:
    return (
        f"{value}, which the pipeline fills in, was changed in the document, "
        "and is being put back; change what makes it instead"
    )


def _is_value_like(value: str, new: str) -> bool:
    """Whether what's in place of a value is only another, and not, e.g.,
    words someone rewrote the sentence with.
    """
    if re.search(r"\d", value) and new and not re.search(r"\d", new):
        return False
    if not re.search(r"[^\W\d_]", value):
        return not re.search(r"[^\W\d_]", new)
    return len(re.findall(r"\w+", new)) <= len(re.findall(r"\w+", value))


def _split_prefix(raw: str) -> tuple[str, str]:
    """What makes a unit's lines a heading or list item, and the rest."""
    m = re.match(r"\s*(?:(?:#{1,6}|[-*+]|\d+[.)])\s+)?", raw)
    assert m is not None
    return m[0], raw[m.end() :]


def _merge_words(
    base: str, local: str, remote: str, warnings: list[str]
) -> str | None:
    """Merge two edits of a unit's text, or None if they overlap.

    If all that was changed in the document is a value the pipeline fills in,
    the project's is kept, which is added to ``warnings``.
    """

    def split(text: str) -> list[str]:
        return re.findall(r"<!--.*?-->|\s+|\w+|[^\w\s]", text, flags=re.S)

    def get_edits(old: list[str], new: list[str]) -> list[tuple]:
        return [
            (i1, i2, new[j1:j2])
            for op, i1, i2, j1, j2 in difflib.SequenceMatcher(
                None, old, new, autojunk=False
            ).get_opcodes()
            if op != "equal"
        ]

    words = split(base)
    ours, theirs = (get_edits(words, split(t)) for t in (local, remote))
    # A value's markers are put around it separately, so are one edit
    grouped: list[tuple] = []
    for i1, i2, new in ours:
        opened = grouped and re.search(
            r"<!--\s*(ckvalue|ckrefval|calkit value)\b(?!.*<!--\s*/)",
            "".join(grouped[-1][2]),
            flags=re.S,
        )
        if opened:
            j1, j2, before = grouped.pop()
            grouped.append((j1, i2, before + words[j2:i1] + new))
        else:
            grouped.append((i1, i2, new))
    kept = []
    put_back: list[str] = []
    for edit in theirs:
        for ours_edit in grouped:
            i1, i2, new = ours_edit
            overlaps = (
                edit[0] < i2 and i1 < edit[1]
                if i1 < i2 and edit[0] < edit[1]
                else i1 < edit[0] < i2 or edit[0] < i1 < edit[1]
            ) or (i1 == edit[0] and i2 == edit[1])
            if not overlaps:
                continue
            if edit == ours_edit:
                break
            value = _VALUE_RE.fullmatch("".join(new))
            if value is None or "<!--" in value["value"]:
                return None
            # Whatever else was written there isn't the project's to undo,
            # though a space beside it goes with it
            start, end = min(i1, edit[0]), max(i2, edit[1])
            if "".join(words[start:i1] + words[i2:end]).strip():
                return None
            there = words[start:end]
            for j1, j2, text in reversed(theirs):
                if start <= j1 and j2 <= end:
                    there[j1 - start : j2 - start] = text
            now = "".join(there).strip()
            if not _is_value_like("".join(words[i1:i2]), now):
                return None
            if now != value["value"]:
                put_back.append(_get_value_warning(value["value"]))
            break
        else:
            kept.append(edit)
    # The project's value may not belong in a sentence that was rewritten
    if put_back and kept:
        return None
    warnings += dict.fromkeys(put_back)
    out = list(words)
    for i1, i2, new in sorted(
        grouped + kept, key=lambda e: (e[0], e[1]), reverse=True
    ):
        out[i1:i2] = new
    return "".join(out)


@dataclass
class _Side:
    """One version of what's in a place in a merged file."""

    text: str
    kind: str
    level: int
    # What it should be read back as, unless that's not known
    style: tuple | None
    content: tuple | None


@dataclass
class _Chunk:
    """What's in a place in a merged file: a unit, or both versions of one if
    they conflict, or None for one that was removed.
    """

    # The lines above it, and whose they are, and where, to tell if it still
    # follows what it did there
    lead: list[str]
    sides: Sequence[_Side | None]
    source: tuple[int, int]
    # Which table it's in in each version
    tables: tuple[int | None, int | None]
    # If it's another kind of block than what the file has there
    is_rewritten: bool = False
    starts_table: bool = False
    # Below another row in one
    is_in_table: bool = False

    @property
    def kind(self) -> str:
        kinds = {side.kind for side in self.sides if side is not None}
        return kinds.pop() if len(kinds) == 1 else "conflict"

    def get_side(self, n: int) -> _Side | None:
        return self.sides[min(n, len(self.sides) - 1)]

    def get_text(self, side: int | None) -> str | None:
        if len(self.sides) == 1 or side is not None:
            chosen = self.get_side(side or 0)
            return chosen.text if chosen is not None else None
        here, there = self.sides
        lines = [f"<<<<<<< {LOCAL_LABEL}"]
        lines += [here.text] if here is not None else []
        lines += ["======="]
        lines += [there.text] if there is not None else []
        return "\n".join([*lines, f">>>>>>> {REMOTE_LABEL}"])


def _split_delimiter(raw: str) -> tuple[str, str]:
    """A table's row, and for its header, the line below that makes it one."""
    row, _, delimiter = raw.partition("\n")
    return row, delimiter


def _fix_tables(chunks: list[_Chunk], ours: Parsed, theirs: Parsed) -> None:
    """Give each merged table's first row, and only that one, the line that
    makes it a header, since either version could have put another row first
    or taken it out.
    """
    # As the file has it if it can be
    delimiters: dict[tuple[int, int | None], str] = {}
    for n, parsed in enumerate((ours, theirs)):
        for unit in parsed.units:
            below = _split_delimiter(parsed.get_raw(unit))[1]
            if unit.kind == "row" and below:
                delimiters[n, unit.table] = below
    # Rows only one version has are in the same table as the other's if any
    # row in both says so
    in_ours: dict[int | None, int | None] = {}
    for chunk in chunks:
        if None not in chunk.tables:
            in_ours.setdefault(chunk.tables[1], chunk.tables[0])
    tables: list[tuple[tuple[int, int | None], list[_Chunk]]] = []
    above: tuple[int, int | None] | None = None
    for chunk in chunks:
        if chunk.kind != "row":
            above = None
            continue
        here, there = chunk.tables
        if here is None:
            here = in_ours.get(there)
        table = (0, here) if here is not None else (1, there)
        if table == above:
            tables[-1][1].append(chunk)
            chunk.is_in_table = True
        else:
            tables.append((table, [chunk]))
            chunk.starts_table = True
        above = table
    for table, rows in tables:
        for chunk in rows:
            for side in chunk.sides:
                if side is not None:
                    side.text = _split_delimiter(side.text)[0]
        known = [
            delimiters[key]
            for key in (table, (1, rows[0].tables[1]))
            if key in delimiters
        ]
        for side in rows[0].sides:
            if side is None:
                continue
            n = _count_columns(side.text)
            side.text += "\n" + next(
                (d for d in known if _count_columns(d) == n),
                "|" + " --- |" * n,
            )
        # What was above a row that was first, e.g., a comment that isn't
        # shown, goes above the table, since it would split it
        for chunk in reversed(rows[1:]):
            if any(ln.strip() for ln in chunk.lead):
                rows[0].lead = [*chunk.lead, *rows[0].lead]
            chunk.lead = []


def _fix_nesting(chunks: list[_Chunk]) -> None:
    """Indent each nested item enough to be in the one it's in, which depends
    on how that's marked, e.g., 2 for a bullet and 3 for a number, and could
    be from the other version.
    """
    # Where the text starts in the last item at each level
    starts: list[int] = []
    for chunk in chunks:
        if chunk.kind != "li":
            continue
        ends = []
        for side in chunk.sides:
            if side is None:
                continue
            level = min(side.level, len(starts))
            if level and level == len(starts):
                # The first in the one it's in, which it would be joined with
                # if it's numbered anything else
                side.text = re.sub(r"^( *)\d+", r"\g<1>1", side.text)
            indent = _count_indent(side.text)
            if level:
                start = starts[level - 1]
                # Any further in than this, it's code
                if not start <= indent <= start + 3:
                    side.text = "\n".join(
                        " " * start + line[min(indent, _count_indent(line)) :]
                        for line in side.text.split("\n")
                    )
            ends.append((level, len(_split_prefix(side.text)[0])))
        if ends:
            level = min(level for level, _ in ends)
            starts[level:] = [max(end for _, end in ends)]


def _count_indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _count_columns(row: str) -> int:
    row = re.sub(r"\\.", "", row.lstrip("> ").strip())
    return row.removeprefix("|").removesuffix("|").count("|") + 1


def merge(
    base: str,
    local: str,
    remote: str,
    comments: bool = True,
    clashing_images: Collection[str] = (),
) -> Merged:
    """Merge a file and its document's export, given what both were when
    they last matched. The document's images are named as the file does.

    ``clashing_images`` are those in the document in place of one whose file
    was changed here too, so which to keep is a conflict.

    What's only in the file is kept: how it's written, comments that aren't
    shown, e.g., ones that say where an image comes from, and the values the
    pipeline fills in, which an edit in the document doesn't change.
    """
    from calkit.markdown import keep_ckfigures

    # How the file shows an image, e.g., its alt text, isn't in the document
    remote = _write_images_like(remote, local)
    parsed_base, ours, theirs = parse(base), parse(local), parse(remote)
    out = Merged("")

    def is_same(a: Unit, b: Unit) -> bool:
        return a.key == b.key

    # Each version's unit for each of the base's, and those added before it
    def track(parsed: Parsed) -> tuple[list[int | None], list[list[int]]]:
        kept: list[int | None] = []
        added: list[list[int]] = [[]]
        for i, j in align(parsed_base.units, parsed.units):
            if i is None:
                assert j is not None
                added[-1].append(j)
            else:
                kept.append(j)
                added.append([])
        return kept, added

    our_kept, our_added = track(ours)
    their_kept, their_added = track(theirs)
    chunks: list[_Chunk] = []
    # Comments that aren't shown, above a unit that was removed
    carried: list[str] = []
    # How the file last started an item like each, e.g., how far it's indented
    prefixes: dict[tuple, str] = {}
    for unit in reversed(ours.units):
        prefixes[unit.style] = _split_prefix(ours.get_raw(unit))[0]

    def get_hidden(lead: list[str]) -> list[str]:
        hidden = re.findall(r"<!--.*?-->", "\n".join(lead), flags=re.S)
        return "\n".join(hidden).split("\n") if hidden else []

    def write_like_file(unit: Unit, raw: str) -> str:
        """An item from the document, indented and marked as the file's are,
        since an item's level depends on how those around it are.
        """
        if unit.kind != "li" or unit.style not in prefixes:
            return raw
        prefix, text = _split_prefix(raw)
        own = prefixes[unit.style]
        if unit.ordered:
            own = own[: len(own) - len(own.lstrip())] + prefix.lstrip()
        return own + text

    def emit(
        i: int | None,
        j: int | None,
        text: str | None = None,
        unit: Unit | None = None,
        has_style: bool = True,
        has_text: bool = True,
    ) -> None:
        """Add one of the file's units, or of the document's if it has none,
        or ``text`` in its place, which is ``unit``.
        """
        parsed, n = (ours, i) if i is not None else (theirs, j)
        assert n is not None
        own = parsed.units[n]
        unit = unit or own
        if text is None:
            text = parsed.get_raw(own)
            if i is None:
                text = write_like_file(own, text)
            elif own.kind == "li":
                prefixes[own.style] = _split_prefix(text)[0]
        side = _Side(
            text,
            unit.kind,
            unit.level,
            unit.style if has_style else None,
            unit.key[-1] if has_text else None,
        )
        add_chunk(parsed, i, j, [side], is_rewritten=unit.kind != own.kind)

    def emit_conflict(i: int | None, j: int | None) -> None:
        out.n_conflicts += 1
        sides: list[_Side | None] = []
        for parsed, n in ((ours, i), (theirs, j)):
            if n is None:
                sides.append(None)
                continue
            own = parsed.units[n]
            text = parsed.get_raw(own)
            if parsed is theirs:
                text = write_like_file(own, text)
            sides.append(_Side(text, own.kind, own.level, None, own.key[-1]))
        add_chunk(ours if i is not None else theirs, i, j, sides)

    def add_chunk(
        parsed: Parsed,
        i: int | None,
        j: int | None,
        sides: Sequence[_Side | None],
        is_rewritten: bool = False,
    ) -> None:
        n = i if parsed is ours else j
        assert n is not None
        lead = parsed.get_lead(n)
        if carried:
            lead = ["", *carried, *lead]
            carried.clear()
        tables = (
            ours.units[i].table if i is not None else None,
            theirs.units[j].table if j is not None else None,
        )
        chunk = _Chunk(lead, sides, (id(parsed), n), tables, is_rewritten)
        chunks.append(chunk)

    for n in range(len(parsed_base.units) + 1):
        in_both = {theirs.units[j].key: j for j in their_added[n]}
        same = {ours.units[i].key for i in our_added[n]} & set(in_both)
        for k in their_added[n]:
            if theirs.units[k].key not in same:
                emit(None, k)
        for k in our_added[n]:
            emit(k, in_both.get(ours.units[k].key), has_style=False)
        if n == len(parsed_base.units):
            break
        unit = parsed_base.units[n]
        i, j = our_kept[n], their_kept[n]
        if i is None and j is None:
            continue
        if i is None:
            assert j is not None
            if not is_same(theirs.units[j], unit):
                emit_conflict(None, j)
            continue
        if j is None:
            if not is_same(ours.units[i], unit):
                emit_conflict(i, None)
            else:
                carried += get_hidden(ours.get_lead(i))
            continue
        our_unit, their_unit = ours.units[i], theirs.units[j]
        if is_same(our_unit, their_unit):
            emit(i, j)
        elif any(name in clashing_images for name in their_unit.images):
            emit_conflict(i, j)
        elif is_same(their_unit, unit):
            emit(i, j, has_style=False)
        else:
            raws = [
                parsed_base.get_raw(unit),
                ours.get_raw(our_unit),
                theirs.get_raw(their_unit),
            ]
            if our_unit.kind == "row":
                raws = [_split_delimiter(raw)[0] for raw in raws]
            if is_same(our_unit, unit) and "<!--" not in raws[1]:
                text = write_like_file(their_unit, raws[2])
                if (
                    our_unit.kind == "li"
                    and our_unit.style == their_unit.style
                ):
                    text = "".join(
                        (_split_prefix(raws[1])[0], _split_prefix(raws[2])[1])
                    )
                emit(i, j, text, their_unit)
                continue
            # What kind of block it is isn't part of its words
            styles = [u.style for u in (unit, our_unit, their_unit)]
            split = [_split_prefix(raw) for raw in raws]
            is_theirs = styles[1] == styles[0] != styles[2]
            words = None
            if is_theirs or styles[2] in styles[:2]:
                words = _merge_words(
                    split[0][1], split[1][1], split[2][1], out.warnings
                )
            if words is None:
                emit_conflict(i, j)
            elif is_theirs:
                text = write_like_file(their_unit, split[2][0] + words)
                emit(i, j, text, their_unit, has_text=False)
            else:
                emit(i, j, split[1][0] + words, our_unit, has_text=False)
    tail = ours.get_lead(len(ours.units))
    _fix_tables(chunks, ours, theirs)
    _fix_nesting(chunks)

    def put_together(
        always_apart: bool = False, side: int | None = None
    ) -> list[str]:
        """The merged file's lines, with any conflicts resolved with one side
        if it's given.
        """
        lines: list[str] = []
        above: _Chunk | None = None
        for chunk in chunks:
            lead = chunk.lead
            # Where what's above isn't what was, or either is now another
            # kind of block, e.g., a paragraph instead of an item, they'd be
            # joined
            is_moved = (
                above is None
                or above.source != (chunk.source[0], chunk.source[1] - 1)
                or above.is_rewritten
                or chunk.is_rewritten
                or "conflict" in (above.kind, chunk.kind)
                or always_apart
            )
            is_first = chunk.starts_table or (
                above is not None
                and is_moved
                and not (above.kind == chunk.kind == "li")
                and not chunk.is_in_table
            )
            if not lines:
                while lead and not lead[0].strip():
                    lead = lead[1:]
            elif is_first and not any(not ln.strip() for ln in lead):
                # One in the lead, e.g., a comment, stays right above it
                lead = ["", *lead]
            above = chunk
            text = chunk.get_text(side)
            lines += [*lead, *(text.split("\n") if text is not None else [])]
        if carried:
            lines += ["", *carried]
        return lines + tail

    def find_garbled(always_apart: bool) -> str | None:
        """What isn't what it should be, e.g., since it was joined with what
        was above it, whichever side any conflicts are resolved with.
        """
        for side in (0, 1) if out.n_conflicts else (0,):
            found = parse("\n".join(put_together(always_apart, side))).units
            expected = [
                (chunk, chosen)
                for chunk in chunks
                if (chosen := chunk.get_side(side)) is not None
            ]
            table = None
            for unit, (chunk, chosen) in zip(found, expected):
                if chosen.style not in (None, unit.style):
                    return unit.text
                if chosen.content not in (None, unit.key[-1]):
                    return unit.text
                if (
                    chunk.is_in_table
                    and unit.table != table
                    and table is not None
                ):
                    return unit.text
                table = unit.table
            if len(found) != len(expected):
                return found[-1].text if found else ""
        return None

    always_apart = find_garbled(False) is not None
    if always_apart:
        out.garbled = find_garbled(True)
    lines = put_together(always_apart)
    # Values are the pipeline's, so one edited in the document is put back
    shown: dict[str, list[str]] = {}
    for m in _VALUE_RE.finditer("\n".join(ours.lines)):
        shown.setdefault(m["open"], []).append(m["value"])

    def restore(m: re.Match) -> str:
        values = shown.get(m["open"])
        value = values.pop(0) if values else m["value"]
        if value != m["value"]:
            out.warnings.append(_get_value_warning(value))
        return f"{m['open']}{value}{m['close']}"

    out.text = _VALUE_RE.sub(restore, "\n".join(lines))
    out.text = keep_ckfigures(out.text, "\n".join(ours.lines))
    return _place_threads(out, parsed_base, ours, theirs, comments)


def find_undue_edits(
    base: str, local: str, remote: str, merged: str
) -> list[str]:
    """What a document has that sending it a merged file would change or take
    out, though the file didn't, which should be nothing, whatever's wrong
    with the merge.

    Values the pipeline fills in are put back if they were changed there.
    """
    b, ours, theirs = (parse(t).units for t in (base, local, remote))
    result = parse(merged).units
    # With each value as one character, to tell if it's all that's different
    mark = "\ue000"
    values: list[str] = []

    def take_value(m: re.Match) -> str:
        values.append(m["value"])
        return mark

    marked = parse(_VALUE_RE.sub(take_value, merged)).units

    def is_restored(unit: Unit) -> bool:
        for other in marked:
            if mark not in other.text or other.style != unit.style:
                continue
            pattern = (
                re.escape(other.text)
                .replace(f"\\ {mark}", "(?: (.*?))?")
                .replace(mark, "(.*?)")
            )
            m = re.fullmatch(pattern, unit.text, flags=re.S)
            n = sum(u.text.count(mark) for u in marked[: marked.index(other)])
            if m and all(
                _is_value_like(value, new)
                for value, new in zip(values[n:], m.groups(""))
            ):
                return True
        return False

    def count(units: list[Unit]) -> Counter[tuple]:
        return Counter(u.key for u in units)

    edited_here = count(b) - count(ours)
    lost = count(theirs) - count(result)
    undue = []
    for i, j in align(b, theirs):
        if j is None or not lost[theirs[j].key]:
            continue
        # Which of those that say the same was lost can't be told
        if (i is not None and edited_here[b[i].key]) or is_restored(theirs[j]):
            lost[theirs[j].key] -= 1
    undue += [u.text for u in theirs if lost[u.key] > 0]
    if not undue and [u.key for u in b] == [u.key for u in ours]:
        added = count(result) - count(theirs)
        if len(result) != len(theirs):
            undue += [u.text for u in result if added[u.key]]
    return undue


def describe_thread(tc: TexComment) -> str:
    """Who wrote a comment, and what it and any replies say."""
    said = [f'{e.author}: "{" ".join(e.text.split())}"' for e in tc.entries]
    return "; ".join(said) or f"with ID {tc.id}"


def without_threads(text: str) -> str:
    """A file's text as its document's export would be with no comments."""
    ids = {tc.id: None for _, tc in parse(text).threads if tc.id}
    return to_exported(text, dict(ids))


def _get_messages(tc: TexComment) -> list[tuple[str, str]]:
    return [(e.author, " ".join(e.text.split())) for e in tc.entries]


def _hash_message(message: tuple[str, str]) -> str:
    return hashlib.sha256("\n".join(message).encode()).hexdigest()[:12]


def get_unsent_comments(text: str, remote: str) -> dict[str, dict | None]:
    """The comment threads in a file that are different in its document, by
    ID, with a hash of each message there, or None for one that isn't there.
    """
    theirs = {tc.id: tc for _, tc in parse(remote).threads}
    unsent: dict[str, dict | None] = {}
    for _, tc in parse(text).threads:
        if not tc.id:
            continue
        there = theirs.get(tc.id)
        if there is None:
            unsent[tc.id] = None
        elif (
            _get_messages(there) != _get_messages(tc)
            or there.resolved != tc.resolved
        ):
            unsent[tc.id] = {
                "messages": [_hash_message(m) for m in _get_messages(there)],
                "resolved": there.resolved,
            }
    return unsent


def get_removed_threads(
    text: str, before: str, after: str
) -> list[TexComment]:
    """The comment threads in a file that its document had ``before`` it was
    edited and doesn't have ``after``, since the text they were on is gone.
    """
    had, has = ({tc.id for _, tc in parse(t).threads} for t in (before, after))
    return [
        tc
        for _, tc in parse(text).threads
        if tc.id in had and tc.id not in has
    ]


def to_exported(text: str, unsent: dict[str, dict | None]) -> str:
    """What a document's export was when it last matched a file, from what
    the file was then and which of its comments weren't in the document.
    """
    parsed = parse(text)
    lines = parsed.lines
    for line, tc in reversed(parsed.threads):
        if tc.id in unsent:
            there = unsent[tc.id]
            if there is None:
                continue
            tc = replace(
                tc,
                entries=[
                    e
                    for e, m in zip(tc.entries, _get_messages(tc))
                    if _hash_message(m) in there["messages"]
                ],
                resolved=there["resolved"],
            )
        lines[line:line] = tc.render()
    # Ones that aren't threads aren't in the document
    return re.sub(
        r"<!--(?!\s*COMMENT\b).*?-->", "", "\n".join(lines), flags=re.S
    )


def _place_threads(
    out: Merged,
    base: Parsed,
    ours: Parsed,
    theirs: Parsed,
    comments: bool,
) -> Merged:
    """Put both versions' comment threads in a merged file, above what
    they're about.
    """
    merged = parse(out.text)
    if not ours.threads and not (comments and theirs.threads):
        return out

    def place(parsed: Parsed) -> Callable[[int], int]:
        """Where a thread above a line of one version goes in the merged."""
        where = {
            i: j
            for i, j in align(parsed.units, merged.units)
            if i is not None and j is not None
        }

        def get_line(line: int) -> int:
            for i, unit in enumerate(parsed.units):
                if unit.end > line and i in where:
                    j = where[i]
                    unit = merged.units[j]
                    start = unit.start
                    # Above the whole table or list
                    if unit.kind in ("row", "li"):
                        while start and merged.lines[start - 1].strip():
                            start -= 1
                            if "-->" in merged.lines[start]:
                                return start + 1
                    return start
            return len(merged.lines)

        return get_line

    base_threads = {tc.id: tc for _, tc in base.threads if tc.id}
    our_threads = {tc.id: tc for _, tc in ours.threads if tc.id}
    placed: list[tuple[int, TexComment]] = []
    their_ids = set()
    if comments:
        get_line = place(theirs)
        for line, tc in theirs.threads:
            their_ids.add(tc.id)
            tid = tc.id or ""
            mine, old = our_threads.get(tid), base_threads.get(tid)
            if mine is not None:
                known = _get_messages(old if old is not None else tc)
                new = [
                    e
                    for e, m in zip(mine.entries, _get_messages(mine))
                    if m not in known and m not in _get_messages(tc)
                ]
                resolved = tc.resolved
                if old is None:
                    # Which came first isn't known
                    resolved = mine.resolved or tc.resolved
                elif mine.resolved != old.resolved:
                    resolved = mine.resolved
                out.n_unsent_comments += bool(new) or resolved != tc.resolved
                tc = replace(
                    tc,
                    entries=tc.entries + new,
                    resolved=resolved,
                    issue=mine.issue or tc.issue,
                    attrs={**mine.attrs, **tc.attrs},
                )
            placed.append((get_line(line), tc))
    get_line = place(ours)
    for line, tc in ours.threads:
        if comments and tc.id in their_ids:
            continue
        old = base_threads.get(tc.id or "")
        # One removed from the document, unless there's something new in it
        if comments and old is not None:
            if _get_messages(old) == _get_messages(tc):
                # Could be all that was left of it
                out.warnings.append(
                    "A comment that's no longer in the document, or was "
                    "resolved there after the text it was on was removed, "
                    f"was taken out of the file ({describe_thread(tc)})"
                )
                continue
        out.n_unsent_comments += 1
        placed.append((get_line(line), tc))
    lines = merged.lines
    for line, tc in sorted(
        reversed(placed), key=lambda item: item[0], reverse=True
    ):
        lines[line:line] = tc.render()
    out.text = "\n".join(lines)
    return out


def is_same_text(a: str, b: str) -> bool:
    """Whether two versions say the same, however they're written, apart
    from comments.
    """
    return [u.key for u in parse(a).units] == [u.key for u in parse(b).units]


def _describe_unit(unit: Unit, with_images: bool = True) -> str:
    return json.dumps(
        [
            unit.kind,
            unit.level,
            unit.ordered,
            unit.quote,
            [
                [
                    [
                        c.text,
                        sorted(c.styles),
                        c.link,
                        c.image if with_images else None,
                    ]
                    for c in cell
                ]
                for cell in unit.cells
            ],
        ]
    )


def get_digest(text: str) -> str:
    """A hash of what a file says, the same however it's written, apart from
    its comments.
    """
    units = [_describe_unit(u) for u in parse(text).units]
    return hashlib.sha256("\n".join(units).encode()).hexdigest()


def count_units(text: str, with_images: bool = True) -> Counter[str]:
    """How many of each paragraph, list item, etc. a file has, taking images
    to all be the same one without ``with_images``.
    """
    return Counter(_describe_unit(u, with_images) for u in parse(text).units)


def was_applied(
    before: str, after: str, now: str, resent: Collection[str] = ()
) -> bool:
    """Whether edits to a document that were to take its export from one
    version to another are in what it is now, though it may have been edited
    since. All of them are or none are.

    Images are named by their data in ``before`` and ``now``, and ``resent``
    are those that were to be put in place of what they were. If it can't be
    told, they're taken not to be, since they'd then be made twice rather
    than lost.
    """
    old, new, current = (count_units(t, False) for t in (before, after, now))
    added, removed = new - old, old - new
    if added:
        return bool(added & (current - old))
    if removed:
        return not removed & (current - new)
    return bool(resent) and get_images(before) != get_images(now)


# ---- Images ----


def take_images(markdown: str) -> tuple[str, dict[str, ExportedImage]]:
    """Take the images an export has as data out of it, leaving each named by
    a hash, and return them by that name.
    """
    images: dict[str, ExportedImage] = {}
    names: dict[str, str] = {}
    for m in _IMAGE_DEF_RE.finditer(markdown):
        image = ExportedImage(m["type"], base64.b64decode(m["data"]))
        name = names[m["label"]] = IMAGE_DATA_PREFIX + image.digest
        images[name] = image
    if not names:
        return markdown, images
    markdown = _IMAGE_DEF_RE.sub("", markdown)
    markdown = re.sub(
        r"(!\[(?:\\.|[^\]\\])*\])\[([^\]]+)\]",
        lambda m: f"{m[1]}({names[m[2]]})" if m[2] in names else str(m[0]),
        markdown,
    )
    # Which they were at the end of
    return markdown.rstrip() + "\n", images


def get_images(markdown: str) -> list[str]:
    """The images a Markdown file shows, in order, by path relative to it."""
    return [name for u in parse(markdown).units for name in u.images]


def get_image_widths(markdown: str) -> dict[str, float]:
    """How wide a file says images are, in points, by path relative to it."""
    widths = {}
    for m in _HTML_IMAGE_RE.finditer(markdown):
        # In pixels, unless it's, e.g., a percentage
        width = re.search(
            r"\bwidth\s*=\s*[\"']?(\d+(?:\.\d+)?)(?:px)?(?=[\"'\s/>])", m[0]
        )
        if width and float(width[1]):
            widths[_get_image_name(m["src"])] = float(width[1]) * 0.75
    return widths


def _write_images_like(markdown: str, other: str) -> str:
    """Write each image as another version of the file does, if it has it."""
    written: dict[str, str] = {}
    for regex in (_IMAGE_RE, _HTML_IMAGE_RE):
        for m in regex.finditer(other):
            src = m["src"] or m["quoted"]
            written.setdefault(_get_image_name(src), m[0])
    return _IMAGE_RE.sub(
        lambda m: written.get(_get_image_name(m["src"] or m["quoted"]), m[0]),
        markdown,
    )


def rename_images(markdown: str, names: Mapping[str, str]) -> str:
    """Give images other paths, by the ones they have, relative to the
    file.
    """

    def rename(m: re.Match) -> str:
        group = "quoted" if m.groupdict().get("quoted") else "src"
        name = names.get(_get_image_name(m[group]))
        if name is None:
            return str(m[0])
        start, end = (at - m.start() for at in m.span(group))
        if group == "src" and re.search(r"[\s()]", name):
            name = f"<{name}>"
        return f"{m[0][:start]}{name}{m[0][end:]}"

    for regex in (_IMAGE_RE, _HTML_IMAGE_RE):
        markdown = regex.sub(rename, markdown)
    return markdown


def name_images(markdown: str, names: Sequence[str]) -> str:
    """Name each of an export's images, in order, once its data is taken
    out.
    """
    left = iter(names)

    def get_link(m: re.Match) -> str:
        name = next(left, None)
        if name is None:
            return str(m[0])
        # Only one that would otherwise end the link early needs these
        return str(m[1]) + (
            f"(<{name}>)" if re.search(r"[\s()]", name) else f"({name})"
        )

    return re.sub(
        rf"(!\[(?:\\.|[^\]\\])*\])\({re.escape(IMAGE_DATA_PREFIX)}\w+\)",
        get_link,
        markdown,
    )


def match_images(
    markdown: str, base: str, known: Mapping[str, Collection[str]]
) -> list[tuple[str | None, bool]]:
    """Which of its file's images each of an export's is, in order, once its
    data is taken out, and whether it was the same when they last matched.

    ``base`` is what they both said then, and ``known`` what each image in
    it was named in the export. One that's different but in the same place
    is a new version of it, and one that isn't in place of any is None.
    """
    exported = get_images(markdown)
    # The same image can be in several files, which are then in order
    left = get_images(base)
    names: list[str | None] = []
    for digest in exported:
        same = [name for name in known if digest in known[name]]
        name = next((n for n in left if n in same), None)
        if name is not None:
            left.remove(name)
        names.append(name or (same[0] if same else None))
    out = [(name, name is not None) for name in names]
    if all(names):
        return out
    old = parse(base).units
    new = parse(
        name_images(markdown, [n or d for n, d in zip(names, exported)])
    ).units
    # Where each of a unit's is among all of them
    starts = [0]
    for unit in new:
        starts.append(starts[-1] + len(unit.images))
    for i, j in align(old, new):
        if i is None or j is None:
            continue
        gone = list(old[i].images)
        added = []
        for n in range(starts[j], starts[j + 1]):
            name = names[n]
            if name is None:
                added.append(n)
            elif name in gone:
                gone.remove(name)
        for n, name in zip(added, gone):
            out[n] = (name, False)
    return out


# ---- Editing the document ----


@dataclass
class _Paragraph:
    """A document's paragraph, with where each character is."""

    start: int
    end: int
    # UTF-16 positions, as the Docs API counts them
    chars: list[tuple[str, int]]
    named_style: str
    has_bullet: bool
    has_suggestions: bool
    # Each image's ID, by where it is
    images: dict[int, str]
    # How nested it is in its list, if it's in one
    level: int = 0
    # In points, if it has its own rather than its named style's
    space_above: float | None = None
    space_below: float | None = None

    @property
    def is_blank(self) -> bool:
        return all(c.isspace() for c, _ in self.chars)


@dataclass
class _Item:
    """A paragraph outside a table, or a table's row."""

    cells: list[list[_Paragraph]]
    start: int
    end: int
    # The table's place in the document, and the row's in it
    table: tuple[int, int] | None = None
    row: int = 0
    n_rows: int = 0
    is_merged: bool = False
    # Whether it shares a cell with another row
    is_spanned: bool = False
    # Whether the newline that ends it can't be deleted
    is_last: bool = False
    # The paragraph right before, if one is
    previous: _Paragraph | None = None

    @property
    def paragraphs(self) -> list[_Paragraph]:
        return [p for cell in self.cells for p in cell]

    @property
    def has_suggestions(self) -> bool:
        return any(p.has_suggestions for p in self.paragraphs)

    @property
    def visible(self) -> str:
        """What it shows, without spaces."""
        return _to_visible(
            "".join(c for p in self.paragraphs for c, _ in p.chars)
        )


def _utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _to_key(text: str) -> str:
    """Only what the document and its export both have, i.e., not markup,
    escapes, or spacing.
    """
    return re.sub(rf"(?!{IMAGE_CHAR})[\W_]", "", text)


def _to_visible(text: str) -> str:
    return re.sub(rf"[\s\u200b{OTHER_CHAR}]", "", text)


def _is_rule(unit: Unit) -> bool:
    return unit.kind == "fixed" and bool(
        re.fullmatch(r"([-*_])(\s*\1){2,}", unit.text)
    )


def _read_items(document: dict) -> list[_Item]:
    def has_suggestion(value: Any) -> bool:
        if isinstance(value, dict):
            return any(
                (k.startswith("suggested") and bool(v)) or has_suggestion(v)
                for k, v in value.items()
            )
        if isinstance(value, list):
            return any(has_suggestion(v) for v in value)
        return False

    def read_paragraph(element: dict) -> _Paragraph:
        paragraph = element["paragraph"]
        chars: list[tuple[str, int]] = []
        images: dict[int, str] = {}
        for e in paragraph.get("elements", []):
            at = e.get("startIndex", 0)
            if "textRun" in e:
                for c in e["textRun"].get("content", ""):
                    chars.append((c, at))
                    at += _utf16_len(c)
            elif "inlineObjectElement" in e:
                chars.append((IMAGE_CHAR, at))
                images[at] = e["inlineObjectElement"].get("inlineObjectId", "")
            else:
                is_rule = "horizontalRule" in e
                chars.append((RULE_CHAR if is_rule else OTHER_CHAR, at))
        style = paragraph.get("paragraphStyle", {})
        above, below = [
            style[name].get("magnitude", 0) if name in style else None
            for name in ("spaceAbove", "spaceBelow")
        ]
        return _Paragraph(
            start=element.get("startIndex", 0),
            end=element["endIndex"],
            chars=chars,
            named_style=style.get("namedStyleType", "NORMAL_TEXT"),
            has_bullet="bullet" in paragraph,
            has_suggestions=has_suggestion(paragraph),
            images=images,
            level=paragraph.get("bullet", {}).get("nestingLevel", 0),
            space_above=above,
            space_below=below,
        )

    items: list[_Item] = []
    content = document.get("body", {}).get("content", [])
    for n, element in enumerate(content):
        following = content[n + 1] if n + 1 < len(content) else {}
        if "paragraph" in element:
            p = read_paragraph(element)
            follows = n > 0 and "paragraph" in content[n - 1]
            items.append(
                _Item(
                    [[p]],
                    p.start,
                    p.end,
                    is_last="paragraph" not in following,
                    previous=items[-1].cells[0][0] if follows else None,
                )
            )
        elif "table" in element:
            rows = element["table"].get("tableRows", [])
            # Those with a cell that's also in another
            spanned = {
                n
                for r, row in enumerate(rows)
                for cell in row.get("tableCells", [])
                if (span := cell.get("tableCellStyle", {}).get("rowSpan", 1))
                > 1
                for n in range(r, r + span)
            }
            for r, row in enumerate(rows):
                cells = row.get("tableCells", [])
                items.append(
                    _Item(
                        [
                            [
                                read_paragraph(e)
                                for e in cell.get("content", [])
                                if "paragraph" in e
                            ]
                            for cell in cells
                        ],
                        row["startIndex"],
                        row["endIndex"],
                        table=(element["startIndex"], element["endIndex"]),
                        row=r,
                        n_rows=len(rows),
                        is_merged=any(
                            cell.get("tableCellStyle", {}).get(span, 1) != 1
                            for cell in cells
                            for span in ("rowSpan", "columnSpan")
                        ),
                        is_spanned=r in spanned,
                    )
                )
    return items


def _match_items(units: list[Unit], items: list[_Item]) -> dict[int, _Item]:
    """Each unit's place in the document.

    Paragraphs with no space between them are exported as one with line
    breaks, so those are put together in ``items``.
    """

    def get_item_key(item: _Item) -> tuple:
        # Only symbols, e.g., an arrow, are told apart by what they are
        return (
            item.table is not None,
            _to_key(item.visible) or item.visible,
        )

    def get_unit_key(unit: Unit) -> tuple:
        if _is_rule(unit):
            return (False, RULE_CHAR)
        return (
            unit.kind == "row",
            _to_key(unit.text) or _to_visible(unit.text),
        )

    # Blank paragraphs aren't exported, nor are, e.g., page breaks
    kept = [it for it in items if it.table is not None or it.visible]
    matcher = difflib.SequenceMatcher(
        None,
        [get_unit_key(u) for u in units],
        [get_item_key(item) for item in kept],
        autojunk=False,
    )
    places: dict[int, _Item] = {}
    at, kept_at = 0, 0
    # The last block is empty, and at the end
    for block in matcher.get_matching_blocks():
        for i in range(at, block.a):
            for first in range(kept_at, block.b):
                item = _join_items(units[i], kept[first : block.b])
                if item is None:
                    continue
                start = next(
                    n for n, it in enumerate(items) if it is kept[first]
                )
                n_joined = len(item.cells[0])
                items[start : start + n_joined] = [item]
                places[i] = item
                kept_at = first + n_joined
                break
        for n in range(block.size):
            places[block.a + n] = kept[block.b + n]
        at, kept_at = block.a + block.size, block.b + block.size
    # Paragraphs with only symbols can be part of one too, but aren't in what
    # it was matched by
    placed = {id(item) for item in places.values()}
    for i, item in sorted(places.items()):
        want = _to_visible(units[i].text)
        if units[i].kind != "p" or item.table or item.visible == want:
            continue
        n = next(n for n, it in enumerate(items) if it is item)
        first, last = n, n + 1

        def can_join(k: int) -> bool:
            return (
                0 <= k < len(items)
                and items[k].table is None
                and id(items[k]) not in placed
                and bool(items[k].visible)
                and not _to_key(items[k].visible)
            )

        def get_visible() -> str:
            return "".join(it.visible for it in items[first:last])

        while want.startswith(get_visible()) and can_join(last):
            last += 1
        while want.endswith(get_visible()) and can_join(first - 1):
            first -= 1
        if get_visible() == want:
            joined = _join(items[first:last])
            items[first:last] = [joined]
            places[i] = joined
    return places


def _join(items: list[_Item]) -> _Item:
    return _Item(
        [[p for it in items for p in it.cells[0]]],
        items[0].start,
        items[-1].end,
        is_last=items[-1].is_last,
        previous=items[0].previous,
    )


def _join_items(unit: Unit, items: list[_Item]) -> _Item | None:
    """Paragraphs in a row, starting with the first, that are one unit."""
    normalize = _to_key if _to_key(unit.text) else _to_visible
    key = normalize(unit.text)
    if unit.kind != "p" or not key:
        return None
    text = ""
    for n, item in enumerate(items):
        if item.table is not None or (n and items[n - 1].end != item.start):
            return None
        text += normalize(item.visible)
        if n and text == key:
            return _join(items[: n + 1])
        if not key.startswith(text):
            return None
    return None


@dataclass
class ImageEditor:
    """Puts the project's images in a document.

    A request names one as the file does, for the hub to give Google a URL
    to copy it from.
    """

    # An image's width and height in points, which raises a ``ValueError`` if
    # Google can't show it
    get_size: Callable[[str], tuple[float, float]] | None = None
    # Those whose files changed since they were sent
    changed: Collection[str] = ()
    # The width and height of those in the document, by ID, in points
    sizes: Mapping[str, Sequence[float]] = field(default_factory=dict)
    text_width: float = MAX_IMAGE_WIDTH

    def _get_size(self, name: str) -> tuple[float, float]:
        if self.get_size is None:
            raise ValueError("images can't be sent to Google Docs from here")
        return self.get_size(name)

    def insert(
        self, at: int, name: str, n_columns: int = 1, width: float = 0
    ) -> dict:
        """Add an image, as wide as given or as it's made to be, if there's
        room.
        """
        natural_width, natural_height = self._get_size(name)
        scale = (width or natural_width) / natural_width
        scale = min(
            scale,
            self.text_width / n_columns / natural_width,
            MAX_IMAGE_HEIGHT / natural_height,
        )
        size = {
            side: {"magnitude": round(length * scale, 2), "unit": "PT"}
            for side, length in [
                ("width", natural_width),
                ("height", natural_height),
            ]
        }
        return {
            "insertInlineImage": {
                "location": {"index": at},
                "uri": name,
                "objectSize": size,
            }
        }

    def update(self, at: int, name: str, image_id: str) -> list[dict]:
        """Replace an image with its file's latest version, as wide as it
        is.
        """
        width, height = self._get_size(name)
        size = self.sizes.get(image_id)
        if not size or not all(size):
            return [_get_delete(at, at + 1), self.insert(at, name)]
        shape = width / height / (size[0] / size[1])
        # This keeps what's attached to it, e.g., comments, but crops it
        if abs(shape - 1) <= IMAGE_SHAPE_TOLERANCE:
            return [
                {
                    "replaceImage": {
                        "imageObjectId": image_id,
                        "uri": name,
                        "imageReplaceMethod": "CENTER_CROP",
                    }
                }
            ]
        return [
            _get_delete(at, at + 1),
            self.insert(at, name, width=size[0]),
        ]


def _get_insert(
    at: int, chars: Sequence[Char], images: ImageEditor, n_columns: int = 1
) -> list[dict]:
    """Insert text, then each image in it where it goes."""
    text = get_text([c for c in chars if c.image is None])
    requests: list[dict] = []
    if text:
        requests.append(
            {"insertText": {"location": {"index": at}, "text": text}}
        )
    for c in chars:
        if c.image is not None:
            requests.append(images.insert(at, c.image, n_columns))
        at += _utf16_len(c.text)
    return requests


def _get_style_request(start: int, end: int, char: Char, fields: str) -> dict:
    style: dict[str, Any] = {
        name: True
        for name in sorted(TEXT_STYLES.values())
        if name in char.styles
    }
    if char.link is not None:
        style["link"] = {"url": char.link}
    if "code" in char.styles:
        style["weightedFontFamily"] = {"fontFamily": CODE_FONT}
    # A field that's named but not set goes back to the paragraph's own
    return {
        "updateTextStyle": {
            "range": {"startIndex": start, "endIndex": end},
            "textStyle": style,
            "fields": fields,
        }
    }


def _get_style_requests(
    chars: Sequence[tuple[Char, int]],
    reset: bool = False,
    beside: Sequence[Char] = (),
    linked: Collection[int] = (),
) -> list[dict]:
    """Style characters at the given places, together where they're alike.

    New text starts out styled as what it's ``beside``. Those at the places
    in ``linked`` already have their links, which are left as they are, since
    one to a heading isn't a URL in the document.
    """
    runs: list[tuple[int, int, Char]] = []
    # The only style that shows on an image is its link
    chars = [(c, at) for c, at in chars if c.image is None or c.link]
    for n, (c, at) in enumerate(chars):
        # A space is styled as what's around it if that's one style
        if c.text == " " and 0 < n < len(chars) - 1:
            before, after = chars[n - 1][0], chars[n + 1][0]
            if (before.styles, before.link) == (after.styles, after.link):
                c = replace(before, text=" ", image=None)
        end = at + _utf16_len(c.text)
        if runs:
            start, last_end, last = runs[-1]
            alike = (last.styles, last.link) == (c.styles, c.link)
            alike = alike and (start in linked) == (at in linked)
            if last_end == at and alike:
                runs[-1] = (start, end, last)
                continue
        runs.append((start := at, end, c))
    is_beside_code = any("code" in c.styles for c in beside)
    requests = []
    for start, end, c in runs:
        fields = "bold,italic,strikethrough"
        if start not in linked:
            fields += ",link"
        # Otherwise the document's font is left as it is
        if is_beside_code or "code" in c.styles:
            fields += ",weightedFontFamily"
        requests.append(
            _get_style_request(start, end, c, "*" if reset else fields)
        )
    return requests


def _edit_text(
    old: list[Char],
    new: list[Char],
    paragraphs: list[_Paragraph],
    images: ImageEditor,
    n_columns: int = 0,
) -> list[dict]:
    """Edit a cell or paragraph's text, changing only the words that did,
    so what's attached to the others, e.g., comments, stays.

    Outside a table, an edit across several paragraphs joins them, since the
    file has them as one. In a table, ``n_columns`` is how many it has.
    """
    where = [
        (c, at)
        for p in paragraphs
        for c, at in p.chars
        if not c.isspace() and c not in "\u200b"
    ]
    visible = [i for i, c in enumerate(old) if c.text != " "]
    if [c for c, _ in where] != [old[i].text for i in visible]:
        raise ValueError(
            "it couldn't be matched with the document, e.g., since it has a "
            "footnote or a smart chip"
        )
    starts = {i: at for i, (_, at) in zip(visible, where)}
    ends = {i: at + _utf16_len(c) for i, (c, at) in zip(visible, where)}
    last = max(ends.values(), default=paragraphs[0].start)

    def get_start(i: int) -> int:
        if i >= len(old):
            return last
        return starts[i] if i in starts else ends[i - 1]

    def get_end(i: int) -> int:
        """Where the character before ``i`` ends."""
        return ends[i - 1] if i - 1 in ends else starts[i]

    def split(chars: list[Char]) -> tuple[list[tuple], list[int]]:
        """Words, and which image each is, if it's one, and where they are."""
        found = list(re.finditer(r"\s+|\w+|[^\w\s]", get_text(chars)))
        return (
            [(m[0], chars[m.start()].image) for m in found],
            [0, *(m.end() for m in found)],
        )

    old_words, old_at = split(old)
    new_words, new_at = split(new)
    image_ids = {at: i for p in paragraphs for at, i in p.images.items()}
    breaks = [p.end - 1 for p in paragraphs[:-1]]
    edits: list[list[dict]] = []
    # Where each character ends up, which link it has there until it's
    # styled, if that's known, and whether it needs to be
    final: list[tuple[Char, int, str | None, bool]] = []
    updates: list[dict] = []
    shift = 0
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(
        None, old_words, new_words, autojunk=False
    ).get_opcodes():
        a, b, c, d = old_at[i1], old_at[i2], new_at[j1], new_at[j2]
        if op == "equal":
            for k in range(b - a):
                was, now = old[a + k], new[c + k]
                if now.text == " ":
                    continue
                final.append(
                    (now, starts[a + k] + shift, was.link, was != now)
                )
                if now.image in images.changed:
                    assert now.image is not None
                    at = starts[a + k]
                    replaced = images.update(
                        at + shift, now.image, image_ids.get(at, "")
                    )
                    if now.link and len(replaced) > 1:
                        at += shift
                        replaced.append(
                            _get_style_request(at, at + 1, now, "link")
                        )
                    updates += replaced
            continue
        start = get_start(a)
        end = get_end(b) if b > a else start
        if n_columns and any(start <= at < end for at in breaks):
            raise ValueError(
                "it's in a table cell with several paragraphs there, and the "
                "edit goes across them"
            )
        text = get_text(new[c:d])
        size = _utf16_len(text)
        requests: list[dict] = []
        if text:
            # After the first character it replaces, if any, so it's in the
            # same comment and has the same formatting
            first = next(
                (
                    _utf16_len(ch)
                    for p in paragraphs
                    for ch, at in p.chars
                    if at == start
                ),
                0,
            )
            at = start + first if end > start else start
            requests += _get_insert(at, new[c:d], images, n_columns or 1)
            if end > at:
                requests.append(_get_delete(at + size, end + size))
            if at > start:
                requests.append(_get_delete(start, at))
            index = start + shift
            # What it's formatted as
            near = old[a] if end > start else old[a - 1] if a else None
            if near is None and old:
                near = old[0]
            for ch in new[c:d]:
                final.append((ch, index, near.link if near else None, True))
                index += _utf16_len(ch.text)
        elif end > start:
            requests.append(_get_delete(start, end))
        edits.append(requests)
        shift += size - (end - start)
    # Giving part of a link another one changes all of it, so it's taken off
    # and each part's put on
    unlinked: list[dict] = []
    relinked: set[int] = set()
    for link, group in itertools.groupby(final, key=lambda f: f[2]):
        parts = [f for f in group if f[0].text != " "]
        if link and len({f[0].link for f in parts}) > 1:
            first, last_at = parts[0][1], parts[-1][1]
            last_at += _utf16_len(parts[-1][0].text)
            unlinked.append(
                _get_style_request(first, last_at, Char(""), "link")
            )
            relinked |= {f[1] for f in parts}
    to_style = [
        (ch, at)
        for ch, at, _, is_changed in final
        if is_changed or at in relinked
    ]
    linked = {
        at
        for ch, at, link, _ in final
        if link and ch.link == link and at not in relinked
    }
    # From the end, so places before stay where they are
    return [
        *(r for e in reversed(edits) for r in e),
        *unlinked,
        *_get_style_requests(to_style, beside=old, linked=linked),
        *updates,
    ]


def _get_delete(start: int, end: int) -> dict:
    return {
        "deleteContentRange": {"range": {"startIndex": start, "endIndex": end}}
    }


def _get_named_style(unit: Unit) -> str:
    return f"HEADING_{unit.level}" if unit.kind == "h" else "NORMAL_TEXT"


def _get_paragraph_style(
    start: int, end: int, unit: Unit, fields: str
) -> dict:
    return {
        "updateParagraphStyle": {
            "range": {"startIndex": start, "endIndex": end},
            "paragraphStyle": {"namedStyleType": _get_named_style(unit)},
            "fields": fields,
        }
    }


def _insert_paragraphs(
    units: list[Unit],
    at: int,
    beside: _Paragraph,
    beside_unit: Unit | None,
    after: bool,
    images: ImageEditor,
    is_removed: bool = False,
) -> tuple[list[dict], list[tuple[int, bool]]]:
    """Insert paragraphs before or after another, which they start out
    formatted as, or, if it was removed or made another kind, as what's now
    in its place.

    Also returns where each ends up, and if it's formatted as that one.
    """
    if is_removed:
        beside_unit = None
    has_bullet = beside.has_bullet or is_removed
    if any(
        u.quote != (beside_unit.quote if beside_unit else 0) for u in units
    ):
        raise ValueError("indented quotes can't be added in Google Docs yet")

    def is_alike(u: Unit) -> bool:
        return (
            beside_unit is not None
            and (u.kind, u.level, u.ordered)
            == (beside_unit.kind, beside_unit.level, beside_unit.ordered)
            and beside.named_style == _get_named_style(u)
        )

    new: list[Char] = []
    for u in units:
        new += (
            [Char("\n"), *u.cells[0]] if after else [*u.cells[0], Char("\n")]
        )
    requests = _get_insert(at, new, images)
    # It'd otherwise be part of the same link
    if beside_unit is None or any(c.link for c in beside_unit.cells[0]):
        end = at + sum(_utf16_len(c.text) for c in new)
        requests.append(_get_style_request(at, end, Char(""), "link"))
    places = []
    at += 1 if after else 0
    for u in units:
        start = at
        places.append((start, is_alike(u)))
        chars = []
        for c in u.cells[0]:
            chars.append((c, at))
            at += _utf16_len(c.text)
        at += 1
        if not is_alike(u):
            fields = "namedStyleType"
            if has_bullet:
                requests.append(_get_bullet_removal(start, at))
                fields += ",indentStart,indentFirstLine"
            requests.append(_get_paragraph_style(start, at, u, fields))
        # After, since giving a paragraph the style it already has clears its
        # text's
        requests += _get_style_requests(
            chars,
            reset=not is_alike(u),
            beside=beside_unit.cells[0] if beside_unit else (),
        )
    return requests, places


def _get_bullet_removal(start: int, end: int) -> dict:
    return {
        "deleteParagraphBullets": {
            "range": {"startIndex": start, "endIndex": end}
        }
    }


def _get_space(at: int, name: str) -> dict:
    """Add space above or below the paragraph at the given place."""
    return {
        "updateParagraphStyle": {
            "range": {"startIndex": at, "endIndex": at + 1},
            "paragraphStyle": {name: PARAGRAPH_SPACE},
            "fields": name,
        }
    }


def _get_list_requests(items: list[_Laid]) -> list[dict]:
    """Make paragraphs in a row items of one kind of list, nested as they
    should be, leaving their text where it is.

    Google nests them by the tabs they start with, relative to the least
    nested of them and to the item above them if it's the same kind, whose
    list they join. That one can't be nested, so theirs is only their tabs,
    as long as one of them isn't nested.
    """
    requests = []
    start, end = items[0].start, items[-1].start + 1
    for item in reversed(items):
        if item.level:
            requests.append(
                {
                    "insertText": {
                        "location": {"index": item.start},
                        "text": "\t" * item.level,
                    }
                }
            )
            end += item.level
    # One that isn't, which is taken out after
    needs_top = all(item.level for item in items)
    if needs_top:
        requests.append(
            {"insertText": {"location": {"index": start}, "text": "-\n"}}
        )
        end += 2
    where = {"startIndex": start, "endIndex": end}
    requests += [
        _get_bullet_removal(start, end),
        {
            "updateParagraphStyle": {
                "range": where,
                "paragraphStyle": {},
                "fields": "indentStart,indentFirstLine",
            }
        },
        {
            "createParagraphBullets": {
                "range": where,
                "bulletPreset": BULLET_PRESETS[bool(items[-1].ordered)],
            }
        },
    ]
    if needs_top:
        requests.append(_get_delete(start, start + 2))
    return requests


def _get_shift(requests: list[dict]) -> int:
    """How much longer edits to text make a document."""
    shift = 0
    for r in requests:
        if "insertText" in r:
            shift += _utf16_len(r["insertText"]["text"])
        elif "insertInlineImage" in r:
            shift += 1
        elif "deleteContentRange" in r:
            where = r["deleteContentRange"]["range"]
            shift -= where["endIndex"] - where["startIndex"]
    return shift


@dataclass
class _Laid:
    """A paragraph, or a table's row, as it'll be in the edited document."""

    # Where it starts
    start: int
    # Whether it's exported as part of the one before it without any space
    is_plain: bool = False
    above: float | None = None
    below: float | None = None
    is_item: bool = False
    level: int = 0
    # None if it isn't known
    ordered: bool | None = None
    # Whether it has to be put in a list, or nested differently in one
    is_relisted: bool = False
    # Where it was, if it isn't new
    item: _Item | None = None


def get_requests(
    document: dict,
    remote: str,
    merged: str,
    images: ImageEditor | None = None,
) -> list[dict]:
    """The Google Docs API requests that change a document from what its
    export says, with its images named as the file does, to what a merged
    file does.

    They run in order. Edits to text go from the end of the document to the
    start, so each finds the places it names where the document given has
    them, and then lists and the space between paragraphs are set.
    """
    theirs, ours = parse(remote), parse(merged)
    pairs = align(theirs.units, ours.units)
    images = images or ImageEditor()

    def is_edited(old: Unit, new: Unit) -> bool:
        assert images is not None
        return old.key != new.key or any(
            name in images.changed for name in new.images
        )

    if all(
        i is not None
        and j is not None
        and not is_edited(theirs.units[i], ours.units[j])
        for i, j in pairs
    ):
        return []
    items = _read_items(document)
    places = _match_items(theirs.units, items)
    problems: list[str] = []
    # Each with where it starts, and which goes first of those that start in
    # the same place: what changes something there, then adds paragraphs
    # above it, then adds rows to the table above that. Rows make the
    # document longer or shorter by the last number.
    edits: list[tuple[int, int, list[dict], int]] = []
    # Where threads were taken out, for lines to be the file's
    n_above = [(at, tc.nlines) for at, tc in ours.threads]

    def report(unit: Unit, problem: object, where: str = "") -> None:
        line = unit.start + 1
        if where != REMOTE_LABEL:
            line += sum(n for at, n in n_above if at <= unit.start)
        text = " | ".join(
            "".join(c.image or c.text for c in cell) for cell in unit.cells
        )
        text = text if len(text) <= 60 else text[:57] + "..."
        label = "removed" if where == REMOTE_LABEL else f"line {line}"
        problems.append(f"{label} ({text}): {problem}")

    def get_place(i: int) -> _Item:
        if i not in places:
            # Google exports a paragraph split with line breaks (Shift+Enter)
            # as several, which aren't each one of the document's
            key = _to_key(theirs.units[i].text)
            placed = {id(it) for it in places.values()}
            for item in items:
                if id(item) in placed:
                    continue
                for p in item.paragraphs:
                    text = "".join(c for c, _ in p.chars)
                    if not (key and "\x0b" in text):
                        continue
                    parts = (
                        *re.split(r"\x0b\s*\x0b+", text),
                        *re.split(r"\x0b+", text),
                    )
                    if any(_to_key(part) == key for part in parts):
                        raise ValueError(
                            "it's part of a paragraph split with line breaks "
                            "(Shift+Enter) in Google Docs; replace them with "
                            "paragraph breaks (Enter) there first"
                        )
            raise ValueError("it couldn't be found in the document")
        if places[i].has_suggestions:
            raise ValueError(
                "it has suggestions waiting in Google Docs; accept or reject "
                "them first"
            )
        return places[i]

    footnotes = set(_FOOTNOTE_RE.findall("\n".join(theirs.lines)))

    def check_new(unit: Unit, old: Unit | None = None) -> None:
        """Refuse what a document would only show the Markdown of."""
        chars = [c for cell in unit.cells for c in cell]
        html = get_text([c for c in chars if "html" in c.styles])
        if html and (old is None or html not in old.text):
            raise ValueError(f"HTML ({html}) can't be shown in Google Docs")
        if set(_FOOTNOTE_RE.findall(ours.get_raw(unit))) - footnotes:
            raise ValueError("footnotes can't be added in Google Docs yet")
        if unit.kind == "li" and re.match(r"\[[ xX]\] ", unit.text):
            if old is None or not re.match(r"\[[ xX]\] ", old.text):
                raise ValueError(
                    "checklist items can't be added in Google Docs yet"
                )
        # Google leaves these out, which would put what's after them off
        if re.search("[\ue000-\uf8ff\x00-\x08\x0c-\x1f]", unit.text):
            raise ValueError("it has a character Google Docs can't show")

    def change(old: Unit, new: Unit, item: _Item) -> list[dict]:
        check_new(new, old)
        if "fixed" in (old.kind, new.kind):
            raise ValueError(
                "code, HTML, and horizontal lines can't be changed in Google "
                "Docs yet"
            )
        if old.quote != new.quote:
            raise ValueError(
                "indented quotes can't be changed in Google Docs yet"
            )
        if len(old.cells) != len(new.cells):
            raise ValueError(
                "a table's columns can't be changed in Google Docs yet"
            )
        if len(item.cells) < len(new.cells):
            raise ValueError("its table has merged cells in the document")
        requests = []
        for was, now, paragraphs in reversed(
            list(zip(old.cells, new.cells, item.cells))
        ):
            if was != now or any(c.image in images.changed for c in now):
                requests += _edit_text(
                    was,
                    now,
                    paragraphs,
                    images,
                    n_columns=len(item.cells) if item.table else 0,
                )
        if (old.kind, old.level, old.ordered) == (
            new.kind,
            new.level,
            new.ordered,
        ):
            return requests
        if len(item.paragraphs) > 1:
            raise ValueError(
                "it's several paragraphs in the document, which can't be "
                "made a heading or list item together"
            )
        p = item.cells[0][0]
        styles = []
        # After its text's edited, and any part of a paragraph is enough
        start, end = p.start, p.start + 1
        if new.kind == "li":
            # Tabs would nest it once it's made an item
            text = "".join(c for c, _ in p.chars)
            n_tabs = len(text) - len(text.lstrip("\t"))
            if n_tabs:
                styles.append(_get_delete(start, start + n_tabs))
        # Only if it's different, since setting it to what it is clears the
        # text's style
        fields = []
        if p.named_style != _get_named_style(new):
            fields.append("namedStyleType")
        if old.kind == "li" and new.kind != "li":
            styles.append(_get_bullet_removal(start, end))
            fields += ["indentStart", "indentFirstLine"]
        if fields:
            styles.append(
                _get_paragraph_style(start, end, new, ",".join(fields))
            )
        return requests + styles

    def remove(item: _Item, unit: Unit) -> list[dict]:
        if item.table is not None:
            # All of the rows a cell is in would be
            if item.is_spanned:
                raise ValueError("it has a cell merged with another row's")
            return [
                {
                    "deleteTableRow": {
                        "tableCellLocation": {
                            "tableStartLocation": {"index": item.table[0]},
                            "rowIndex": item.row,
                            "columnIndex": 0,
                        }
                    }
                }
            ]
        if item.visible != _to_visible(unit.text):
            raise ValueError("it couldn't be matched with the document")
        if not item.is_last:
            return [_get_delete(item.start, item.end)]
        # A document, or what's before a table, always ends with a newline
        if item.previous is not None:
            return [_get_delete(item.start - 1, item.end - 1)]
        return [_get_delete(item.start, item.end - 1)]

    def insert_rows(
        rows: list[Unit], item: _Item, below: bool = True
    ) -> list[dict]:
        if item.is_spanned:
            raise ValueError(
                "rows can't be added beside one with a cell merged with "
                "another row's"
            )
        if item.is_merged or any(
            len(u.cells) != len(item.cells) for u in rows
        ):
            raise ValueError(
                "rows with a different number of cells can't be added in "
                "Google Docs yet"
            )
        assert item.table is not None
        requests: list[dict] = []
        # Each goes right beside the same row, so what's furthest goes first,
        # and one put above it moves it down
        start = item.end if below else item.start
        for u in reversed(rows):
            requests.append(
                {
                    "insertTableRow": {
                        "tableCellLocation": {
                            "tableStartLocation": {"index": item.table[0]},
                            "rowIndex": item.row,
                            "columnIndex": 0,
                        },
                        "insertBelow": below,
                    }
                }
            )
            for n, cell in reversed(list(enumerate(u.cells))):
                if not cell:
                    continue
                # A row, and each empty cell and its paragraph, take one
                at = start + 2 + 2 * n
                requests += _get_insert(at, cell, images, len(u.cells))
                chars = []
                for c in cell:
                    chars.append((c, at))
                    at += _utf16_len(c.text)
                requests += _get_style_requests(chars)
        return requests

    def insert(
        new: list[Unit],
        i: int | None,
        before: Unit | None,
        next_i: int | None,
        after: Unit | None,
    ) -> None:
        """Insert units between two of the document's, either of which may
        be its edge.
        """
        if any(u.kind == "fixed" for u in new):
            raise ValueError(
                "code, HTML, and horizontal lines can't be added in Google "
                "Docs yet"
            )
        for u in new:
            check_new(u)
        rows = []
        while new and new[0].kind == "row":
            if before is None or before.table != new[0].table:
                break
            rows.append(new[0])
            new = new[1:]
        # New first rows of a table go above the one after them
        above: list[Unit] = []
        while new and new[-1].kind == "row":
            if after is None or after.table != new[-1].table:
                break
            above.insert(0, new[-1])
            new = new[:-1]
        if any(u.kind == "row" for u in new):
            raise ValueError("new tables can't be added in Google Docs yet")
        item = get_place(i) if i is not None else None
        if rows:
            assert item is not None
            edits.append(
                (
                    item.end,
                    0,
                    insert_rows(rows, item),
                    len(rows) * (1 + 2 * len(item.cells)),
                )
            )
        if above:
            assert next_i is not None
            below = get_place(next_i)
            edits.append(
                (
                    below.start,
                    0,
                    insert_rows(above, below, below=False),
                    len(above) * (1 + 2 * len(below.cells)),
                )
            )
        if not new:
            return
        if item is not None and item.table is None:
            p = item.cells[0][-1]
            assert i is not None
            requests, starts = _insert_paragraphs(
                new, p.end - 1, p, theirs.units[i], after=True, images=images
            )
            edits.append((p.end - 1, 1, requests, 0))
            lay_out(new, item, p, starts, after=True)
            return
        # A paragraph always follows a table
        start = item.table[1] if item is not None and item.table else None
        following = next(
            (
                it
                for it in items
                if it.table is None and (start is None or it.start >= start)
            ),
            None,
        )
        if following is None or (
            start is None and items and items[0] is not following
        ):
            raise ValueError("there's nowhere in the document to add it")
        unit = next(
            (theirs.units[k] for k, it in places.items() if it is following),
            None,
        )
        p = following.cells[0][0]
        requests, starts = _insert_paragraphs(
            new,
            p.start,
            p,
            unit,
            after=False,
            images=images,
            is_removed=any(following is it for it in [*removed, *restyled]),
        )
        edits.append((p.start, 1, requests, 0))
        lay_out(new, following, p, starts, after=False)

    # New paragraphs, by the item they're beside and if they're after it
    laid: dict[tuple[int, bool], list[_Laid]] = {}
    added_at: dict[tuple[int, bool], int] = {}

    def lay_out(
        new: list[Unit],
        item: _Item,
        p: _Paragraph,
        starts: list[tuple[int, bool]],
        after: bool,
    ) -> None:
        added_at[id(item), after] = p.end - 1 if after else p.start
        laid[id(item), after] = [
            _Laid(
                start,
                u.kind == "p",
                p.space_above if is_alike else None,
                p.space_below if is_alike else None,
                u.kind == "li",
                u.level,
                u.ordered,
                is_relisted=u.kind == "li" and not is_alike,
            )
            for u, (start, is_alike) in zip(new, starts)
        ]

    def is_plain(p: _Paragraph) -> bool:
        return (
            not p.is_blank
            and not p.has_bullet
            and not p.named_style.startswith(("HEADING", "TITLE"))
        )

    def get_shift(at: int, includes_added: bool = False) -> int:
        """How far edits move what was at a place in the document."""
        return sum(
            _get_shift(requests) + n
            for start, order, requests, n in edits
            if start < at
            # Rows added to the end of the table above
            or (start, order) == (at, 0)
            or (includes_added and (start, order) == (at, 1))
        )

    def get_layout() -> list[_Laid]:
        """The edited document's paragraphs."""
        units = {
            id(places[i]): (theirs.units[i], ours.units[j])
            for i, j in pairs
            if i is not None and j is not None and i in places
        }
        layout: list[_Laid] = []

        def add_new(item: _Item, after: bool) -> None:
            key = (id(item), after)
            if key in laid:
                shift = get_shift(added_at[key])
                layout.extend(
                    replace(p, start=p.start + shift) for p in laid[key]
                )

        for item in items:
            add_new(item, after=False)
            if not any(item is it for it in removed):
                out = _Laid(
                    item.start + get_shift(item.start, includes_added=True),
                    item=item,
                )
                layout.append(out)
                if item.table is None:
                    first, last = item.cells[0][0], item.cells[0][-1]
                    out.is_plain = is_plain(first)
                    out.above, out.below = first.space_above, last.space_below
                    out.is_item, out.level = first.has_bullet, first.level
                if item.table is None and id(item) in units:
                    old, new = units[id(item)]
                    out.is_plain = new.kind == "p"
                    out.is_item = new.kind == "li"
                    if out.is_item:
                        out.ordered = new.ordered
                        if (old.kind, old.level, old.ordered) != (
                            new.kind,
                            new.level,
                            new.ordered,
                        ):
                            out.level = new.level
                            out.is_relisted = True
            add_new(item, after=True)
        return layout

    def get_lists(layout: list[_Laid]) -> list[dict]:
        """Put new and changed list items in their lists."""
        requests: list[dict] = []
        done = 0
        for n, last in enumerate(layout):
            if not last.is_relisted or n < done:
                continue
            first = done = n
            while (
                done < len(layout)
                and layout[done].is_relisted
                and layout[done].ordered == last.ordered
            ):
                done += 1
            # Those above are put in again with them, up to one that isn't
            # nested
            while (
                first
                and layout[first - 1].is_item
                and layout[first - 1].level
                and layout[first - 1].ordered in (last.ordered, None)
            ):
                first -= 1
            requests += _get_list_requests(layout[first:done])
        return requests

    def get_spaces(layout: list[_Laid]) -> list[dict]:
        """Keep paragraphs that'd be exported as one apart."""
        matched = {id(it) for it in places.values()}
        beside = [
            (a, b)
            for a, b in zip(items, items[1:])
            if a.table is None
            and b.table is None
            and is_plain(a.cells[0][-1])
            and is_plain(b.cells[0][0])
        ]
        # The document's own style isn't known, but these show it has space
        if any(
            id(a) in matched
            and id(b) in matched
            and a.cells[0][-1].space_below is None
            and b.cells[0][0].space_above is None
            for a, b in beside
        ):
            return []
        were_beside = {(id(a), id(b)) for a, b in beside}
        requests = []
        for a, b in zip(layout, layout[1:]):
            if (
                not (a.is_plain and b.is_plain)
                or a.below
                or b.above
                or (id(a.item), id(b.item)) in were_beside
            ):
                continue
            # What was there already is left as it is if it can be
            if b.item is not None and a.item is None:
                requests.append(_get_space(a.start, "spaceBelow"))
            else:
                requests.append(_get_space(b.start, "spaceAbove"))
        return requests

    # Tables to delete whole, since one can't be left with no rows
    removed = [places[i] for i, j in pairs if j is None and i in places]
    # Those that'll be another kind by the time anything's put above them
    restyled = [
        places[i]
        for i, j in pairs
        if i in places and j is not None
        if (u := theirs.units[i]) and (v := ours.units[j])
        if (u.kind, u.level, u.ordered) != (v.kind, v.level, v.ordered)
    ]
    # Once what's after one is removed, it's what's last
    for item, following in reversed(list(zip(items, items[1:]))):
        if (
            item.table is None
            and following.is_last
            and any(following is it for it in removed)
        ):
            item.is_last = True
    whole = {
        item.table
        for item in removed
        if item.table is not None
        and sum(it.table == item.table for it in removed) == item.n_rows
    }
    previous: int | None = None
    previous_unit: Unit | None = None
    added: list[Unit] = []

    def flush(i: int | None = None, unit: Unit | None = None) -> None:
        if not added:
            return
        try:
            insert(list(added), previous, previous_unit, i, unit)
        except ValueError as e:
            report(added[0], e)
        added.clear()

    for i, j in pairs:
        if i is None:
            assert j is not None
            added.append(ours.units[j])
            continue
        old = theirs.units[i]
        if j is None:
            try:
                if old.kind == "fixed":
                    raise ValueError(
                        "code, HTML, and horizontal lines can't be removed "
                        "in Google Docs yet"
                    )
                item = get_place(i)
                if item.table in whole:
                    assert item.table is not None
                    if item.row == 0:
                        edits.append(
                            (item.table[0], 2, [_get_delete(*item.table)], 0)
                        )
                else:
                    is_row = item.table is not None
                    edits.append(
                        (
                            item.start,
                            2,
                            remove(item, old),
                            item.start - item.end if is_row else 0,
                        )
                    )
            except ValueError as e:
                report(old, e, REMOTE_LABEL)
            continue
        new = ours.units[j]
        flush(i, new)
        previous, previous_unit = i, new
        if is_edited(old, new):
            try:
                item = get_place(i)
                edits.append((item.start, 2, change(old, new, item), 0))
            except ValueError as e:
                report(new, e)
    flush()
    if problems:
        raise UnsupportedEdit(problems)
    edits.sort(key=lambda e: (e[0], e[1]), reverse=True)
    # Last, in the edited document, none of which move its text
    layout = get_layout()
    return [
        *(r for _, _, requests, _ in edits for r in requests),
        *get_lists(layout),
        *get_spaces(layout),
    ]
