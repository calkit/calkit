"""Matching a Markdown file with a Google Docs document, both ways.

Google exports a document to Markdown but can't take an edited one back
without replacing the whole document, which would lose, e.g., its comments
and formatting. So a file is merged with the document's export here, and
only what changed is turned into edits of the document.

A file is read as units, i.e., paragraphs, headings, list items, and table
rows, compared by what they say rather than how they're written, so, e.g.,
a formatter wrapping lines or changing a list's markers isn't an edit.
"""

from __future__ import annotations

import difflib
import hashlib
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, TypeVar

if TYPE_CHECKING:
    from calkit.latex import TexComment

T = TypeVar("T")

# What stands in for an image in a unit's text
IMAGE_CHAR = "\ufffc"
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

_VALUE_RE = re.compile(
    r"(?P<open><!--\s*(?:ckvalue|ckrefval|calkit value)\b.*?-->)"
    r"(?P<value>.*?)"
    r"(?P<close><!--\s*/\s*(?:ckvalue|ckrefval|calkit value)\s*-->)",
    flags=re.S,
)
_IMAGE_DEF_RE = re.compile(r"^\[(?P<label>[^\]]+)\]:\s*<?data:")


class UnsupportedEdit(ValueError):
    """Edits that can't be made in the document, one message for each."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("\n".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class Char:
    """A character of a unit's text and how it's styled."""

    text: str
    styles: frozenset[str] = frozenset()
    link: str | None = None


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
    def key(self) -> tuple:
        return (
            self.kind,
            self.level,
            self.ordered,
            self.quote,
            tuple(tuple(c) for c in self.cells),
        )

    @property
    def text(self) -> str:
        return " | ".join(get_text(c) for c in self.cells)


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


def get_text(chars: Sequence[Char]) -> str:
    return "".join(c.text for c in chars)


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
            src = str(t.attrGet("src") or "")
            digest = src.removeprefix("data:sha256,")
            if digest == src:
                digest = hashlib.sha256(src.encode()).hexdigest()
            out.append(Char(IMAGE_CHAR, frozenset({f"image:{digest}"})))
        elif t.type == "html_inline":
            if re.fullmatch(r"<br\s*/?>", t.content):
                add(" ")
            elif not t.content.startswith("<!--"):
                add(t.content)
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
    # A document's images are data, which this would otherwise not link to
    md.validateLink = lambda url: True  # type: ignore[method-assign]
    md.normalizeLink = lambda url: url  # type: ignore[method-assign]
    units: list[Unit] = []
    lists: list[bool] = []
    # Where an item starts, for the first paragraph in it to be the item
    item_starts: list[int | None] = []
    quote = 0
    heading = 0
    n_tables = 0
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
        elif t.type == "tr_open" and t.map:
            row = Unit("row", t.map[0], t.map[1], table=n_tables, quote=quote)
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
            if (
                t.type == "html_block"
                and not re.sub(r"<!--.*?-->", "", text, flags=re.S).strip()
            ):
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


def _merge_words(
    base: str, local: str, remote: str, warnings: list[str]
) -> str | None:
    """Merge two edits of a unit's text, or None if they overlap.

    Where they do in a value the pipeline fills in, the project's is kept,
    which is added to ``warnings``.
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
            value = _VALUE_RE.search("".join(new))
            if value is None:
                return None
            if "".join(edit[2]) not in value["value"]:
                warnings.append(_get_value_warning(value["value"]))
            break
        else:
            kept.append(edit)
    out = list(words)
    for i1, i2, new in sorted(
        grouped + kept, key=lambda e: (e[0], e[1]), reverse=True
    ):
        out[i1:i2] = new
    return "".join(out)


def merge(base: str, local: str, remote: str, comments: bool = True) -> Merged:
    """Merge a file and its document's export, given what both were when
    they last matched.

    What's only in the file is kept: how it's written, comments that aren't
    shown, e.g., ones that say where an image comes from, and the values the
    pipeline fills in, which an edit in the document doesn't change.
    """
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
    # Each with whose lead it has, and where from, to tell if it still
    # follows what it did there
    chunks: list[tuple[list[str], str, tuple[int, int]]] = []
    # Comments that aren't shown, above a unit that was removed
    carried: list[str] = []

    def get_hidden(lead: list[str]) -> list[str]:
        hidden = re.findall(r"<!--.*?-->", "\n".join(lead), flags=re.S)
        return "\n".join(hidden).split("\n") if hidden else []

    def emit(parsed: Parsed, n: int, text: str | None = None) -> None:
        lead = parsed.get_lead(n)
        if carried:
            lead = ["", *carried, *lead]
            carried.clear()
        if text is None:
            text = parsed.get_raw(parsed.units[n])
        chunks.append((lead, text, (id(parsed), n)))

    def emit_conflict(i: int | None, j: int | None) -> None:
        out.n_conflicts += 1
        lead = ours.get_lead(i) if i is not None else theirs.get_lead(j or 0)
        text = [f"<<<<<<< {LOCAL_LABEL}"]
        if i is not None:
            text.append(ours.get_raw(ours.units[i]))
        text.append("=======")
        if j is not None:
            text.append(theirs.get_raw(theirs.units[j]))
        text.append(f">>>>>>> {REMOTE_LABEL}")
        source = (id(ours), i) if i is not None else (id(theirs), j or 0)
        chunks.append((lead, "\n".join(text), source))

    for n in range(len(parsed_base.units) + 1):
        in_both = {theirs.units[j].key for j in their_added[n]}
        same = {ours.units[i].key for i in our_added[n]} & in_both
        for k in their_added[n]:
            if theirs.units[k].key not in same:
                emit(theirs, k)
        for k in our_added[n]:
            emit(ours, k)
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
        has_image = IMAGE_CHAR in our_unit.text
        if is_same(our_unit, their_unit):
            # An image's label is only its place among the document's
            if has_image and "<!--" not in ours.get_raw(our_unit):
                emit(ours, i, theirs.get_raw(their_unit))
            else:
                emit(ours, i)
        elif is_same(their_unit, unit):
            emit(ours, i)
        elif is_same(our_unit, unit) and "<!--" not in ours.get_raw(our_unit):
            emit(ours, i, theirs.get_raw(their_unit))
        else:
            text = _merge_words(
                parsed_base.get_raw(unit),
                ours.get_raw(our_unit),
                theirs.get_raw(their_unit),
                out.warnings,
            )
            if text is None:
                emit_conflict(i, j)
            else:
                emit(ours, i, text)
    # The document's images, at the end
    tail = [
        ln
        for ln in ours.get_lead(len(ours.units))
        if not _IMAGE_DEF_RE.match(ln)
    ]
    images = [
        ln
        for ln in theirs.get_lead(len(theirs.units))
        if _IMAGE_DEF_RE.match(ln)
    ]
    lines: list[str] = []
    last: tuple[int, int] | None = None
    for lead, text, source in chunks:
        is_moved = last != (source[0], source[1] - 1)
        last = source
        # A unit that was first, e.g., has no blank line above it
        if lines and is_moved and not any(ln.strip() == "" for ln in lead):
            before, first = lines[-1].lstrip(), text.lstrip()
            in_block = (before.startswith("|") and first.startswith("|")) or (
                re.match(r"([-*+]|\d+[.)])\s", first) is not None
            )
            if not in_block and not (lead and lead[-1].strip()):
                lead = [*lead, ""]
        elif not lines:
            while lead and not lead[0].strip():
                lead = lead[1:]
        lines += [*lead, *text.split("\n")]
    if carried:
        lines += ["", *carried]
    lines += tail
    if images:
        while lines and not lines[-1].strip():
            lines.pop()
        lines += [""] + "\n\n".join(images).split("\n")
        # Google leaves out the newline at the end
        if not ours.lines[-1].strip():
            lines.append("")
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
    return _place_threads(out, parsed_base, ours, theirs, comments)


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
            # Above the document's images, which come last
            end = len(merged.lines)
            for i in range(end - 1, -1, -1):
                if _IMAGE_DEF_RE.match(merged.lines[i]):
                    end = i
                elif merged.lines[i].strip():
                    break
            return end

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
                if mine.resolved != (old or tc).resolved:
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


def shorten_images(markdown: str) -> str:
    """Replace images kept as data with a hash of it, to tell if one
    changed without keeping it twice.
    """
    lines = markdown.split("\n")
    for i, line in enumerate(lines):
        if m := _IMAGE_DEF_RE.match(line):
            data = line.split(":", 1)[1].strip().strip("<>")
            digest = hashlib.sha256(data.encode()).hexdigest()
            lines[i] = f"[{m['label']}]: <data:sha256,{digest}>"
    return "\n".join(lines)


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


def _utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _to_key(text: str) -> str:
    """Only what the document and its export both have, i.e., not markup,
    escapes, or spacing.
    """
    return re.sub(r"[\W_]", "", text)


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
        for e in paragraph.get("elements", []):
            at = e.get("startIndex", 0)
            if "textRun" in e:
                for c in e["textRun"].get("content", ""):
                    chars.append((c, at))
                    at += _utf16_len(c)
            else:
                chars.append((IMAGE_CHAR, at))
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
                    )
                )
    return items


def _match_items(units: list[Unit], items: list[_Item]) -> dict[int, _Item]:
    """Each unit's place in the document.

    Paragraphs with no space between them are exported as one with line
    breaks, so those are put together in ``items``.
    """

    def get_item_key(item: _Item) -> tuple:
        text = "".join(c for p in item.paragraphs for c, _ in p.chars)
        return (item.table is not None, _to_key(text))

    # Blank paragraphs aren't exported
    kept = [
        item
        for item in items
        if item.table is not None
        or any(not c.isspace() for p in item.paragraphs for c, _ in p.chars)
    ]
    matcher = difflib.SequenceMatcher(
        None,
        [(u.kind == "row", _to_key(u.text)) for u in units],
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
    return places


def _join_items(unit: Unit, items: list[_Item]) -> _Item | None:
    """Paragraphs in a row, starting with the first, that are one unit."""
    key = _to_key(unit.text)
    if unit.kind != "p" or not key:
        return None
    text = ""
    for n, item in enumerate(items):
        if item.table is not None or (n and items[n - 1].end != item.start):
            return None
        text += _to_key("".join(c for c, _ in item.cells[0][0].chars))
        if n and text == key:
            joined = items[: n + 1]
            return _Item(
                [[it.cells[0][0] for it in joined]],
                joined[0].start,
                item.end,
                is_last=item.is_last,
                previous=joined[0].previous,
            )
        if not key.startswith(text):
            return None
    return None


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
) -> list[dict]:
    """Style characters at the given places, together where they're alike.

    New text starts out styled as what it's ``beside``.
    """
    runs: list[tuple[int, int, Char]] = []
    for n, (c, at) in enumerate(chars):
        # A space is styled as what's around it if that's one style
        if c.text == " " and 0 < n < len(chars) - 1:
            before, after = chars[n - 1][0], chars[n + 1][0]
            if (before.styles, before.link) == (after.styles, after.link):
                c = replace(before, text=" ")
        end = at + _utf16_len(c.text)
        if runs:
            start, last_end, last = runs[-1]
            alike = (last.styles, last.link) == (c.styles, c.link)
            if last_end == at and alike:
                runs[-1] = (start, end, last)
                continue
        runs.append((start := at, end, c))
    is_beside_code = any("code" in c.styles for c in beside)
    requests = []
    for start, end, c in runs:
        fields = "bold,italic,strikethrough,link"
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
    in_table: bool = False,
) -> list[dict]:
    """Edit a cell or paragraph's text, changing only the words that did,
    so what's attached to the others, e.g., comments, stays.

    Outside a table, an edit across several paragraphs joins them, since the
    file has them as one.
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
    if [c for c in new if c.text == IMAGE_CHAR and c not in old]:
        raise ValueError("images can't be sent to Google Docs yet")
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

    def split(chars: list[Char]) -> list[str]:
        return re.findall(r"\s+|\w+|[^\w\s]", get_text(chars))

    old_words, new_words = split(old), split(new)
    old_at, new_at = [0], [0]
    for w in old_words:
        old_at.append(old_at[-1] + len(w))
    for w in new_words:
        new_at.append(new_at[-1] + len(w))
    breaks = [p.end - 1 for p in paragraphs[:-1]]
    edits: list[list[dict]] = []
    # Where each character that needs styling ends up
    to_style: list[tuple[Char, int]] = []
    shift = 0
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(
        None, old_words, new_words, autojunk=False
    ).get_opcodes():
        a, b, c, d = old_at[i1], old_at[i2], new_at[j1], new_at[j2]
        if op == "equal":
            for k in range(b - a):
                was, now = old[a + k], new[c + k]
                if was != now and now.text != " ":
                    to_style.append((now, starts[a + k] + shift))
            continue
        start = get_start(a)
        end = get_end(b) if b > a else start
        if in_table and any(start <= at < end for at in breaks):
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
            requests.append(
                {"insertText": {"location": {"index": at}, "text": text}}
            )
            if end > at:
                requests.append(_get_delete(at + size, end + size))
            if at > start:
                requests.append(_get_delete(start, at))
            index = start + shift
            for ch in new[c:d]:
                to_style.append((ch, index))
                index += _utf16_len(ch.text)
        elif end > start:
            requests.append(_get_delete(start, end))
        edits.append(requests)
        shift += size - (end - start)
    # From the end, so places before stay where they are
    return [r for e in reversed(edits) for r in e] + _get_style_requests(
        to_style, beside=old
    )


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
    is_removed: bool = False,
) -> tuple[list[dict], list[tuple[int, bool]]]:
    """Insert paragraphs before or after another, which they start out
    formatted as, or, if it was removed, as what's now in its place.

    Also returns where each ends up, and if it's formatted as that one.
    """
    if is_removed:
        beside_unit = None
    has_bullet = beside.has_bullet or is_removed
    if any(
        u.quote != (beside_unit.quote if beside_unit else 0) for u in units
    ):
        raise ValueError("indented quotes can't be added in Google Docs yet")
    if any(IMAGE_CHAR in u.text for u in units):
        raise ValueError("images can't be sent to Google Docs yet")

    def is_alike(u: Unit) -> bool:
        return (
            beside_unit is not None
            and (u.kind, u.level, u.ordered)
            == (beside_unit.kind, beside_unit.level, beside_unit.ordered)
            and beside.named_style == _get_named_style(u)
        )

    text = "\n".join(get_text(u.cells[0]) for u in units)
    requests: list[dict] = [
        {
            "insertText": {
                "location": {"index": at},
                "text": f"\n{text}" if after else f"{text}\n",
            }
        }
    ]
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


def get_requests(document: dict, remote: str, merged: str) -> list[dict]:
    """The Google Docs API requests that change a document from what its
    export says to what a merged file does.

    They run in order. Edits to text go from the end of the document to the
    start, so each finds the places it names where the document given has
    them, and then lists and the space between paragraphs are set.
    """
    theirs, ours = parse(remote), parse(merged)
    pairs = align(theirs.units, ours.units)
    if all(
        i is not None
        and j is not None
        and theirs.units[i].key == ours.units[j].key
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
        text = unit.text if len(unit.text) <= 60 else unit.text[:57] + "..."
        label = "removed" if where == REMOTE_LABEL else f"line {line}"
        problems.append(f"{label} ({text}): {problem}")

    def get_place(i: int) -> _Item:
        if i not in places:
            raise ValueError("it couldn't be found in the document")
        if places[i].has_suggestions:
            raise ValueError(
                "it has suggestions waiting in Google Docs; accept or reject "
                "them first"
            )
        return places[i]

    def change(old: Unit, new: Unit, item: _Item) -> list[dict]:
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
            if was != now:
                requests += _edit_text(
                    was, now, paragraphs, in_table=item.table is not None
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

    def remove(item: _Item) -> list[dict]:
        if item.table is not None:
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
        if not item.is_last:
            return [_get_delete(item.start, item.end)]
        # A document, or what's before a table, always ends with a newline
        if item.previous is not None:
            return [_get_delete(item.start - 1, item.end - 1)]
        return [_get_delete(item.start, item.end - 1)]

    def insert_rows(
        rows: list[Unit], item: _Item, below: bool = True
    ) -> list[dict]:
        if item.is_merged or any(
            len(u.cells) != len(item.cells) for u in rows
        ):
            raise ValueError(
                "rows with a different number of cells can't be added in "
                "Google Docs yet"
            )
        if any(IMAGE_CHAR in u.text for u in rows):
            raise ValueError("images can't be sent to Google Docs yet")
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
                requests.append(
                    {
                        "insertText": {
                            "location": {"index": at},
                            "text": get_text(cell),
                        }
                    }
                )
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
                new, p.end - 1, p, theirs.units[i], after=True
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
            is_removed=any(following is it for it in removed),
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
                            remove(item),
                            item.start - item.end if is_row else 0,
                        )
                    )
            except ValueError as e:
                report(old, e, REMOTE_LABEL)
            continue
        new = ours.units[j]
        flush(i, new)
        previous, previous_unit = i, new
        if old.key != new.key:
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
