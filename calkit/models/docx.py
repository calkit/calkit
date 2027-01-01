"""Records of LaTeX and Quarto review round trips through Word.

Written to ``docx-exports`` and ``docx-merges`` in ``.calkit/latex`` or
``.calkit/quarto``, one JSON file per run, named by export ID (plus a timestamp for merges).
Committing them is optional; they're a history of what the CLI did, and
what a hub would index if it wanted to track reviews.
"""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

FIGURES_CHANGED: Any = Field(
    default=[],
    description=(
        "Figures the paragraph shows or cites that have changed since the "
        "export, so the reviewer saw an older version."
    ),
)


class LatexDocxExport(BaseModel):
    id: str = Field(description="Identifier carried inside the .docx.")
    created: datetime
    source: str = Field(description="Main source file, e.g., a .tex.")
    pdf: str | None = Field(
        default=None, description="The PDF built from it, if one was."
    )
    docx: str
    rev: str | None = Field(
        default=None, description="Git commit at export, if in a repo."
    )
    dirty: bool = Field(
        default=False, description="Whether the source had uncommitted edits."
    )
    engine: str = Field(
        default="word",
        description=(
            "What made the Word copy: 'word', 'libreoffice', 'pandoc', or "
            "'quarto'."
        ),
    )
    permission: str = Field(
        default="suggest", description="'suggest' or 'comment'."
    )
    paragraphs: int = Field(description="Paragraphs anchored to the source.")
    unanchored: int = Field(
        default=0, description="Paragraphs with no source location."
    )
    comments_exported: int = 0
    equations: int = Field(
        default=0, description="Display equations converted from the source."
    )
    inline_equations: int = Field(
        default=0, description="Inline equations converted from the source."
    )
    files: dict[str, str] = Field(
        default={},
        description=(
            "Hash of every file involved (source, PDF, .docx), as 'md5:<hex>'."
        ),
    )


class LatexDocxMergeChange(BaseModel):
    key: str | None = Field(
        default=None,
        description=(
            "Bookmark of the paragraph the change was made in, stable for "
            "the life of the export, so a decision can be remembered."
        ),
    )
    path: str
    lineno: int
    status: str = Field(
        description=(
            "'applied', 'already-applied', 'pending', 'unplaced', or "
            "'rejected'."
        )
    )
    proposed: str | None = Field(
        default=None,
        description="What the change was to, if kept, since each reviewer "
        "can change the same paragraph.",
    )
    author: str | None = Field(
        default=None,
        description=(
            "Who made the change, known only while it's still tracked; "
            "Word drops the author when a change is accepted."
        ),
    )
    figures_changed: list[str] = FIGURES_CHANGED


class LatexDocxMergeComment(BaseModel):
    key: str = Field(description="Word's paragraph ID for the thread root.")
    path: str
    lineno: int
    status: str = Field(
        description="'added', 'updated', 'unchanged', 'unplaced', 'dismissed'."
    )
    author: str | None = None
    figures_changed: list[str] = FIGURES_CHANGED


class LatexDocxEdit(BaseModel):
    """A paragraph, piece of inline math, or equation the reviewer
    changed, as one decision for the lead.

    ``proposed`` is it as it reads with every tracked change accepted,
    which is what applying it writes. ``status`` says whether that can
    happen:

    - ``applicable``: accepted in Word or made with tracking off; applied
      by a merge unless rejected.
    - ``pending``: still a tracked change in Word; applied only when
      accepted explicitly.
    - ``already-applied``: the source already reads this way.
    - ``unplaced``: the paragraph or its edited words can't be found in
      the source; ``reason`` says which. Apply by hand.
    - ``rejected``: declined in an earlier merge of this document.
    """

    key: str
    kind: str = Field(
        default="text", description="'text', 'math' (inline), or 'equation'."
    )
    path: str
    lineno: int
    status: str
    sent: str = Field(description="What was exported.")
    proposed: str
    authors: list[str] = []
    reason: str | None = None
    source: list[str] = Field(
        default=[], description="The source lines the paragraph came from."
    )
    result: list[str] | None = Field(
        default=None, description="Those lines after the edit, if placeable."
    )
    figures_changed: list[str] = FIGURES_CHANGED


class LatexDocxCommentEntry(BaseModel):
    author: str
    text: str
    date: str | None = None


class LatexDocxComment(BaseModel):
    """A comment thread from the document, and what merging does with it.

    ``status`` is ``new`` for a thread the source doesn't have, ``updated``
    when the source has it but replies or resolution changed, ``unchanged``
    when it's already there as is, ``unplaced`` when its paragraph can't be
    found, and ``dismissed`` when an earlier merge declined it.
    """

    key: str
    path: str
    lineno: int
    status: str
    entries: list[LatexDocxCommentEntry]
    highlight: str | None = None
    resolved: bool = False
    source: list[str] = []
    figures_changed: list[str] = FIGURES_CHANGED


class LatexDocxMerge(BaseModel):
    export_id: str = Field(description="Export the merged document came from.")
    created: datetime
    docx: str
    rev: str | None = Field(default=None, description="Git commit at merge.")
    authors: list[str] = Field(
        default=[],
        description="Everyone named on a tracked change or comment.",
    )
    last_modified_by: str | None = Field(
        default=None, description="Who last saved the document, per Word."
    )
    changes: list[LatexDocxMergeChange] = []
    comments: list[LatexDocxMergeComment] = []
    comments_added: int = 0
    comments_updated: int = 0
    files: dict[str, str] = Field(
        default={},
        description=(
            "Hash of the .docx and every source file after merging, as "
            "'md5:<hex>'."
        ),
    )
