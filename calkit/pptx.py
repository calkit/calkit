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
from xml.etree import ElementTree as ET

from calkit.presentations import (
    TABLE_KINDS,
    TEXT_KINDS,
    Component,
    InlineValue,
    Names,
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
# What the files a deck shows were when it was last filled, as JSON
SOURCES_PROPERTY = "calkit-sources"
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
                f"Slide {number}'s '{_get_name(shape)}' doesn't show "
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
        tag's, or None.

        Calkit moves a title's into the tag on saving, so one there is newer.
        """
        from calkit.presentations import COMPONENT_TAG, is_tag

        props = shape.find(f"./*/{_tag(P, 'cNvPr')}")
        title = None if props is None else props.get("title")
        if is_tag(title):
            return title.strip()
        tag_el = self._get_shape_tag(number, shape, COMPONENT_TAG)
        value = None if tag_el is None else tag_el.get("val")
        return value.strip() if is_tag(value) else None

    def _convert_inline_values(self, number: int) -> None:
        """Turn the values in sentences recorded in shapes' tags, as the
        add-in records them, into fields, so every deck converges on one
        way of showing them, keeping those whose text was edited away.
        """
        from calkit.presentations import (
            INLINE_VALUES_TAG,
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
            where = f"slide {number}'s '{_get_name(shape)}'"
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
        """Keep each shape's links in its hidden tags, out of sight, and
        say whether any changed.

        A link in a shape's alt text title moves to its component tag, since
        PowerPoint on a Mac shows the title as the alt text people read. The
        values fields show are recorded alongside any recorded values whose
        text was edited away, since the add-in can read tags but not fields.
        """
        from calkit.presentations import (
            COMPONENT_TAG,
            INLINE_VALUES_TAG,
            is_tag,
            read_inline_values,
            write_inline_values,
        )

        changed = False
        for number in range(1, len(self.slides) + 1):
            for shape in self.get_shapes(number):
                props = shape.find(f"./*/{_tag(P, 'cNvPr')}")
                if props is not None and is_tag(props.get("title")):
                    self._set_shape_tag(
                        number,
                        shape,
                        COMPONENT_TAG,
                        props.attrib.pop("title").strip(),
                    )
                    changed = True
                tx_body = shape.find(_tag(P, "txBody"))
                if tx_body is None:
                    continue
                tag_el = self._get_shape_tag(number, shape, INLINE_VALUES_TAG)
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
                    self._set_shape_tag(number, shape, INLINE_VALUES_TAG, new)
                    changed = True
        return changed

    def _set_shape_tag(
        self, number: int, shape: ET.Element, name: str, value: str | None
    ) -> None:
        """Set one of a shape's hidden tags, adding the part holding its
        tags if it has none, or remove it given None.
        """
        tag_el = self._get_shape_tag(number, shape, name)
        if tag_el is not None:
            if value is None:
                self.get_shape_tags(number, shape).remove(tag_el)
            else:
                tag_el.set("val", value)
            return
        if value is None:
            return
        tags = self.get_shape_tags(number, shape)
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
    ) -> list[LinkedShape]:
        """The shapes linked to a component, e.g.,
        'calkit://calkit.io/alice/wake/figures/rates.png?kind=figure', by
        :meth:`get_component_tag`, and the values in their text, in slide
        order, with names looked up in ``names``, and links to projects in
        ``local`` read as links to the one holding the deck.

        A value in a shape's text is a field whose type is its link, which
        PowerPoint keeps and shows the text of. One typed in braces, e.g.,
        '{{calkit:results/wake.json?kind=value&key=mean_deficit}}', becomes
        a field here, in the style of where it was typed, as does one the
        add-in recorded in the shape's hidden tags, since it can't make
        fields.

        Raises ``ValueError`` for a link that names no file in the project,
        one to another project, or a shape that can't show what it names,
        e.g., a figure in a text box.
        """
        from calkit.presentations import is_tag

        local = tuple(local)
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
                tag = self.get_component_tag(number, el)
                if tag is None:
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

        Returns each linked shape and whether it changed. Raises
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

    def get_sources(self) -> dict | None:
        """What the files the deck shows were when it was last filled, as
        ``calkit.presentations.get_sources`` gives them, if it says.
        """
        import json

        text = self._get_property(SOURCES_PROPERTY)
        try:
            sources = json.loads(text) if text else None
        except ValueError:
            return None
        return sources if isinstance(sources, dict) else None

    def set_sources(self, sources: dict) -> bool:
        """Record what the files the deck shows were, unless it already
        records the same files, contents, and repo, and say whether it
        changed.

        The commit isn't compared, so updating a deck after an unrelated
        commit doesn't change it, which would need another commit.
        """
        import json

        recorded = self.get_sources()
        if recorded is not None and all(
            recorded.get(k) == sources.get(k)
            for k in ("files", "git_repo_url", "path")
        ):
            return False
        return self._set_property(
            SOURCES_PROPERTY, json.dumps(sources, separators=(",", ":"))
        )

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
            if el.tag == _tag(A, "fld") and is_tag(el.get("type")):
                found.append(InlineValue(el.get("type"), shown, at))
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


def update_components(
    source: str,
    output: str | None = None,
    project_dir: str = ".",
    dpi: int = 300,
    unmatched: list[tuple[str, InlineValue]] | None = None,
    relink: bool = False,
    fetched: tuple[ProjectRef, dict] | None = None,
) -> list[tuple[LinkedShape, bool]]:
    """Put the figures, values, and tables a deck's shapes are linked to in
    them, from the project in ``project_dir``, or, if they were ``fetched``
    there, from the project and commit that says.

    Writes ``output``, or ``source`` itself if anything changed, and
    returns each linked shape and whether what it shows changed, adding to
    ``unmatched`` the values in sentences whose text was edited away. If
    the project has an owner and name, links to it are rewritten to name it
    as it is now, e.g., in a fork, with its hub, so they still lead to it
    from a copy kept elsewhere, and it's recorded as the project the deck
    was updated in. What the files it shows were is recorded too, so a copy
    can be checked for staleness. Raises ``ValueError`` before writing
    anything if a shape can't be filled, or if the deck is from another
    project, whose files can have the same paths, unless it's to ``relink``
    it.
    """
    from calkit.presentations import (
        get_project_ref,
        get_sources,
        is_from_project,
        parse_project_uri,
    )

    pres = Presentation(source)
    recorded_project = parse_project_uri(pres.get_project())
    recorded_sources = pres.get_sources()
    here = get_project_ref(project_dir) if fetched is None else fetched[0]
    is_own = fetched is not None or is_from_project(
        recorded_project, recorded_sources, project_dir
    )
    if not is_own and not relink:
        origin = pres.get_project() or (recorded_sources or {}).get(
            "git_repo_url"
        )
        raise ValueError(
            f"{source} is from {origin}, not "
            f"{here.uri if here else os.path.abspath(project_dir)}; use "
            "--relink to link it to this project instead"
        )
    done = pres.fill(project_dir=project_dir, dpi=dpi)
    if unmatched is not None:
        unmatched += pres.unmatched
    relinked = False
    if here is not None:
        for linked, _ in done:
            tag = dataclasses.replace(linked.component, project=here).tag
            if tag == linked.component.tag:
                continue
            if linked.inline:
                linked.element.set("type", tag)
            else:
                pres.link(linked.slide, linked.element, tag)
            relinked = True
    recorded = here is not None and pres.set_project(here.uri)
    if done:
        paths = (s.component.path for s, _ in done)
        sources = get_sources(
            paths,
            project_dir,
            recorded_sources if is_own and here == recorded_project else None,
        )
        if fetched is not None:
            sources = fetched[1] | {"files": sources["files"]}
        recorded = pres.set_sources(sources) or recorded
    recorded_components = pres.record_components()
    if (
        output is not None
        or pres.converted
        or relinked
        or recorded
        or recorded_components
        or any(changed for _, changed in done)
    ):
        pres.save(output)
    return done


def find_project(
    source: str, tmp_dir: str
) -> tuple[str, tuple[ProjectRef, dict] | None]:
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
        is_from_project,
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
    sources = pres.get_sources() or {}
    holder = get_dir(os.path.dirname(source) or ".")
    if holder is not None and is_from_project(project, sources, holder):
        return holder, None
    git_repo_url = sources.get("git_repo_url")
    if project is None and not git_repo_url:
        return ".", None
    checkout = find_checkout(project, sources)
    if checkout is not None:
        return checkout, None
    why = "not on this machine"
    if project is not None:

        def get_paths() -> list[str]:
            linked = pres.get_linked_shapes(get_names(tmp_dir), [project])
            return [s.component.path for s in linked]

        try:
            return tmp_dir, (
                project,
                fetch_files(project, get_paths, tmp_dir),
            )
        except ValueError as e:
            why += f", and {e}"
    raise ValueError(
        f"Can't read {source}'s project, "
        f"{git_repo_url if project is None else project.uri}: {why}"
        + (f"; clone {git_repo_url} to update from it" if git_repo_url else "")
    )


def get_linked_components(
    path: str, project_dir: str | None = None
) -> list[Component]:
    """The figures, values, and tables a deck's shapes are linked to, in
    the order they're shown, each once, or none if it can't be read.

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
    unmatched: list[Component] = []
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
    components = list(dict.fromkeys([s.component for s in shapes] + unmatched))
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
