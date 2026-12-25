"""Comment todos: comments on documents made through the hub by people who
can't write to a project, e.g., a PI sent a link to review a draft.

A trusted one, e.g., from someone sent a personal link, goes straight into
the document's source, committed by the hub's GitHub App, crediting them.
Anyone else's waits on the hub, like mail on a server, until a writer
accepts it, writing it into the source on the default branch, or rejects
it, so it never enters the project's history or runs in its CI.

Either way it's a todo, assigned to whoever asked for the comments, or the
project's writers, to address, and done once resolved.
"""

import base64
import posixpath
import re
import secrets
import uuid
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, EmailStr, Field
from sqlmodel import Session, col, select

from app import github, mixpanel
from app.api.deps import CurrentUser, CurrentUserOptional, SessionDep
from app.api.routes.projects.access import (
    get_user_access_for_path,
    used_up,
)
from app.api.routes.projects.core import (
    _github_token_for_repo,
    _normalize_artifact_file_path,
)
from app.api.routes.projects.todos import (
    SecretHeader,
    TodoCreated,
    TodoPublic,
    add_todo,
    get_creator_name,
    get_parent,
    get_project,
    get_trailer,
    set_status,
    to_public,
    to_public_list,
)
from app.core import utcnow
from app.git import expire_shared_read_clone
from app.models import CommentHighlight, Project, Todo, User
from app.security import hash_refresh_token

router = APIRouter()

COMMENT_SUFFIXES = (".qmd", ".md", ".markdown", ".typ", ".tex")


class SourceComment(BaseModel):
    """A comment the hub writes into a file, so nothing else someone sends
    reaches it: a new thread, or a reply to or resolving one of the file's
    by its ID.
    """

    text: str | None = Field(default=None, min_length=1, max_length=10_000)
    # A new thread's line, from 1, which it goes in the paragraph at or after,
    # or else at the top, and the text there it's about, if any
    line: int | None = Field(default=None, ge=1)
    highlight: str | None = Field(default=None, max_length=1000)
    occurrence: int = Field(default=0, ge=0)
    thread_id: str | None = Field(default=None, max_length=64)
    resolved: bool | None = None
    # Or text selected in a PDF its source builds, which places it instead
    pdf_path: str | None = Field(default=None, max_length=1024)
    pdf_highlight: CommentHighlight | None = None


class CommentTodoPost(BaseModel):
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
    # The to-do it answers, e.g., the ask to review a draft; by default, the
    # one the request's link was sent for
    parent_number: int | None = None
    # For someone not signed in, and not sent a link of their own
    author_name: str | None = Field(default=None, max_length=255)
    author_email: EmailStr | None = None


class CommentTodoAcceptance(BaseModel):
    numbers: list[int] = Field(min_length=1, max_length=200)


class CommentTodosAccepted(BaseModel):
    n_accepted: int
    commit_shas: list[str]


def add_comment_to_text(
    path: str,
    text: str,
    comment: SourceComment,
    author: str,
    comment_id: str | None = None,
) -> str:
    """A file's text with a comment written into it as Calkit writes
    comments, which escapes what would run, e.g., inline code, with a new
    thread's ID, if given, or a 409 saying why it can't be.
    """
    import calkit.latex
    import calkit.quarto

    date = utcnow().strftime("%Y-%m-%d %H:%M")
    try:
        if path.lower().endswith(".qmd"):
            entry = calkit.quarto.CommentEntry(
                author=author, text=comment.text or "", date=date
            )
            if comment.thread_id is not None:
                found = calkit.quarto.find_comment(text, id=comment.thread_id)
                if found is None:
                    raise HTTPException(409, "Thread not found")
                if comment.text:
                    found.entries.append(entry)
                if comment.resolved is not None:
                    found.resolved = comment.resolved
                return str(calkit.quarto.write_comment(text, found))
            if not comment.text:
                raise HTTPException(400, "Comment needed")
            # Below any front matter, which can't hold one
            fm = calkit.quarto.FRONT_MATTER_RE.match(text)
            first = fm.group().rstrip("\n").count("\n") + 2 if fm else 1
            thread = calkit.quarto.QuartoComment(
                entries=[entry],
                highlight=comment.highlight or None,
                id=comment_id or calkit.quarto.new_comment_id(),
            )
            # One on nothing goes at the top
            return str(
                calkit.quarto.add_comment(
                    text,
                    max(comment.line or first, first)
                    if comment.line or comment.highlight
                    else 0,
                    thread,
                    occ=comment.occurrence,
                )[0]
            )
        if not path.lower().endswith((".md", ".markdown", ".typ", ".tex")):
            raise HTTPException(409, f"Comments can't go in {path}")
        lines = text.split("\n")
        entry_ = calkit.latex.Entry(
            author=author, text=comment.text or "", date=date
        )
        if comment.thread_id is not None:
            tc = calkit.latex.find_comment(
                lines, id=comment.thread_id, path=path
            )
            if tc is None:
                raise HTTPException(409, "Thread not found")
            if comment.text:
                tc.entries.append(entry_)
            if comment.resolved is not None:
                tc.resolved = comment.resolved
            calkit.latex.write_comment(lines, tc)
            return "\n".join(lines)
        if not comment.text:
            raise HTTPException(400, "Comment needed")
        tc = calkit.latex.TexComment(
            entries=[entry_],
            highlight=comment.highlight or None,
            highlight_occ=comment.occurrence,
            id=comment_id or calkit.latex.new_comment_id(),
            markdown=calkit.latex.is_markdown(path),
            typst=calkit.latex.is_typst(path),
        )
        if comment.line is None:
            calkit.latex.add_comment_at_top(path, lines, tc)
        else:
            calkit.latex.add_comment(lines, comment.line, tc)
        return "\n".join(lines)
    except ValueError as e:
        raise HTTPException(409, str(e))


def place_on_pdf(
    session: Session,
    owner_name: str,
    project_name: str,
    user: User | None,
    path: str,
    text: str,
    comment: SourceComment,
) -> SourceComment:
    """A comment on text selected in a PDF, placed in its source paragraph
    as it is in ``text``, where it goes, or a 409."""
    import calkit.latex
    from app.api.routes.projects import latex_comments

    assert comment.pdf_path and comment.pdf_highlight
    doc = latex_comments._open_document(
        owner_name,
        project_name,
        comment.pdf_path,
        None,
        session,
        user,
        write=False,
    )
    layout = latex_comments._read_layout(doc, doc.rev, session, user)
    located = (
        latex_comments._locate_selection(
            doc, layout, doc.rev, comment.pdf_highlight.model_dump()
        )
        if layout is not None
        else None
    )
    if located is None:
        raise HTTPException(422, "Couldn't find where that is in the source")
    paragraph, highlight, occ = located
    read_default = doc.reader(doc.rev)

    def read(p: str) -> str | None:
        return text if posixpath.normpath(p) == path else read_default(p)

    blk = calkit.latex.locate_block(doc.source, text=paragraph, read=read)
    if blk is None:
        raise HTTPException(409, "That paragraph changed since PDF was built")
    if posixpath.normpath(blk.path) != path:
        raise HTTPException(409, f"Comment goes in {blk.path}")
    return comment.model_copy(
        update={"line": blk.lineno, "highlight": highlight, "occurrence": occ}
    )


def _place(
    session: Session,
    owner_name: str,
    project_name: str,
    user: User | None,
    todo: Todo,
    read: Callable[[str], str | None],
) -> tuple[str, SourceComment]:
    """The file a comment goes in and where, as the source is now: in the
    paragraph its PDF selection is in, or at the line nearest where it was
    with the text it's about, or else at the top.
    """
    import calkit.latex
    from app.api.routes.projects import latex_comments

    anchor = todo.anchor or {}
    path = str(todo.path)
    text = str(todo.body)
    if todo.thread_id:
        return path, SourceComment(text=text, thread_id=todo.thread_id)
    pdf = anchor.get("pdf_highlight")
    if pdf:
        try:
            doc = latex_comments._open_document(
                owner_name,
                project_name,
                str(todo.doc_path),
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
            blk = calkit.latex.locate_block(path, text=paragraph, read=read)
            if blk is not None:
                return posixpath.normpath(blk.path), SourceComment(
                    text=text,
                    line=blk.lineno,
                    highlight=highlight,
                    occurrence=occ,
                )
        return path, SourceComment(text=text)
    line: int | None = anchor.get("line")
    highlight = anchor.get("highlight")
    occ = int(anchor.get("occurrence") or 0)
    lines = (read(path) or "").split("\n")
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
    return path, SourceComment(
        text=text, line=line, highlight=highlight, occurrence=occ
    )


def write_comments(
    session: Session,
    project: Project,
    owner_name: str,
    project_name: str,
    user: User | None,
    todos: list[Todo],
    token: str,
    message: str,
) -> list[str]:
    """Write comment todos into their documents' sources on the default
    branch, one commit to each file, crediting whoever made them, marking
    them in the source, and say what was committed."""
    import calkit.latex

    upstream = str(project.github_repo)
    prefix = (project.path or "").strip("/")
    # Each file as it is on the default branch, and as the comments leave it
    texts: dict[str, str | None] = {}
    shas: dict[str, str] = {}

    def get_url(path: str) -> str:
        repo_path = posixpath.join(prefix, path).lstrip("/")
        # Escaped, so a name like "%2egithub" can't become another path
        url_path = "/".join(
            quote(part, safe="") for part in repo_path.split("/")
        )
        return f"/repos/{upstream}/contents/{url_path}"

    def read(path: str) -> str | None:
        path = posixpath.normpath(path)
        if path not in texts:
            resp = github.call_api("GET", get_url(path), token)
            data = resp.json() if resp.ok else None
            if isinstance(data, dict) and data.get("encoding") == "base64":
                texts[path] = base64.b64decode(data["content"]).decode()
                shas[path] = data["sha"]
            else:
                texts[path] = None
        return texts[path]

    # Where each goes, kept on it only once it's written there
    places: dict[uuid.UUID, tuple[str, str | None]] = {}

    def mark_in_source(done_path: str | None = None) -> None:
        for t in todos:
            path, thread_id = places[t.id]
            if t.comment_state != "in_source" and done_path in (None, path):
                t.path = path
                t.thread_id = thread_id
                t.comment_state = "in_source"
                t.updated = utcnow()
                session.add(t)

    original: dict[str, str] = {}
    trailers: dict[str, list[str]] = {}
    for t in todos:
        path, placed = _place(session, owner_name, project_name, user, t, read)
        text = read(path)
        if text is None:
            raise HTTPException(409, f"{path} not found")
        original.setdefault(path, text)
        author = get_creator_name(t)
        # Its own ID, so it's found there again, unless it replies to one
        comment_id = (
            None if placed.thread_id else calkit.latex.new_comment_id()
        )
        try:
            texts[path] = add_comment_to_text(
                path, text, placed, author, comment_id
            )
        except HTTPException:
            # Its place, or the thread it replies to, is gone, so at the top
            comment_id = calkit.latex.new_comment_id()
            texts[path] = add_comment_to_text(
                path, text, SourceComment(text=t.body), author, comment_id
            )
        places[t.id] = (
            path,
            t.thread_id if comment_id is None else comment_id,
        )
        trailers.setdefault(path, [])
        if (trailer := get_trailer(t)) not in trailers[path]:
            trailers[path].append(trailer)
    commit_shas: list[str] = []
    for path, before in original.items():
        after = texts[path]
        if after is None or after == before:
            continue
        resp = github.call_api(
            "PUT",
            get_url(path),
            token,
            json={
                "message": f"{message}\n\n" + "\n".join(trailers[path]),
                "content": base64.b64encode(after.encode()).decode(),
                "sha": shas[path],
            },
        )
        if not resp.ok:
            # What's committed already is in the source, whatever follows
            if commit_shas:
                expire_shared_read_clone(project)
                session.commit()
            if resp.status_code == 409:
                raise HTTPException(409, f"{path} changed; try again")
            raise HTTPException(502, f"Couldn't save {path}: {resp.text}")
        commit_shas.append(str(resp.json()["commit"]["sha"]))
        mark_in_source(path)
    if commit_shas:
        expire_shared_read_clone(project)
    mark_in_source()
    return commit_shas


@router.post("/projects/{owner_name}/{project_name}/todos/comments")
def post_project_comment_todo(
    owner_name: str,
    project_name: str,
    req: CommentTodoPost,
    session: SessionDep,
    current_user: CurrentUserOptional,
    secret: str | None = SecretHeader,
) -> TodoCreated:
    """Comment on a document, for someone asked to, or anyone, if the
    project's open to the public's comments: straight into its source, if
    trusted, or else waiting for a writer to accept it.
    """
    project = get_project(
        owner_name, project_name, session, current_user, github=True
    )
    path = _normalize_artifact_file_path(req.path)
    doc_path = _normalize_artifact_file_path(req.doc_path)
    # On one line, since both go in commit messages
    if re.search(r"[\r\n]", path + doc_path):
        raise HTTPException(400, "Path can't have line breaks")
    if not path.lower().endswith(COMMENT_SUFFIXES):
        raise HTTPException(409, f"Comments can't go in {path}")
    access = get_user_access_for_path(session, project, current_user, path)
    access.check("comment")
    link = access.link if current_user is None else None
    # Someone sent a personal link is who it says; anyone else not signed in
    # is whoever has the secret their browser keeps
    personal = link is not None and bool(link.recipient_name)
    new_secret = None
    if current_user is None and not personal:
        if used_up(session, link, secret):
            raise HTTPException(409, "Link used up")
        if not secret:
            new_secret = secrets.token_urlsafe(32)
    owner_secret = secret or new_secret
    parent = get_parent(session, project, req.parent_number)
    if parent is None and access.link is not None and access.link.todo_id:
        parent = session.get(Todo, access.link.todo_id)
    anchor: dict[str, Any] = {}
    if req.pdf_highlight is not None:
        anchor["pdf_highlight"] = req.pdf_highlight.model_dump()
    elif req.line is not None:
        anchor = {
            "line": req.line,
            "highlight": req.highlight or None,
            "occurrence": req.occurrence,
        }
    guest = current_user is None and not personal
    todo = Todo(
        project_id=project.id,
        number=0,
        kind="comment",
        title=(" ".join(req.text.split())[:80] or None),
        body=req.text,
        doc_path=doc_path,
        path=path,
        anchor=anchor,
        thread_id=req.thread_id,
        comment_state="pending",
        parent_id=parent.id if parent else None,
        created_by_user_id=current_user.id if current_user else None,
        link_id=link.id if link is not None else None,
        # On one line, so it can't add trailers to commit messages
        guest_name=" ".join(req.author_name.split())[:255] or None
        if guest and req.author_name
        else None,
        guest_email=str(req.author_email)
        if guest and req.author_email
        else None,
        secret_hash=hash_refresh_token(owner_secret)
        if guest and owner_secret
        else None,
        # Whoever asked for it addresses it, or else the project's writers
        assignee_user_id=parent.created_by_user_id if parent else None,
    )
    todo = add_todo(session, todo)
    if access.trusted:
        upstream = str(project.github_repo)
        token = (
            _github_token_for_repo(session, current_user, upstream)
            if access.via == "writer" and current_user is not None
            else github.get_app_write_token(upstream)
        )
        if token is None:
            raise HTTPException(409, "Reconnect GitHub to comment")
        try:
            write_comments(
                session,
                project,
                owner_name,
                project_name,
                current_user,
                [todo],
                token,
                f"Comment on {doc_path}",
            )
        except HTTPException:
            # Kept on the hub for a writer, rather than lost
            session.rollback()
        else:
            session.commit()
            session.refresh(todo)
    mixpanel.user_posted_document_comment(
        current_user, project, via=access.via, trusted=access.trusted
    )
    return TodoCreated(
        **to_public(session, todo, current_user, owner_secret).model_dump(),
        secret=new_secret,
    )


@router.post("/projects/{owner_name}/{project_name}/todos/comments/claim")
def post_project_comment_todos_claim(
    owner_name: str,
    project_name: str,
    session: SessionDep,
    current_user: CurrentUser,
    secret: str | None = SecretHeader,
) -> list[TodoPublic]:
    """Make the todos someone made before signing in theirs."""
    project = get_project(owner_name, project_name, session, current_user)
    if not secret:
        return []
    todos = session.exec(
        select(Todo).where(
            Todo.project_id == project.id,
            Todo.secret_hash == hash_refresh_token(secret),
        )
    ).all()
    for t in todos:
        t.created_by_user_id = current_user.id
        t.secret_hash = None
        t.guest_name = None
        t.guest_email = None
        session.add(t)
    session.commit()
    return to_public_list(session, todos, current_user)


@router.post("/projects/{owner_name}/{project_name}/todos/comments/acceptance")
def post_project_comment_todos_acceptance(
    owner_name: str,
    project_name: str,
    req: CommentTodoAcceptance,
    session: SessionDep,
    current_user: CurrentUser,
) -> CommentTodosAccepted:
    """Accept pending comments into their documents' sources, committed to
    the default branch as the writer accepting them, crediting whoever made
    them, one commit to each file. They stay open, to address.
    """
    project = get_project(
        owner_name, project_name, session, current_user, github=True
    )
    if not project.current_user_can_write:
        raise HTTPException(403, "Only writers accept comments")
    todos = list(
        session.exec(
            select(Todo)
            .where(
                Todo.project_id == project.id,
                col(Todo.number).in_(req.numbers),
                Todo.comment_state == "pending",
            )
            .order_by(col(Todo.created))
            # Locked, so accepting twice at once can't write one twice
            .with_for_update()
        ).all()
    )
    if not todos:
        raise HTTPException(404, "Comments not found")
    token = _github_token_for_repo(
        session, current_user, str(project.github_repo)
    )
    if token is None:
        raise HTTPException(409, "Reconnect GitHub to accept")
    doc_paths = sorted({str(t.doc_path) for t in todos})
    commit_shas = write_comments(
        session,
        project,
        owner_name,
        project_name,
        current_user,
        todos,
        token,
        f"Accept comments on {', '.join(doc_paths)}",
    )
    # Accepted, they're the writer's to address, if no one else asked
    for t in todos:
        if t.assignee_user_id is None:
            t.assignee_user_id = current_user.id
        if t.status != "open":
            set_status(t, "open")
    session.commit()
    mixpanel.user_accepted_document_comments(
        current_user, project, n_comments=len(todos)
    )
    return CommentTodosAccepted(n_accepted=len(todos), commit_shas=commit_shas)
