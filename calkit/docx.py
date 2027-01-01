"""Reading and writing Word documents in .docx format."""

from __future__ import annotations

import copy
import hashlib
import io
import os
import re
import subprocess
import sys
import zipfile
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from xml.etree import ElementTree as ET

if TYPE_CHECKING:
    from calkit.presentations import ProjectRef

# XML namespaces, named by the prefixes Word gives them: w is the main
# WordprocessingML namespace, w14 and w15 are Word 2010 and 2013
# extensions (paragraph IDs, comment threads), r and the package
# relationships link parts to each other, and dc is Dublin Core for
# the document properties
W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W14 = "http://schemas.microsoft.com/office/word/2010/wordml"
W15 = "http://schemas.microsoft.com/office/word/2012/wordml"
W16CID = "http://schemas.microsoft.com/office/word/2016/wordml/cid"
TASKS = "http://schemas.microsoft.com/office/tasks/2019/documenttasks"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
DC = "http://purl.org/dc/elements/1.1/"
# Office Math, Word's equation markup
M = "http://schemas.openxmlformats.org/officeDocument/2006/math"
# The attribute keeping a run of text's spaces at its ends
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
# Namespace of the custom XML part in which Calkit records where a
# document came from
CALKIT_NS = "https://calkit.org/latex-export"
# Where Word looks up a comment's thread and resolved state
COMMENTS_EX_TYPE = (
    "http://schemas.microsoft.com/office/2011/relationships/commentsExtended"
)
COMMENTS_EX_CT = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml"
    ".commentsExtended+xml"
)
COMMENTS_CT = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml"
    ".comments+xml"
)
BOOKMARK_PREFIX = "ck_"

for _p, _u in [
    ("w", W),
    ("w14", W14),
    ("w15", W15),
    ("r", REL),
    ("dc", DC),
    ("m", M),
    ("a", "http://schemas.openxmlformats.org/drawingml/2006/main"),
    ("pic", "http://schemas.openxmlformats.org/drawingml/2006/picture"),
    (
        "cp",
        "http://schemas.openxmlformats.org/package/2006/metadata/core-properties",
    ),
    ("dcterms", "http://purl.org/dc/terms/"),
    ("xsi", "http://www.w3.org/2001/XMLSchema-instance"),
    ("mc", "http://schemas.openxmlformats.org/markup-compatibility/2006"),
]:
    ET.register_namespace(_p, _u)


def _tag(ns: str, name: str) -> str:
    return f"{{{ns}}}{name}"


_XMLNS_RE = re.compile(r'xmlns:(\w+)="([^"]*)"')
_XMLNS_DEFAULT_RE = re.compile(r'\sxmlns="([^"]*)"')


def _parse(data: bytes) -> ET.Element:
    """Parse a part, keeping its prefixes so Word gets them back."""
    for prefix, uri in _XMLNS_RE.findall(data.decode()[:4000]):
        if not re.fullmatch(r"ns\d+", prefix):
            ET.register_namespace(prefix, uri)
    return ET.fromstring(data)


def _dump(root: ET.Element, original: bytes | None) -> bytes:
    """Serialize a part, restoring declarations ElementTree drops.

    Word lists prefixes in ``mc:Ignorable`` and refuses a part that doesn't
    declare them, even when nothing uses them. A part written with a default
    namespace keeps it, since LibreOffice won't read prefixed relationships.
    """
    out: str = ET.tostring(
        root, xml_declaration=True, encoding="UTF-8"
    ).decode()
    default = (
        _XMLNS_DEFAULT_RE.search(original.decode()[:4000])
        if original is not None
        else None
    )
    if default is not None:
        # ElementTree's default_namespace option rejects unprefixed
        # attributes, so drop the prefix it gave the namespace instead
        prefix = re.search(
            rf'xmlns:(\w+)="{re.escape(default.group(1))}"', out
        )
        if prefix is not None:
            p = prefix.group(1)
            out = re.sub(rf"<(/?){p}:", r"<\1", out)
            out = out.replace(f"xmlns:{p}=", "xmlns=", 1)
    if original is not None:
        start = out.index("<", out.index("?>"))
        end = out.index(">", start)
        tag = out[start:end]
        missing = [
            f' xmlns:{p}="{u}"'
            for p, u in _XMLNS_RE.findall(original.decode()[:4000])
            if f"xmlns:{p}=" not in tag
        ]
        out = out[:end] + "".join(missing) + out[end:]
    return out.encode()


@dataclass
class Paragraph:
    """A body paragraph: its accept-all text and any bookmark it carries."""

    text: str
    bookmark: str | None = None
    pending: bool = False
    authors: list[str] = field(default_factory=list)
    element: ET.Element | None = field(default=None, repr=False)
    # Its inline math, in order
    maths: list[ET.Element] = field(default_factory=list, repr=False)
    # Whether it's on a slide added since the deck was sent
    on_new_slide: bool = False


@dataclass
class Comment:
    author: str
    date: str | None
    text: str
    para_id: str
    parent_id: str | None = None
    done: bool = False
    bookmark: str | None = None
    highlight: str | None = None
    highlight_occ: int = 0
    # Which of the document's paragraphs it starts in, and how far into it
    paragraph_n: int | None = None
    # Who the thread is assigned to, by email, on its first comment
    assignee: str | None = None
    paragraph_offset: int = 0
    # The next bookmark after its paragraph, if that has none of its own,
    # e.g., a picture's caption
    next_bookmark: str | None = None


@dataclass
class Original:
    """What the custom XML part records about the export."""

    id: str
    rev: str | None
    source: str
    paragraphs: dict[str, str]
    media: dict[str, str] = field(default_factory=dict)
    # Each equation's LaTeX as the converter reads it back, by bookmark
    equations: dict[str, str] = field(default_factory=dict)
    # Each paragraph's inline math placed from the source, by bookmark: its
    # place among the source paragraph's inline math and its LaTeX as the
    # converter reads it back
    inline: dict[str, list[tuple[int, str]]] = field(default_factory=dict)
    # Whether the export kept its inline math, which older ones didn't
    kept_inline: bool = True
    # The MD5 of each of the project's figures the document shows, by path,
    # so a merge can tell which have changed since; older exports have none
    figures: dict[str, str] = field(default_factory=dict)
    # The source as a Calkit URI, with its project and version, since the
    # document is sent outside of its project
    uri: str | None = None
    # Whether the source had changes its version doesn't
    dirty: bool = False
    # The project the figures' URIs name, if it has an owner and name
    project: ProjectRef | None = None
    # Each footnote's text, in order, or None if it wasn't kept
    notes: list[str] | None = None
    # Where a deck's paragraphs and equations were, since PowerPoint has no
    # bookmarks: each slide's ID, and its shapes' with their names in order
    slides: list[tuple[str, list[tuple[str, list[str]]]]] = field(
        default_factory=list
    )

    def to_xml(self) -> bytes:
        from calkit.presentations import get_figure_tag

        root = ET.Element(_tag(CALKIT_NS, "review"))
        root.set("id", self.id)
        root.set("source", self.source)
        if self.rev:
            root.set("rev", self.rev)
        if self.uri:
            root.set("uri", self.uri)
        if self.dirty:
            root.set("dirty", "true")
        if self.kept_inline:
            root.set("inline", "kept")
        parents = {}
        for slide_id, shapes in self.slides:
            slide = ET.SubElement(root, _tag(CALKIT_NS, "slide"))
            slide.set("id", slide_id)
            for shape_id, names in shapes:
                shape = ET.SubElement(slide, _tag(CALKIT_NS, "shape"))
                shape.set("id", shape_id)
                shape.set("names", " ".join(names))
                parents.update(dict.fromkeys(names, shape))
        for name, text in self.paragraphs.items():
            p = ET.SubElement(parents.get(name, root), _tag(CALKIT_NS, "p"))
            p.set("id", name)
            p.text = text
        for name, digest in self.media.items():
            m = ET.SubElement(root, _tag(CALKIT_NS, "media"))
            m.set("name", name)
            m.set("sha1", digest)
        for path, md5 in self.figures.items():
            fig = ET.SubElement(root, _tag(CALKIT_NS, "figure"))
            fig.set("uri", get_figure_tag(path, self.project))
            fig.set("md5", md5)
        for text in self.notes or []:
            ET.SubElement(root, _tag(CALKIT_NS, "note")).text = text
        if self.notes is not None:
            root.set("notes", "kept")
        for name, tex in self.equations.items():
            eq = ET.SubElement(root, _tag(CALKIT_NS, "eq"))
            eq.set("id", name)
            eq.text = tex
        for name, maths in self.inline.items():
            for index, tex in maths:
                im = ET.SubElement(root, _tag(CALKIT_NS, "im"))
                im.set("id", name)
                im.set("k", str(index))
                im.text = tex
        data: bytes = ET.tostring(root, xml_declaration=True, encoding="UTF-8")
        return data

    @classmethod
    def from_xml(cls, data: bytes) -> Original | None:
        """What a custom XML part records, or None if it's another app's."""
        from calkit.presentations import parse_tag

        root = ET.fromstring(data)
        if root.tag != _tag(CALKIT_NS, "review"):
            return None
        inline: dict[str, list[tuple[int, str]]] = {}
        for im in root.iter(_tag(CALKIT_NS, "im")):
            inline.setdefault(im.get("id", ""), []).append(
                (int(im.get("k", "0")), im.text or "")
            )
        figures = [
            (parse_tag(f.get("uri")), f.get("md5", ""))
            for f in root.iter(_tag(CALKIT_NS, "figure"))
        ]
        return cls(
            id=root.get("id", ""),
            rev=root.get("rev"),
            source=root.get("source", ""),
            paragraphs={
                p.get("id", ""): p.text or ""
                for p in root.iter(_tag(CALKIT_NS, "p"))
            },
            media={
                m.get("name", ""): m.get("sha1", "")
                for m in root.iter(_tag(CALKIT_NS, "media"))
            },
            equations={
                eq.get("id", ""): eq.text or ""
                for eq in root.iter(_tag(CALKIT_NS, "eq"))
            },
            inline=inline,
            kept_inline=root.get("inline") == "kept",
            figures={c.path: md5 for c, md5 in figures},
            uri=root.get("uri"),
            dirty=root.get("dirty") == "true",
            project=next((c.project for c, _ in figures), None),
            notes=[n.text or "" for n in root.iter(_tag(CALKIT_NS, "note"))]
            if root.get("notes") == "kept"
            else None,
            slides=[
                (
                    slide.get("id", ""),
                    [
                        (shape.get("id", ""), shape.get("names", "").split())
                        for shape in slide.iter(_tag(CALKIT_NS, "shape"))
                    ],
                )
                for slide in root.iter(_tag(CALKIT_NS, "slide"))
            ],
        )

    def make_item_props(self) -> bytes:
        """What goes with the custom XML part, saying what it is."""
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<ds:datastoreItem ds:itemID="{%s}" xmlns:ds="http://schemas.'
            'openxmlformats.org/officeDocument/2006/customXml"><ds:schemaRefs>'
            '<ds:schemaRef ds:uri="%s"/></ds:schemaRefs></ds:datastoreItem>'
            % (self.id.upper(), CALKIT_NS)
        ).encode()


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _in(el_parents: dict, el: ET.Element, stop: ET.Element, tag: str) -> bool:
    node = el_parents.get(el)
    while node is not None and node is not stop:
        if node.tag == tag:
            return True
        node = el_parents.get(node)
    return False


def _wrap(el: ET.Element) -> ET.Element:
    """A run holding just ``el``, to measure it as run content."""
    run = ET.Element(_tag(W, "r"))
    run.append(copy.deepcopy(el))
    return run


class Document:
    """A .docx package, edited in place and written back out."""

    def __init__(self, path: str):
        self.path = path
        with zipfile.ZipFile(path) as z:
            self.parts = {n: z.read(n) for n in z.namelist()}
        self.doc = _parse(self.parts["word/document.xml"])
        self._parents = {c: p for p in self.doc.iter() for c in p}

    def save(self, path: str | None = None) -> None:
        self.parts["word/document.xml"] = _dump(
            self.doc, self.parts["word/document.xml"]
        )
        with zipfile.ZipFile(
            path or self.path, "w", zipfile.ZIP_DEFLATED
        ) as z:
            for name, data in self.parts.items():
                # Undated, as Word writes them, so the same content makes
                # the same file
                info = zipfile.ZipInfo(name)
                # As written on Unix, which Windows would otherwise mark
                info.create_system = 3
                info.external_attr = 0o600 << 16
                z.writestr(info, data, zipfile.ZIP_DEFLATED)

    @property
    def paragraphs(self) -> list[Paragraph]:
        out = []
        for p in self.doc.iter(_tag(W, "p")):
            if _in(self._parents, p, self.doc, _tag(W, "txbxContent")):
                continue
            texts, pending = [], False
            authors: list[str] = []
            for el in p.iter():
                if _in(self._parents, el, p, _tag(W, "del")):
                    continue
                if el.tag == _tag(W, "t"):
                    texts.append(el.text or "")
                elif el.tag in (_tag(W, "tab"), _tag(W, "br"), _tag(W, "cr")):
                    texts.append(" ")
                elif el.tag in (_tag(W, "ins"), _tag(W, "del")):
                    pending = True
                    author = el.get(_tag(W, "author"))
                    if author and author not in authors:
                        authors.append(author)
            bookmark = None
            for b in p.iter(_tag(W, "bookmarkStart")):
                name = b.get(_tag(W, "name"), "")
                if name.startswith(BOOKMARK_PREFIX):
                    bookmark = name
            text = normalize("".join(texts))
            if text or bookmark:
                maths = [el for el in p if el.tag == _tag(M, "oMath")]
                out.append(
                    Paragraph(text, bookmark, pending, authors, p, maths)
                )
        return out

    @property
    def tables(self) -> list[ET.Element]:
        return list(self.doc.iter(_tag(W, "tbl")))

    @property
    def display_math(self) -> list[tuple[ET.Element, ET.Element]]:
        """Each paragraph that's only math, and its first equation."""
        listed = {p.element for p in self.paragraphs}
        return [
            (el, math)
            for el in self.doc.iter(_tag(W, "p"))
            if el not in listed
            and (math := next(el.iter(_tag(M, "oMath")), None)) is not None
        ]

    @property
    def notes(self) -> list[Paragraph]:
        """Each footnote, which Word keeps apart from the document's text."""
        data = self.parts.get("word/footnotes.xml")
        root = _parse(data) if data is not None else ET.Element("none")
        out = []
        for note in root.iter(_tag(W, "footnote")):
            # Word's own separators
            if note.get(_tag(W, "type")) is not None:
                continue
            changes = [
                e
                for e in note.iter()
                if e.tag in (_tag(W, "ins"), _tag(W, "del"))
            ]
            deleted = {
                t
                for e in changes
                if e.tag == _tag(W, "del")
                for t in e.iter(_tag(W, "t"))
            }
            out.append(
                Paragraph(
                    normalize(
                        " ".join(
                            "".join(
                                t.text or ""
                                for t in p.iter(_tag(W, "t"))
                                if t not in deleted
                            )
                            for p in note.iter(_tag(W, "p"))
                        )
                    ),
                    None,
                    bool(changes),
                    list(
                        dict.fromkeys(
                            a
                            for e in changes
                            if (a := e.get(_tag(W, "author")))
                        )
                    ),
                )
            )
        return out

    def add_bookmark(self, para: ET.Element, name: str, bid: int) -> None:
        start = ET.Element(_tag(W, "bookmarkStart"))
        start.set(_tag(W, "id"), str(bid))
        start.set(_tag(W, "name"), name)
        end = ET.Element(_tag(W, "bookmarkEnd"))
        end.set(_tag(W, "id"), str(bid))
        idx = 1 if len(para) and para[0].tag == _tag(W, "pPr") else 0
        para.insert(idx, end)
        para.insert(idx, start)

    # Custom XML part carrying the original text and export identity
    def write_original(self, original: Original) -> None:
        self.parts["customXml/item1.xml"] = original.to_xml()
        self.parts["customXml/itemProps1.xml"] = original.make_item_props()
        self.parts["customXml/_rels/item1.xml.rels"] = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="%s"><Relationship Id="rId1" Type="%s/'
            'customXmlProps" Target="itemProps1.xml"/></Relationships>'
            % (PKG_REL, REL)
        ).encode()
        self._add_rel("customXml", "../customXml/item1.xml")
        self._ensure_default_ct("xml", "application/xml")

    def read_original(self) -> Original | None:
        data = self.parts.get("customXml/item1.xml")
        return Original.from_xml(data) if data is not None else None

    @property
    def media_hashes(self) -> dict[str, str]:
        """Images and other embedded media, by part name."""
        return {
            name: hashlib.sha1(data).hexdigest()
            for name, data in self.parts.items()
            if name.startswith("word/media/")
        }

    @property
    def last_modified_by(self) -> str | None:
        core = ET.fromstring(self.parts["docProps/core.xml"])
        el = core.find(
            "{http://schemas.openxmlformats.org/package/2006/metadata/"
            "core-properties}lastModifiedBy"
        )
        return el.text if el is not None else None

    def strip_app_version(self) -> None:
        """Name the application that wrote the package without its version.

        LibreOffice writes its version and platform there, so the same
        content would make a different file on each machine.
        """
        data = self.parts.get("docProps/app.xml")
        if data is not None:
            self.parts["docProps/app.xml"] = re.sub(
                rb"<Application>([^<]*?)/[^<]*</Application>",
                rb"<Application>\1</Application>",
                data,
            )

    def set_identifier(self, value: str) -> None:
        core = _parse(self.parts["docProps/core.xml"])
        el = core.find(_tag(DC, "identifier"))
        if el is None:
            el = ET.SubElement(core, _tag(DC, "identifier"))
        el.text = value
        self.parts["docProps/core.xml"] = _dump(
            core, self.parts["docProps/core.xml"]
        )

    # The stretch of CT_Settings' schema order we write into; Word refuses
    # a settings part whose elements are out of order
    _SETTINGS_ORDER = [
        "revisionView",
        "trackRevisions",
        "doNotTrackMoves",
        "doNotTrackFormatting",
        "documentProtection",
        "autoFormatOverride",
        "styleLockTheme",
        "styleLockQFSet",
        "defaultTabStop",
    ]

    def _settings_insert(self, el: ET.Element) -> None:
        """Add a settings element in schema order, replacing any of its
        kind."""
        settings = _parse(self.parts["word/settings.xml"])
        for old in settings.findall(el.tag):
            settings.remove(old)
        order = [_tag(W, t) for t in self._SETTINGS_ORDER]
        rank = order.index(el.tag)
        idx = len(settings)
        for i, child in enumerate(settings):
            if child.tag in order and order.index(child.tag) > rank:
                idx = i
                break
        settings.insert(idx, el)
        self.parts["word/settings.xml"] = _dump(
            settings, self.parts["word/settings.xml"]
        )

    def track_changes(self) -> None:
        """Turn Track Changes on, so it's on when the document opens."""
        self._settings_insert(ET.Element(_tag(W, "trackRevisions")))

    @property
    def tracking(self) -> bool:
        settings = ET.fromstring(self.parts["word/settings.xml"])
        return settings.find(_tag(W, "trackRevisions")) is not None

    def show_all_markup(self) -> None:
        """Ask for the "All Markup" display when the document opens.

        Without this, Word falls back to its own app-wide display
        preference (often "Simple Markup"), which hides inline insertions
        and deletions a reviewer needs to see.
        """
        el = ET.Element(_tag(W, "revisionView"))
        for attr in ("insDel", "formatting", "inkAnnotations", "markup"):
            el.set(_tag(W, attr), "1")
        self._settings_insert(el)

    def protect(self, edit: str) -> None:
        """Lock the document to comments or tracked changes (no password)."""
        el = ET.Element(_tag(W, "documentProtection"))
        el.set(_tag(W, "edit"), edit)
        el.set(_tag(W, "enforcement"), "1")
        self._settings_insert(el)

    @property
    def protection(self) -> str | None:
        """The edit restriction in force, or None if none or unenforced."""
        settings = ET.fromstring(self.parts["word/settings.xml"])
        el = settings.find(_tag(W, "documentProtection"))
        if el is None or el.get(_tag(W, "enforcement")) != "1":
            return None
        return el.get(_tag(W, "edit"))

    @property
    def paragraph_texts(self) -> list[str]:
        """Each paragraph's text, including those in tables, without what's
        been deleted, in the order a comment's ``paragraph_n`` counts them.
        """
        return [
            "".join(
                t.text or ""
                for t in p.iter(_tag(W, "t"))
                if not _in(self._parents, t, p, _tag(W, "del"))
            )
            for p in self.doc.iter(_tag(W, "p"))
        ]

    @property
    def paragraphs_with_images(self) -> set[int]:
        """Which of ``paragraph_texts`` have an image in them."""
        return {
            n
            for n, p in enumerate(self.doc.iter(_tag(W, "p")))
            if next(p.iter(_tag(W, "drawing")), None) is not None
        }

    @property
    def comments(self) -> list[Comment]:
        data = self.parts.get("word/comments.xml")
        if data is None:
            return []
        threads: dict[str, tuple[str | None, bool]] = {}
        ex = self.parts.get("word/commentsExtended.xml")
        if ex is not None:
            for c in ET.fromstring(ex).iter(_tag(W15, "commentEx")):
                threads[c.get(_tag(W15, "paraId"), "")] = (
                    c.get(_tag(W15, "paraIdParent")),
                    c.get(_tag(W15, "done")) == "1",
                )
        # Which bookmark each comment range lands in: the paragraph's own,
        # else the last one seen
        anchors: dict[str, str | None] = {}
        ranges: dict[str, list[str]] = {}
        whole: dict[str, str] = {}
        offsets: dict[str, int] = {}
        paragraph_ns: dict[str, int] = {}
        bookmarks: list[str | None] = []
        current = None
        for n, p in enumerate(self.doc.iter(_tag(W, "p"))):
            own = next(
                (
                    b.get(_tag(W, "name"))
                    for b in p.iter(_tag(W, "bookmarkStart"))
                    if b.get(_tag(W, "name"), "").startswith(BOOKMARK_PREFIX)
                ),
                None,
            )
            bookmarks.append(own)
            current = own or current
            open_ids: set[str] = set()
            para_text: list[str] = []
            for el in p.iter():
                cid = el.get(_tag(W, "id"), "")
                if el.tag == _tag(W, "commentRangeStart"):
                    anchors[cid] = current
                    open_ids.add(cid)
                    ranges.setdefault(cid, [])
                    paragraph_ns[cid] = n
                    offsets[cid] = len("".join(para_text))
                elif el.tag == _tag(W, "commentRangeEnd"):
                    open_ids.discard(cid)
                elif el.tag == _tag(W, "commentReference"):
                    anchors.setdefault(cid, current)
                    paragraph_ns.setdefault(cid, n)
                elif el.tag == _tag(W, "t") and not _in(
                    self._parents, el, p, _tag(W, "del")
                ):
                    para_text.append(el.text or "")
                    for oid in open_ids:
                        ranges[oid].append(el.text or "")
            for oid in list(ranges):
                whole.setdefault(oid, "".join(para_text))
        out = []
        assignees = self._comment_assignees()
        for c in ET.fromstring(data).iter(_tag(W, "comment")):
            # Word knows a comment by its last paragraph
            para_ids = [
                p.get(_tag(W14, "paraId"), "") for p in c.iter(_tag(W, "p"))
            ]
            para_id = para_ids[-1] if para_ids else ""
            parent, done = threads.get(para_id, (None, False))
            text = normalize(
                " ".join(
                    "".join(t.text or "" for t in p.iter(_tag(W, "t")))
                    for p in c.iter(_tag(W, "p"))
                )
            )
            cid = c.get(_tag(W, "id"), "")
            # A range covering the whole paragraph says nothing extra;
            # otherwise say which occurrence of the text it is
            raw = "".join(ranges.get(cid, []))
            highlight: str | None = normalize(raw) or None
            occ = 0
            if highlight == normalize(whole.get(cid, "")):
                highlight = None
            elif highlight:
                before = whole.get(cid, "")[: offsets.get(cid, 0)]
                occ = before.count(raw) if raw else 0
            out.append(
                Comment(
                    author=c.get(_tag(W, "author"), ""),
                    date=c.get(_tag(W, "date")),
                    text=text,
                    para_id=para_id,
                    parent_id=parent,
                    done=done,
                    bookmark=anchors.get(cid),
                    highlight=highlight,
                    highlight_occ=occ,
                    paragraph_n=paragraph_ns.get(cid),
                    paragraph_offset=offsets.get(cid, 0),
                    assignee=assignees.get(para_id),
                    next_bookmark=next(
                        (b for b in bookmarks[paragraph_ns[cid] :] if b), None
                    )
                    if cid in paragraph_ns
                    and bookmarks[paragraph_ns[cid]] is None
                    else None,
                )
            )
        # Resolved is recorded on the root; replies inherit it, while one
        # can assign the thread
        by_id = {cm.para_id: cm for cm in out}
        for cm in out:
            top = cm
            while top.parent_id and top.parent_id in by_id:
                top = by_id[top.parent_id]
            cm.done = top.done
            if cm is not top and cm.assignee:
                top.assignee, cm.assignee = cm.assignee, None
        return out

    def _comment_assignees(self) -> dict[str, str]:
        """Who each comment assigns its thread to, by email, by the ID of
        its last paragraph.
        """
        ids = self.parts.get("word/commentsIds.xml")
        tasks = self.parts.get("word/tasks.xml")
        if ids is None or tasks is None:
            return {}
        # Tasks count in decimal what comments have in hexadecimal
        para_ids = {}
        for el in ET.fromstring(ids).iter(_tag(W16CID, "commentId")):
            try:
                n = int(el.get(_tag(W16CID, "durableId"), ""), 16)
            except ValueError:
                continue
            para_ids[n] = el.get(_tag(W16CID, "paraId"), "")
        out: dict[str, str] = {}
        for task in ET.fromstring(tasks).iter(_tag(TASKS, "Task")):
            anchor = task.find(
                f"{_tag(TASKS, 'Anchor')}/{_tag(TASKS, 'Comment')}"
            )
            assignee = None
            # Its history, oldest first
            for event in task.iter(_tag(TASKS, "Event")):
                assign = event.find(_tag(TASKS, "Assign"))
                if assign is not None:
                    assignee = assign.get("userId") or None
                elif event.find(_tag(TASKS, "UnassignAll")) is not None:
                    assignee = None
            try:
                n = int(anchor.get("id", "")) if anchor is not None else -1
            except ValueError:
                continue
            # Word's own user IDs aren't always emails
            if n in para_ids and assignee and "@" in assignee:
                out[para_ids[n]] = assignee.split("::")[-1]
        return out

    def even_margins(self) -> None:
        """Give sections that share a page the same side margins, moving a
        narrower section's extra margin into its paragraphs' indents.

        Word's PDF import sets off a title block with wide margins and a
        continuous break, which Word can show but LibreOffice can't: it
        takes one page's margins for everything on it.
        """
        wp = (
            "{http://schemas.openxmlformats.org/drawingml/2006/"
            "wordprocessingDrawing}"
        )
        body = self.doc.find(_tag(W, "body"))
        if body is None:
            return
        # Body elements by the section they end up in
        sections: list[tuple[ET.Element, list[ET.Element]]] = []
        members: list[ET.Element] = []
        for child in list(body):
            if child.tag == _tag(W, "sectPr"):
                sections.append((child, members))
                continue
            members.append(child)
            sect = child.find(f"{_tag(W, 'pPr')}/{_tag(W, 'sectPr')}")
            if sect is not None:
                sections.append((sect, members))
                members = []
        # Runs of sections that continue on the same page
        runs: list[list[tuple[ET.Element, list[ET.Element]]]] = []
        for sect, els in sections:
            kind = sect.find(_tag(W, "type"))
            if (
                runs
                and kind is not None
                and kind.get(_tag(W, "val")) == ("continuous")
            ):
                runs[-1].append((sect, els))
            else:
                runs.append([(sect, els)])

        def margin(sect: ET.Element, side: str) -> int:
            mar = sect.find(_tag(W, "pgMar"))
            return (
                int(mar.get(_tag(W, side), "1440"))
                if mar is not None
                else 1440
            )

        for run in runs:
            if len(run) < 2:
                continue
            target = {
                side: min(margin(s, side) for s, _ in run)
                for side in ("left", "right")
            }
            for sect, els in run:
                delta = {
                    side: margin(sect, side) - target[side] for side in target
                }
                if not any(delta.values()):
                    continue
                mar = sect.find(_tag(W, "pgMar"))
                if mar is not None:
                    for side, value in target.items():
                        mar.set(_tag(W, side), str(value))
                for el in els:
                    # A table moves as a whole, so what's inside it doesn't
                    # move again
                    for p in [el] if el.tag == _tag(W, "p") else []:
                        ppr = p.find(_tag(W, "pPr"))
                        if ppr is None:
                            ppr = ET.Element(_tag(W, "pPr"))
                            p.insert(0, ppr)
                        ind = ppr.find(_tag(W, "ind"))
                        if ind is None:
                            ind = ET.SubElement(ppr, _tag(W, "ind"))
                        for side, alt in (("left", "start"), ("right", "end")):
                            key = (
                                _tag(W, alt)
                                if ind.get(_tag(W, alt))
                                else (_tag(W, side))
                            )
                            ind.set(
                                key, str(int(ind.get(key, "0")) + delta[side])
                            )
                    for tpr in el.findall(_tag(W, "tblPr")):
                        tind = tpr.find(_tag(W, "tblInd"))
                        if tind is None:
                            tind = ET.SubElement(
                                tpr,
                                _tag(W, "tblInd"),
                                {_tag(W, "type"): "dxa"},
                            )
                        tind.set(
                            _tag(W, "w"),
                            str(
                                int(tind.get(_tag(W, "w"), "0"))
                                + delta["left"]
                            ),
                        )
                    # Floating pictures placed from the margin stay put
                    for pos in el.iter(f"{wp}positionH"):
                        off = pos.find(f"{wp}posOffset")
                        if off is not None and pos.get("relativeFrom") in (
                            "margin",
                            "column",
                        ):
                            off.text = str(
                                int(off.text or "0") + 635 * delta["left"]
                            )

    def column_width(self, el: ET.Element) -> int:
        """The width of a text column where a body element sits, in
        twentieths of a point, from the section it's in: a section ends at
        a paragraph carrying its properties, the last at the body's."""
        body = self._parents[el]
        sect = None
        for child in list(body)[list(body).index(el) :]:
            sect = child.find(f"{_tag(W, 'pPr')}/{_tag(W, 'sectPr')}")
            if child.tag == _tag(W, "sectPr"):
                sect = child
            if sect is not None:
                break
        if sect is None:
            return 9360
        size, mar = sect.find(_tag(W, "pgSz")), sect.find(_tag(W, "pgMar"))
        if size is None or mar is None:
            return 9360
        width = int(size.get(_tag(W, "w"), "12240")) - sum(
            int(mar.get(_tag(W, side), "1440")) for side in ("left", "right")
        )
        cols = sect.find(_tag(W, "cols"))
        num = int(cols.get(_tag(W, "num"), "1")) if cols is not None else 1
        space = (
            int(cols.get(_tag(W, "space"), "720")) if cols is not None else 0
        )
        return (width - space * (num - 1)) // num

    def insert_equations(
        self,
        before: ET.Element,
        rows: list[tuple[ET.Element, str | None, str]],
        first_bid: int,
        keep: dict[int, list[tuple[str, str]]] | None = None,
    ) -> None:
        """Insert display equations before a body element as a borderless
        table of (math, number, bookmark name) rows, which Word and
        LibreOffice both lay out like LaTeX: centered, numbered at right.
        ``keep`` is bookmarks, as (name, ID) by row, from what the
        equations replace, so links to them still land.
        """
        width = self.column_width(before)
        side = width // 8
        cols = [side, width - 2 * side, side]
        tbl = ET.Element(_tag(W, "tbl"))
        pr = ET.SubElement(tbl, _tag(W, "tblPr"))
        ET.SubElement(pr, _tag(W, "tblW"), {_tag(W, "w"): str(width)}).set(
            _tag(W, "type"), "dxa"
        )
        borders = ET.SubElement(pr, _tag(W, "tblBorders"))
        for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
            ET.SubElement(borders, _tag(W, edge), {_tag(W, "val"): "nil"})
        ET.SubElement(pr, _tag(W, "tblLayout"), {_tag(W, "type"): "fixed"})
        grid = ET.SubElement(tbl, _tag(W, "tblGrid"))
        for w in cols:
            ET.SubElement(grid, _tag(W, "gridCol"), {_tag(W, "w"): str(w)})
        for i, (math, number, name) in enumerate(rows):
            tr = ET.SubElement(tbl, _tag(W, "tr"))
            for j, w in enumerate(cols):
                tc = ET.SubElement(tr, _tag(W, "tc"))
                tcpr = ET.SubElement(tc, _tag(W, "tcPr"))
                ET.SubElement(
                    tcpr, _tag(W, "tcW"), {_tag(W, "w"): str(w)}
                ).set(_tag(W, "type"), "dxa")
                ET.SubElement(
                    tcpr, _tag(W, "vAlign"), {_tag(W, "val"): "center"}
                )
                p = ET.SubElement(tc, _tag(W, "p"))
                ppr = ET.SubElement(p, _tag(W, "pPr"))
                ET.SubElement(
                    ppr,
                    _tag(W, "spacing"),
                    {_tag(W, "before"): "60", _tag(W, "after"): "60"},
                )
                if j == 1:
                    ET.SubElement(
                        ppr, _tag(W, "jc"), {_tag(W, "val"): "center"}
                    )
                    # The bookmark spans the equation, since Word drops an
                    # empty one beside it
                    marks = [(name, str(first_bid + i))]
                    marks += (keep or {}).get(i, [])
                    for mark, bid in marks:
                        ET.SubElement(
                            p,
                            _tag(W, "bookmarkStart"),
                            {_tag(W, "id"): bid, _tag(W, "name"): mark},
                        )
                    ET.SubElement(p, _tag(M, "oMathPara")).append(math)
                    for _, bid in marks:
                        ET.SubElement(
                            p, _tag(W, "bookmarkEnd"), {_tag(W, "id"): bid}
                        )
                elif j == 2 and number:
                    ET.SubElement(
                        ppr, _tag(W, "jc"), {_tag(W, "val"): "right"}
                    )
                    r = ET.SubElement(p, _tag(W, "r"))
                    ET.SubElement(r, _tag(W, "t")).text = f"({number})"
        body = self._parents[before]
        body.insert(list(body).index(before), tbl)
        self._parents = {c: p for p in self.doc.iter() for c in p}

    def equations(
        self, names: list[str]
    ) -> dict[str, tuple[ET.Element | None, list[str] | None]]:
        """The equation after each named bookmark, and who has tracked
        changes pending in its paragraph, or None if none are. Word moves
        a bookmark at the start of a table cell out of the paragraph, so
        this goes by document order rather than paragraph."""
        out: dict[str, tuple[ET.Element | None, list[str] | None]] = {
            n: (None, None) for n in names
        }
        waiting: list[str] = []
        for el in self.doc.iter():
            if el.tag == _tag(W, "bookmarkStart"):
                name = el.get(_tag(W, "name"), "")
                if name in out:
                    waiting.append(name)
            elif el.tag == _tag(M, "oMath") and waiting:
                para = el
                while para.tag != _tag(W, "p") and para in self._parents:
                    para = self._parents[para]
                marks = [
                    e
                    for e in para.iter()
                    if e.tag in (_tag(W, "ins"), _tag(W, "del"))
                ]
                authors = (
                    list(
                        dict.fromkeys(
                            e.get(_tag(W, "author"), "") for e in marks
                        )
                    )
                    if marks
                    else None
                )
                for name in waiting:
                    out[name] = (el, authors)
                waiting = []
        return out

    # Parts of a run's content that read as one character each: pictures
    # and other objects, which is how Word may render inline math
    _OBJECT_TAGS = frozenset(
        [
            _tag(W, "drawing"),
            _tag(W, "pict"),
            _tag(W, "object"),
            "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
            "AlternateContent",
        ]
    )

    def _runs(self, para: ET.Element) -> list[ET.Element]:
        """The paragraph's runs in order, including those in hyperlinks."""
        out = []
        for child in para:
            if child.tag == _tag(W, "r"):
                out.append(child)
            elif child.tag == _tag(W, "hyperlink"):
                out.extend(r for r in child if r.tag == _tag(W, "r"))
        return out

    def _run_text(self, run: ET.Element) -> str:
        parts = []
        for c in run:
            if c.tag == _tag(W, "t"):
                parts.append(c.text or "")
            elif c.tag in (_tag(W, "tab"), _tag(W, "br"), _tag(W, "cr")):
                parts.append(" ")
            elif c.tag in self._OBJECT_TAGS:
                parts.append("\ufffc")
        return "".join(parts)

    def linear_text(self, para: ET.Element) -> str:
        """The paragraph's text with each picture or object as U+FFFC, so
        offsets into it can say where a range of runs starts and ends."""
        return "".join(self._run_text(r) for r in self._runs(para))

    def insert_text(self, para: ET.Element, offset: int, text: str) -> bool:
        """Insert text at a linear text offset, in the run before it; False
        if no text run ends or spans there."""
        pos = 0
        for run in self._runs(para):
            for c in run:
                if c.tag == _tag(W, "t"):
                    n = len(c.text or "")
                else:
                    n = int(
                        c.tag in (_tag(W, "tab"), _tag(W, "br"), _tag(W, "cr"))
                        or c.tag in self._OBJECT_TAGS
                    )
                if c.tag == _tag(W, "t") and pos < offset <= pos + n:
                    cut = offset - pos
                    c.text = (c.text or "")[:cut] + text + (c.text or "")[cut:]
                    # Else Word drops a space at either end on reading it
                    c.set(
                        XML_SPACE,
                        "preserve",
                    )
                    return True
                pos += n
        return False

    def _split_at(self, para: ET.Element, offset: int) -> None:
        """Split the run spanning a linear text offset, so a run boundary
        falls there."""
        pos = 0
        for run in self._runs(para):
            length = len(self._run_text(run))
            if pos < offset < pos + length:
                parent = self._parents[run]
                left, right = copy.deepcopy(run), copy.deepcopy(run)
                for part, keep_left in ((left, True), (right, False)):
                    at = pos
                    for c in list(part):
                        if c.tag == _tag(W, "rPr"):
                            continue
                        text = (
                            (c.text or "")
                            if c.tag == _tag(W, "t")
                            else self._run_text(_wrap(c))
                        )
                        n = len(text)
                        cut = offset - at
                        if c.tag == _tag(W, "t") and 0 < cut < n:
                            c.text = text[:cut] if keep_left else text[cut:]
                            c.set(
                                XML_SPACE,
                                "preserve",
                            )
                        elif (at + n <= offset) != keep_left:
                            part.remove(c)
                        at += n
                idx = list(parent).index(run)
                parent.remove(run)
                parent.insert(idx, right)
                parent.insert(idx, left)
                self._parents = {c: p for p in self.doc.iter() for c in p}
                return
            pos += length

    def replace_range(
        self,
        para: ET.Element,
        start: int,
        end: int,
        element: ET.Element | None,
    ) -> bool:
        """Replace what spans a range of the paragraph's linear text with an
        element, e.g., an equation, or with nothing; False if the range
        crosses a hyperlink or holds nothing."""
        self._split_at(para, end)
        self._split_at(para, start)
        inside, pos = [], 0
        for run in self._runs(para):
            length = len(self._run_text(run))
            if length and start <= pos and pos + length <= end:
                inside.append(run)
            pos += length
        if not inside or any(self._parents[r] is not para for r in inside):
            return False
        if element is not None:
            para.insert(list(para).index(inside[0]), element)
        for run in inside:
            para.remove(run)
        self._parents = {c: p for p in self.doc.iter() for c in p}
        return True

    def prune_media(self) -> None:
        """Drop images the document body no longer shows, as Word would on
        saving, so they don't read as figures changed in review."""
        name = "word/_rels/document.xml.rels"
        rels = _parse(self.parts[name])
        used = {
            v
            for el in self.doc.iter()
            for k, v in el.attrib.items()
            if k.startswith(f"{{{REL}}}")
        }
        others = b"".join(
            data
            for n, data in self.parts.items()
            if n.endswith(".rels") and n != name
        )
        for rel in list(rels):
            target = rel.get("Target", "")
            if (
                rel.get("Type") != f"{REL}/image"
                or rel.get("Id") in used
                or rel.get("TargetMode") == "External"
            ):
                continue
            rels.remove(rel)
            part = "word/" + target.removeprefix("/word/").removeprefix("/")
            if target.encode() not in others:
                self.parts.pop(part, None)
        self.parts[name] = _dump(rels, self.parts[name])

    def move_out(self, el: ET.Element, unit: ET.Element, after: bool) -> None:
        """Move an element out of a body element, e.g., a table, to just
        before or after it."""
        self._parents[el].remove(el)
        body = self._parents[unit]
        body.insert(list(body).index(unit) + after, el)
        self._parents = {c: p for p in self.doc.iter() for c in p}

    def remove(self, el: ET.Element) -> None:
        """Remove a body element, keeping a section break it carries."""
        parent = self._parents[el]
        sect = el.find(f"{_tag(W, 'pPr')}/{_tag(W, 'sectPr')}")
        if sect is not None:
            for child in list(el):
                if child.tag != _tag(W, "pPr"):
                    el.remove(child)
            return
        parent.remove(el)

    def trim_start(self, para: ET.Element, count: int) -> None:
        """Drop the first ``count`` characters of a paragraph's text."""
        for t in para.iter(_tag(W, "t")):
            if count <= 0:
                break
            text = t.text or ""
            t.text, count = text[count:], count - len(text)

    def _split_run(self, para: ET.Element, offset: int) -> int:
        """Split the run containing text offset ``offset`` so a marker can
        go there; returns the child index the marker goes at."""
        pos = 0
        for i, run in enumerate(list(para)):
            if run.tag != _tag(W, "r"):
                continue
            text = "".join(t.text or "" for t in run.iter(_tag(W, "t")))
            if pos + len(text) <= offset:
                pos += len(text)
                continue
            if pos == offset:
                return i
            cut = offset - pos
            first = copy.deepcopy(run)
            for t in first.iter(_tag(W, "t")):
                t.text = (t.text or "")[:cut]
                t.set(XML_SPACE, "preserve")
            for t in run.iter(_tag(W, "t")):
                t.text = (t.text or "")[cut:]
                t.set(XML_SPACE, "preserve")
            para.insert(i, first)
            return i + 1
        return len(para)

    def add_comments(
        self,
        threads: list[list[tuple[str, str]]],
        paras: list[ET.Element],
        highlights: list[tuple[str, int] | None] | None = None,
        resolved: list[bool] | None = None,
    ) -> None:
        """Attach comment threads, each a list of (author, text), to
        paragraphs; ``paras[i]`` anchors ``threads[i]``, around the given
        occurrence of ``highlights[i]`` if that text is found, else the
        whole paragraph."""
        if not threads:
            return
        highlights = highlights or [None] * len(threads)
        resolved = resolved or [False] * len(threads)
        # Append to whatever comments the document already has
        existing = self.parts.get("word/comments.xml")
        comments = (
            _parse(existing)
            if existing is not None
            else ET.Element(_tag(W, "comments"))
        )
        existing_ex = self.parts.get("word/commentsExtended.xml")
        extended = (
            _parse(existing_ex)
            if existing_ex is not None
            else ET.Element(_tag(W15, "commentsEx"))
        )
        cid = 1 + max(
            (
                int(c.get(_tag(W, "id"), "0"))
                for c in comments.iter(_tag(W, "comment"))
            ),
            default=-1,
        )
        for thread, para, highlight, done in zip(
            threads, paras, highlights, resolved
        ):
            parent_pid = None
            para_text = "".join(t.text or "" for t in para.iter(_tag(W, "t")))
            at = -1
            if highlight:
                text, occ = highlight
                at = -1
                for _ in range(occ + 1):
                    at = para_text.find(text, at + 1)
                    if at < 0:
                        break
                highlight = (text, occ) if at >= 0 else None
            for author, text in thread:
                pid = f"{0x7C000000 + cid:08X}"
                c = ET.SubElement(comments, _tag(W, "comment"))
                c.set(_tag(W, "id"), str(cid))
                c.set(_tag(W, "author"), author)
                p = ET.SubElement(c, _tag(W, "p"))
                p.set(_tag(W14, "paraId"), pid)
                r = ET.SubElement(p, _tag(W, "r"))
                ET.SubElement(r, _tag(W, "annotationRef"))
                r = ET.SubElement(p, _tag(W, "r"))
                t = ET.SubElement(r, _tag(W, "t"))
                t.text = text
                ex = ET.SubElement(extended, _tag(W15, "commentEx"))
                ex.set(_tag(W15, "paraId"), pid)
                if parent_pid:
                    ex.set(_tag(W15, "paraIdParent"), parent_pid)
                ex.set(_tag(W15, "done"), "1" if done else "0")
                # Range around the paragraph's runs
                start = ET.Element(_tag(W, "commentRangeStart"))
                start.set(_tag(W, "id"), str(cid))
                end = ET.Element(_tag(W, "commentRangeEnd"))
                end.set(_tag(W, "id"), str(cid))
                ref_run = ET.Element(_tag(W, "r"))
                ref = ET.SubElement(ref_run, _tag(W, "commentReference"))
                ref.set(_tag(W, "id"), str(cid))
                if at >= 0 and highlight:
                    para.insert(
                        self._split_run(para, at + len(highlight[0])), end
                    )
                    para.insert(self._split_run(para, at), start)
                    para.append(ref_run)
                else:
                    # After the paragraph properties and any bookmarks
                    idx = 0
                    for i, child in enumerate(para):
                        if child.tag in (
                            _tag(W, "pPr"),
                            _tag(W, "bookmarkStart"),
                            _tag(W, "bookmarkEnd"),
                        ):
                            idx = i + 1
                    para.insert(idx, start)
                    para.append(end)
                    para.append(ref_run)
                parent_pid = parent_pid or pid
                cid += 1
        self.parts["word/comments.xml"] = _dump(comments, existing)
        self.parts["word/commentsExtended.xml"] = _dump(extended, existing_ex)
        self._add_rel("comments", "comments.xml")
        self._add_rel(COMMENTS_EX_TYPE, "commentsExtended.xml", full=True)
        self._ensure_override("/word/comments.xml", COMMENTS_CT)
        self._ensure_override("/word/commentsExtended.xml", COMMENTS_EX_CT)

    def _add_rel(self, kind: str, target: str, full: bool = False) -> None:
        name = "word/_rels/document.xml.rels"
        rels = _parse(self.parts[name])
        rtype = kind if full else f"{REL}/{kind}"
        for r in rels:
            if r.get("Type") == rtype and r.get("Target") == target:
                return
        rel = ET.SubElement(rels, _tag(PKG_REL, "Relationship"))
        rel.set("Id", f"rIdCk{len(rels)}")
        rel.set("Type", rtype)
        rel.set("Target", target)
        self.parts[name] = _dump(rels, self.parts[name])

    def _content_types(self) -> ET.Element:
        return _parse(self.parts["[Content_Types].xml"])

    def _save_content_types(self, root: ET.Element) -> None:
        self.parts["[Content_Types].xml"] = _dump(
            root, self.parts["[Content_Types].xml"]
        )

    def _ensure_default_ct(self, ext: str, ctype: str) -> None:
        ns = "http://schemas.openxmlformats.org/package/2006/content-types"
        root = self._content_types()
        if any(
            d.get("Extension") == ext for d in root.iter(_tag(ns, "Default"))
        ):
            return
        el = ET.SubElement(root, _tag(ns, "Default"))
        el.set("Extension", ext)
        el.set("ContentType", ctype)
        self._save_content_types(root)

    def _ensure_override(self, part: str, ctype: str) -> None:
        ns = "http://schemas.openxmlformats.org/package/2006/content-types"
        root = self._content_types()
        if any(
            o.get("PartName") == part for o in root.iter(_tag(ns, "Override"))
        ):
            return
        el = ET.SubElement(root, _tag(ns, "Override"))
        el.set("PartName", part)
        el.set("ContentType", ctype)
        self._save_content_types(root)


def find_soffice() -> str | None:
    """LibreOffice's command, from ``PATH`` or where it installs itself."""
    import shutil

    found = shutil.which("soffice") or shutil.which("libreoffice")
    if found is not None:
        return found
    candidates = [
        "/Applications/LibreOffice.app/Contents/MacOS/soffice",
        os.path.expandvars(
            "%ProgramFiles%\\LibreOffice\\program\\soffice.exe"
        ),
    ]
    return next((c for c in candidates if os.path.isfile(c)), None)


def libreoffice_has_math(soffice: str) -> bool:
    """Whether LibreOffice has its Math component, without which equations
    come out empty.

    Only Linux distributions package it separately, so only there can it be
    missing.
    """
    if not sys.platform.startswith("linux"):
        return True
    program = os.path.dirname(os.path.realpath(soffice))
    try:
        names = os.listdir(program)
    except OSError:
        return True
    return any(name.startswith("libsmlo.") for name in names)


def _link_into_objects(content: str) -> str:
    """Point links into embedded objects at the objects themselves.

    TeX4ht puts each equation in an object of its own and links a
    reference to it to an anchor inside, e.g., ``main-m7.4om#x7-3001r2``,
    which Word can't follow, so LibreOffice writes it out as a path to a
    file in the build directory. A bookmark of that name beside the object
    in the main text makes it an ordinary link within the document.
    """

    def relink(m: re.Match) -> str:
        name, anchor = m.group("name"), m.group("anchor")
        if name not in objects:
            return str(m.group(0))
        anchors.setdefault(name, set()).add(anchor)
        return f"{m.group('attr')}{m.group('q')}#{anchor}{m.group('q')}"

    def mark(m: re.Match) -> str:
        names = sorted(anchors.get(m.group("name"), ()))
        marks = "".join(f"<text:bookmark text:name='{a}'/>" for a in names)
        return marks + str(m.group(0))

    frame_re = re.compile(
        r"<draw:frame\b(?:(?!</draw:frame>).)*?<draw:object\b[^>]*?"
        r"xlink:href=['\"]\./(?P<name>[^'\"/]+)['\"]",
        flags=re.S,
    )
    objects = {m.group("name") for m in frame_re.finditer(content)}
    anchors: dict[str, set[str]] = {}
    content = re.sub(
        r"(?P<attr><text:a\b[^>]*?xlink:href=)(?P<q>['\"])"
        r"(?P<name>[^'\"#/]+)\.[^'\"#./]+#(?P<anchor>[^'\"]+)(?P=q)",
        relink,
        content,
    )
    return frame_re.sub(mark, content)


def odt_to_docx(odt_path: str, docx_path: str) -> None:
    """Convert an OpenDocument text to .docx with LibreOffice."""
    import shutil
    import tempfile
    from pathlib import Path

    soffice = find_soffice()
    if soffice is None:
        raise RuntimeError("Converting to Word requires LibreOffice")
    with tempfile.TemporaryDirectory() as tmp:
        # A copy with its links fixed up, leaving the original as made
        src = os.path.join(tmp, "src", Path(odt_path).name)
        os.makedirs(os.path.dirname(src))
        with (
            zipfile.ZipFile(odt_path) as zin,
            zipfile.ZipFile(src, "w") as zout,
        ):
            for item in zin.infolist():
                data = zin.read(item)
                if item.filename == "content.xml":
                    data = _link_into_objects(data.decode("utf-8")).encode(
                        "utf-8"
                    )
                zout.writestr(item, data)
        odt_path = src
        # A profile of its own, since a LibreOffice already open would take
        # the job and exit without doing it
        res = subprocess.run(
            [
                soffice,
                f"-env:UserInstallation={Path(tmp, 'profile').as_uri()}",
                "--headless",
                "--convert-to",
                "docx:MS Word 2007 XML",
                "--outdir",
                tmp,
                os.path.abspath(odt_path),
            ],
            capture_output=True,
            text=True,
        )
        out = os.path.join(tmp, Path(odt_path).stem + ".docx")
        if not os.path.isfile(out):
            raise RuntimeError(
                "LibreOffice could not convert the document: "
                + (res.stderr or res.stdout).strip()
            )
        shutil.move(out, docx_path)


def flatten_heavy_figures(
    pdf_path: str, out_path: str, max_segments: int = 50_000, dpi: int = 200
) -> int:
    """Write a copy of a PDF with each figure drawn with more than
    ``max_segments`` path segments, e.g., a dense scatter plot, replaced by
    an image of it, unless there are none, returning how many there were.
    """
    import pypdfium2 as pdfium
    import pypdfium2.raw as pdfium_c

    def segments(obj: Any) -> int:
        kind = pdfium_c.FPDFPageObj_GetType(obj)
        if kind == pdfium_c.FPDF_PAGEOBJ_PATH:
            return max(int(pdfium_c.FPDFPath_CountSegments(obj)), 0)
        if kind == pdfium_c.FPDF_PAGEOBJ_FORM:
            return sum(
                segments(pdfium_c.FPDFFormObj_GetObject(obj, i))
                for i in range(pdfium_c.FPDFFormObj_CountObjects(obj))
            )
        return 0

    src = pdfium.PdfDocument(pdf_path)
    # Where each page of the copy comes from
    sources: list[tuple[Any, int]] = []
    edited_docs = []
    count = 0
    scale = dpi / 72
    try:
        for page_index in range(len(src)):
            sources.append((src, page_index))
            objs = list(src[page_index].get_objects(max_depth=1))
            heavy = [
                i for i, o in enumerate(objs) if segments(o.raw) > max_segments
            ]
            if not heavy:
                continue
            kinds = [pdfium_c.FPDFPageObj_GetType(o.raw) for o in objs]
            edit = pdfium.PdfDocument.new()
            edit.import_pages(src, pages=[page_index])
            page = edit[0]
            page_objs = list(page.get_objects(max_depth=1))
            replaced = 0
            for i in heavy:
                # Drawn alone on an unrotated copy of the page, so nothing
                # overlapping it ends up in its image
                scratch = pdfium.PdfDocument.new()
                scratch.import_pages(src, pages=[page_index])
                spage = scratch[0]
                for j, o in enumerate(list(spage.get_objects(max_depth=1))):
                    if j != i:
                        spage.remove_obj(o)
                        o.close()
                spage.gen_content()
                spage.set_rotation(0)
                # On a transparent background, so what's under it still
                # shows
                image = spage.render(
                    scale=scale,  # pyright: ignore[reportArgumentType]
                    may_draw_forms=False,
                    fill_color=(255, 255, 255, 0),
                ).to_pil()
                scratch.close()
                # Cropped to what's drawn, since a figure's bounds can reach
                # far past its clipping
                box = image.getchannel("A").getbbox()
                if box is None:
                    continue
                image = image.crop(box)
                crop = page.get_cropbox()
                assert crop is not None
                cl, _, _, ct = crop
                left, top = cl + box[0] / scale, ct - box[1] / scale
                width, height = image.width / scale, image.height / scale
                # Put where the figure was in the page's drawing order, which
                # Word may read it in
                img = pdfium_c.FPDFPageObj_NewImageObj(edit)
                bitmap = pdfium.PdfBitmap.from_pil(image)
                pdfium_c.FPDFImageObj_SetBitmap(None, 0, img, bitmap)
                pdfium_c.FPDFImageObj_SetMatrix(
                    img, width, 0, 0, height, left, top - height
                )
                page.remove_obj(page_objs[i])
                page_objs[i].close()
                pdfium_c.FPDFPage_InsertObjectAtIndex(page, img, i)
                kinds[i] = pdfium_c.FPDF_PAGEOBJ_IMAGE
                replaced += 1
            if not replaced:
                edit.close()
                continue
            page.gen_content()
            data = io.BytesIO()
            edit.save(data)
            edit.close()
            edited = pdfium.PdfDocument(data.getvalue())
            edited_docs.append(edited)
            # pdfium can't write some text back, e.g., in Type 3 fonts, so a
            # page that loses any is left as it was
            if [
                pdfium_c.FPDFPageObj_GetType(o.raw)
                for o in edited[0].get_objects(max_depth=1)
            ] != kinds:
                continue
            sources[-1] = (edited, 0)
            count += replaced
        if count:
            out = pdfium.PdfDocument.new()
            for doc, i in sources:
                out.import_pages(doc, pages=[i])
            out.save(out_path)
            out.close()
    finally:
        for doc in edited_docs:
            doc.close()
        src.close()
    return count


def pdf_to_docx(pdf_path: str, docx_path: str) -> None:
    """Convert a PDF to .docx with Word's own importer."""
    import tempfile
    from pathlib import Path

    pdf_path, docx_path = os.path.abspath(pdf_path), os.path.abspath(docx_path)
    # Word won't save over a document it has open, so write beside the
    # target and move into place
    tmp_path = docx_path.removesuffix(".docx") + ".tmp.docx"
    # Word's import on macOS fails on figures drawn with very many points,
    # so it gets a copy with those as images, as it would make them anyway,
    # in a file of its own, so it's never the PDF itself
    fd, light_path = tempfile.mkstemp(
        prefix=Path(docx_path).stem + "-",
        suffix=".pdf",
        dir=os.path.dirname(docx_path),
    )
    os.close(fd)
    try:
        if flatten_heavy_figures(pdf_path, light_path):
            pdf_path = light_path
        if sys.platform == "darwin":
            name = os.path.basename(pdf_path)
            script = (
                # A long paper can take Word longer than AppleScript's default
                # two minutes to import
                "with timeout of 600 seconds\n"
                'tell application "Microsoft Word"\n'
                "set display alerts to alerts none\n"
                f'open (POSIX file "{pdf_path}")\n'
                # The import runs after open returns; wait for the document
                "repeat 1200 times\n"
                f'if exists document "{name}" then exit repeat\n'
                "delay 0.1\n"
                "end repeat\n"
                f'if not (exists document "{name}") then '
                'error "calkit: not opened"\n'
                f'set doc to document "{name}"\n'
                f'save as doc file name "{tmp_path}" file format format document\n'
                # Found by name among the open documents, since saving breaks
                # the reference, Word may not find it by name directly, and
                # the active document may be another the user switched to
                "repeat with d in (get documents)\n"
                f'if name of d is "{os.path.basename(tmp_path)}" then '
                "close d saving no\n"
                "end repeat\n"
                "end tell\n"
                "end timeout"
            )
            res = subprocess.run(
                ["osascript", "-e", script], capture_output=True, text=True
            )
            if "calkit: not opened" in res.stderr:
                raise RuntimeError(
                    "Word could not import the PDF. Its PDF import on macOS "
                    "goes through an online service, so it needs an internet "
                    "connection, and that service can fail on a large or "
                    "complex PDF. Dismiss any dialog Word is showing before "
                    "trying again."
                )
            if res.returncode != 0:
                raise RuntimeError(
                    "Word could not convert the PDF: "
                    + res.stderr.strip().split(": ", 1)[-1]
                )
        elif sys.platform == "win32":
            import win32com.client  # type: ignore[import-not-found]

            # Reuse a running Word rather than quitting one the user has open
            try:
                word = win32com.client.GetActiveObject("Word.Application")
                started = False
            except Exception:
                word = win32com.client.Dispatch("Word.Application")
                started = True
            word.DisplayAlerts = 0
            doc = None
            try:
                doc = word.Documents.Open(pdf_path, ConfirmConversions=False)
                # Word's PDF reconstruction leaves the doc protected/marked
                # final, which blocks editing and commenting; macOS's import
                # doesn't.
                if doc.ProtectionType != -1:  # wdNoProtection
                    doc.Unprotect()
                doc.Final = False
                doc.ReadOnlyRecommended = False
                doc.SaveAs2(tmp_path, FileFormat=12)
            finally:
                if doc is not None:
                    doc.Close(False)
                if started:
                    word.Quit()
        else:
            raise RuntimeError(
                "Converting PDF to Word requires Word on macOS or Windows"
            )
    finally:
        os.remove(light_path)
    os.replace(tmp_path, docx_path)


def pdf_to_png(pdf_path: str, png_path: str, dpi: int = 200) -> bool:
    """Draw a PDF's first page as a PNG, which Word can show, with whatever
    can draw it here, returning whether one could.
    """
    import shutil

    try:
        import importlib

        # Optional, so not a dependency
        pypdfium2 = importlib.import_module("pypdfium2")
        page = pypdfium2.PdfDocument(pdf_path)[0]
        page.render(scale=dpi / 72).to_pil().save(png_path)
        return True
    except Exception:
        pass
    if shutil.which("pdftoppm"):
        res = subprocess.run(
            [
                "pdftoppm",
                "-png",
                "-singlefile",
                "-r",
                str(dpi),
                pdf_path,
                png_path.removesuffix(".png"),
            ],
            capture_output=True,
        )
        if res.returncode == 0 and os.path.isfile(png_path):
            return True
    if sys.platform == "darwin" and shutil.which("sips"):
        res = subprocess.run(
            ["sips", "-s", "format", "png", pdf_path, "--out", png_path],
            capture_output=True,
        )
        if res.returncode == 0 and os.path.isfile(png_path):
            return True
    return False


def make_reference_doc() -> bytes:
    """Pandoc's reference document for Word, styled more as LaTeX sets a
    paper: a serif font throughout at 11 points, with black headings.
    """
    import io

    default = _pandoc(["--print-default-data-file", "reference.docx"], b"")
    fonts = (
        '<w:rFonts w:ascii="Cambria" w:hAnsi="Cambria" w:cs="Cambria" '
        'w:eastAsiaTheme="minorEastAsia" />'
    )
    out = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(default)) as src,
        zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst,
    ):
        for item in src.infolist():
            data = src.read(item.filename)
            if item.filename == "word/styles.xml":
                styles = data.decode("utf-8")
                styles = re.sub(r"<w:rFonts [^>]*/>", fonts, styles)
                styles = re.sub(r"<w:color [^>]*/>", "", styles)
                # Body text at 11 points, headings bold
                styles = styles.replace(
                    '<w:sz w:val="24" />\n        <w:szCs w:val="24" />',
                    '<w:sz w:val="22" />\n        <w:szCs w:val="22" />',
                    1,
                )
                styles = re.sub(
                    r'(<w:style [^>]*w:styleId="Heading\d"[^>]*>.*?<w:rPr>)',
                    r"\1<w:b />",
                    styles,
                    flags=re.S,
                )
                data = styles.encode("utf-8")
            dst.writestr(item, data)
    return out.getvalue()


def find_pandoc() -> str | None:
    """Pandoc from the pypandoc-binary package, if it's installed, else one
    on ``PATH``."""
    import importlib.util
    import shutil

    # Found by path, since importing pypandoc is slow
    spec = importlib.util.find_spec("pypandoc")
    if spec is not None and spec.origin is not None:
        name = "pandoc.exe" if sys.platform == "win32" else "pandoc"
        bundled = os.path.join(os.path.dirname(spec.origin), "files", name)
        if os.path.isfile(bundled):
            return bundled
    return shutil.which("pandoc")


def get_pandoc_version() -> tuple[int, ...] | None:
    """The version of the Pandoc ``find_pandoc`` finds, if any."""
    pandoc = find_pandoc()
    if pandoc is None:
        return None
    try:
        res = subprocess.run(
            [pandoc, "--version"], capture_output=True, text=True, timeout=30
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = re.match(r"pandoc(?:\.exe)?\s+(\d+(?:\.\d+)*)", res.stdout)
    return tuple(int(n) for n in m.group(1).split(".")) if m else None


def _pandoc(args: list[str], data: bytes) -> bytes:
    pandoc = find_pandoc()
    if pandoc is None:
        raise RuntimeError("Pandoc is required to convert equations")
    res = subprocess.run([pandoc, *args], input=data, capture_output=True)
    if res.returncode != 0:
        raise RuntimeError(
            "Pandoc could not convert equations: " + res.stderr.decode()
        )
    return res.stdout


# A command setting its argument as text, through its opening brace
_TEXT_COMMAND_RE = re.compile(
    r"\\(text|textrm|textit|textbf|textsf|texttt|textnormal|textup|textmd|"
    r"textsc|textsl|mbox|intertext)\s*\{"
)


def latex_to_omml(
    equations: list[str], preamble: str = ""
) -> list[ET.Element | None]:
    """Convert math to Word equations, one ``m:oMath`` each.

    Every equation goes through one Pandoc run, each after a marker
    paragraph so its output can be picked out; ``preamble`` carries the
    document's macro definitions.
    """
    import calkit.latex

    def unnest_text(tex: str) -> str:
        # Text inside text, without its command, e.g., \text{(\text{x})}
        out, groups, depth, i = [], [], 0, 0
        while i < len(tex):
            m = _TEXT_COMMAND_RE.match(tex, i)
            if m is not None:
                out.append("{" if depth else m.group(0))
                groups.append(True)
                depth += 1
                i = m.end()
            elif tex[i] == "\\":
                out.append(tex[i : i + 2])
                i += 2
            else:
                if tex[i] == "{":
                    groups.append(False)
                elif tex[i] == "}" and groups and groups.pop():
                    depth -= 1
                out.append(tex[i])
                i += 1
        return "".join(out)

    def raise_primes(tex: str) -> str:
        # Primes as superscripts, e.g., \omega_j' as \omega_j^{\prime},
        # which every Pandoc converts alike, but not apostrophes in text

        def read_script(tex: str, k: int) -> tuple[str, int] | None:
            # A superscript's argument from k, and where it ends
            while k < len(tex) and tex[k].isspace():
                k += 1
            if k >= len(tex):
                return None
            if tex[k] == "{":
                depth = 0
                for j in range(k, len(tex)):
                    if tex[j] == "{" and tex[j - 1] != "\\":
                        depth += 1
                    elif tex[j] == "}" and tex[j - 1] != "\\":
                        depth -= 1
                        if depth == 0:
                            return tex[k + 1 : j], j + 1
                return None
            m = re.compile(r"\\[A-Za-z]+|\\.|.").match(tex, k)
            assert m is not None
            return m.group(0), m.end()

        out, groups, depth, i = [], [], 0, 0
        while i < len(tex):
            m = _TEXT_COMMAND_RE.match(tex, i)
            if m is not None:
                out.append(m.group(0))
                groups.append(True)
                depth += 1
                i = m.end()
            elif tex[i] == "\\":
                out.append(tex[i : i + 2])
                i += 2
            elif tex[i] == "'" and not depth:
                j = i
                while j < len(tex) and tex[j] == "'":
                    j += 1
                sup = "\\prime" * (j - i)
                # With a superscript after, e.g., u'^2 as u^{\prime 2}
                k = j
                while k < len(tex) and tex[k].isspace():
                    k += 1
                arg = (
                    read_script(tex, k + 1) if tex[k : k + 1] == "^" else None
                )
                if arg is not None:
                    sup, j = f"{sup} {arg[0]}", arg[1]
                out.append(f"^{{{sup}}}")
                i = j
            else:
                if tex[i] == "{":
                    groups.append(False)
                elif tex[i] == "}" and groups and groups.pop():
                    depth -= 1
                out.append(tex[i])
                i += 1
        return "".join(out)

    def group_brackets(tex: str) -> str:
        # Plain brackets and bars as groups, so Pandoc before 3.8 doesn't
        # stretch them, but not sized ones, arguments, e.g., \sqrt[3], or text
        out, groups, depth, i = [], [], 0, 0
        sized = re.compile(
            r"\\(left|right|middle|[bB]igg?[lrm]?)(?![A-Za-z])\s*"
            r"(\\[A-Za-z]+|\\.|.)"
        )
        optional = re.compile(
            r"(?:\\\\\*?|\\(?:sqrt|x[A-Za-z]*(?:arrow|harpoon[a-z]*|mapsto)|"
            r"xlongequal|cfrac|smash|makebox|framebox)(?![A-Za-z]))\s*"
            r"\[[^\]]*\]"
            r"|\\begin\s*\{(?:array|subarray|alignedat|alignat\*?)\}\s*"
            r"(?:\[[^\]]*\])?\s*\{[^{}]*\}"
            r"|\\begin\s*\{[^}]*\}\s*(?:\[[^\]]*\])?"
            r"|\\genfrac\s*\{[^{}]*\}\s*\{[^{}]*\}"
        )
        while i < len(tex):
            m = _TEXT_COMMAND_RE.match(tex, i)
            if m is not None:
                out.append(m.group(0))
                groups.append(True)
                depth += 1
                i = m.end()
                continue
            m = sized.match(tex, i) or optional.match(tex, i)
            if m is not None:
                out.append(m.group(0))
                i = m.end()
            elif tex[i] == "\\":
                out.append(tex[i : i + 2])
                i += 2
            elif tex[i] in "()[]|" and not depth:
                out.append(f"{{{tex[i]}}}")
                i += 1
            else:
                if tex[i] == "{":
                    groups.append(False)
                elif tex[i] == "}" and groups and groups.pop():
                    depth -= 1
                out.append(tex[i])
                i += 1
        return "".join(out)

    if not equations:
        return []
    # Pandoc can't convert math with text in text, e.g., \text{(\degC)}
    # where \degC is \text{\textdegree C}, nor text symbols, so the
    # document's macros are expanded first and the symbols put in as
    # characters
    macros = calkit.latex.macro_definitions(
        [calkit.latex.SourceLine("", 0, ln) for ln in preamble.split("\n")]
    )
    equations = [
        group_brackets(
            raise_primes(
                unnest_text(calkit.latex.expand_macros(eq, macros, math=True))
            )
        )
        for eq in equations
    ]
    src = (
        preamble
        + "\n\n"
        + "".join(f"CKEQ{i}\n\n{eq}\n\n" for i, eq in enumerate(equations))
    )
    # Text and fraction commands Pandoc doesn't know, as ones it does
    src = re.sub(r"\\text(normal|up|md|sc)(?=\s*\{)", r"\\text", src)
    src = re.sub(r"\\textsl(?=\s*\{)", r"\\textit", src)
    src = re.sub(r"\\cfrac(\s*\[[^\]]*\])?(?![A-Za-z])", r"\\dfrac", src)
    # Bold alike in every Pandoc: \mathbf via bold sans serif, made plain
    # after, and \boldsymbol of letters via \mathbfit
    carrier = not re.search(
        r"\\(?:math|sym)bfsf|\\mathsfbf"
        r"|\\(?:mathsf|textsf)\s*\{\s*\\(?:mathbf|boldsymbol|bm|textbf)"
        r"|\\(?:mathbf|boldsymbol|bm)\s*\{\s*\\(?:mathsf|textsf)",
        src,
    )
    if carrier:
        src = re.sub(r"\\mathbf(?![A-Za-z])", r"\\mathbfsfup", src)
    greek = "|".join(calkit.latex._GREEK)
    src = re.sub(
        r"\\(?:boldsymbol|bm)\s*\{((?:\s*(?:[A-Za-z]|\\(?:var)?(?:"
        + greek
        + r"|"
        + greek.title()
        + r")(?![A-Za-z])))+\s*)\}",
        r"\\mathbfit{\1}",
        src,
    )
    # TeX skips spaces after a command word, as in \textdegree C
    src = re.sub(
        r"\\("
        + "|".join(calkit.latex.TEXT_SYMBOLS)
        + r")(?![A-Za-z])\s*(\{\})?",
        lambda m: calkit.latex.TEXT_SYMBOLS[m.group(1)],
        src,
    )
    out = _pandoc(["-f", "latex", "-t", "docx", "-o", "-"], src.encode())
    import io

    with zipfile.ZipFile(io.BytesIO(out)) as z:
        body = ET.fromstring(z.read("word/document.xml"))
    maths: list[ET.Element | None] = [None] * len(equations)
    current = None
    for p in body.iter(_tag(W, "p")):
        text = "".join(t.text or "" for t in p.iter(_tag(W, "t")))
        m = re.fullmatch(r"CKEQ(\d+)", text.strip())
        if m is not None:
            current = int(m.group(1))
            continue
        math = p.find(f".//{_tag(M, 'oMath')}")
        if current is not None and math is not None and maths[current] is None:
            maths[current] = math
    for math in maths:
        for run in math.iter(_tag(M, "r")) if math is not None else []:
            rpr = run.find(_tag(M, "rPr"))
            sty = rpr.find(_tag(M, "sty")) if rpr is not None else None
            if rpr is None or sty is None:
                continue
            style = sty.get(_tag(M, "val"), "")
            scr = rpr.find(_tag(M, "scr"))
            if (
                carrier
                and scr is not None
                and scr.get(_tag(M, "val")) == "sans-serif"
                and style == "b"
            ):
                rpr.remove(scr)
            # Bold text in math, e.g., \textbf{h}: a bold letter, as newer
            # Pandoc has it, else with Word's bold, which older Pandoc drops
            nor = rpr.find(_tag(M, "nor"))
            text = "".join(t.text or "" for t in run.iter(_tag(M, "t")))
            if nor is not None and style in ("b", "bi") and text.isalnum():
                rpr.remove(nor)
            elif nor is not None and style in ("b", "bi"):
                wpr = run.find(_tag(W, "rPr"))
                if wpr is None:
                    wpr = ET.Element(_tag(W, "rPr"))
                    run.insert(list(run).index(rpr) + 1, wpr)
                order = [
                    _tag(W, t) for t in ("rStyle", "rFonts", "b", "bCs", "i")
                ]
                for flag in ("b", "i") if style == "bi" else ("b",):
                    if wpr.find(_tag(W, flag)) is not None:
                        continue
                    # In schema order, after what comes before it
                    before = order[: order.index(_tag(W, flag))]
                    at = max(
                        (k + 1 for k, c in enumerate(wpr) if c.tag in before),
                        default=0,
                    )
                    wpr.insert(at, ET.Element(_tag(W, flag)))
    return maths


# A table environment Pandoc reads, and how many brace groups its column
# spec takes, e.g., tabular*'s width before it
TABLE_ENVS = {"tabular": 1, "tabular*": 2, "tabularx": 2, "longtable": 1}


def latex_to_tables(
    tables: list[str],
    preamble: str = "",
    widths: list[int] | None = None,
    sizes: list[int | None] | None = None,
) -> list[ET.Element | None]:
    """Convert table environments, e.g., ``tabular``, to Word tables.

    Pandoc converts them, all in one run, with their math converted as
    ``latex_to_omml`` does and their rules, which Pandoc drops, as borders.
    Columns are as wide as their content, within each table's width in
    ``widths``, in twentieths of a point, if given, in its font size in
    ``sizes``, in half points, or smaller, as ``\\footnotesize`` would, to
    fit. A table that doesn't
    convert, or that has links, pictures, or notes, which belong to
    Pandoc's document rather than this one, is ``None``.
    """
    import calkit.latex

    def group_end(tex: str, i: int) -> int:
        # Just past the brace group opening at i, or the end if unclosed
        depth = 0
        while i < len(tex):
            if tex[i] == "\\":
                i += 2
                continue
            if tex[i] == "{":
                depth += 1
            elif tex[i] == "}":
                depth -= 1
                if depth == 0:
                    return i + 1
            i += 1
        return len(tex)

    def pull_math(tex: str) -> str:
        # Each $...$ or \(...\) as a marker, its LaTeX kept in maths
        out, i = [], 0
        while i < len(tex):
            if tex.startswith("\\(", i):
                end = tex.find("\\)", i + 2)
                if end < 0:
                    break
                maths.append(tex[i + 2 : end])
                out.append(f"CKMATH{len(maths) - 1}CK")
                i = end + 2
            elif tex[i] == "\\":
                out.append(tex[i : i + 2])
                i += 2
            elif tex[i] == "$":
                end = i + 1
                while end < len(tex) and tex[end] != "$":
                    end += 2 if tex[end] == "\\" else 1
                maths.append(tex[i + 1 : end])
                out.append(f"CKMATH{len(maths) - 1}CK")
                i = end + 1
            else:
                out.append(tex[i])
                i += 1
        return "".join(out) + tex[i:]

    def break_cells(tex: str) -> str:
        # A cell's own lines, e.g., \makecell{MAPE\\(x)}, as a marker for
        # a line break, which Pandoc drops with the command or, before
        # 3.9, as \newline
        out, i = [], 0
        cell = re.compile(
            r"\\(?:makecell|thead|shortstack)\s*(?:\[[^\]]*\])?\s*"
        )
        while True:
            m = cell.search(tex, i)
            if m is None or tex[m.end() : m.end() + 1] != "{":
                out.append(tex[i:] if m is None else tex[i : m.end()])
                if m is None:
                    break
                i = m.end()
                continue
            end = group_end(tex, m.end())
            inner = tex[m.end() + 1 : end - 1]
            out.append(tex[i : m.start()] + "{")
            # Spacing, e.g., \\[2pt], holds no bracket, so stopping at one
            # keeps any never closed from each being read to the cell's end
            out.append(re.sub(r"\\\\(\s*\[[^\][]*\])?", " CKBRCK ", inner))
            out.append("}")
            i = end
        return "".join(out)

    # A rule with its arguments, e.g., \cmidrule(lr){3-4} with its columns
    rule_re = re.compile(
        r"\s*\\(?:(toprule|midrule|bottomrule|hline)"
        r"|(cline|cmidrule)\s*(?:\([^)]*\))?\s*(?:\[[^\]]*\])?\s*"
        r"\{\s*(\d+)\s*(?:-\s*(\d+)\s*)?\}"
        r"|(specialrule)(?:\s*\{[^{}]*\}){3}"
        r"|(addlinespace|morecmidrules)\s*(?:\[[^\]]*\])?)(?![A-Za-z])"
    )
    maths: list[str] = []
    sources: list[str | None] = []
    # Each table's rules by the row they're above, as the columns they
    # span, None for all, and whether they're heavy, as booktabs' top and
    # bottom rules are, with its row count
    rules: list[
        tuple[dict[int, list[tuple[tuple[int, int] | None, bool]]], int]
    ] = []
    macros = calkit.latex.macro_definitions(
        [calkit.latex.SourceLine("", 0, ln) for ln in preamble.split("\n")]
    )
    for tex in tables:
        tex = "\n".join(
            calkit.latex._strip_comments(ln) for ln in tex.split("\n")
        )
        env_m = re.search(
            r"\\begin\s*\{("
            + "|".join(re.escape(e) for e in TABLE_ENVS)
            + r")\}",
            tex,
        )
        if env_m is None:
            sources.append(None)
            rules.append(({}, 0))
            continue
        # A source block can stop short of the \end line
        end_at = tex.find(f"\\end{{{env_m.group(1)}}}", env_m.end())
        if end_at < 0:
            end_at = len(tex)
        # The body starts after the column spec and any position
        i = env_m.end()
        for _ in range(TABLE_ENVS[env_m.group(1)]):
            m = re.compile(r"\s*(?:\[[^\]]*\])?\s*").match(tex, i)
            i = m.end() if m else i
            if tex[i : i + 1] == "{":
                i = group_end(tex, i)
        head, body = tex[env_m.start() : i], tex[i:end_at]
        # Rows, split at \\ outside groups, with their rules taken off
        rows, depth, start, k = [], 0, 0, 0
        while k < len(body):
            if body.startswith("\\\\", k) and depth == 0:
                rows.append(body[start:k])
                k += 2
                m = re.compile(r"\*?\s*(?:\[[^\]]*\])?").match(body, k)
                k = start = m.end() if m else k
                continue
            if body.startswith("\\tabularnewline", k) and depth == 0:
                rows.append(body[start:k])
                k = start = k + len("\\tabularnewline")
                continue
            if body[k] == "\\":
                k += 2
                continue
            depth += {"{": 1, "}": -1}.get(body[k], 0)
            k += 1
        rows.append(body[start:])
        found: dict[int, list[tuple[tuple[int, int] | None, bool]]] = {}
        kept, n = [], 0
        for row in rows:
            above: list[tuple[tuple[int, int] | None, bool]] = []
            while (m := rule_re.match(row)) is not None:
                full, partial, a, b, special, _ = m.groups()
                if full is not None:
                    above.append((None, full in ("toprule", "bottomrule")))
                    # Pandoc reads these, e.g., to find the header
                    kept.append(f"\\{full}\n")
                elif partial is not None:
                    above.append(((int(a), int(b or a)), False))
                elif special is not None:
                    above.append((None, False))
                row = row[m.end() :]
            if above:
                found.setdefault(n, []).extend(above)
            if row.strip():
                kept.append(row + " \\\\\n")
                n += 1
        rules.append((found, n))
        text = pull_math(
            break_cells(
                head + "\n" + "".join(kept) + f"\\end{{{env_m.group(1)}}}"
            )
        )
        # Then the document's macros, and any math they bring
        text = calkit.latex.expand_macros(text, macros)
        text = re.sub(r"\\xspace(?![A-Za-z])\s*(?=[\w(])", " ", text)
        text = re.sub(r"\\xspace(?![A-Za-z])", "", text)
        sources.append(pull_math(text))
    if not any(sources):
        return [None] * len(tables)
    src = "".join(
        f"CKTBL{i}\n\n{s}\n\n" for i, s in enumerate(sources) if s is not None
    )
    src = re.sub(r"\\text(normal|up|md|sc)(?=\s*\{)", r"\\text", src)
    src = re.sub(r"\\textsl(?=\s*\{)", r"\\textit", src)
    src = re.sub(
        r"\\("
        + "|".join(calkit.latex.TEXT_SYMBOLS)
        + r")(?![A-Za-z])\s*(\{\})?",
        lambda m: calkit.latex.TEXT_SYMBOLS[m.group(1)],
        src,
    )
    out = _pandoc(["-f", "latex", "-t", "docx", "-o", "-"], src.encode())
    with zipfile.ZipFile(io.BytesIO(out)) as z:
        body_el = ET.fromstring(z.read("word/document.xml")).find(
            _tag(W, "body")
        )
    assert body_el is not None
    converted: list[ET.Element | None] = [None] * len(tables)
    current = None
    for child in body_el:
        text = "".join(t.text or "" for t in child.iter(_tag(W, "t")))
        m = re.fullmatch(r"CKTBL(\d+)", text.strip())
        if child.tag == _tag(W, "p") and m is not None:
            current = int(m.group(1))
        elif child.tag == _tag(W, "tbl") and current is not None:
            if converted[current] is None:
                converted[current] = child
            current = None
    omml = latex_to_omml([f"${t}$" for t in maths], preamble)
    # Eighths of a point, heavy as booktabs' top and bottom rules are
    border = {True: "8", False: "4"}
    # A cell's side margins, in twentieths of a point
    margin = 100
    for idx, tbl in enumerate(converted):
        if tbl is None:
            continue
        # Links, pictures, and notes point into Pandoc's document
        if any(
            el.tag == _tag(W, "footnoteReference")
            or any(k.startswith(f"{{{REL}}}") for k in el.attrib)
            for el in tbl.iter()
        ):
            converted[idx] = None
            continue
        # Laid out on its own, centered, rather than with Pandoc's style
        tbl_pr = tbl.find(_tag(W, "tblPr"))
        if tbl_pr is not None:
            style = tbl_pr.find(_tag(W, "tblStyle"))
            if style is not None:
                tbl_pr.remove(style)
            width = tbl_pr.find(_tag(W, "tblW"))
            jc = ET.Element(_tag(W, "jc"))
            jc.set(_tag(W, "val"), "center")
            tbl_pr.insert(
                list(tbl_pr).index(width) + 1 if width is not None else 0, jc
            )
            # Cell margins about LaTeX's column gap, before the table look
            cell_mar = ET.Element(_tag(W, "tblCellMar"))
            for side in ("left", "right"):
                edge = ET.SubElement(cell_mar, _tag(W, side))
                edge.set(_tag(W, "w"), str(margin))
                edge.set(_tag(W, "type"), "dxa")
            look = tbl_pr.find(_tag(W, "tblLook"))
            tbl_pr.insert(
                list(tbl_pr).index(look) if look is not None else len(tbl_pr),
                cell_mar,
            )
        for p in tbl.iter(_tag(W, "p")):
            ppr = p.find(_tag(W, "pPr"))
            if ppr is None:
                ppr = ET.Element(_tag(W, "pPr"))
                p.insert(0, ppr)
            pstyle = ppr.find(_tag(W, "pStyle"))
            if pstyle is not None:
                ppr.remove(pstyle)
            # Single spaced and not indented, whatever the body text is
            spacing = ET.Element(_tag(W, "spacing"))
            spacing.set(_tag(W, "before"), "0")
            spacing.set(_tag(W, "after"), "0")
            spacing.set(_tag(W, "line"), "240")
            spacing.set(_tag(W, "lineRule"), "auto")
            ind = ET.Element(_tag(W, "ind"))
            for side in ("left", "right", "firstLine"):
                ind.set(_tag(W, side), "0")
            ppr.insert(0, ind)
            ppr.insert(0, spacing)
            # Markers as math and line breaks
            for run in list(p):
                if run.tag != _tag(W, "r"):
                    continue
                t = run.find(_tag(W, "t"))
                if t is None or "CK" not in (t.text or ""):
                    continue
                pieces = re.split(r"(CKMATH\d+CK|\s*CKBRCK\s*)", t.text or "")
                at = list(p).index(run)
                p.remove(run)
                for piece in pieces:
                    if not piece:
                        continue
                    m = re.fullmatch(r"CKMATH(\d+)CK", piece)
                    math_el = omml[int(m.group(1))] if m is not None else None
                    if math_el is not None:
                        new = copy.deepcopy(math_el)
                    else:
                        new = copy.deepcopy(run)
                        new_t = new.find(_tag(W, "t"))
                        assert new_t is not None
                        if m is not None:
                            new_t.text = f"${maths[int(m.group(1))]}$"
                        elif piece.strip() == "CKBRCK":
                            new.remove(new_t)
                            new.append(ET.Element(_tag(W, "br")))
                        else:
                            new_t.text = piece
                            new_t.set(XML_SPACE, "preserve")
                    p.insert(at, new)
                    at += 1
        # The source's rules as cell borders, if its rows are Pandoc's
        trs = tbl.findall(_tag(W, "tr"))
        found, count = rules[idx]
        if len(trs) != count:
            found = {0: [(None, True)], len(trs): [(None, True)]}
        for r, row_rules in found.items():
            side = "top" if r < len(trs) else "bottom"
            tr = trs[min(r, len(trs) - 1)] if trs else None
            if tr is None:
                continue
            col = 1
            for tc in tr.findall(_tag(W, "tc")):
                tc_pr = tc.find(_tag(W, "tcPr"))
                if tc_pr is None:
                    tc_pr = ET.Element(_tag(W, "tcPr"))
                    tc.insert(0, tc_pr)
                span = tc_pr.find(_tag(W, "gridSpan"))
                n = (
                    int(span.get(_tag(W, "val"), "1"))
                    if span is not None
                    else 1
                )
                for spanned, heavy in row_rules:
                    if spanned is not None and (
                        spanned[1] < col or spanned[0] > col + n - 1
                    ):
                        continue
                    borders = tc_pr.find(_tag(W, "tcBorders"))
                    if borders is None:
                        borders = ET.Element(_tag(W, "tcBorders"))
                        # In schema order, after the width and merges
                        before = {
                            _tag(W, t)
                            for t in (
                                "cnfStyle",
                                "tcW",
                                "gridSpan",
                                "hMerge",
                                "vMerge",
                            )
                        }
                        tc_pr.insert(
                            max(
                                (
                                    k + 1
                                    for k, c in enumerate(tc_pr)
                                    if c.tag in before
                                ),
                                default=0,
                            ),
                            borders,
                        )
                    line = borders.find(_tag(W, side))
                    if line is None:
                        line = ET.Element(_tag(W, side))
                        # Top before bottom
                        borders.insert(
                            0 if side == "top" else len(borders), line
                        )
                    line.set(_tag(W, "val"), "single")
                    sz = line.get(_tag(W, "sz"), "0")
                    line.set(_tag(W, "sz"), max(sz, border[heavy], key=int))
                    line.set(_tag(W, "space"), "0")
                    line.set(_tag(W, "color"), "auto")
                col += n
        # Columns as wide as their longest line, narrowed toward their
        # longest word to fit, with a spanning cell's text over its columns
        grid = tbl.find(_tag(W, "tblGrid"))
        cols = grid.findall(_tag(W, "gridCol")) if grid is not None else []
        if not cols:
            continue

        # About how wide text is at 11 points, in twentieths of a point
        def measure(text: str) -> int:
            return sum(
                140
                if c.isupper()
                else 110
                if c.isalnum()
                else 55
                if c.isspace()
                else 80
                for c in text
            )

        natural, floor = [0] * len(cols), [0] * len(cols)
        spans: list[tuple[int, int, int]] = []
        for tr in trs:
            col = 0
            for tc in tr.findall(_tag(W, "tc")):
                span_el = tc.find(f"{_tag(W, 'tcPr')}/{_tag(W, 'gridSpan')}")
                n = (
                    int(span_el.get(_tag(W, "val"), "1"))
                    if span_el is not None
                    else 1
                )
                text = "".join(
                    "\n"
                    if el.tag == _tag(W, "br")
                    else (el.text or "")
                    if el.tag in (_tag(W, "t"), _tag(M, "t"))
                    else ""
                    for el in tc.iter()
                )
                # Bold is wider
                bold = 1.1 if tc.find(f".//{_tag(W, 'b')}") is not None else 1
                longest = int(
                    bold * max(measure(ln) for ln in text.split("\n"))
                )
                if n == 1 and col < len(cols):
                    natural[col] = max(natural[col], longest)
                    floor[col] = max(
                        [floor[col]]
                        + [int(bold * measure(w)) for w in text.split()]
                    )
                elif n > 1:
                    spans.append((col, n, longest))
                col += n
        for col, n, longest in spans:
            short = longest - sum(natural[col : col + n])
            for k in range(col, min(col + n, len(natural))):
                natural[k] += max(0, short) // n
        # Smaller, down to 9 points, if it doesn't fit, then narrowed toward
        # the longest words, with room for misjudging them
        size = sizes[idx] if sizes is not None else None
        target = widths[idx] if widths is not None else None
        room = (target or 0) - 2 * margin * len(cols)
        total = sum(natural)
        if size is not None and target is not None and total > 0:
            fit = 22 * room // int(1.15 * total)
            if fit < size:
                size = max(18, fit)
        scale = (size or 22) / 22
        natural = [int(1.15 * scale * w) for w in natural]
        floor = [int(1.15 * scale * w) for w in floor]
        if target is not None and sum(natural) > room:
            slack = [max(0, a - b) for a, b in zip(natural, floor)]
            cut = min(sum(natural) - room, sum(slack))
            natural = [
                a - (cut * s // sum(slack) if sum(slack) else 0)
                for a, s in zip(natural, slack)
            ]
        natural = [w + 2 * margin for w in natural]
        if size is not None:
            order = [
                _tag(W, t)
                for t in (
                    "highlight",
                    "u",
                    "effect",
                    "bdr",
                    "shd",
                    "fitText",
                    "vertAlign",
                    "rtl",
                    "cs",
                    "em",
                    "lang",
                    "eastAsianLayout",
                    "specVanish",
                    "oMath",
                )
            ]
            for run in [*tbl.iter(_tag(W, "r")), *tbl.iter(_tag(M, "r"))]:
                rpr = run.find(_tag(W, "rPr"))
                if rpr is None:
                    rpr = ET.Element(_tag(W, "rPr"))
                    # After a math run's own properties
                    mpr = run.find(_tag(M, "rPr"))
                    run.insert(
                        list(run).index(mpr) + 1 if mpr is not None else 0, rpr
                    )
                for name in ("sz", "szCs"):
                    el = rpr.find(_tag(W, name))
                    if el is None:
                        el = ET.Element(_tag(W, name))
                        # In schema order, before what follows the sizes
                        rpr.insert(
                            next(
                                (
                                    k
                                    for k, c in enumerate(rpr)
                                    if c.tag in order
                                    or (
                                        name == "sz"
                                        and c.tag == _tag(W, "szCs")
                                    )
                                ),
                                len(rpr),
                            ),
                            el,
                        )
                    el.set(_tag(W, "val"), str(size))
        for gc, w in zip(cols, natural):
            gc.set(_tag(W, "w"), str(w))
        if tbl_pr is not None:
            tbl_w = tbl_pr.find(_tag(W, "tblW"))
            if tbl_w is not None:
                tbl_w.set(_tag(W, "type"), "dxa")
                tbl_w.set(_tag(W, "w"), str(sum(natural)))
    return converted


def omml_to_latex(maths: list[ET.Element]) -> list[str | None]:
    """Read Word equations back as LaTeX, as Pandoc spells it."""
    import io
    import json

    if not maths:
        return []
    body = "".join(
        f"<w:p><w:r><w:t>CKEQ{i}</w:t></w:r></w:p><w:p><m:oMathPara>"
        + ET.tostring(m, encoding="unicode")
        + "</m:oMathPara></w:p>"
        for i, m in enumerate(maths)
    )
    # ElementTree declares the math namespace on each equation; the
    # markers need the main one declared
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{W}" xmlns:m="{M}"><w:body>{body}'
        "</w:body></w:document>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://'
            'schemas.openxmlformats.org/package/2006/content-types"><Default'
            ' Extension="rels" ContentType="application/vnd.openxmlformats-'
            'package.relationships+xml"/><Default Extension="xml" Content'
            'Type="application/xml"/><Override PartName="/word/document.xml"'
            ' ContentType="application/vnd.openxmlformats-officedocument.'
            'wordprocessingml.document.main+xml"/></Types>',
        )
        z.writestr(
            "_rels/.rels",
            f'<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns='
            f'"{PKG_REL}"><Relationship Id="rId1" Type="{REL}/officeDocument"'
            ' Target="word/document.xml"/></Relationships>',
        )
        z.writestr("word/document.xml", document)
    ast = json.loads(_pandoc(["-f", "docx", "-t", "json"], buf.getvalue()))
    out: list[str | None] = [None] * len(maths)
    current = None
    for block in ast["blocks"]:
        inlines = block.get("c") if block.get("t") in ("Para", "Plain") else []
        for el in inlines or []:
            if el.get("t") == "Str":
                m = re.fullmatch(r"CKEQ(\d+)", el["c"])
                if m is not None:
                    current = int(m.group(1))
            elif el.get("t") == "Math" and current is not None:
                if out[current] is None:
                    out[current] = el["c"][1].strip()
    return out
