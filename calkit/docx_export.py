"""Saving a Word copy of a document for review, with what merging it back
needs: the text as sent, by where it came from, and the version of the
source. The counterpart of ``calkit.docx_merge``, which reads it.
"""

from __future__ import annotations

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
    from calkit.models.docx import LatexDocxExport


def save(
    doc: calkit.docx.Document,
    source: str,
    lines: list[calkit.latex.SourceLine],
    blks: list[calkit.latex.Block],
    para_for_block: dict[int, Any],
    original: dict[str, str],
    equations: dict[str, str],
    inline: dict[str, list[tuple[int, str]]],
    figures: dict[str, str],
    engine: str,
    pdf: str | None = None,
    unanchored: int = 0,
    inline_equations: int = 0,
    comment_only: bool = False,
    log: bool = False,
) -> LatexDocxExport:
    """Write a copy already bookmarked, adding the source's comments and
    the record of what was sent, which is also kept on this machine, and in
    the project with ``log``.

    ``original`` has each bookmarked paragraph's text, ``equations`` and
    ``inline`` its math as LaTeX, and ``para_for_block`` the paragraph for
    each block, by the block's ``id``.
    """
    from calkit.docx_merge import get_records_dir
    from calkit.models.docx import LatexDocxExport
    from calkit.presentations import TAG_PREFIX, get_project_ref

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
    # At random, so each export can be told apart, unless the build is asked
    # to be reproducible, in which case it comes from what was exported
    if os.environ.get("SOURCE_DATE_EPOCH"):
        doc.strip_app_version()
        doc.save()
        export_id = str(
            uuid.uuid5(
                uuid.NAMESPACE_URL,
                json.dumps(
                    [
                        calkit.get_md5(doc.path),
                        rev,
                        source,
                        original,
                        equations,
                    ]
                ),
            )
        )
    else:
        export_id = str(uuid.uuid4())
    # A link to the version of the source it's from, as links to components
    # are written
    project = get_project_ref()
    uri = (project.uri + "/" if project else TAG_PREFIX) + quote(source)
    settings = {"kind": "document", "rev": rev or ""}
    if dirty:
        settings["dirty"] = "true"
    settings["export"] = export_id
    uri += "?" + urlencode({k: v for k, v in settings.items() if v})
    doc.write_original(
        calkit.docx.Original(
            export_id,
            rev,
            source,
            original,
            doc.media_hashes,
            equations=equations,
            inline=inline,
            figures=figures,
            uri=uri,
            dirty=dirty,
            project=project,
            notes=[n.text for n in doc.notes],
        )
    )
    doc.set_identifier(uri)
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
        rev=rev,
        dirty=dirty,
        engine=engine,
        permission="comment" if comment_only else "suggest",
        paragraphs=len(original),
        unanchored=unanchored,
        comments_exported=len(threads),
        equations=len(equations),
        inline_equations=inline_equations,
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
