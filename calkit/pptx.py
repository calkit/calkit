"""Editing PowerPoint files, e.g., to put a pipeline's figures in a deck."""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import io
import os
import posixpath
import re
import tempfile
import uuid
import zipfile
from collections.abc import Iterable
from typing import Any
from xml.etree import ElementTree as ET

from calkit.presentations import (
    TABLE_KINDS,
    TEXT_KINDS,
    Component,
    InlineValue,
    Names,
    Origin,
    ProjectRef,
    get_component,
    get_marker_pattern,
    get_rows,
    get_text,
)

P = "http://schemas.openxmlformats.org/presentationml/2006/main"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
CT = "http://schemas.openxmlformats.org/package/2006/content-types"
IMAGE_REL = R + "/image"
TAGS_REL = R + "/tags"
TAGS_TYPE = (
    "application/vnd.openxmlformats-officedocument.presentationml.tags+xml"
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
MARKER_RE = re.compile(get_marker_pattern())
# What each deck's shapes are linked to, read again when it changes
LINKS_CACHE_FPATH = os.path.join(".calkit", "local", "pptx-links.json")
# Placeholders a template puts on every slide, rather than what it shows
TEMPLATE_PLACEHOLDERS = {"dt", "ftr", "sldNum"}
# What PowerPoint counts as a shape, groups included, in a slide's order
SHAPE_TAGS = ("sp", "pic", "graphicFrame", "grpSp", "cxnSp")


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
class LinkedShape:
    """A shape that includes a project's figure, value, or table, by a link
    to it.
    """

    slide: int
    name: str
    component: Component
    # The shape, or for a value in its text, the field showing it
    element: ET.Element = dataclasses.field(repr=False, compare=False)
    # The shape, whichever it is
    shape: ET.Element = dataclasses.field(repr=False, compare=False)
    # What its file was when it was put there, if that's recorded
    source: dict | None = dataclasses.field(default=None, compare=False)
    # Where its project's files are read from, once found
    origin: Origin | None = dataclasses.field(default=None, compare=False)
    # Why what it shows can't be read, if it can't
    error: str | None = dataclasses.field(default=None, compare=False)

    @property
    def inline(self) -> bool:
        return self.element.tag == _tag(A, "fld")

    @property
    def where(self) -> str:
        from calkit.presentations import get_shown_name

        return f"slide {self.slide}'s '{get_shown_name(self.name)}'"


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
        # Whether values recorded in shapes' tags became fields, which is
        # worth saving even if nothing else changed
        self.converted = False
        # Values recorded in shapes' tags whose text was edited away, by
        # where they were
        self.unmatched: list[tuple[str, InlineValue]] = []
        main = next(
            _target_part("", r.get("Target", ""))
            for r in ET.fromstring(self.parts["_rels/.rels"])
            if r.get("Type", "").endswith("/officeDocument")
        )
        main_rels = {
            r.get("Id"): _target_part(main, r.get("Target", ""))
            for r in ET.fromstring(self.parts[_rels_part(main)])
        }
        # The slides' parts in order, as the presentation lists them
        self.slides = [
            main_rels[s.get(_tag(R, "id"), "")]
            for s in ET.fromstring(self.parts[main]).iter(_tag(P, "sldId"))
        ]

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

    def get_shapes(self, number: int) -> list[ET.Element]:
        """A slide's shapes, groups included, in the order PowerPoint lists
        them, i.e., each group before what's in it.
        """
        tags = {_tag(P, t) for t in SHAPE_TAGS}
        root = self.xml(self.slide(number))
        return [el for el in root.iter() if el.tag in tags]

    def get_shape(self, number: int, name: str, index: int = 0) -> ET.Element:
        """A shape on a slide by its name in PowerPoint's selection pane,
        and which of those with that name it is, from 0.
        """
        named = [el for el in self.get_shapes(number) if _get_name(el) == name]
        if not 0 <= index < len(named):
            raise ValueError(f"Slide {number} has no shape '{name}'")
        return named[index]

    def get_shape_tags(
        self, number: int, shape: ET.Element
    ) -> ET.Element | None:
        """The hidden tags an add-in set on a shape, as their list's XML,
        or None if it has none.
        """
        slide = self.slide(number)
        ref = shape.find(
            f"./*/{_tag(P, 'nvPr')}/{_tag(P, 'custDataLst')}/{_tag(P, 'tags')}"
        )
        if ref is None:
            return None
        target = {
            r.get("Id"): _target_part(slide, r.get("Target", ""))
            for r in self.xml(_rels_part(slide))
            if r.get("Type") == TAGS_REL
        }.get(ref.get(_tag(R, "id")))
        if target is None or target not in self.parts:
            return None
        return self.xml(target)

    def link(
        self,
        number: int,
        shape: ET.Element,
        tag: str,
        start: int | None = None,
        text: str | None = None,
    ) -> None:
        """Link a shape to what it shows by its alt text, or, given where
        a value is in its text, that value, as a field.

        Raises ``ValueError`` if the value's text isn't there, e.g., it's
        already a field.
        """
        from calkit.presentations import (
            COMPONENT_TAG,
            get_shown_name,
            is_tag,
            locate_inline_value,
        )

        if start is None:
            props = shape.find(f"./*/{_tag(P, 'cNvPr')}")
            if props is None:
                raise ValueError("It can't be linked")
            if is_tag(props.get("title")):
                props.attrib.pop("title")
            self._set_shape_tag(number, shape, COMPONENT_TAG, tag)
            return
        tx_body = shape.find(_tag(P, "txBody"))
        value = InlineValue(tag, text or "", start)
        at = (
            None
            if tx_body is None
            else locate_inline_value(
                _get_shape_text(tx_body, mask_fields=True)[0], value
            )
        )
        if (
            tx_body is None
            or at is None
            or not _shape_span_to_field(tx_body, at, at + len(value.text), tag)
        ):
            raise ValueError(
                f"Slide {number}'s '{get_shown_name(_get_name(shape))}' "
                f"doesn't show "
                f"'{value.text}' outside a field"
            )

    def _get_shape_tag(
        self, number: int, shape: ET.Element, name: str
    ) -> ET.Element | None:
        """One of a shape's hidden tags, by its name, or None if it has
        none by that name.
        """
        tags = self.get_shape_tags(number, shape)
        return (
            None
            if tags is None
            else next(
                (
                    t
                    for t in tags.findall(_tag(P, "tag"))
                    if (t.get("name") or "").upper() == name
                ),
                None,
            )
        )

    def get_component_tag(self, number: int, shape: ET.Element) -> str | None:
        """The link to the component a shape shows: one in its alt text
        title, as an agent or Google Slides writes it, or else its hidden
        tag's, or else the one backed up in its name, or None.

        Calkit moves a title's into the tag on saving, so one there is newer.
        """
        from calkit.presentations import (
            COMPONENT_TAG,
            is_tag,
            read_backup_name,
        )

        props = shape.find(f"./*/{_tag(P, 'cNvPr')}")
        title = None if props is None else props.get("title")
        if is_tag(title):
            return title.strip()
        tag_el = self._get_shape_tag(number, shape, COMPONENT_TAG)
        value = None if tag_el is None else tag_el.get("val")
        return (
            value.strip()
            if is_tag(value)
            else read_backup_name(_get_name(shape))
        )

    def _convert_inline_values(self, number: int) -> None:
        """Turn the values in sentences recorded in shapes' tags, as the
        add-in records them, into fields, so every deck converges on one
        way of showing them, keeping those whose text was edited away.
        """
        from calkit.presentations import (
            INLINE_VALUES_TAG,
            get_shown_name,
            locate_inline_value,
            read_inline_values,
        )

        for shape in self.get_shapes(number):
            tag_el = self._get_shape_tag(number, shape, INLINE_VALUES_TAG)
            tx_body = shape.find(_tag(P, "txBody"))
            if tag_el is None or tx_body is None:
                continue
            values = _get_unfielded(
                read_inline_values(tag_el.get("val")), _get_fields(tx_body)
            )
            where = f"slide {number}'s '{get_shown_name(_get_name(shape))}'"
            for value in values:
                text = _get_shape_text(tx_body, mask_fields=True)[0]
                at = locate_inline_value(text, value)
                if at is not None and _shape_span_to_field(
                    tx_body, at, at + len(value.text), value.tag
                ):
                    self.converted = True
                else:
                    self.unmatched.append((where, value))

    def record_components(self) -> bool:
        """Keep each shape's links in its hidden tags, out of sight, with a
        backup in its name, and say whether any changed.

        A link in a shape's alt text title moves to its component tag, since
        PowerPoint on a Mac shows the title as the alt text people read. The
        values fields show are recorded alongside any recorded values whose
        text was edited away, since the add-in can read tags but not fields.
        """
        from calkit.presentations import (
            COMPONENT_TAG,
            INLINE_VALUES_TAG,
            SOURCES_TAG,
            get_backup_name,
            is_tag,
            parse_tag,
            read_inline_values,
            write_inline_values,
            write_sources,
        )

        def get_link(tag: str) -> str:
            # As a source's is written, however this one was
            try:
                return parse_tag(tag).tag
            except ValueError:
                return tag

        changed = False
        for number in range(1, len(self.slides) + 1):
            for shape in self.get_shapes(number):
                props = shape.find(f"./*/{_tag(P, 'cNvPr')}")
                component_tag = self.get_component_tag(number, shape)
                if props is not None and component_tag is not None:
                    if is_tag(props.get("title")):
                        props.attrib.pop("title")
                        changed = True
                    tag_el = self._get_shape_tag(number, shape, COMPONENT_TAG)
                    if tag_el is None or tag_el.get("val") != component_tag:
                        self._set_shape_tag(
                            number, shape, COMPONENT_TAG, component_tag
                        )
                        changed = True
                    name = _get_name(shape)
                    backup_name = get_backup_name(name, component_tag)
                    if backup_name != name:
                        props.set("name", backup_name)
                        changed = True
                tx_body = shape.find(_tag(P, "txBody"))
                values = []
                if tx_body is not None:
                    tag_el = self._get_shape_tag(
                        number, shape, INLINE_VALUES_TAG
                    )
                    old = None if tag_el is None else tag_el.get("val")
                    fields = _get_fields(tx_body)
                    values = sorted(
                        fields
                        + _get_unfielded(
                            read_inline_values(old) if old else [], fields
                        ),
                        key=lambda v: v.start,
                    )
                    new = write_inline_values(values) if values else None
                    if new != old:
                        self._set_shape_tag(
                            number, shape, INLINE_VALUES_TAG, new
                        )
                        changed = True
                # What it no longer shows needs no source
                sources = self.get_sources(number, shape)
                links = {get_link(v.tag) for v in values}
                if component_tag is not None:
                    links.add(get_link(component_tag))
                kept = {k: v for k, v in sources.items() if k in links}
                if kept != sources:
                    self._set_shape_tag(
                        number,
                        shape,
                        SOURCES_TAG,
                        write_sources(kept) if kept else None,
                    )
                    changed = True
        return changed

    def _set_shape_tag(
        self, number: int, shape: ET.Element, name: str, value: str | None
    ) -> None:
        """Set one of a shape's hidden tags, adding the part holding its
        tags if it has none, or remove it given None.
        """
        tag_el = self._get_shape_tag(number, shape, name)
        tags = self.get_shape_tags(number, shape)
        if tag_el is not None:
            if value is None:
                assert tags is not None
                tags.remove(tag_el)
            else:
                tag_el.set("val", value)
            return
        if value is None:
            return
        if tags is None:
            n = 1
            while f"ppt/tags/tag{n}.xml" in self.parts:
                n += 1
            part = f"ppt/tags/tag{n}.xml"
            self.parts[part] = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
                f'<p:tagLst xmlns:p="{P}"/>'
            ).encode()
            ET.SubElement(
                self.xml("[Content_Types].xml"),
                _tag(CT, "Override"),
                {"PartName": "/" + part, "ContentType": TAGS_TYPE},
            )
            slide = self.slide(number)
            rels = self.xml(_rels_part(slide))
            ids = {r.get("Id") for r in rels}
            rel_id = next(
                f"rId{i}"
                for i in range(1, len(ids) + 2)
                if f"rId{i}" not in ids
            )
            ET.SubElement(
                rels,
                _tag(PKG_REL, "Relationship"),
                {
                    "Id": rel_id,
                    "Type": TAGS_REL,
                    "Target": f"../tags/tag{n}.xml",
                },
            )
            nv_pr = shape.find(f"./*/{_tag(P, 'nvPr')}")
            assert nv_pr is not None
            data = nv_pr.find(_tag(P, "custDataLst"))
            if data is None:
                data = ET.Element(_tag(P, "custDataLst"))
                # It goes before any extension list, as the schema orders
                ext = nv_pr.find(_tag(P, "extLst"))
                nv_pr.insert(
                    len(nv_pr) if ext is None else list(nv_pr).index(ext),
                    data,
                )
            ET.SubElement(data, _tag(P, "tags"), {_tag(R, "id"): rel_id})
            tags = self.xml(part)
        ET.SubElement(tags, _tag(P, "tag"), {"name": name, "val": value})

    def get_linked_shapes(
        self,
        names: Names | None = None,
        local: Iterable[ProjectRef] = (),
        resolve: bool = True,
    ) -> list[LinkedShape]:
        """The shapes linked to a component, e.g.,
        'calkit://calkit.io/alice/wake/figures/rates.png?kind=figure', by
        :meth:`get_component_tag`, and the values in their text, in slide
        order, with names looked up in ``names``, and links to projects in
        ``local`` read as links to the one holding the deck, whose names
        aren't looked up without ``resolve``.

        A value in a shape's text is a field whose type is its link, which
        PowerPoint keeps and shows the text of. One typed in braces, e.g.,
        '{{calkit:results/wake.json?kind=value&key=mean_deficit}}', becomes
        a field here, in the style of where it was typed, as does one the
        add-in recorded in the shape's hidden tags, since it can't make
        fields.

        Raises ``ValueError`` for a link that names no file in the project,
        or a shape that can't show what it names, e.g., a figure in a text
        box.
        """
        from calkit.presentations import is_tag, parse_tag

        local = tuple(local)

        def get_linked(
            number: int, name: str, tag: str | None, el: ET.Element, shape: Any
        ) -> LinkedShape:
            component = (
                get_component(tag, names, local) if resolve else parse_tag(tag)
            )
            source = self.get_sources(number, shape).get(component.tag)
            return LinkedShape(number, name, component, el, shape, source)

        found = []
        self.unmatched = []
        kinds = {
            _tag(P, "pic"): "figure",
            _tag(P, "sp"): "value",
            _tag(P, "graphicFrame"): "table",
        }
        for number, part in enumerate(self.slides, start=1):
            root = self.xml(part)
            for para in list(root.iter(_tag(A, "p"))):
                _convert_markers(para)
            self._convert_inline_values(number)
            parents = {c: p for p in root.iter() for c in p}
            for el in root.iter():
                if el.tag == _tag(A, "fld") and is_tag(el.get("type")):
                    shape = el
                    while shape in parents and shape.tag not in kinds:
                        shape = parents[shape]
                    props = shape.find(f"./*/{_tag(P, 'cNvPr')}")
                    name = "" if props is None else props.get("name", "")
                    where = f"slide {number}'s '{name}'"
                    try:
                        linked = get_linked(
                            number, name, el.get("type"), el, shape
                        )
                    except ValueError as e:
                        raise ValueError(
                            f"{where} has a field linked to {e}"
                        ) from None
                    if linked.component.kind not in TEXT_KINDS:
                        raise ValueError(
                            f"{where} has a field linked to a "
                            f"{linked.component.kind}, but a field can only "
                            "show one value"
                        )
                    found.append(linked)
                    continue
                if el.tag not in kinds:
                    continue
                props = el.find(f"./*/{_tag(P, 'cNvPr')}")
                if props is None:
                    continue
                name = props.get("name", "")
                tag = self.get_component_tag(number, el)
                if tag is None:
                    continue
                where = f"slide {number}'s '{name}'"
                try:
                    linked = get_linked(number, name, tag, el, el)
                except ValueError as e:
                    raise ValueError(f"{where} is linked to {e}") from None
                component = linked.component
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
                found.append(linked)
        return found

    def fill(
        self, project_dir: str = ".", dpi: int = 300
    ) -> list[tuple[LinkedShape, bool]]:
        """Put the figures, tables, values, and results linked shapes show
        in them, from the project in ``project_dir``, keeping each shape's
        style, position, and width.

        Returns each linked shape and whether it changed, which one locked
        to a version, or linked to another project, never does. Raises
        ``ValueError`` if one can't be filled, e.g., because its file
        doesn't exist yet.
        """
        from calkit.presentations import get_names, is_local

        local = self.get_local_projects(project_dir)
        return [
            (
                linked,
                is_local(linked.component, local)
                and self.fill_shape(linked, project_dir, dpi),
            )
            for linked in self.get_linked_shapes(get_names(project_dir), local)
        ]

    def fill_shape(
        self, linked: LinkedShape, project_dir: str = ".", dpi: int = 300
    ) -> bool:
        """Put what a linked shape shows in it, from the project in
        ``project_dir``, and say whether that changed it, raising
        ``ValueError`` if it can't be.
        """
        c = linked.component
        shown = c.path
        try:
            if c.kind == "figure":
                return self._put_figure(
                    self.slides[linked.slide - 1],
                    linked.element,
                    os.path.join(project_dir, c.path),
                    dpi=dpi,
                )
            if linked.inline:
                text = get_text(c, project_dir)
                t = linked.element.find(_tag(A, "t"))
                if t is None:
                    t = ET.SubElement(linked.element, _tag(A, "t"))
                changed = t.text != text
                t.text = text
                return changed
            tx_body = linked.element.find(_tag(P, "txBody"))
            if tx_body is not None:
                return _set_text(tx_body, get_text(c, project_dir))
            return _fill_table(linked.element, get_rows(c, project_dir))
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

    def get_sources(self, number: int, shape: ET.Element) -> dict[str, dict]:
        """What the files a shape shows were when they were put there, by its
        links, as ``calkit.presentations.get_file_source`` gives them.
        """
        from calkit.presentations import SOURCES_TAG, read_sources

        tag_el = self._get_shape_tag(number, shape, SOURCES_TAG)
        return read_sources(None if tag_el is None else tag_el.get("val"))

    def set_source(self, linked: LinkedShape, source: dict) -> None:
        """Record what the file a linked shape shows was."""
        from calkit.presentations import SOURCES_TAG, write_sources

        linked.source = source
        sources = self.get_sources(linked.slide, linked.shape)
        sources[linked.component.tag] = source
        self._set_shape_tag(
            linked.slide, linked.shape, SOURCES_TAG, write_sources(sources)
        )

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

    def save(self, path: str | None = None) -> None:
        """Write it, beside the output first and then moved into place, so
        a failure leaves what was there.
        """
        from calkit.docx import _dump

        self.record_components()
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


def _get_name(shape: ET.Element) -> str:
    """A shape's name in PowerPoint's selection pane."""
    props = shape.find(f"./*/{_tag(P, 'cNvPr')}")
    return "" if props is None else props.get("name", "")


def _get_para_items(para: ET.Element) -> list[tuple[ET.Element, str]]:
    """The runs, fields, and line breaks in a paragraph, with the text each
    shows.
    """
    return [
        (
            el,
            "\n"
            if el.tag == _tag(A, "br")
            else el.findtext(_tag(A, "t")) or "",
        )
        for el in para
        if el.tag in (_tag(A, "r"), _tag(A, "fld"), _tag(A, "br"))
    ]


def _span_to_field(
    para: ET.Element,
    start: int,
    end: int,
    tag: str,
    text: str | None = None,
) -> bool:
    """Turn a paragraph's text from ``start`` to ``end`` into a field
    showing a value, in the style of the run it starts in, with ``text``
    or what it showed, and say whether it could, i.e., it's all in runs.

    PowerPoint can split text into runs, e.g., where it checks spelling, so
    a value can span several.
    """
    pos = 0
    covered: list[tuple[ET.Element, int, str]] = []
    for el, shown in _get_para_items(para):
        el_start, pos = pos, pos + len(shown)
        if not shown or pos <= start or el_start >= end:
            continue
        if el.tag != _tag(A, "r"):
            return False
        covered.append((el, el_start, shown))
    if (
        not covered
        or covered[0][1] > start
        or covered[-1][1] + len(covered[-1][2]) < end
    ):
        return False
    first, first_start, first_text = covered[0]
    last, last_start, last_text = covered[-1]
    index = list(para).index(first)
    new = []
    for run, part in [
        (first, first_text[: start - first_start]),
        (None, None),
        (last, last_text[end - last_start :]),
    ]:
        if run is None:
            field = ET.Element(
                _tag(A, "fld"),
                {"id": "{" + str(uuid.uuid4()).upper() + "}", "type": tag},
            )
            props = first.find(_tag(A, "rPr"))
            if props is not None:
                field.append(copy.deepcopy(props))
            shown = "".join(t for _, _, t in covered)[
                start - first_start : end - first_start
            ]
            ET.SubElement(field, _tag(A, "t")).text = (
                shown if text is None else text
            )
            new.append(field)
        elif part:
            run = copy.deepcopy(run)
            t = run.find(_tag(A, "t"))
            assert t is not None
            t.text = part
            new.append(run)
    for el, _, _ in covered:
        para.remove(el)
    for k, el in enumerate(new):
        para.insert(index + k, el)
    return True


def _get_shape_text(
    tx_body: ET.Element, mask_fields: bool = False
) -> tuple[str, list[tuple[ET.Element, int]]]:
    """A shape's or cell's text as it shows, with a line per paragraph or
    line break, and where each paragraph starts in it, which counts as
    PowerPoint counts, e.g., where a selection starts.

    With ``mask_fields``, what fields show is blanked out, so a search
    finds only plain text.
    """
    text = ""
    starts = []
    for i, para in enumerate(tx_body.findall(_tag(A, "p"))):
        if i:
            text += "\n"
        starts.append((para, len(text)))
        for el, shown in _get_para_items(para):
            masked = mask_fields and el.tag == _tag(A, "fld")
            text += "\0" * len(shown) if masked else shown
    return text, starts


def _get_fields(tx_body: ET.Element) -> list[InlineValue]:
    """The values a shape's fields show, each with where its text starts."""
    from calkit.presentations import is_tag

    text, starts = _get_shape_text(tx_body)
    found = []
    for para, at in starts:
        for el, shown in _get_para_items(para):
            tag = el.get("type")
            if el.tag == _tag(A, "fld") and is_tag(tag):
                found.append(InlineValue(tag, shown, at))
            at += len(shown)
    return found


def _get_unfielded(
    values: list[InlineValue], fields: list[InlineValue]
) -> list[InlineValue]:
    """The recorded values no field shows, pairing each with the nearest
    unpaired field with its link, whose text may have been updated since,
    and whose link may name the project differently, e.g., once updating
    has named it.
    """
    from calkit.presentations import parse_tag

    def get_key(tag: str) -> object:
        try:
            return dataclasses.replace(parse_tag(tag), project=None)
        except ValueError:
            return tag

    left = list(fields)
    unfielded = []
    for value in values:
        key = get_key(value.tag)
        same = [f for f in left if get_key(f.tag) == key]
        if same:
            left.remove(min(same, key=lambda f: abs(f.start - value.start)))
        else:
            unfielded.append(value)
    return unfielded


def _shape_span_to_field(
    tx_body: ET.Element, start: int, end: int, tag: str
) -> bool:
    """:func:`_span_to_field` for a span of a shape's text, which can't
    cross paragraphs.
    """
    for para, para_start in reversed(_get_shape_text(tx_body)[1]):
        if para_start <= start:
            return _span_to_field(
                para, start - para_start, end - para_start, tag
            )
    return False


def _convert_markers(para: ET.Element) -> bool:
    """Turn the values typed in braces in a paragraph, e.g.,
    '{{calkit:results/wake.json?kind=value&key=deficit}}', into fields,
    each in the style of the run it starts in, and say whether there were
    any.
    """
    text = "".join(shown for _, shown in _get_para_items(para))
    changed = False
    for m in reversed(list(MARKER_RE.finditer(text))):
        changed |= _span_to_field(para, m.start(), m.end(), m[1], m[0])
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


def _get_text(tx_body: ET.Element) -> str:
    """A shape's or cell's text as it shows, with a line per paragraph or
    line break.
    """
    return _get_shape_text(tx_body)[0]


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


def find_origins(
    pres: Presentation, project_dir: str | None, relink: bool, tmp_dir: str
) -> list[LinkedShape]:
    """A deck's linked shapes, each with where its project's files are read
    from, as ``calkit.presentations.find_origin`` finds it, or why they
    can't be, and its name looked up there.

    That's ``project_dir``, or else the current project or the one the deck
    is in, for a shape linked to it, including by a link naming no project,
    if the deck doesn't say it was last updated in another. With ``relink``,
    those linked to the deck's project are read from it regardless. Files
    fetched from a hub go in ``tmp_dir``.

    Raises ``ValueError`` if ``project_dir`` isn't the deck's project.
    """
    import calkit.core
    from calkit.presentations import (
        find_origin,
        get_names,
        get_project_ref,
        is_from_project,
        parse_project_uri,
        resolve_component,
    )

    def get_dir(wdir: str) -> str | None:
        found = calkit.core.find_project_dir(wdir)
        has_info = os.path.isfile(os.path.join(found, "calkit.yaml"))
        return found if has_info else None

    shapes = pres.get_linked_shapes(resolve=False)
    followed = [s for s in shapes if s.component.rev is None]
    recorded = parse_project_uri(pres.get_project())
    # Links naming no project are to the deck's
    by_project: dict[ProjectRef | None, list[LinkedShape]] = {}
    for linked in followed:
        by_project.setdefault(linked.component.project or recorded, []).append(
            linked
        )
    home = (
        next(iter(by_project))
        if recorded is None and len(by_project) == 1
        else recorded
    )
    dirs = (
        [project_dir]
        if project_dir is not None
        else [
            d
            for d in (
                get_dir("."),
                get_dir(os.path.dirname(os.path.abspath(pres.path))),
            )
            if d is not None
        ]
    )
    for i, (project, members) in enumerate(by_project.items()):
        sources = [s.source for s in members if s.source is not None]
        if (
            project_dir is not None
            and project == home
            and not relink
            and not is_from_project(project, sources, project_dir)
        ):
            raise ValueError(
                f"{pres.path} is from "
                f"{project.uri if project else 'another project'}, not the "
                f"one in {project_dir}; use --relink to link it to that "
                "instead"
            )
        try:
            if relink and project == home:
                path = (dirs + ["."])[0]
                origin = Origin(path, get_project_ref(path))
            else:
                origin = find_origin(
                    project,
                    sources,
                    # Outside a project, a file can still be linked to
                    dirs + ([] if project or project_dir else ["."]),
                    [s.component for s in members],
                    os.path.join(tmp_dir, str(i)),
                )
        except ValueError as e:
            for linked in members:
                linked.error = str(e)
            continue
        names = get_names(origin.project_dir)
        for linked in members:
            linked.origin = origin
            try:
                linked.component = resolve_component(linked.component, names)
            except ValueError as e:
                linked.error = f"{linked.where} is linked to {e}"
    return shapes


def update_components(
    source: str,
    output: str | None = None,
    project_dir: str | None = None,
    dpi: int = 300,
    relink: bool = False,
    skip_errors: bool = False,
    unmatched: list[tuple[str, InlineValue]] | None = None,
) -> list[tuple[LinkedShape, bool]]:
    """Put the figures, values, and tables a deck's shapes are linked to in
    them, each from its own project, as ``find_origins`` finds it.

    Writes ``output``, or ``source`` itself if anything changed, and
    returns each linked shape and whether what it shows changed. Each one
    records what its file was, so it can be traced and checked for a newer
    version, and its link is rewritten to name its project as it is now,
    e.g., in a fork, with its hub, so it still leads there from a copy kept
    elsewhere. The deck's own project is recorded too, for links naming
    none. Shapes locked to a version are left as they are. The values in
    sentences whose text was edited away are added to ``unmatched``.

    Raises ``ValueError`` before writing anything if a shape can't be
    filled, or, with ``skip_errors``, leaves it as it is, with its ``error``.
    """
    from calkit.presentations import get_updated_source, parse_project_uri

    pres = Presentation(source)
    recorded = parse_project_uri(pres.get_project())
    changed = False
    done = []
    with tempfile.TemporaryDirectory() as tmp_dir:
        shapes = find_origins(pres, project_dir, relink, tmp_dir)
        if unmatched is not None:
            unmatched += pres.unmatched
        homes = {
            s.origin.project
            for s in shapes
            if s.origin is not None
            and (s.component.project or recorded) == recorded
        }
        every = {s.origin.project for s in shapes if s.origin is not None}
        for linked in shapes:
            updated = False
            origin = linked.origin
            if linked.error is None and origin is not None:
                try:
                    updated = pres.fill_shape(linked, origin.project_dir, dpi)
                except ValueError as e:
                    linked.error = str(e)
            if linked.error is not None and not skip_errors:
                raise ValueError(linked.error)
            done.append((linked, updated))
            changed |= updated
            if linked.error is not None or origin is None:
                continue
            old_source = linked.source
            component = linked.component
            if origin.project is not None:
                component = dataclasses.replace(
                    component, project=origin.project
                )
            if component.tag != linked.component.tag:
                if linked.inline:
                    linked.element.set("type", component.tag)
                else:
                    pres.link(linked.slide, linked.element, component.tag)
                linked.component = component
                # Kept under the new link, unless it's another project's
                if old_source is not None and not relink:
                    pres.set_source(linked, old_source)
                changed = True
            new_source = get_updated_source(
                None if relink else old_source,
                origin.get_source(component.path),
            )
            if new_source is not None and new_source != old_source:
                pres.set_source(linked, new_source)
                changed = True
    # The deck's project, by what it's called now, or, for one that doesn't
    # say, the only one it shows
    named = homes or (every if recorded is None else set())
    here = next(iter(named)) if len(named) == 1 else None
    if here is not None:
        changed |= pres.set_project(here.uri)
    changed |= pres.record_components()
    if output is not None or pres.converted or changed:
        pres.save(output)
    return done


def get_lost_links_text(path: str) -> str | None:
    """What a deck says about links it lost, e.g., because LibreOffice saved
    it, which keeps shapes' names and which project the deck names, but not
    links anywhere else.
    """
    from calkit.presentations import parse_project_uri, read_backup_name

    pres = Presentation(path)
    connect = f"'calkit office connect-pptx {path}'"
    n_restored = 0
    for number in range(1, len(pres.slides) + 1):
        for shape in pres.get_shapes(number):
            n_restored += (
                read_backup_name(_get_name(shape)) is not None
                and pres.get_shape_tags(number, shape) is None
            )
    if n_restored:
        return (
            f"{path} lost its links, e.g., because LibreOffice saved it; "
            f"{n_restored} restored from shapes' names, but none in "
            f"sentences, which {connect} may find"
        )
    project = parse_project_uri(pres.get_project())
    if project is None or any(
        b"calkit:" in data
        for name, data in pres.parts.items()
        if name.startswith(("ppt/slides/slide", "ppt/tags/"))
    ):
        return None
    return (
        f"{path} was used with {project.owner}/{project.name}, but nothing "
        "in it is linked, e.g., because LibreOffice saved it; if it had "
        f"links, run {connect}"
    )


def check_components(
    source: str, project_dir: str | None = None
) -> list[dict[str, Any]]:
    """Where each thing a deck shows is from, and whether there's a newer
    version, without changing the deck.

    Each has its ``slide``, ``shape``, ``link``, ``path``, ``key``,
    ``project``, ``rev`` if it's locked to one, and the ``source`` recorded
    for it. ``newer`` is whether its file has changed since, None if that
    can't be told, ``stale_stages`` those to run in its project if the file
    there is out of date itself, and ``error`` why it can't be checked,
    if it can't.
    """
    pres = Presentation(source)
    found = []
    stale_by_path: dict[tuple, list[str]] = {}
    with tempfile.TemporaryDirectory() as tmp_dir:
        for linked in find_origins(pres, project_dir, False, tmp_dir):
            c = linked.component
            error = linked.error
            newer = None
            stale_stages: list[str] = []
            if error is None and linked.origin is not None:
                try:
                    current = linked.origin.get_source(c.path)
                    if linked.source is not None:
                        newer = current["sha256"] != linked.source["sha256"]
                    key = (linked.origin.project_dir, c.path, c.key)
                    if key not in stale_by_path:
                        stale_by_path[key] = linked.origin.get_stale_stages(
                            c.path, c.key
                        )
                    stale_stages = stale_by_path[key]
                except FileNotFoundError:
                    error = f"{c.path} doesn't exist"
                except Exception as e:
                    error = str(e)
            project = c.project or (
                None if linked.origin is None else linked.origin.project
            )
            found.append(
                {
                    "slide": linked.slide,
                    "shape": linked.name,
                    "link": c.tag,
                    "path": c.path or None,
                    "name": c.name,
                    "key": c.key,
                    "project": None if project is None else project.uri,
                    "rev": c.rev,
                    "source": linked.source,
                    "newer": newer,
                    "stale_stages": stale_stages,
                    "error": error,
                }
            )
    return found


def get_linked_components(
    path: str, project_dir: str | None = None
) -> list[Component]:
    """The figures, values, and tables a deck's shapes are linked to, in
    the order they're shown, each once, or none if it can't be read, leaving
    out ones locked to a version or from another project.

    Read again only when the deck's size or time changes, since the
    pipeline asks before every run and status check.
    """
    import json

    import calkit.core
    from calkit.presentations import get_names, get_project_ref, is_local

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
    unmatched: list[Component] = []
    local: list[ProjectRef] = []
    try:
        pres = Presentation(full_path)
        local = pres.get_local_projects(project_dir or ".")
        shapes = pres.get_linked_shapes(names, local)
        # One edited away still says what the deck was meant to show
        for _, value in pres.unmatched:
            try:
                unmatched.append(get_component(value.tag, names, local))
            except ValueError:
                pass
    except Exception:
        # Exporting says what's wrong
        shapes = []
    # One locked to a version, or from another project, doesn't follow a file
    # here
    components = list(
        dict.fromkeys(
            c
            for c in [s.component for s in shapes] + unmatched
            if is_local(c, local)
        )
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
