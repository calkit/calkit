"""Comments from people asked to comment who can't write, held on the hub
until a writer accepts them, when the hub writes them into the document's
source on the default branch, or rejects them, when they're deleted.

A pending comment isn't part of the project yet, so the hub holds it like a
broker: nothing reaches Git, GitHub, or CI until it's accepted, and one
rejected is never in the project's history.
"""

import base64
import posixpath
import secrets
import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, EmailStr, Field
from sqlmodel import Session, col, or_, select

from app.api.deps import CurrentUser, CurrentUserOptional, SessionDep
from app.api.routes.projects.change_sets import (
    ChangeSetComment,
    _call_github,
    _get_project,
    add_comment_to_text,
    get_writable_clause,
)
from app.api.routes.projects.collab_requests import (
    can_write,
    check_request,
    get_request_by_token,
    has_recipient,
    is_open,
)
from app.api.routes.projects.core import (
    _github_token_for_repo,
    _normalize_artifact_file_path,
)
from app.core import utcnow
from app.git import expire_shared_read_clone
from app.models import (
    CollabRequest,
    CommentHighlight,
    PendingComment,
    Project,
    User,
)
from app.security import hash_refresh_token

router = APIRouter()

SecretHeader = Header(default=None, alias="X-Pending-Comment-Secret")


class PendingCommentPost(BaseModel):
    # The document it's on, e.g., a PDF, and the source file it goes in
    doc_path: str = Field(max_length=1024)
    path: str = Field(max_length=1024)
    text: str = Field(min_length=1, max_length=10_000)
    # Where: the line it goes at or after, from 1, and the text there it's
    # about, or text selected in a PDF, or else at the top
    line: int | None = Field(default=None, ge=1)
    highlight: str | None = Field(default=None, max_length=1000)
    occurrence: int = Field(default=0, ge=0)
    pdf_highlight: CommentHighlight | None = None
    # A thread in the source it replies to, by its ID
    thread_id: str | None = Field(default=None, max_length=64)
    # The request it answers, by its link's token, or, for one sent to the
    # user or open to anyone, its ID
    request_token: str | None = Field(default=None, max_length=255)
    request_id: uuid.UUID | None = None
    author_name: str | None = Field(default=None, max_length=255)
    author_email: EmailStr | None = None


class PendingCommentPublic(BaseModel):
    id: uuid.UUID
    doc_path: str
    path: str
    # Who made it, marked when no one signed in for the name
    author: str
    text: str
    highlight: str | None = None
    pdf_highlight: dict[str, Any] | None = None
    thread_id: str | None = None
    created: datetime
    # Whether it's the user's own, which they can withdraw
    mine: bool = False


class PendingCommentCreated(PendingCommentPublic):
    # For someone not signed in, what makes it and later ones theirs, shown
    # only when it's made
    secret: str | None = None


class PendingCommentAcceptance(BaseModel):
    ids: list[uuid.UUID] = Field(min_length=1, max_length=200)


class PendingCommentsAccepted(BaseModel):
    n_accepted: int
    commit_shas: list[str]


class PendingCommentsToReview(BaseModel):
    owner_name: str
    project_name: str
    doc_path: str
    n_comments: int
    latest: datetime


def get_author(comment: PendingComment) -> str:
    """Who made a pending comment, for its card and its commit, which anyone
    can claim to be without signing in, so those names are marked."""
    user = comment.user
    if user is not None:
        account = user.account.name
        return f"{user.full_name} (@{account})" if user.full_name else account
    return f"{comment.author_name or 'Someone with link'} (not signed in)"


def is_sent(comment: PendingComment) -> bool:
    """Whether writers see it: not one made before signing in, for a
    request needing an account, until they do."""
    request = comment.request
    return not (
        comment.user_id is None
        and request is not None
        and request.identity in ("account", "verified")
    )


def _to_public(
    comment: PendingComment, user: User | None, secret: str | None
) -> PendingCommentPublic:
    anchor = comment.anchor or {}
    mine = (user is not None and comment.user_id == user.id) or (
        secret is not None
        and comment.secret_hash is not None
        and comment.secret_hash == hash_refresh_token(secret)
    )
    pdf = anchor.get("pdf_highlight")
    return PendingCommentPublic(
        id=comment.id,
        doc_path=comment.doc_path,
        path=comment.path,
        author=get_author(comment),
        text=comment.text,
        highlight=anchor.get("highlight")
        or ((pdf or {}).get("content") or {}).get("text"),
        pdf_highlight=pdf,
        thread_id=comment.thread_id,
        created=comment.created,
        mine=mine,
    )


def _get_own_filter(user: User | None, secret: str | None) -> Any:
    clauses = []
    if user is not None:
        clauses.append(col(PendingComment.user_id) == user.id)
    if secret:
        clauses.append(
            col(PendingComment.secret_hash) == hash_refresh_token(secret)
        )
    return or_(*clauses) if clauses else col(PendingComment.id).is_(None)


@router.get("/projects/{owner_name}/{project_name}/pending-comments")
def get_project_pending_comments(
    owner_name: str,
    project_name: str,
    session: SessionDep,
    current_user: CurrentUserOptional,
    doc_path: str | None = None,
    secret: str | None = SecretHeader,
) -> list[PendingCommentPublic]:
    """Comments waiting on a writer: all of a project's, or a document's,
    for its writers, and otherwise the user's own, oldest first.
    """
    project = _get_project(owner_name, project_name, session, current_user)
    query = select(PendingComment).where(
        PendingComment.project_id == project.id
    )
    if doc_path is not None:
        query = query.where(PendingComment.doc_path == doc_path)
    writer = can_write(project)
    if not writer:
        query = query.where(_get_own_filter(current_user, secret))
    comments = session.exec(
        query.order_by(col(PendingComment.created)).limit(500)
    ).all()
    return [
        _to_public(c, current_user, secret)
        for c in comments
        if not writer or is_sent(c) or c.user_id == current_user.id  # type: ignore[union-attr]
    ]


@router.post("/projects/{owner_name}/{project_name}/pending-comments")
def post_project_pending_comment(
    owner_name: str,
    project_name: str,
    req: PendingCommentPost,
    session: SessionDep,
    current_user: CurrentUserOptional,
    secret: str | None = SecretHeader,
) -> PendingCommentCreated:
    """Leave a comment answering a request to comment, for a writer to
    accept into the document's source or reject.
    """
    project = _get_project(owner_name, project_name, session, current_user)
    request: CollabRequest | None = None
    if req.request_token:
        request = get_request_by_token(session, req.request_token)
    elif req.request_id:
        request = session.get(CollabRequest, req.request_id)
        # Only one sent to someone, or open to anyone who can read the
        # project, is known by its ID; others need the link
        if request is None or not (has_recipient(request) or is_open(request)):
            raise HTTPException(404, "Request not found")
    if request is None or request.project_id != project.id:
        raise HTTPException(404, "Request not found")
    if request.action not in ("comment", "suggest"):
        raise HTTPException(409, f"Request is to {request.action}")
    path = _normalize_artifact_file_path(req.path)
    doc_path = _normalize_artifact_file_path(req.doc_path)
    # A comment may be made before signing in for one needing an account,
    # and is sent once they sign in
    check_request(session, request, current_user, path, sign_in_later=True)
    if not path.lower().endswith((".qmd", ".md", ".markdown", ".typ", ".tex")):
        raise HTTPException(409, f"Comments can't go in {path}")
    new_secret = None
    if current_user is None and not secret:
        new_secret = secrets.token_urlsafe(32)
    owner_secret = secret or new_secret
    anchor: dict[str, Any] = {}
    if req.pdf_highlight is not None:
        anchor["pdf_highlight"] = req.pdf_highlight.model_dump()
    elif req.line is not None:
        anchor = {
            "line": req.line,
            "highlight": req.highlight or None,
            "occurrence": req.occurrence,
        }
    comment = PendingComment(
        project_id=project.id,
        request_id=request.id,
        user_id=current_user.id if current_user else None,
        # On one line, so it can't add trailers to commit messages
        author_name=(
            " ".join(req.author_name.split())[:255] or None
            if req.author_name and not current_user
            else None
        ),
        author_email=(
            str(req.author_email)
            if req.author_email and not current_user
            else None
        ),
        secret_hash=(
            hash_refresh_token(owner_secret)
            if owner_secret and not current_user
            else None
        ),
        doc_path=doc_path,
        path=path,
        text=req.text,
        anchor=anchor,
        thread_id=req.thread_id,
    )
    session.add(comment)
    session.commit()
    session.refresh(comment)
    return PendingCommentCreated(
        **_to_public(comment, current_user, owner_secret).model_dump(),
        secret=new_secret,
    )


@router.post("/projects/{owner_name}/{project_name}/pending-comments/claim")
def post_project_pending_comments_claim(
    owner_name: str,
    project_name: str,
    session: SessionDep,
    current_user: CurrentUser,
    secret: str | None = SecretHeader,
) -> list[PendingCommentPublic]:
    """Make the comments someone left before signing in theirs, which sends
    those answering a request needing an account."""
    project = _get_project(owner_name, project_name, session, current_user)
    if not secret:
        return []
    comments = session.exec(
        select(PendingComment).where(
            PendingComment.project_id == project.id,
            PendingComment.secret_hash == hash_refresh_token(secret),
        )
    ).all()
    for c in comments:
        c.user_id = current_user.id
        c.secret_hash = None
        c.author_name = None
        c.author_email = None
        session.add(c)
    session.commit()
    return [_to_public(c, current_user, None) for c in comments]


@router.delete(
    "/projects/{owner_name}/{project_name}/pending-comments/{comment_id}"
)
def delete_project_pending_comment(
    owner_name: str,
    project_name: str,
    comment_id: uuid.UUID,
    session: SessionDep,
    current_user: CurrentUserOptional,
    secret: str | None = SecretHeader,
) -> None:
    """Reject a comment, for a writer, or withdraw one's own, either way
    deleting it, so it's never in the project's history."""
    project = _get_project(owner_name, project_name, session, current_user)
    comment = session.get(PendingComment, comment_id)
    if comment is None or comment.project_id != project.id:
        raise HTTPException(404, "Comment not found")
    if (
        not can_write(project)
        and not _to_public(comment, current_user, secret).mine
    ):
        raise HTTPException(404, "Comment not found")
    session.delete(comment)
    session.commit()


def _place(
    session: Session,
    owner_name: str,
    project_name: str,
    user: User,
    comment: PendingComment,
    read: Callable[[str], str | None],
) -> tuple[str, ChangeSetComment]:
    """The file a comment goes in and where, as the source is now: in the
    paragraph its PDF selection is in, or at the line nearest where it was
    with the text it's about, or else at the top.
    """
    import calkit.latex
    from app.api.routes.projects import latex_comments

    anchor = comment.anchor or {}
    if comment.thread_id:
        return comment.path, ChangeSetComment(
            text=comment.text, thread_id=comment.thread_id
        )
    pdf = anchor.get("pdf_highlight")
    if pdf:
        try:
            doc = latex_comments._open_document(
                owner_name,
                project_name,
                comment.doc_path,
                None,
                session,
                user,
                write=False,
            )
            layout = latex_comments._read_layout(doc, doc.rev, session, user)
            located = (
                latex_comments._locate_selection(doc, layout, doc.rev, pdf)
                if layout is not None
                else None
            )
        except HTTPException:
            located = None
        if located is not None:
            paragraph, highlight, occ = located
            blk = calkit.latex.locate_block(
                comment.path, text=paragraph, read=read
            )
            if blk is not None:
                return posixpath.normpath(blk.path), ChangeSetComment(
                    text=comment.text,
                    line=blk.lineno,
                    highlight=highlight,
                    occurrence=occ,
                )
        return comment.path, ChangeSetComment(text=comment.text)
    line: int | None = anchor.get("line")
    highlight = anchor.get("highlight")
    occ = int(anchor.get("occurrence") or 0)
    lines = (read(comment.path) or "").split("\n")
    if highlight and line:
        # It may have moved, so to the nearest line with the text, if any
        found = [i for i, src in enumerate(lines, 1) if highlight in src]
        if found:
            at = line
            nearest = min(found, key=lambda i: abs(i - at))
            if nearest != line:
                line, occ = nearest, 0
        else:
            highlight, occ = None, 0
    if line:
        line = min(line, max(len(lines), 1))
    return comment.path, ChangeSetComment(
        text=comment.text, line=line, highlight=highlight, occurrence=occ
    )


@router.post(
    "/projects/{owner_name}/{project_name}/pending-comments/acceptance"
)
def post_project_pending_comments_acceptance(
    owner_name: str,
    project_name: str,
    req: PendingCommentAcceptance,
    session: SessionDep,
    current_user: CurrentUser,
) -> PendingCommentsAccepted:
    """Accept comments into their documents' sources, committed to the
    default branch, one commit to each file, and delete them from the hub.
    """
    project = _get_project(owner_name, project_name, session, current_user)
    if not can_write(project):
        raise HTTPException(403, "Only writers accept comments")
    comments = sorted(
        (
            c
            for c in session.exec(
                select(PendingComment).where(
                    PendingComment.project_id == project.id,
                    col(PendingComment.id).in_(req.ids),
                )
            ).all()
            if is_sent(c)
        ),
        key=lambda c: c.created,
    )
    if not comments:
        raise HTTPException(404, "Comments not found")
    upstream = str(project.github_repo)
    token = _github_token_for_repo(session, current_user, upstream)
    if token is None:
        raise HTTPException(409, "Reconnect GitHub to accept")
    prefix = (project.path or "").strip("/")
    # Each file as it is on the default branch, and as the comments leave it
    texts: dict[str, str | None] = {}
    shas: dict[str, str] = {}

    def get_url(path: str) -> str:
        repo_path = posixpath.join(prefix, path).lstrip("/")
        return f"/repos/{upstream}/contents/{quote(repo_path)}"

    def read(path: str) -> str | None:
        path = posixpath.normpath(path)
        if path not in texts:
            resp = _call_github("GET", get_url(path), token)
            data = resp.json() if resp.ok else None
            if isinstance(data, dict) and data.get("encoding") == "base64":
                texts[path] = base64.b64decode(data["content"]).decode()
                shas[path] = data["sha"]
            else:
                texts[path] = None
        return texts[path]

    original: dict[str, str] = {}
    authors: dict[str, list[str]] = {}
    for c in comments:
        path, placed = _place(
            session, owner_name, project_name, current_user, c, read
        )
        text = read(path)
        if text is None:
            raise HTTPException(409, f"{path} not found")
        original.setdefault(path, text)
        author = get_author(c)
        try:
            texts[path] = add_comment_to_text(path, text, placed, author)
        except HTTPException:
            # Its place, or the thread it replies to, is gone, so at the top
            texts[path] = add_comment_to_text(
                path, text, ChangeSetComment(text=c.text), author
            )
        authors.setdefault(path, [])
        if author not in authors[path]:
            authors[path].append(author)
    # Committed as the writer accepting them, crediting who made them
    commit_shas = []
    for path, before in original.items():
        after = texts[path]
        if after is None or after == before:
            continue
        doc_paths = sorted({c.doc_path for c in comments})
        message = f"Accept comments on {', '.join(doc_paths)}\n\n" + "\n".join(
            f"Suggested-by: {a}" for a in authors[path]
        )
        resp = _call_github(
            "PUT",
            get_url(path),
            token,
            json={
                "message": message,
                "content": base64.b64encode(after.encode()).decode(),
                "sha": shas[path],
            },
        )
        if resp.status_code == 409:
            raise HTTPException(409, f"{path} changed; try again")
        if not resp.ok:
            raise HTTPException(502, f"Couldn't save {path}: {resp.text}")
        commit_shas.append(str(resp.json()["commit"]["sha"]))
    if commit_shas:
        expire_shared_read_clone(project)
    # A request for someone is done once what they said is accepted
    now = utcnow()
    for c in comments:
        request = c.request
        if (
            request is not None
            and has_recipient(request)
            and request.status in ("pending", "accepted")
        ):
            request.status = "completed"
            request.completed = now
            request.completed_by_user_id = c.user_id
            request.completed_by_email = (
                None
                if c.user_id
                else c.author_email or request.recipient_email
            )
            request.updated = now
            session.add(request)
        session.delete(c)
    session.commit()
    return PendingCommentsAccepted(
        n_accepted=len(comments), commit_shas=commit_shas
    )


@router.get("/user/pending-comments/to-review")
def get_user_pending_comments_to_review(
    session: SessionDep, current_user: CurrentUser
) -> list[PendingCommentsToReview]:
    """Documents with comments waiting on the user's review, on projects
    they own or can write to, or answering their requests, latest first.
    """
    asked = select(CollabRequest.id).where(
        CollabRequest.created_by_user_id == current_user.id
    )
    comments = session.exec(
        select(PendingComment)
        .join(Project, col(Project.id) == PendingComment.project_id)
        .where(
            or_(
                col(PendingComment.user_id).is_(None),
                PendingComment.user_id != current_user.id,
            ),
            or_(
                get_writable_clause(current_user),
                col(PendingComment.request_id).in_(asked),
            ),
        )
        .order_by(col(PendingComment.created).desc())
        .limit(500)
    ).all()
    groups: dict[tuple[uuid.UUID, str], PendingCommentsToReview] = {}
    for c in comments:
        if not is_sent(c):
            continue
        key = (c.project_id, c.doc_path)
        if key in groups:
            groups[key].n_comments += 1
            continue
        project = session.get(Project, c.project_id)
        assert project is not None
        groups[key] = PendingCommentsToReview(
            owner_name=project.owner_account.name,
            project_name=project.address,
            doc_path=c.doc_path,
            n_comments=1,
            latest=c.created,
        )
    return list(groups.values())
