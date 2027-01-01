"""Editing PowerPoint files, e.g., to put a pipeline's figures in a deck."""

from __future__ import annotations

import collections
import copy
import dataclasses
import difflib
import hashlib
import io
import os
import posixpath
import re
import shutil
import tempfile
import uuid
import zipfile
from collections.abc import Iterable, Iterator
from typing import TYPE_CHECKING
from xml.etree import ElementTree as ET

from calkit.presentations import (
    TABLE_KINDS,
    TEXT_KINDS,
    Component,
    Names,
    ProjectRef,
    get_component,
    get_rows,
    get_text,
)

if TYPE_CHECKING:
    import calkit.docx

P = "http://schemas.openxmlformats.org/presentationml/2006/main"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
CT = "http://schemas.openxmlformats.org/package/2006/content-types"
IMAGE_REL = R + "/image"
CUSTOM_XML_REL = R + "/customXml"
# Comments as PowerPoint writes them now, with replies and resolving, and
# the extension that threads those it wrote before
P188 = "http://schemas.microsoft.com/office/powerpoint/2018/8/main"
P15 = "http://schemas.microsoft.com/office/powerpoint/2012/main"
# Math in text
A14 = "http://schemas.microsoft.com/office/drawing/2010/main"
# What apps that can't show something show instead, a copy of it
FALLBACK = (
    "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"
)
# Where a deck says which project its links are relative to
CUSTOM_PROPS_PART = "docProps/custom.xml"
CUSTOM_NS = (
    "http://schemas.openxmlformats.org/officeDocument/2006/custom-properties"
)
VT_NS = "http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes"
CUSTOM_PROPS_REL = R + "/custom-properties"
CUSTOM_PROPS_TYPE = (
    "application/vnd.openxmlformats-officedocument.custom-properties+xml"
)
CUSTOM_PROPS_FMTID = "{D5CDD505-2E9C-101B-9397-08002B2CF9AE}"
PROJECT_PROPERTY = "calkit-project"
# Where PowerPoint keeps an SVG, beside the PNG older versions show
SVG_BLIP_URI = "{96DAC541-7B7A-43D3-8B79-37D633B846F1}"
IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
}
# Typed in a slide's text to show a value there, which becomes a field
MARKER_RE = re.compile(r"\{\{\s*(calkit:[^{}]*?)\s*\}\}")
# What each deck's shapes are linked to, read again when it changes
LINKS_CACHE_FPATH = os.path.join(".calkit", "local", "pptx-links.json")
# Placeholders a template puts on every slide, rather than what it shows
TEMPLATE_PLACEHOLDERS = {"dt", "ftr", "sldNum"}


def _tag(ns: str, name: str) -> str:
    return f"{{{ns}}}{name}"


def _rels_part(part: str) -> str:
    folder, name = posixpath.split(part)
    return posixpath.join(folder, "_rels", name + ".rels")


def _target_part(part: str, target: str) -> str:
    """The part a relationship from ``part`` points to."""
    if target.startswith("/"):
        return target.lstrip("/")
    return posixpath.normpath(posixpath.join(posixpath.dirname(part), target))


@dataclasses.dataclass
class TextShape:
    """A shape's text on a slide, or the slide's speaker notes, as one."""

    slide: int
    id: str
    paras: list[ET.Element]


@dataclasses.dataclass
class LinkedShape:
    """A shape whose alt text links it to a project's figure, value, or
    table.
    """

    slide: int
    name: str
    component: Component
    # The shape, or for a value in its text, the field showing it
    element: ET.Element = dataclasses.field(repr=False, compare=False)

    @property
    def inline(self) -> bool:
        return self.element.tag == _tag(A, "fld")

    @property
    def where(self) -> str:
        return f"slide {self.slide}'s '{self.name}'"

    def set_tag(self, tag: str) -> None:
        """Change the link on the shape or field."""
        if self.inline:
            self.element.set("type", tag)
            return
        props = self.element.find(f"./*/{_tag(P, 'cNvPr')}")
        assert props is not None
        props.set("title", tag)


@dataclasses.dataclass
class Placement:
    """A figure to put in place of a picture on a slide."""

    slide: int
    path: str
    # Its name in PowerPoint's selection pane, which can be left out when
    # it's the slide's only picture
    picture: str | None = None


class Presentation:
    """A .pptx package, edited in place and written back out."""

    def __init__(self, path: str):
        if os.path.splitext(path)[1].lower() not in (".pptx", ".pptm"):
            raise ValueError(f"'{path}' isn't a PowerPoint file")
        self.path = path
        with zipfile.ZipFile(path) as z:
            self.parts = {n: z.read(n) for n in z.namelist()}
        self._xml: dict[str, ET.Element] = {}
        # Images a figure replaced, dropped on save if nothing else shows them
        self._unlinked: set[str] = set()
        # Parts as they were opened, for what only reads them
        self._opened: dict[str, ET.Element] = {}
        # Where each paragraph came from in the source, and the paragraphs
        # on slides added since, in a deck that's out for review
        self._bookmarks: dict[ET.Element, str] = {}
        self._on_new_slides: set[ET.Element] = set()
        self.slides_reordered = False
        main = next(
            _target_part("", r.get("Target", ""))
            for r in ET.fromstring(self.parts["_rels/.rels"])
            if r.get("Type", "").endswith("/officeDocument")
        )
        main_rels = {
            r.get("Id"): _target_part(main, r.get("Target", ""))
            for r in ET.fromstring(self.parts[_rels_part(main)])
        }
        self._main = main
        # The slides' parts in order, as the presentation lists them, and
        # the ID each keeps when it's moved
        listed = list(ET.fromstring(self.parts[main]).iter(_tag(P, "sldId")))
        self.slides = [main_rels[s.get(_tag(R, "id"), "")] for s in listed]
        self.slide_ids = [s.get("id", "") for s in listed]

    def xml(self, part: str) -> ET.Element:
        """A part's XML, parsed once, so changes to it are saved."""
        from calkit.docx import _parse

        if part not in self._xml:
            self._xml[part] = _parse(self.parts[part])
        return self._xml[part]

    def slide(self, number: int) -> str:
        """The part of a slide, numbered from 1."""
        if not 1 <= number <= len(self.slides):
            raise ValueError(
                f"'{self.path}' has {len(self.slides)} "
                f"slide{'s' * (len(self.slides) != 1)}, "
                f"so there's no slide {number}"
            )
        return self.slides[number - 1]

    def show_hidden_slides(self) -> None:
        """Unhide every slide, so an export has a page for each."""
        for part in self.slides:
            self.xml(part).attrib.pop("show", None)

    def clear_slide(self, number: int) -> None:
        """Remove what's drawn on a slide, leaving its background and what
        its template puts on every slide, e.g., its number.
        """
        tree = self.xml(self.slide(number)).find(
            f"{_tag(P, 'cSld')}/{_tag(P, 'spTree')}"
        )
        if tree is None:
            return
        for shape in list(tree):
            if shape.tag in (_tag(P, "nvGrpSpPr"), _tag(P, "grpSpPr")):
                continue
            ph = shape.find(f".//{_tag(P, 'nvPr')}/{_tag(P, 'ph')}")
            if ph is not None and ph.get("type") in TEMPLATE_PLACEHOLDERS:
                continue
            tree.remove(shape)

    def get_linked_shapes(
        self,
        names: Names | None = None,
        local: Iterable[ProjectRef] = (),
    ) -> list[LinkedShape]:
        """The shapes whose alt text title is a Calkit link, e.g.,
        'calkit://calkit.io/alice/wake/figures/rates.png?kind=figure', and
        the values in their text, in slide order, with names looked up in
        ``names``, and links to projects in ``local`` read as links to the
        one holding the deck.

        The title is where Google Slides keeps one too, leaving the
        description for alt text people read.

        A value in a shape's text is a field whose type is its link, which
        PowerPoint keeps and shows the text of. One typed in braces, e.g.,
        '{{calkit:results/wake.json?kind=value&key=mean_deficit}}', becomes
        a field here, in the style of where it was typed.

        Raises ``ValueError`` for a link that names no file in the project,
        one to another project, or a shape that can't show what it names,
        e.g., a figure in a text box.
        """
        from calkit.presentations import TAG_PREFIX

        local = tuple(local)
        found = []
        kinds = {
            _tag(P, "pic"): "figure",
            _tag(P, "sp"): "value",
            _tag(P, "graphicFrame"): "table",
        }
        for number, part in enumerate(self.slides, start=1):
            root = self.xml(part)
            for para in list(root.iter(_tag(A, "p"))):
                _convert_markers(para)
            parents = {c: p for p in root.iter() for c in p}
            for el in root.iter():
                if el.tag == _tag(A, "fld") and el.get("type", "").startswith(
                    TAG_PREFIX
                ):
                    shape = el
                    while shape in parents and shape.tag not in kinds:
                        shape = parents[shape]
                    props = shape.find(f"./*/{_tag(P, 'cNvPr')}")
                    name = "" if props is None else props.get("name", "")
                    where = f"slide {number}'s '{name}'"
                    try:
                        component = get_component(el.get("type"), names, local)
                    except ValueError as e:
                        raise ValueError(
                            f"{where} has a field linked to {e}"
                        ) from None
                    if component.kind not in TEXT_KINDS:
                        raise ValueError(
                            f"{where} has a field linked to a "
                            f"{component.kind}, but a field can only show "
                            "one value"
                        )
                    found.append(LinkedShape(number, name, component, el))
                    continue
                if el.tag not in kinds:
                    continue
                props = el.find(f"./*/{_tag(P, 'cNvPr')}")
                if props is None:
                    continue
                name = props.get("name", "")
                tag = (props.get("title") or "").strip()
                if not tag.startswith(TAG_PREFIX):
                    continue
                where = f"slide {number}'s '{name}'"
                try:
                    component = get_component(tag, names, local)
                except ValueError as e:
                    raise ValueError(f"{where} is linked to {e}") from None
                # A result can be shown as either text or a table
                fits = False
                shape_kinds = []
                if component.kind in TABLE_KINDS:
                    fits |= el.find(f".//{_tag(A, 'tbl')}") is not None
                    shape_kinds.append("a table")
                if component.kind in TEXT_KINDS:
                    fits |= el.find(_tag(P, "txBody")) is not None
                    shape_kinds.append("a text box or shape with text")
                if component.kind == "figure":
                    fits = el.tag == _tag(P, "pic")
                    shape_kinds.append("a picture")
                if not fits:
                    raise ValueError(
                        f"{where} is linked to a {component.kind}, so it "
                        f"should be {', or '.join(shape_kinds)}"
                    )
                found.append(LinkedShape(number, name, component, el))
        return found

    def fill(
        self, project_dir: str = ".", dpi: int = 300
    ) -> list[tuple[LinkedShape, bool]]:
        """Put the figures, tables, values, and results linked shapes show
        in them, from the project in ``project_dir``, keeping each shape's
        style, position, and width.

        Returns each linked shape and whether it changed, which one locked
        to a version never does. Raises
        ``ValueError`` if one can't be filled, e.g., because its file
        doesn't exist yet.
        """
        from calkit.presentations import get_names

        done = []
        for linked in self.get_linked_shapes(
            get_names(project_dir),
            self.get_local_projects(project_dir),
        ):
            c = linked.component
            if c.rev is not None:
                done.append((linked, False))
                continue
            shown = c.path
            try:
                if c.kind == "figure":
                    changed = self._put_figure(
                        self.slides[linked.slide - 1],
                        linked.element,
                        os.path.join(project_dir, c.path),
                        dpi=dpi,
                    )
                elif linked.inline:
                    text = get_text(c, project_dir)
                    t = linked.element.find(_tag(A, "t"))
                    if t is None:
                        t = ET.SubElement(linked.element, _tag(A, "t"))
                    changed = t.text != text
                    t.text = text
                elif (
                    tx_body := linked.element.find(_tag(P, "txBody"))
                ) is not None:
                    changed = _set_text(tx_body, get_text(c, project_dir))
                else:
                    changed = _fill_table(
                        linked.element, get_rows(c, project_dir)
                    )
            except FileNotFoundError:
                raise ValueError(
                    f"{shown} doesn't exist, which {linked.where} shows"
                ) from None
            except KeyError:
                raise ValueError(
                    f"{shown} has no {c.key}, which {linked.where} shows"
                ) from None
            except (OSError, ValueError) as e:
                raise ValueError(
                    f"Failed to put {shown} in {linked.where}: {e}"
                ) from None
            done.append((linked, changed))
        return done

    def _put_figure(
        self, slide: str, pic: ET.Element, path: str, dpi: int = 300
    ) -> bool:
        """Put a figure in place of a picture, keeping its position and
        width, so its height follows the figure's shape, and say whether
        it changed.
        """
        root, rels_root = self.xml(slide), self.xml(_rels_part(slide))
        content_types = self.xml("[Content_Types].xml")
        blip_fill = pic.find(_tag(P, "blipFill"))
        blip = None if blip_fill is None else blip_fill.find(_tag(A, "blip"))
        if blip_fill is None or blip is None:
            raise ValueError("it has no image to replace")
        # The figure, named for its content so the same one is stored once
        data, ext, (width, height) = _read_figure(path, dpi)
        media = posixpath.join(
            posixpath.dirname(posixpath.dirname(slide)),
            "media",
            f"calkit-{hashlib.sha256(data).hexdigest()[:16]}{ext}",
        )
        shown = {
            r.get("Id"): _target_part(slide, r.get("Target", ""))
            for r in rels_root
        }.get(blip.get(_tag(R, "embed")))
        # Its height from its width, so a resized picture is refitted even
        # if its figure is the same
        size = pic.find(
            f"{_tag(P, 'spPr')}/{_tag(A, 'xfrm')}/{_tag(A, 'ext')}"
        )
        fitted = (
            None
            if size is None
            else _get_fitted_height(root, pic, size, width, height)
        )
        if (
            shown == media
            and blip_fill.find(_tag(A, "srcRect")) is None
            and (
                size is None or fitted is None or size.get("cy") == str(fitted)
            )
        ):
            return False
        self.parts[media] = data
        if not any(
            d.get("Extension", "").lower() == ext[1:]
            for d in content_types.iter(_tag(CT, "Default"))
        ):
            default = ET.Element(
                _tag(CT, "Default"),
                {"Extension": ext[1:], "ContentType": IMAGE_TYPES[ext]},
            )
            content_types.insert(0, default)
        rel_id = next(
            (
                r.get("Id")
                for r in rels_root
                if r.get("Type") == IMAGE_REL
                and _target_part(slide, r.get("Target", "")) == media
            ),
            None,
        )
        if rel_id is None:
            ids = {r.get("Id") for r in rels_root}
            rel_id = next(
                f"rId{n}"
                for n in range(1, len(ids) + 2)
                if f"rId{n}" not in ids
            )
            ET.SubElement(
                rels_root,
                _tag(PKG_REL, "Relationship"),
                {
                    "Id": rel_id,
                    "Type": IMAGE_REL,
                    "Target": posixpath.relpath(
                        media, posixpath.dirname(slide)
                    ),
                },
            )
        blip.set(_tag(R, "embed"), rel_id)
        # Neither an SVG of the old figure nor a crop made for it applies
        ext_list = blip.find(_tag(A, "extLst"))
        if ext_list is not None:
            for e in list(ext_list):
                if e.get("uri") == SVG_BLIP_URI:
                    ext_list.remove(e)
            if not len(ext_list):
                blip.remove(ext_list)
        src_rect = blip_fill.find(_tag(A, "srcRect"))
        if src_rect is not None:
            blip_fill.remove(src_rect)
        if size is not None and fitted is not None:
            size.set("cy", str(fitted))
        # Images the slide no longer shows
        used = {
            v
            for el in root.iter()
            for k, v in el.attrib.items()
            if k.startswith(f"{{{R}}}")
        }
        for r in list(rels_root):
            if r.get("Type") == IMAGE_REL and r.get("Id") not in used:
                self._unlinked.add(_target_part(slide, r.get("Target", "")))
                rels_root.remove(r)
        return True

    def _drop_unlinked_media(self) -> None:
        """Drop the images a figure replaced that nothing shows anymore."""
        if not self._unlinked:
            return
        linked = set()
        for name in self.parts:
            if not name.endswith(".rels"):
                continue
            folder, base = posixpath.split(name)
            source_part = posixpath.join(
                posixpath.dirname(folder), base[: -len(".rels")]
            )
            rels = self._xml.get(name)
            for r in (
                rels if rels is not None else ET.fromstring(self.parts[name])
            ):
                if r.get("TargetMode") != "External":
                    linked.add(_target_part(source_part, r.get("Target", "")))
        for part in self._unlinked - linked:
            self.parts.pop(part, None)
        self._unlinked = set()

    def get_local_projects(self, project_dir: str = ".") -> list[ProjectRef]:
        """The projects whose links are to the one in ``project_dir``: it,
        and the one the deck was last updated in, so a deck in a fork, a
        renamed project, or a project started from a template still shows
        its own project's files.
        """
        from calkit.presentations import get_project_ref, parse_project_uri

        return [
            p
            for p in (
                get_project_ref(project_dir),
                parse_project_uri(self.get_project()),
            )
            if p is not None
        ]

    def get_project(self) -> str | None:
        """The project the deck was last updated in, e.g.,
        'calkit://calkit.io/calkit/example-powerpoint', if it says.
        """
        return self._get_property(PROJECT_PROPERTY) or None

    def set_project(self, uri: str) -> bool:
        """Record the project the deck was updated in, as a custom
        document property, and say whether it changed.
        """
        return self._set_property(PROJECT_PROPERTY, uri)

    def _get_property(self, name: str) -> str | None:
        if CUSTOM_PROPS_PART not in self.parts:
            return None
        for prop in self.xml(CUSTOM_PROPS_PART):
            if prop.get("name") == name:
                return "".join(prop.itertext()).strip()
        return None

    def _set_property(self, name: str, value: str) -> bool:
        if self._get_property(name) == value:
            return False
        if CUSTOM_PROPS_PART not in self.parts:
            self.parts[CUSTOM_PROPS_PART] = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                f'<Properties xmlns="{CUSTOM_NS}" xmlns:vt="{VT_NS}"/>'
            ).encode()
            rels = self.xml("_rels/.rels")
            ids = {r.get("Id") for r in rels}
            rel_id = next(
                f"rId{n}"
                for n in range(1, len(ids) + 2)
                if f"rId{n}" not in ids
            )
            ET.SubElement(
                rels,
                _tag(PKG_REL, "Relationship"),
                {
                    "Id": rel_id,
                    "Type": CUSTOM_PROPS_REL,
                    "Target": CUSTOM_PROPS_PART,
                },
            )
            ET.SubElement(
                self.xml("[Content_Types].xml"),
                _tag(CT, "Override"),
                {
                    "PartName": "/" + CUSTOM_PROPS_PART,
                    "ContentType": CUSTOM_PROPS_TYPE,
                },
            )
        props = self.xml(CUSTOM_PROPS_PART)
        for prop in list(props):
            if prop.get("name") == name:
                props.remove(prop)
        # Property IDs start at 2 and are unique in the part
        pid = max([int(p.get("pid", 1)) for p in props] + [1]) + 1
        prop = ET.SubElement(
            props,
            _tag(CUSTOM_NS, "property"),
            {"fmtid": CUSTOM_PROPS_FMTID, "pid": str(pid), "name": name},
        )
        ET.SubElement(prop, _tag(VT_NS, "lpwstr")).text = value
        return True

    # What reviewing one takes, as calkit.docx.Document has for Word
    def _read(self, part: str) -> ET.Element:
        """A part's XML as it was opened, which isn't written back, since
        that could drop a namespace PowerPoint needs, e.g., for math."""
        if part not in self._opened:
            self._opened[part] = ET.fromstring(self.parts[part])
        return self._opened[part]

    def _get_related(self, part: str, kind: str) -> list[str]:
        """The parts a part links to with a relationship of a kind, e.g.,
        ``notesSlide``."""
        rels = self.parts.get(_rels_part(part))
        return [
            _target_part(part, r.get("Target", ""))
            for r in (ET.fromstring(rels) if rels is not None else [])
            if r.get("Type", "").endswith(f"/{kind}")
            and r.get("TargetMode") != "External"
        ]

    @property
    def _text_shapes(self) -> list[TextShape]:
        """Each shape with text or math in it, in order, without what the
        template puts on every slide, and then the slide's notes."""
        found = []
        shape_tags = (_tag(P, "sp"), _tag(P, "graphicFrame"))
        for n, slide in enumerate(self.slides):
            for part in [slide, *self._get_related(slide, "notesSlide")]:
                for el in _iter_shown(self._read(part)):
                    if el.tag not in shape_tags:
                        continue
                    ph = el.find(f"./*/{_tag(P, 'nvPr')}/{_tag(P, 'ph')}")
                    kind = ph.get("type") if ph is not None else None
                    if kind in TEMPLATE_PLACEHOLDERS:
                        continue
                    # On a notes page, only the notes are typed
                    if part != slide and kind != "body":
                        continue
                    props = el.find(f"./*/{_tag(P, 'cNvPr')}")
                    shape_id = "" if props is None else props.get("id", "")
                    paras = [
                        p
                        for p in _iter_shown(el)
                        if p.tag == _tag(A, "p")
                        and (_get_para_text(p) or _get_maths(p))
                    ]
                    if paras:
                        found.append(
                            TextShape(
                                n,
                                shape_id if part == slide else "notes",
                                paras,
                            )
                        )
        return found

    @property
    def paragraphs(self) -> list[calkit.docx.Paragraph]:
        from calkit.docx import Paragraph

        return [
            Paragraph(
                _get_para_text(p),
                self._bookmarks.get(p),
                element=p,
                maths=_get_maths(p),
                on_new_slide=p in self._on_new_slides,
            )
            for shape in self._text_shapes
            for p in shape.paras
            if _get_para_text(p) or p in self._bookmarks
        ]

    @property
    def tables(self) -> list[ET.Element]:
        return [
            el
            for slide in self.slides
            for el in _iter_shown(self._read(slide))
            if el.tag == _tag(A, "tbl")
        ]

    @property
    def display_math(self) -> list[tuple[ET.Element, ET.Element]]:
        """Each paragraph that's only math, and its first equation."""
        return [
            (p, maths[0])
            for shape in self._text_shapes
            for p in shape.paras
            if not _get_para_text(p) and (maths := _get_maths(p))
        ]

    def equations(
        self, names: list[str]
    ) -> dict[str, tuple[ET.Element | None, list[str] | None]]:
        """The equation in each named paragraph; PowerPoint doesn't track
        changes, so none are pending."""
        math_for = {
            name: next(iter(_get_maths(p)), None)
            for p, name in self._bookmarks.items()
        }
        return {n: (math_for.get(n), None) for n in names}

    @property
    def notes(self) -> list[calkit.docx.Paragraph]:
        """Footnotes, which Quarto puts on a slide of their own."""
        return []

    def add_bookmark(self, para: ET.Element, name: str, bid: int) -> None:
        self._bookmarks[para] = name

    def write_original(self, original: calkit.docx.Original) -> None:
        """Keep what the deck says in it, in a part of its own, as Word
        documents do."""
        slides: dict[int, list[tuple[str, list[str]]]] = {
            n: [] for n in range(len(self.slides))
        }
        for shape in self._text_shapes:
            slides[shape.slide].append(
                (
                    shape.id,
                    [
                        self._bookmarks[p]
                        for p in shape.paras
                        if p in self._bookmarks
                    ],
                )
            )
        original.slides = [
            (self.slide_ids[n], shapes) for n, shapes in slides.items()
        ]
        n = 1
        while f"customXml/item{n}.xml" in self.parts:
            n += 1
        self.parts[f"customXml/item{n}.xml"] = original.to_xml()
        self.parts[f"customXml/itemProps{n}.xml"] = original.make_item_props()
        self.parts[f"customXml/_rels/item{n}.xml.rels"] = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<Relationships xmlns="{PKG_REL}"><Relationship Id="rId1" '
            f'Type="{CUSTOM_XML_REL}Props" Target="itemProps{n}.xml"/>'
            "</Relationships>"
        ).encode()
        rels = self.xml(_rels_part(self._main))
        ids = {r.get("Id") for r in rels}
        ET.SubElement(
            rels,
            _tag(PKG_REL, "Relationship"),
            {
                "Id": next(
                    f"rId{i}"
                    for i in range(1, len(ids) + 2)
                    if f"rId{i}" not in ids
                ),
                "Type": CUSTOM_XML_REL,
                "Target": posixpath.relpath(
                    f"customXml/item{n}.xml", posixpath.dirname(self._main)
                ),
            },
        )
        ET.SubElement(
            self.xml("[Content_Types].xml"),
            _tag(CT, "Override"),
            {
                "PartName": f"/customXml/itemProps{n}.xml",
                "ContentType": "application/vnd.openxmlformats-officedocument"
                ".customXmlProperties+xml",
            },
        )

    def read_original(self) -> calkit.docx.Original | None:
        """What the deck said when it was sent, if it says, matching its
        paragraphs to those it had."""
        from calkit.docx import Original

        for name, data in self.parts.items():
            if re.fullmatch(r"customXml/item\d+\.xml", name):
                original = Original.from_xml(data)
                if original is not None:
                    self._match(original)
                    return original
        return None

    def _match(self, original: calkit.docx.Original) -> None:
        """Bookmark the paragraphs as they were sent.

        Slides and shapes keep their IDs in PowerPoint, but other apps
        number them again, so they're matched by what they say too.
        """

        def read(text: str) -> collections.Counter:
            return collections.Counter(text.lower().split())

        def pair(
            sent: list[tuple[str, collections.Counter]],
            now: list[tuple[str, collections.Counter]],
        ) -> dict[int, int]:
            """What each of those now was when sent, by index."""
            scores = []
            for i, (sent_id, was) in enumerate(sent):
                for j, (now_id, words) in enumerate(now):
                    total = was.total() + words.total()
                    score = 2 * (was & words).total() / total if total else 0
                    score += 0.3 * (sent_id == now_id)
                    if score >= 0.3:
                        scores.append((-score, abs(i - j), i, j))
            pairs: dict[int, int] = {}
            for *_, i, j in sorted(scores):
                if j not in pairs and i not in pairs.values():
                    pairs[j] = i
            return pairs

        # Math has no text, but takes a place
        said = original.paragraphs
        shapes: dict[int, list[TextShape]] = {
            n: [] for n in range(len(self.slides))
        }
        for shape in self._text_shapes:
            shapes[shape.slide].append(shape)
        texts = {
            p: _get_para_text(p) or "\ufffc"
            for found in shapes.values()
            for shape in found
            for p in shape.paras
        }
        sent_slides = original.slides
        slide_pairs = pair(
            [
                (
                    slide_id,
                    read(
                        " ".join(
                            said.get(n, "") for _, names in sent for n in names
                        )
                    ),
                )
                for slide_id, sent in sent_slides
            ],
            [
                (
                    self.slide_ids[n],
                    read(" ".join(texts[p] for s in found for p in s.paras)),
                )
                for n, found in shapes.items()
            ],
        )
        order = [slide_pairs[n] for n in sorted(slide_pairs)]
        self.slides_reordered = order != sorted(order)
        for n, found in shapes.items():
            if n not in slide_pairs:
                self._on_new_slides |= {p for s in found for p in s.paras}
                continue
            sent = sent_slides[slide_pairs[n]][1]
            shape_pairs = pair(
                [
                    (i, read(" ".join(said.get(n, "") for n in names)))
                    for i, names in sent
                ],
                [
                    (s.id, read(" ".join(texts[p] for p in s.paras)))
                    for s in found
                ],
            )
            # Those left, if it's as many as there were, are in order
            left = [
                i for i in range(len(sent)) if i not in shape_pairs.values()
            ]
            new = [j for j in range(len(found)) if j not in shape_pairs]
            if len(left) == len(new):
                shape_pairs.update(zip(new, left))
            for j, i in shape_pairs.items():
                names, paras = sent[i][1], found[j].paras
                was = [said.get(name) or "\ufffc" for name in names]
                now = [texts[p] for p in paras]
                for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(
                    a=was, b=now, autojunk=False
                ).get_opcodes():
                    if tag == "equal" or i2 - i1 == j2 - j1:
                        self._bookmarks.update(zip(paras[j1:j2], names[i1:i2]))
                        continue
                    # Paragraphs were added or removed among those edited
                    edited = pair(
                        [("", read(t)) for t in was[i1:i2]],
                        [("-", read(t)) for t in now[j1:j2]],
                    )
                    for to, of in edited.items():
                        self._bookmarks[paras[j1 + to]] = names[i1 + of]

    @property
    def media_hashes(self) -> dict[str, str]:
        """The images its slides show, by part name, not counting those of
        equations that PowerPoint keeps for apps that can't show them."""
        found = {}
        for slide in self.slides:
            rels = {
                r.get("Id"): _target_part(slide, r.get("Target", ""))
                for r in ET.fromstring(
                    self.parts.get(_rels_part(slide), b"<none/>")
                )
                if r.get("TargetMode") != "External"
            }
            for el in _iter_shown(self._read(slide)):
                part = (
                    rels.get(el.get(_tag(R, "embed")))
                    if el.tag == _tag(A, "blip")
                    else None
                )
                if part in self.parts:
                    found[part] = hashlib.sha1(self.parts[part]).hexdigest()
        return found

    @property
    def last_modified_by(self) -> str | None:
        for el in ET.fromstring(
            self.parts.get("docProps/core.xml", b"<none/>")
        ):
            if el.tag.endswith("}lastModifiedBy"):
                return el.text
        return None

    def set_identifier(self, value: str) -> None:
        from calkit.docx import DC

        if "docProps/core.xml" not in self.parts:
            return
        core = self.xml("docProps/core.xml")
        el = core.find(_tag(DC, "identifier"))
        if el is None:
            el = ET.SubElement(core, _tag(DC, "identifier"))
        el.text = value

    @property
    def paragraphs_with_images(self) -> set[int]:
        """What comments on pictures say they're in."""
        return {-1 - n for n in range(len(self.slides))}

    @property
    def comments(self) -> list[calkit.docx.Comment]:
        """Its comments, on the paragraph they're about, if they say, or
        else the first of their shape or slide."""
        from calkit.docx import Comment, normalize

        names: dict[str, str] = {}
        for part in ("ppt/authors.xml", "ppt/commentAuthors.xml"):
            for el in ET.fromstring(self.parts.get(part, b"<none/>")):
                names[el.get("id", "")] = el.get("name", "")
        shapes = self._text_shapes
        out: list[Comment] = []

        def read_text(el: ET.Element | None) -> str:
            return "\n".join(
                "".join(t.text or "" for t in p.iter(_tag(A, "t")))
                for p in (el.iter(_tag(A, "p")) if el is not None else [])
            ).strip()

        def add(
            el: ET.Element,
            key: str,
            text: str,
            date: str | None,
            parent: str | None,
            anchor: dict,
        ) -> None:
            out.append(
                Comment(
                    names.get(el.get("authorId", "")) or "PowerPoint",
                    date,
                    text,
                    key,
                    parent_id=parent,
                    done=el.get("status") in ("resolved", "closed"),
                    **anchor,
                )
            )

        for n, slide in enumerate(self.slides):
            on_slide = [s for s in shapes if s.slide == n]
            first = next(
                (
                    self._bookmarks[p]
                    for s in on_slide
                    for p in s.paras
                    if p in self._bookmarks
                ),
                None,
            )
            for part in self._get_related(slide, "comments"):
                for cm in self._read(part):
                    if cm.tag == _tag(P, "cm"):
                        # As older versions write them, each with a place on
                        # the slide rather than what it's on
                        key = f"{cm.get('authorId')}-{cm.get('idx')}"
                        parent = next(cm.iter(_tag(P15, "parentCm")), None)
                        text_el = cm.find(_tag(P, "text"))
                        add(
                            cm,
                            key,
                            (text_el.text or "").strip()
                            if text_el is not None
                            else "",
                            cm.get("dt"),
                            f"{parent.get('authorId')}-{parent.get('idx')}"
                            if parent is not None
                            else None,
                            {"bookmark": first},
                        )
                        continue
                    if cm.tag != _tag(P188, "cm"):
                        continue
                    marks = {el.tag.rpartition("}")[2]: el for el in cm.iter()}
                    anchor: dict = {"bookmark": first}
                    shape_id = next(
                        (
                            marks[m].get("id")
                            for m in ("spMk", "graphicFrameMk")
                            if m in marks
                        ),
                        None,
                    )
                    shape = next(
                        (s for s in on_slide if s.id == shape_id), None
                    )
                    if shape is not None:
                        anchor = self._get_anchor(
                            slide, shape, marks.get("txMk"), first
                        )
                    elif "picMk" in marks:
                        # Its caption is the next text on the slide
                        order = [
                            props.get("id", "")
                            for props in _iter_shown(self._read(slide))
                            if props.tag == _tag(P, "cNvPr")
                        ]
                        pic_id = marks["picMk"].get("id", "")
                        below = set(
                            order[order.index(pic_id) :]
                            if pic_id in order
                            else []
                        )
                        anchor["paragraph_n"] = -1 - n
                        anchor["next_bookmark"] = next(
                            (
                                self._bookmarks[p]
                                for s in on_slide
                                if s.id in below
                                for p in s.paras
                                if p in self._bookmarks
                            ),
                            None,
                        )
                    key = cm.get("id", "")
                    add(
                        cm,
                        key,
                        read_text(cm.find(_tag(P188, "txBody"))),
                        cm.get("created"),
                        None,
                        anchor,
                    )
                    for reply in cm.iter(_tag(P188, "reply")):
                        add(
                            reply,
                            reply.get("id", ""),
                            read_text(reply.find(_tag(P188, "txBody"))),
                            reply.get("created"),
                            key,
                            {},
                        )
        for c in out:
            c.highlight = normalize(c.highlight) if c.highlight else None
        return out

    def _get_anchor(
        self,
        slide: str,
        shape: TextShape,
        selected: ET.Element | None,
        default: str | None,
    ) -> dict:
        """Where a comment on a shape, or on text selected in it, is."""
        marked = [p for p in shape.paras if p in self._bookmarks]
        anchor: dict = {
            "bookmark": self._bookmarks[marked[0]] if marked else default
        }
        if selected is None or not marked:
            return anchor
        # Counted in characters from the start of the shape's text, with
        # one between paragraphs
        start = int(selected.get("cp", "0"))
        end = start + int(selected.get("len", "0"))
        at = 0
        el = next(
            el
            for el in _iter_shown(self._read(slide))
            if shape.paras[0] in list(el.iter())
            and el.tag in (_tag(P, "sp"), _tag(P, "graphicFrame"))
        )
        for p in el.iter(_tag(A, "p")):
            text = _get_para_text(p, as_typed=True)
            if at <= start <= at + len(text) and p in self._bookmarks:
                anchor["bookmark"] = self._bookmarks[p]
                highlight = text[start - at : end - at]
                # Selecting all of it is a comment on the paragraph
                if highlight.strip() and highlight.strip() != text.strip():
                    anchor["highlight"] = highlight
                    anchor["highlight_occ"] = text[: start - at].count(
                        highlight
                    )
                break
            at += len(text) + 1
        return anchor

    def save(self, path: str | None = None) -> None:
        """Write it, beside the output first and then moved into place, so
        a failure leaves what was there.
        """
        from calkit.docx import _dump

        self._drop_unlinked_media()
        for part, root in self._xml.items():
            self.parts[part] = _dump(root, self.parts[part])
        self._xml = {}
        output = path or self.path
        folder = os.path.dirname(os.path.abspath(output))
        os.makedirs(folder, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=folder, suffix=".pptx")
        os.close(fd)
        try:
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
                for name, data in self.parts.items():
                    # Undated, so the same content makes the same file
                    info = zipfile.ZipInfo(name)
                    info.create_system = 3
                    info.external_attr = 0o600 << 16
                    z.writestr(info, data, zipfile.ZIP_DEFLATED)
            # As readable as it was, since temporary files are only the
            # user's own
            if os.path.exists(output):
                shutil.copymode(output, tmp)
            os.replace(tmp, output)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)


def _read_figure(path: str, dpi: int) -> tuple[bytes, str, tuple[int, int]]:
    """A figure's bytes as a picture, their extension, and its size, with a
    PDF's first page as a PNG at ``dpi``.
    """
    from PIL import Image

    ext = os.path.splitext(path)[1].lower()
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    if ext == ".pdf":
        import pypdfium2 as pdfium

        pdf = pdfium.PdfDocument(path)
        try:
            image = pdf[0].render(scale=dpi / 72).to_pil()
        finally:
            pdf.close()
        buf = io.BytesIO()
        image.save(buf, format="PNG")
        return buf.getvalue(), ".png", image.size
    if ext not in IMAGE_TYPES:
        raise ValueError(
            f"A figure in a slide can be a PNG, JPEG, GIF, or PDF, not '{path}'"
        )
    with open(path, "rb") as f:
        data = f.read()
    with Image.open(io.BytesIO(data)) as image:
        return data, ext, image.size


def _convert_markers(para: ET.Element) -> bool:
    """Turn the values typed in braces in a paragraph, e.g.,
    '{{calkit:results/wake.json?kind=value&key=deficit}}', into fields,
    each in the style of the run it starts in, and say whether there were
    any.

    PowerPoint can split what's typed into runs, e.g., where it checks
    spelling, so a value can span several.
    """
    changed = False
    i = 0
    while i < len(para):
        if para[i].tag != _tag(A, "r"):
            i += 1
            continue
        j = i
        while j < len(para) and para[j].tag == _tag(A, "r"):
            j += 1
        runs = list(para)[i:j]
        texts = [r.findtext(_tag(A, "t")) or "" for r in runs]
        joined = "".join(texts)
        if MARKER_RE.search(joined) is None:
            i = j
            continue
        # Which run each character came from, so the rest keep their style
        owner = [k for k, t in enumerate(texts) for _ in t]
        new: list[ET.Element] = []

        def add_text(start: int, end: int) -> None:
            while start < end:
                k = owner[start]
                stop = start
                while stop < end and owner[stop] == k:
                    stop += 1
                run = copy.deepcopy(runs[k])
                t = run.find(_tag(A, "t"))
                assert t is not None
                t.text = joined[start:stop]
                new.append(run)
                start = stop

        pos = 0
        for m in MARKER_RE.finditer(joined):
            add_text(pos, m.start())
            field = ET.Element(
                _tag(A, "fld"),
                {"id": "{" + str(uuid.uuid4()).upper() + "}", "type": m[1]},
            )
            props = runs[owner[m.start()]].find(_tag(A, "rPr"))
            if props is not None:
                field.append(copy.deepcopy(props))
            ET.SubElement(field, _tag(A, "t")).text = m[0]
            new.append(field)
            pos = m.end()
        add_text(pos, len(joined))
        for r in runs:
            para.remove(r)
        for k, el in enumerate(new):
            para.insert(i + k, el)
        i += len(new)
        changed = True
    return changed


def _get_fitted_height(
    root: ET.Element,
    pic: ET.Element,
    size: ET.Element,
    width: int,
    height: int,
) -> int | None:
    """A picture's height for a figure's shape at its width, through any
    groups stretching it.
    """
    parents = {c: p for p in root.iter() for c in p}
    scale_x = scale_y = 1.0
    el = pic
    while el in parents:
        el = parents[el]
        if el.tag != _tag(P, "grpSp"):
            continue
        xfrm = el.find(f"{_tag(P, 'grpSpPr')}/{_tag(A, 'xfrm')}")
        ext_el = None if xfrm is None else xfrm.find(_tag(A, "ext"))
        ch_ext = None if xfrm is None else xfrm.find(_tag(A, "chExt"))
        if ext_el is None or ch_ext is None:
            continue
        ch_cx, ch_cy = int(ch_ext.get("cx", 0)), int(ch_ext.get("cy", 0))
        if ch_cx and ch_cy:
            scale_x *= int(ext_el.get("cx", 0)) / ch_cx
            scale_y *= int(ext_el.get("cy", 0)) / ch_cy
    if not scale_y:
        return None
    return round(int(size.get("cx", 0)) * scale_x * height / (width * scale_y))


def _iter_shown(el: ET.Element) -> Iterator[ET.Element]:
    """An element and all in it, without the copies kept for apps that
    can't show something, e.g., a picture of an equation."""
    yield el
    for child in el:
        if child.tag != FALLBACK:
            yield from _iter_shown(child)


def _get_para_text(para: ET.Element, as_typed: bool = False) -> str:
    """A paragraph's text without its math."""
    from calkit.docx import normalize

    text = ""
    for el in para:
        if el.tag in (_tag(A, "r"), _tag(A, "fld")):
            text += el.findtext(_tag(A, "t")) or ""
        elif el.tag == _tag(A, "br"):
            text += " "
    return text if as_typed else normalize(text)


def _get_maths(para: ET.Element) -> list[ET.Element]:
    from calkit.docx import M

    return [
        math
        for el in para
        if el.tag == _tag(A14, "m")
        for math in el.iter(_tag(M, "oMath"))
    ]


def _get_text(tx_body: ET.Element) -> str:
    """A shape's or cell's text as it shows, with a line per paragraph or
    line break.
    """
    return "\n".join(
        "".join(
            "\n"
            if el.tag == _tag(A, "br")
            else el.findtext(_tag(A, "t")) or ""
            for el in p
            if el.tag in (_tag(A, "r"), _tag(A, "fld"), _tag(A, "br"))
        )
        for p in tx_body.findall(_tag(A, "p"))
    )


def _set_text(tx_body: ET.Element, text: str) -> bool:
    """Replace a shape's or cell's text, a paragraph per line, in the style
    of its first run and paragraph, and say whether it changed.
    """
    if _get_text(tx_body) == text:
        return False
    paragraphs = tx_body.findall(_tag(A, "p"))
    first = paragraphs[0] if paragraphs else ET.Element(_tag(A, "p"))
    # The style of its first run, which may inherit its style, or the one
    # it would have if it had any
    lead = next(
        (el for el in first if el.tag in (_tag(A, "r"), _tag(A, "fld"))),
        None,
    )
    end_props = first.find(_tag(A, "endParaRPr"))
    run_props = end_props if lead is None else lead.find(_tag(A, "rPr"))
    para_props = first.find(_tag(A, "pPr"))
    for p in paragraphs:
        tx_body.remove(p)
    for line in text.split("\n"):
        p = ET.SubElement(tx_body, _tag(A, "p"))
        if para_props is not None:
            p.append(copy.deepcopy(para_props))
        if line:
            r = ET.SubElement(p, _tag(A, "r"))
            if run_props is not None:
                props = copy.deepcopy(run_props)
                props.tag = _tag(A, "rPr")
                r.append(props)
            ET.SubElement(r, _tag(A, "t")).text = line
        end_style = run_props if run_props is not None else end_props
        if end_style is not None:
            end = copy.deepcopy(end_style)
            end.tag = _tag(A, "endParaRPr")
            p.append(end)
    return True


def _fill_table(frame: ET.Element, rows: list[list[str]]) -> bool:
    """Fill a table's cells, header first, adding or removing rows and
    columns to fit, each new one styled like the last, and say whether it
    changed.

    Its width stays the same, shared equally if the number of columns
    changes, and merged cells are split.
    """
    tbl = frame.find(f".//{_tag(A, 'tbl')}")
    assert tbl is not None
    n_cols = max(len(r) for r in rows)
    rows = [r + [""] * (n_cols - len(r)) for r in rows]
    trs = tbl.findall(_tag(A, "tr"))
    merges = ("gridSpan", "rowSpan", "hMerge", "vMerge")

    def get_cell_text(tc: ET.Element) -> str:
        body = tc.find(_tag(A, "txBody"))
        return "" if body is None else _get_text(body)

    current = [
        [get_cell_text(tc) for tc in tr.findall(_tag(A, "tc"))] for tr in trs
    ]
    merged = any(
        tc.get(m)
        for tr in trs
        for tc in tr.findall(_tag(A, "tc"))
        for m in merges
    )
    if current == rows and not merged:
        return False

    def drop_ids(el: ET.Element) -> ET.Element:
        # A copied row or column can't keep the ID PowerPoint gave the first
        for ext_list in el.findall(_tag(A, "extLst")):
            el.remove(ext_list)
        return el

    # Columns, sharing the table's width if their number changes
    grid = tbl.find(_tag(A, "tblGrid"))
    assert grid is not None
    cols = grid.findall(_tag(A, "gridCol"))
    if len(cols) != n_cols:
        total = sum(int(c.get("w", 0)) for c in cols)
        for c in cols[n_cols:]:
            grid.remove(c)
        for _ in range(n_cols - len(cols)):
            grid.append(drop_ids(copy.deepcopy(cols[-1])))
        for c in grid.findall(_tag(A, "gridCol")):
            c.set("w", str(total // n_cols))
    # Rows, each new one like the last
    for tr in trs[len(rows) :]:
        tbl.remove(tr)
    for _ in range(len(rows) - len(trs)):
        tbl.append(drop_ids(copy.deepcopy(trs[-1])))
    for tr, row in zip(tbl.findall(_tag(A, "tr")), rows):
        tcs = tr.findall(_tag(A, "tc"))
        for tc in tcs[n_cols:]:
            tr.remove(tc)
        for _ in range(n_cols - len(tcs)):
            # Cells come before the row's extensions
            tr.insert(len(tr.findall(_tag(A, "tc"))), copy.deepcopy(tcs[-1]))
        for tc, text in zip(tr.findall(_tag(A, "tc")), row):
            for m in merges:
                tc.attrib.pop(m, None)
            body = tc.find(_tag(A, "txBody"))
            if body is None:
                body = ET.Element(_tag(A, "txBody"))
                ET.SubElement(body, _tag(A, "bodyPr"))
                ET.SubElement(body, _tag(A, "lstStyle"))
                tc.insert(0, body)
            _set_text(body, text)
    # Its frame's height, which PowerPoint grows to fit text when it opens
    size = frame.find(f"{_tag(P, 'xfrm')}/{_tag(A, 'ext')}")
    if size is not None:
        size.set(
            "cy",
            str(sum(int(tr.get("h", 0)) for tr in tbl.findall(_tag(A, "tr")))),
        )
    return True


def update_figures(
    source: str,
    placements: list[Placement],
    output: str | None = None,
    dpi: int = 300,
) -> None:
    """Put each figure in place of its picture, keeping the picture's
    position and width, so its height follows the figure's shape.

    Writes ``output``, or ``source`` itself if there's none, raising
    ``ValueError`` before writing anything if a figure has nowhere to go.
    A PDF figure becomes a PNG at ``dpi``.
    """
    pres = Presentation(source)
    for placement in placements:
        slide = pres.slide(placement.slide)
        root = pres.xml(slide)
        # Which picture it replaces
        pictures = list(root.iter(_tag(P, "pic")))
        names = [
            pic.find(f"{_tag(P, 'nvPicPr')}/{_tag(P, 'cNvPr')}")
            for pic in pictures
        ]
        matches = [
            pic
            for pic, name in zip(pictures, names)
            if placement.picture is None
            or (name is not None and name.get("name") == placement.picture)
        ]
        if placement.picture is None and len(pictures) != 1:
            raise ValueError(
                f"Slide {placement.slide} has {len(pictures)} pictures, "
                "so say which by its name"
            )
        if len(matches) != 1:
            raise ValueError(
                f"Slide {placement.slide} has {len(matches) or 'no'} "
                f"picture{'s' * (len(matches) > 1)} named "
                f"'{placement.picture}'"
            )
        try:
            pres._put_figure(slide, matches[0], placement.path, dpi=dpi)
        except FileNotFoundError:
            raise ValueError(f"'{placement.path}' doesn't exist") from None
        except ValueError as e:
            if str(e) == "it has no image to replace":
                raise ValueError(
                    f"Picture '{placement.picture}' on slide "
                    f"{placement.slide} has no image to replace"
                ) from None
            raise
    pres.save(output)


def update_components(
    source: str,
    output: str | None = None,
    project_dir: str = ".",
    dpi: int = 300,
    relink: bool = False,
    project: ProjectRef | None = None,
) -> list[tuple[LinkedShape, bool]]:
    """Put the figures, values, and tables a deck's shapes are linked to in
    them, from the project in ``project_dir``, which is ``project``, if only
    the files it shows are there, e.g., fetched from a hub.

    Writes ``output``, or ``source`` itself if anything changed, and
    returns each linked shape and whether what it shows changed. If the
    project has an owner and name, links to it are rewritten to name it as
    it is now, e.g., in a fork, with its hub, so they still lead to it from
    a copy kept elsewhere, and it's recorded as the project the deck was
    updated in. Shapes locked to a version are left as they are. Raises
    ``ValueError`` before writing anything if a shape can't be filled, or if
    the deck is from another project, whose files can have the same paths,
    unless it's to ``relink`` it.
    """
    from calkit.presentations import get_project_ref, parse_project_uri

    pres = Presentation(source)
    recorded = parse_project_uri(pres.get_project())
    here = project or get_project_ref(project_dir)
    if recorded not in (None, here) and not relink:
        raise ValueError(
            f"{source} is from {pres.get_project()}, not "
            f"{here.uri if here else os.path.abspath(project_dir)}; use "
            "--relink to link it to this project instead"
        )
    done = pres.fill(project_dir=project_dir, dpi=dpi)
    changed = any(c for _, c in done)
    if here is not None:
        for linked, _ in done:
            tag = dataclasses.replace(linked.component, project=here).tag
            if linked.component.rev is None and tag != linked.component.tag:
                linked.set_tag(tag)
                changed = True
        changed = pres.set_project(here.uri) or changed
    if output is not None or changed:
        pres.save(output)
    return done


def find_project(source: str, tmp_dir: str) -> tuple[str, ProjectRef | None]:
    """Where to fill a deck from, as ``update_components`` takes it: the
    current project, or, outside of one, e.g., for a deck that was emailed,
    the deck's own, from the folder it's in, elsewhere on this machine, or
    its hub, with the files it shows fetched to ``tmp_dir``.

    Raises ``ValueError`` if the deck says which project it's from, but that
    can't be read.
    """
    import calkit.core
    from calkit.presentations import (
        fetch_files,
        find_checkout,
        get_names,
        get_project_ref,
        parse_project_uri,
    )

    def get_dir(wdir: str) -> str | None:
        found = calkit.core.find_project_dir(wdir)
        has_info = os.path.isfile(os.path.join(found, "calkit.yaml"))
        return found if has_info else None

    here = get_dir(".")
    if here is not None:
        return "." if here == os.path.realpath(".") else here, None
    pres = Presentation(source)
    project = parse_project_uri(pres.get_project())
    holder = get_dir(os.path.dirname(source) or ".")
    if holder is not None and project in (None, get_project_ref(holder)):
        return holder, None
    if project is None:
        return ".", None
    checkout = find_checkout(project)
    if checkout is not None:
        return checkout, None

    def get_paths() -> list[str]:
        linked = pres.get_linked_shapes(get_names(tmp_dir), [project])
        return [s.component.path for s in linked if s.component.rev is None]

    try:
        fetch_files(project, get_paths, tmp_dir)
    except ValueError as e:
        raise ValueError(
            f"Can't read {source}'s project, {project.uri}: not on this "
            f"machine, and {e}"
        ) from None
    return tmp_dir, project


def get_linked_components(
    path: str, project_dir: str | None = None
) -> list[Component]:
    """The figures, values, and tables a deck's shapes are linked to, in
    the order they're shown, each once, or none if it can't be read, leaving
    out ones locked to a version, which don't follow their files.

    Read again only when the deck's size or time changes, since the
    pipeline asks before every run and status check.
    """
    import json

    import calkit.core
    from calkit.presentations import get_names, get_project_ref

    cache_fpath = os.path.join(project_dir or ".", LINKS_CACHE_FPATH)
    full_path = os.path.join(project_dir or ".", path)
    try:
        stat = os.stat(full_path)
    except OSError:
        return []
    names = get_names(project_dir or ".")
    here = get_project_ref(project_dir or ".")
    # A name's path, or the project's name, can change without the deck
    # changing
    signature = [
        stat.st_size,
        stat.st_mtime_ns,
        {k: {n: list(v) for n, v in names[k].items()} for k in sorted(names)},
        None if here is None else here.uri,
    ]
    try:
        with open(cache_fpath, encoding="utf-8") as f:
            cache = json.load(f)
    except (OSError, ValueError):
        cache = {}
    if not isinstance(cache, dict):
        cache = {}
    entry = cache.get(path)
    if (
        isinstance(entry, dict)
        and entry.get("signature") == signature
        and isinstance(entry.get("components"), list)
    ):
        try:
            return [
                Component(
                    **(
                        c
                        | {
                            "options": tuple(map(tuple, c.get("options", []))),
                            "project": (
                                ProjectRef(**c["project"])
                                if c.get("project")
                                else None
                            ),
                        }
                    )
                )
                for c in entry["components"]
            ]
        except TypeError:
            pass
    try:
        pres = Presentation(full_path)
        shapes = pres.get_linked_shapes(
            names, pres.get_local_projects(project_dir or ".")
        )
    except Exception:
        # Exporting says what's wrong
        shapes = []
    components = list(
        dict.fromkeys(s.component for s in shapes if s.component.rev is None)
    )
    cache[path] = {
        "signature": signature,
        "components": [dataclasses.asdict(c) for c in components],
    }
    try:
        calkit.core.ensure_local_dir(project_dir)
        with open(cache_fpath, "w", encoding="utf-8") as f:
            json.dump(cache, f, sort_keys=True)
    except OSError:
        pass
    return components


def get_linked_paths(path: str, project_dir: str | None = None) -> list[str]:
    """The project files a deck's shapes are linked to, relative to the
    project, in the order they're shown, or none if it can't be read.
    """
    return list(
        dict.fromkeys(c.path for c in get_linked_components(path, project_dir))
    )
