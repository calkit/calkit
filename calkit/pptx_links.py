"""Finding what a PowerPoint deck already shows from a project, e.g., a plot
pasted in, a table typed out, or a number copied into a sentence, so its
shapes can be linked to the files they show without putting them in again.

A picture matches a figure with the same image, exactly or once decoded,
since PowerPoint can compress pictures, a table one whose cells are the
same, and a number one a results file has, formatted as it's typed, e.g.,
0.4537 shown as '0.45' with '.2f'. What matches more than one is listed
with each, for a person to pick, never linked by itself.
"""

from __future__ import annotations

import dataclasses
import hashlib
import os
import re
from typing import Any

from calkit.presentations import Component, ComponentKind

FIGURE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".pdf")
# A number as typed in a sentence, e.g., '0.45', '+1.3', '12,346', or
# '45.4%', not part of a word or a longer number
NUMBER_RE = re.compile(
    r"(?<![\w.,])([+\-−]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)(%?)"
    r"(?![\w]|[.,]\d)"
)
# How different two decoded pictures' hashes can be and still match, of 64
# bits, which recompressing a plot doesn't come near
MAX_HASH_DISTANCE = 4
# How different two pictures' shapes can be and still match
MAX_ASPECT_DIFFERENCE = 0.02


@dataclasses.dataclass
class Suggestion:
    """A shape, or a value in its text, that shows what one or more of a
    project's files have, so it can be linked to it.
    """

    slide: int
    # Its name in PowerPoint's selection pane, and which of the slide's
    # shapes with that name it is, from 0, as PowerPoint lists them
    shape: str
    index: int
    kind: ComponentKind
    candidates: list[Component]
    # How it matched: the same bytes, the same image decoded, the same
    # cells, or a value formatted as it's typed
    match: str
    # A value in a sentence's text and where it starts, counting each
    # paragraph or line break as one character, as PowerPoint does
    text: str | None = None
    start: int | None = None

    @property
    def inline(self) -> bool:
        return self.start is not None

    @property
    def ambiguous(self) -> bool:
        return len(self.candidates) > 1

    @property
    def where(self) -> str:
        return f"slide {self.slide}'s '{self.shape}'"

    def to_dict(self) -> dict[str, Any]:
        out = dataclasses.asdict(self)
        out["candidates"] = [
            dataclasses.asdict(c) | {"tag": c.tag} for c in self.candidates
        ]
        return out


def get_candidate_paths(project_dir: str = ".") -> dict[str, list[str]]:
    """The project's figures, tables, and results files that exist, by
    kind, from what's declared, detected, and written by stages.
    """
    import calkit
    import calkit.results
    from calkit.pipeline.core import list_artifacts, stages_by_output
    from calkit.presentations import TABLE_EXTENSIONS

    ck_info = calkit.load_calkit_info(wdir=project_dir)
    paths: list[str] = []
    for kind in ("figures", "results", "datasets"):
        try:
            entries = list_artifacts(kind, ck_info=ck_info, wdir=project_dir)
        except Exception:
            entries = []
        paths += [str(e.get("path")) for e in entries if e.get("path")]
    try:
        paths += list(stages_by_output(ck_info=ck_info, wdir=project_dir))
    except Exception:
        pass
    found: dict[str, list[str]] = {"figure": [], "table": [], "value": []}
    for path in sorted(set(p.replace("\\", "/") for p in paths)):
        if not os.path.isfile(os.path.join(project_dir, path)):
            continue
        ext = os.path.splitext(path)[1].lower()
        if ext in FIGURE_EXTENSIONS:
            found["figure"].append(path)
        elif ext in TABLE_EXTENSIONS:
            found["table"].append(path)
        elif ext in calkit.results.EXTENSIONS:
            found["value"].append(path)
    return found


def _get_image_hash(image: Any) -> tuple[int, float]:
    """A difference hash of a decoded image, which survives recompressing
    and resizing, and its shape, as width over height.
    """
    width, height = image.size
    small = image.convert("L").resize((9, 8))
    pixels = small.tobytes()
    bits = 0
    for row in range(8):
        for col in range(8):
            left = pixels[row * 9 + col]
            right = pixels[row * 9 + col + 1]
            bits = (bits << 1) | (left > right)
    return bits, width / height if height else 0.0


def _read_image_hash(path: str) -> tuple[int, float] | None:
    """:func:`_get_image_hash` of a figure, a PDF's first page included, or
    None if it can't be read.
    """
    from PIL import Image

    try:
        if path.lower().endswith(".pdf"):
            import pypdfium2 as pdfium

            pdf = pdfium.PdfDocument(path)
            try:
                return _get_image_hash(pdf[0].render(scale=1).to_pil())
            finally:
                pdf.close()
        with Image.open(path) as image:
            return _get_image_hash(image)
    except Exception:
        return None


def _get_values(path: str) -> dict[str, float]:
    """The numbers a results file has by their dotted keys, skipping lists,
    e.g., a table of runs, whose entries match by chance.
    """
    from calkit.questions import read_evidence_file

    values: dict[str, float] = {}

    def add(node: Any, key: str) -> None:
        if isinstance(node, bool):
            return
        if isinstance(node, (int, float)) and key:
            values[key] = node
        elif isinstance(node, dict):
            for name, child in node.items():
                if isinstance(name, str):
                    add(child, f"{key}.{name}" if key else name)

    try:
        add(read_evidence_file(path), "")
    except Exception:
        pass
    return values


def get_specs(number: str, percent: bool = False) -> list[str]:
    """The format specs that could have written a number as it's typed,
    most likely first, e.g., '.2f' then '.2r' for '0.45'.
    """
    sign = "+" if number.startswith("+") else ""
    group = "," if "," in number else ""
    digits = number.lstrip("+-−").replace(",", "")
    decimals = len(digits.partition(".")[2])
    if percent:
        return [f"{sign}{group}.{decimals}%"]
    significant = digits.replace(".", "").lstrip("0") or "0"
    # A whole number's trailing zeros may or may not be significant
    fewest = len(significant if decimals else significant.rstrip("0")) or 1
    return [f"{sign}{group}.{decimals}f"] + [
        f"{sign}{group}.{n}r" for n in range(len(significant), fewest - 1, -1)
    ]


def match_number(
    number: str, percent: bool, values: dict[tuple[str, str], float]
) -> list[Component]:
    """The values that, formatted, are a number as it's typed, each with
    the first spec that writes it, if the number says enough to match.
    """
    from calkit.reproducibility import _is_distinctive
    from calkit.results import format_with_spec

    typed = number.replace("−", "-")
    if not _is_distinctive(typed.lstrip("+-").replace(",", "")):
        return []
    shown = typed + ("%" if percent else "")
    found = []
    for (path, key), value in values.items():
        for spec in get_specs(typed, percent):
            try:
                if format_with_spec(value, spec) == shown:
                    found.append(Component("value", path, key, spec))
                    break
            except (ValueError, TypeError):
                continue
    return found


def find_links(path: str, project_dir: str = ".") -> list[Suggestion]:
    """The shapes in a deck that show what the project's files have but
    aren't linked to them, and the values in their sentences, in slide
    order.
    """
    from calkit.pptx import (
        IMAGE_REL,
        TEMPLATE_PLACEHOLDERS,
        A,
        P,
        Presentation,
        R,
        _get_name,
        _get_shape_text,
        _get_text,
        _rels_part,
        _tag,
        _target_part,
    )
    from calkit.presentations import get_project_ref, get_table_rows

    pres = Presentation(path)
    # Values in shapes' tags become fields, so they're not found again
    pres.get_linked_shapes(local=pres.get_local_projects(project_dir))
    paths = get_candidate_paths(project_dir)
    full = {
        p: os.path.join(project_dir, p) for ps in paths.values() for p in ps
    }
    figure_hashes: dict[str, str] = {}
    for p in paths["figure"]:
        with open(full[p], "rb") as f:
            figure_hashes[p] = hashlib.sha256(f.read()).hexdigest()
    decoded: dict[str, tuple[int, float] | None] = {}
    tables: dict[str, list[list[str]]] = {}
    for p in paths["table"]:
        try:
            tables[p] = [
                [c.strip() for c in r] for r in get_table_rows(full[p])
            ]
        except (OSError, ValueError, UnicodeDecodeError):
            continue
    values = {
        (p, key): v
        for p in paths["value"]
        for key, v in _get_values(full[p]).items()
    }

    def match_picture(data: bytes) -> tuple[list[str], str]:
        from io import BytesIO

        from PIL import Image

        digest = hashlib.sha256(data).hexdigest()
        exact = [p for p, h in figure_hashes.items() if h == digest]
        if exact:
            return exact, "exact"
        try:
            with Image.open(BytesIO(data)) as image:
                bits, aspect = _get_image_hash(image)
        except Exception:
            return [], ""
        similar = []
        for p in paths["figure"]:
            if p not in decoded:
                decoded[p] = _read_image_hash(full[p])
            other = decoded[p]
            if (
                other is not None
                and bin(bits ^ other[0]).count("1") <= MAX_HASH_DISTANCE
                and abs(aspect - other[1]) <= MAX_ASPECT_DIFFERENCE * aspect
            ):
                similar.append(p)
        # A picture is more likely a raster figure than a PDF of the same
        rasters = [p for p in similar if not p.lower().endswith(".pdf")]
        return rasters or similar, "similar"

    suggestions = []
    for number in range(1, len(pres.slides) + 1):
        slide = pres.slide(number)
        rels = {
            r.get("Id"): _target_part(slide, r.get("Target", ""))
            for r in pres.xml(_rels_part(slide))
            if r.get("Type") == IMAGE_REL
        }
        counts: dict[str, int] = {}
        for shape in pres.get_shapes(number):
            name = _get_name(shape)
            index = counts.get(name, 0)
            counts[name] = index + 1
            props = shape.find(f"./*/{_tag(P, 'cNvPr')}")
            if props is None or pres.get_component_tag(number, shape):
                continue
            ph = shape.find(f"./*/{_tag(P, 'nvPr')}/{_tag(P, 'ph')}")
            if ph is not None and ph.get("type") in TEMPLATE_PLACEHOLDERS:
                continue
            here = dict(slide=number, shape=name, index=index)
            if shape.tag == _tag(P, "pic"):
                blip = shape.find(f"{_tag(P, 'blipFill')}/{_tag(A, 'blip')}")
                media = (
                    None
                    if blip is None
                    else rels.get(blip.get(_tag(R, "embed")))
                )
                if media is None or media not in pres.parts:
                    continue
                found, how = match_picture(pres.parts[media])
                if found:
                    suggestions.append(
                        Suggestion(
                            **here,
                            kind="figure",
                            candidates=[Component("figure", p) for p in found],
                            match=how,
                        )
                    )
                continue
            tbl = shape.find(f".//{_tag(A, 'tbl')}")
            if tbl is not None:
                cells = [
                    [
                        _get_text(tc.find(_tag(A, "txBody"))).strip()
                        if tc.find(_tag(A, "txBody")) is not None
                        else ""
                        for tc in tr.findall(_tag(A, "tc"))
                    ]
                    for tr in tbl.findall(_tag(A, "tr"))
                ]
                found = [p for p, rows in tables.items() if rows == cells]
                if found:
                    suggestions.append(
                        Suggestion(
                            **here,
                            kind="table",
                            candidates=[Component("table", p) for p in found],
                            match="cells",
                        )
                    )
                continue
            tx_body = shape.find(_tag(P, "txBody"))
            if tx_body is None:
                continue
            text, _ = _get_shape_text(tx_body, mask_fields=True)
            # A shape showing only a value is linked whole, as the add-in
            # inserts one
            whole = NUMBER_RE.fullmatch(text.strip())
            if whole:
                found = match_number(whole[1], bool(whole[2]), values)
                if found:
                    suggestions.append(
                        Suggestion(
                            **here,
                            kind="value",
                            candidates=found,
                            match="formatted",
                        )
                    )
                continue
            for m in NUMBER_RE.finditer(text):
                found = match_number(m[1], bool(m[2]), values)
                if not found and m[2]:
                    found = match_number(m[1], False, values)
                    end = m.end(1)
                else:
                    end = m.end()
                if found:
                    suggestions.append(
                        Suggestion(
                            **here,
                            kind="value",
                            candidates=found,
                            match="formatted",
                            text=text[m.start() : end],
                            start=m.start(),
                        )
                    )
    # Links name the project when it has a name, so they lead back to it
    # from a copy of the deck kept anywhere
    here = get_project_ref(project_dir)
    if here is not None:
        suggestions = [
            dataclasses.replace(
                s,
                candidates=[
                    dataclasses.replace(c, project=here) for c in s.candidates
                ],
            )
            for s in suggestions
        ]
    return suggestions


def apply_links(
    path: str,
    suggestions: list[Suggestion],
    output: str | None = None,
    choices: dict[int, int] | None = None,
    project_dir: str = ".",
) -> list[Suggestion]:
    """Link the shapes and values suggestions name, writing ``output``, or
    ``path`` itself, and return those linked, with the deck's links to the
    project in ``project_dir`` read as its own.

    An ambiguous one is linked only to the candidate ``choices`` picks for
    it, by their positions in ``suggestions`` and its ``candidates``.
    """
    from calkit.pptx import Presentation

    pres = Presentation(path)
    pres.get_linked_shapes(local=pres.get_local_projects(project_dir))
    done = []
    for i, s in enumerate(suggestions):
        pick = (choices or {}).get(i, None if s.ambiguous else 0)
        if pick is None or not 0 <= pick < len(s.candidates):
            continue
        shape = pres.get_shape(s.slide, s.shape, s.index)
        pres.link(s.slide, shape, s.candidates[pick].tag, s.start, s.text)
        done.append(s)
    if done or output is not None:
        pres.save(output)
    return done
