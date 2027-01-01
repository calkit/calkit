"""Saving a Word copy of a document for review, with what merging it back
needs: the text as sent, by where it came from, and the version of the
source. The counterpart of ``calkit.docx.merge``, which reads it.
"""

from __future__ import annotations

import dataclasses
import datetime
import json
import os
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlencode

import calkit
import calkit.docx
import calkit.git
import calkit.latex
import calkit.quarto

if TYPE_CHECKING:
    import calkit.pptx
    from calkit.models.docx import LatexDocxExport


@dataclasses.dataclass
class Sent:
    """What a copy of a document says, by where in the source it's from.

    ``original`` has each bookmarked paragraph's text, ``equations`` and
    ``inline`` its math as LaTeX, and ``para_for_block`` the paragraph for
    each block, by the block's ``id``.
    """

    lines: list[calkit.latex.SourceLine]
    blks: list[calkit.latex.Block]
    para_for_block: dict[int, Any]
    original: dict[str, str]
    equations: dict[str, str]
    inline: dict[str, list[tuple[int, str]]]
    figures: dict[str, str]
    unanchored: int = 0
    inline_equations: int = 0
    # Whether its math could be read, which takes Pandoc
    kept_inline: bool = True


def identify(
    doc: calkit.docx.Document | calkit.pptx.Presentation, source: str
) -> Sent:
    """Bookmark each paragraph and equation of a document or deck Quarto
    rendered with the line of ``source`` it's from."""
    from calkit.docx.merge import UNTYPED_BOOKMARK

    lines = calkit.quarto.flatten(source)
    blks = calkit.quarto.blocks(lines)
    paras = doc.paragraphs
    matched = calkit.latex.align(
        [p.text for p in paras],
        [b for b in blks if not b.display and not calkit.quarto.is_note(b)],
    )
    # A cell of a few characters matches nothing by itself, so it goes with
    # the rest of its table
    table_of = {p: n for n, t in enumerate(doc.tables) for p in t.iter()}
    block_for_table = {
        table_of[p.element]: b
        for p, b in zip(paras, matched)
        if p.element in table_of and b is not None and b.floating
    }
    for i, p in enumerate(paras):
        if p.element is None:
            continue
        table_blk = block_for_table.get(table_of.get(p.element, -1))
        if table_blk is not None and p.text in table_blk.text:
            matched[i] = table_blk
    original: dict[str, str] = {}
    para_for_block: dict[int, Any] = {}
    seen: dict[str, int] = {}
    placed_math: list[tuple[str, int, Any]] = []
    unanchored = 0
    for i, (p, blk) in enumerate(zip(paras, matched)):
        if p.element is None:
            continue
        if blk is None:
            unanchored += 1
            name = f"{UNTYPED_BOOKMARK}{unanchored}"
        else:
            name = calkit.latex.make_bookmark_name(blk.path, blk.lineno)
            seen[name] = seen.get(name, 0) + 1
            if seen[name] > 1:
                name = f"{name}_{seen[name]}"
            para_for_block.setdefault(id(blk), p.element)
            # Its math is its source's in order, where there's as much
            src = "\n".join(ln.text for ln in blk.lines)
            if len(p.maths) == len(calkit.quarto.find_inline_math(src)):
                placed_math += [(name, k, el) for k, el in enumerate(p.maths)]
        doc.add_bookmark(p.element, name, 9000 + i)
        original[name] = p.text
    # Display math has no text, so it's matched by its LaTeX, in order
    displays = doc.display_math
    has_pandoc = calkit.docx.find_pandoc() is not None
    read_back = (
        calkit.docx.omml_to_latex(
            [m for _, m in displays] + [el for *_, el in placed_math]
        )
        if has_pandoc
        else []
    )
    equations: dict[str, str] = {}
    left = [b for b in blks if b.display]
    for i, ((el, _), tex) in enumerate(zip(displays, read_back)):
        at = next(
            (
                k
                for k, b in enumerate(left)
                if tex and calkit.latex.math_similarity(b, tex) >= 0.6
            ),
            None,
        )
        if at is None or tex is None:
            continue
        blk = left[at]
        left = left[at + 1 :]
        name = calkit.latex.make_bookmark_name(blk.path, blk.lineno)
        doc.add_bookmark(el, name, 9000 + len(paras) + i)
        equations[name] = tex
        para_for_block[id(blk)] = el
    inline: dict[str, list[tuple[int, str]]] = {}
    for (name, k, _), tex in zip(placed_math, read_back[len(displays) :]):
        if tex is not None:
            inline.setdefault(name, []).append((k, tex))
    return Sent(
        lines=lines,
        blks=blks,
        para_for_block=para_for_block,
        original=original,
        equations=equations,
        inline=inline,
        figures={
            path: calkit.get_md5(path)
            for f in calkit.quarto.find_shown_figures(
                lines, source, os.path.isfile
            )
            for path in f.paths
        },
        unanchored=unanchored,
        inline_equations=sum(len(v) for v in inline.values()),
        kept_inline=has_pandoc,
    )


def get_version(
    lines: list[calkit.latex.SourceLine],
) -> tuple[str | None, bool]:
    """The project's commit, and whether the source has changes it doesn't."""
    rev, dirty = None, False
    try:
        repo = calkit.git.get_repo()
        rev = repo.head.commit.hexsha
        # One never committed isn't in that version either
        dirty = any(
            repo.is_dirty(path=p, untracked_files=True)
            for p in {ln.path for ln in lines}
        )
    except Exception:
        pass
    return rev, dirty


def mark(
    doc: calkit.docx.Document | calkit.pptx.Presentation,
    source: str,
    sent: Sent,
    export_id: str | None = None,
) -> calkit.docx.Original:
    """Record in a document what it says and the version of its source.

    Without an ID, it gets one from what it says, so rendering the same
    source again makes the same copy.
    """
    from calkit.presentations import TAG_PREFIX, get_project_ref

    rev, dirty = get_version(sent.lines)
    if export_id is None:
        export_id = str(
            uuid.uuid5(
                uuid.NAMESPACE_URL,
                json.dumps(
                    [
                        os.path.splitext(doc.path)[1],
                        [[ln.path, ln.text] for ln in sent.lines],
                        sent.original,
                        sent.equations,
                        sent.inline,
                        sent.figures,
                    ]
                ),
            )
        )
    # A link to the version of the source it's from, as links to components
    # are written
    project = get_project_ref()
    uri = (project.uri + "/" if project else TAG_PREFIX) + quote(source)
    settings = {"kind": "document", "rev": rev or ""}
    if dirty:
        settings["dirty"] = "true"
    settings["export"] = export_id
    uri += "?" + urlencode({k: v for k, v in settings.items() if v})
    original = calkit.docx.Original(
        export_id,
        rev,
        source,
        sent.original,
        doc.media_hashes,
        equations=sent.equations,
        inline=sent.inline,
        kept_inline=sent.kept_inline,
        figures=sent.figures,
        uri=uri,
        dirty=dirty,
        project=project,
        notes=[n.text for n in doc.notes],
    )
    doc.write_original(original)
    doc.set_identifier(uri)
    return original


def mark_outputs(source: str, paths: list[str]) -> None:
    """Record in the Word and PowerPoint files Quarto just rendered from
    ``source`` where each paragraph came from, so a reviewed copy of one
    can be merged back. Paths are relative to the project, which is the
    current directory."""
    import calkit.pptx

    for path in paths:
        doc: calkit.docx.Document | calkit.pptx.Presentation = (
            calkit.pptx.Presentation(path)
            if path.lower().endswith(".pptx")
            else calkit.docx.Document(path)
        )
        mark(doc, source, identify(doc, source))
        doc.save()


def save(
    doc: calkit.docx.Document,
    source: str,
    sent: Sent,
    engine: str,
    pdf: str | None = None,
    comment_only: bool = False,
    log: bool = False,
) -> LatexDocxExport:
    """Write a copy already bookmarked, adding the source's comments and
    the record of what was sent, which is also kept on this machine, and in
    the project with ``log``.
    """
    from calkit.docx.merge import get_records_dir
    from calkit.models.docx import LatexDocxExport

    lines, blks = sent.lines, sent.blks
    para_for_block = sent.para_for_block
    # Existing comment threads in the source go out as Word comments
    threads, anchors, highlights, resolved = [], [], [], []
    for path in sorted({ln.path for ln in lines}):
        text = Path(path).read_text(encoding="utf-8")
        quarto = calkit.quarto.is_quarto(path)
        for tc in calkit.latex.parse_comments(
            [] if quarto else text.split("\n"), path
        ):
            after = tc.lineno + tc.nlines
            blk = next(
                (b for b in blks if b.path == path and b.lineno >= after), None
            )
            if blk is not None and id(blk) in para_for_block:
                threads.append(tc.messages())
                anchors.append(para_for_block[id(blk)])
                highlights.append(
                    (tc.highlight, tc.highlight_occ)
                    if tc.highlight and not tc.detached
                    else None
                )
                resolved.append(tc.resolved)
        for qc in calkit.quarto.parse_comments(text) if quarto else []:
            # In a block, or on its own after one
            blk = next(
                (
                    b
                    for b in reversed(blks)
                    if b.path == path
                    and b.lineno <= qc.line
                    and id(b) in para_for_block
                ),
                None,
            )
            if blk is None:
                blk = next((b for b in blks if id(b) in para_for_block), None)
            if blk is None:
                continue
            threads.append([(e.author, e.text) for e in qc.entries])
            anchors.append(para_for_block[id(blk)])
            before = "\n".join(
                ln.text[: qc.start] if ln.lineno == qc.line else ln.text
                for ln in blk.lines
                if ln.lineno <= qc.line
            )
            highlights.append(
                (
                    qc.highlight,
                    calkit.quarto.get_rendered_text(before).count(
                        qc.highlight
                    ),
                )
                if qc.highlight
                else None
            )
            resolved.append(qc.resolved)
    doc.add_comments(threads, anchors, highlights, resolved)
    if comment_only:
        doc.protect("comments")
    else:
        doc.track_changes()
    doc.show_all_markup()
    # At random, so each export can be told apart, unless the build is asked
    # to be reproducible, in which case it comes from what was exported
    if os.environ.get("SOURCE_DATE_EPOCH"):
        doc.strip_app_version()
        doc.save()
        rev, _ = get_version(lines)
        export_id = str(
            uuid.uuid5(
                uuid.NAMESPACE_URL,
                json.dumps(
                    [
                        calkit.get_md5(doc.path),
                        rev,
                        source,
                        sent.original,
                        sent.equations,
                    ]
                ),
            )
        )
    else:
        export_id = str(uuid.uuid4())
    original = mark(doc, source, sent, export_id)
    doc.save()
    files = {ln.path for ln in lines} | {Path(doc.path).as_posix()}
    if pdf is not None:
        files.add(Path(pdf).as_posix())
    record = LatexDocxExport(
        id=export_id,
        created=datetime.datetime.now(datetime.timezone.utc),
        source=source,
        pdf=Path(pdf).as_posix() if pdf is not None else None,
        docx=Path(doc.path).as_posix(),
        rev=original.rev,
        dirty=original.dirty,
        engine=engine,
        permission="comment" if comment_only else "suggest",
        paragraphs=len(sent.original),
        unanchored=sent.unanchored,
        comments_exported=len(threads),
        equations=len(sent.equations),
        inline_equations=sent.inline_equations,
        files={p: "md5:" + calkit.get_md5(p) for p in sorted(files)},
    )
    # Named by time first, like run logs, so the records list in order
    stamp = (
        record.created.replace(tzinfo=None)
        .isoformat(timespec="seconds")
        .replace(":", "-")
    )
    calkit.ensure_local_dir()
    dirs = [calkit.latex.LOCAL_DOCX_EXPORTS_DIR]
    if log:
        dirs.append(get_records_dir(source, "docx-exports"))
    name = f"{stamp}-{export_id}"
    # Within the same second, e.g., merging the same file twice, a count
    # after the seconds keeps them in order
    n = 1
    while any(os.path.exists(os.path.join(d, name + ".json")) for d in dirs):
        n += 1
        name = f"{stamp}.{n}-{export_id}"
    for d in dirs:
        os.makedirs(d, exist_ok=True)
        with open(
            os.path.join(d, name + ".json"),
            "w",
            encoding="utf-8",
            newline="\n",
        ) as f:
            f.write(record.model_dump_json(indent=2))
    return record
