"""Merging a reviewed Word document back into its LaTeX or Quarto source.

Two steps, so the decisions can be made anywhere: ``plan`` reads the
document and works out, per changed paragraph, piece of math, and comment
thread, what merging would do to the source; ``apply`` does it for the
items the caller accepted. The CLI accepts everything Word already
settled; the hub shows the plan and lets the lead decide item by item.
Both write the same merge record, and a decision to reject is remembered
there so the next run doesn't offer it again.
"""

from __future__ import annotations

import dataclasses
import datetime
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import calkit
import calkit.docx
import calkit.latex
import calkit.pptx
import calkit.quarto
from calkit.models.docx import (
    LatexDocxComment,
    LatexDocxCommentEntry,
    LatexDocxEdit,
    LatexDocxMerge,
    LatexDocxMergeChange,
    LatexDocxMergeComment,
)

# Redoes an edit on its block as it reads so far: the block's new lines,
# the same lines if the edit is already there, or None if it doesn't fit
Redo = Callable[[calkit.latex.Block], "list[str] | None"]
# Starts the bookmark of a paragraph that isn't typed in the source, e.g.,
# what code prints, so a change to it can be told about, if not merged
UNTYPED_BOOKMARK = "ck_00000000_"


def open_review(
    path: str,
) -> calkit.docx.Document | calkit.pptx.Presentation:
    """A returned Word document or PowerPoint deck."""
    if path.lower().endswith(".pptx"):
        return calkit.pptx.Presentation(path)
    return calkit.docx.Document(path)


class NotAnExportError(ValueError):
    """The document wasn't exported by Calkit, or lost its metadata."""


@dataclass
class MergePlan:
    export_id: str
    source: str
    rev: str | None
    dirty: bool
    docx: str
    wdir: str
    edits: list[LatexDocxEdit]
    comments: list[LatexDocxComment]
    media_changed: list[str]
    authors: list[str]
    last_modified_by: str | None
    warnings: list[str] = field(default_factory=list)
    files: dict[str, list[str]] = field(default_factory=dict, repr=False)
    _blocks: dict[str, calkit.latex.Block] = field(
        default_factory=dict, repr=False
    )
    _redo: dict[str, Redo] = field(default_factory=dict, repr=False)
    _threads: dict[str, calkit.latex.TexComment] = field(
        default_factory=dict, repr=False
    )

    @property
    def paths(self) -> list[str]:
        return sorted(self.files)


def _block_lines(blk: calkit.latex.Block) -> list[str]:
    return [ln.text for ln in blk.lines]


def _same(a: list[str], b: list[str]) -> bool:
    return [x.rstrip() for x in a if x.strip()] == [
        x.rstrip() for x in b if x.strip()
    ]


def _with_lines(
    blk: calkit.latex.Block, new_lines: list[str]
) -> calkit.latex.Block:
    return dataclasses.replace(
        blk,
        lines=[
            calkit.latex.SourceLine(blk.path, blk.lineno + i, text)
            for i, text in enumerate(new_lines)
        ],
    )


def get_records_dir(source: str, kind: str = "docx-merges") -> str:
    """Where a project keeps records of a document's merges, or its
    exports with ``docx-exports``."""
    folder = "quarto" if calkit.quarto.is_quarto(source) else "latex"
    return os.path.join(".calkit", folder, kind)


def _record_paths(export_id: str, wdir: str | None = None) -> list[str]:
    """Merge records of an export, oldest first, from this machine and
    the project."""
    found = []
    for folder in (
        calkit.latex.LOCAL_DOCX_MERGES_DIR,
        get_records_dir(".tex"),
        get_records_dir(".qmd"),
    ):
        d = os.path.join(wdir or ".", folder)
        if os.path.isdir(d):
            found += [
                (name, os.path.join(d, name))
                for name in os.listdir(d)
                if name.endswith(f"-{export_id}.json")
            ]
    return [p for _, p in sorted(found)]


def previous_decisions(
    export_id: str, wdir: str | None = None
) -> tuple[set[tuple[str, str | None]], set[str]]:
    """Edits rejected and comments dismissed in earlier merges of an
    export, by key, and what each edit proposed, since each reviewer of
    the same export can change the same paragraph. Older records don't say
    what it was."""
    rejected: set[tuple[str, str | None]] = set()
    dismissed: set[str] = set()
    for path in _record_paths(export_id, wdir):
        try:
            record = LatexDocxMerge.model_validate_json(
                Path(path).read_text(encoding="utf-8")
            )
        except Exception:
            continue
        rejected |= {
            (c.key, c.proposed)
            for c in record.changes
            if c.status == "rejected" and c.key
        }
        dismissed |= {
            c.key for c in record.comments if c.status == "dismissed"
        }
    return rejected, dismissed


def plan(docx_path: str, wdir: str | None = None) -> MergePlan:
    """What merging ``docx_path`` would do to the source as it is now.

    Paths are relative to ``wdir``, the project root, which defaults to
    the current directory.
    """
    import difflib
    import functools
    import glob
    import json
    import re
    from typing import Any, Iterator

    import calkit.dvc
    import calkit.kits

    def get_md5(path: str) -> str | None:
        """A project file's MD5, from DVC's records if it isn't here, e.g.,
        on the hub, or None if the project doesn't have it."""
        full = os.path.join(root, path)
        if os.path.isfile(full):
            return calkit.get_md5(full)
        if os.path.isfile(full + ".dvc"):
            with open(full + ".dvc", encoding="utf-8") as f:
                outs = (calkit.ryaml.load(f) or {}).get("outs") or [{}]
            md5: str | None = outs[0].get("md5")
            return md5
        if not locked_md5s:
            stages = calkit.kits.get_stage_io(
                {"stages": calkit.dvc.read_lock_stages(wdir)},
                calkit.dvc.read_pipeline(root),
            )
            locked_md5s.append(
                {p: h for io in stages.values() for p, h in io["outs"]}
            )
        return locked_md5s[0].get(path)

    def locate(bookmark: str) -> tuple[str, int]:
        parts = bookmark.split("_")
        return path_for_hash.get(parts[1], ""), int(parts[2])

    def find_source(bookmark: str, *texts: str) -> calkit.latex.Block | None:
        """The block a paragraph came from, by any of its texts, else by all
        that came from the block, since a table's cell may be a number."""
        path, lineno = locate(bookmark)
        base = "_".join(bookmark.split("_")[:3])
        pieces = [
            text
            for name, text in sent_paragraphs.items()
            if "_".join(name.split("_")[:3]) == base
        ]
        whole = [" ".join(pieces)] if len(pieces) > 1 else []

        def find_exact(text: str) -> calkit.latex.Block | None:
            letters = calkit.latex.keep_letters_and_digits(text)
            return min(
                (
                    b
                    for b in blks
                    if b.path == path
                    and letters
                    and calkit.latex.keep_letters_and_digits(b.text) == letters
                ),
                key=lambda b: abs(b.lineno - lineno),
                default=None,
            )

        # One that reads as it was sent, or if it isn't where it was, as it
        # came back, before one that's only like it, e.g., "Left side" for
        # "Right side" once that's been edited
        if texts:
            found = find_exact(texts[0])
            if found is None:
                found = calkit.latex.find_block(blks, path, lineno, texts[0])
                if found is None or found.lineno != lineno:
                    found = next(
                        (b for t in texts[1:] if (b := find_exact(t))), None
                    )
            if found is not None:
                return found
        for text in [*texts, *whole]:
            found = calkit.latex.find_block(blks, path, lineno, text)
            if found is not None:
                return found
        return None

    def was_rejected(item: LatexDocxEdit) -> bool:
        return not rejected.isdisjoint(
            {(item.key, item.proposed), (item.key, None)}
        )

    def place(
        item: LatexDocxEdit, blk: calkit.latex.Block, redo: Redo | None
    ) -> None:
        """Work out an edit to ``blk`` on top of the placeable edits to it
        before, so edits to its pieces, e.g., a table's cells, or its text
        and its math, all apply."""
        current = working.get(id(blk), blk)
        item.path, item.lineno = blk.path, blk.lineno
        item.source = _block_lines(current)
        plan._blocks[item.key] = blk
        if was_rejected(item):
            item.status = "rejected"
            return
        if redo is None:
            return
        plan._redo[item.key] = redo
        result = redo(current)
        if result is None:
            plan._redo.pop(item.key)
            item.status = "unplaced"
            return
        if _same(result, item.source):
            item.status = "already-applied"
            return
        item.result = result
        working[id(blk)] = _with_lines(blk, result)

    def redo_text(
        cur: calkit.latex.Block, old: str, new: str
    ) -> list[str] | None:
        """A block's lines with its text, as sent, as it came back."""
        if cur.quarto:
            src = "\n".join(ln.text for ln in cur.lines)
            # A caption's number isn't typed, e.g., "Figure 1: "
            label = re.match(r"\w+\s+[\w.-]+:\s+", old)
            if (
                label is not None
                and new.startswith(label.group())
                and not cur.text.startswith(label.group())
            ):
                old, new = old[label.end() :], new[label.end() :]
            old = calkit.quarto.from_word_text(old, src)
            new = calkit.quarto.from_word_text(new, src)
        else:
            old = calkit.latex.from_word_text(old)
            new = calkit.latex.from_word_text(new)
        if calkit.latex.already_applied(cur, old, new):
            return _block_lines(cur)
        return calkit.latex.apply_edit(cur, old, new)

    root = wdir or "."
    # Every stage output's, once one is needed
    locked_md5s: list[dict[str, str | None]] = []
    doc = open_review(os.path.join(root, docx_path))
    app_name = (
        "PowerPoint" if isinstance(doc, calkit.pptx.Presentation) else "Word"
    )
    original = doc.read_original()
    if original is None:
        raise NotAnExportError(
            f"{docx_path} was not exported by Calkit, or its metadata was "
            "stripped by another application"
        )
    if not os.path.isfile(os.path.join(root, original.source)):
        raise FileNotFoundError(f"Source {original.source} does not exist")
    sent_paragraphs = original.paragraphs
    rejected, dismissed = previous_decisions(original.id, wdir)
    # Figures come from the pipeline, so a picture swapped or edited in
    # Word can't be merged; compared by content, since Word renumbers
    # images when it saves
    media = doc.media_hashes
    media_changed = sorted(
        {n for n, h in media.items() if h not in original.media.values()}
        | {n for n, h in original.media.items() if h not in media.values()}
    )
    quarto = calkit.quarto.is_quarto(original.source)
    source_format = calkit.quarto if quarto else calkit.latex
    lines = source_format.flatten(
        original.source,
        read=lambda p: calkit.latex.read_file(os.path.join(root, p)),
    )
    blks = source_format.blocks(lines)
    path_for_hash = {
        calkit.latex.make_bookmark_name(p, 0).split("_")[1]: p
        for p in {ln.path for ln in lines}
    }
    plan = MergePlan(
        export_id=original.id,
        source=original.source,
        rev=original.rev,
        dirty=original.dirty,
        docx=Path(docx_path).as_posix(),
        wdir=root,
        edits=[],
        comments=[],
        media_changed=media_changed,
        authors=[],
        last_modified_by=doc.last_modified_by,
        files={
            p: Path(root, p).read_text(encoding="utf-8").split("\n")
            for p in {ln.path for ln in lines}
        },
    )
    shown = source_format.find_shown_figures(
        lines, original.source, lambda p: get_md5(p) is not None
    )
    # Each block as it reads with the placeable edits to it so far
    working: dict[int, calkit.latex.Block] = {}
    paragraphs = doc.paragraphs
    for para in paragraphs:
        if para.bookmark is None or para.bookmark not in original.paragraphs:
            continue
        sent = original.paragraphs[para.bookmark]
        if para.text == sent:
            continue
        path, lineno = locate(para.bookmark)
        item = LatexDocxEdit(
            key=para.bookmark,
            path=path,
            lineno=lineno,
            status="pending" if para.pending else "applicable",
            sent=sent,
            proposed=para.text,
            authors=list(para.authors),
        )
        plan.edits.append(item)
        blk = find_source(para.bookmark, sent, para.text)
        if blk is None:
            item.status = "unplaced"
            item.reason = "The paragraph can't be found in the source"
            if para.bookmark.startswith(UNTYPED_BOOKMARK):
                item.path, item.lineno = original.source, 0
                item.reason = (
                    "This isn't typed in the source, e.g., it's what code "
                    "printed"
                )
            continue
        place(
            item,
            blk,
            functools.partial(redo_text, old=sent, new=para.text),
        )
        if item.status == "unplaced":
            item.reason = (
                "The edit touches markup the reviewer couldn't see; apply "
                "it by hand"
            )
    # Footnotes are kept apart and have no bookmarks, so they go by order
    notes = doc.notes if original.notes is not None else []
    sent_notes = original.notes or []
    if len(notes) != len(sent_notes):
        plan.warnings.append(
            f"Footnotes were added or removed in {app_name}; merge them by "
            "hand"
        )
        notes = []
    note_blks = [b for b in blks if calkit.quarto.is_note(b)]
    for i, (note, sent) in enumerate(zip(notes, sent_notes)):
        if note.text == sent:
            continue
        item = LatexDocxEdit(
            key=f"note:{i}",
            path=original.source,
            lineno=0,
            status="pending" if note.pending else "applicable",
            sent=sent,
            proposed=note.text,
            authors=list(note.authors),
        )
        plan.edits.append(item)
        blk = next(
            (
                note_blk
                for text in (sent, note.text)
                for p in dict.fromkeys(b.path for b in note_blks)
                if (note_blk := calkit.latex.find_block(note_blks, p, 0, text))
            ),
            None,
        )
        if blk is not None:
            place(
                item,
                blk,
                functools.partial(redo_text, old=sent, new=note.text),
            )
        if blk is None or item.status == "unplaced":
            item.status = "rejected" if was_rejected(item) else "unplaced"
            item.reason = "The footnote edit doesn't fit; apply it by hand"
    if isinstance(doc, calkit.pptx.Presentation) and doc.slides_reordered:
        plan.warnings.append(
            "Slides were reordered in PowerPoint; reorder them by hand"
        )
    if (
        quarto
        and not original.kept_inline
        and (doc.display_math or any(p.maths for p in paragraphs))
    ):
        plan.warnings.append(
            "Pandoc wasn't installed when this was made, so edits to "
            "equations aren't seen; merge them by hand"
        )
    # Every paragraph of a Quarto export is bookmarked, so one without is
    # new, and one that's gone was removed or joined to another. A bookmark
    # can also be lost, e.g., in a table, leaving the paragraph as it was.
    if quarto:
        bare = [p for p in paragraphs if p.bookmark is None and p.text]
        here = {p.bookmark for p in paragraphs}
        for name, sent in original.paragraphs.items():
            if name in here or not sent:
                continue
            same = next((p for p in bare if p.text == sent), None)
            if same is not None:
                bare.remove(same)
                continue
            path, lineno = locate(name)
            item = LatexDocxEdit(
                key=f"gone:{name}",
                path=path or original.source,
                lineno=lineno if path else 0,
                status="unplaced",
                sent=sent,
                proposed="",
                reason=(
                    f"The paragraph was removed in {app_name}, or joined to "
                    "another; do it by hand"
                ),
            )
            if was_rejected(item):
                item.status = "rejected"
            plan.edits.append(item)
        prev: calkit.docx.Paragraph | None = None
        n_after: dict[str, int] = {}
        for para in paragraphs:
            if not any(para is b for b in bare):
                prev = para if para.bookmark else prev
                continue
            above_mark = (prev.bookmark if prev is not None else None) or ""
            n_after[above_mark] = n_after.get(above_mark, 0) + 1
            path, lineno = locate(above_mark) if above_mark else ("", 0)
            item = LatexDocxEdit(
                key=f"new:{above_mark}:{n_after[above_mark]}",
                path=path or original.source,
                lineno=lineno if path else 0,
                status="pending" if para.pending else "applicable",
                sent="",
                proposed=para.text,
                authors=list(para.authors),
            )
            plan.edits.append(item)
            sent = original.paragraphs.get(above_mark, "")
            blk = calkit.latex.find_block(blks, path, lineno, sent)
            # The end of the paragraph before, which could have more than
            # text in it, e.g., a citation, if it was split here
            words, kept = sent.split(), (prev.text if prev else "").split()
            cut = {
                w
                for tag, i1, i2, _, _ in difflib.SequenceMatcher(
                    a=words, b=kept, autojunk=False
                ).get_opcodes()
                if tag in ("delete", "replace")
                for w in words[i1:i2]
            }
            new_words = para.text.split()
            split = 2 * sum(w in cut for w in new_words) >= len(new_words)
            if (
                blk is None
                or para.on_new_slide
                or blk.floating
                or blk.display
                or split
                or calkit.quarto._YAML_TEXT_RE.match(blk.lines[0].text)
                or blk.lines[0].text.lstrip().startswith(("!", ":"))
            ):
                item.status = "rejected" if was_rejected(item) else "unplaced"
                item.reason = (
                    f"The paragraph was added in {app_name}; add it by hand"
                )
                continue

            def redo_new(
                cur: calkit.latex.Block, new: str = para.text
            ) -> list[str] | None:
                below = "\n".join(plan.files[cur.path][cur.lineno - 1 :])
                typed = calkit.quarto.escape_text(
                    calkit.quarto.from_word_text(new)
                )
                if typed in below:
                    return _block_lines(cur)
                # Another item, if it's after one
                marker = re.match(
                    r"\s*(?:[-*+]|\d+[.)])\s+", cur.lines[0].text
                )
                return _block_lines(cur) + (
                    [marker.group() + typed] if marker else ["", typed]
                )

            place(item, blk, redo_new)
    # Inline math edited in Word goes back through the LaTeX the converter
    # reads it as, to the same piece of the paragraph's math in the source.
    # An export from before that was kept has each lined up with the
    # source's math by order instead.
    # Lined up by order only for Word's import, which converts the math as
    # this does, going by the export's record on this machine
    older_word_export = False
    if not original.kept_inline:
        for folder in (
            calkit.latex.LOCAL_DOCX_EXPORTS_DIR,
            calkit.latex.DOCX_EXPORTS_DIR,
        ):
            for record_path in glob.glob(
                os.path.join(root, folder, f"*-{original.id}.json")
            ):
                try:
                    with open(record_path, encoding="utf-8") as f:
                        exported = json.load(f)
                except (OSError, ValueError):
                    continue
                older_word_export |= exported.get("engine") == "word"
    with_math: list[
        tuple[calkit.docx.Paragraph, list[tuple[int, str]] | None, list[Any]]
    ] = [
        (
            para,
            original.inline.get(para.bookmark or ""),
            para.maths,
        )
        for para in paragraphs
        if para.element is not None
        and (
            para.bookmark in original.inline
            or (older_word_export and para.bookmark in original.paragraphs)
        )
    ]
    with_math = [w for w in with_math if w[2]]
    all_math = [m for *_, math_els in with_math for m in math_els]
    if all_math and calkit.docx.find_pandoc() is None:
        plan.warnings.append(
            "Pandoc isn't installed, so edits to inline math aren't "
            "merged; run 'calkit install pandoc'"
        )
        with_math = []
    converted_source: dict[int, list[str | None]] = {}
    preamble = "\n".join(
        ln.text
        for ln in lines
        if re.match(
            r"\s*\\(newcommand|renewcommand|providecommand|"
            r"DeclareMathOperator|def)\b",
            ln.text,
        )
    )
    math_back: Iterator[str | None] = iter(
        calkit.docx.omml_to_latex(all_math) if with_math else []
    )
    for para, sent_maths, math_els in with_math:
        math_now = [next(math_back) for _ in math_els]
        assert para.bookmark is not None
        path, lineno = locate(para.bookmark)
        sent = original.paragraphs.get(para.bookmark, "")
        blk = find_source(para.bookmark, sent, para.text)
        if sent_maths is None:
            if blk is None or blk.display:
                continue
            # The source's math as the converter reads it back, as the
            # export would have kept it
            if id(blk) not in converted_source:
                texs = [t for _, t, _ in blk.inline_math]
                converted_source[id(blk)] = (
                    calkit.docx.omml_to_latex(
                        [
                            m
                            for m in calkit.docx.latex_to_omml(
                                [f"${t}$" for t in texs], preamble
                            )
                            if m is not None
                        ]
                    )
                    if texs
                    else []
                )
            source_back = converted_source[id(blk)]
            matcher = difflib.SequenceMatcher(
                a=[
                    tuple(calkit.latex.math_tokens(t)) if t else None
                    for t in source_back
                ],
                b=[
                    tuple(calkit.latex.math_tokens(t)) if t else None
                    for t in math_now
                ],
                autojunk=False,
            )
            lined_up: dict[int, int] = {}
            for tag, i1, i2, j1, j2 in matcher.get_opcodes():
                if tag == "equal" or (tag == "replace" and i2 - i1 == j2 - j1):
                    lined_up.update(zip(range(j1, j2), range(i1, i2)))
            keep = [j for j in range(len(math_now)) if j in lined_up]
            sent_maths = [
                (lined_up[j], source_back[lined_up[j]] or "") for j in keep
            ]
            math_now = [math_now[j] for j in keep]
            math_els = [math_els[j] for j in keep]
        edited_maths = [
            (k, sent_m, edited_m)
            for (k, sent_m), edited_m in zip(sent_maths, math_now)
            if edited_m is None
            or not calkit.latex.is_same_math(edited_m, sent_m)
        ]
        if not edited_maths and len(math_els) == len(sent_maths):
            continue
        tracked = any(
            e.tag
            in (
                calkit.docx._tag(calkit.docx.W, "ins"),
                calkit.docx._tag(calkit.docx.W, "del"),
            )
            for m in math_els
            for e in m.iter()
        )
        if blk is None or len(math_els) != len(sent_maths):
            edited_maths = [(0, "", None)]
        for k, sent_m, edited_m in edited_maths:
            item = LatexDocxEdit(
                key=f"math:{para.bookmark}:{k}",
                kind="math",
                path=path,
                lineno=lineno,
                status="pending" if tracked else "applicable",
                sent=sent_m,
                proposed=edited_m or "",
                authors=list(para.authors),
            )
            plan.edits.append(item)
            if blk is None or len(math_els) != len(sent_maths):
                item.status = "unplaced"
                item.reason = (
                    "Inline math was added or removed; apply it by hand"
                )
                break
            if edited_m is None:
                item.status = "unplaced"
                item.reason = "The edited math can't be read back as LaTeX"
                continue
            edited_tex: str = edited_m

            def redo_math(
                cur: calkit.latex.Block,
                k: int = k,
                old: str = sent_m,
                new: str = edited_tex,
            ) -> list[str] | None:
                src = "\n".join(ln.text for ln in cur.lines)
                # The source's inline math in order, not counting any in
                # comments
                spans = (
                    calkit.quarto.find_inline_math(src)
                    if cur.quarto
                    else [
                        m.span(1) if m.group(1) is not None else m.span(2)
                        for m in calkit.latex._INLINE_MATH_RE.finditer(src)
                        if not re.search(
                            r"(?<!\\)%",
                            src[src.rfind("\n", 0, m.start()) + 1 : m.start()],
                        )
                    ]
                )
                if k >= len(spans):
                    return None
                start, end = spans[k]
                piece = calkit.latex.Block(
                    [
                        calkit.latex.SourceLine(
                            cur.path, cur.lineno, src[start:end]
                        )
                    ]
                )
                if calkit.latex.math_similarity(
                    piece, new
                ) > calkit.latex.math_similarity(piece, old):
                    return _block_lines(cur)
                edited = calkit.latex.apply_math_edit(piece, old, new)
                if edited is None:
                    return None
                return (src[:start] + "\n".join(edited) + src[end:]).split(
                    "\n"
                )

            # Word's tracked changes inside math can't be read back
            # reliably, so those wait until they're settled in Word
            place(item, blk, None if tracked else redo_math)
            if item.status == "unplaced":
                item.reason = (
                    "The math edit doesn't fit the source; apply it by hand"
                )
            elif tracked:
                item.reason = (
                    "Accept or reject the tracked change in Word and merge "
                    "again"
                )
    # Equations edited in Word go back through the LaTeX the converter
    # reads them as, applied to the source's own spelling; one that can't
    # be placed that way goes in as a comment on the equation
    found = doc.equations(list(original.equations))
    if found and calkit.docx.find_pandoc() is None:
        plan.warnings.append(
            "Pandoc isn't installed, so edits to equations aren't merged; "
            "run 'calkit install pandoc'"
        )
        found = {}
    present = [m for m, _ in found.values() if m is not None]
    eqs = iter(calkit.docx.omml_to_latex(present) if present else [])
    now = {
        n: (next(eqs) if m is not None else None, authors)
        for n, (m, authors) in found.items()
    }
    for name, (eq_tex, pending) in now.items():
        sent_eq = original.equations[name]
        if eq_tex is not None and calkit.latex.is_same_math(eq_tex, sent_eq):
            continue
        path, lineno = locate(name)
        item = LatexDocxEdit(
            key=f"eq:{name}",
            kind="equation",
            path=path,
            lineno=lineno,
            status="pending" if pending is not None else "applicable",
            sent=sent_eq,
            proposed=eq_tex or "",
            authors=list(pending or []),
        )
        plan.edits.append(item)
        blk = calkit.latex.find_display(blks, path, lineno, sent_eq)
        if blk is None:
            item.status = "unplaced"
            item.reason = "The equation can't be found in the source"
            continue
        if pending is None and eq_tex is None:
            item.status = "unplaced"
            item.reason = f"The equation was removed in {app_name}"
            place(item, blk, None)
            continue

        def redo_eq(
            cur: calkit.latex.Block,
            old: str = sent_eq,
            new: str = eq_tex or "",
        ) -> list[str] | None:
            # Rows of one display are edited in turn on the same lines
            if calkit.latex.math_similarity(
                cur, new
            ) > calkit.latex.math_similarity(cur, old):
                return _block_lines(cur)
            return calkit.latex.apply_math_edit(cur, old, new)

        place(item, blk, None if pending is not None else redo_eq)
        if pending is not None and item.status != "rejected":
            item.reason = (
                "Accept or reject the tracked change in Word and merge again"
            )
        if item.status != "unplaced":
            continue
        item.reason = (
            "The equation edit doesn't fit the source, so it goes in "
            "as a comment"
        )
        assert eq_tex is not None
        tc = calkit.latex.TexComment(
            [
                calkit.latex.Entry(
                    doc.last_modified_by or app_name,
                    "Edited this equation to read: "
                    + " ".join(eq_tex.split()),
                )
            ]
        )
        plan.comments.append(
            _comment_item(plan, f"eqc:{name}", blk, tc, dismissed)
        )
    # Threads keyed by root, anchored through the root's bookmark
    comments = doc.comments
    with_images = doc.paragraphs_with_images
    by_id = {c.para_id: c for c in comments}
    for root_c in comments:
        if root_c.parent_id:
            continue
        thread = [root_c] + [
            c
            for c in comments
            if c.parent_id and by_id.get(c.parent_id) is root_c
        ]
        tc = calkit.latex.TexComment(
            [
                calkit.latex.Entry(
                    c.author, c.text, date=calkit.latex.word_date(c.date)
                )
                for c in thread
            ],
            highlight=root_c.highlight,
            highlight_occ=root_c.highlight_occ,
            resolved=root_c.done,
            assignee=root_c.assignee,
        )
        blk = None
        path, lineno = "", 0
        mark = root_c.bookmark
        if mark is not None and mark.startswith(UNTYPED_BOOKMARK):
            # On what's typed before it, e.g., a table's caption
            marks = list(original.paragraphs)
            above = marks[: marks.index(mark)] if mark in marks else []
            typed_marks = [
                m for m in marks if not m.startswith(UNTYPED_BOOKMARK)
            ]
            mark = next(
                (m for m in reversed(above) if m in typed_marks),
                next(iter(typed_marks), None),
            )
            tc.highlight, tc.highlight_occ = None, 0
        if mark is not None:
            path, lineno = locate(mark)
            blk = find_source(mark, original.paragraphs.get(mark, ""))
        # A picture has no bookmark, so one on it is otherwise on whatever
        # came before, rather than on the caption below it
        if root_c.next_bookmark and root_c.paragraph_n in with_images:
            cap_path, cap_lineno = locate(root_c.next_bookmark)
            caption = calkit.latex.find_block(
                blks,
                cap_path,
                cap_lineno,
                original.paragraphs.get(root_c.next_bookmark, ""),
            )
            if caption is not None and any(
                f.caption_below
                and (caption.path, caption.lineno) in f.lines
                and (
                    caption.quarto
                    or re.match(r"\s*\\caption\b", caption.lines[0].text)
                )
                for f in shown
            ):
                blk = caption
                # Text in the picture, e.g., an axis's, isn't in the source
                tc.highlight, tc.highlight_occ = None, 0
        c_item = _comment_item(plan, root_c.para_id, blk, tc, dismissed)
        if blk is None:
            c_item.path, c_item.lineno = path, lineno
        plan.comments.append(c_item)
    # What was said about a figure may not hold for it as it is now
    items: list[LatexDocxEdit | LatexDocxComment] = [
        *plan.edits,
        *plan.comments,
    ]
    for it in items if original.figures else []:
        it_blk = plan._blocks.get(it.key)
        if it_blk is None:
            continue
        on = {(ln.path, ln.lineno) for ln in it_blk.lines}
        cited = {
            label.strip()
            for ln in it_blk.lines
            for m in re.finditer(
                r"\\[A-Za-z]*ref\*?\s*(?:\[[^\]]*\])*\{([^}]*)\}",
                calkit.latex._strip_comments(ln.text),
            )
            for label in m.group(1).split(",")
        }
        if it_blk.quarto:
            cited = {
                label.rstrip(".:-")
                for ln in it_blk.lines
                for label in re.findall(r"@\{?(fig-[\w:.-]+)", ln.text)
            }
        it.figures_changed = list(
            dict.fromkeys(
                p
                for f in shown
                if f.lines & on or f.labels & cited
                for p in f.paths
                if get_md5(p) != original.figures.get(p)
            )
        )
    seen = {a for p in paragraphs for a in p.authors}
    seen |= {c.author for c in comments}
    plan.authors = sorted(seen)
    return plan


def _comment_item(
    plan: MergePlan,
    key: str,
    blk: calkit.latex.Block | None,
    tc: calkit.latex.TexComment,
    dismissed: set[str],
) -> LatexDocxComment:
    """A thread to place above ``blk``, and whether the source has it."""
    item = LatexDocxComment(
        key=key,
        path="",
        lineno=0,
        status="unplaced",
        entries=[
            LatexDocxCommentEntry(author=e.author, text=e.text, date=e.date)
            for e in tc.entries
        ],
        highlight=tc.highlight,
        resolved=tc.resolved,
    )
    if blk is None:
        # Already there, though what it's on has since changed
        for content_path, content in plan.files.items():
            there = _existing_thread(content, tc, content_path)
            if (
                there is not None
                and there.messages() == tc.messages()
                and there.resolved == tc.resolved
            ):
                item.status = "unchanged"
        return item
    item.path, item.lineno = blk.path, blk.lineno
    item.source = _block_lines(blk)
    plan._blocks[key] = blk
    plan._threads[key] = tc
    if key in dismissed:
        item.status = "dismissed"
        return item
    existing = _existing_thread(plan.files[blk.path], tc, blk.path)
    if existing is None:
        item.status = "new"
    elif (
        existing.messages() == tc.messages()
        and existing.resolved == tc.resolved
        and tc.assignee in (None, existing.assignee)
    ):
        item.status = "unchanged"
    else:
        item.status = "updated"
    return item


def _existing_thread(
    content: list[str], tc: calkit.latex.TexComment, path: str
) -> calkit.latex.TexComment | None:
    if calkit.quarto.is_quarto(path):
        qc = _find_quarto_thread("\n".join(content), tc)
        if qc is None:
            return None
        return calkit.latex.TexComment(
            [
                calkit.latex.Entry(e.author, e.text, e.email, e.date)
                for e in qc.entries
            ],
            resolved=qc.resolved,
            lineno=qc.line,
            id=qc.id,
        )
    return next(
        (
            e
            for e in calkit.latex.parse_comments(content, path)
            if e.author == tc.author and e.text == tc.text
        ),
        None,
    )


def _find_quarto_thread(
    text: str, tc: calkit.latex.TexComment
) -> calkit.quarto.QuartoComment | None:
    """A Quarto document's thread that starts as ``tc`` does."""
    return next(
        (
            qc
            for qc in calkit.quarto.parse_comments(text)
            if qc.entries[0].author == tc.author
            and qc.entries[0].text == tc.text
        ),
        None,
    )


def _write_quarto_thread(
    content: list[str], at: int, tc: calkit.latex.TexComment
) -> tuple[list[str], bool]:
    """A Quarto document's lines with a thread on the block at a line, or
    brought up to date where it already is, and whether it was there."""
    text = "\n".join(content)
    existing = _find_quarto_thread(text, tc)
    known = (
        {(e.author, e.text): e for e in existing.entries} if existing else {}
    )
    entries = [
        known.get(
            (e.author, e.text),
            calkit.quarto.CommentEntry(e.author, e.text, e.email, e.date),
        )
        for e in tc.entries
    ]
    if existing is not None:
        existing.entries = entries
        existing.resolved = tc.resolved
        existing.id = existing.id or calkit.quarto.new_comment_id()
        text = calkit.quarto.write_comment(text, existing)
    else:
        text = calkit.quarto.place_comment(
            text,
            at,
            calkit.quarto.QuartoComment(
                entries,
                highlight=tc.highlight,
                resolved=tc.resolved,
                id=calkit.quarto.new_comment_id(),
            ),
            tc.highlight_occ,
        )
    return text.split("\n"), existing is not None


def apply(
    plan: MergePlan,
    accept: set[str] | None = None,
    reject: set[str] | None = None,
    dismiss: set[str] | None = None,
    write_comments: bool | set[str] = True,
) -> LatexDocxMerge:
    """Write the accepted edits and the comments to the source.

    With ``accept`` unset, every ``applicable`` edit is written and
    ``pending`` ones are left alone, which is the CLI's reading of a
    document the lead already went through in Word. Given explicitly, it
    names the edits to write, pending or not, and ``reject`` those to
    decline for good. ``dismiss`` names comment threads to keep out of
    the source, and ``write_comments`` those to write, if not all or none.
    Everything else is left for another run.
    """
    import calkit.git

    reject = reject or set()
    dismiss = dismiss or set()
    # Accepted edits are redone in order on each block as it reads so far,
    # so several to one block all land
    working: dict[int, tuple[calkit.latex.Block, calkit.latex.Block]] = {}
    changes: list[LatexDocxMergeChange] = []
    for item in plan.edits:
        change = LatexDocxMergeChange(
            key=item.key,
            path=item.path,
            lineno=item.lineno,
            status=item.status,
            proposed=item.proposed,
            author=", ".join(item.authors) or None,
            figures_changed=item.figures_changed,
        )
        changes.append(change)
        if item.key in reject and item.status != "rejected":
            change.status = "rejected"
            continue
        redo = plan._redo.get(item.key)
        if (
            redo is None
            or item.status not in ("applicable", "pending")
            or not (
                item.key in accept
                if accept is not None
                else item.status == "applicable"
            )
        ):
            continue
        blk = plan._blocks[item.key]
        current = working.get(id(blk), (blk, blk))[1]
        new_lines = redo(current)
        if new_lines is None:
            change.status = "unplaced"
        elif _same(new_lines, _block_lines(current)):
            change.status = "already-applied"
        else:
            working[id(blk)] = (blk, _with_lines(blk, new_lines))
            change.status = "applied"
    edits: dict[str, list[tuple[int, int, list[str]]]] = {}
    for blk, current in working.values():
        edits.setdefault(blk.path, []).append(
            (blk.lineno, len(blk.lines), _block_lines(current))
        )
    files = {p: list(lines) for p, lines in plan.files.items()}
    for path, updates in edits.items():
        for lineno, count, new_lines in sorted(updates, reverse=True):
            files[path][lineno - 1 : lineno - 1 + count] = new_lines
    comments: list[LatexDocxMergeComment] = []
    placed: list[tuple[calkit.latex.Block, calkit.latex.TexComment, str]] = []
    for c_item in plan.comments:
        record = LatexDocxMergeComment(
            key=c_item.key,
            path=c_item.path,
            lineno=c_item.lineno,
            status=c_item.status,
            author=c_item.entries[0].author if c_item.entries else None,
            figures_changed=c_item.figures_changed,
        )
        comments.append(record)
        if c_item.key in dismiss and c_item.status != "dismissed":
            record.status = "dismissed"
            continue
        wanted = (
            write_comments
            if isinstance(write_comments, bool)
            else c_item.key in write_comments
        )
        if not wanted or c_item.status not in ("new", "updated"):
            continue
        placed.append(
            (
                plan._blocks[c_item.key],
                plan._threads[c_item.key],
                c_item.key,
            )
        )
    # Edit each file from the bottom up so earlier line numbers stay valid
    status_for = {c.key: c for c in comments}
    for blk, tc, key in sorted(
        placed, key=lambda x: (x[0].path, x[0].lineno), reverse=True
    ):
        content = files[blk.path]
        # Where the edits above it leave the block
        at = blk.lineno + sum(
            len(new_lines) - count
            for lineno, count, new_lines in edits.get(blk.path, [])
            if lineno < blk.lineno
        )
        if blk.quarto:
            files[blk.path], there = _write_quarto_thread(content, at, tc)
            status_for[key].status = "updated" if there else "added"
            continue
        existing = _existing_thread(content, tc, blk.path)
        if existing is not None:
            tc.assignee = tc.assignee or existing.assignee
            # Word can't carry these, so they come from the source
            tc.id, tc.issue, tc.attrs = (
                existing.id,
                existing.issue,
                existing.attrs,
            )
            # Word knows neither emails nor what the source already
            # recorded, so carry those over for unchanged messages
            known = {(e.author, e.text): e for e in existing.entries}
            for e in tc.entries:
                old_e = known.get((e.author, e.text))
                if old_e is not None:
                    e.email = old_e.email
                    e.date = old_e.date or e.date
            del content[
                existing.lineno - 1 : existing.lineno - 1 + existing.nlines
            ]
            if existing.lineno < at:
                at -= existing.nlines
        content[at - 1 : at - 1] = tc.render()
        status_for[key].status = "added" if existing is None else "updated"
    # With Calkit's filter, so Quarto 1 doesn't render comments as text
    if any(blk.quarto for blk, *_ in placed):
        text, problem = calkit.quarto.add_filter(
            "\n".join(files[plan.source]), plan.source, plan.wdir
        )
        files[plan.source] = text.split("\n")
        if problem is not None:
            plan.warnings.append(problem)
    for path, file_lines in files.items():
        new = "\n".join(file_lines)
        full = Path(plan.wdir, path)
        if new != full.read_text(encoding="utf-8"):
            calkit.write_text(full, new)
    rev = None
    try:
        rev = calkit.git.get_repo(plan.wdir).head.commit.hexsha
    except Exception:
        pass
    return LatexDocxMerge(
        export_id=plan.export_id,
        created=datetime.datetime.now(datetime.timezone.utc),
        docx=plan.docx,
        rev=rev,
        authors=plan.authors,
        last_modified_by=plan.last_modified_by,
        changes=changes,
        comments=comments,
        comments_added=sum(1 for c in comments if c.status == "added"),
        comments_updated=sum(1 for c in comments if c.status == "updated"),
        files={
            p: "md5:" + calkit.get_md5(os.path.join(plan.wdir, p))
            for p in sorted(set(plan.files) | {plan.docx})
        },
    )


def write_record(
    record: LatexDocxMerge,
    wdir: str | None = None,
    dirs: list[str] | None = None,
    source: str = "",
) -> list[str]:
    """Save a merge record where ``previous_decisions`` will find it,
    returning its paths relative to the project.

    ``dirs`` are where, relative to the project: where it keeps those of
    ``source``, the document merged into, by default, or, e.g., only on this machine with ``LOCAL_DOCX_MERGES_DIR``.
    """
    root = wdir or "."
    dirs = dirs or [get_records_dir(source)]
    if calkit.latex.LOCAL_DOCX_MERGES_DIR in dirs:
        calkit.ensure_local_dir(wdir)
    stamp = (
        record.created.replace(tzinfo=None)
        .isoformat(timespec="seconds")
        .replace(":", "-")
    )
    name = f"{stamp}-{record.export_id}"
    # Within the same second, e.g., merging the same file twice, a count
    # after the seconds keeps them in order
    n = 1
    while any(
        os.path.exists(os.path.join(root, d, name + ".json")) for d in dirs
    ):
        n += 1
        name = f"{stamp}.{n}-{record.export_id}"
    paths = []
    for d in dirs:
        os.makedirs(os.path.join(root, d), exist_ok=True)
        rel = os.path.join(d, name + ".json")
        with open(
            os.path.join(root, rel), "w", encoding="utf-8", newline="\n"
        ) as f:
            f.write(record.model_dump_json(indent=2))
        paths.append(rel)
    return paths


def summary(record: LatexDocxMerge) -> str:
    counts = {
        s: sum(1 for c in record.changes if c.status == s)
        for s in ("applied", "already-applied", "pending", "unplaced")
    }
    return (
        f"Applied {counts['applied']} edits ({counts['already-applied']} "
        f"already there, {counts['pending']} pending, {counts['unplaced']} "
        f"unplaced); {record.comments_added} comments added, "
        f"{record.comments_updated} updated"
    )
