"""An in-memory Google Docs document, which applies the edits the Docs API
takes, as its reference says they work, and exports itself to Markdown the
way Google does, for testing without Google.
"""

from __future__ import annotations

import base64
import copy
import io
import re

from PIL import Image

IMAGE = "\ufffc"
# What isn't text, by what's in its style
ELEMENTS = {
    "image": "inlineObjectElement",
    "break": "pageBreak",
    "rule": "horizontalRule",
}


def _size(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


class Para:
    def __init__(self, chars=(), named="NORMAL_TEXT", bullet=None):
        # Each character with its style, a dict
        self.chars = [(c, dict(s)) for c, s in chars]
        self.named = named
        # (level, ordered)
        self.bullet = bullet
        self.suggested = False
        self.space = {}

    @property
    def size(self):
        return sum(_size(c) for c, _ in self.chars) + 1


class Table:
    def __init__(self, rows):
        # Rows of cells of paragraphs
        self.rows = rows
        # How many rows each cell that's in more than one is in, by its place
        self.merged = {}


class FakeDoc:
    """Built from a list of paragraphs, each a string of Markdown or a
    table, a list of rows of strings. ``spaced`` is if its style has space
    between paragraphs, which a new document's doesn't.
    """

    def __init__(self, blocks, spaced=True):
        self.spaced = spaced
        self.blocks = []
        self.revision = 1
        self.comments = []
        # Each image's data and size, by ID
        self.images = {}
        # Whether images are exported as large as they're shown, as Google
        # does, for tests with real ones
        self.scales_images = False
        for b in blocks:
            if isinstance(b, list):
                self.blocks.append(
                    Table([[[self._para(c)] for c in row] for row in b])
                )
            else:
                self.blocks.append(self._para(b))
        if isinstance(self.blocks[-1], Table):
            self.blocks.append(Para())

    @staticmethod
    def _para(text):
        named, bullet = "NORMAL_TEXT", None
        if m := re.match(r"(#+) ", text):
            named = f"HEADING_{len(m[1])}"
            text = text[m.end() :]
        elif m := re.match(r"( *)([-*]|\d+\.) ", text):
            bullet = (len(m[1]) // 2, m[2] not in "-*")
            text = text[m.end() :]
        chars, bold = [], False
        for part in re.split(r"(\*\*)", text):
            if part == "**":
                bold = not bold
                continue
            chars += [(c, {"bold": True} if bold else {}) for c in part]
        return Para(chars, named, bullet)

    def add_image(self, data, size=(100, 50)):
        """Add an image, returning what a paragraph has in its place."""
        image_id = f"kix.{len(self.images)}"
        self.images[image_id] = {"data": data, "size": list(size)}
        return (IMAGE, {"image": image_id})

    def get_shown_images(self):
        """The images in the document, in order."""
        return [
            self.images[style["image"]]
            for p, _, _ in self._walk()
            for _, style in p.chars
            if "image" in style
        ]

    # ---- Reading ----

    def _walk(self):
        """Each paragraph with its start, and the list it's in."""
        at = 1
        for b in self.blocks:
            if isinstance(b, Para):
                yield b, at, self.blocks
                at += b.size
                continue
            b.start = at
            at += 1
            b.row_spans = []
            for row in b.rows:
                row_start = at
                at += 1
                for cell in row:
                    at += 1
                    for p in cell:
                        yield p, at, cell
                        at += p.size
                b.row_spans.append((row_start, at))
            b.end = at

    def to_json(self):
        where = {id(p): at for p, at, _ in self._walk()}

        def dump(p):
            at = where[id(p)]
            elements, i = [], at
            for c, style in [*p.chars, ("\n", {})]:
                if name := next((k for k in ELEMENTS if k in style), ""):
                    value = (
                        {"inlineObjectId": style["image"]}
                        if name == "image"
                        else {}
                    )
                    elements.append(
                        {
                            "startIndex": i,
                            "endIndex": i + 1,
                            ELEMENTS[name]: value,
                        }
                    )
                    i += 1
                    continue
                elements.append(
                    {
                        "startIndex": i,
                        "endIndex": i + _size(c),
                        "textRun": {
                            "content": c,
                            "textStyle": style,
                            **(
                                {"suggestedInsertionIds": ["s"]}
                                if p.suggested
                                else {}
                            ),
                        },
                    }
                )
                i += _size(c)
            out = {
                "elements": elements,
                "paragraphStyle": {"namedStyleType": p.named, **p.space},
            }
            if p.bullet:
                out["bullet"] = {"listId": "l", "nestingLevel": p.bullet[0]}
            return {"startIndex": at, "endIndex": i, "paragraph": out}

        content = [{"endIndex": 1, "sectionBreak": {}}]
        for b in self.blocks:
            if isinstance(b, Para):
                content.append(dump(b))
                continue
            content.append(
                {
                    "startIndex": b.start,
                    "endIndex": b.end,
                    "table": {
                        "tableRows": [
                            {
                                "startIndex": span[0],
                                "endIndex": span[1],
                                "tableCells": [
                                    {
                                        "content": [dump(p) for p in cell],
                                        "tableCellStyle": {
                                            "rowSpan": b.merged.get((r, c), 1)
                                        },
                                    }
                                    for c, cell in enumerate(row)
                                ],
                            }
                            for r, (row, span) in enumerate(
                                zip(b.rows, b.row_spans)
                            )
                        ]
                    },
                }
            )
        return {
            "revisionId": str(self.revision),
            "body": {"content": content},
            "text_width": 468,
            "image_sizes": {i: im["size"] for i, im in self.images.items()},
        }

    @staticmethod
    def _scale(image):
        with Image.open(io.BytesIO(image["data"])) as im:
            size = [min(round(s * 96 / 72), 624) for s in image["size"]]
            out = io.BytesIO()
            im.convert("RGBA").resize(size).save(out, "PNG")
        return out.getvalue()

    def to_markdown(self):
        # Google keeps its own copy of each
        data = [
            base64.b64encode(
                self._scale(image)
                if self.scales_images
                else b"copy of " + image["data"]
            ).decode()
            for image in self.get_shown_images()
        ]
        labels = iter(range(1, len(data) + 1))

        def inline(p):
            out, was = "", {}
            for c, style in [*p.chars, ("", {})]:
                font = style.get("weightedFontFamily", {}).get("fontFamily")
                style = {**style, "code": font == "Roboto Mono"}
                marks = {
                    "bold": "**",
                    "italic": "*",
                    "strikethrough": "~~",
                    "code": "`",
                }
                for name in reversed(marks):
                    if was.get(name) and not style.get(name):
                        out += marks[name]
                if was.get("link") != style.get("link") and was.get("link"):
                    link = was["link"]
                    out += f"]({link.get('url') or '#' + link['headingId']})"
                if style.get("link") and was.get("link") != style.get("link"):
                    out += "["
                for name in marks:
                    if style.get(name) and not was.get(name):
                        out += marks[name]
                if "break" in style:
                    continue
                out += (
                    "---"
                    if "rule" in style
                    else f"![][image{next(labels)}]"
                    if "image" in style
                    else c
                    if style["code"]
                    else re.sub(r"([\\*_=<>#\[\]|~`-])", r"\\\1", c)
                )
                was = style
            return out

        lines = []
        # How far in each item's text is, by level
        starts: list[int] = []
        for b in self.blocks:
            if isinstance(b, Table) or not b.bullet:
                starts = []
            if isinstance(b, Table):
                for n, row in enumerate(b.rows):
                    cells = [" ".join(inline(p) for p in cell) for cell in row]
                    lines.append("| " + " | ".join(cells) + " |")
                    if n == 0:
                        lines.append(
                            "| " + " | ".join([":----"] * len(row)) + " |"
                        )
                lines.append("")
                continue
            # Google exports line breaks (Shift+Enter) at the ends as
            # nothing, and two or more as a paragraph break
            text = re.sub(r"\x0b{2,}", "\n\n", inline(b).strip("\x0b"))
            if not text.strip():
                continue
            if b.bullet:
                level, ordered = b.bullet
                # Google ends all but a list's last item with two spaces, and
                # indents each as far as the text of the one it's in
                marker = "1. " if ordered else "* "
                indent = 2 * level
                if level and starts:
                    indent = starts[min(level, len(starts)) - 1]
                starts[level:] = [indent + len(marker)]
                lines.append(" " * indent + marker + text + "  ")
                n = self.blocks.index(b) + 1
                if n < len(self.blocks) and getattr(
                    self.blocks[n], "bullet", None
                ):
                    continue
                lines.append("")
                continue
            if b.named.startswith("HEADING"):
                text = "#" * int(b.named[-1]) + " " + text
            elif self._is_joined(b):
                lines.append(text + "  ")
                continue
            lines += [text, ""]
        for n, content in enumerate(data):
            lines += [
                "",
                f"[image{n + 1}]: <data:image/png;base64,{content}>",
            ]
        return "\n".join(lines)

    def _is_joined(self, p):
        """Whether the next paragraph is exported as part of this one."""
        n = self.blocks.index(p) + 1
        after = self.blocks[n] if n < len(self.blocks) else None
        return (
            isinstance(after, Para)
            and any(not c.isspace() for c, _ in after.chars)
            and not after.bullet
            and after.named == "NORMAL_TEXT"
            and not self.spaced
            and "spaceBelow" not in p.space
            and "spaceAbove" not in after.space
        )

    # ---- Editing ----

    def _find(self, index):
        for p, at, siblings in self._walk():
            if at <= index < at + p.size:
                offset, i = 0, at
                while i < index:
                    i += _size(p.chars[offset][0])
                    offset += 1
                assert i == index, "in the middle of a character"
                return p, offset, siblings
        raise AssertionError(f"nowhere to edit at {index}")

    def _find_last(self, end):
        """Where the character that ends at an index is."""
        for p, at, siblings in self._walk():
            if at < end <= at + p.size:
                i = at
                for n, (c, _) in enumerate(p.chars):
                    i += _size(c)
                    if i >= end:
                        assert i == end, "in the middle of a character"
                        return p, n, siblings
                return p, len(p.chars), siblings
        raise AssertionError(f"nothing ends at {end}")

    def _in_range(self, r):
        """Paragraphs a range touches, each with its characters in it."""
        for p, at, _ in list(self._walk()):
            if at >= r["endIndex"] or at + p.size <= r["startIndex"]:
                continue
            i, inside = at, []
            for n, (c, _) in enumerate(p.chars):
                if r["startIndex"] <= i < r["endIndex"]:
                    inside.append(n)
                i += _size(c)
            yield p, inside

    def _table(self, location):
        list(self._walk())
        cell = location["tableCellLocation"]
        table = next(
            b
            for b in self.blocks
            if isinstance(b, Table)
            and b.start == cell["tableStartLocation"]["index"]
        )
        return table, cell["rowIndex"]

    def update(self, requests, revision=None, images=None):
        """Edit it, copying images from those given by what requests call
        them.
        """
        assert revision in (None, str(self.revision)), "stale revision"
        self.uploads = images or {}
        # All or nothing, as the API is
        before = copy.deepcopy(self.blocks)
        try:
            for request in requests:
                ((kind, args),) = request.items()
                getattr(self, "_" + kind)(args)
        except Exception:
            self.blocks = before
            raise
        self.revision += 1

    def _insertText(self, args):
        p, n, siblings = self._find(args["location"]["index"])
        near = p.chars[n - 1] if n else p.chars[0] if p.chars else ("", {})
        near = (
            near[0],
            {k: v for k, v in near[1].items() if k not in ELEMENTS},
        )
        parts = args["text"].split("\n")
        tail = p.chars[n:]
        p.chars[n:] = [(c, dict(near[1])) for c in parts[0]]
        last, at = p, siblings.index(p)
        for part in parts[1:]:
            last = Para([(c, dict(near[1])) for c in part], p.named, p.bullet)
            last.space = dict(p.space)
            at += 1
            siblings.insert(at, last)
        last.chars += tail

    def _insertInlineImage(self, args):
        p, n, _ = self._find(args["location"]["index"])
        size = args["objectSize"]
        assert {s["unit"] for s in size.values()} == {"PT"}
        p.chars.insert(
            n,
            self.add_image(
                self.uploads[args["uri"]],
                (size["width"]["magnitude"], size["height"]["magnitude"]),
            ),
        )

    def _replaceImage(self, args):
        assert args["imageReplaceMethod"] == "CENTER_CROP"
        shown = [im["data"] for im in self.get_shown_images()]
        image = self.images[args["imageObjectId"]]
        assert image["data"] in shown
        image["data"] = self.uploads[args["uri"]]

    def _deleteContentRange(self, args):
        r = args["range"]
        start, end = r["startIndex"], r["endIndex"]
        assert start < end
        list(self._walk())
        for b in self.blocks:
            if isinstance(b, Table) and (b.start, b.end) == (start, end):
                self.blocks.remove(b)
                return
        p, n, siblings = self._find(start)
        q, m, others = self._find_last(end)
        assert siblings is others, "across a table's edge"
        first, final = siblings.index(p), siblings.index(q)
        assert not any(
            isinstance(b, Table) for b in siblings[first : final + 1]
        )
        if m < len(q.chars):
            tail = q.chars[m + 1 :]
        else:
            # The newline goes, so what's next joins
            assert final + 1 < len(siblings), "the last newline"
            final += 1
            assert isinstance(siblings[final], Para), "before a table"
            tail = siblings[final].chars
            if n == 0:
                # Nothing of the first is left but its style
                p.named = siblings[final].named
                p.bullet = siblings[final].bullet
                p.suggested = siblings[final].suggested
                p.space = siblings[final].space
        p.chars[n:] = tail
        del siblings[first + 1 : final + 1]

    def _updateTextStyle(self, args):
        # A link given to part of one changes all of it
        if "link" in args["fields"].split(",") and args["textStyle"].get(
            "link"
        ):
            for p, inside in self._in_range(args["range"]):
                for n in inside:
                    was = p.chars[n][1].get("link")
                    for step in (1, -1) if was else ():
                        k = n
                        while (
                            0 <= k < len(p.chars)
                            and p.chars[k][1].get("link") == was
                        ):
                            link = args["textStyle"]["link"]
                            p.chars[k] = (
                                p.chars[k][0],
                                {**p.chars[k][1], "link": link},
                            )
                            k += step
        for p, inside in self._in_range(args["range"]):
            for n in inside:
                c, style = p.chars[n]
                style = dict(style)
                fields = args["fields"].split(",")
                if fields == ["*"]:
                    style = {k: v for k, v in style.items() if k == "image"}
                    fields = list(args["textStyle"])
                for name in fields:
                    style.pop(name, None)
                    if name in args["textStyle"]:
                        style[name] = args["textStyle"][name]
                p.chars[n] = (c, style)

    def _updateParagraphStyle(self, args):
        for p, _ in self._in_range(args["range"]):
            for name in ("spaceAbove", "spaceBelow"):
                if name in args["fields"].split(","):
                    p.space[name] = args["paragraphStyle"][name]
            if "namedStyleType" not in args["fields"].split(","):
                continue
            named = args["paragraphStyle"]["namedStyleType"]
            # As Google does, though its reference doesn't say so
            if named == p.named:
                p.chars = [
                    (c, {k: v for k, v in s.items() if k == "image"})
                    for c, s in p.chars
                ]
            p.named = named

    def _deleteParagraphBullets(self, args):
        for p, _ in self._in_range(args["range"]):
            p.bullet = None

    def _createParagraphBullets(self, args):
        levels = []
        paragraphs = [p for p, _ in self._in_range(args["range"])]
        ordered = args["bulletPreset"].startswith("NUMBERED")
        # They join the list of the item above, starting from its level
        n = self.blocks.index(paragraphs[0])
        above = getattr(self.blocks[n - 1], "bullet", None) if n else None
        joined = above[0] if above and above[1] == ordered else 0
        for p in paragraphs:
            # One that's already in a list keeps its nesting, and its tabs
            if p.bullet:
                continue
            level = 0
            while p.chars and p.chars[0][0] == "\t":
                p.chars.pop(0)
                level += 1
            levels.append((p, level))
        least = min((level for _, level in levels), default=0)
        for p, level in levels:
            p.bullet = (joined + level - least, ordered)

    def _insertTableRow(self, args):
        table, n = self._table(args)
        at = n + 1 if args["insertBelow"] else n
        table.rows.insert(at, [[Para()] for _ in table.rows[n]])

    def _deleteTableRow(self, args):
        table, n = self._table(args)
        assert len(table.rows) > 1
        del table.rows[n]
